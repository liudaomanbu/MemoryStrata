"""Default authority, conflict and recovery tests with independent legacy reads."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from memorystrata import authority, demo, git_bridge, storage
from memorystrata.ledger import Invalid, Reuse, Stale, package, unpackage
from memorystrata.wire import canonical, digest, encode, sha


@unittest.skipUnless(which("git"), "Git required for default authority")
class Authority(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "旧 #.sqlite"
        self.git = self.root / "记忆 #.git"
        self.ops = demo.fixture()

    def cli(self, *args):
        # Simulates a Python distribution without SQLite. Override HOME on
        # both Unix and Windows so no user's real default can be touched.
        env = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root))
        src = ("import sys; sys.modules['sqlite3'] = None; "
               "from memorystrata.__main__ import main; raise SystemExit(main())")
        r = subprocess.run([sys.executable, "-B", "-c", src, *map(str, args)],
                           capture_output=True, timeout=45, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_default_cli_no_sqlite(self):
        self.assertEqual(self.cli("init")["authority"], "markdown-git")
        op = self.root / "input.json"
        op.write_bytes(encode(self.ops[0]))
        ack = self.cli("apply", "--from", op)
        self.assertEqual(ack, self.cli("apply", "--from", op))
        self.assertEqual(self.cli("scan", "--after", 0)["receipts"], [ack])
        self.assertEqual(self.cli("status")["published"], 1)
        self.assertEqual(self.cli("query", "--scope", "launch", "--anchor", "launch.channel",
                                  "--valid-at", demo.day(6))["value"], "A")
        self.assertEqual(self.cli("evidence", "--id", "a", "--revision", 1)["record"]["value"], "A")
        self.assertTrue((self.root / ".memorystrata.git").is_dir())
        packet = self.root / "out.json"
        self.cli("export", "--out", packet)
        self.cli("restore", "--repo", self.git, "--from", packet)
        self.assertEqual(authority.export(self.git), packet.read_bytes().strip())

    def test_explicit_legacy_migration(self):
        snapshot = storage.from_operations(self.ops[:8])
        storage.initialize(self.db, snapshot=snapshot)
        before = self.db.read_bytes()
        result = authority.migrate(self.db, self.git)
        self.assertEqual(result["sha256"], sha(package(snapshot)))
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(storage.export(self.db), authority.export(self.git))
        self.assertEqual(authority.commit(self.git, self.ops[2]), snapshot["history"][2]["receipt"])
        demo.verify(authority.load(self.git)[0])
        with self.assertRaises(FileExistsError):
            authority.migrate(self.db, self.git)
        with self.assertRaises(Invalid):
            authority.load(self.db)

    def test_envelope_reuses_identical_bytes_only_after_full_replay(self):
        snapshot = storage.from_operations(self.ops[:8])
        checked = canonical(snapshot, "snapshot")
        expected = encode({"snapshot": checked, "sha256": digest(checked)})
        self.assertEqual(package(snapshot), expected)
        self.assertEqual(encode(unpackage(expected)), encode(checked))
        damaged = deepcopy(snapshot)
        damaged["history"][-1]["receipt"]["payload_sha256"] = "0" * 64
        with self.assertRaisesRegex(Invalid, "changed operation receipt"):
            package(damaged)

    def test_writers_compete_at_ref(self):
        original = git_bridge._publish_git
        for mode in ("retry", "reuse", "stale"):
            path = self.root / mode
            authority.initialize(path)
            request = deepcopy(self.ops[0])
            if mode == "reuse":
                request["policy"] = "other"
            if mode == "stale":
                request["operation_id"] = "new"
            barrier = Barrier(2)

            def lockstep(*args):
                barrier.wait(timeout=30)
                return original(*args)

            def submit(op):
                try:
                    return authority.commit(path, op)
                except (Reuse, Stale) as error:
                    return error

            with patch.object(git_bridge, "_publish_git", lockstep), ThreadPoolExecutor(2) as pool:
                a, b = pool.map(submit, (request, self.ops[0]))
            if isinstance(a, Exception):
                a, b = b, a
            self.assertEqual(a["version"], 1)
            if mode == "retry":
                self.assertEqual(a, b)
            else:
                self.assertIsInstance(b, Reuse if mode == "reuse" else Stale)
            self.assertEqual(authority.load(path)[1].version, 1)

    def test_before_and_after_swap(self):
        authority.initialize(self.git)
        old, data = git_bridge.pinned_git(self.git)
        op = self.ops[0]
        original = git_bridge._git

        def break_at_swap(path, *args, **kwargs):
            if args[0] == "update-ref":
                raise Invalid("simulated interruption")
            return original(path, *args, **kwargs)

        with patch.object(git_bridge, "_git", break_at_swap), self.assertRaises(Invalid):
            authority.commit(self.git, op)
        self.assertEqual(git_bridge.pinned_git(self.git), (old, data))
        authority.commit(self.git, op)  # response lost
        authority.commit(self.git, self.ops[1])
        self.assertEqual(authority.commit(self.git, op)["version"], 1)
        self.assertEqual(authority.load(self.git)[1].version, 2)
        self.assertEqual(git_bridge._read(self.git, old), data)

    def test_failed_readback_never_publishes(self):
        authority.initialize(self.git)
        files = git_bridge._files
        def missing(s, **options):
            f = files(s, **options)
            if s.get("history"):
                del f[next(name for name in f if name.startswith("objects/"))]
            return f
        with patch.object(git_bridge, "_files", missing), self.assertRaises(Invalid):
            authority.commit(self.git, self.ops[0])
        self.assertEqual(authority.load(self.git)[1].version, 0)
