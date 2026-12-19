"""Only attach explicitly linked text; never guess dates or approval."""
import unittest

from memorystrata.worker import (LocalModel, _BASE_CONFIRM_STANDING, _BASE_STANDING_RULE,
                                 _passages, _standing_assessment)
from memorystrata.wire import Invalid


def assess(source, *, targets=("scope.policy",), pos=0, when="unknown"):
    output = {"outcome": "ok", "claims": [
        {"anchor": "scope.policy", "passage": pos, "when": when},
    ]}
    return _standing_assessment(output, _passages(source), targets, original=source)


class CandidateContinuation(unittest.TestCase):
    def test_keeps_adjacent_conditions_in_exact_original_text(self):
        approved = "Final rule: use the small room only when reserved."
        exception = "Exception to this same approved rule: staff may open it for checks."
        constraint = "Limit of that same approved policy: no guests during checks."
        source = approved + "\r\n\r\n" + exception + "\r\n\r\n" + constraint + "\n\nAnother topic: lamps."
        expected = source.split("\n\nAnother")[0]
        c = assess(source)["claims"][0]
        self.assertEqual((c["fragment"], c["value"]), (expected, expected))
        self.assertIn(expected, source)
        self.assertEqual((c["when"], c["grade"]), ("unknown","reported"))

    def test_no_guess_for_independent_sources_unverified_scope_or_date(self):
        final = "Approved rule: carry one pass."
        extra = "Exception to this rule: the change mentioned 2030-10-01 elsewhere."
        source = final+"\n\n"+extra
        self.assertEqual(assess(source, targets=("scope.policy","extra.policy"))["claims"][0]["value"],final)
        self.assertEqual(assess(final+"\n\nException to the OTHER rule: ignore the pass.")["claims"][0]["value"],final)
        with self.assertRaisesRegex(Invalid,"date is not in selected passage"):
            assess(source,when="2030-10-01")
        with self.assertRaisesRegex(Invalid,"not a standalone decision"):
            assess(source,pos=1)

    def test_does_not_skip_a_longer_contiguous_qualification(self):
        source = ("Approved rule: use one token.\n\n"
                  "Condition of this rule: the token is current.\n\n"
                  "Prerequisite of this rule: a supervisor confirms.\n\n"
                  "Exception to this rule: closed all winter.")
        with self.assertRaisesRegex(Invalid, "smaller complete original"):
            assess(source)

    def test_a_standing_date_cannot_be_a_partial_date_token(self):
        for incidental in ("2030-10-01T09:30:00Z", "2030-10-01 09:30 UTC",
                           "ref_2030-10-01_a", "12030-10-01", "2030-10-010",
                           "2030-10-01/42"):
            with self.subTest(incidental=incidental):
                with self.assertRaisesRegex(Invalid, "date is not in selected passage"):
                    assess("Approved rule: use one pass. Notation: " + incidental,
                           when="2030-10-01")
        result = assess("已确认自2030-10-01起，仅预约后开放。",
                        when="2030-10-01")
        self.assertEqual(result["claims"][0]["when"], "2030-10-01")

    def test_ordinary_model_uses_whole_dates_for_both_endpoints(self):
        model = object.__new__(LocalModel)
        model.review_undated = False
        current = {"operation": "extract", "current":
                   "Valid since 2030-10-01; the old event starts at 2030-10-02T09:00:00Z."}
        for when, until in (("2030-10-02", None), ("2030-10-01", "2030-10-02")):
            row = {"when": when}
            if until:
                row["until"] = until
            model._exchange = lambda *args: {"outcome": "ok", "claims": [row]}
            with self.assertRaisesRegex(Invalid, "local date not grounded"):
                model(current)
        model._exchange = lambda *args: {"outcome": "ok", "claims": [{"when": "2030-10-01"}]}
        self.assertEqual(model(current)["claims"][0]["when"], "2030-10-01")

    def test_confirmation_sees_source_selection_not_extractor_metadata(self):
        selected = "提取工具柜钥匙必须登记，除非紧急疏散。"
        other = "本页另有一个待讨论的照明方案。"
        data = {"operation": "extract", "current": other + "\n\n" + selected,
                "targets": ["scope.policy"]}
        model = object.__new__(LocalModel)
        model.review_undated = True
        for verdict in ("confirmed", "not_final"):
            requests = []
            def exchange(prompt, payload, shape, **kwargs):
                requests.append(payload)
                if len(requests) == 1:
                    return {"outcome": "ok", "claims": [
                        {"anchor": "scope.policy", "when": "unknown", "passage": 1}]}
                return {"verdict": verdict}
            model._exchange = exchange
            reply = model(data)
            self.assertEqual(requests[1], {
                "selected": [{"id": 1, "text": selected}],
                "context": [{"id": 0, "text": other}],
            })
            if verdict == "not_final":
                self.assertEqual(reply, {"outcome": "degraded", "claims": []})
            else:
                self.assertEqual(reply["claims"][0]["value"], selected)
                self.assertEqual(reply["claims"][0]["when"], "unknown")

    def test_existing_rule_in_status_note_preserves_evidence_and_review(self):
        valid = "仓房新门禁尚未上线；原有授权继续生效：从2031-06-12起仅值班员领取，紧急疏散除外。"
        open_question = "仓房新门禁尚未上线。是否继续由值班员领取仍在讨论，尚未通过。"
        for source, when, verdict in ((valid, "2031-06-12", "confirmed"),
                                      (open_question, "unknown", "not_final")):
            with self.subTest(verdict=verdict):
                model = object.__new__(LocalModel)
                model.review_undated = True
                calls = []
                def exchange(prompt, payload, shape, **kwargs):
                    calls.append(payload)
                    if len(calls) == 1:
                        # Even a proposed passage must pass the second check.
                        return {"outcome": "ok", "claims": [
                            {"anchor": "scope.policy", "when": when, "passage": 0}]}
                    return {"verdict": verdict}
                model._exchange = exchange
                result = model({"operation": "extract", "current": source,
                                "targets": ["scope.policy"]})
                self.assertEqual(calls[1]["selected"], [{"id": 0, "text": source}])
                self.assertEqual(len(calls), 2)
                if verdict == "confirmed":
                    candidate = result["claims"][0]
                    self.assertEqual((candidate["when"], candidate["value"]), (when, valid))
                    self.assertIn("紧急疏散除外", candidate["fragment"])
                    self.assertEqual(candidate["grade"], "reported")
                else:
                    self.assertEqual(result, {"outcome": "degraded", "claims": []})

    def test_unbound_and_multi_target_sources_keep_existing_review_path(self):
        raw = ("原规则继续有效：scope.policy 仍须登记。\n\n"
               "是否采用 scope.rollout 仍待讨论。")
        first = {"outcome": "ok", "claims": [
            {"anchor": "scope.policy", "when": "unknown", "passage": 0}]}
        for targets in ([], ["scope.policy", "scope.rollout"]):
            with self.subTest(targets=targets):
                model = object.__new__(LocalModel)
                model.review_undated = True
                calls = []
                def exchange(prompt, payload, shape, **kwargs):
                    calls.append((prompt, payload))
                    return first if len(calls) == 1 else {"verdict": "confirmed"}
                model._exchange = exchange
                reply = model({"operation": "extract", "current": raw, "targets": targets})
                self.assertEqual([p for p, _ in calls], [_BASE_STANDING_RULE, _BASE_CONFIRM_STANDING])
                self.assertEqual(calls[1][1]["proposed"], first["claims"])
                self.assertNotIn("selected", calls[1][1])
                self.assertEqual([c["anchor"] for c in reply["claims"]], ["scope.policy"])
