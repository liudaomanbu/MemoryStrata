"""Ordinary synthetic engine-core contract, no native transports or providers."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.local_engine import LocalEngineCore, stop_reason
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config


DAY = "2020-05-02"


class SchedulingDecisionTests(unittest.TestCase):
    def test_independent_local_stops(self):
        self.assertEqual(stop_reason(workspace_paused=True, operation="read"), "workspace_paused")
        self.assertEqual(stop_reason(revoked=True, operation="read"), "revoked")
        self.assertEqual(stop_reason(capture_muted=True, operation="new_capture"), "capture_muted")
        self.assertIsNone(stop_reason(capture_muted=True, operation="read"))
        self.assertIsNone(stop_reason(capture_muted=True, operation="check"))
        self.assertIsNone(stop_reason(capture_muted=True, operation="digest"))
        self.assertEqual(stop_reason(work_paused=True, operation="task_work"), "work_paused")
        self.assertIsNone(stop_reason(work_paused=True, operation="read"))
        self.assertIsNone(stop_reason(work_paused=True, operation="new_capture"))
        self.assertEqual(stop_reason(workspace_paused=True, capture_muted=True, operation="new_capture"),
                         "workspace_paused")


@unittest.skipUnless(which("git"), "ordinary Git-backed fixture required")
class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.tmp/"vault", default_config("unit"))

    def core(self, *, budget=0, **kw):
        e = LocalEngineCore(self.w, **kw)
        self.addCleanup(e.close)
        c = Client(self.w, "unit")
        return e, e.bind(c, digest_budget=budget)

    def book(self):
        return self.w.broker.stores["private"].read()

    def submit(self, e, token, external_id, body):
        ticket, reply = e.submit_capture(token, external_id, body)
        self.assertEqual(reply, {"status": "queued"})
        self.assertIsNotNone(ticket)
        return ticket

    def test_queued_is_not_receipt_and_original_idempotency(self):
        e, b = self.core()
        original = "Synthetic ordinary selected input."
        ticket = self.submit(e, b, "first", original)
        same, queued = e.submit_capture(b, "first", original, edition="default")
        self.assertIs(same, ticket)
        self.assertEqual(queued, {"status": "queued"})
        self.assertEqual(e.result(b, ticket), {"status": "queued"})
        self.assertEqual(self.book().version, 0)
        self.assertEqual(e.tick(), {"status": "capture_dispatched", "outcome": "received"})
        receipt = e.result(b, ticket)
        self.assertEqual(receipt["status"], "received")
        book = self.book()
        self.assertEqual(book.version, 1)
        self.assertEqual(book.raw[receipt["receipt"]]["text"], original)
        # Explicit retry, not a replay on a failed transport. Existing
        # Journal returns the original durable receipt.
        retry = self.submit(e, b, "first", original)
        self.assertIsNot(retry, ticket)
        self.assertEqual(e.tick()["outcome"], "received")
        self.assertEqual(e.result(b, retry), receipt)
        self.assertEqual(self.book().version, 1)
        # A caller's explicit external edition is a distinct source identity.
        other, queued = e.submit_capture(b, "first", original, edition="v1")
        self.assertIsNotNone(other)
        self.assertIsNot(other, ticket)
        self.assertEqual(queued, {"status": "queued"})
        self.assertEqual(e.tick()["outcome"], "received")
        separate = e.result(b, other)
        self.assertNotEqual(separate["receipt"], receipt["receipt"])
        book = self.book()
        self.assertEqual(book.version, 2)
        self.assertEqual(book.raw[receipt["receipt"]]["edition"], "default")
        self.assertEqual(book.raw[separate["receipt"]]["edition"], "v1")
        self.assertEqual(book.raw[separate["receipt"]]["text"], original)

    def test_capacity_and_fifo(self):
        e, b = self.core(capacity=1)
        first = self.submit(e, b, "first", "Synthetic first")
        rejected, status = e.submit_capture(b, "second", "Synthetic second")
        self.assertIsNone(rejected)
        self.assertEqual(status, {"status": "pending", "reason": "queue_full"})
        self.assertEqual(self.book().version, 0)
        self.assertEqual(e.tick()["outcome"], "received")
        second = self.submit(e, b, "second", "Synthetic second")
        self.assertEqual(e.result(b, first)["status"], "received")
        self.assertEqual(e.tick()["outcome"], "received")
        self.assertNotEqual(e.result(b, first)["receipt"], e.result(b, second)["receipt"])
        self.assertEqual(self.book().version, 2)

    def test_pre_buffer_screen_failure_no_original_in_response(self):
        e, b = self.core()
        # The actual trusted screen remains unchanged. This is an isolated
        # deterministic decision-order test, not a new credential specimen.
        with patch("memorystrata.local_engine.screen", side_effect=Invalid("blocked by existing screen")):
            ticket, response = e.submit_capture(b, "first", "Synthetic ordinary text")
        self.assertIsNone(ticket)
        self.assertEqual(response, {"status": "denied"})
        self.assertEqual(e.tick(), {"status": "idle"})
        self.assertEqual(self.book().version, 0)

    def test_capture_mute_retains_reads_and_prior_queue(self):
        e, b = self.core()
        prior = self.submit(e, b, "prior", "Synthetic previously selected input")
        e.mute_capture(b, True)
        self.assertEqual(e.submit_capture(b, "muted", "Synthetic no intake"),
                         (None, {"status": "denied", "reason": "capture_muted"}))
        self.assertEqual(e.call(b, {"action": "read", "anchor": "sample", "day": DAY}),
                         {"status": "absent"})
        self.assertEqual(e.tick()["outcome"], "received")
        self.assertEqual(e.result(b, prior)["status"], "received")
        e.mute_capture(b, False)
        self.submit(e, b, "later", "Synthetic next selected input")
        self.assertEqual(e.tick()["outcome"], "received")

    def test_local_work_pause_does_not_mark_ledger_or_capture(self):
        e, b = self.core()
        e.pause_task(b, "task-one", True)
        self.assertEqual(e.task_dispatch_status(b, "task-one"),
                         {"status": "denied", "reason": "work_paused"})
        self.assertEqual(e.task_dispatch_status(b, "task-two"),
                         {"status": "not_blocked_locally"})
        self.assertEqual(self.book().version, 0)
        self.submit(e, b, "ordinary", "Synthetic original still collected")
        self.assertEqual(e.tick()["outcome"], "received")
        e.pause_task(b, "task-one", False)
        self.assertEqual(e.task_dispatch_status(b, "task-one"),
                         {"status": "not_blocked_locally"})

    def test_writer_priority_and_fixed_digest_budget(self):
        e, b = self.core(budget=1)
        a = self.submit(e, b, "a", "remember 2020-05-02 channel: blue")
        z = self.submit(e, b, "z", "remember 2020-05-02 other: green")
        self.assertEqual(e.tick()["status"], "capture_dispatched")
        self.assertEqual(e.tick()["status"], "capture_dispatched")
        self.assertEqual(e.result(b, a)["status"], "received")
        self.assertEqual(e.result(b, z)["status"], "received")
        self.assertEqual(len(self.book().queue), 2)
        self.assertEqual(e.tick()["status"], "digest_dispatched")
        self.assertEqual(len(self.book().queue), 1)
        self.assertEqual(e.tick()["status"], "digest_pending")
        self.assertFalse(e.idle_ready(1))

    def test_normal_read_and_check_use_original_current_authority(self):
        e, b = self.core(budget=5)
        self.submit(e, b, "initial", f"remember {DAY} channel: blue")
        self.assertEqual(e.tick()["outcome"], "received")
        self.assertEqual(e.tick()["status"], "digest_dispatched")
        row = next(iter(self.book().claims.values()))
        preview = operate(self.w, "unit", {"action": "review", "anchor": "channel", "when": DAY})
        chosen = operate(self.w, "unit", {"action": "decide", "anchor": "channel", "when": DAY,
                                          "ticket": preview["ticket"], "choose": row["id"],
                                          "reason": "synthetic owner decision"})
        self.assertEqual(chosen["status"], "recorded")
        first = e.call(b, {"action": "read", "anchor": "channel", "day": DAY})
        self.assertEqual(first["value"], "blue")
        self.assertEqual(e.call(b, {"action": "check", "pin": first["pin"], "day": DAY}),
                         {"status": "ready"})
        self.submit(e, b, "new", f"remember {DAY} channel: green")
        self.assertEqual(e.tick()["outcome"], "received")
        self.assertEqual(e.call(b, {"action": "read", "anchor": "channel", "day": DAY}),
                         {"status": "pending"})

    def test_semantic_recall_keeps_the_original_binding_and_drops_on_retirement(self):
        from memorystrata.semantic_sqlite import LocalEncoder
        from test_journal import DAY as FIXTURE_DAY
        from test_recall import key
        self.w.broker.stores["private"].commit(key("fruit", "orange trees"))
        e = LocalEngineCore(self.w)
        self.addCleanup(e.close)
        a, b = Client(self.w, "unit"), Client(self.w, "unit")
        first, peer = e.bind(a), e.bind(b)
        calls = []

        def encode(value):
            calls.append(value)
            return [1.0, 0.0]

        encoder = LocalEncoder("synthetic-local", 2, "mean", encode)
        request = {"action": "recall", "day": FIXTURE_DAY, "mode": "question", "query": "citrus"}
        self.assertEqual(e.call(first, request)["items"], [])
        self.assertFalse(e.build_semantic(first, FIXTURE_DAY))
        self.assertTrue(e.configure_semantic(first, encoder))
        self.assertTrue(e.build_semantic(first, FIXTURE_DAY))
        self.assertEqual(e.call(first, request)["items"][0]["match"], "semantic")
        count = len(calls)
        self.assertEqual(e.call(peer, request)["items"], [])
        self.assertEqual(e.call(peer, {**request, "encoder": "synthetic-local"}), {"status": "denied"})
        self.assertEqual(len(calls), count)
        self.assertIsNone(e.release(first))
        self.assertFalse(e.configure_semantic(first, encoder))
        self.assertFalse(e.build_semantic(first, FIXTURE_DAY))
        self.assertEqual(e.call(first, request), {"status": "denied"})
        self.assertEqual(e.call(peer, request)["items"], [])
        self.assertEqual(len(calls), count)

    def test_drained_and_idle_are_separate_from_stopping(self):
        with patch("memorystrata.local_engine.monotonic", return_value=10):
            e, b = self.core(budget=5)
            self.submit(e, b, "one", "remember 2020-05-02 channel: blue")
            self.assertEqual(e.tick()["status"], "capture_dispatched")
            self.assertEqual(e.tick()["status"], "digest_dispatched")
            self.assertEqual(e.tick()["status"], "digest_drained")
            self.assertFalse(e.idle_ready(1))
            e.release(b)
        with patch("memorystrata.local_engine.monotonic", return_value=12):
            self.assertTrue(e.idle_ready(1))
        e.close()
        self.assertFalse(e.idle_ready(1))

    def test_rescan_wake_keeps_original_budget_and_no_work_claim(self):
        e, b = self.core(budget=2)
        self.assertEqual(e.tick()["status"], "digest_drained")
        # Sequential existing authority path, not a concurrent or alternative
        # writer. A notification itself contains no evidence or raw content.
        c = Client(self.w, "unit")
        self.addCleanup(c.close)
        original = c.call({"action": "capture", "id": "normal", "text":
                           "remember 2020-05-02 channel: blue"})
        self.assertEqual(original["status"], "received")
        self.assertTrue(e.wake_digest(b))
        self.assertEqual(e.tick()["status"], "digest_dispatched")
        self.assertEqual(e.tick()["status"], "digest_drained")
        self.assertFalse(self.book().queue)

    def test_explicit_stop_is_not_drain_evidence(self):
        e, b = self.core()
        signal = Event()
        signal.set()
        self.assertEqual(e.run(signal), {"status": "stopped_not_certified_drained"})
        self.assertFalse(e.idle_ready(1))

    def test_lifetime_is_bounded_and_no_volatile_capture_published_after_expiry(self):
        with patch("memorystrata.local_engine.monotonic", return_value=10):
            e, b = self.core(ttl=1)
            self.submit(e, b, "one", "Synthetic queued input")
        with patch("memorystrata.local_engine.monotonic", return_value=12):
            self.assertEqual(e.tick(), {"status": "idle"})
            self.assertEqual(self.book().version, 0)
            self.assertFalse(e.idle_ready(1))
        with patch("memorystrata.local_engine.monotonic", return_value=14):
            self.assertTrue(e.idle_ready(1))

    def test_retirement_continues_after_thread_cleanup_exception(self):
        e = LocalEngineCore(self.w)
        self.addCleanup(e.close)
        first, second = Client(self.w, "unit"), Client(self.w, "unit")
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        a, b = e.bind(first), e.bind(second)
        published = self.submit(e, a, "published", "Synthetic ordinary original")
        self.assertEqual(e.tick()["outcome"], "received")
        queued = self.submit(e, b, "queued", "Synthetic volatile original")
        self.assertEqual(e.result(a, published)["status"], "received")
        release = self.w.release_thread
        revoke = self.w.broker.revoke

        def cleanup(session):
            if session is first.session:
                raise RuntimeError("synthetic ordinary cleanup error")
            return release(session)

        # Deterministic ordinary cleanup failure, not a filesystem,
        # permission, identity, native transport or concurrency probe.
        with patch.object(self.w, "release_thread", side_effect=cleanup), \
                patch.object(self.w.broker, "revoke", wraps=revoke) as observed:
            self.assertEqual(e.close(), {"status": "cleanup_unconfirmed"})
            self.assertEqual([c.args[0] for c in observed.call_args_list],
                             [first.session, first.session, second.session, second.session])
        self.assertNotIn(first.session.nonce, self.w.broker.sessions)
        self.assertNotIn(second.session.nonce, self.w.broker.sessions)
        self.assertEqual(e.result(a, published), {"status": "denied"})
        self.assertEqual(e.result(b, queued), {"status": "denied"})
        self.assertEqual(e.tick(), {"status": "cleanup_unconfirmed"})
        self.assertEqual(self.book().version, 1)
        self.assertFalse(e.idle_ready(1))

    def test_unconfirmed_revocation_blocks_pump_and_retires_other_bindings(self):
        e = LocalEngineCore(self.w)
        self.addCleanup(e.close)
        first, second = Client(self.w, "unit"), Client(self.w, "unit")
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        a, b = e.bind(first), e.bind(second)
        queued = self.submit(e, b, "queued", "Synthetic volatile original")
        revoke = self.w.broker.revoke

        def cleanup(session):
            if session is first.session:
                raise RuntimeError("synthetic ordinary revocation error")
            return revoke(session)

        # Artificial error only, no substitute grant/identity or calls
        # through the unconfirmed old session. The real cleanup is restored.
        with patch.object(self.w.broker, "revoke", side_effect=cleanup) as observed:
            self.assertEqual(e.release(a), {"status": "cleanup_unconfirmed"})
            self.assertEqual([c.args[0] for c in observed.call_args_list],
                             [first.session, first.session, second.session, second.session])
        first.close()
        self.assertNotIn(second.session.nonce, self.w.broker.sessions)
        self.assertEqual(e.result(b, queued), {"status": "denied"})
        self.assertEqual(e.hold_workspace(), {"status": "cleanup_unconfirmed"})
        self.assertEqual(e.close(), {"status": "cleanup_unconfirmed"})
        self.assertEqual(e.run(Event()), {"status": "cleanup_unconfirmed"})
        signal = Event()
        signal.set()
        self.assertEqual(e.run(signal), {"status": "cleanup_unconfirmed"})
        self.assertEqual(self.book().version, 0)
        self.assertFalse(e.idle_ready(1))

    def test_expiry_cleanup_error_discards_another_queued_input(self):
        with patch("memorystrata.local_engine.monotonic", return_value=10):
            e = LocalEngineCore(self.w, ttl=5)
            self.addCleanup(e.close)
            first = Client(self.w, "unit")
            self.addCleanup(first.close)
            e.bind(first)
        with patch("memorystrata.local_engine.monotonic", return_value=13):
            second = Client(self.w, "unit")
            self.addCleanup(second.close)
            b = e.bind(second)
            queued = self.submit(e, b, "queued", "Synthetic volatile original")
        release = self.w.release_thread

        def cleanup(session):
            if session is first.session:
                raise RuntimeError("synthetic expiry cleanup error")
            return release(session)

        with patch("memorystrata.local_engine.monotonic", return_value=16), \
                patch.object(self.w, "release_thread", side_effect=cleanup):
            # Only the first binding timed out; the cleanup uncertainty
            # still closes the whole pump before the other capture dispatch.
            self.assertEqual(e.tick(), {"status": "cleanup_unconfirmed"})
        self.assertEqual(self.book().version, 0)
        self.assertEqual(e.result(b, queued), {"status": "denied"})
        self.assertNotIn(first.session.nonce, self.w.broker.sessions)
        self.assertNotIn(second.session.nonce, self.w.broker.sessions)

    def test_result_directly_denied_after_pause_or_stop(self):
        for operation in ("hold_workspace", "close"):
            with self.subTest(operation=operation):
                e, b = self.core()
                ticket = self.submit(e, b, operation, "Synthetic ordinary original")
                self.assertEqual(e.tick()["outcome"], "received")
                self.assertEqual(e.result(b, ticket)["status"], "received")
                self.assertIsNone(getattr(e, operation)())
                # Not even a lookup through the retired Client is needed.
                with patch.object(e, "_find", side_effect=AssertionError("unexpected lookup")):
                    self.assertEqual(e.result(b, ticket), {"status": "denied"})

    def test_runtime_hold_discards_volatile_queue_not_authority(self):
        e, b = self.core()
        self.submit(e, b, "queued", "Synthetic volatile input")
        e.hold_workspace()
        self.assertEqual(e.tick(), {"status": "paused"})
        self.assertEqual(self.book().version, 0)
        self.assertTrue(self.w.active())  # no independent authority policy write
        self.assertFalse(e.idle_ready(1))


class ControlledQueueTests(unittest.TestCase):
    def test_controlled_queue_rechecks_currentness_at_real_write(self):
        from test_engine_service import _controlled_native_config
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.journal import stable
        from memorystrata.wire import sha

        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        w = Workspace.create(root/"fixture", _controlled_native_config(), device_id="node-fixture")
        core = LocalEngineCore(w)
        self.addCleanup(core.close)
        generation = "1" * 32
        client = Client._from_native_binding(w, "unit", binding_id="fictional-native", host="codex",
                                             generation=generation, native_session="synthetic-session",
                                             current=lambda: True)
        token = core.bind(client)
        binding = Binding("codex", "unit", "fictional-native", "synthetic-session", False, True)
        occurrence = "h-"+sha(stable(["native-capture", "unit", "fictional-native", "codex",
                                      "synthetic-session", "synthetic-turn"]))[:52]
        offer = CaptureOffer(occurrence, binding, int(generation,16), "synthetic-turn",
                             "Fictional plain queue input.", object())
        state = [True]
        checked = []
        def validate():
            checked.append(True)
            return state[0]
        def current():
            return state[0]
        store = w.broker.stores["private"]
        self.assertEqual(core.submit_capture(token, occurrence, offer.original, automatic=True),
                         (None, {"status":"denied"}))
        ticket, queued = core.submit_capture(token, occurrence, offer.original, automatic=True,
                                             native_offer=offer, native_validate=validate, native_current=current)
        self.assertEqual(queued, {"status":"queued"})
        self.assertEqual(store.read().version, 0)
        self.assertEqual(len(checked), 1)

        original = Client._commit_native_capture
        # Pure fixture state changes between initial complete validation and
        # the actual authority entry. No real permission change or host call.
        def stale(c, candidate, **kw):
            state[0] = False
            return original(c, candidate, **kw)
        with patch.object(Client, "_commit_native_capture", stale):
            self.assertEqual(core.tick(), {"status":"capture_dispatched", "outcome":"denied"})
        self.assertEqual(len(checked), 2)
        self.assertEqual(core.result(token, ticket), {"status":"denied"})
        self.assertEqual(store.read().version, 0)
        self.assertEqual(core.tick(), {"status":"idle"})
        # An explicitly selected fresh, current fixture offer is required;
        # the prior discarded FIFO ticket was never autonomously replayed.
        state[0] = True
        next_ticket, queued = core.submit_capture(token, occurrence, offer.original, automatic=True,
                                                  native_offer=offer,native_validate=validate,native_current=current)
        self.assertEqual(queued, {"status":"queued"})
        self.assertIsNot(next_ticket, ticket)
        self.assertEqual(core.tick(), {"status":"capture_dispatched", "outcome":"received"})
        receipt = core.result(token, next_ticket)["receipt"]
        self.assertEqual(store.read().raw[receipt]["text"], offer.original)
