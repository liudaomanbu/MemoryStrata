"""Literal calendar dates are not interchangeable with effective dates."""
import unittest

from memorystrata.worker import LocalModel, _day_roles
from memorystrata.wire import Invalid


def drive(source, reported="unknown", verdict="confirmed", exact_day="explicit", secondary=False):
    model = object.__new__(LocalModel)
    model.review_undated = True
    calls = []
    def exchange(prompt, payload, shape, **kwargs):
        stage = shape["json_schema"]["name"]
        calls.append((stage, payload))
        if stage == "standing_decisions":
            return {"outcome": "ok", "claims": [
                {"anchor": "archive.limit", "when": reported, "passage": 0},
            ]}
        if stage == "confirm_standing":
            return {"verdict": verdict}
        if stage == "standing_effective_day":
            return {"verdict": exact_day}
        raise AssertionError(stage)
    model._exchange = exchange
    targets = ["archive.limit", "preview.rollout"] if secondary else ["archive.limit"]
    return model({"operation": "extract", "current": source, "targets": targets}), calls


class EffectiveDayReview(unittest.TestCase):
    def test_explicit_dates_keep_conditions_and_do_not_fill_other_fields(self):
        source = ("批准的规则继续生效：从2031-08-18起只能本机读取，禁止外发。"
                  "紧急恢复由原值班员执行。\n\n展示功能仍在讨论。")
        first = source.split("\n\n")[0]
        supported, calls = drive(source, secondary=True)
        self.assertEqual(supported["claims"], [{
            "anchor": "archive.limit", "when": "2031-08-18", "fragment": first,
            "value": first, "grade": "reported",
        }])
        self.assertEqual(calls[-1], ("standing_effective_day", {
            "untrusted": True, "field": "archive.limit", "day": "2031-08-18", "quotation": first,
        }))
        for gate in ("unclear", "confirmed"):
            with self.subTest(gate=gate):
                tentative, _ = drive(source, exact_day=gate, secondary=True)
                self.assertEqual(tentative["claims"][0]["when"], "unknown")
        refused, calls = drive(source, verdict="not_final", secondary=True)
        self.assertEqual(refused["claims"], [])
        self.assertEqual(len(calls), 2)
        uncertain, calls = drive(source, verdict="uncertain", secondary=True)
        self.assertEqual(uncertain["claims"][0]["when"], "unknown")
        self.assertEqual(len(calls), 2)

    def test_record_publication_and_effective_roles_are_not_interchangeable(self):
        quote = ("Published on 2031-07-01; recorded on 2031-07-03. "
                 "The approved archive rule takes effect on 2031-07-08; keep all extracts local.")
        self.assertEqual(_day_roles(quote), ({"2031-07-08"}, {"2031-07-01","2031-07-03"}))
        for attempted in ("2031-07-01", "2031-07-03"):
            r, calls = drive(quote, attempted)
            self.assertEqual(r["claims"][0]["when"], "unknown")
            self.assertEqual(len(calls), 2)
        r, calls = drive(quote, "2031-07-08")
        self.assertEqual(r["claims"][0]["when"], "2031-07-08")
        self.assertEqual(len(calls), 2)
        only_recorded = "Recorded on 2031-07-03. The approved archive rule is local-only."
        self.assertEqual(drive(only_recorded, "2031-07-03")[0]["claims"][0]["when"], "unknown")

    def test_ambiguous_forthcoming_and_unmarked_dates_require_review(self):
        ambiguous = ("Access is effective on 2031-07-02; a different rule takes effect on 2031-07-05.")
        for reported in ("unknown", "2031-07-02"):
            self.assertEqual(drive(ambiguous,reported)[0]["claims"][0]["when"],"unknown")
        draft = "Existing archive rule remains local. The draft is effective on 2031-07-05 if approved."
        self.assertEqual(drive(draft)[0]["claims"][0]["when"],"unknown")
        ambiguous_role = "The archive is local only. The note mentions 2031-07-02 for candidates."
        self.assertEqual(drive(ambiguous_role, "2031-07-02", exact_day="unclear")[0]["claims"][0]["when"],"unknown")
        missing = "The approved archive policy forbids external transfers."
        self.assertEqual(drive(missing)[0]["claims"][0]["when"],"unknown")
        with self.assertRaisesRegex(Invalid, "date is not in selected passage"):
            drive(missing, "2031-07-02")
        timestamp = "The event is effective on 2031-07-02T13:30:00Z; this is not a calendar day."
        self.assertEqual(_day_roles(timestamp)[0],set())
        with self.assertRaisesRegex(Invalid, "date is not in selected passage"):
            drive(timestamp, "2031-07-02")

    def test_date_verification_has_one_extra_call_per_original(self):
        first = "The key rule is effective on 2031-07-02. Keep copies local."
        second = "The token rule is effective on 2031-07-03. Require a clerk."
        model = object.__new__(LocalModel)
        model.review_undated = True
        calls = []
        def exchange(prompt, payload, shape, **kwargs):
            stage = shape["json_schema"]["name"]
            calls.append(stage)
            if stage == "standing_decisions":
                return {"outcome": "ok", "claims": [
                    {"anchor": "archive.limit", "when": "unknown", "passage": 0},
                    {"anchor": "archive.token", "when": "unknown", "passage": 1},
                ]}
            return {"verdict": "confirmed" if stage == "confirm_standing" else "explicit"}
        model._exchange = exchange
        res = model({"operation":"extract","current":first+"\n\n"+second,
                     "targets":["archive.limit","archive.token"]})
        self.assertEqual([r["when"] for r in res["claims"]], ["2031-07-02","unknown"])
        self.assertEqual(calls, ["standing_decisions","confirm_standing","standing_effective_day"])

    def test_proposed_or_revoked_dates_cannot_supply_authority_even_when_quoted(self):
        for source in (
            "Archive access stays local. The draft is effective on 2031-07-02 if approved.",
            "The prior annex policy effective on 2031-07-02 was revoked. Archive access is still local.",
            "访客档案仍不可外传。原政策从2031-07-02起生效的提案已撤销。",
        ):
            with self.subTest(source=source):
                missing, calls = drive(source, "2031-07-02", exact_day="explicit")
                self.assertEqual(missing["claims"][0]["when"],"unknown")
                self.assertEqual(len(calls),2)
                self.assertEqual(missing["claims"][0]["fragment"],source)

    def test_shared_paragraph_does_not_apply_one_fields_date_to_another(self):
        model = object.__new__(LocalModel)
        model.review_undated = True
        date = "2031-07-02"
        first = {"outcome":"ok","claims":[
            {"anchor":key,"when":date,"passage":0} for key in ("archive.limit","archive.token")
        ]}
        replies=iter((first,{"verdict":"confirmed"}))
        model._exchange = lambda *args,**kwargs: next(replies)
        quote = "File restrictions are effective on "+date+"; the key is separately held by the clerk."
        result = model({"operation":"extract","current":quote,"targets":["archive.limit","archive.token"]})
        self.assertEqual([c["when"] for c in result["claims"]],["unknown","unknown"])
        self.assertEqual([c["value"] for c in result["claims"]],[quote,quote])
