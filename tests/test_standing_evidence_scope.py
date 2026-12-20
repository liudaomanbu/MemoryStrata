"""Standing extraction regressions: replay fixed synthetic output, never call a model."""
import unittest
import test_partial_review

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



class ReviewFollowups(unittest.TestCase):
    def test_bound_complete_quote_controls_day_but_cannot_supply_a_new_day(self):
        pre = EGRESS_TEXT + f" The rule takes effect on {DAY}."
        e = f"Condition for field {EGRESS}: "
        cases = (
            (pre, e + f"The rule is no longer effective on {DAY}.", DAY, "unknown"),
            (pre, e + f"The rule takes effect on {DAY},\r\n only if a review approves.", DAY, "unknown"),
            (pre, e + "The effective date is contingent on board approval.", DAY, "unknown"),
            (pre, e + "The rule does not take effect until the owner signs.", DAY, "unknown"),
            (pre, e + "The authorization was withdrawn.", DAY, "unknown"),
            (pre, e + "The rule takes effect on 2030-05-06.", DAY, "unknown"),
            (EGRESS_TEXT, e + f"The rule takes effect on {DAY}.", "unknown", "unknown"),
            (EGRESS_TEXT + f" The note records {DAY}.", e + f"The rule takes effect on {DAY}.", DAY, "unknown"),
            (pre, e + "Use this rule only if the source is disposable.", DAY, DAY),
            (pre, e + "Published on 2030-05-06. Use synthetic evidence only.", DAY, DAY),
        )
        for first, extra, reported, expected in cases:
            with self.subTest(extra=extra, reported=reported, expected=expected):
                quote=first+"\r\n\r\n"+extra
                out, seen = replay(quote,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"passage":0,"when":reported}],
                                   {"verdict":"confirmed"},{"verdict":"explicit"})
                claim, = out["claims"]
                self.assertEqual(claim["when"],expected)
                self.assertEqual((claim["fragment"],claim["value"]),(quote,quote))
                self.assertEqual(len(seen),2)

    def test_markdown_qualified_field_constrains_date_with_exact_id(self):
        first=EGRESS_TEXT+f" It takes effect on {DAY}."
        qualifier=f"Condition for field \x60{EGRESS}\x60: The effective date is contingent on approval."
        source=first+"\n\n"+qualifier
        out, _=replay(source,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"passage":0,"when":DAY}],
                      {"verdict":"confirmed"})
        claim, = out["claims"]
        self.assertEqual((claim["when"],claim["fragment"]),("unknown",source))
        wrapped=first+"\n\n"+qualifier.replace("field ","field\r\n    ")
        out, _=replay(wrapped,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"passage":0,"when":DAY}],
                      {"verdict":"confirmed"})
        self.assertEqual((out["claims"][0]["when"],out["claims"][0]["fragment"]),("unknown",wrapped))
        cn=f"\u5b57\u6bb5\u3000\x60{EGRESS}\x60\u3000\u7684\u6761\u4ef6\uff1a\u751f\u6548\u65e5\u671f\u5f85\u5b9a\u3002"
        cn_source=first+"\n\n"+cn
        out, _=replay(cn_source,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"passage":0,"when":DAY}],
                      {"verdict":"confirmed"})
        self.assertEqual((out["claims"][0]["when"],out["claims"][0]["fragment"]),("unknown",cn_source))
        wrong=first+"\n\n"+qualifier.replace(EGRESS,EGRESS.upper())
        out, _=replay(wrong,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"passage":0,"when":DAY}],
                      {"verdict":"confirmed"})
        self.assertEqual(out,{"outcome":"degraded","claims":[]})

    def test_bound_date_remains_selected_first_and_review_receives_whole_quote(self):
        first=EGRESS_TEXT+f" The rule takes effect on {DAY}."
        source=first+"\n\n"+f"CoNdItIoN FoR FiElD {EGRESS}: use synthetic inputs."
        out, seen=replay(source,[EGRESS,ROLLOUT],[{"anchor":EGRESS,"when":"unknown","passage":0}],
                        {"verdict":"confirmed"},{"verdict":"explicit"})
        self.assertEqual(out["claims"][0]["when"],DAY)
        self.assertEqual(seen[-1]["quotation"],source)

    def test_local_line_wrap_cannot_hide_date_negation_or_contingency(self):
        for first in (
            f"The rule is not yet\r\neffective on {DAY}.",
            f"The rule takes effect on {DAY},\n only if the reviewer approves.",
        ):
            with self.subTest(first=first):
                out, seen=replay(first,[EGRESS],[{"anchor":EGRESS,"when":DAY,"passage":0}],
                                 {"verdict":"confirmed"},{"verdict":"explicit"})
                self.assertEqual(out["claims"][0]["when"],"unknown")
                self.assertEqual(len(seen),2)

    def test_explicit_other_or_noncanonical_id_is_not_current_field(self):
        prefix = "Condition for field "
        cases = (
            (ROLLOUT_TEXT, EGRESS),
            (f"The field {ROLLOUT.upper()} is approved.", EGRESS),
            (f"The field {EGRESS.upper()} is approved.", EGRESS),
            (f"The field {EGRESS}.other is approved.", EGRESS),
            (EGRESS_TEXT+f" This also changes {ROLLOUT}.", EGRESS),
            (EGRESS_TEXT+"\n\n"+prefix+f"{EGRESS}: This also affects {ROLLOUT.upper()}.", EGRESS),
            ("The field annual-limit is approved.", EGRESS),
        )
        for source, anchor in cases:
            with self.subTest(source=source):
                out, _=replay(source,[EGRESS,ROLLOUT],[{"anchor":anchor,"when":"unknown","passage":0}],
                             {"verdict":"confirmed"})
                self.assertEqual(out,{"outcome":"degraded","claims":[]})
        out, _=replay(f"FIELD {EGRESS} is approved.",[EGRESS],[{"anchor":EGRESS,"when":"unknown","passage":0}],
                     {"verdict":"confirmed"})
        self.assertEqual(out["claims"][0]["anchor"],EGRESS)

    def test_directly_named_other_field_and_unresolved_same_field_remain_held(self):
        preserved = "A generic reference to the field must not be treated as a named identifier."
        out, _=replay(preserved,[EGRESS],[{"anchor":EGRESS,"when":"unknown","passage":0}],
                      {"verdict":"confirmed"})
        self.assertEqual(out["claims"][0]["fragment"],preserved)
        wrong = "The field outside is approved."
        out, _=replay(wrong,[EGRESS],[{"anchor":EGRESS,"when":"unknown","passage":0}],
                      {"verdict":"confirmed"})
        self.assertEqual(out,{"outcome":"degraded","claims":[]})
        source=EGRESS_TEXT+"\n\n"+ROLLOUT_TEXT+"\n\n"+GENERIC
        # Explicitly selecting somebody else's evidence blocks the chosen
        # field even if the same response also includes a plausible row.
        rows=[{"anchor":EGRESS,"when":"unknown","passage":i} for i in (0,1)]
        for order in (rows, list(reversed(rows))):
            out, seen=replay(source,[EGRESS,ROLLOUT],order)
            self.assertEqual(out,{"outcome":"degraded","claims":[]})
            self.assertEqual(len(seen),1)


