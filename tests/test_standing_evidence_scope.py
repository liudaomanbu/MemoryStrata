"""Standing extraction regressions: replay fixed synthetic output, never call a model."""
import unittest

from memorystrata import worker

EGRESS = "release.egress"
ROLLOUT = "release.rollout"
DAY = "2030-04-06"
EGRESS_TEXT = f"The field {EGRESS} is approved: no test writes to shared data."
ROLLOUT_TEXT = f"The field {ROLLOUT} is approved: use a separate rollout verification."
GENERIC = "Condition for this same decision: the restriction applies only to disposable data."


def replay(source, targets, proposals, *later):
    model = object.__new__(worker.LocalModel)
    model.review_undated = True
    frozen = iter(({"outcome": "ok", "claims": proposals}, *later))
    seen = []
    def exchange(_prompt, payload, _schema, **_kw):
        seen.append(payload)
        try:
            return next(frozen)
        except StopIteration:
            raise AssertionError("unexpected extra model protocol stage") from None
    model._exchange = exchange
    result = model({"operation": "digest", "targets": targets, "current": source})
    return result, seen


class StandingDateRoleRegression(unittest.TestCase):
    def test_candidate_keeps_exact_evidence_and_correct_effective_role(self):
        rows = (
            (f"This rule takes effect on {DAY}.", DAY, DAY),
            (f"The rule is effective on {DAY}, and applies only if the source contains identifiers.", DAY, DAY),
            (f"The rule takes effect on {DAY} and applies except in an isolated sandbox.", DAY, DAY),
            (f"The old rule no longer requires signatures, but the new rule is effective on {DAY}.", DAY, DAY),
            (f"This decision was recorded on {DAY}.", DAY, "unknown"),
            (f"The rule is no longer effective on {DAY}.", DAY, "unknown"),
            (f"The rule is never effective on {DAY}.", DAY, "unknown"),
            (f"The rule becomes effective on {DAY} only if a reviewer approves the change.", DAY, "unknown"),
            (f"The rule becomes effective on {DAY}, only if review grants approval.", DAY, "unknown"),
            (f"The rule takes effect on {DAY} subject to review.", DAY, "unknown"),
            (f"The rule is not yet effective on {DAY}.", DAY, "unknown"),
            (f"The rule is effective on {DAY} only if review grants approval.", "unknown", "unknown"),
            ("Use a sandbox only if the owner agrees.", "unknown", "unknown"),
            (f"自 {DAY} 起生效，仅限制测试写入范围。", DAY, DAY),
        )
        for evidence, proposed, expected in rows:
            with self.subTest(evidence=evidence):
                text = EGRESS_TEXT + " " + evidence
                out, seen = replay(text, [EGRESS], [{"anchor": EGRESS, "when": proposed, "passage": 0}],
                                  {"verdict": "confirmed"}, {"verdict": "unclear"})
                self.assertEqual(out["outcome"], "ok")
                claim, = out["claims"]
                self.assertEqual(claim["when"], expected)
                self.assertEqual(claim["value"], text)
                self.assertEqual(claim["fragment"], text)
                self.assertEqual(claim["grade"], "reported")
                self.assertEqual(len(seen), 2)


