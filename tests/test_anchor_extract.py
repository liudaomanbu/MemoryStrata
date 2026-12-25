"""Only invented, deterministic local inputs. No inference endpoint or host."""
from copy import deepcopy
import unittest

from memorystrata.anchor_extract import (MAX_ANCHORS, MAX_CATALOG_BYTES, MAX_RESPONSE_BYTES,
                                          MAX_SOURCE_BYTES, anchor_catalog, extract)
from memorystrata.book import Book
from memorystrata.wire import decode, encode

DAY = "2032-02-03"
LEVEL = "private"
SCOPE = "fictional"


def add(book, ident, anchor, value, *, scope=SCOPE, kind="state", formal=False):
    document = "Fictional record: " + value
    capture = {"id": "original-" + ident, "scope": scope, "at": DAY + "T00:00:00Z",
               "op": "capture", "data": {"origin": "synthetic", "edition": "v1",
               "text": document, "targets": [anchor]}}
    book.accept(capture)
    book.accept({"id": "assessment-" + ident, "scope": scope, "at": DAY + "T00:00:00Z",
                 "op": "assess", "data": {"receipt": capture["id"], "outcome": "ok", "claims": [{
                     "id": "claim-" + ident, "anchor": anchor, "kind": kind,
                     "fragment": document, "value": value, "grade": "reported", "when": DAY}]}})
    if formal:
        book.accept({"id": "review-" + ident, "scope": scope, "at": DAY + "T00:00:00Z",
                     "op": "review", "data": {"actor": "owner", "anchor": anchor, "when": DAY,
                     "choose": "claim-" + ident, "reviewed": ["claim-" + ident],
                     "reason": "independent synthetic fixture"}})


def claim(original, *, key="room.access", basis="session_day", when="unknown",
          kind="state", qualifiers=(), **changes):
    return {"anchor": key, "fragment": original, "value": original, "kind": kind,
            "qualifiers": list(qualifiers), "effective_basis": basis, "when": when, **changes}


class Stub:
    """Capture the exact bounded request and emit one ordinary JSON document."""

    def __init__(self, rows=(), outcome="ok", raw=None):
        self.requests = []
        self.raw = raw if raw is not None else encode({"outcome": outcome, "claims": list(rows)})

    def __call__(self, request):
        self.requests.append(decode(request))
        return self.raw


