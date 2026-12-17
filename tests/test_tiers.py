from copy import deepcopy
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.operator import operate
from memorystrata.recovery import Kit
from memorystrata.security import ORDER
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_access import record, DAY


@unittest.skipUnless(which("git"), "requires Git")
class Tiered(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["levels"] = list(ORDER)
        cfg["profiles"]["bounded"] = {**cfg["profiles"]["local"], "automatic": "sensitive",
                                      "model_limit": "sensitive", "environment_limit": "restricted",
                                      "clearance": "restricted"}
        cfg["profiles"]["trusted"] = {**cfg["profiles"]["bounded"], "model_limit": "restricted",
                                       "automatic": "restricted"}
        cfg["destinations"]["normal"] = "sensitive"
        with self.assertRaises(Invalid):
            Workspace.create(self.root/"closed", cfg)
        cfg["admitted"] = True
        self.w = Workspace.create(self.root/"four", cfg)
        self.g = self.w.broker
        self.w.owner("private", record("a", "first", "2032-01-01"), expected=0)
        self.w.owner("sensitive", record("b", "second", "2032-01-02"), expected=0)
        self.w.owner("restricted", record("c", "third", "2032-01-03"), expected=0)

    def test_model_ceiling_refusal_taint_and_cache(self):
        req = {"action": "read", "anchor": "channel", "day": DAY}
        denied = {"status": "permission_required", "required_level": "restricted"}
        limited = Client(self.w, "unit", "bounded")
        self.assertEqual(limited.call(req), denied)
        self.assertEqual(limited.session.taint, "public")
        with self.assertRaises(Invalid):
            self.g.authorize(limited.session, "unit", "restricted", allow=True)
        automatic = Client(self.w, "unit", "trusted")
        self.assertEqual(automatic.call(req)["value"], "third")
        self.assertEqual(automatic.session.taint, "restricted")
        self.assertEqual(self.g.release(automatic.session, "unit", "copy", "normal",
                                       "sensitive", "snippet")["status"], "denied")
        self.g.authorize(automatic.session, "unit", "restricted", allow=False)
        self.assertEqual(automatic.call(req), {"status": "denied"})
        self.assertEqual(automatic.session.taint, "restricted")
        for profile in ("bounded", "trusted"):
            with self.assertRaises(Invalid):
                operate(self.w, "unit", {"action": "index", "day": DAY, "profile": profile})
        self.assertFalse(list((self.w.root/"cache").glob("*.sqlite")))
        self.assertEqual(Client(self.w, "unit").call(req), denied)

    def test_send_cannot_reuse_restricted_profile(self):
        reply = subprocess.run([sys.executable, "-B", "-m", "memorystrata", "project", "send",
                                "--profile", "trusted", "--scope", "unit", "--home", self.w.root],
                               input=b'{"action":"read","anchor":"channel","day":"2032-01-05"}',
                               capture_output=True, timeout=45)
        self.assertEqual(reply.returncode, 1)
        self.assertFalse(reply.stdout)

    def test_restricted_without_sensitive_partition_is_still_high(self):
        cfg = deepcopy(self.w.config)
        cfg["levels"].remove("sensitive")
        cfg["admitted"] = False
        with self.assertRaises(Invalid):
            Workspace.create(self.root/"other", cfg)
        cfg["admitted"] = True
        other = Workspace.create(self.root/"other", cfg)
        other.owner("restricted", record("d", "synthetic-most-protected", "2032-01-03"), expected=0)
        kit = Kit.create(self.root/"keys", other)
        archive = self.root/"archive"
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        except ImportError:
            with self.assertRaises(Invalid):
                kit.backup(other, archive)
            self.assertFalse(archive.exists())
            return
        self.assertTrue(kit.backup(other, archive)["sealed"])
        self.assertNotIn(b"synthetic-most-protected", (archive/"restricted.bundle").read_bytes())
        self.assertNotIn(b'"profiles"', (archive/"policy.bundle").read_bytes())
        with self.assertRaises(Invalid):
            kit.restore(archive, self.root/"rejected")
        self.assertFalse((self.root/"rejected").exists())
        restored = kit.restore(archive, self.root/"verified", admitted=True)
        self.assertEqual(restored["status"], "verified_paused")
        self.assertEqual(restored["counts"]["restricted"], 3)
        (archive/"restricted.bundle").unlink()
        with self.assertRaises((Invalid, OSError)):
            kit.restore(archive, self.root/"partial", admitted=True)
        self.assertFalse((self.root/"partial").exists())