class BoundQualificationRegression(unittest.TestCase):
    def check_assessment(self, original, targets, picks, expected):
        rows = [{"anchor": key, "passage": i, "when": "unknown"} for key, i in picks]
        received = worker._standing_assessment({"outcome": "ok", "claims": rows},
                                               worker._passages(original), targets, original=original)
        self.assertEqual(received["outcome"], "ok" if expected else "degraded")
        self.assertEqual([(v["anchor"],v["fragment"]) for v in received["claims"]], expected)
        for row in received["claims"]:
            self.assertEqual(row["value"], row["fragment"])
            self.assertIn(row["fragment"], original)
            self.assertEqual(row["grade"], "reported")

    def test_exact_named_same_field_continuation_copies_bound_original_bytes(self):
        for qualifier in (f"Condition for field {EGRESS}: only disposable data.",
                          f"字段 {EGRESS} 的条件：只用合成资料。"):
            with self.subTest(qualifier=qualifier):
                quote=EGRESS_TEXT+"\r\n\r\n"+qualifier
                self.check_assessment(quote+"\r\n\r\n"+ROLLOUT_TEXT, [EGRESS,ROLLOUT], [(EGRESS,0)], [(EGRESS,quote)])

    def test_multi_field_ambiguity_holds_only_the_affected_decision(self):
        text=EGRESS_TEXT+"\n\n"+GENERIC+"\n\n"+ROLLOUT_TEXT
        self.check_assessment(text, [EGRESS,ROLLOUT], [(EGRESS,0)], [])
        self.check_assessment(text, [EGRESS,ROLLOUT], [(EGRESS,0),(ROLLOUT,2)], [(ROLLOUT,ROLLOUT_TEXT)])

    def test_weak_unbound_reference_is_not_attached_and_strong_or_bound_is_held(self):
        plain = "Approved rule: carry one pass."
        weak = "Exception to this rule: the change mentioned 2030-10-01 elsewhere."
        self.check_assessment(plain+"\n\n"+weak,[EGRESS,ROLLOUT],[(EGRESS,0)],[(EGRESS,plain)])
        self.check_assessment(EGRESS_TEXT+"\n\n"+weak,[EGRESS,ROLLOUT],[(EGRESS,0)],[])
        self.check_assessment(plain+"\n\n"+GENERIC,[EGRESS,ROLLOUT],[(EGRESS,0)],[])
    def test_explicit_other_field_never_attaches_to_the_selected_field(self):
        text=EGRESS_TEXT+"\n\n"+f"Exception for field {ROLLOUT}: do not enable preview before approval."
        self.check_assessment(text,[EGRESS,ROLLOUT],[(EGRESS,0)],[(EGRESS,EGRESS_TEXT)])

    def test_mixed_named_unbound_or_selected_qualifier_never_becomes_a_bare_rule(self):
        prescribed = f"Condition for field {EGRESS}: only disposable data."
        cases = (
            (EGRESS_TEXT+"\n\n"+prescribed+f" This affects {ROLLOUT}.",0),
            (EGRESS_TEXT+f" This also changes {ROLLOUT}.\n\n"+prescribed,0),
            (EGRESS_TEXT+"\n\n"+f"Condition for field {EGRESS.upper()}: only disposable data.",0),
            (EGRESS_TEXT+"\n\n"+f"Condition for field {EGRESS}.other: only disposable data.",0),
            (EGRESS_TEXT+"\n\n"+prescribed,1),
        )
        for text,pos in cases:
            with self.subTest(text=text,passage=pos):
                self.check_assessment(text,[EGRESS,ROLLOUT],[(EGRESS,pos)],[])

    def test_single_and_unbound_still_use_existing_rules(self):
        text=EGRESS_TEXT+"\n\n"+GENERIC
        self.check_assessment(text,[EGRESS],[(EGRESS,0)],[(EGRESS,text)])
        self.check_assessment(text,[],[(EGRESS,0)],[(EGRESS,EGRESS_TEXT)])

    def test_retained_row_receives_its_own_date_after_earlier_row_was_held(self):
        for marker,expected in ((f"It takes effect on {DAY}.",DAY),
                                (f"It takes effect on {DAY}, only if review grants approval.","unknown")):
            with self.subTest(marker=marker):
                source=EGRESS_TEXT+"\n\n"+GENERIC+"\n\n"+ROLLOUT_TEXT+" "+marker
                proposals=[{"anchor": EGRESS,"when":"unknown","passage":0},
                           {"anchor":ROLLOUT,"when":DAY,"passage":2}]
                output,calls=replay(source,[EGRESS,ROLLOUT],proposals,{"verdict":"confirmed"})
                row, = output["claims"]
                self.assertEqual(calls[1]["proposed"],proposals[1:])
                self.assertEqual(row["anchor"],ROLLOUT)
                self.assertEqual(row["when"],expected)
                self.assertEqual(row["fragment"],ROLLOUT_TEXT+" "+marker)


if __name__ == "__main__":
    unittest.main()
