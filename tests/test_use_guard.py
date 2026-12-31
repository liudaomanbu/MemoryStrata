"""The last recorded decision is not necessarily clear for current use."""
from dataclasses import replace
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.access import Broker, Profile
from memorystrata.client import Client
from memorystrata.journal import Journal
from memorystrata.operator import operate
from memorystrata.recall import Navigator
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_access import ASK, record
from test_journal import DAY, apply, policy, receipt, review

NEXT = "2032-01-02"
LATER = "2032-01-03"
VERIFY = {"status": "pending", "reason": "verify_change"}
VERIFY_READ = {**VERIFY, "action_status": "verify_change"}


@unittest.skipUnless(which("git"), "Git required")
class UseGuard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"vault", default_config("unit"))
        self.c = Client(self.w, "unit")
        self.original = self.propose("east", "East", DAY)
        self.decide(DAY, self.original)
        self.propose("other", "Paint", NEXT, key="banner")

    def propose(self, uid, value, day, grade="reported", key="hall"):
        result = self.c.call({"action": "suggest", "id": uid, "anchor": key, "day": day,
                              "value": value, "text": "Use "+value, "grade": grade})
        return result["claim"]

    def decide(self, day, pick):
        slot = {"anchor": "hall", "when": day}
        draft = operate(self.w, "unit", {"action": "review", **slot})
        operate(self.w, "unit", {"action": "decide", **slot, "ticket": draft["ticket"],
                                  "choose": pick, "reason": "checked venue"})

    def read(self, day=NEXT):
        return self.c.call({"action": "read", "anchor": "hall", "day": day})

    def check(self, answer, day=NEXT):
        return self.c.call({"action": "check", "pin": answer["pin"], "day": day})

    def test_new_reader_cannot_use_old_booking_while_change_is_unresolved(self):
        old = self.read()
        self.assertEqual(self.check(old), {"status": "ready"})
        raw = self.c.call({"action": "capture", "id": "move", "text": "Use West"})
        self.assertEqual(self.read()["status"], "pending")
        self.c.call({"action": "assess", "level": "private", "id": "proposal", "outcome": "ok",
                     "receipt": raw["receipt"], "claims": [{"anchor": "hall", "when": NEXT,
                     "id": "second", "grade": "reported", "value": "West", "fragment": "Use West"}]})
        self.assertEqual(self.check(old)["status"], "pending")
        self.c = Client(Workspace(self.w.root), "unit")
        answer = self.read()
        self.assertEqual(answer, VERIFY_READ)
        # A caller looking only at the primary status also stops; no old
        # value or new proof is present for it to use.
        self.assertFalse(answer.get("status") == "ready")
        self.assertNotIn("value", answer)
        self.assertNotIn("pin", answer)
        self.assertEqual(self.check(self.read(DAY), DAY), {"status": "ready"})
        for action in ("start", "recall"):
            result = self.c.call({"action": action, "day": NEXT, "required": ["hall"]})
            self.assertEqual(result, VERIFY_READ)
            self.assertNotIn("East", str(result))
            self.assertNotIn("West", str(result))
            self.assertNotIn(raw["receipt"], str(result))
        for term in ("West", "East"):
            self.assertFalse(self.c.call({"action": "recall", "day": NEXT, "query": term})["items"])
        self.assertEqual(self.c.call({"action": "reflect", "day": NEXT, "anchors": ["hall"]}), VERIFY)
        self.decide(NEXT, "second")
        self.assertNotEqual(self.check(old)["status"], "ready")
        self.assertEqual(self.read()["value"], "West")
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.assertEqual(self.read(DAY)["value"], "East")

    def test_same_day_correction_and_restatement_after_review(self):
        self.propose("guess", "Basement", DAY, "inferred")
        self.propose("copy", "East", DAY)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.propose("move", "South", DAY, "direct")
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(DAY, self.original)
        self.propose("again", "South", DAY)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.assertFalse(operate(self.w, "unit", {"action": "queue"})["new_evidence"])

    def test_temporary_denial_is_visible_to_operator(self):
        raw = self.c.call({"action": "capture", "id": "pause", "text": "Not East until Friday"})
        claim = {"id": "exception", "anchor": "hall", "when": DAY, "until": LATER,
                 "grade": "reported", "value": "East", "direction": "against",
                 "fragment": "Not East until Friday"}
        self.c.call({"action": "assess", "level": "private", "id": "no-east", "outcome": "ok",
                     "receipt": raw["receipt"], "claims": [claim]})
        self.assertEqual(self.read(), VERIFY_READ)
        self.assertEqual(self.check(self.read(LATER), LATER), {"status": "ready"})
        queue = operate(self.w, "unit", {"action": "queue"})
        self.assertIn({"anchor": "hall", "when": DAY}, queue["new_evidence"])
        self.decide(DAY, self.original)
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_rejection_and_withdrawal(self):
        self.propose("move", "West", NEXT)
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(NEXT, None)
        self.propose("copy", "West", NEXT)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        claim = self.propose("another", "South", NEXT)
        self.assertEqual(self.read(), VERIFY_READ)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "undo", "claims": [claim],
                                 "reason": "not supported", "expected": version})
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_undated_standing_change_is_reviewable_but_not_executable(self):
        unknown = self.propose("undated-move", "West", "unknown")
        answer = self.read()
        self.assertEqual(answer, VERIFY_READ)
        self.assertNotIn("value", answer)
        self.assertNotIn("pin", answer)
        self.assertNotIn("West", str(answer))
        self.assertFalse(self.c.call({"action": "recall", "day": NEXT, "query": "West"})["items"])
        self.assertIn({"anchor": "hall", "when": "unknown"}, operate(self.w, "unit",
                      {"action": "queue"})["candidates"])
        with self.assertRaises(Invalid):
            self.decide("unknown", unknown)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "withdraw-undated", "claims": [unknown],
                                 "reason": "found written effective date", "expected": version})
        dated = self.propose("dated-move", "West", NEXT)
        self.decide(NEXT, dated)
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["value"], "West")
        self.assertEqual(self.check(self.read(NEXT)), {"status": "ready"})

    def test_undated_stop_blocks_old_value_until_dated_and_decided(self):
        old = self.read()
        self.assertEqual(self.check(old), {"status": "ready"})
        raw = self.c.call({"action": "capture", "id": "stop-source",
                           "text": "Stop using the east hall."})
        stop = {"id": "unknown-stop", "anchor": "hall", "when": "unknown",
                "grade": "reported", "kind": "stop",
                "fragment": "Stop using the east hall."}
        self.c.call({"action": "assess", "level": "private", "id": "stop-assessment",
                     "outcome": "ok", "receipt": raw["receipt"], "claims": [stop]})
        self.assertEqual(self.check(old), {"status": "pending"})

        for action in ("read", "start", "recall", "reflect"):
            if action == "read":
                result = self.read()
            elif action == "reflect":
                result = self.c.call({"action": action, "day": NEXT, "anchors": ["hall"]})
            else:
                result = self.c.call({"action": action, "day": NEXT, "required": ["hall"]})
            with self.subTest(action=action):
                self.assertEqual(result, VERIFY_READ if action != "reflect" else VERIFY)
                self.assertNotIn("East", str(result))

        date_review = operate(self.w, "unit", {"action": "review", "anchor": "hall", "when": "unknown"})
        dated = operate(self.w, "unit", {"action": "date-candidate", "anchor": "hall",
                                           "claim": stop["id"], "when": NEXT,
                                           "ticket": date_review["ticket"],
                                           "reason": "Verified the written stop date."})
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT), VERIFY_READ)
        decision = operate(self.w, "unit", {"action": "review", "anchor": "hall", "when": NEXT})
        self.assertEqual(operate(self.w, "unit", {"action": "decide", "anchor": "hall", "when": NEXT,
                                                   "ticket": decision["ticket"],
                                                   "choose": dated["claim"],
                                                   "reason": "Approved the verified stop boundary."})["status"], "recorded")
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["status"], "absent")
        self.assertEqual(self.read(LATER)["status"], "absent")

    def test_withdrawing_undated_stop_restores_previous_value(self):
        raw = self.c.call({"action": "capture", "id": "withdraw-stop-source",
                           "text": "Stop using the east hall."})
        stop = {"id": "withdraw-stop", "anchor": "hall", "when": "unknown",
                "grade": "reported", "kind": "stop",
                "fragment": "Stop using the east hall."}
        self.c.call({"action": "assess", "level": "private", "id": "withdraw-stop-assessment",
                     "outcome": "ok", "receipt": raw["receipt"], "claims": [stop]})
        self.assertEqual(self.read(), VERIFY_READ)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "withdraw-stop-event",
                                  "claims": [stop["id"]], "reason": "The stop was recorded in error.",
                                  "expected": version})
        self.assertEqual(self.read()["value"], "East")
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_cross_partition_access_before_signal(self):
        paths = {k: self.root/(k+".git") for k in ("private", "sensitive")}
        Journal.create(paths["private"], "private").commit(record("a", "East", DAY))
        Journal.create(paths["sensitive"], "sensitive").commit(receipt("b", "West", when=NEXT))
        g = Broker(paths, {"unit": "private"}, policy="r1", admitted=True)
        p = Profile("agent", "small", "sandbox", ("unit",))
        low = g.issue(p)
        self.assertEqual(g.read(low, "unit", "channel", NEXT), ASK)
        self.assertFalse(Navigator(g).recall(low, "unit", NEXT)["items"])
        self.assertEqual(low.taint, "public")
        high = g.issue(replace(p, model_limit="sensitive", clearance="sensitive",
                               environment_limit="sensitive", automatic="sensitive"))
        self.assertEqual(Navigator(g).reflect(high, "unit", NEXT, ["channel"]), VERIFY)
        self.assertEqual(high.taint, "sensitive")
        row = g.read(high, "unit", "channel", NEXT)
        self.assertEqual(row, VERIFY_READ)
        self.assertNotIn("West", str(row))
        self.assertNotIn("East", str(row))
        self.assertEqual(high.taint, "sensitive")

    def test_owner_dates_a_proposal_without_retyping_or_auto_approving(self):
        claim = self.propose("old-date-unset", "West", "unknown")
        admin = lambda action, **p: operate(self.w, "unit", {"action": action, **p})
        slot = {"anchor": "hall", "when": "unknown"}
        seen = admin("review", **slot)
        draft = {"anchor": "hall", "when": NEXT, "claim": claim, "ticket": seen["ticket"],
                 "reason": "Read the signed schedule; effective 2 January"}
        self.assertEqual(self.c.call({"action":"date-candidate", **draft}), {"status":"denied"})
        with self.assertRaises(Invalid):
            admin("date-candidate", **{**draft, "when": "tomorrow"})
        self.propose("concurrent", "More", NEXT, key="other")
        with self.assertRaisesRegex(Invalid, "stale"):
            admin("date-candidate", **draft)
        draft["ticket"] = admin("review", **slot)["ticket"]
        journal = self.w.broker.stores["private"]
        before = journal.read()
        original_rid = before.claims[claim]["receipt"]
        dated = admin("date-candidate", **draft)
        self.assertEqual(dated["status"], "dated_candidate")
        self.assertEqual(admin("date-candidate", **draft), {**dated, "status": "already_dated"})
        with self.assertRaises(Invalid):
            admin("date-candidate", **{**draft, "reason": "a different reason cannot reuse confirmation"})
        replayed = journal.read()
        self.assertEqual(replayed.version, before.version+3)
        self.assertEqual(replayed.events[original_rid], before.events[original_rid])
        self.assertEqual(replayed.raw[dated["receipt"]]["trace"], before.raw[original_rid]["trace"])
        self.assertIn(original_rid, replayed.raw[dated["receipt"]]["text"])
        self.assertIn(draft["reason"], replayed.raw[dated["receipt"]]["text"])
        self.assertIn(claim, replayed.removed)
        self.assertEqual(replayed.claims[dated["claim"]]["fragment"], before.claims[claim]["fragment"])
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(NEXT, dated["claim"])
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["value"], "West")


