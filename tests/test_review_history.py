from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client, SCHEMA
from memorystrata.git_bridge import pinned_git, pinned_snapshot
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

    def test_urgent_update_has_one_lifetime_across_evidence_and_resolution(self):
        with TemporaryDirectory() as root:
            w = Workspace.create(Path(root) / "vault", default_config("unit"))
            store = w.broker.stores["private"]
            query = {"action":"review-update", "anchor":"channel", "when":DAY}

            def poll(prev=None):
                return operate(w, "unit", {**query, **({"since": prev["cursor"]} if prev else {})})

            blank = poll()
            self.assertEqual((blank["change"], blank["urgent"], blank["current_status"]),
                             ("unchanged", False, "absent"))
            store.commit(receipt("draft", "proposed", anchor="unrelated", checked=False))
            self.assertEqual(poll(blank)["change"], "unchanged")
            store.commit(receipt("a", "A", checked=True) + receipt("b", "B", checked=True))
            opened = poll(blank)
            self.assertEqual((opened["change"], opened["urgent"], opened["current_status"]),
                             ("opened", True, "disputed"))
            self.assertEqual(set(opened), {"status", "anchor", "when", "change", "urgent",
                                           "current_status", "causes", "cursor"})
            self.assertEqual(poll()["change"], "opened")
            self.assertEqual(poll(opened)["change"], "unchanged")
            store.commit(receipt("other", "C", anchor="another", checked=True))
            self.assertEqual(poll(opened)["change"], "unchanged")
            store.commit(receipt("c", "C", checked=True))
            latest = poll(opened)
            self.assertEqual((latest["change"], latest["urgent"]), ("updated", True))
            store.commit([review("b", ["a", "b", "c"])])
            pinned = pinned_git(store.path)
            closed = poll(latest)
            self.assertEqual((closed["change"], closed["urgent"], closed["current_status"]),
                             ("closed", False, "ready"))
            self.assertEqual(poll(closed)["change"], "unchanged")
            self.assertEqual(poll(blank)["change"], "unchanged")  # compares endpoints
            client = Client(w, "unit")
            try:
                self.assertNotIn("review-update", SCHEMA)
                self.assertEqual(client.call(query), {"status":"denied"})
                self.assertEqual(client.call({"action":"read", "anchor":"channel", "day":DAY})["value"], "B")
            finally:
                client.close()
            self.assertEqual(pinned_git(store.path), pinned)

    def test_urgent_cursor_cannot_cross_scope_policy_workspace_or_history(self):
        with TemporaryDirectory() as root:
            cfg = default_config("unit")
            cfg["scopes"]["other-scope"] = "private"
            first = Workspace.create(Path(root) / "first", cfg)
            second = Workspace.create(Path(root) / "second", cfg)
            query = {"action":"review-update", "anchor":"channel", "when":DAY}
            ledger = first.broker.stores["private"]
            ledger.commit(receipt("a", "A", checked=True))
            second.broker.stores["private"].commit(receipt("a", "A", checked=True))
            old = operate(first, "unit", query)["cursor"]
            poll = {**query, "since":old}
            for workspace, scope, request in [
                (second, "unit", poll), (first, "other-scope", poll),
                (first, "unit", {**poll, "anchor":"another"}),
                (first, "unit", {**poll, "when":"2032-01-02"}),
                (first, "unit", {**poll, "since":{**old, "version":True}}),
                (first, "unit", {**poll, "since":{**old, "digest":"wrong"}}),
            ]:
                with self.subTest(scope=scope, request=request), self.assertRaises(Invalid):
                    operate(workspace, scope, request)
            self.assertEqual(operate(first, "unit", poll)["change"], "unchanged")
            # Even equal ordinals inside one workspace cannot stand in for
            # the different history produced by a rollback/fork.
            alternate = Workspace.create(Path(root) / "alternate", cfg)
            other = alternate.broker.stores["private"]
            other.commit(receipt("different", "B", checked=True))
            with patch("memorystrata.operator.git_bridge.pinned_snapshot", return_value=pinned_snapshot(other.path)):
                with self.assertRaisesRegex(Invalid, "publication history"):
                    operate(first, "unit", poll)
            with patch("memorystrata.operator.git_bridge.still_published", return_value=False):
                with self.assertRaises(Invalid):
                    operate(first, "unit", poll)
            refreshed = first.change()
            with self.assertRaises(Invalid):
                operate(refreshed, "unit", poll)
            self.assertEqual(operate(refreshed, "unit", query)["change"], "unchanged")
            refreshed.change(paused=True)
            with self.assertRaises(Invalid):
                operate(refreshed, "unit", query)
