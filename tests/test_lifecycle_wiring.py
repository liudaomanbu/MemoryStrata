"""Synthetic public callbacks and a verified-stream adapter fixture, not vendor integration."""
from dataclasses import asdict
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Barrier, Event, RLock, Thread
from time import sleep
import unittest
from unittest.mock import patch

from memorystrata.access import Profile
from memorystrata.client import Client
from memorystrata.compaction import OwnedLifecycleAdapter, SessionCompactionRegistry, TrustedCompaction
from memorystrata.hook import COMPACT, START, normalize_hook, public_start_hint
from memorystrata.lifecycle import Kind, LifecycleEvent
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config


class PublicHookWiring(unittest.TestCase):
    def test_both_existing_dialects_keep_their_fixed_startup_output(self):
        for dialect in ("codex", "claude-code"):
            for source, expected in (("startup", START), ("resume", START), ("compact", COMPACT)):
                with self.subTest(dialect=dialect, source=source):
                    native = {"hook_event_name": "SessionStart", "session_id": "session-a", "source": source}
                    self.assertEqual(public_start_hint(normalize_hook(dialect, native)), expected)

    def test_public_adapter_can_display_a_reminder_but_not_promote_other_events(self):
        self.assertEqual(public_start_hint(LifecycleEvent(Kind.COMPACTION_REMINDER, "sample")), COMPACT)
        for kind in (Kind.INPUT, Kind.TURN_END, Kind.COMPACTION_START, Kind.COMPACTION_END):
            self.assertIsNone(public_start_hint(LifecycleEvent(kind, "sample", prompt="synthetic marker")))
        with self.assertRaises(Invalid):
            public_start_hint(LifecycleEvent(Kind.COMPACTION_REMINDER))
        with self.assertRaises(Invalid):
            public_start_hint({"kind": "startup"})


# No commercial host is assumed to implement this invented event format.
def fixture_decoder(row, bound_context):
    context, phase, turn, operation = row
    if context != bound_context or phase == "ordinary":
        return None
    kind = {"begin": Kind.COMPACTION_START, "finish": Kind.COMPACTION_END, "done": Kind.TURN_END}[phase]
    return LifecycleEvent(kind, context, turn_id=turn, operation_id=operation,
                          terminal="completed" if phase == "done" else None)


