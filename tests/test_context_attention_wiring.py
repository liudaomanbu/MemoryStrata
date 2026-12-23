"""Layer-1 wiring using fictional Git workspaces and separately observed signals."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.attention import Stage, WakeAudit
from memorystrata.client import Client
from memorystrata.context import _evidence, mount_start
from memorystrata.ledger import instant
from memorystrata.git_bridge import pinned_snapshot
from memorystrata.workspace import Workspace, default_config
from test_journal import event, receipt, review


@unittest.skipUnless(which("git"), "requires Git")
class ContextAttention(unittest.TestCase):
    def build(self, *, nav=None):
        cfg = default_config("unit")
        cfg["navigation"] = {"unit": nav if nav is not None else
                             {"half_life": 4, "protected": ["old"], "pinned": ["pinned"]}}
        work = Workspace.create(Path(self.enterContext(TemporaryDirectory())) / "synthetic", cfg)
        events = []
        for key, day in (("old", 1), ("pinned", 1), ("warm", 8)):
            events += receipt(key, key, when="2032-01-01", anchor=key, day=day)
            events.append(review(key, [key], anchor=key, uid="review-" + key, day=day))
        work.owner("private", events, expected=0)
        return Client(work, "unit")

    def start(self, c, **args):
        result = c.call({"action": "start", "day": "2032-01-10", **args})
        self.assertEqual(result["status"], "selected")
        return result

    def anchors(self, result):
        return [i["anchor"] for i in result["items"]]

    def test_rank_only_under_pressure_no_fact_or_queue_writes(self):
        c = self.build()
        store = c.gate.stores["private"]
        before = pinned_snapshot(store.path)
        self.assertEqual(self.anchors(self.start(c)), ["pinned", "old", "warm"])
        tight = self.start(c, lines=3)
        self.assertEqual(self.anchors(tight), ["pinned", "warm"])
        self.assertTrue(tight["truncated"])
        self.assertEqual(self.anchors(self.start(c, required=["old"], lines=3)), ["old", "pinned"])
        exact = c.call({"action": "read", "anchor": "old", "day": "2032-01-10"})
        self.assertEqual(exact["value"], "old")
        historic = c.call({"action": "read", "anchor": "old", "day": "2032-01-10",
                           "known_at": "2032-01-05T00:00:00Z"})
        self.assertEqual(historic["value"], "old")
        self.assertEqual((pinned_snapshot(store.path), store.read().queue), (before, {}))

    def test_absent_policy_and_bytes_only_pressure(self):
        c = self.build(nav={"pinned": ["pinned"], "protected": ["old"]})
        self.assertEqual(self.anchors(self.start(c, lines=3)), ["pinned", "old"])
        c = self.build()
        tight = self.start(c, lines=3)
        by_bytes = self.start(c, budget=tight["bytes"] + 8)
        self.assertEqual(self.anchors(by_bytes), ["pinned", "warm"])
        self.assertTrue(by_bytes["truncated"])

    def test_live_retrieval_does_not_assert_injection_or_adoption(self):
        c = self.build()
        result = self.start(c, lines=2)
        token = result["snapshot"]
        hits = WakeAudit("unit", c.session.snapshots[token][-1])
        self.assertEqual(self.anchors(result), ["pinned"])
        for key in ("old", "warm", "pinned"):
            observed = hits.observation(key, token)
            self.assertIs(observed.retrieved.stage, Stage.RETRIEVED)
            self.assertIsNone(observed.injected)
            self.assertIsNone(observed.adopted)
        self.assertIsNone(hits.observation("absent", token).retrieved)
        c.close()
        self.assertFalse(c.session.snapshots)

    def test_published_feedback_replays_separate_stages_only_real_use_wakes(self):
        c = self.build()
        store = c.gate.stores["private"]
        def signal(i, stage, turn):
            return event("obs-" + str(i), "signal", 10, anchor="old", interaction=turn,
                         stage=stage, reference=2)
        c.w.owner("private", [signal(1, "hit", "a"), signal(2, "injected", "a"),
                              signal(3, "unknown", "a")], expected=store.read().version)
        self.assertEqual(self.anchors(self.start(c, lines=3)), ["pinned", "warm"])
        c.w.owner("private", [signal(4, "adopted", "b"), signal(5, "adopted", "b"),
                              signal(6, "mentioned", "b")], expected=store.read().version)
        before = pinned_snapshot(store.path)
        self.assertEqual(self.anchors(self.start(c, lines=3)), ["pinned", "old"])
        audit = _evidence(store.read(), "unit", {"old"}, instant("2032-01-10T23:00:00Z"))
        a, b = (audit.observation("old", turn) for turn in ("a", "b"))
        self.assertTrue(a.retrieved and a.injected and not a.adopted)
        self.assertTrue(b.adopted and b.user_mention and not b.injected and not b.retrieved)
        self.assertEqual(len(audit.records), 4)
        self.assertEqual(pinned_snapshot(store.path), before)

    def test_unobserved_scope_and_pre_receipt_cut_are_unknown(self):
        c = self.build()
        ledger = c.gate.stores["private"]
        signal = event("observed", "signal", 10, anchor="old", interaction="x",
                       stage="adopted", reference=2)
        signal["at"] = "2032-01-10T00:00:00.000000001Z"
        c.w.owner("private", [signal], expected=ledger.read().version)
        b = ledger.read()
        cutoff, late = instant("2032-01-10T00:00:00Z"), instant("2032-01-10T00:00:01Z")
        self.assertIsNone(_evidence(b, "unit", {"old"}, cutoff).observation("old", "x").adopted)
        self.assertIsNone(_evidence(b, "other", {"old"}, late).observation("old", "x").adopted)
        self.assertIsNone(_evidence(b, "unit", {"warm"}, late).observation("old", "x").adopted)
        self.assertIsNotNone(_evidence(b, "unit", {"old"}, late).observation("old", "x").adopted)

    def test_mount_remains_read_only_and_does_not_install_startup_audit(self):
        c = self.build()
        out = mount_start(c, ["unit"], "2032-01-10")
        self.assertEqual(out["status"], "selected")
        self.assertFalse(c.session.snapshots)
        self.assertNotIn("retrieved", str(out))
