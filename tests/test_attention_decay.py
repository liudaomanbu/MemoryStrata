"""Synthetic scoped attention contract and unchanged project read boundaries."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.attention import (
    AdoptionEvidence, Candidate, ScopeDecay, Stage, UserMention, View, WakeAudit, WakeSignal,
)
from memorystrata.client import Client
from memorystrata.git_bridge import pinned_snapshot
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config

START = datetime(2032, 1, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def time(days):
    return START + DAY * days


def recorded(memory_id="note", *, when=START, pinned=False, protected=False, scope="trial"):
    return Candidate(scope, memory_id, when, pinned, protected)


def stage(kind, *, memory_id="note", interaction="turn", at=START, evidence=None, scope="trial"):
    return WakeSignal(scope, memory_id, interaction, kind, at, evidence)


class AttentionDecay(unittest.TestCase):
    def setUp(self):
        self.audit = WakeAudit("trial")
        self.policy = ScopeDecay("trial", 4 * DAY, DAY)

    def test_three_observations_are_independent_and_do_not_invent_use(self):
        hit = stage(Stage.RETRIEVED)
        injected = stage(Stage.INJECTED, at=time(1))
        self.assertTrue(self.audit.append(hit))
        self.assertTrue(self.audit.append(injected))
        observed = self.audit.observation("note", "turn")
        self.assertEqual((observed.retrieved, observed.injected), (hit, injected))
        self.assertIsNone(observed.adopted)
        self.assertIsNone(self.audit.observation("note", "unknown-turn").retrieved)
        self.assertAlmostEqual(self.audit.heat(recorded(), now=time(4), policy=self.policy), 0.5)
        with self.assertRaises(Invalid):
            stage(Stage.ADOPTED)
        with self.assertRaises(Invalid):
            stage(Stage.RETRIEVED, evidence=AdoptionEvidence.CONFIRMED_USE)
        adopted = stage(Stage.ADOPTED, at=time(4), evidence=AdoptionEvidence.CONFIRMED_USE)
        self.audit.append(adopted)
        self.assertEqual(self.audit.observation("note", "turn").adopted, adopted)
        self.assertAlmostEqual(self.audit.heat(recorded(), now=time(4), policy=self.policy), 1.5)

    def test_explicit_mention_wakes_without_claiming_adoption_and_deduplicates(self):
        mention = UserMention("trial", "note", "turn", time(2))
        self.audit.append(mention)
        observed = self.audit.observation("note", "turn")
        self.assertEqual(observed.user_mention, mention)
        self.assertIsNone(observed.adopted)
        expected = 0.5 + 2 ** -0.5
        self.assertAlmostEqual(self.audit.heat(recorded(), now=time(4), policy=self.policy), expected)
        adopted = stage(Stage.ADOPTED, at=time(3), evidence=AdoptionEvidence.CONFIRMED_USE)
        self.assertTrue(self.audit.append(adopted))
        self.assertFalse(self.audit.append(adopted))
        self.assertEqual(self.audit.records, (mention, adopted))
        self.assertAlmostEqual(self.audit.heat(recorded(), now=time(4), policy=self.policy), expected)

    def test_scoped_append_only_retry_replay_and_future_cutoff(self):
        hit = stage(Stage.RETRIEVED)
        self.assertTrue(self.audit.append(hit))
        self.assertFalse(self.audit.append(hit))
        with self.assertRaisesRegex(Invalid, "conflicting"):
            self.audit.append(stage(Stage.RETRIEVED, at=time(2)))
        with self.assertRaisesRegex(Invalid, "scope"):
            self.audit.append(stage(Stage.RETRIEVED, scope="another"))
        with self.assertRaisesRegex(Invalid, "scope"):
            self.audit.heat(recorded(scope="another"), now=START, policy=self.policy)
        with self.assertRaisesRegex(Invalid, "scope"):
            self.audit.heat(recorded(), now=START, policy=ScopeDecay("another", DAY, DAY))
        through = self.audit.records
        self.audit.append(stage(Stage.ADOPTED, at=time(7), evidence=AdoptionEvidence.CONFIRMED_USE))
        replica = WakeAudit("trial", self.audit.records)
        self.assertEqual(through, (hit,))
        self.assertEqual(replica.records, self.audit.records)
        self.assertAlmostEqual(replica.heat(recorded(), now=time(4), policy=self.policy), 0.5)

    def test_half_life_pressure_floor_and_policy_validation(self):
        self.assertEqual(self.policy.effective_seconds(3, 3), 4 * DAY.total_seconds())
        self.assertEqual(self.policy.effective_seconds(4, 2), 2 * DAY.total_seconds())
        self.assertEqual(self.policy.effective_seconds(25, 1), DAY.total_seconds())
        for durations in ((DAY, 2 * DAY), (DAY, timedelta(0)), (1, DAY)):
            with self.subTest():
                with self.assertRaisesRegex(Invalid, "half-life"):
                    ScopeDecay("trial", *durations)
        for counts in ((True, 2), (4, -1), (1.0, 1)):
            with self.subTest():
                with self.assertRaisesRegex(Invalid, "counts"):
                    self.policy.effective_seconds(*counts)
        with self.assertRaisesRegex(Invalid, "timezone-aware"):
            recorded(when=datetime(2032, 1, 1))

    def test_pinned_no_decay_protected_can_sink_unknown_not_zero(self):
        protected = recorded("old", protected=True)
        current = recorded("warm", when=time(3))
        pinned = recorded("always", pinned=True)
        unknown = recorded("unknown", when=None)
        rows = (protected, unknown, current, pinned)
        args = {"policy": self.policy, "now": time(4), "recent": 4, "display": 2}
        self.assertEqual(self.audit.heat(pinned, **args), 1.0)
        self.assertAlmostEqual(self.audit.heat(protected, **args), 0.25)
        self.assertIsNone(self.audit.heat(unknown, **args))
        self.assertIsNone(self.audit.heat(recorded(when=time(5)), **args))
        self.assertEqual(self.audit.order(rows, view=View.STARTUP, **args), (pinned, current, protected, unknown))
        self.assertTrue(protected.protected)
        for view in (View.EXACT, View.HISTORY):
            self.assertEqual(self.audit.order(rows, view=view, **args), rows)

    def test_ample_capacity_disabled_order_zero_capacity_and_ties_are_stable(self):
        rows = (recorded("a"), recorded("b"), recorded("c", when=time(2)))
        self.assertEqual(self.audit.order(rows, view=View.STARTUP, now=time(4), recent=3, display=1), rows)
        for display in (0, 3, 4):
            self.assertEqual(self.audit.order(rows, view=View.STARTUP, policy=self.policy,
                                             now=time(4), recent=3, display=display), rows)
        self.assertEqual(self.audit.order(rows, view=View.STARTUP, policy=self.policy,
                                         now=time(4), recent=3, display=1), (rows[2], rows[0], rows[1]))


@unittest.skipUnless(which("git"), "Git required")
class AttentionProjectContract(unittest.TestCase):
    def test_audit_wake_never_publishes_and_public_reads_still_find_history(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root / "synthetic-ledger", default_config("trial"))
        client = Client(w, "trial")
        def admin(action, **args):
            return operate(w, "trial", {"action": action, **args})
        anchor, early, later = "room.color", "2032-01-01", "2032-01-02"

        def record(day, identifier, value):
            response = client.call({"action": "suggest", "id": identifier, "anchor": anchor,
                                    "day": day, "value": value, "text": value})
            draft = admin("review", anchor=anchor, when=day)
            done = admin("decide", anchor=anchor, when=day, choose=response["claim"],
                         ticket=draft["ticket"], reason="Reviewed the fictional record.")
            return admin("receipt", id=done["decision"])["at"]

        historic_cut = record(early, "blue-note", "Blue paint in the test room.")
        record(later, "green-note", "Green paint in the test room.")
        store = w.broker.stores["private"]
        before = pinned_snapshot(store.path)
        version = admin("status")["version"]
        queue = admin("queue")["pending"]
        self.assertEqual(queue, [])
        audit = WakeAudit("trial")
        audit.append(stage(Stage.RETRIEVED, memory_id="blue-note", at=time(1)))
        audit.append(stage(Stage.INJECTED, memory_id="blue-note", at=time(1)))
        audit.append(stage(Stage.ADOPTED, memory_id="green-note", at=time(3),
                           evidence=AdoptionEvidence.CONFIRMED_USE))
        rows = (recorded("blue-note", protected=True), recorded("green-note", when=time(1)))
        args = {"policy": ScopeDecay("trial", 4 * DAY, DAY), "now": time(4),
                "recent": 2, "display": 1}
        self.assertEqual(audit.order(rows, view=View.STARTUP, **args), rows[::-1])
        for view in (View.EXACT, View.HISTORY):
            self.assertEqual(audit.order(rows, view=view, **args), rows)
        fresh = Client(Workspace(w.root), "trial")
        exact = fresh.call({"action": "read", "anchor": anchor, "day": early})
        self.assertEqual(exact["value"], "Blue paint in the test room.")
        self.assertEqual(fresh.call({"action": "check", "pin": exact["pin"], "day": early})["status"], "ready")
        history = fresh.call({"action": "read", "anchor": anchor, "day": later, "known_at": historic_cut})
        self.assertEqual((history["action_status"], history["value"]),
                         ("historical_only", "Blue paint in the test room."))
        self.assertNotIn("pin", history)
        self.assertEqual(pinned_snapshot(store.path), before)
        self.assertEqual(admin("status")["version"], version)
        self.assertEqual(admin("queue")["pending"], queue)