class AnchorExtraction(unittest.TestCase):
    def setUp(self):
        self.book = Book()
        add(self.book, "old", "room.access", "old-room-rule", formal=True)
        add(self.book, "legacy", "legacy", "old-legacy-rule", kind="pattern")
        add(self.book, "sibling", "other.scope", "other-hidden-value", scope="other")
        self.before = deepcopy(self.book.events)

    def run_extract(self, original, stub, **updates):
        kwargs = {"level": LEVEL, "source_kind": "user", "session_day": DAY, "infer": stub}
        kwargs.update(updates)
        answer = extract(self.book, SCOPE, original, **kwargs)
        self.assertEqual(self.book.events, self.before)
        return answer

    def test_chinese_existing_anchor_no_literal_key_and_qualifiers(self):
        source = "已决定即日起仅值班员可开门，停电紧急疏散时例外。"
        conditions = ["仅值班员", "停电紧急疏散时例外"]
        stub = Stub([claim(source, qualifiers=conditions)])
        answer = self.run_extract(source, stub, current_decision=True)
        self.assertEqual(answer["outcome"], "ok")
        self.assertEqual(answer["claims"][0]["value"], source)
        self.assertEqual(answer["claims"][0]["qualifiers"], conditions)
        self.assertEqual(answer["claims"][0]["when"], DAY)
        self.assertEqual(answer["routing"], [{
            "anchor": "room.access", "new_anchor": False, "effective_basis": "session_day",
            "valid_from": DAY, "candidate_only": True, "status": "candidate",
            "review_required": True, "verify_change": True}])
        self.assertTrue(answer["audit"]["retain_for_review"])
        self.assertTrue(answer["audit"]["review_required"])
        request = stub.requests[0]
        self.assertEqual(request["input"]["catalogue"], {
            "anchors": [{"anchor": "legacy", "kinds": ["pattern"]},
                        {"anchor": "room.access", "kinds": ["state"]}], "truncated": False})
        text = str(request)
        for undisclosed in ("other.scope", "other-hidden-value", "old-room-rule", "old-legacy-rule"):
            self.assertNotIn(undisclosed, text)
        # A later trusted conversion must assign IDs and preserve original
        # context, conditions and audit. No direct Worker/Book assessment.
        self.assertNotIn("id", answer["claims"][0])
        self.assertNotIn("confidence", answer["claims"][0])

    def test_english_new_semantic_key_is_candidate_only(self):
        source = "We have decided to keep the spare lantern in the cabinet from now on."
        stub = Stub([claim(source, key="storage.lantern")])
        answer = self.run_extract(source, stub, current_decision=True)
        self.assertEqual(answer["outcome"], "ok")
        self.assertEqual(answer["claims"][0]["when"], DAY)
        self.assertEqual(answer["routing"][0]["valid_from"], DAY)
        self.assertTrue(answer["routing"][0]["new_anchor"])
        self.assertTrue(answer["routing"][0]["candidate_only"])
        self.assertEqual(answer["routing"][0]["status"], "candidate")
        self.assertTrue(answer["routing"][0]["review_required"])
        self.assertFalse(answer["routing"][0]["verify_change"])
        self.assertNotIn("authority", answer["claims"][0])

    def test_legacy_known_key_and_explicit_targets(self):
        source = "We retain the previously agreed standing policy."
        auto = self.run_extract(source, Stub([claim(source, key="legacy", kind="pattern")]))
        self.assertFalse(auto["routing"][0]["new_anchor"])
        self.assertEqual(auto["claims"][0]["kind"], "pattern")
        bound = self.run_extract(source, Stub([claim(source, key="room.access")]),
                                 targets=("room.access", "legacy"))
        self.assertEqual(bound["outcome"], "degraded")
        self.assertEqual(bound["audit"]["reasons"]["incomplete_target_coverage"], 1)

    def test_explicit_effective_day_uses_source_day_not_session_day(self):
        for source in ("已确定自2032-03-07起仅值班员可开门。",
                       "The new standing rule takes effect on 2032-03-07: only a caretaker enters."):
            with self.subTest(source=source):
                answer = self.run_extract(source, Stub([claim(source, basis="explicit_date",
                                                              when="2032-03-07")]))
                self.assertEqual(answer["outcome"], "ok")
                self.assertEqual(answer["claims"][0]["when"], "2032-03-07")

    def test_historical_uncertainty_preserved_with_recheck_signal(self):
        source = "去年某时已经改为仅白天开门，具体生效日仍不清楚。"
        answer = self.run_extract(source, Stub([claim(source, basis="unknown")]))
        self.assertEqual(answer["claims"][0]["when"], "unknown")
        self.assertIsNone(answer["routing"][0]["valid_from"])
        self.assertTrue(answer["routing"][0]["verify_change"])
        self.assertEqual(self.book.query(SCOPE, "room.access", DAY)["value"], "old-room-rule")

    def test_no_session_day_appropriation(self):
        source = "We decided today to restrict the spare cabinet."
        answer = self.run_extract(source, Stub([claim(source)]), session_day=None)
        self.assertEqual(answer["outcome"], "degraded")
        self.assertEqual(answer["claims"][0]["when"], "unknown")
        self.assertIn("session_day_unproven", answer["audit"]["reasons"])

    def test_day_alone_or_explicit_false_does_not_confirm_current_decision(self):
        # Even apparently immediate prose and a model nomination do not
        # establish trusted chronology. Default equals explicit False.
        source = "已决定即日起使用虚构灯具，不在检修期间使用。"
        for caller in ({}, {"current_decision": False}):
            with self.subTest(caller=caller):
                stub = Stub([claim(source, qualifiers=("不在检修期间使用",))])
                answer = self.run_extract(source, stub, **caller)
                self.assertEqual(answer["outcome"], "degraded")
                self.assertEqual(answer["claims"][0]["when"], "unknown")
                self.assertEqual(answer["claims"][0]["value"], source)
                self.assertEqual(answer["claims"][0]["qualifiers"], ["不在检修期间使用"])
                route = answer["routing"][0]
                self.assertEqual(route["effective_basis"], "unknown")
                self.assertIsNone(route["valid_from"])
                self.assertEqual(route["status"], "candidate")
                self.assertTrue(route["review_required"])
                self.assertTrue(route["verify_change"])
                self.assertEqual(answer["audit"]["reasons"], {"session_day_unproven": 1})
                self.assertTrue(answer["audit"]["review_required"])

    def test_trusted_current_decision_requires_legal_day_and_exact_bool(self):
        source = "We have now adopted the fictional standing rule."
        for caller in ({"current_decision": True, "session_day": None},
                       {"current_decision": True, "session_day": "2032-02-30"},
                       {"current_decision": True, "session_day": "2032-02-03T12:00:00"},
                       {"current_decision": 1}, {"current_decision": "true"},
                       {"current_decision": None}):
            with self.subTest(caller=caller):
                stub = Stub([claim(source)])
                answer = self.run_extract(source, stub, **caller)
                self.assertEqual(answer["outcome"], "rejected")
                self.assertEqual(answer["claims"], [])
                self.assertEqual(answer["routing"], [])
                self.assertEqual(answer["audit"]["reasons"], {"invalid_context": 1})
                self.assertTrue(answer["audit"]["review_required"])
                self.assertEqual(stub.requests, [])

    def test_trusted_current_decision_needs_model_agreement(self):
        source = "We have adopted a fictional standing rule."
        unknown = self.run_extract(source, Stub([claim(source, basis="unknown")]),
                                   current_decision=True)
        self.assertEqual(unknown["claims"][0]["when"], "unknown")
        self.assertIsNone(unknown["routing"][0]["valid_from"])
        self.assertTrue(unknown["routing"][0]["review_required"])
        mismatch = self.run_extract(source, Stub([claim(source, when=DAY)]),
                                    current_decision=True)
        self.assertEqual(mismatch["outcome"], "degraded")
        self.assertEqual(mismatch["claims"][0]["when"], "unknown")
        self.assertIsNone(mismatch["routing"][0]["valid_from"])
        self.assertEqual(mismatch["audit"]["reasons"], {"effective_basis_mismatch": 1})
        for confirmed in (False, True):
            explicit_source = "已确定自2032-03-07起按虚构流程处理。"
            explicit = self.run_extract(explicit_source,
                                        Stub([claim(explicit_source, basis="explicit_date", when="2032-03-07")]),
                                        current_decision=confirmed)
            self.assertEqual(explicit["claims"][0]["when"], "2032-03-07")
            self.assertEqual(explicit["routing"][0]["effective_basis"], "explicit_date")
            self.assertTrue(explicit["routing"][0]["review_required"])

    def test_unrelated_timestamp_heading_or_unsettled_date_never_accepted(self):
        samples = [
            "会议记录于2032-03-07；新规则仍须走值班审批。",
            "The restriction takes effect on 2032-03-07T12:00:00Z.",
            "The restriction takes effect on 2032-03-07 12:00.",
            "# effective on 2032-03-07\nWe keep the previously approved process.",
            "The restriction is not effective on 2032-03-07.",
            "已决定规则内容，实施日期待定；此前曾记录2032-03-07。",
        ]
        for source in samples:
            with self.subTest(source=source):
                answer = self.run_extract(source, Stub([claim(source, basis="explicit_date",
                                                              when="2032-03-07")]))
                self.assertEqual(answer["claims"][0]["when"], "unknown")
                self.assertEqual(answer["outcome"], "degraded")
        for source in ("从2032-03-07起不再外借灯具。",
                       "The rule takes effect on 2032-03-07T12:00:00Z."):
            answer = self.run_extract(source, Stub([claim(source)]), current_decision=True)
            self.assertEqual(answer["claims"][0]["when"], "unknown")
            self.assertEqual(answer["outcome"], "degraded")

    def test_prompt_driven_negative_examples_remain_empty(self):
        # Deterministic stand-ins for the instructed semantic decision. This
        # is a protocol test, not a measurement of any model's accuracy.
        for source in ("要不要改为周二开放？", "建议以后只在周二开放，尚未采纳。",
                       "What if we used the spare room?", "Yesterday I closed it once.",
                       "此前的一次修复已完成。", "Build returned exit code 1."):
            with self.subTest(source=source):
                stub = Stub()
                answer = self.run_extract(source, stub)
                self.assertEqual(answer["claims"], [])
                self.assertEqual(answer["outcome"], "ok")
                self.assertEqual(len(stub.requests), 1)
                self.assertIn("one-time past actions", stub.requests[0]["prompt"])
                self.assertTrue(answer["audit"]["retain_for_review"])

    def test_known_non_user_sources_and_fences_do_not_call_inference(self):
        for kind in ("tool", "assistant", "example"):
            stub = Stub()
            answer = self.run_extract("The tool reported a fictional state.", stub, source_kind=kind)
            self.assertEqual(answer["claims"], [])
            self.assertEqual(stub.requests, [])
        for text, outcome in (
                ("```\n已决定周二开放。\n```", "ok"),
                ("示例：\n~~~\n已决定周二开放。\n~~~", "degraded"),
                ("```\n例子\n```\n规则另有待议。", "degraded")):
            stub = Stub([claim(text)])
            answer = self.run_extract(text, stub)
            self.assertEqual(answer["outcome"], outcome)
            self.assertEqual(answer["claims"], [])
            self.assertEqual(stub.requests, [])

    def test_incomplete_or_altered_evidence_kept_pending(self):
        source = "已决定仅值班员可开门，紧急疏散时例外。"
        proposals = [
            (claim(source, fragment="已决定可开门"), "fragment_not_contiguous"),
            (claim(source, value="值班员开门"), "value_not_contiguous"),
            (claim(source, value="已决定仅值班员可开门",
                   qualifiers=("紧急疏散时例外",)), "qualification_omitted"),
            (claim(source, value="已决定仅值班员可开门"), "decision_unit_incomplete"),
            (claim(source, fragment="已决定仅值班员可开门", value="已决定仅值班员可开门"),
             "decision_unit_incomplete"),
        ]
        for row, reason in proposals:
            with self.subTest(reason=reason):
                answer = self.run_extract(source, Stub([row]))
                self.assertEqual(answer["outcome"], "rejected")
                self.assertEqual(answer["claims"], [])
                self.assertEqual(answer["audit"]["reasons"][reason], 1)

    def test_cross_paragraph_qualification_cannot_be_skipped(self):
        source = "已决定只让值班员开门。\n\n这条决定的例外：紧急疏散时任何人可开门。"
        first = source.splitlines()[0]
        answer = self.run_extract(source, Stub([claim(source, fragment=first, value=first)]))
        self.assertEqual(answer["claims"], [])
        self.assertIn("decision_unit_incomplete", answer["audit"]["reasons"])
        full = self.run_extract(source, Stub([claim(source, qualifiers=("紧急疏散时任何人可开门",))]))
        self.assertEqual(full["claims"][0]["value"], source)

    def test_new_identifier_shape_and_strict_reply_fields(self):
        source = "We now adopt the fictional standing process."
        for row, reason in [
            (claim(source, key="invented"), "new_anchor_identifier"),
            (claim(source, key="UPPER.rule"), "anchor_identifier"),
            (claim(source, key="area..rule"), "new_anchor_identifier"),
            ({**claim(source), "confidence": 0.99}, "claim_shape")]:
            with self.subTest(reason=reason):
                result = self.run_extract(source, Stub([row]))
                self.assertEqual(result["outcome"], "rejected")
                self.assertIn(reason, result["audit"]["reasons"])
        reply = self.run_extract(source, Stub([claim(source, key="area.rule")]), targets=("room.access",))
        self.assertEqual(reply["claims"], [])
        self.assertIn("outside_targets", reply["audit"]["reasons"])

    def test_bounded_catalogue_and_hidden_existing_key_never_called_new(self):
        for i in range(MAX_ANCHORS + 4):
            add(self.book, "bounded-" + str(i), f"alpha.key-{i:03}", "synthetic-value")
        self.before = deepcopy(self.book.events)
        directory = anchor_catalog(self.book, SCOPE, level=LEVEL)
        self.assertTrue(directory["truncated"])
        self.assertLessEqual(len(directory["anchors"]), MAX_ANCHORS)
        self.assertLessEqual(len(encode(directory)), MAX_CATALOG_BYTES)
        small = anchor_catalog(self.book, SCOPE, level=LEVEL, max_entries=8, max_bytes=100)
        self.assertTrue(small["truncated"])
        self.assertLessEqual(len(encode(small)), 100)
        source = "We have decided to keep the standing lantern rule."
        answer = self.run_extract(source, Stub([claim(source)]))
        self.assertFalse(answer["routing"][0]["new_anchor"])

    def test_bounds_parse_failure_and_no_default_adapter(self):
        source = "The fictional rule is now adopted."
        for raw in (b"{", b"{}", b'{"outcome":"ok","claims":[],"claims":[]}',
                    b" " * (MAX_RESPONSE_BYTES + 1), b'{"outcome":"ok","claims":123}'):
            result = self.run_extract(source, Stub(raw=raw))
            self.assertEqual(result["outcome"], "rejected")
            self.assertEqual(result["claims"], [])
        default = self.run_extract(source, None)
        self.assertEqual(default["audit"]["reasons"], {"inference_not_configured": 1})
        oversized = Stub()
        self.assertEqual(self.run_extract("灯" * MAX_SOURCE_BYTES, oversized)["outcome"], "rejected")
        self.assertEqual(oversized.requests, [])

    def test_synthetic_redaction_marker_blocks_both_sides_without_echo(self):
        # Stand-in marker only, no real credentials or external service.
        marked = "password" + ": fictional-placeholder"
        stub = Stub()
        result = self.run_extract(marked, stub)
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(stub.requests, [])
        self.assertNotIn("fictional-placeholder", str(result))
        source = "A normal fictional decision."
        result = self.run_extract(source, Stub([claim(source, fragment=marked, value=marked)]))
        self.assertEqual(result["outcome"], "rejected")
        self.assertEqual(result["claims"], [])
        self.assertNotIn("fictional-placeholder", str(result))

    def test_shape_screen_does_not_lower_synthetic_content_classification(self):
        marker = "patient_id" + ": fictional-marker"
        stub = Stub()
        result = self.run_extract(marker, stub)
        self.assertEqual(result["audit"]["reasons"], {"classification_mismatch": 1})
        self.assertEqual(stub.requests, [])
        self.assertNotIn("fictional-marker", str(result))

    def test_partial_result_never_passes_as_complete_assessment(self):
        source = "We now adopt the standing fictional rule."
        rows = [claim(source), claim(source, key="bad"), claim(source)]
        result = self.run_extract(source, Stub(rows), current_decision=True)
        self.assertEqual(result["outcome"], "degraded")
        self.assertEqual(len(result["claims"]), 1)
        self.assertEqual(result["audit"]["reasons"], {"duplicate_claim": 1, "new_anchor_identifier": 1})
        self.assertTrue(result["audit"]["retain_for_review"])

    def test_adapter_errors_are_fixed_reason_without_text(self):
        def ordinary_failure(_):
            raise RuntimeError("fictional service unavailable")
        answer = self.run_extract("A normal fictional decision.", ordinary_failure)
        self.assertEqual(answer["audit"]["reasons"], {"inference_failed": 1})
        self.assertEqual(answer["claims"], [])
        self.assertNotIn("fictional service unavailable", str(answer))


if __name__ == "__main__":
    unittest.main()
