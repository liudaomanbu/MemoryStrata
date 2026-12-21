"""Defensive tests of the opt-in owner nomination contract on fictional ledgers."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.git_bridge import pinned_snapshot
from memorystrata.operator import operate
from memorystrata.wire import Invalid, Reuse, Stale
from memorystrata.workspace import Workspace, default_config


SCOPE = "trial"
FIELD = "trial.channel"
DAY = "2040-06-02"
INSTANT = DAY + "T05:30:02Z"
ORIGINAL = "From June 2 for the fictional trial, use cedar in the mock room only."
VALUE = "Use cedar in the mock room only."
DATE_REASON = "Checked the date against the fictional schedule."
DECISION_REASON = "Reviewed the selected value and exception against the fictional source."


@unittest.skipUnless(which("git"), "Git required")
class OwnerReviewGuard(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = default_config(SCOPE)
        self.cfg["scopes"]["another-trial"] = "private"
        self.w = Workspace.create(self.lab / "vault", self.cfg)

    def op(self, action, *, scope=SCOPE, **data):
        return operate(self.w, scope, {"action": action, **data})

    def book(self):
        return self.w.broker.stores["private"].read()

    def checkpoint(self):
        return pinned_snapshot(self.w.paths["private"])

    def reject(self, error, action, **args):
        before = self.checkpoint()
        with self.assertRaises(error):
            self.op(action, **args)
        self.assertEqual(self.checkpoint(), before)

    def reserve(self, ident, field=FIELD, scope=SCOPE, value=VALUE):
        self.op("owner-intake-capture", scope=scope, id=ident, anchor=field, source=ORIGINAL,
                value=value, rationale="Draft of an explicitly limited fictional instruction.")

    def nominate(self, ident="first", *, field=FIELD, scope=SCOPE, value=VALUE):
        self.reserve(ident, field, scope, value)
        view = self.op("owner-intake-view", scope=scope, receipt=ident)
        self.op("owner-intake-review", scope=scope, receipt=ident, choice="nominate",
                ticket=view["ticket"], reason="Compared the draft to the original notice.")
        return next(row["id"] for row in self.book().claims.values() if row["receipt"] == ident)

    def view(self, when, *, field=FIELD, scope=SCOPE):
        return self.op("review", anchor=field, when=when, scope=scope, owner_nomination=True)

    def date_args(self, selected, view=None, when=DAY):
        view = view or self.view("unknown")
        return {"anchor": view["anchor"], "claim": selected, "when": when,
                "reason": DATE_REASON, "ticket": view["ticket"], "guard_version": view["version"]}

    def decision_args(self, selected, view=None, when=DAY):
        view = view or self.view(when)
        return {"anchor": view["anchor"], "choose": selected, "when": when,
                "reason": DECISION_REASON, "ticket": view["ticket"], "guard_version": view["version"]}

    def stage(self, stage):
        selected = self.nominate()
        if stage == "date":
            return "date-candidate", self.date_args(selected)
        dated = self.op("date-candidate", **self.date_args(selected))
        return "decide", self.decision_args(dated["claim"])

    def test_date_then_reopened_decision_keeps_two_stages_and_no_duplicate(self):
        selected = self.nominate()
        alternate = self.nominate("alternate")
        self.reserve("pending-separate-task", "separate.channel")
        draft = self.view("unknown")
        self.assertEqual(draft["stage"], "date")
        self.assertCountEqual(draft["eligible"], [selected, alternate])
        self.assertNotEqual(self.book().query(SCOPE, FIELD, DAY)["status"], "ready")
        args = self.date_args(selected, draft, INSTANT)
        dated = self.op("date-candidate", **args)
        self.assertEqual(dated["status"], "dated_candidate")
        self.assertNotEqual(self.book().query(SCOPE, FIELD, INSTANT)["status"], "ready")
        between = self.checkpoint()
        self.assertEqual(self.op("date-candidate", **args)["status"], "already_dated")
        self.assertEqual(self.checkpoint(), between)
        self.reject(Reuse, "date-candidate", **{**args, "reason": "Different synthetic reason."})
        self.w = Workspace(self.w.root)
        reviewed = self.view(INSTANT)
        self.assertEqual((reviewed["stage"], reviewed["eligible"]), ("decide", [dated["claim"]]))
        final = self.decision_args(dated["claim"], reviewed, INSTANT)
        self.assertEqual(self.op("decide", **final)["status"], "recorded")
        after = self.checkpoint()
        self.assertEqual(self.op("decide", **final)["status"], "already_recorded")
        self.assertEqual(self.checkpoint(), after)
        self.reject(Invalid, "decide", **{**final, "reason": "Different synthetic decision."})
        book = self.book()
        self.assertNotEqual(book.query(SCOPE, FIELD, DAY+"T05:30:01Z")["status"], "ready")
        self.assertEqual(book.query(SCOPE, FIELD, INSTANT)["value"], VALUE)
        self.assertEqual(book.zones[SCOPE, FIELD], "UTC")
        self.assertEqual(book.raw["first"]["text"], ORIGINAL)
        self.assertEqual(book.raw[dated["receipt"]]["owner_source"], "first")
        self.assertEqual(book.query(SCOPE, "separate.channel", INSTANT)["status"], "pending")
        self.assertIn(alternate, book.effective((SCOPE, FIELD, "unknown"))["active"])

    def test_view_epoch_is_checked_by_both_commands(self):
        for stage in ("date", "decide"):
            with self.subTest(stage=stage):
                self.w = Workspace.create(self.lab / stage, self.cfg)
                action, args = self.stage(stage)
                version, policy = self.book().version, self.w.policy
                self.assertTrue(self.w.rotate_context(SCOPE))
                self.reject(Invalid, action, **args)
                self.w = Workspace(self.w.root)
                self.assertEqual((self.book().version, self.w.policy), (version, policy))
                self.reject(Invalid, action, **args)

    def test_both_guarded_commands_reject_a_generation_changed_before_commit(self):
        for stage in ("date", "decide"):
            with self.subTest(stage=stage):
                self.w = Workspace.create(self.lab / stage, self.cfg)
                action, args = self.stage(stage)
                entry = "owner_reserved" if stage == "date" else "owner"
                commit = getattr(self.w, entry)
                reviewed_authority = self.w.owner_authority(SCOPE)
                version, policy = self.book().version, self.w.policy

                def verify_forwarding(*pos, **kw):
                    self.assertEqual(kw["expected_authority"], reviewed_authority)
                    self.assertEqual(kw["expected"], version)
                    separate_owner = Workspace(self.w.root)
                    self.assertTrue(separate_owner.rotate_context(SCOPE))
                    return commit(*pos, **kw)

                with patch.object(self.w, entry, side_effect=verify_forwarding) as boundary:
                    self.reject(Stale, action, **args)
                    self.assertEqual(boundary.call_count, 1)
                self.w = Workspace(self.w.root)
                self.assertEqual((self.book().version, self.w.policy), (version, policy))
                view = self.view("unknown" if stage == "date" else DAY)
                args.update(ticket=view["ticket"], guard_version=view["version"])
                result = self.op(action, **args)
                self.assertEqual(result["status"], "dated_candidate" if stage == "date" else "recorded")
                self.assertEqual(self.book().version, version + 1)

    def test_same_date_acceptance_selects_only_the_new_owner_correction(self):
        original = self.op("date-candidate", **self.date_args(self.nominate()))
        accepted = self.op("decide", **self.decision_args(original["claim"]))
        self.reject(Invalid, "review", anchor=FIELD, when=DAY, owner_nomination=True)

        def add(ident, value):
            return self.op("date-candidate", **self.date_args(self.nominate(ident, value=value)))

        same = add("equivalent", VALUE)
        self.assertEqual(self.op("queue")["new_evidence"], [])
        self.reject(Invalid, "review", anchor=FIELD, when=DAY, owner_nomination=True)

        c = Client(self.w, SCOPE)
        self.addCleanup(c.close)
        ordinary = c.call({"action":"suggest", "anchor": FIELD, "id":"ordinary",
                           "value":"Use elm in the mock room.", "text":"Use elm in the mock room.", "day": DAY})
        self.assertEqual(ordinary["status"], "assessed")
        self.assertEqual(self.op("queue")["new_evidence"], [{"anchor": FIELD, "when": DAY}])
        self.reject(Invalid, "review", anchor=FIELD, when=DAY, owner_nomination=True)

        maple = "Use maple in the mock room only."
        withdrawn = add("will-be-withdrawn", maple)
        self.assertEqual(self.view(DAY)["eligible"], [withdrawn["claim"]])
        self.op("withdraw", id="withdrawn", claims=[withdrawn["claim"]],
                reason="The preliminary fictional notice was withdrawn.", expected=self.book().version)
        self.reject(Invalid, "review", anchor=FIELD, when=DAY, owner_nomination=True)

        correction = add("actual-correction", maple)
        self.w = Workspace(self.w.root)
        prior = self.view(DAY)
        self.assertEqual(prior["eligible"], [correction["claim"]])
        self.assertEqual(prior["prior_decision"]["id"], accepted["decision"])
        self.assertCountEqual([row["id"] for row in prior["claims"]],
                              [original["claim"], same["claim"], ordinary["claim"],
                               withdrawn["claim"], correction["claim"]])
        self.assertEqual(self.book().query(SCOPE, FIELD, DAY)["value"], VALUE)
        self.reject(Invalid, "decide", **self.decision_args(ordinary["claim"], prior))
        self.assertEqual(self.op("decide", **self.decision_args(correction["claim"], prior))
                         ["status"], "recorded")
        self.assertEqual(self.book().query(SCOPE, FIELD, DAY)["value"], maple)
        self.assertEqual(self.op("queue")["new_evidence"], [])
        self.reject(Invalid, "review", anchor=FIELD, when=DAY, owner_nomination=True)

    def test_no_cross_field_scope_or_ledger_review(self):
        selected = self.nominate()
        self.nominate("second", field="other.channel")
        self.nominate("third", scope="another-trial")
        args = self.date_args(selected)
        self.reject(Invalid, "date-candidate", **{**args, "anchor": "other.channel"})
        self.reject(Invalid, "date-candidate", scope="another-trial", **args)
        dated = self.op("date-candidate", **args)
        final = self.decision_args(dated["claim"])
        original_workspace = self.w
        self.w = Workspace.create(self.lab / "different", self.cfg)
        other_nomination = self.nominate()
        self.assertEqual(other_nomination, selected)
        self.reject(Invalid, "date-candidate", **args)
        other_date = self.op("date-candidate", **self.date_args(other_nomination))
        self.reject(Invalid, "decide", **{**final, "choose": other_date["claim"]})
        self.w = original_workspace
        self.reject(Invalid, "decide", scope="another-trial", **final)
        self.reject(Invalid, "decide", **{**final, "anchor":"other.channel"})

    def test_reject_stale_version_and_pause_in_both_paths(self):
        for stage in ("date", "decide"):
            with self.subTest(stage=stage):
                self.w = Workspace.create(self.lab / stage, self.cfg)
                action, args = self.stage(stage)
                self.reserve("other-unrelated", "unrelated.channel")
                self.reject(Stale, action, **args)
                view = self.view("unknown" if stage == "date" else DAY)
                args.update(ticket=view["ticket"], guard_version=view["version"])
                self.w = self.w.change(paused=True)
                self.reject(Invalid, action, **args)

    def test_reject_cross_stage_choices_and_legacy_fallback(self):
        claim = self.nominate()
        alternate = self.nominate("second")
        args = self.date_args(claim)
        legacy = {k: v for k, v in args.items() if k != "guard_version"}
        self.reject(Invalid, "date-candidate", **legacy)
        dated = self.op("date-candidate", **args)
        self.reject(Invalid, "date-candidate", **legacy)
        final = self.decision_args(dated["claim"])
        self.reject(Invalid, "decide", **{**final, "choose": alternate})
        self.reject(Invalid, "decide", **{**final, "choose": None})
        self.reject(Invalid, "decide", **{**final, "ticket": args["ticket"]})
        self.reject(Invalid, "date-candidate",
                    **{**self.date_args(alternate), "ticket": final["ticket"]})
        legacy = {k: v for k, v in final.items() if k != "guard_version"}
        self.reject(Invalid, "decide", **legacy)
        self.op("decide", **final)
        self.reject(Invalid, "decide", **legacy)

    def test_legacy_admin_request_still_operates_with_ordinary_ticket(self):
        claim = self.nominate()
        review = self.op("review", anchor=FIELD, when="unknown")
        self.assertNotIn("stage", review)
        self.assertNotEqual(review["ticket"], self.view("unknown")["ticket"])
        dated = self.op("date-candidate", anchor=FIELD, claim=claim, when=DAY,
                        ticket=review["ticket"], reason=DATE_REASON)
        review = self.op("review", anchor=FIELD, when=DAY)
        self.assertEqual(self.op("decide", anchor=FIELD, when=DAY, choose=dated["claim"],
                                 ticket=review["ticket"], reason=DECISION_REASON)["status"], "recorded")