class HeldFieldGitReview(test_partial_review.PartialReview):
    earliest = "2020-06-01"
    stale_claim = "The field room.access keeps its old rule for routine staff."
    actual_change = "The field room.access changes its active restriction for tests."
    adjacent = "Condition for this same decision: verify the separate restriction first."
    independent = "The field room.rollout is approved for independent inspection."

    def test_unassignable_change_cannot_be_covered_by_older_row_for_same_field(self):
        from memorystrata.client import Client
        from memorystrata.console import Console
        from memorystrata.tasks import status
        from memorystrata.wire import Invalid
        from memorystrata.workspace import Workspace

        field, independent = self.old
        before = {"task":"proof","phase":"awaiting_evidence","previous":None,
                  "reason":"Start synthetic completion check","goal":"Use current access rule",
                  "requirements":{field:self.old[field]}}
        self.owner("submit", expected=self.owner("status")["version"], events=[
            {"id":"begin-proof","op":"task","data":before}])
        original=self.w.broker.stores["private"].read()
        self.assertTrue(status(original,self.scope,"proof",self.day)["can_confirm"])
        port=12347
        cli=iter(["9","fixture",str(port),"YES",""])
        Console(self.w,self.scope,ask=lambda _:next(cli),say=lambda _:None).loop()
        self.w=Workspace(self.w.root)
        source=self.root/"duplicate.txt"
        source.write_text("\n\n".join((self.stale_claim,self.actual_change,self.adjacent,self.independent)),
                          encoding="utf-8")
        opts={"path":source,"external":"duplicate","targets":list(self.old)}
        preview=test_partial_review.intake(self.w,self.scope,**opts)
        rid=test_partial_review.intake(self.w,self.scope,approve=preview["approve"],**opts)["receipt"]
        digest=Client(self.w,self.scope,"digest")
        processor=worker.LocalModel(digest,port,5,review_undated=True)
        proposals=[{"anchor":k,"when":"unknown","passage":i}
                   for k,i in ((field,0),(field,1),(independent,3))]
        calls=[]
        def exchange(_prompt,payload,shape,**_kw):
            stage=shape["json_schema"]["name"]
            calls.append((stage,payload))
            return ({"outcome":"ok","claims":proposals} if stage=="standing_decisions"
                    else {"verdict":"confirmed"})
        processor._exchange=exchange
        result=worker.Worker(digest,processor).step(1)
        if result != {"partial":1}:
            # On the previous PR head this failure shows the real persisted result and
            # the fresh read, rather than merely failing on the proposal array.
            fresh=Client(Workspace(self.w.root),self.scope)
            self.fail(f"worker={result}; queue_has_receipt={rid in self.w.broker.stores['private'].read().queue}; "
                      f"fresh={self.state(fresh,field)['status']}")
        self.assertEqual(calls[1][1]["proposed"],proposals[2:])
        pending=self.w.broker.stores["private"].read().queue[rid]
        self.assertEqual([c["anchor"] for c in pending["partial_candidates"]],[independent])
        with self.assertRaises(Invalid):
            self.owner("partial-review",receipt=rid,anchor=field)
        review=self.owner("partial-review",receipt=rid,anchor=independent)
        self.owner("partial-decide",receipt=rid,anchor=independent,ticket=review["ticket"],
                   choose=review["candidates"][0]["id"],when=self.day,reason="Independent synthetic decision")
        self.w=Workspace(self.w.root)
        fresh=Client(self.w,self.scope)
        row=self.state(fresh,field)
        self.assertEqual(row["status"],"pending")
        self.assertNotIn("value",row)
        self.assertNotIn("pin",row)
        self.assertNotEqual(fresh.call({"action":"check","day":self.day,"pin":self.pins[field]})["status"],"ready")
        self.assertEqual(self.state(fresh,independent)["value"],self.independent)
        b=self.w.broker.stores["private"].read()
        self.assertIn(rid,b.queue)
        self.assertEqual(status(b,self.scope,"proof",self.day)["missing"],[field])
        with self.assertRaisesRegex(Invalid,"acceptance criteria not met"):
            self.owner("submit",expected=self.owner("status")["version"],events=[
                {"id":"finish-proof","op":"task","data":{"task":"proof","phase":"completed",
                 "previous":"begin-proof","confirm":True,"reason":"Cannot use the unresolved rule"}}])

    def test_unscoped_conflict_keeps_entire_receipt_pending(self):
        self.check_unscoped_conflict("The field {} is approved, but the nearby field {} is still unresolved.")

    def test_unscoped_markdown_with_full_width_field_spacing_stays_pending(self):
        self.check_unscoped_conflict(
            "\u5b57\u6bb5\u3000\x60{}\x60 \u5df2\u6838\u51c6\uff0c\u4f46"
            "\u5b57\u6bb5\u3000\x60{}\x60 \u4ecd\u5f85\u5b9a\u3002")

    def check_unscoped_conflict(self, template):
        from memorystrata.client import Client
        from memorystrata.console import Console
        from memorystrata.tasks import status
        from memorystrata.workspace import Workspace

        field, independent=self.old
        self.owner("submit",expected=self.owner("status")["version"],events=[
            {"id":"begin-unscoped","op":"task","data":{"task":"unscoped","phase":"awaiting_evidence",
             "previous":None,"reason":"Track an existing synthetic task",
             "goal":"Use the current access rule","requirements":{field:self.old[field]}}}])
        port=12347
        binding=iter(["9","fixture",str(port),"YES",""])
        Console(self.w,self.scope,ask=lambda _:next(binding),say=lambda _:None).loop()
        self.w=Workspace(self.w.root)
        source=self.root/"unscoped-mixed.txt"
        text=template.format(field,independent)
        source.write_text(text+"\n\n"+self.independent,encoding="utf-8")
        opts={"path":source,"external":"unscoped-mixed"}
        preview=test_partial_review.intake(self.w,self.scope,**opts)
        rid=test_partial_review.intake(self.w,self.scope,approve=preview["approve"],**opts)["receipt"]
        digest=Client(self.w,self.scope,"digest")
        processor=worker.LocalModel(digest,port,5,review_undated=True)
        proposals=[{"anchor":k,"when":"unknown","passage":i}
                   for k,i in ((field,0),(independent,1))]
        calls=[]
        def exchange(_prompt,payload,shape,**_kw):
            stage=shape["json_schema"]["name"]
            calls.append(stage)
            return ({"outcome":"ok","claims":proposals} if stage=="standing_decisions"
                    else {"verdict":"confirmed"})
        processor._exchange=exchange
        result=worker.Worker(digest,processor).step(1)
        self.w=Workspace(self.w.root)
        b=self.w.broker.stores["private"].read()
        self.assertEqual((result,rid in b.queue),({"degraded":1},True))
        self.assertNotIn("partial_candidates",b.queue[rid])
        self.assertFalse([r for r in b.claims.values() if r["receipt"]==rid])
        self.assertEqual(calls,["standing_decisions"])
        self.assertEqual(status(b,self.scope,"unscoped",self.day)["missing"],[field])
        fresh=Client(self.w,self.scope)
        self.assertNotIn("pin",self.state(fresh,field))
        self.assertNotEqual(fresh.call({"action":"check","day":self.day,"pin":self.pins[field]})["status"],"ready")


def load_tests(loader, tests, pattern):
    return unittest.TestSuite((
        loader.loadTestsFromTestCase(StandingDateRoleRegression),
        loader.loadTestsFromTestCase(BoundQualificationRegression),
        loader.loadTestsFromTestCase(ReviewFollowups),
        HeldFieldGitReview("test_unassignable_change_cannot_be_covered_by_older_row_for_same_field"),
        HeldFieldGitReview("test_unscoped_conflict_keeps_entire_receipt_pending"),
        HeldFieldGitReview("test_unscoped_markdown_with_full_width_field_spacing_stays_pending"),
    ))

if __name__ == "__main__":
    unittest.main()