class Applicability(unittest.TestCase):
    def flagged(self, rows, day=NEXT):
        b = apply(rows)
        answer = b.query("unit", "channel", day)
        self.assertEqual(answer["status"], "ready")
        confirmed = b.effective(("unit", "channel", answer["from"]))
        return b.requires_verification("unit", "channel", day, confirmed)

    def test_timing_and_polarity(self):
        base = record("a", "East", DAY)
        for expected, value, args in (
                (True, "East", {"direction": "against"}),
                (False, "West", {"direction": "against"}),
                (True, None, {"kind": "stop"}),
                (True, None, {"when": "unknown", "kind": "stop"}),
                (True, "West", {"kind": "event"}),
                (False, "West", {"when": LATER}),
                (True, "West", {"when": "unknown"}),
                (False, "East", {"when": "unknown"}),
                (False, "West", {"when": "unknown", "kind": "event"}),
                (False, "West", {"anchor": "posters"}),
                (False, "East", {})):
            with self.subTest(value=value, args=args):
                self.assertEqual(self.flagged(base+receipt("b", value, **{"when": NEXT, **args})), expected)
        short = receipt("b", "West", when=NEXT)
        short[1]["data"]["claims"][0]["until"] = LATER
        self.assertTrue(self.flagged(base+short))
        self.assertFalse(self.flagged(base+short, LATER))
        self.assertFalse(self.flagged(base+receipt("b", "West", kind="event", when=NEXT), LATER))
        self.assertFalse(self.flagged(base+short+record("c", "East", LATER), LATER))

    def test_calibration_review_and_checked_denial(self):
        base = policy(threshold=.9)+record("a", "A", DAY)
        self.assertFalse(self.flagged(base+receipt("b", "B", when=NEXT)))
        self.assertTrue(self.flagged(base+receipt("b", "B", when=NEXT, checked=True)))
        self.assertTrue(self.flagged(base+receipt("b", "A", direction="against", when=NEXT, checked=True)))
        self.assertTrue(self.flagged(base+receipt("c", "Other", when=NEXT)))
        denial = receipt("b", "A", direction="against", when=NEXT)
        self.assertFalse(self.flagged(base+denial))
        self.assertTrue(self.flagged(policy()+record("a", "A", DAY)+denial))
        self.assertTrue(self.flagged(policy(threshold=None)+record("a", "A", DAY)+denial))
        base = record("a", "East", DAY)+receipt("b", "West", when=NEXT)
        self.assertFalse(self.flagged(base+[review(None, ["b"], when=NEXT)]))
        self.assertTrue(self.flagged(base+[review(None, ["b"], when=NEXT)]
                                     +receipt("c", "East", when=NEXT, direction="against")))
