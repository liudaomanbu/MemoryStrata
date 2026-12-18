from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client, SCHEMA
from memorystrata.git_bridge import pinned_git
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, receipt, review


@unittest.skipUnless(which("git"), "requires Git")
class ReviewHistoryTest(unittest.TestCase):
    def test_owner_can_see_resolved_urgent_evidence_at_old_version_without_reactivating(self):
        with TemporaryDirectory() as root:
            w = Workspace.create(Path(root) / "vault", default_config("unit"))
            store = w.broker.stores["private"]
            store.commit(receipt("a", "A", checked=True) + receipt("b", "B", checked=True))
            unresolved = operate(w, "unit", {"action": "queue"})["urgent"][0]
            self.assertEqual(unresolved["status"], "disputed")
            store.commit([review("b", ["a", "b"])])
            self.assertFalse(operate(w, "unit", {"action": "queue"})["urgent"])
            pinned = pinned_git(store.path)
            query = {"action": "review-history", "anchor": "channel", "when": DAY, "version": 4}
            history = operate(w, "unit", query)
            self.assertEqual(history["status"], "history")
            self.assertEqual(history["version"], 4)
            self.assertEqual(history["urgent"], {k: v for k, v in unresolved.items() if k != "ticket"})
            self.assertIsNone(operate(w, "unit", {**query, "version": 5})["urgent"])
            self.assertIsNone(operate(w, "unit", {**query, "anchor": "other"})["urgent"])
            for unknown in (-1, True, 6):
                with self.assertRaises(Invalid):
                    operate(w, "unit", {**query, "version": unknown})
            c = Client(w, "unit")
            try:
                self.assertNotIn("review-history", SCHEMA)
                self.assertEqual(c.call(query), {"status": "denied"})
                self.assertEqual(c.call({"action": "read", "anchor": "channel", "day": DAY})["value"], "B")
            finally:
                c.close()
            self.assertEqual(pinned_git(store.path), pinned)
            w.change(paused=True)
            with self.assertRaises(Invalid):
                operate(w, "unit", query)
