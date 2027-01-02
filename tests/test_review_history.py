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
from test_journal import DAY, event, receipt, review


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
            self.assertEqual(closed["closure_reason"], "new_owner_review")
            self.assertNotIn("checked originals", str(closed))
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

    def test_withdrawal_can_close_an_urgent_card_without_fabricating_an_owner_review(self):
        with TemporaryDirectory() as root:
            w = Workspace.create(Path(root) / "vault", default_config("unit"))
            store = w.broker.stores["private"]
            store.commit(receipt("a", "A", checked=True) + receipt("b", "B", checked=True))
            request = {"action":"review-update", "anchor":"channel", "when":DAY}
            opened = operate(w, "unit", request)
            self.assertTrue(opened["urgent"])
            store.commit([event("withdraw-b", "withdraw", actor="owner", claims=["b"],
                                reason="invented withdrawal reason")])
            result = operate(w, "unit", {**request, "since":opened["cursor"]})
            self.assertEqual((result["change"], result["urgent"]), ("closed", False))
            self.assertEqual(result["closure_reason"], "active_evidence_changed")
            self.assertNotIn("invented withdrawal reason", str(result))

    def test_urgent_listing_paginates_only_metadata_and_rejects_stale_or_foreign_pages(self):
        with TemporaryDirectory() as root:
            cfg = default_config("unit")
            cfg["scopes"]["other"] = "private"
            w = Workspace.create(Path(root) / "vault", cfg)
            journal = w.broker.stores["private"]
            entries = []
            for n, anchor in enumerate(("c-key", "a-key", "b-key", "foreign-key")):
                conflicting = receipt(f"left-{n}", "fictional-left-value", anchor, checked=True)
                conflicting += receipt(f"right-{n}", "fictional-right-value", anchor, checked=True)
                if anchor == "foreign-key":
                    conflicting = [{**e,"scope":"other"} for e in conflicting]
                entries.extend(conflicting)
            entries.extend(receipt("nonurgent", "must-not-list-ordinary", "ordinary"))
            journal.commit(entries)
            initial = pinned_git(journal.path)
            ask = {"action":"urgent-list", "limit":2}
            first = operate(w, "unit", ask)
            self.assertEqual(first["status"], "urgent_list")
            self.assertEqual([row["anchor"] for row in first["items"]], ["a-key","b-key"])
            for item in first["items"]:
                self.assertEqual(set(item), {"anchor","when","status","causes"})
                self.assertEqual((item["when"], item["status"]), (DAY,"disputed"))
            self.assertNotIn("fictional-left-value", str(first))
            self.assertNotIn("left-1", str(first))
            self.assertNotIn("foreign-key", str(first))
            self.assertNotIn("ordinary", str(first))
            next_page = {**ask, "after":first["next"]}
            second = operate(w, "unit", next_page)
            self.assertEqual(first["version"], second["version"])
            self.assertEqual([row["anchor"] for row in second["items"]], ["c-key"])
            self.assertIsNone(second["next"])
            for scope, req in [
                ("other", next_page), ("unit", {**ask, "limit":True}),
                ("unit", {**ask, "limit":0}), ("unit", {**ask, "limit":101}),
                ("unit", {**next_page, "after":{**first["next"],"anchor":"a-key"}}),
            ]:
                with self.subTest(scope=scope, req=req), self.assertRaises(Invalid):
                    operate(w, scope, req)
            client = Client(w, "unit")
            try:
                self.assertNotIn("urgent-list", SCHEMA)
                self.assertEqual(client.call(ask), {"status":"denied"})
            finally:
                client.close()
            self.assertEqual(pinned_git(journal.path), initial)
            journal.commit(receipt("independent", "anything", anchor="unrelated"))
            with self.assertRaises(Invalid):
                operate(w, "unit", next_page)
            restarted = operate(w, "unit", ask)
            refreshed = w.change()
            with self.assertRaises(Invalid):
                operate(refreshed, "unit", {**ask,"after":restarted["next"]})


class ControlledOwnerProjectionTests(unittest.TestCase):
    def test_owner_projection_respects_latest_logical_tombstone(self):
        from copy import deepcopy
        from memorystrata.book import Book
        from test_security_local_bound import admission, event, governance_events

        before = Book()
        before.accept(event("masked", "security-observe", {"payload": "fictional"},
                            admission=admission(1, "masked")))
        before.accept(event("independent", "security-observe", {"payload": "unrelated"},
                            admission=admission(2, "independent")))
        original = deepcopy(before.events["masked"])
        latest = deepcopy(before)
        for row in governance_events("mask", "masked", "tombstone", "synthetic reason", None,
                                     target_event=original):
            latest.accept(row)
        self.assertTrue(before.owner_sources_visible({"masked"}))
        self.assertFalse(before.owner_sources_visible({"masked"}, current=latest,
                                                       governance=before.version))
        self.assertTrue(before.owner_sources_visible({"independent"}, current=latest,
                                                      governance=before.version))
        self.assertEqual(latest.events["masked"], original)
