"""Authenticated clean-room recovery using synthetic inputs only."""
from importlib.util import find_spec
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import authority, git_bridge, recovery
from memorystrata.recovery import Kit
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_journal import receipt, review
from test_workspace import task, handoff


@unittest.skipUnless(which("git"), "Git required")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["scopes"]["extra"] = "private"
        self.w = Workspace.create(self.root/"main", cfg)
        self.events = receipt("x", "EXCLUDE-THIS")+[review("x", ["x"])]
        self.events += [dict(e, scope="extra") for e in receipt("y", "RETAIN-THIS")]
        self.w.owner("private", self.events, expected=0)
        self.kit = Kit.create(self.root/"independent", self.w)
        self.bundle, self.dest = self.root/"archive", self.root/"new"

    def test_incompatible_inner_format_is_rejected_before_destination_creation(self):
        # Build an authentic ordinary synthetic archive via its normal writer.
        # Its only incompatible feature is the inner journal schema.
        from memorystrata.journal import stable
        from memorystrata.wire import sha
        def prior_packet(level, events):
            body = {"protocol": "project-v1", "level": level, "events": list(events)}
            return stable({"journal": body, "sha256": sha(stable(body))})
        with patch.object(recovery, "recovery_packet", side_effect=prior_packet):
            self.kit.backup(self.w, self.bundle)
        original = {p.name: p.read_bytes() for p in self.bundle.iterdir()}
        for check in (lambda: self.kit.verify_backup(self.bundle),
                      lambda: self.kit.restore(self.bundle, self.dest)):
            with self.assertRaisesRegex(Invalid, "damaged journal"):
                check()
            self.assertFalse(self.dest.exists())
            self.assertEqual(original, {p.name: p.read_bytes() for p in self.bundle.iterdir()})

    def test_complete_restore_ack_and_temporary_exclusion(self):
        self.w.owner("private", [task("stage", "active")], expected=5)
        self.w.handoff(self.w.issue(), "private", "unit", "task", content=handoff("temporary-message"))
        version = self.kit.backup(self.w, self.bundle)
        self.assertFalse(version["sealed"])
        self.assertNotIn(b"temporary-message", (self.bundle/"private.bundle").read_bytes())
        result = self.kit.restore(self.bundle, self.dest)
        self.assertEqual(result["status"], "verified_paused")
        target = Workspace(self.dest)
        self.assertFalse(target.active())
        self.assertEqual(authority.export(self.w.paths["private"]), authority.export(target.paths["private"]))
        self.assertEqual(target.broker.stores["private"].commit([self.events[0]], expected=0)[0]["version"], 1)
        with self.assertRaises(FileExistsError):
            self.kit.restore(self.bundle, self.dest)
        with self.assertRaises(Invalid):
            Kit.create(self.root/"second", self.w)
        self.assertTrue(target.change(paused=False).active())

    def test_backup_uses_one_verified_physical_view_for_both_artifacts(self):
        old_packet = self.w.broker.stores["private"].inputs()
        with (patch.object(recovery, "archive_bytes", wraps=git_bridge.archive_bytes) as archive,
              patch.object(recovery, "read_snapshot", wraps=recovery.read_snapshot) as replay):
            self.kit.backup(self.w, self.bundle)
        archive.assert_called_once()
        replay.assert_called_once()
        self.assertEqual((self.bundle/"private.bundle").read_bytes(), old_packet)
        bad = self.root/"bad-backup"
        with patch.object(recovery, "archive_bytes", return_value=b"not a Git archive"):
            with self.assertRaises(Invalid):
                self.kit.backup(self.w, bad)
        self.assertFalse(bad.exists())
        with patch.object(self.w.broker, "_current", return_value=False):
            with self.assertRaisesRegex(Invalid, "raced publication"):
                self.kit.backup(self.w, bad)
        self.assertFalse(bad.exists())
        self.assertEqual(self.kit.restore(self.bundle, self.dest)["status"], "verified_paused")
        self.assertEqual(authority.export(self.w.paths["private"]),
                         authority.export(Workspace(self.dest).paths["private"]))

    def test_old_backup_and_integrity_failure(self):
        self.kit.backup(self.w, self.bundle)
        latest = self.root/"later"
        self.kit.backup(self.w, latest)
        with self.assertRaises(Invalid):
            self.kit.restore(self.bundle, self.dest)
        data = latest/"private.bundle"
        original = data.read_bytes()
        data.write_bytes(original[:-1])
        with self.assertRaises(Invalid):
            self.kit.restore(latest, self.dest)
        self.assertFalse(self.dest.exists())
        data.unlink()
        with self.assertRaises(OSError):
            self.kit.restore(latest, self.dest)
        self.assertFalse(self.dest.exists())
        (self.kit.path/"material").write_bytes(b"x"*64)
        with self.assertRaises(Invalid):
            self.kit.restore(latest, self.dest)

    def test_confirmed_quarantine_in_new_location(self):
        self.kit.backup(self.w, self.bundle)
        with self.assertRaises(Invalid):
            self.kit.plan(self.w, ["unit"], self.dest)
        disabled = self.w.change(paused=True)
        plan = self.kit.plan(disabled, ["unit"], self.dest)
        self.assertEqual(plan["excluded_events"]["private"], 3)
        with self.assertRaises(Invalid):
            self.kit.isolate(disabled, ["extra"], self.dest, plan["approve"])
        result = self.kit.isolate(disabled, ["unit"], self.dest, plan["approve"])
        self.assertFalse(result["physical_erasure_verified"])
        with self.assertRaises(Invalid):
            disabled.change(paused=False)
        with self.assertRaises(Invalid):
            self.kit.restore(self.bundle, self.root/"revoked")
        clean = Workspace(self.dest)
        data = clean.broker.stores["private"].inputs()
        self.assertNotIn(b"EXCLUDE-THIS", data)
        self.assertIn(b"RETAIN-THIS", data)
        self.assertFalse(clean.active())
        self.assertIn(b"EXCLUDE-THIS", disabled.broker.stores["private"].inputs())

    def test_restricted_no_plaintext_fallback(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        w = Workspace.create(self.root/"protected", cfg)
        k = Kit.create(self.root/"other-material", w)
        w.owner("sensitive", self.events[:3], expected=0)
        if not find_spec("cryptography"):
            with self.assertRaises(Invalid):
                k.backup(w, self.bundle)
            self.assertFalse(self.bundle.exists())
            return
        self.assertTrue(k.backup(w, self.bundle)["sealed"])
        for item in self.bundle.iterdir():
            self.assertNotIn(b"EXCLUDE-THIS", item.read_bytes())
        with self.assertRaises(Invalid):
            k.restore(self.bundle, self.dest)
        k.restore(self.bundle, self.dest, admitted=True)
        other = Workspace(self.dest)
        for level in cfg["levels"]:
            self.assertEqual(authority.export(w.paths[level]), authority.export(other.paths[level]))
