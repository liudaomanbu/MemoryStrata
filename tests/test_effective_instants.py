"""Synthetic intraday changes keep known time distinct from real time."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.ledger import effective_time
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, receipt, review, moment

EARLY = DAY+"T06:30:56Z"
LATE = DAY+"T13:10:02Z"
BEFORE_CHANGE = DAY+"T13:10:01Z"
NOON = DAY+"T12:00:00Z"


@unittest.skipUnless(which("git"), "Git required")
class EffectiveInstants(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.w = Workspace.create(Path(tmp)/"vault", default_config("unit"))
        self.store = self.w.broker.stores["private"]
        self.c = Client(self.w, "unit")

    def read(self, when, **rest):
        return self.c.call({"action": "read", "anchor": "channel", "day": when, **rest})

    def test_intraday_switch_and_original_knowledge_view(self):
        self.store.commit(receipt("old", "old", when=EARLY, day=2)
                          +[review("old", ["old"], uid="pick-old", when=EARLY, day=2)])
        old = self.read(LATE)
        self.assertEqual(old["value"], "old")
        self.assertEqual(self.read(DAY), {"status": "pending", "reason": "time_precision_required"})
        self.assertEqual(self.read(DAY+"T06:30:55Z")["status"], "absent")
        self.assertEqual(self.read(EARLY)["value"], "old")
        self.store.commit(receipt("future", "new", when=LATE, day=3))
        self.assertEqual(self.c.call({"action": "check", "day": LATE, "pin": old["pin"]}), {"status": "pending"})
        self.assertEqual(self.read(BEFORE_CHANGE)["value"], "old")
        challenge = self.read(LATE)
        self.assertEqual((challenge["value"], challenge["action_status"]), ("old", "verify_change"))
        self.assertEqual(self.c.call({"action": "check", "day": LATE, "pin": challenge["pin"]}),
                         {"status": "pending", "reason": "verify_change"})
        self.store.commit([review("future", ["future"], uid="pick-new", when=LATE, day=3)])
        self.assertEqual(self.read(BEFORE_CHANGE)["until"], LATE)
        self.assertEqual(self.read(LATE)["value"], "new")
        self.assertEqual(self.read("2032-01-02")["value"], "new")
        self.assertEqual(self.read(LATE, known_at=moment(2))["value"], "old")
        self.assertNotIn("pin", self.read(LATE, known_at=moment(2)))
        self.assertEqual(self.c.call({"action": "start", "day": LATE, "required": ["channel"]})
                         ["items"][0]["value"], "new")
        self.assertEqual(self.c.call({"action": "start", "day": DAY, "required": ["channel"]}),
                         {"status": "pending", "reason": "time_precision_required"})

    def test_coarse_day_cannot_claim_a_precise_instant(self):
        self.store.commit(receipt("coarse", "prior")+[review("coarse", ["coarse"])])
        self.assertEqual(self.read(DAY)["value"], "prior")
        self.assertEqual(self.read(NOON), {"status": "pending", "reason": "time_precision_required"})
        self.assertEqual(self.read("2032-01-02T00:00:00Z")["value"], "prior")

    def test_exact_event_is_not_day_long_and_bad_clocks_are_refused(self):
        facts = receipt("firing", "event", when=EARLY, kind="event")
        self.store.commit(facts+[review("firing", ["firing"], when=EARLY)])
        self.assertEqual(self.read(EARLY)["until"], DAY+"T06:30:57Z")
        self.assertEqual(self.read(DAY+"T06:30:57Z")["status"], "absent")
        self.assertFalse(effective_time("2032-01-01T13:10:02+08:00"))
        self.assertFalse(effective_time("2032-01-01T13:10:02.123Z"))
        self.assertFalse(effective_time("2032-02-30T15:10:02Z"))

    def test_task_acceptance_uses_and_replays_the_actual_publication_second(self):
        def dated(events, utc_time):
            return [{**e, "at": DAY+"T"+utc_time+"Z"} for e in events]

        def state(uid, phase, prev=None, **data):
            return {"id": uid, "op": "task", "scope": "unit", "data": {
                "task": "switch", "phase": phase, "previous": prev, "reason": "synthetic checked clock", **data}}

        self.store.commit(dated(receipt("old", "old", when=EARLY)
                                +[review("old", ["old"], uid="pick-old", when=EARLY)]
                                +[state("begin", "active", goal="check", requirements={"channel": "old"})],
                                "08:00:00"))
        done = dated([state("finish", "completed", "begin", confirm=True)], "08:15:00")
        original = self.store.commit(done, expected=4)
        self.assertEqual(original, self.store.commit(done, expected=4))
        b = self.store.read()
        self.assertEqual(b.events["finish"]["data"]["acceptance_clock"], "utc-second-v1")
        opts = {"action": "tasks", "day": DAY+"T09:00:00Z", "level": "private", "task": "switch"}
        self.assertEqual(self.c.call(opts)["items"][0]["effective_phase"], "completed")
        self.store.commit(dated(receipt("new-partial", "new", when=LATE), "14:00:00"))
        self.assertEqual(self.c.call({**opts, "day": DAY+"T14:01:00Z"})["items"][0]["effective_phase"],
                         "awaiting_evidence")

    def test_owner_can_record_a_separate_checked_time_then_decide_value(self):
        self.store.commit(receipt("undated", "stays private", when="unknown"))
        before = self.store.read()
        def owner(action, **data):
            return operate(self.w, "unit", {"action": action, **data})
        selected = owner("review", anchor="channel", when="unknown")
        with patch("memorystrata.operator.utc", return_value=moment(7)):
            picked = owner("date-candidate", when=EARLY, anchor="channel", claim="undated",
                           reason="Independently checked the signed notice.", ticket=selected["ticket"])
        self.assertEqual(self.read(EARLY)["status"], "absent")
        after = self.store.read()
        self.assertEqual(after.events["raw-undated"], before.events["raw-undated"])
        self.assertIn(EARLY, after.claims[picked["claim"]]["fragment"])
        self.store.commit([review(picked["claim"], [picked["claim"]], when=EARLY, day=22)])
        self.assertEqual(self.read(EARLY)["value"], "stays private")

    def test_unattested_or_non_utc_precise_claim_does_not_mutate_ledger(self):
        facts = receipt("ungrounded", "not checked", when=LATE)
        facts[0]["data"]["text"] = "The actual source has no UTC timestamp."
        facts[1]["data"]["claims"][0]["fragment"] = facts[0]["data"]["text"]
        with self.assertRaisesRegex(Invalid, "explicit UTC timestamp"):
            self.store.commit(facts)
        self.assertEqual(self.store.read().version, 0)
        facts = receipt("prefix", "not checked", when=LATE)
        facts[0]["data"]["text"] = f"Notice {LATE}edition. Unchecked time.\nFull time elsewhere: {LATE}."
        facts[1]["data"]["claims"][0]["fragment"] = facts[0]["data"]["text"].split("\n")[0]
        with self.assertRaisesRegex(Invalid, "explicit UTC timestamp"):
            self.store.commit(facts)
        self.assertEqual(self.store.read().version, 0)
        facts = receipt("zone", "cannot assume UTC", when=LATE)
        facts[0]["data"]["timezone"] = "America/New_York"
        with self.assertRaisesRegex(Invalid, "UTC timestamp"):
            self.store.commit(facts)
        self.assertEqual(self.store.read().version, 0)
