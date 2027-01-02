from pathlib import Path
from io import BytesIO
import json
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client, process_once
from memorystrata.operator import operate
from memorystrata.transport import MAX_REQUEST, serve
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_journal import DAY, policy


def ask(**changes):
    return {"action": "read", "anchor": "channel", "day": DAY, **changes}


def suggest(uid="note", value="A"):
    return {"action": "suggest", "id": uid, "anchor": "channel", "value": value,
            "day": DAY, "text": f"Use {value}", "grade": "direct"}


def request(i, method, **params):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}


@unittest.skipUnless(which("git"), "Git required")
class ClientTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["profiles"]["local"]["source"] = "pair"
        self.w = Workspace.create(self.root/"vault", cfg)
        self.c = Client(self.w, "unit")

    def admin(self, action, **args):
        return operate(self.w, "unit", {"action": action, **args})

    def test_runtime_tasks_observe_live_generation_without_persisting_thread(self):
        from test_journal import event

        w = self.w
        opening = event("round-old", "task", task="alpha", phase="active", previous=None,
                        goal="ordinary synthetic work", reason="fixture")
        w.owner("private", [opening], expected=0)
        def tree():
            return {p.relative_to(w.root): p.read_bytes()
                    for p in w.root.rglob("*") if p.is_file()}

        def current(client):
            before = tree()
            result = client.call({"action": "tasks", "day": DAY, "level": "private",
                                  "task": "alpha", "include_runtime": True})
            self.assertEqual(result["status"], "ready")
            self.assertEqual(tree(), before)
            return result["items"][0]

        observer = Client(w, "unit")
        self.addCleanup(observer.close)
        self.addCleanup(self.c.close)
        before = tree()
        start = self.c.call({"action": "start", "day": DAY, "task": "alpha",
                             "task_mode": "exact", "lines": 40, "budget": 8192})
        self.assertEqual(start["status"], "selected")
        self.assertEqual(tree(), before)
        first_snapshot = start["snapshot"]
        self.assertEqual(self.c.call({"action": "refresh", "day": DAY, "snapshot": first_snapshot}),
                         {"status": "ready"})
        self.assertEqual(tree(), before)
        row = current(observer)
        self.assertEqual((row["generation"], row["active_threads"]),
                         ("round-old", [self.c.session.thread_id]))
        # Retain an ordinary previously persisted old focus. A subsequent
        # read-only refocus changes live metadata, not the old lease bytes.
        self.assertEqual(self.c.call({"action": "board", "day": DAY, "task": "alpha"})["status"], "ready")
        w.owner("private", [event("finish", "task", task="alpha", phase="completed",
                                  previous="round-old", reason="fixture", confirm=True)], expected=1)
        w.owner("private", [event("round-new", "task", task="alpha", phase="active",
                                  previous="finish", reason="fixture", reopen=True)], expected=2)
        row = current(observer)
        self.assertEqual((row["generation"], row["active_threads"]), ("round-new", []))
        self.assertEqual(self.c.call({"action": "refresh", "day": DAY, "snapshot": first_snapshot}),
                         {"status": "pending"})
        # The new, explicit read-only startup records the current generation
        # in the live Session only. A separate Workspace cannot invent it.
        before = tree()
        start = self.c.call({"action": "start", "day": DAY, "task": "alpha",
                             "task_mode": "exact", "lines": 40, "budget": 8192})
        self.assertEqual(start["status"], "selected")
        self.assertNotEqual(start["snapshot"], first_snapshot)
        self.assertEqual(self.c.call({"action": "refresh", "day": DAY, "snapshot": start["snapshot"]}),
                         {"status": "ready"})
        self.assertEqual(tree(), before)
        self.assertEqual(current(observer)["active_threads"], [self.c.session.thread_id])
        remote = Client(Workspace(w.root), "unit")
        self.addCleanup(remote.close)
        self.assertEqual(current(remote)["active_threads"], [])
        # Explicit mutating refocus produces a current on-disk lease.
        self.assertEqual(self.c.call({"action": "board", "day": DAY, "task": "alpha"})["status"], "ready")
        self.assertEqual(current(remote)["active_threads"], [self.c.session.thread_id])

    def test_readonly_start_binds_the_unique_authorized_nondefault_partition(self):
        from test_journal import event

        cfg = default_config("unit")
        cfg["levels"] = ["public", "private"]
        cfg["scopes"]["unit"] = "public"
        cfg["profiles"]["limited"] = {**cfg["profiles"]["local"],
                                       "clearance": "public", "automatic": "public"}
        w = Workspace.create(self.root / "multiple", cfg)
        w.owner("private", [event("private-round", "task", task="alpha", phase="active",
                                  previous=None, goal="ordinary example", reason="fixture")], expected=0)
        a, peer, low = Client(w, "unit"), Client(w, "unit"), Client(w, "unit", "limited")
        for c in (a, peer, low):
            self.addCleanup(c.close)
        before = {p.relative_to(w.root): p.read_bytes() for p in w.root.rglob("*") if p.is_file()}
        self.assertEqual(a.call({"action": "start", "day": DAY, "task": "alpha",
                                 "task_mode": "exact", "lines": 40, "budget": 8192})["status"], "selected")
        row = peer.call({"action": "tasks", "day": DAY, "task": "alpha", "level": "private",
                         "include_runtime": True})["items"][0]
        self.assertEqual((row["generation"], row["active_threads"]),
                         ("private-round", [a.session.thread_id]))
        board = a.call({"action": "board", "day": DAY})
        self_view = board["self"]
        self.assertEqual((self_view["level"], self_view["generation"]), ("private", "private-round"))
        card = next(row for row in board["tasks"] if row["task"] == "alpha")
        self.assertEqual((card["level"], card["generation"], card["active_threads"]),
                         ("private", "private-round", [a.session.thread_id]))
        visible = low.call({"action": "board", "day": DAY, "level": "public"})
        self.assertEqual(visible["status"], "ready")
        self.assertNotIn(a.session.thread_id, [th["thread_id"] for th in visible["threads"]])
        self.assertNotIn("private-round", json.dumps(visible))
        self.assertEqual({p.relative_to(w.root): p.read_bytes()
                          for p in w.root.rglob("*") if p.is_file()}, before)

    def test_readonly_navigation_keeps_the_authorized_focus_generation(self):
        from test_journal import event

        cfg = default_config("unit")
        cfg["levels"] = ["public", "private"]
        cfg["scopes"]["unit"] = "public"
        w = Workspace.create(self.root / "navigation", cfg)
        w.owner("private", [event("round-one", "task", task="alpha", phase="active",
                                  previous=None, goal="ordinary example", reason="fixture")], expected=0)
        a, peer = Client(w, "unit"), Client(w, "unit")
        for c in (a, peer):
            self.addCleanup(c.close)

        def tree():
            return {p.relative_to(w.root): p.read_bytes()
                    for p in w.root.rglob("*") if p.is_file()}

        def read(client, request):
            before = tree()
            result = client.call(request)
            self.assertEqual(tree(), before)
            return result

        def current(generation, threads):
            result = read(peer, {"action": "tasks", "day": DAY, "task": "alpha",
                                 "level": "private", "include_runtime": True})
            self.assertEqual(result["status"], "ready")
            row = result["items"][0]
            self.assertEqual((row["generation"], row["active_threads"]), (generation, threads))

        def refresh_navigation():
            # No task or level: this is a view refresh, not a focus change.
            self.assertEqual(read(a, {"action": "start", "day": DAY})["status"], "selected")

        def focus():
            self.assertEqual(read(a, {"action": "start", "day": DAY, "task": "alpha",
                                      "task_mode": "exact", "lines": 40, "budget": 8192})["status"], "selected")

        focus()
        current("round-one", [a.session.thread_id])
        refresh_navigation()
        current("round-one", [a.session.thread_id])
        self.assertEqual((a.session.active_level, a.session.active_task), ("private", "alpha"))

        self.assertEqual(a.call({"action": "board", "day": DAY, "task": "alpha"})["status"], "ready")
        refresh_navigation()
        current("round-one", [a.session.thread_id])

        w.owner("private", [event("finish", "task", task="alpha", phase="completed",
                                  previous="round-one", reason="fixture", confirm=True)], expected=1)
        w.owner("private", [event("round-two", "task", task="alpha", phase="active",
                                  previous="finish", reason="fixture", reopen=True)], expected=2)
        current("round-two", [])
        refresh_navigation()
        current("round-two", [])
        self.assertEqual(a.session._thread_generation, "round-one")
        focus()
        current("round-two", [a.session.thread_id])

        # A deliberate focus clear and a real explicit level switch differ
        # from a navigation refresh. Neither can rebind via the old lease.
        self.assertEqual(a.call({"action": "board", "day": DAY, "clear_focus": True})["status"], "ready")
        refresh_navigation()
        current("round-two", [])
        self.assertIsNone(a.session._thread_generation)
        focus()
        current("round-two", [a.session.thread_id])
        self.assertEqual(read(a, {"action": "board", "day": DAY, "level": "public"})["status"], "ready")
        refresh_navigation()
        current("round-two", [])
        self.assertIsNone(a.session._thread_generation)

    def test_start_reuses_one_verified_view_for_named_task_and_overview(self):
        from unittest.mock import patch
        import memorystrata.access as access
        from test_access import record
        from test_workspace import task

        for limit in (1, access.MAX_VERIFIED_TREE_BYTES):
            for exact in (False, True):
                with self.subTest(limit=limit, exact=exact), TemporaryDirectory() as td:
                    w = Workspace.create(Path(td) / "vault", default_config("unit"))
                    w.owner("private", [task("first", "active", tid="alpha")]
                            + record("seed", "ordinary", DAY), expected=0)
                    c = Client(w, "unit")
                    try:
                        gate = c.gate
                        req = {"action": "start", "day": DAY, "lines": 40, "budget": 8192}
                        if exact:
                            req.update(task="alpha", task_mode="exact")
                        before = {p.relative_to(w.root): p.read_bytes()
                                  for p in w.root.rglob("*") if p.is_file()}
                        # Count real archive reads and replays; the threshold
                        # merely selects the cold cacheable/uncached paths.
                        with (patch.object(access, "MAX_VERIFIED_TREE_BYTES", limit),
                                patch.object(gate, "_archive", wraps=gate._archive) as reads,
                                patch.object(access, "read_snapshot", wraps=access.read_snapshot) as replay):
                            result = c.call(req)
                        self.assertEqual(result["status"], "selected")
                        self.assertEqual(result["tasks"][0]["task"], "alpha")
                        self.assertEqual((reads.call_count, replay.call_count), (2, 1))
                        self.assertEqual(c.session._thread_generation, "first" if exact else None)
                        self.assertEqual(c.call({"action": "refresh", "day": DAY,
                                                 "snapshot": result["snapshot"]}), {"status": "ready"})
                        self.assertEqual({p.relative_to(w.root): p.read_bytes()
                                          for p in w.root.rglob("*") if p.is_file()}, before)
                    finally:
                        c.close()

    def test_start_priority_name_collision_never_selects_a_generation(self):
        from test_workspace import task

        cfg = default_config("unit")
        cfg.update(levels=["public", "private"], scopes={"unit": "public"})
        w = Workspace.create(self.root / "collision", cfg)
        w.owner("public", [task("lower", "active", tid="alpha"),
                           task("prior", "active", tid="prior")], expected=0)
        w.owner("private", [task("upper", "completed", tid="alpha", confirm=True)], expected=0)
        c = Client(w, "unit")
        self.addCleanup(c.close)
        q = {"action": "start", "day": DAY, "lines": 40, "budget": 8192}
        self.assertEqual(c.call({**q, "task": "prior", "task_mode": "exact"})["status"], "selected")
        self.assertEqual(c.session._thread_generation, "prior")
        before = {p.relative_to(w.root): p.read_bytes() for p in w.root.rglob("*") if p.is_file()}
        snapshots = set(c.session.snapshots)
        self.assertEqual(c.call({**q, "task": "alpha", "task_mode": "exact"}), {"status": "pending"})
        self.assertEqual(c.session._thread_generation, "prior")
        self.assertEqual(set(c.session.snapshots), snapshots)
        # The ordinary overview may prioritize the runnable row but cannot
        # resolve the name by silently ignoring its visible completed twin.
        result = c.call({**q, "task": "alpha"})
        self.assertEqual(result["status"], "selected")
        self.assertEqual(result["tasks"][0]["task"], "alpha")
        self.assertIsNone(c.session.active_task)
        self.assertIsNone(c.session._thread_generation)
        row = c.call({"action": "tasks", "day": DAY, "task": "alpha", "level": "public",
                      "include_runtime": True})["items"][0]
        self.assertEqual((row["generation"], row["active_threads"]), ("lower", []))
        self.assertEqual({p.relative_to(w.root): p.read_bytes()
                          for p in w.root.rglob("*") if p.is_file()}, before)

    def test_start_notices_preserve_focused_old_generation_and_issue_no_receipt(self):
        from stat import S_ISREG
        from unittest.mock import patch
        from test_access import DAY as day, record
        from test_journal import receipt
        from test_workspace import task

        for reason, anchor in (("time_precision_required", "clock"), ("verify_change", "channel")):
            for publish in (False, True):
                with self.subTest(reason=reason, publish=publish), TemporaryDirectory() as td:
                    cfg = default_config("unit")
                    cfg.update(levels=["private", "sensitive"], admitted=True)
                    cfg["profiles"]["local"].update(clearance="sensitive", environment_limit="sensitive",
                                                     model_limit="sensitive")
                    w = Workspace.create(Path(td) / "vault", cfg)
                    w.owner("private", [task("first", "active", tid="alpha")]
                            + record("old", "blue", DAY)
                            + record("timed", "red", day + "T12:00:00Z", anchor="clock"), expected=0)
                    w.owner("sensitive", receipt("waiting", "yellow", when=day), expected=0)
                    c, peer = Client(w, "unit"), Client(w, "unit")
                    try:
                        s = c.session
                        c.gate.authorize(s, "unit", "sensitive", allow=True)
                        self.assertEqual(c.call({"action": "board", "day": day, "level": "private",
                                                 "task": "alpha"})["self"]["generation"], "first")
                        store = c.gate.stores["private"]
                        w.owner("private", [task("finish", "completed", "first", tid="alpha", confirm=True)],
                                expected=store.read().version)
                        w.owner("private", [task("second", "active", "finish", tid="alpha", reopen=True)],
                                expected=store.read().version)
                        def lock_identity():
                            link = w.lockfile.lstat()
                            target = w.lockfile.stat()
                            self.assertTrue(S_ISREG(link.st_mode) and S_ISREG(target.st_mode))
                            identity = (link.st_dev, link.st_ino)
                            self.assertNotEqual(link.st_ino, 0)
                            self.assertEqual(identity, (target.st_dev, target.st_ino))
                            return identity

                        def lock_snapshot(*, read_bytes):
                            identity = lock_identity()
                            contents = w.lockfile.read_bytes() if read_bytes else None
                            self.assertEqual(lock_identity(), identity)
                            return identity, contents

                        def tree(*, lock_bytes=True):
                            paths = {p.relative_to(w.root).as_posix(): p
                                     for p in w.root.rglob("*") if p.is_file()}
                            self.assertIn("broker.lock", paths)
                            # Preserve the exact lock path and identity in the
                            # complete snapshot; only its bytes cannot be read
                            # through a second handle under the Windows lock.
                            return {rel: (lock_snapshot(read_bytes=lock_bytes)
                                          if rel == "broker.lock" else p.read_bytes())
                                    for rel, p in paths.items()}

                        def focus():
                            return (s.active_scope, s.active_level, s.active_task, s._thread_generation,
                                    s.active_note, s.updated_at, set(s.snapshots), set(s.pins))

                        before, level = focus(), s.taint
                        self.assertEqual(level, "private")
                        expect = {"status": "pending", "reason": reason}
                        if reason == "verify_change":
                            expect["action_status"] = reason
                        req = {"action": "start", "day": day, "required": [anchor],
                               "task": "alpha", "task_mode": "exact", "lines": 40, "budget": 8192}
                        if publish:
                            recall, store = c.nav.recall, c.gate.stores["private"]
                            after_owner = []

                            def ordinary_publication(*args, **kwargs):
                                result = recall(*args, **kwargs)
                                self.assertEqual(result, expect)
                                # A deterministic, sequential ordinary ledger
                                # publication after the read, not a real race.
                                store.commit(record("extra", "sample", day, anchor="extra"),
                                             expected=store.read().version)
                                after_owner.append(tree(lock_bytes=False))
                                return result

                            lock_before = lock_snapshot(read_bytes=True)
                            with patch.object(c.nav, "recall", side_effect=ordinary_publication):
                                self.assertEqual(c.call(req), {"status": "pending"})
                            self.assertEqual(lock_snapshot(read_bytes=True), lock_before)
                            self.assertEqual(after_owner, [tree(lock_bytes=False)])
                            self.assertEqual(after_owner[0]["broker.lock"], (lock_before[0], None))
                            self.assertEqual(s.taint, level)
                        else:
                            prior = tree()
                            self.assertEqual(c.call(req), expect)
                            self.assertEqual(tree(), prior)
                            self.assertEqual(s.taint, "sensitive" if reason == "verify_change" else level)
                        self.assertEqual(focus(), before)
                        prior = tree()
                        board = peer.call({"action": "board", "day": day, "level": "private"})
                        card = next(row for row in board["tasks"] if row["task"] == "alpha")
                        row = peer.call({"action": "tasks", "day": day, "task": "alpha",
                                         "level": "private", "include_runtime": True})["items"][0]
                        for item in (row, card):
                            self.assertEqual((item["generation"], item["active_threads"]), ("second", []))
                        self.assertEqual(tree(), prior)
                    finally:
                        c.close()
                        peer.close()

    def test_actual_auto_publication_via_published_policy(self):
        events = [{k: v for k, v in e.items() if k in ("id", "op", "data")} for e in policy()]
        events[-1]["data"]["config"]["groups"]["pair"]["version"] = self.c.session.profile.edition
        self.admin("submit", expected=0, events=events)
        first = self.c.call(suggest())
        self.assertEqual(first["status"], "assessed")
        self.assertEqual(first, self.c.call(suggest()))
        result = Client(Workspace(self.w.root), "unit").call(ask())
        self.assertEqual((result["status"], result["value"], result["confidence"]), ("ready", "A", .8))
        self.assertIsNone(result["review"])
        self.assertEqual(self.admin("status")["version"], len(events)+2)
        self.assertEqual(self.c.call({"action": "submit", "events": events}), {"status": "denied"})
        self.assertEqual(self.c.call({**suggest(), "authority": True}), {"status": "denied"})
        self.assertEqual(self.c.call({"action": "pause", "policy": self.w.policy}), {"status": "denied"})

    def test_approve_then_correct_and_withdraw(self):
        first = self.c.call(suggest())
        self.assertEqual(self.c.call(ask())["status"], "absent")
        review = self.admin("review", anchor="channel", when=DAY)
        req = dict(anchor="channel", when=DAY, ticket=review["ticket"], choose=first["claim"], reason="verified")
        self.assertEqual(self.admin("decide", **req)["status"], "recorded")
        self.assertEqual(self.admin("decide", **req)["status"], "already_recorded")
        pin = self.c.call(ask())["pin"]
        self.assertEqual(self.c.call({"action": "check", "pin": pin, "day": DAY})["status"], "ready")
        second = self.c.call(suggest("other", "B"))
        self.assertEqual(self.c.call({"action": "check", "pin": pin, "day": DAY})["status"], "pending")
        with self.assertRaises(Invalid):
            self.admin("decide", **{**req, "choose": second["claim"]})
        new = self.admin("review", anchor="channel", when=DAY)
        self.admin("decide", **{**req, "choose": second["claim"], "ticket": new["ticket"]})
        self.assertEqual(self.c.call(ask())["value"], "B")
        self.admin("withdraw", claims=[second["claim"]], reason="wrong", id="retire",
                   expected=self.admin("status")["version"])
        self.assertEqual(self.c.call(ask())["status"], "disputed")
        new = self.admin("review", anchor="channel", when=DAY)
        self.admin("decide", **{**req, "choose": None, "ticket": new["ticket"]})
        self.assertEqual(self.c.call(ask())["status"], "absent")
        self.assertNotIn("value", self.c.call(ask()))

    def test_lost_notification_rescan_and_extractor_failure(self):
        raw = self.c.call({"action": "capture", "id": "raw", "text": "not a long-term decision"})
        self.assertEqual(raw["status"], "received")
        self.assertEqual(self.c.call(ask())["status"], "pending")

        def broken(item):
            raise ValueError("hidden processor details")

        res = process_once(self.c, "private", broken)
        self.assertEqual(res["items"][0]["status"], "degraded")
        self.assertNotIn(b"hidden processor details", self.w.broker.stores["private"].inputs())
        next_client = Client(Workspace(self.w.root), "unit")
        self.assertEqual(next_client.call(ask())["status"], "pending")
        process_once(next_client, "private", lambda item: {"claims": [], "outcome": "ok"})
        self.assertFalse(next_client.call({"action": "pending", "level": "private"})["items"])
        self.assertEqual(next_client.call(ask())["status"], "absent")

    def test_intake_rotation_cold_client_and_public_pending_read_only(self):
        from memorystrata.security import utc
        rows = policy()
        rows[-1]["data"]["config"]["groups"]["pair"]["version"] = self.c.session.profile.edition
        for row in rows:
            row["at"] = utc()
        self.w.owner("private", rows, expected=0)
        ids = [self.c.call({"action": "capture", "id": f"note-{i}", "text": word})["receipt"]
               for i, word in enumerate(["A first", "A second", "B third", "B fourth"])]
        store = self.w.broker.stores["private"]
        before = store.read()
        corrected = False
        seen = []

        def extract(item):
            rid = item["receipt"]
            seen.append(rid)
            value = item["text"].split()[0]
            return {"outcome": "ok", "claims": [{
                "anchor": "channel", "when": DAY, "fragment": value, "value": value,
                "id": "claim-"+rid[-12:], "grade": "direct" if corrected or value == "B" else "reported"}]}

        def cold(limit=1):
            next_client = Client(Workspace(self.w.root), "unit")
            try:
                # Public inspection remains FIFO; reading does not advance.
                self.assertEqual(next_client.call({"action": "pending", "level": "private",
                                                  "limit": 1})["items"][0]["receipt"], ids[0])
                return process_once(next_client, "private", extract, limit=limit)
            finally:
                next_client.close()

        for rid in ids[:2]:
            self.assertEqual(cold(), {"status": "processed", "items": [{"receipt": rid, "status": "denied"}]})
        self.assertEqual(store.read().version, before.version)
        self.assertEqual(store.read().raw, before.raw)
        for rid in ids[2:]:
            self.assertEqual(cold(), {"status": "processed", "items": [{"receipt": rid, "status": "ok"}]})
        self.assertEqual(seen, ids)
        self.assertEqual(set(store.read().queue), set(ids[:2]))
        self.assertTrue(store.read().pending("unit", "channel"))
        corrected = True
        self.assertEqual(cold(2), {"status": "processed", "items": [
            {"receipt": rid, "status": "ok"} for rid in ids[:2]]})
        self.assertEqual(seen[-2:], ids[:2])
        self.assertEqual(store.read().raw, before.raw)
        self.assertFalse(store.read().queue)

    def test_intake_hint_missing_corrupt_and_write_failure_before_extract(self):
        from unittest.mock import patch
        ids = [self.c.call({"action": "capture", "id": f"note-{i}", "text": word})["receipt"]
               for i, word in enumerate(["fictional one", "fictional two"])]
        before = self.w.broker.stores["private"].read().version
        seen = []
        def extract(item):
            seen.append(item["receipt"])
            return {"outcome": "ok", "claims": []}

        with patch("memorystrata.client.atomic", side_effect=OSError("fixture write failed")):
            self.assertEqual(process_once(self.c, "private", extract, limit=1), {"status": "unavailable"})
        self.assertFalse(seen)
        self.assertEqual(self.w.broker.stores["private"].read().version, before)
        with patch.object(self.c.gate, "assess", return_value={"status": "unavailable"}) as assess:
            self.assertEqual(process_once(self.c, "private", extract, limit=2)["items"],
                             [{"receipt": ids[0], "status": "unavailable"}])
            self.assertEqual(assess.call_count, 1)
        self.assertEqual(seen, ids[:1])
        hint, = (self.w.root/"runtime"/"intake-scheduler").glob("*.json")
        hint.write_text('{"unexpected":true}', encoding="utf-8")
        self.assertEqual(process_once(self.c, "private", extract, limit=1), {"status": "unavailable"})
        self.assertEqual(seen, ids[:1])
        self.assertEqual(hint.read_text(encoding="utf-8"), '{"unexpected":true}')
        hint.unlink()
        # A lost disposable position starts again on the reverified queue.
        self.assertEqual(process_once(self.c, "private", extract, limit=1)["items"],
                         [{"receipt": ids[0], "status": "ok"}])
        self.assertEqual(seen, [ids[0], ids[0]])

    def test_intake_hint_path_unavailable_and_identity_isolated(self):
        from unittest.mock import patch
        cfg = default_config("unit")
        cfg["profiles"]["alternate"] = {**cfg["profiles"]["local"], "actor": "other"}
        w = Workspace.create(self.root/"identities", cfg)
        a, b = Client(w, "unit"), Client(w, "unit", "alternate")
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        ids = [[c.call({"action": "capture", "id": f"note-{i}",
                        "text": "fictional item"})["receipt"] for i in range(2)] for c in (a,b)]
        seen = []
        def extract(item):
            seen.append(item["receipt"])
            return {"outcome": "ok", "claims": []}
        path = w.root/"runtime"/"intake-scheduler"
        path.write_text("not a scheduler directory", encoding="utf-8")
        self.assertEqual(process_once(a, "private", extract, limit=1), {"status": "unavailable"})
        self.assertFalse(seen)
        self.assertEqual(path.read_text(encoding="utf-8"), "not a scheduler directory")
        path.unlink()
        with patch.object(w.broker, "assess", return_value={"status": "denied"}):
            for c in (a,b,a,b):
                process_once(c, "private", extract, limit=1)
        self.assertEqual(seen, [ids[0][0], ids[1][0], ids[0][1], ids[1][1]])

    def test_intake_scope_and_entry_domains_are_independent(self):
        from unittest.mock import patch
        from memorystrata.worker import Worker
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        cfg["profiles"]["local"]["scopes"].append("other")
        w = Workspace.create(self.root/"scoped", cfg)
        clients = [Client(w, scope) for scope in ("unit", "other")]
        for c in clients:
            self.addCleanup(c.close)
        ids = []
        for c in clients:
            ids.append([c.call({"action": "capture", "id": f"note-{i}",
                                "text": f"fictional {c.scope} {i}"})["receipt"] for i in range(2)])
        chosen = []
        def extract(item):
            chosen.append(item["receipt"])
            return {"outcome": "ok", "claims": []}

        with patch.object(w.broker, "assess", return_value={"status": "denied"}):
            process_once(clients[0], "private", extract, limit=1)
            process_once(clients[1], "private", extract, limit=1)
            worker = Worker(clients[0], lambda item: (
                chosen.append(item["current"]) or {"outcome": "ok", "claims": []}))
            self.assertEqual(worker.step(1), {"denied": 1})
            process_once(clients[0], "private", extract, limit=1)
        self.assertEqual(chosen, [ids[0][0], ids[1][0], "fictional unit 0", ids[0][1]])
        hints = list((w.root/"runtime"/"intake-scheduler").glob("*.json"))
        self.assertEqual(len(hints), 3)
        for p in hints:
            hint = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(set(hint), {"after"})
            self.assertEqual(len(hint["after"]), 64)

    def test_intake_mixed_partition_memory_rotation_has_no_hint_file(self):
        from unittest.mock import patch
        cfg = default_config("unit")
        cfg["levels"] = ["public", "private"]
        w = Workspace.create(self.root/"mixed", cfg)
        c = Client(w, "unit")
        self.addCleanup(c.close)
        ids = [c.call({"action": "capture", "id": f"note-{i}", "text": "fictional item"})["receipt"]
               for i in range(3)]
        seen = []
        def extract(item):
            seen.append(item["receipt"])
            return {"outcome": "ok", "claims": []}

        with patch.object(c.gate, "assess", return_value={"status": "denied"}):
            for _ in range(4):
                process_once(c, "private", extract, limit=1)
        self.assertEqual(seen, ids + ids[:1])
        self.assertFalse((w.root/"runtime"/"intake-scheduler").exists())

    def test_mcp_tools_are_not_owner_commands(self):
        inputs = [request(1, "initialize", protocolVersion="2025-11-25"),
                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  request(2, "tools/list"), request(3, "tools/call", name="memory_suggest",
                          arguments={k: v for k, v in suggest().items() if k != "action"}),
                  request(4, "tools/call", name="memory_approve", arguments={}),
                  request(5, "tools/call", name="memory_read", arguments={"action": "decide"})]
        incoming = BytesIO(b"".join(json.dumps(x).encode()+b"\n" for x in inputs))
        outgoing = BytesIO()
        serve(self.c, incoming, outgoing, mcp=True)
        output = [json.loads(t) for t in outgoing.getvalue().splitlines()]
        self.assertEqual(len(output), 5)
        self.assertEqual(output[0]["result"]["protocolVersion"], "2025-11-25")
        schemas = {t["name"]: t["inputSchema"]["properties"] for t in output[1]["result"]["tools"]}
        self.assertIn("memory_suggest", schemas)
        self.assertNotIn("memory_decide", schemas)
        for tool in ("memory_read", "memory_check", "memory_suggest", "memory_recall"):
            field = schemas[tool]["day"]
            self.assertEqual(field["type"], "string")
            self.assertIn("YYYY-MM-DD or", field["description"])
            self.assertIn("YYYY-MM-DDTHH:MM:SSZ", field["description"])
        claim = schemas["memory_assess"]["claims"]["items"]["properties"]
        self.assertEqual(claim["when"], schemas["memory_suggest"]["day"])
        self.assertEqual(claim["until"], schemas["memory_suggest"]["day"])
        self.assertNotEqual(schemas["memory_read"]["known_at"], schemas["memory_read"]["day"])
        reply = json.loads(output[2]["result"]["content"][0]["text"])
        self.assertEqual(reply["status"], "assessed")
        self.assertEqual([r["error"]["code"] for r in output[3:]], [-32602, -32602])
        self.assertEqual(self.c.call(ask())["status"], "denied")

    def test_process_jsonl_and_oversize_tail(self):
        packet = b"x"*(MAX_REQUEST+1)+json.dumps(suggest()).encode()+b"\n"
        packet += json.dumps(ask()).encode()+b"\n"
        reply = subprocess.run([sys.executable, "-B", "-m", "memorystrata", "project", "serve",
                                "--home", self.w.root, "--scope", "unit"],
                               input=packet, capture_output=True, check=True, timeout=60)
        self.assertEqual([json.loads(line)["status"] for line in reply.stdout.splitlines()], ["denied", "absent"])
        self.assertEqual(self.admin("status")["version"], 0)


