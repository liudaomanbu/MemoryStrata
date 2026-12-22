"""Synthetic callback and owned-stream contracts, not live host verification."""
from io import BytesIO
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.compaction import TrustedCompaction
from memorystrata.hook import binding, dispatch, normalize_hook, template, UNAVAILABLE
from memorystrata.journal import stable
from memorystrata.lifecycle import Kind, LifecycleEvent, TrustedLifecycle
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config


@unittest.skipUnless(which("git"), "requires Git")
class Lifecycle(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = root / "workspace"
        self.project = root / "project"
        self.program = root / "portable" / "memorystrata.pyz"
        self.project.mkdir()
        self.w = Workspace.create(self.home, default_config("unit"))
        self.client = Client(self.w, "unit")
        self.addCleanup(self.client.close)

    def emit(self, tag, kind, **fields):
        payload = {"cwd": str(self.project), "session_id": "synthetic-session",
                   "hook_event_name": kind, **fields}
        with patch("memorystrata.hook.Path.cwd", return_value=self.project):
            return dispatch(self.home, "unit", tag, BytesIO(stable(payload)))

    def epochs(self):
        return Workspace(self.home).context_epochs

    def test_public_dialects_are_chosen_outside_payload(self):
        codex = binding(self.client, self.project)
        claude = binding(self.client, self.project, dialect="claude-code")
        argv = {"command": "python", "args": ["-I", str(self.program), "project", "mcp"]}
        # The CLI uses this same programmatic template without changing its
        # Codex defaults. A Claude template carries its dialect in the local
        # command binding, not in the callback body.
        template_call = lambda: template(self.client, argv, self.project, dialect="claude-code")
        if os.name != "nt" or all(ch.isalnum() or ch in r" ._:\-/" for ch in str(self.program)):
            launch = template_call()
            self.assertIn(claude, launch["hooks"]["SessionStart"][0]["hooks"][0]["command"])
        self.assertNotEqual(codex, claude)
        data = {"hook_event_name": "UserPromptSubmit", "session_id": "synthetic-session",
                "prompt": "memory: synthetic input", "turn_id": "synthetic-turn",
                "prompt_id": "550e8400-e29b-41d4-a716-446655440000"}
        self.assertEqual(normalize_hook("codex", data).turn_id, data["turn_id"])
        self.assertEqual(normalize_hook("claude-code", data).turn_id, data["prompt_id"])
        self.assertIs(normalize_hook("claude-code", {**data, "hook_event_name": "Stop"}).kind,
                      Kind.TURN_END)
        with self.assertRaises(Invalid):
            normalize_hook("unknown", data)

        startup = self.emit(claude, "SessionStart", source="startup")
        self.assertIn("memory_start", startup["hookSpecificOutput"]["additionalContext"])
        # No native prompt UUID: a Codex-shaped ID in this dialect is
        # not substituted for the missing documented identifier.
        self.assertEqual(self.emit(claude, "UserPromptSubmit", prompt=data["prompt"],
                                   turn_id=data["turn_id"]), UNAVAILABLE)
        argv = {k: data[k] for k in ("prompt", "prompt_id")}
        receipt = self.emit(claude, "UserPromptSubmit", **argv)
        self.assertIn("Receipt: r-", receipt["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(receipt, self.emit(claude, "UserPromptSubmit", **argv))
        self.assertNotIn(data["prompt_id"], str(receipt))
        self.assertEqual(self.w.broker.stores["private"].read().version, 1)

    def test_public_compaction_never_rotates_authority(self):
        epochs = self.epochs()
        claude = binding(self.client, self.project, dialect="claude-code")
        for kind in ("PreCompact", "PostCompact", "Stop"):
            self.assertEqual(self.emit(claude, kind), {})
        for dialect in ("codex", "claude-code"):
            tag = binding(self.client, self.project, dialect=dialect)
            reminder = self.emit(tag, "SessionStart", source="compact")
            self.assertIn("does not revoke", reminder["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(self.emit(tag, "UnverifiedLifecycleEvent"), UNAVAILABLE)
        self.assertEqual(self.epochs(), epochs)
        self.assertEqual(self.w.broker.stores["private"].read().version, 0)

    def test_wrong_source_and_closed_turn_do_not_rotate_new_epoch(self):
        source = object()
        guard = TrustedLifecycle(self.w, "unit", "live-context", source=source)
        start = LifecycleEvent(Kind.COMPACTION_START, "live-context", "turn-a", "operation-a")
        self.assertFalse(guard.observe(start, source=object()))
        self.assertEqual(self.epochs(), {})
        self.assertTrue(guard.safe_to_dispatch())
        self.assertTrue(guard.observe(start, source=source))
        after = self.epochs()
        self.assertIn("unit", after)
        self.assertFalse(guard.safe_to_dispatch())
        end = LifecycleEvent(Kind.COMPACTION_END, "live-context", "turn-a", "operation-a")
        terminal = LifecycleEvent(Kind.TURN_END, "live-context", "turn-a", terminal="completed")
        guard.observe(end, source=source)
        guard.observe(terminal, source=source)
        self.assertFalse(guard.safe_to_dispatch())  # successful completion grants nothing
        fresh = Workspace(self.home)
        guard.rebind(fresh)
        self.assertFalse(guard.observe(start, source=source))
        self.assertFalse(guard.observe(terminal, source=source))
        self.assertTrue(guard.safe_to_dispatch())
        late = LifecycleEvent(Kind.COMPACTION_START, "live-context", "turn-a", "other-operation")
        self.assertFalse(guard.observe(late, source=source))
        self.assertFalse(guard.safe_to_dispatch())
        self.assertEqual(self.epochs(), after)
        self.assertTrue(fresh.scope_active("unit"))

    def test_malformed_owned_compaction_never_rotates(self):
        bridge = TrustedCompaction(self.w, "unit", "native")
        with self.assertRaises(Invalid):
            bridge.observe({"method": "item/started", "params": {"threadId": "native",
                            "turnId": "t", "item": {"type": "contextCompaction"}}})
        self.assertFalse(bridge.safe_to_dispatch())
        self.assertEqual(self.epochs(), {})

    def test_public_hook_refuses_nonordinary_workspace(self):
        cfg = default_config("unit")
        cfg.update(levels=["private", "sensitive"], admitted=True)
        mixed = Workspace.create(self.home.parent / "isolated-mixed", cfg)
        self.home = mixed.root
        c = Client(mixed, "unit")
        self.addCleanup(c.close)
        for dialect in ("codex", "claude-code"):
            tag = binding(c, self.project, dialect=dialect)
            self.assertEqual(self.emit(tag, "SessionStart", source="startup"), UNAVAILABLE)
        self.assertEqual(self.epochs(), {})
        self.assertEqual(mixed.broker.stores["private"].read().version, 0)
