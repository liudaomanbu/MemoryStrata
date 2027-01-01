"""Account for the whole task, not merely a step or a stale working copy."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from shutil import which
from stat import S_IFDIR, S_IFLNK
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata.tasks import status
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid, Stale
from test_journal import receipt, review, event, apply, DAY


def task(uid, phase, previous=None, tid="task", **params):
    ground = {} if previous else {"goal": "ship the feature"}
    return event(uid, "task", task=tid, phase=phase, previous=previous, reason="owner decision",
                 **ground, **params)


def handoff(step):
    return {"goal": "three checks", "next": step, "ruled_out": "not encoding",
            "constraints": "only parser", "pointers": "local test summary"}


@unittest.skipUnless(which("git"), "requires Git")
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.w = Workspace.create(Path(tmp)/"project", default_config("unit"))
        self.client = self.w.issue()

    def test_stable_lock_allows_reopened_workspace_writes(self):
        w = self.w
        lock = w.lockfile
        initial = lock.lstat()
        w.owner("private", [task("start", "active")], expected=0)
        reopened = Workspace(w.root)
        reopened.owner("private", [task("pause", "paused", "start")], expected=1)
        self.assertEqual(w.broker.stores["private"].read().version, 2)
        self.assertEqual(status(reopened.broker.stores["private"].read(), "unit", "task", DAY)["phase"],
                         "paused")
        actual = lock.lstat()
        self.assertEqual((actual.st_dev, actual.st_ino), (initial.st_dev, initial.st_ino))
        self.assertEqual(lock.read_bytes(), b"1")

    def _assert_lock_refusal(self, observations, reason):
        # Model ordinary erroneous metadata without changing the actual
        # file, creating linked paths, or performing real races.
        w = self.w
        lock = w.lockfile
        current = (w.root / "current.json").read_bytes()
        store = w.broker.stores["private"]
        original = store.inputs()
        original_lstat = type(lock).lstat
        metadata = iter(observations)

        def observe(path):
            if path == lock:
                info = next(metadata)
                if isinstance(info, OSError):
                    raise info
                return info
            return original_lstat(path)

        with patch.object(type(lock), "lstat", observe):
            with self.assertRaisesRegex(Invalid, reason):
                w.owner("private", [task("start", "active")], expected=0)
        self.assertEqual(store.inputs(), original)
        self.assertEqual((w.root / "current.json").read_bytes(), current)
        self.assertEqual(lock.read_bytes(), b"1")

    def test_invalid_lock_metadata_refuses_before_owner_write(self):
        initial = self.w.lockfile.lstat()
        valid = {key: getattr(initial, key) for key in ("st_mode", "st_size", "st_dev", "st_ino")}
        for info, reason in (
            (FileNotFoundError(), "workspace lock unavailable"),
            (SimpleNamespace(**{**valid, "st_size": 0}), "invalid workspace lock file"),
            (SimpleNamespace(**{**valid, "st_mode": S_IFDIR}), "invalid workspace lock file"),
            (SimpleNamespace(**{**valid, "st_mode": S_IFLNK}), "invalid workspace lock file"),
            (SimpleNamespace(**{**valid, "st_ino": 0}), "workspace lock identity unavailable"),
        ):
            with self.subTest(reason=reason):
                self._assert_lock_refusal([info], reason)

    def test_lock_identity_mismatch_refuses_before_owner_write(self):
        initial = self.w.lockfile.lstat()
        valid = {key: getattr(initial, key) for key in ("st_mode", "st_size", "st_dev", "st_ino")}
        for key in ("st_dev", "st_ino"):
            changed = SimpleNamespace(**{**valid, key: valid[key] + 1})
            with self.subTest(field=key, stage="open"):
                self._assert_lock_refusal([changed], "workspace lock identity changed")
            with self.subTest(field=key, stage="locked"):
                self._assert_lock_refusal([initial, changed], "workspace lock identity changed")
        with self.subTest(stage="locked-missing"):
            self._assert_lock_refusal([initial, FileNotFoundError()], "workspace lock unavailable")
        # Refusals leave a normal, reusable lock object and unchanged ledger.
        self.w.owner("private", [task("start", "active")], expected=0)
        self.assertEqual(self.w.broker.stores["private"].read().version, 1)

    def test_issue_refreshes_device_id_and_preserves_original_capture(self):
        from memorystrata.client import Client

        w = self.w
        old = Client(w, "unit", harness="codex")
        self.addCleanup(old.close)
        old_profile = old.session.profile
        self.assertEqual(old_profile.device_id, w.device_id)
        first = old.call({"action": "capture", "id": "old-original", "text": "Synthetic original one"})
        self.assertEqual(first["status"], "received")
        store = w.broker.stores["private"]
        original = deepcopy(store.read().events[first["receipt"]])

        Workspace(w.root).set_device_id("node-new")
        self.assertEqual(w.device_id, old_profile.device_id)
        fresh = Client(w, "unit", harness="codex")
        self.addCleanup(fresh.close)
        self.assertEqual(w.device_id, "node-new")
        self.assertEqual(fresh.session.profile, replace(old_profile, device_id="node-new"))
        # An already-issued profile is immutable; the engine's existing
        # natural TTL renewal compares this whole profile against the old one.
        self.assertEqual(old.session.profile, old_profile)
        self.assertNotEqual(fresh.session.profile, old.session.profile)
        second = fresh.call({"action": "capture", "id": "new-original", "text": "Synthetic original two"})
        self.assertEqual(second["status"], "received")
        book = store.read()
        self.assertEqual(book.version, 2)
        self.assertEqual(book.events[first["receipt"]], original)
        self.assertEqual(book.raw[first["receipt"]]["device_id"], old_profile.device_id)
        self.assertEqual(book.raw[second["receipt"]]["device_id"], "node-new")
        self.assertEqual(book.raw[second["receipt"]]["harness"], "codex")

    def test_issue_keeps_explicit_profile_device_id_after_owner_rename(self):
        from memorystrata.client import Client

        cfg = deepcopy(self.w.config)
        cfg["profiles"]["local"]["device_id"] = "node-profile"
        w = self.w.change(cfg=cfg)
        Workspace(w.root).set_device_id("node-new")
        # The strict local node read belongs only to the default branch.
        with patch("memorystrata.workspace._load_device_id",
                   side_effect=AssertionError("explicit profile need not read node identity")):
            c = Client(w, "unit", harness="codex")
        self.addCleanup(c.close)
        self.assertEqual(c.session.profile.device_id, "node-profile")
        self.assertEqual(c.session.profile.harness, "codex")
        answer = c.call({"action": "capture", "id": "explicit-original", "text": "Synthetic explicit profile"})
        self.assertEqual(answer["status"], "received")
        book = w.broker.stores["private"].read()
        self.assertEqual(book.raw[answer["receipt"]]["device_id"], "node-profile")

    def test_issue_refuses_missing_or_invalid_current_node_without_writes(self):
        w = self.w
        node = w.root / "node.json"
        original_node = node.read_bytes()
        current = (w.root / "current.json").read_bytes()
        store = w.broker.stores["private"]
        original = store.inputs()
        sessions = set(w.broker.sessions)
        cached = w.device_id
        for bad in (None, b"not json", b"[]", b'{"device_id":""}',
                    b'{"device_id":"node-valid","extra":true}',
                    b'{"device_id":"node-one","device_id":"node-two"}',
                    b'{"device_id":false}', b'{"device_id":"../unsafe"}', bytes([255])):
            with self.subTest(bad=bad):
                if bad is None:
                    node.unlink()
                else:
                    node.write_bytes(bad)
                with self.assertRaises(Invalid):
                    w.issue()
                self.assertEqual(w.device_id, cached)
                self.assertEqual(set(w.broker.sessions), sessions)
                self.assertEqual(store.inputs(), original)
                self.assertEqual((w.root / "current.json").read_bytes(), current)
                if bad is None:
                    self.assertFalse(node.exists())
                else:
                    self.assertEqual(node.read_bytes(), bad)
        node.write_bytes(original_node)
        Workspace(w.root).set_device_id("node-restored")
        self.assertEqual(w.issue().profile.device_id, "node-restored")

    def test_issue_reads_and_signs_under_same_workspace_lock(self):
        from memorystrata import workspace

        w = self.w
        Workspace(w.root).set_device_id("node-new")
        real_lock, real_load, real_issue = workspace.locked, workspace._load_device_id, w.broker.issue
        events = []

        @contextmanager
        def observe_lock(path):
            self.assertEqual(path, w.lockfile)
            with real_lock(path):
                events.append("lock")
                yield
                events.append("release")

        def observe_read(root, *args, **kwargs):
            self.assertEqual(events, ["lock"])
            events.append("read")
            return real_load(root, *args, **kwargs)

        def observe_issue(profile):
            self.assertEqual(events, ["lock", "read"])
            self.assertEqual(profile.device_id, "node-new")
            events.append("issue")
            return real_issue(profile)

        with (patch.object(workspace, "locked", observe_lock),
              patch.object(workspace, "_load_device_id", observe_read),
              patch.object(w.broker, "issue", observe_issue)):
            session = w.issue()
        self.assertEqual(events, ["lock", "read", "issue", "release"])
        self.assertEqual(session.profile.device_id, "node-new")

    def test_text_and_batch_intake_issue_before_locked_collection(self):
        import memorystrata.intake as intake_module
        from memorystrata import workspace
        from memorystrata.journal import stable

        w = self.w
        store = w.broker.stores["private"]
        root = w.root.parent
        old_path, new_path = root/"old.txt", root/"new.txt"
        other1, other2, manifest = root/"one.txt", root/"two.txt", root/"manifest.json"
        for path, text in ((old_path, "Synthetic earlier original"), (new_path, "Synthetic newer original"),
                           (other1, "Synthetic batch one"), (other2, "Synthetic batch two")):
            path.write_text(text, encoding="utf-8")
        manifest.write_bytes(stable({"files": [{"id": "one", "path": str(other1)},
                                               {"id": "two", "path": str(other2)}]}))
        original_device = w.device_id
        sessions = set(w.broker.sessions)
        real_lock, real_selected = workspace.locked, intake_module._selected
        real_collect, real_batch = w.broker.collect, w.broker.collect_selected
        inside = False
        events, rechecked = [], []

        @contextmanager
        def observe_lock(path):
            nonlocal inside
            self.assertEqual(path, w.lockfile)
            # Fail before attempting a nested OS lock even on a regression.
            # Only ordinary sequential lock acquisitions are exercised.
            self.assertFalse(inside, "nested workspace lock")
            with real_lock(path):
                inside = True
                events.append("lock")
                try:
                    yield
                finally:
                    inside = False
                    events.append("release")

        def observe_selected(path, *args):
            if inside:
                rechecked.append(path)
            return real_selected(path, *args)

        def observe_collect(*args, **kwargs):
            self.assertTrue(inside, "collection must hold workspace lock")
            return real_collect(*args, **kwargs)

        def observe_batch(*args, **kwargs):
            self.assertTrue(inside, "batch collection must hold workspace lock")
            return real_batch(*args, **kwargs)

        def approve(operation, recheck_paths):
            events.clear()
            rechecked.clear()
            with (patch.object(workspace, "locked", observe_lock),
                  patch.object(intake_module, "locked", observe_lock),
                  patch.object(intake_module, "_selected", observe_selected),
                  patch.object(w.broker, "collect", observe_collect),
                  patch.object(w.broker, "collect_selected", observe_batch)):
                answer = operation()
            self.assertEqual(answer["status"], "received")
            self.assertEqual(events, ["lock", "release", "lock", "release"])
            self.assertEqual(rechecked, recheck_paths)
            self.assertEqual(set(w.broker.sessions), sessions)
            return answer

        def preview(path, external):
            return intake_module.intake(w, "unit", path=path, external=external)["approve"]

        first_ticket = preview(old_path, "old")
        first = approve(lambda: intake_module.intake(w, "unit", path=old_path, external="old",
                                                     approve=first_ticket), [old_path])["receipt"]
        original_event = deepcopy(store.read().events[first])
        # A preview is not a session; sign only when approved, using the
        # trusted node identity at issuance even if the preview predates it.
        second_ticket = preview(new_path, "new")
        Workspace(w.root).set_device_id("node-single")
        second = approve(lambda: intake_module.intake(w, "unit", path=new_path, external="new",
                                                      approve=second_ticket), [new_path])["receipt"]
        second_event = deepcopy(store.read().events[second])
        batch_ticket = intake_module.batch_intake(w, "unit", manifest=manifest)["approve"]
        Workspace(w.root).set_device_id("node-batch")
        rows = approve(lambda: intake_module.batch_intake(w, "unit", manifest=manifest,
                                                          approve=batch_ticket),
                       [manifest, other1, other2])["receipts"]
        book = store.read()
        self.assertEqual(len(rows), 2)
        self.assertEqual(book.version, 4)
        self.assertEqual(book.events[first], original_event)
        self.assertEqual(book.events[second], second_event)
        self.assertEqual(book.raw[first]["device_id"], original_device)
        self.assertEqual(book.raw[second]["device_id"], "node-single")
        self.assertEqual([book.raw[r]["device_id"] for r in rows], ["node-batch", "node-batch"])
        self.assertEqual(w.device_id, "node-batch")

    def test_thread_generation_follows_explicit_focus_not_reopened_name(self):
        from memorystrata.client import Client
        from memorystrata.journal import parse, stable

        w = self.w
        w.owner("private", [task("round-old", "active", tid="alpha")], expected=0)
        a = Client(w, "unit")
        peer = Client(w, "unit")
        other = Client(Workspace(w.root), "unit")
        for c in (a, peer, other):
            self.addCleanup(c.close)
        first = a.call({"action": "handoff", "task": "alpha", "level": "private",
                        "expected_generation": None})
        self.assertEqual(first, {"status": "absent", "generation": "round-old", "version": None})
        wrote = a.call({"action": "handoff", "task": "alpha", "level": "private",
                        "expected_generation": first["generation"], "previous": first["version"],
                        "content": handoff("verified ordinary step")})
        self.assertEqual(wrote["status"], "ready")
        lease = w.root / "runtime" / "threads" / (a.session.thread_id + ".json")
        self.assertEqual(parse(lease.read_bytes())["generation"], "round-old")

        def workspace_bytes():
            return {p.relative_to(w.root): p.read_bytes()
                    for p in w.root.rglob("*") if p.is_file()}

        def check(observer, generation, counts):
            before = workspace_bytes()
            board = observer.call({"action": "board", "day": DAY, "level": "private"})
            rows = observer.call({"action": "tasks", "day": DAY, "level": "private",
                                  "task": "alpha", "include_runtime": True})
            self.assertEqual(board["status"], "ready")
            self.assertEqual(rows["status"], "ready")
            card = next(r for r in board["tasks"] if r["task"] == "alpha")
            self.assertEqual((card["generation"], card["active_threads"]), (generation, counts))
            self.assertEqual((rows["items"][0]["generation"], rows["items"][0]["active_threads"]),
                             (generation, counts))
            self.assertEqual(workspace_bytes(), before)
            return board

        for observer in (peer, other):
            check(observer, "round-old", [a.session.thread_id])
        owner = Workspace(w.root)
        owner.owner("private", [task("finished", "completed", "round-old", tid="alpha", confirm=True)],
                    expected=1)
        owner.owner("private", [task("round-new", "active", "finished", tid="alpha", reopen=True)],
                    expected=2)
        self.assertFalse(list((w.root / "work").iterdir()))
        for observer in (peer, other):
            board = check(observer, "round-new", [])
            stale = next(t for t in board["threads"] if t["thread_id"] == a.session.thread_id)
            self.assertEqual(stale["generation"], "round-old")
        # Ordinary board refresh and a note update are not an explicit refocus.
        a.call({"action": "board", "day": DAY, "level": "private"})
        a.call({"action": "board", "day": DAY, "level": "private", "note": "waiting"})
        self.assertEqual(parse(lease.read_bytes())["generation"], "round-old")
        check(peer, "round-new", [])
        check(other, "round-new", [])

        # An ordinary incomplete synthetic lease is not evidence of the new
        # generation. Read-only observation does not rewrite or repair it.
        record = parse(lease.read_bytes())
        del record["generation"]
        lease.write_bytes(stable(record))
        stale = next(t for t in check(other, "round-new", [])["threads"]
                     if t["thread_id"] == a.session.thread_id)
        self.assertIsNone(stale["generation"])
        self.assertNotIn("generation", parse(lease.read_bytes()))

        focused = a.call({"action": "board", "day": DAY, "level": "private", "task": "alpha"})
        self.assertEqual(focused["self"]["generation"], "round-new")
        for observer in (peer, other):
            check(observer, "round-new", [a.session.thread_id])
        cleared = a.call({"action": "board", "day": DAY, "clear_focus": True})
        self.assertIsNone(cleared["self"]["generation"])
        self.assertIsNone(cleared["self"]["task"])
        self.assertFalse(lease.exists())
        for observer in (peer, other):
            check(observer, "round-new", [])

    def test_focus_generation_does_not_cross_scope_or_level(self):
        from memorystrata.client import Client
        from memorystrata.journal import parse

        # Both partitions are ordinary, explicitly authorized synthetic data.
        cfg = default_config("unit")
        cfg["levels"] = ["public", "private"]
        cfg["scopes"] = {"unit": "public", "other": "private"}
        cfg["profiles"]["local"]["scopes"] = ["unit", "other"]
        w = Workspace.create(self.w.root.parent / "scoped", cfg)
        w.owner("public", [task("open-one", "active", tid="alpha")], expected=0)
        w.owner("private", [task("private-one", "active", tid="alpha"),
                            task("other-one", "active", tid="alpha", scope="other")], expected=0)
        a, b, peer = Client(w, "unit"), Client(w, "unit"), Client(Workspace(w.root), "unit")
        other = Client(Workspace(w.root), "other")
        for c in (a, b, peer, other):
            self.addCleanup(c.close)
        first = a.call({"action": "board", "day": DAY, "task": "alpha", "level": "public"})
        self.assertEqual(first["self"]["generation"], "open-one")
        second = b.call({"action": "board", "day": DAY, "task": "alpha", "level": "private"})
        self.assertEqual(second["self"]["generation"], "private-one")
        board = peer.call({"action": "board", "day": DAY})
        self.assertEqual({x["level"]: x["active_threads"] for x in board["tasks"]},
                         {"public": [a.session.thread_id], "private": [b.session.thread_id]})
        self.assertEqual(other.call({"action": "board", "day": DAY})["tasks"][0]["active_threads"], [])
        # A note-only change at another level must not inherit the old
        # task identity. A same-name task isn't an implicit refocus.
        switched = a.call({"action": "board", "day": DAY, "level": "private", "note": "checking"})
        self.assertIsNone(switched["self"]["task"])
        self.assertIsNone(switched["self"]["generation"])
        scoped = w.touch_thread(b.session, "other", level="private", note="switching")
        self.assertIsNone(scoped["task"])
        self.assertIsNone(scoped["generation"])
        self.assertEqual(other.call({"action": "board", "day": DAY})["tasks"][0]["active_threads"], [])
        self.assertEqual({x["level"]: x["active_threads"]
                          for x in peer.call({"action": "board", "day": DAY})["tasks"]},
                         {"public": [], "private": []})
        self.assertIsNone(parse((w.root / "runtime" / "threads" /
                                (b.session.thread_id + ".json")).read_bytes())["generation"])

    def test_config_change_and_freeze(self):
        with self.assertRaises(FileExistsError):
            Workspace.create(self.w.root, self.w.config)
        updated = deepcopy(self.w.config)
        updated["rules"]["unit"] = {"style": "short"}
        updated["profiles"]["local"]["model"] = "declared-v1"
        updated["skills"] = [
            {"name": name, "kind": kind, "scope": "unit", "level": "private",
             "satisfied_by": ["declared-v1", "unspecified"], "trigger": "test", "body": "details"}
            for name, kind in (("guide", "procedure"), ("extra", "capability"))]
        fresh = self.w.change(cfg=updated)
        self.assertEqual(self.w.guidance(self.client, "unit")["status"], "denied")
        active = fresh.issue()
        result = fresh.guidance(active, "unit")
        self.assertEqual([s["name"] for s in result["skills"]], ["guide", "extra"])
        self.assertNotIn("details", str(result))
        self.assertEqual(fresh.guidance(active, "unit", skill="extra")["body"], "details")
        stopped = fresh.change(paused=True)
        self.assertEqual(fresh.broker.collect(active, "unit", "event", "untrusted")["status"], "denied")
        with self.assertRaises(Invalid):
            stopped.issue()
        restarted = stopped.change(paused=False)
        self.assertTrue(restarted.active())
        self.assertFalse(fresh.active())
        with self.assertRaises(Invalid):
            self.w.change(paused=False)

    def test_handoff_owner_or_client_cannot_skip_goals(self):
        w = self.w
        w.owner("private", [task("step", "active", requirements={"channel": "A"})], expected=0)
        args = (self.client, "private", "unit", "task")
        first = w.handoff(*args, content=handoff("step 1"))
        other = w.issue()
        self.assertEqual(first, w.handoff(other, *args[1:]))
        w.handoff(*args, content=handoff("step 2"), previous=first["version"])
        with self.assertRaises(Stale):
            w.handoff(other, *args[1:], content=handoff("stale"), previous=first["version"])
        with self.assertRaises(Invalid):
            w.owner("private", [task("bad", "completed", "step", confirm=True)], expected=1)
        w.owner("private", [task("pause", "paused", "step")], expected=1)
        self.assertEqual(w.handoff(*args)["content"]["next"], "step 2")
        w.owner("private", receipt("a", "A")+[review("a", ["a"])], expected=2)
        with self.assertRaises(Invalid):
            w.owner("private", [task("no", "completed", "pause")], expected=5)
        done = task("finish", "completed", "pause", confirm=True)
        w.owner("private", [done], expected=5)
        self.assertFalse(list((w.root/"work").iterdir()))
        self.assertNotIn(b"step 2", w.broker.stores["private"].inputs())
        w.owner("private", [task("again", "active", "finish", reopen=True)], expected=6)
        self.assertEqual(w.handoff(*args)["status"], "absent")
        w.handoff(*args, content=handoff("new plan"))
        w.owner("private", [done], expected=5)
        self.assertEqual(w.handoff(*args)["content"]["next"], "new plan")

    def test_new_completion_rejects_a_conflicting_candidate_in_same_atomic_batch(self):
        w = self.w
        req = task("begin", "active", requirements={"channel": "A"})
        w.owner("private", [req]+receipt("a", "A")+[review("a", ["a"])], expected=0)
        done = task("finish", "completed", "begin", confirm=True, day=2)
        latest = receipt("b", "B", when="2032-01-02", day=2)
        store = w.broker.stores["private"]
        initial = store.inputs()
        with self.assertRaisesRegex(Invalid, "acceptance criteria"):
            w.owner("private", latest+[done], expected=4)
        self.assertEqual(store.inputs(), initial)
        w.owner("private", latest, expected=4)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["missing"], ["channel"])
        with self.assertRaisesRegex(Invalid, "acceptance criteria"):
            w.owner("private", [done], expected=6)
        w.owner("private", [review(None, ["b"], uid="reject-b", when="2032-01-02", day=2)],
                expected=6)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["missing"], [])
        w.owner("private", [done], expected=7)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["effective_phase"], "completed")

    def test_existing_completion_is_replayable_but_live_status_reports_missing(self):
        from memorystrata.ledger import package, unpackage
        from memorystrata.journal import read_snapshot, reconstruct

        req = task("begin", "active", requirements={"channel": "A"})
        prior = [req]+receipt("a", "A")+[review("a", ["a"])]
        later = receipt("b", "B", when="2032-01-02", day=2)
        done = task("finish", "completed", "begin", confirm=True, day=2)
        # Complete the task with reviewed day-level evidence through the
        # current writer, then receive later unreviewed competing evidence.
        store = self.w.broker.stores["private"]
        self.w.owner("private", prior+[done], expected=0)
        self.w.owner("private", later, expected=len(prior)+1)
        recorded = store.read()
        self.assertNotIn("acceptance_clock", recorded.events["finish"]["data"])
        snapshot, _, _ = reconstruct("private", [recorded.events[e["id"]]
                                                   for e in prior+[done]+later])
        contents = package(snapshot)
        clean, _, b = read_snapshot(unpackage(contents))
        self.assertEqual(package(clean), contents)
        projected = status(b, "unit", "task", "2032-01-02")
        self.assertEqual((projected["phase"], projected["effective_phase"], projected["missing"]),
                         ("completed", "awaiting_evidence", ["channel"]))
        self.assertEqual(status(b, "unit", "task", DAY)["missing"], [])


class FollowUp(unittest.TestCase):
    def test_match_unit_partial_conflicts_and_reopening(self):
        criteria = {"requirements": {"a": "mm", "b": "g"},
                    "match": {"subject": "sample", "batch": "session", "category": "series",
                              "start": DAY, "end": DAY}}
        start = task("start", "awaiting_evidence", **criteria)
        report = {"subject": "sample", "batch": "session", "category": "series",
                  "sampled": DAY, "units": {"a": "mm", "b": "g"}, "locator": "synthetic page one"}

        def part(key, raw):
            return receipt(key, "1", anchor=key, report=raw)+[review(key, [key], uid="ok-"+key, anchor=key)]

        a, b = [part(k, report) for k in ("a", "b")]
        for bad in ({"subject": "other"}, {"batch": "other"}, {"sampled": "2031-12-31"},
                    {"units": {"b": "ml"}}):
            book = apply([start]+a+part("b", {**report, **bad}))
            self.assertEqual(status(book, "unit", "task", DAY)["missing"], ["b"])
        double = apply([start, task("duplicate", "awaiting_evidence", tid="another", **criteria)]+a+b)
        self.assertFalse(status(double, "unit", "task", DAY)["can_confirm"])
        book = apply([start]+a+b)
        self.assertTrue(status(book, "unit", "task", DAY)["can_confirm"])
        book.accept(task("finish", "completed", "start", confirm=True))
        self.assertEqual(status(book, "unit", "task", DAY)["effective_phase"], "completed")
        for step in receipt("new", "2", anchor="b", checked=True, report=report):
            book.accept(step)
        self.assertEqual(status(book, "unit", "task", DAY)["effective_phase"], "awaiting_evidence")