@unittest.skipUnless(which("git"), "ordinary Git-backed fixture required")
class SemanticClientTests(unittest.TestCase):
    """Only a deterministic in-process encoder; the Git and SQLite are real."""

    def setUp(self):
        from memorystrata.semantic_sqlite import LocalEncoder
        from test_recall import key
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root / "vault", default_config("unit"))
        self.c = Client(self.w, "unit")
        self.addCleanup(self.c.close)
        self.store = self.w.broker.stores["private"]
        self.store.commit(key("fruit", "orange trees") + key("orchard", "apples") + key("wall", "brick wall"))
        self.calls = []
        self.failed = False

        def encode(value):
            self.calls.append(value)
            if self.failed:
                raise ValueError("synthetic encoder failure")
            return [1.0, 0.0] if any(w in value for w in ("orange", "citrus", "apples")) else [0.0, 1.0]

        self.encoder = LocalEncoder("synthetic-local", 2, "mean", encode)

    def recall(self, query, **kwargs):
        return self.c.call({"action": "recall", "day": DAY, "mode": "question", "query": query, **kwargs})

    def test_explicit_semantic_rrf_is_optional_and_requires_a_fresh_read(self):
        from unittest.mock import patch
        from memorystrata.git_bridge import pinned_snapshot
        before, _ = pinned_snapshot(self.store.path)
        # Default and missing cache must not open SQLite or invoke encoding.
        with (patch("memorystrata.semantic_sqlite._connection") as opened,
              patch("sqlite3.connect") as connected):
            lexical = self.recall("orange")
            self.assertEqual([(x["anchor"], x["match"]) for x in lexical["items"]], [("fruit", "literal")])
            self.assertFalse(self.c.build_semantic(DAY))
            self.assertTrue(self.c.configure_semantic(self.encoder))
            self.assertEqual(self.recall("orange"), lexical)
            opened.assert_not_called()
            connected.assert_not_called()
        self.assertFalse(self.calls)
        self.assertFalse(list((self.w.root / "cache").glob("*.sqlite")))
        self.assertTrue(self.c.build_semantic(DAY))
        self.assertCountEqual(self.calls, ["fruit\norange trees", "orchard\napples", "wall\nbrick wall"])
        self.assertEqual(len(list((self.w.root / "cache").glob("semantic-*.sqlite"))), 1)
        result = self.recall("orange")
        self.assertEqual([(r["anchor"], r["match"]) for r in result["items"]],
                         [("fruit", "hybrid"), ("orchard", "semantic")])
        self.assertEqual(self.calls[-1], "orange")
        self.assertTrue(all("pin" not in row and "score" not in row for row in result["items"]))
        synonym = self.recall("citrus")
        self.assertEqual({r["anchor"] for r in synonym["items"]}, {"fruit", "orchard"})
        read = self.c.call({"action": "read", "anchor": "fruit", "day": DAY})
        self.assertEqual((read["status"], read["value"]), ("ready", "orange trees"))
        self.assertEqual(self.c.call({"action": "check", "pin": read["pin"], "day": DAY}), {"status": "ready"})
        count = len(self.calls)
        self.assertEqual(self.c.call({"action": "recall", "day": DAY, "query": "orange"})["items"][0]["anchor"], "fruit")
        self.assertEqual(len(self.calls), count)  # literal is unchanged
        self.assertEqual(pinned_snapshot(self.store.path)[0], before)

    def test_semantic_faults_and_new_git_publication_keep_current_lexical_only(self):
        from memorystrata.semantic_sqlite import LocalEncoder
        from test_journal import receipt, review
        before = self.recall("orange")
        self.assertTrue(self.c.configure_semantic(self.encoder))
        self.assertTrue(self.c.build_semantic(DAY))
        cache, = (self.w.root / "cache").glob("semantic-*.sqlite")
        pin = self.c.call({"action": "read", "anchor": "fruit", "day": DAY})["pin"]
        self.failed = True
        self.assertEqual(self.recall("orange"), before)
        self.failed = False
        self.calls.clear()
        # A changed local model identity cannot borrow a previously valid
        # cache, even when its encoder function/dimensions happen to match.
        other = LocalEncoder("synthetic-other-model", 2, "mean", self.encoder.encode)
        self.assertTrue(self.c.configure_semantic(other))
        self.assertEqual(self.recall("orange"), before)
        self.assertFalse(self.calls)
        self.assertFalse(self.c.configure_semantic({"model": "synthetic-local"}))
        self.assertEqual(self.recall("orange"), before)
        self.assertFalse(self.calls)
        self.assertTrue(self.c.configure_semantic(self.encoder))
        original = cache.read_bytes()
        cache.write_bytes(b"synthetic broken SQLite cache")
        self.calls.clear()
        self.assertEqual(self.recall("orange"), before)
        self.assertFalse(self.calls)
        cache.write_bytes(original)
        self.store.commit(receipt("new-fruit", "yellow plums", anchor="fruit", day=2) + [
            review("new-fruit", ["fruit", "new-fruit"], uid="review-new-fruit", anchor="fruit", day=2)])
        self.assertEqual(self.recall("orange")["items"], [])
        self.assertEqual([(x["anchor"], x["value"], x["match"]) for x in self.recall("plums")["items"]],
                         [("fruit", "yellow plums", "literal")])
        self.assertFalse(self.calls)  # source mismatch did not read/query old vectors
        self.assertNotEqual(self.c.call({"action": "check", "pin": pin, "day": DAY})["status"], "ready")
        self.assertTrue(self.c.build_semantic(DAY))
        self.assertEqual([r["anchor"] for r in self.recall("citrus")["items"]], ["orchard"])
        cache.unlink()
        self.calls.clear()
        self.assertEqual(self.recall("plums")["items"][0]["value"], "yellow plums")
        self.assertFalse(self.calls)
        self.assertFalse(cache.exists())  # no read-triggered rebuild

    def test_semantic_config_is_neither_a_wire_field_nor_a_session_grant(self):
        from unittest.mock import patch
        self.assertTrue(self.c.configure_semantic(self.encoder))
        self.assertTrue(self.c.build_semantic(DAY))
        peer = Client(self.w, "unit")
        self.addCleanup(peer.close)
        self.calls.clear()
        with patch("memorystrata.semantic_sqlite._connection") as opened:
            self.assertEqual(peer.call({"action": "recall", "day": DAY, "mode": "question", "query": "citrus"})["items"], [])
            self.assertEqual(self.recall("orange", semantic=True), {"status": "denied"})
            self.assertFalse(peer.configure_semantic({"encoder": "synthetic-local"}))
            # A normal explicit session retirement clears its opt-in;
            # the already-built derivative never reissues authority.
            self.c.close()
            self.assertFalse(self.c.configure_semantic(self.encoder))
            self.assertFalse(self.c.build_semantic(DAY))
            self.assertEqual(self.recall("orange"), {"status": "denied"})
            opened.assert_not_called()
        self.assertFalse(self.calls)

    def test_missing_optional_sqlite_clears_previous_opt_in(self):
        from importlib import import_module
        from unittest.mock import patch

        lexical = self.recall("orange")
        self.assertTrue(self.c.configure_semantic(self.encoder))
        self.assertTrue(self.c.build_semantic(DAY))
        self.assertEqual(self.recall("orange")["items"][0]["match"], "hybrid")
        self.calls.clear()
        # Force the real optional module import to encounter an unavailable
        # sqlite3 dependency, while preserving the previous in-process opt-in.
        with patch.dict(sys.modules, {"sqlite3": None}):
            sys.modules.pop("memorystrata.semantic_sqlite", None)
            with self.assertRaises(ModuleNotFoundError) as missing:
                import_module("memorystrata.semantic_sqlite")
            self.assertEqual(missing.exception.name, "sqlite3")
            self.assertFalse(self.c.configure_semantic({"model": "invalid"}))
            self.assertEqual(self.recall("orange"), lexical)
            self.assertFalse(self.c.build_semantic(DAY))
            self.assertTrue(self.c.configure_semantic(None))
        # Restoring the optional module cannot revive the old opt-in.
        self.assertEqual(self.recall("orange"), lexical)
        self.assertFalse(self.c.build_semantic(DAY))
        self.assertFalse(self.calls)

    def test_current_ordinary_refusal_prevents_optional_cache_and_lexical_disclosure(self):
        from unittest.mock import patch
        self.assertTrue(self.c.configure_semantic(self.encoder))
        self.assertTrue(self.c.build_semantic(DAY))
        self.calls.clear()
        # New #433 ordinary same-session fixture. No stored or stale grant,
        # cross-scope/protected access, OS privilege or regrant experiment.
        self.c.gate.authorize(self.c.session, "unit", "private", allow=False)
        with patch("memorystrata.semantic_sqlite._connection") as opened:
            self.assertEqual(self.recall("orange", required=["fruit"]), {"status": "denied"})
            self.assertEqual(self.recall("orange")["items"], [])
            self.assertFalse(self.c.configure_semantic(self.encoder))
            self.assertFalse(self.c.build_semantic(DAY))
            opened.assert_not_called()
        self.assertFalse(self.calls)