@unittest.skipUnless(which("git"), "requires Git")
class OwnedStreamWiring(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        self.w = Workspace.create(self.root, default_config("sample"))
        self.source = object()
        self.bridge = self.bind(fixture_decoder)
        self.before = self.client(self.w)
        self.start = {"action": "start", "day": "2020-01-01"}

    def bind(self, decoder):
        return OwnedLifecycleAdapter(self.w, "sample", "session-a", source=self.source, decode=decoder)

    def client(self, w):
        c = Client(w, "sample")
        self.addCleanup(c.close)
        return c

    def send(self, phase):
        return self.bridge.observe(("session-a", phase, "t1", "op1"), source=self.source)

    def test_owned_synthetic_stream_retires_old_connection_once_and_requires_rebind(self):
        before = self.before.call(self.start)
        self.assertEqual(before["status"], "selected")
        self.assertTrue(self.send("begin"))
        epochs = Workspace(self.root).context_epochs
        self.assertFalse(self.send("begin"))
        self.assertEqual(Workspace(self.root).context_epochs, epochs)
        self.assertEqual(self.before.call(self.start), {"status": "denied"})
        self.assertEqual(self.before.call({"action": "refresh", "day": "2020-01-01",
                                           "snapshot": before["snapshot"]}), {"status": "denied"})
        with self.assertRaises(Invalid):
            self.bridge.rebind(Workspace(self.root))
        self.assertFalse(self.send("finish"))
        self.assertFalse(self.send("done"))
        self.assertFalse(self.bridge.safe_to_dispatch())
        fresh = self.client(Workspace(self.root))
        self.bridge.rebind(fresh.w)
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.assertEqual(fresh.call(self.start)["status"], "selected")
        self.assertEqual(self.before.call(self.start), {"status": "denied"})
        self.assertFalse(self.send("begin"))
        self.assertEqual(Workspace(self.root).context_epochs, epochs)

    def test_unbound_input_is_ignored_before_decode(self):
        seen = []
        bridge = self.bind(lambda row, ctx: seen.append(row))
        row = ("session-a", "begin", "t1", "op1")
        self.assertFalse(bridge.observe(row, source=object()))
        self.assertEqual(seen, [])
        self.assertEqual(Workspace(self.root).context_epochs, {})
        self.assertEqual(self.before.call(self.start)["status"], "selected")

    def test_other_context_and_unrelated_verified_notification_do_not_rotate(self):
        self.assertFalse(self.bridge.observe(("session-b", "begin", "t1", "op1"), source=self.source))
        self.assertFalse(self.send("ordinary"))
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.assertEqual(Workspace(self.root).context_epochs, {})

    def test_failed_decoder_stops_bound_dispatch_without_echoing_its_input(self):
        def gap(row, context):
            raise ValueError("synthetic native detail")
        bridge = self.bind(gap)
        with self.assertRaisesRegex(Invalid, "^unreadable owned lifecycle event; bind a fresh verified stream$"):
            bridge.observe("fixture", source=self.source)
        self.assertFalse(bridge.safe_to_dispatch())
        with self.assertRaises(Invalid):
            bridge.rebind(Workspace(self.root))
        self.assertEqual(Workspace(self.root).context_epochs, {})

    def test_bad_decoder_result_is_not_interpreted_as_a_trusted_event(self):
        bridge = self.bind(lambda row, ctx: {"kind": "startup"})
        with self.assertRaises(Invalid):
            bridge.observe("fixture", source=self.source)
        self.assertFalse(bridge.safe_to_dispatch())
        with self.assertRaises(Invalid):
            OwnedLifecycleAdapter(self.w, "sample", "session-a", source="not-an-owned-stream",
                                  decode=fixture_decoder)

    def test_existing_codex_entry_recognizes_only_its_bound_context_compaction(self):
        codex = TrustedCompaction(self.w, "sample", "session-a")
        ordinary = {"method": "item/started", "params": {"threadId": "session-a", "turnId": "t1",
                    "item": {"type": "agentMessage", "id": "op1"}}}
        self.assertFalse(codex.observe(ordinary))
        self.assertTrue(codex.safe_to_dispatch())
        compact = {"method": "item/started", "params": {"threadId": "session-a", "turnId": "t1",
                   "item": {"type": "contextCompaction", "id": "op1"}}}
        self.assertTrue(codex.observe(compact))
        self.assertFalse(codex.safe_to_dispatch())
        self.assertEqual(self.before.call(self.start), {"status": "denied"})


def _codex_record(phase, context_id="context-a", turn_id="turn-a", op_id="op-a"):
    if phase == "turn":
        return {
            "method": "turn/completed",
            "params": {"threadId": context_id, "turn": {"id": turn_id, "status": "completed"}},
        }
    if phase == "ordinary":
        return {
            "method": "item/started",
            "params": {"threadId": context_id, "turnId": turn_id, "item": {"type": "agentMessage", "id": op_id}},
        }
    return {
        "method": "item/" + phase,
        "params": {
            "threadId": context_id,
            "turnId": turn_id,
            "item": {"type": "contextCompaction", "id": op_id},
        },
    }


@unittest.skipUnless(which("git"), "requires Git")
class SessionAuthorityThreadLeaseRetirement(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        self.w = self._seed_workspace(self.root)

    def _seed_workspace(self, root):
        cfg = default_config("sample")
        pub = Profile("public_reader", "unspecified", "local", ("sample",),
                      clearance="public", model_limit="public",
                      environment_limit="public", automatic="public")
        cfg["profiles"]["public_only"] = {**asdict(pub), "scopes": ["sample"]}
        w = Workspace.create(root, cfg)
        sentence = "On 2032-01-01: choose synthetic sapphire."

        def ev(uid, op, **data):
            return {"id": uid, "op": op, "scope": "sample", "at": "2032-01-01T00:00:00Z", "data": data}

        w.owner("private", [
            ev("raw-a", "capture", origin="verified", edition="v1", text=sentence,
               targets=["channel"], authority=False, independent=True, source="pair"),
            ev("read-a", "assess", receipt="raw-a", outcome="ok", claims=[
                {"id": "choice-a", "when": "2032-01-01", "anchor": "channel",
                 "grade": "direct", "direction": "for", "kind": "state",
                 "fragment": sentence, "value": "synthetic sapphire", "replaces": []}]),
            ev("review-a", "review", actor="owner", anchor="channel", when="2032-01-01",
               choose="choice-a", reviewed=["choice-a"], reason="checked fictional original"),
            ev("task-a", "task", task="focus-a", phase="active", previous=None,
               reason="seed synthetic task", goal="Verify synthetic retirement",
               requirements={"channel": None}),
        ], expected=0)
        return w

    def _new_client(self, workspace=None, *, profile="local"):
        target = self.w if workspace is None else workspace
        c = Client(target, "sample", profile=profile)
        self.addCleanup(c.close)
        return c

    def _lease_path(self, workspace, session):
        return workspace.root / "runtime" / "threads" / (session.thread_id + ".json")

    def _focus_board(self, guard, source, *, note="synthetic active focus", task="focus-a"):
        reply = guard.call(
            {"action": "board", "day": "2032-01-05", "task": task, "note": note},
            source=source,
        )
        self.assertEqual(reply["status"], "ready")
        return reply

    def _spy_release(self, workspace, guard):
        calls = []
        real_release = workspace.release_thread

        def tracked(session):
            calls.append((
                session,
                guard._lock._is_owned(),
                guard._registry._lock._is_owned(),
                workspace.broker.lock._is_owned(),
                guard._cleanup_lock.locked(),
            ))
            return real_release(session)

        return calls, patch.object(workspace, "release_thread", side_effect=tracked)

    def test_all_retirement_paths_revoke_preserve_taint_and_release_lease_unlocked(self):
        cases = (
            "compaction_start",
            "stop",
            "observe_decoder_error",
            "observe_unpaired_end",
            "observe_dead_scope",
            "safe_to_dispatch_dead_scope",
            "safe_to_dispatch_revoked_session",
            "record_taint_dead_scope",
            "call_dead_scope",
            "remember_taint_error_in_observe",
            "remember_taint_error_in_stop",
        )
        shared_registry = SessionCompactionRegistry(self.w)
        for idx, mode in enumerate(cases):
            with self.subTest(mode=mode):
                rotates_scope = mode.endswith("_dead_scope")
                if rotates_scope:
                    case_root = Path(self.enterContext(TemporaryDirectory())) / "vault"
                    w = self._seed_workspace(case_root)
                    registry = SessionCompactionRegistry(w)
                else:
                    w = self.w
                    registry = shared_registry
                ctx = f"context-mode-{idx}"
                client = self._new_client(w)
                source = object()
                guard = registry.bind_context(client, ctx, source=source, dialect="codex")
                self._focus_board(guard, source)
                lease = self._lease_path(w, client.session)
                self.assertTrue(lease.is_file())
                self.assertEqual(guard.effective_taint, "private")

                calls, spy = self._spy_release(w, guard)
                with spy:
                    if mode == "compaction_start":
                        self.assertTrue(guard.observe(_codex_record("started", ctx), source=source, sequence=1))
                        self.assertFalse(guard.failed)
                    elif mode == "stop":
                        guard.stop(source=source)
                        self.assertTrue(guard.failed)
                    elif mode == "observe_decoder_error":
                        with self.assertRaisesRegex(
                            Invalid, "^unreadable owned lifecycle event; stop this binding$"
                        ):
                            guard.observe("not-a-codex-dict", source=source, sequence=1)
                        self.assertTrue(guard.failed)
                    elif mode == "observe_unpaired_end":
                        self.assertFalse(guard.observe(_codex_record("completed", ctx), source=source, sequence=1))
                        self.assertTrue(guard.failed)
                    elif mode == "observe_dead_scope":
                        self.assertTrue(w.rotate_context("sample"))
                        self.assertFalse(guard.observe(_codex_record("ordinary", ctx), source=source, sequence=1))
                        self.assertTrue(guard.failed)
                    elif mode == "safe_to_dispatch_dead_scope":
                        self.assertTrue(w.rotate_context("sample"))
                        self.assertFalse(guard.safe_to_dispatch())
                        self.assertTrue(guard.failed)
                    elif mode == "safe_to_dispatch_revoked_session":
                        client.gate.revoke(client.session)
                        self.assertFalse(guard.safe_to_dispatch())
                        self.assertTrue(guard.failed)
                    elif mode == "record_taint_dead_scope":
                        self.assertTrue(w.rotate_context("sample"))
                        with self.assertRaisesRegex(Invalid, "^live context required$"):
                            guard.record_taint(source=source)
                        self.assertTrue(guard.failed)
                    elif mode == "call_dead_scope":
                        self.assertTrue(w.rotate_context("sample"))
                        self.assertEqual(
                            guard.call({"action": "read", "anchor": "channel", "day": "2032-01-05"},
                                       source=source),
                            {"status": "denied"},
                        )
                        self.assertTrue(guard.failed)
                    elif mode == "remember_taint_error_in_observe":
                        with patch.object(
                            guard, "_remember_taint", side_effect=RuntimeError("internal-taint-marker")
                        ):
                            with self.assertRaises(Invalid) as caught:
                                guard.observe(_codex_record("started", ctx), source=source, sequence=1)
                        self.assertEqual(
                            str(caught.exception),
                            "unreadable owned lifecycle event; stop this binding",
                        )
                        self.assertNotIn("internal-taint-marker", str(caught.exception))
                        self.assertTrue(guard.failed)
                    elif mode == "remember_taint_error_in_stop":
                        with patch.object(
                            guard, "_remember_taint", side_effect=RuntimeError("internal-taint-marker")
                        ):
                            with self.assertRaisesRegex(RuntimeError, "^internal-taint-marker$"):
                                guard.stop(source=source)
                        self.assertTrue(guard.failed)

                self.assertFalse(client.gate._live(client.session, "sample"))
                self.assertNotIn(client.session.nonce, client.gate.sessions)
                self.assertEqual(guard.effective_taint, "private")
                self.assertEqual(calls, [(client.session, False, False, False, False)])
                self.assertFalse(lease.exists())

    def test_persistent_lease_removed_from_board_and_start_peer_threads(self):
        registry = SessionCompactionRegistry(self.w)
        client = self._new_client(self.w)
        source = object()
        guard = registry.bind_context(client, "context-a", source=source, dialect="codex")
        self._focus_board(guard, source, note="synthetic peer banner")
        tid = client.session.thread_id
        lease = self._lease_path(self.w, client.session)
        self.assertTrue(lease.is_file())

        # Observe through an independent Workspace instance so only persisted
        # on-disk leases (not shared in-memory Broker sessions) are visible.
        observer = self._new_client(Workspace(self.root))
        before_board = observer.call({"action": "board", "day": "2032-01-05"})
        self.assertIn(tid, [th["thread_id"] for th in before_board["threads"]])
        self.assertIn(tid, before_board["tasks"][0]["active_threads"])
        before_start = observer.call({"action": "start", "day": "2032-01-05"})
        self.assertIn(tid, [th["thread_id"] for th in before_start.get("peer_threads", [])])

        self.assertTrue(guard.observe(_codex_record("started"), source=source, sequence=1))
        self.assertFalse(lease.exists())

        after_board = observer.call({"action": "board", "day": "2032-01-05"})
        self.assertNotIn(tid, [th["thread_id"] for th in after_board["threads"]])
        self.assertNotIn(tid, after_board["tasks"][0]["active_threads"])
        after_start = observer.call({"action": "start", "day": "2032-01-05"})
        self.assertNotIn(tid, [th["thread_id"] for th in after_start.get("peer_threads", [])])

    def test_repeated_retire_is_idempotent_and_cleanup_exceptions_stay_contained(self):
        registry = SessionCompactionRegistry(self.w)
        client = self._new_client(self.w)
        source = object()
        guard = registry.bind_context(client, "context-a", source=source, dialect="codex")
        self._focus_board(guard, source)
        lease = self._lease_path(self.w, client.session)
        self.assertTrue(lease.is_file())

        calls, spy = self._spy_release(self.w, guard)
        with spy:
            self.assertTrue(guard.observe(_codex_record("started"), source=source, sequence=1))
            with self.assertRaises(Invalid):
                guard.observe("bad-payload", source=source, sequence=2)
            guard.stop(source=source)
            guard.stop(source=source)
            guard._retire()
            self.assertFalse(guard.safe_to_dispatch())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], (client.session, False, False, False, False))
        self.assertFalse(lease.exists())

        marker = "synthetic/internal/runtime-dir/th-fixture.json"
        err_idx = 0
        for exc_cls in (OSError, RuntimeError):
            for trigger in ("compaction", "stop", "bad_observe", "dead_scope"):
                err_idx += 1
                with self.subTest(exc=exc_cls.__name__, trigger=trigger):
                    if trigger == "dead_scope":
                        sub_root = Path(self.enterContext(TemporaryDirectory())) / "vault"
                        w = self._seed_workspace(sub_root)
                        reg = SessionCompactionRegistry(w)
                    else:
                        w = self.w
                        reg = registry
                    ctx = f"context-err-{err_idx}"
                    c = self._new_client(w)
                    src = object()
                    g = reg.bind_context(c, ctx, source=src, dialect="codex")
                    self._focus_board(g, src)
                    with patch.object(w, "release_thread", side_effect=exc_cls(marker)) as mocked:
                        if trigger == "compaction":
                            self.assertTrue(g.observe(_codex_record("started", ctx),
                                                      source=src, sequence=1))
                        elif trigger == "stop":
                            g.stop(source=src)
                        elif trigger == "bad_observe":
                            with self.assertRaises(Invalid) as caught:
                                g.observe("corrupt", source=src, sequence=1)
                            self.assertNotIn(marker, str(caught.exception))
                            self.assertIsNone(caught.exception.__cause__)
                        elif trigger == "dead_scope":
                            self.assertTrue(w.rotate_context("sample"))
                            self.assertFalse(g.safe_to_dispatch())
                    mocked.assert_called_once_with(c.session)
                    self.assertFalse(c.gate._live(c.session, "sample"))
                    self.assertEqual(g.effective_taint, "private")

    def test_outer_broker_lock_defers_release_until_unlocked(self):
        registry = SessionCompactionRegistry(self.w)
        client = self._new_client(self.w)
        source = object()
        guard = registry.bind_context(client, "context-a", source=source, dialect="codex")
        self._focus_board(guard, source)
        lease = self._lease_path(self.w, client.session)
        self.assertTrue(lease.is_file())

        calls, spy = self._spy_release(self.w, guard)
        with spy:
            with client.gate.lock:
                guard.stop(source=source)
                self.assertFalse(client.gate._live(client.session, "sample"))
                # Must never call release_thread while Broker.lock is still owned.
                self.assertEqual(calls, [])
                self.assertTrue(lease.is_file())
            self.assertFalse(guard.safe_to_dispatch())

        self.assertEqual(calls, [(client.session, False, False, False, False)])
        self.assertFalse(lease.exists())

    def test_concurrent_workspace_to_broker_lock_order_never_deadlocks(self):
        registry = SessionCompactionRegistry(self.w)
        peer = self._new_client(self.w)
        prepared = []
        for idx in range(32):
            c = self._new_client(self.w)
            src = object()
            ctx = f"context-{idx}"
            g = registry.bind_context(c, ctx, source=src, dialect="codex")
            self._focus_board(g, src, note=f"focus {idx}")
            lease = self._lease_path(self.w, c.session)
            self.assertTrue(lease.is_file())
            prepared.append((idx, c, src, ctx, g, lease))

        workspace_order_lock = RLock()
        real_release = self.w.release_thread
        lock_violations = []

        def strict_locked_release(session):
            if self.w.broker.lock._is_owned():
                lock_violations.append("broker_lock_owned_during_release")
            with workspace_order_lock:
                sleep(0)
                return real_release(session)

        start_barrier = Barrier(2)
        stop_worker = Event()
        worker_errors = []
        forward_cycles = 0

        def forward_locker():
            nonlocal forward_cycles
            try:
                start_barrier.wait(timeout=5.0)
                while not stop_worker.is_set():
                    with workspace_order_lock:
                        sleep(0)
                        with self.w.broker.lock:
                            _ = self.w.broker._live(peer.session, "sample")
                    forward_cycles += 1
            except BaseException as exc:  # pragma: no cover - failure capture
                worker_errors.append(exc)

        with patch.object(self.w, "release_thread", side_effect=strict_locked_release):
            worker = Thread(target=forward_locker, daemon=True)
            worker.start()
            try:
                start_barrier.wait(timeout=5.0)
                for idx, c, src, ctx, g, lease in prepared:
                    if idx % 3 == 0:
                        self.assertTrue(g.observe(_codex_record("started", ctx), source=src, sequence=1))
                    elif idx % 3 == 1:
                        g.stop(source=src)
                    else:
                        c.gate.revoke(c.session)
                        self.assertFalse(g.safe_to_dispatch())
                    self.assertFalse(c.gate._live(c.session, "sample"))
                    self.assertFalse(lease.exists())
            finally:
                stop_worker.set()
                worker.join(timeout=10.0)

        self.assertFalse(worker.is_alive(), "concurrent lock-order worker deadlocked")
        self.assertEqual(worker_errors, [])
        self.assertEqual(lock_violations, [])
        self.assertGreater(forward_cycles, 0)

    def test_lawful_rebind_across_distinct_workspaces_cleans_only_retired_generation_lease(self):
        w1 = self.w
        registry = SessionCompactionRegistry(w1)
        client1 = self._new_client(w1)
        source = object()
        guard = registry.bind_context(client1, "context-a", source=source, dialect="codex")
        self._focus_board(guard, source, note="gen1 focus")
        lease1 = self._lease_path(w1, client1.session)
        self.assertTrue(lease1.is_file())

        calls1, spy1 = self._spy_release(w1, guard)
        with spy1:
            self.assertTrue(guard.observe(_codex_record("started"), source=source, sequence=1))
            self.assertFalse(guard.observe(_codex_record("completed"), source=source, sequence=2))
            self.assertFalse(guard.observe(_codex_record("turn"), source=source, sequence=3, settled=True))

            self.assertEqual(calls1, [(client1.session, False, False, False, False)])
            self.assertFalse(lease1.exists())

            w2 = Workspace(self.root)
            self.assertIsNot(w2, w1)
            self.assertIsNot(w2.broker, w1.broker)
            client2 = self._new_client(w2)
            calls2, spy2 = self._spy_release(w2, guard)
            with spy2:
                self.assertEqual(guard.rebind_context(client2, source=source), "private")
                self._focus_board(guard, source, note="gen2 focus")
                lease2 = self._lease_path(w2, client2.session)
                self.assertTrue(lease2.is_file())
                self.assertFalse(lease1.exists())
                self.assertEqual(len(calls1), 1)
                self.assertEqual(calls2, [])

                guard.stop(source=source)
                self.assertEqual(len(calls1), 1)
                self.assertEqual(calls2, [(client2.session, False, False, False, False)])
                self.assertFalse(lease2.exists())

    def test_deferred_gen1_release_flushes_on_rebind_without_touching_gen2(self):
        w1 = self.w
        registry = SessionCompactionRegistry(w1)
        client1 = self._new_client(w1)
        source = object()
        guard = registry.bind_context(client1, "context-a", source=source, dialect="codex")
        self._focus_board(guard, source, note="gen1 deferred focus")
        lease1 = self._lease_path(w1, client1.session)

        w2 = Workspace(self.root)
        client2 = self._new_client(w2)
        calls1, spy1 = self._spy_release(w1, guard)
        calls2, spy2 = self._spy_release(w2, guard)
        with spy1, spy2:
            with w1.broker.lock:
                self.assertTrue(guard.observe(_codex_record("started"), source=source, sequence=1))
                self.assertFalse(guard.observe(_codex_record("completed"), source=source, sequence=2))
                self.assertFalse(guard.observe(_codex_record("turn"), source=source, sequence=3, settled=True))
                self.assertEqual(calls1, [])
                self.assertTrue(lease1.is_file())
            self.assertEqual(guard.rebind_context(client2, source=source), "private")
            self.assertEqual(calls1, [(client1.session, False, False, False, False)])
            self.assertEqual(calls2, [])
            self.assertFalse(lease1.exists())
            self._focus_board(guard, source, note="gen2 healthy focus")
            self.assertTrue(self._lease_path(w2, client2.session).is_file())

    def test_failed_rebind_never_retires_or_cleans_rebound_session_or_unrelated_context(self):
        registry = SessionCompactionRegistry(self.w)
        client1 = self._new_client(self.w)
        sibling = self._new_client(self.w)
        source, sibling_source = object(), object()
        guard = registry.bind_context(client1, "context-a", source=source, dialect="codex")
        sibling_guard = registry.bind_context(sibling, "context-b", source=sibling_source, dialect="codex")
        self._focus_board(guard, source, note="gen1 focus")
        self._focus_board(sibling_guard, sibling_source, note="sibling focus")
        sibling_lease = self._lease_path(self.w, sibling.session)
        self.assertTrue(sibling_lease.is_file())

        # Complete compaction and rebind to client2; failed attempts afterwards
        # must preserve live client2, its lease, and any proposed candidate.
        self.assertTrue(guard.observe(_codex_record("started"), source=source, sequence=1))
        self.assertFalse(guard.observe(_codex_record("completed"), source=source, sequence=2))
        self.assertFalse(guard.observe(_codex_record("turn"), source=source, sequence=3, settled=True))
        client2 = self._new_client(self.w)
        self.assertEqual(guard.rebind_context(client2, source=source), "private")
        self._focus_board(guard, source, note="gen2 focus")
        lease2 = self._lease_path(self.w, client2.session)
        self.assertTrue(lease2.is_file())

        candidate = self._new_client(self.w)
        calls, spy = self._spy_release(self.w, guard)
        with spy:
            with self.assertRaisesRegex(Invalid, "^owned receiver required$"):
                guard.rebind_context(candidate, source=object())
            with self.assertRaisesRegex(Invalid, "^completed owned compaction required$"):
                guard.rebind_context(candidate, source=source)

        self.assertEqual(calls, [])
        self.assertTrue(guard.safe_to_dispatch())
        self.assertTrue(client2.gate._live(client2.session, "sample"))
        self.assertTrue(candidate.gate._live(candidate.session, "sample"))
        self.assertTrue(lease2.is_file())

        # Now enter ready_to_rebind on separate guards and reject invalid candidates
        # without touching sibling/unrelated/public-limited sessions or their leases.
        for bad_kind in ("sibling_bound", "already_focused_unrelated", "public_ceiling", "non_client"):
            with self.subTest(bad_kind=bad_kind):
                c_old = self._new_client(self.w)
                src = object()
                ctx = f"context-neg-{bad_kind}"
                g = registry.bind_context(c_old, ctx, source=src, dialect="codex")
                self._focus_board(g, src, note=f"old {bad_kind}")
                old_lease = self._lease_path(self.w, c_old.session)
                self.assertTrue(old_lease.is_file())

                sub_calls, sub_spy = self._spy_release(self.w, g)
                with sub_spy:
                    self.assertTrue(g.observe(_codex_record("started", ctx), source=src, sequence=1))
                    self.assertFalse(g.observe(_codex_record("completed", ctx), source=src, sequence=2))
                    self.assertFalse(g.observe(_codex_record("turn", ctx), source=src, sequence=3, settled=True))
                    self.assertEqual(len(sub_calls), 1)
                    self.assertFalse(old_lease.exists())

                    if bad_kind == "sibling_bound":
                        proposed = sibling
                        proposed_lease = sibling_lease
                    elif bad_kind == "already_focused_unrelated":
                        proposed = self._new_client(self.w)
                        self.assertEqual(
                            proposed.call({"action": "board", "day": "2032-01-05", "note": "unrelated focus"})["status"],
                            "ready",
                        )
                        proposed_lease = self._lease_path(self.w, proposed.session)
                        self.assertTrue(proposed_lease.is_file())
                    elif bad_kind == "public_ceiling":
                        proposed = self._new_client(self.w, profile="public_only")
                        proposed_lease = None
                    else:
                        proposed = object()
                        proposed_lease = None

                    with self.assertRaises(Invalid):
                        g.rebind_context(proposed, source=src)

                    # Old session lease is NOT released a second time; proposed session is untouched.
                    self.assertEqual(len(sub_calls), 1)
                    self.assertIs(sub_calls[0][0], c_old.session)
                    self.assertTrue(g.failed)
                    if isinstance(proposed, Client):
                        self.assertTrue(proposed.gate._live(proposed.session, "sample"))
                    if proposed_lease is not None:
                        self.assertTrue(proposed_lease.is_file())
        self.assertTrue(sibling_guard.safe_to_dispatch())
        self.assertTrue(sibling_lease.is_file())

    def test_failed_rebind_under_candidate_broker_lock_defers_flush_until_all_locks_exit(self):
        for candidate_mode in ("same_vault_public_only", "foreign_vault"):
            with self.subTest(candidate_mode=candidate_mode):
                w1 = self.w
                registry = SessionCompactionRegistry(w1)
                client1 = self._new_client(w1)
                source = object()
                ctx = f"context-cand-lock-{candidate_mode}"
                guard = registry.bind_context(client1, ctx, source=source, dialect="codex")
                self._focus_board(guard, source, note=f"gen1 {candidate_mode}")
                lease1 = self._lease_path(w1, client1.session)
                self.assertTrue(lease1.is_file())

                if candidate_mode == "same_vault_public_only":
                    w2 = Workspace(self.root)
                    self.assertIsNot(w2, w1)
                    self.assertIsNot(w2.broker, w1.broker)
                    candidate = self._new_client(w2, profile="public_only")
                else:
                    foreign_root = Path(self.enterContext(TemporaryDirectory())) / "foreign"
                    w2 = self._seed_workspace(foreign_root)
                    candidate = self._new_client(w2)

                calls = []
                real_release = w1.release_thread

                def tracked_with_proposed(session):
                    calls.append((
                        session is client1.session,
                        guard._lock._is_owned(),
                        guard._registry._lock._is_owned(),
                        w1.broker.lock._is_owned(),
                        w2.broker.lock._is_owned(),
                        guard._cleanup_lock.locked(),
                    ))
                    return real_release(session)

                with patch.object(w1, "release_thread", side_effect=tracked_with_proposed):
                    with w1.broker.lock:
                        self.assertTrue(guard.observe(_codex_record("started", ctx),
                                                      source=source, sequence=1))
                        self.assertFalse(guard.observe(_codex_record("completed", ctx),
                                                       source=source, sequence=2))
                        self.assertFalse(guard.observe(_codex_record("turn", ctx),
                                                       source=source, sequence=3, settled=True))
                        self.assertFalse(client1.gate._live(client1.session, "sample"))
                        self.assertEqual(calls, [])
                        self.assertTrue(lease1.is_file())

                    with w2.broker.lock:
                        with self.assertRaises(Invalid):
                            guard.rebind_context(candidate, source=source)
                        self.assertTrue(guard.failed)
                        self.assertTrue(candidate.gate._live(candidate.session, "sample"))
                        # Must NOT flush old w1 lease while proposed w2.broker.lock is still owned.
                        self.assertEqual(calls, [])
                        self.assertTrue(lease1.is_file())
                        if candidate_mode == "same_vault_public_only":
                            # Subsequent checks under the same-vault candidate Broker lock stay deferred too.
                            self.assertFalse(guard.safe_to_dispatch())
                            guard.stop(source=source)
                            self.assertEqual(calls, [])
                            self.assertTrue(lease1.is_file())

                    self.assertFalse(guard.safe_to_dispatch())
                    guard.stop(source=source)

                self.assertEqual(calls, [(True, False, False, False, False, False)])
                self.assertFalse(lease1.exists())
                self.assertTrue(candidate.gate._live(candidate.session, "sample"))

    def test_multi_broker_batch_flush_isolates_per_item_failure_and_respects_sibling_broker_lock(self):
        w1 = self.w
        w2 = Workspace(self.root)
        w3 = Workspace(self.root)
        registry = SessionCompactionRegistry(w1)

        client1 = self._new_client(w1)
        client2 = self._new_client(w2)
        sibling = self._new_client(w3)
        source, sibling_source = object(), object()

        guard = registry.bind_context(client1, "context-batch-a", source=source, dialect="codex")
        _sibling_guard = registry.bind_context(sibling, "context-batch-b",
                                               source=sibling_source, dialect="codex")
        self._focus_board(guard, source, note="batch gen1")
        lease1 = self._lease_path(w1, client1.session)
        self.assertTrue(lease1.is_file())

        calls2 = []
        real_release2 = w2.release_thread

        def tracked_w2(session):
            calls2.append((
                session,
                guard._lock._is_owned(),
                w1.broker.lock._is_owned(),
                w2.broker.lock._is_owned(),
                w3.broker.lock._is_owned(),
            ))
            return real_release2(session)

        with patch.object(w1, "release_thread", side_effect=OSError("synthetic w1 batch error")) as rel1, \
                patch.object(w2, "release_thread", side_effect=tracked_w2):
            with w3.broker.lock:
                self.assertTrue(guard.observe(_codex_record("started", "context-batch-a"),
                                              source=source, sequence=1))
                self.assertFalse(guard.observe(_codex_record("completed", "context-batch-a"),
                                               source=source, sequence=2))
                self.assertFalse(guard.observe(_codex_record("turn", "context-batch-a"),
                                               source=source, sequence=3, settled=True))
                self.assertEqual(guard.rebind_context(client2, source=source), "private")
                self._focus_board(guard, source, note="batch gen2")
                lease2 = self._lease_path(w2, client2.session)
                self.assertTrue(lease2.is_file())
                guard.stop(source=source)
                # Both w1 and w2 leases remain queued while sibling w3.broker.lock is held.
                self.assertEqual(rel1.call_count, 0)
                self.assertEqual(calls2, [])
                self.assertTrue(lease1.is_file())
                self.assertTrue(lease2.is_file())

            self.assertFalse(guard.safe_to_dispatch())

        rel1.assert_called_once_with(client1.session)
        self.assertEqual(calls2, [(client2.session, False, False, False, False)])
        self.assertFalse(lease2.exists())
        # Fixture cleanup removes lease1 via real w1.release_thread.
        w1.release_thread(client1.session)
        self.assertFalse(lease1.exists())

    def test_opaque_lock_without_is_owned_and_fault_injected_revoke_preserve_conservative_boundaries(self):
        class _OpaqueRLock:
            def __init__(self):
                self._inner = RLock()

            def __enter__(self):
                return self._inner.__enter__()

            def __exit__(self, exc_type, exc, tb):
                return self._inner.__exit__(exc_type, exc, tb)

            def acquire(self, blocking=True, timeout=-1):
                return self._inner.acquire(blocking, timeout)

            def release(self):
                return self._inner.release()

        for opaque_target in ("guard_lock", "broker_lock"):
            with self.subTest(opaque_target=opaque_target):
                w = Workspace(self.root)
                reg = SessionCompactionRegistry(w)
                c = self._new_client(w)
                src = object()
                ctx = f"context-opaque-{opaque_target}"
                g = reg.bind_context(c, ctx, source=src, dialect="codex")
                self._focus_board(g, src, note=f"opaque {opaque_target}")
                lease = self._lease_path(w, c.session)
                self.assertTrue(lease.is_file())
                opaque = _OpaqueRLock()
                if opaque_target == "guard_lock":
                    g._lock = opaque
                else:
                    w.broker.lock = opaque

                calls, spy = self._spy_release(w, g)
                with spy:
                    g.stop(source=src)
                    self.assertFalse(g.safe_to_dispatch())

                # Authoritative revocation and guard fuse succeed, while opaque lock
                # conservatively refuses to assume lock-free lease cleanup.
                self.assertTrue(g.failed)
                self.assertFalse(c.gate._live(c.session, "sample"))
                self.assertEqual(g.effective_taint, "private")
                self.assertEqual(calls, [])
                self.assertTrue(lease.is_file())
                w.release_thread(c.session)
                self.assertFalse(lease.exists())

        # Fault-injected Broker.revoke raising before session removal fuses the guard
        # without pretending revocation completed or prematurely deleting the lease.
        w_rev = Workspace(self.root)
        reg_rev = SessionCompactionRegistry(w_rev)
        c_rev = self._new_client(w_rev)
        src_rev = object()
        g_rev = reg_rev.bind_context(c_rev, "context-revoke-fault", source=src_rev, dialect="codex")
        self._focus_board(g_rev, src_rev, note="revoke fault focus")
        lease_rev = self._lease_path(w_rev, c_rev.session)
        self.assertTrue(lease_rev.is_file())

        calls_rev, spy_rev = self._spy_release(w_rev, g_rev)
        with spy_rev:
            with patch.object(c_rev.gate, "revoke", side_effect=RuntimeError("synthetic-revoke-fault")):
                with self.assertRaises(Invalid) as caught:
                    g_rev.observe(_codex_record("started", "context-revoke-fault"),
                                  source=src_rev, sequence=1)
                self.assertNotIn("synthetic-revoke-fault", str(caught.exception))
            self.assertTrue(g_rev.failed)
            self.assertFalse(g_rev.safe_to_dispatch())
            self.assertIs(c_rev.gate.sessions.get(c_rev.session.nonce), c_rev.session)
            self.assertEqual(calls_rev, [])
            self.assertTrue(lease_rev.is_file())

            # Once real revoke can execute, explicit retirement revokes and cleans the lease once.
            g_rev._retire()
            self.assertFalse(c_rev.gate._live(c_rev.session, "sample"))
            self.assertEqual(calls_rev, [(c_rev.session, False, False, False, False)])
            self.assertFalse(lease_rev.exists())
