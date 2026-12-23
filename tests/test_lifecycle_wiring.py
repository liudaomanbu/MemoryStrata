"""Synthetic public callbacks and a verified-stream adapter fixture, not vendor integration."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.compaction import OwnedLifecycleAdapter, TrustedCompaction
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
