"""Portable application setup must never manufacture owner privileges."""
from pathlib import Path
from shutil import which
import sys
from tempfile import TemporaryDirectory
import tomllib
import unittest

from memorystrata.client import Client
from memorystrata.project_cli import codex_table, connection
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid


class Config(unittest.TestCase):
    def test_spaces_non_bmp_backslashes_and_quotes(self):
        setup = {"command": r"C:\Apps\Other Dir\python.exe",
                 "args": ["-I", "记忆🧭.pyz", "cli", 'a"b', r"store\path"]}
        self.assertEqual(tomllib.loads(codex_table(setup)), {"mcp_servers": {"memorystrata": setup}})

    @unittest.skipUnless(which("git"), "requires Git")
    def test_no_source_checkout_or_elevated_setup(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"vault", default_config("sample"))
        c = Client(w, "sample")
        self.addCleanup(c.close)
        with self.assertRaises(Invalid):
            connection(c, None, sys.executable)
        with self.assertRaises(Invalid):
            connection(c, __file__, sys.executable)
        program = root/"test.pyz"
        program.write_bytes(b"")
        self.assertIn("--scope", connection(c, program, sys.executable)["args"])
        spoof = root/"misleading\u202etxt.pyz"
        spoof.write_bytes(b"")
        with self.assertRaises(Invalid):
            connection(c, spoof, sys.executable)
        cfg = default_config("sample")
        cfg["profiles"]["local"]["raw_access"] = True
        other = Client(w.change(cfg=cfg), "sample")
        self.addCleanup(other.close)
        with self.assertRaises(Invalid):
            connection(other, program, sys.executable)
