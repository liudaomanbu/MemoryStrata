"""Thin host setup, old config compatibility and installed synthetic handoff."""
import json
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import tomllib
import unittest

from memorystrata.adapters import RENDERERS, render
from memorystrata.wire import Invalid
from tools.accept_cross_harness import build, scenario, Trial


class SetupFormats(unittest.TestCase):
    def test_registry_keeps_literal_argument_boundaries(self):
        entry = {"command": r"C:\Apps\Python 环境\python.exe",
                 "args": ["-I", "记忆 🧭.pyz", "project", "mcp", r"a\b", 'c"d']}
        self.assertEqual(tuple(RENDERERS), ("json", "codex", "claude-code", "antigravity", "t3-code", "orca"))
        previous = {"mcpServers": {"memorystrata": entry}}
        self.assertEqual(render("json", entry), previous)
        self.assertEqual(render("antigravity", entry), previous)
        self.assertEqual(render("claude-code", entry),
                         {"mcpServers": {"memorystrata": {"type": "stdio", **entry}}})
        text = render("codex", entry)
        self.assertEqual(tomllib.loads(text), {"mcp_servers": {"memorystrata": entry}})
        self.assertEqual(text,
                         "[mcp_servers.memorystrata]\ncommand = "+json.dumps(entry["command"], ensure_ascii=False)
                         +"\nargs = "+json.dumps(entry["args"], ensure_ascii=False)+"\n")

    def test_new_serializers_do_not_supply_host_variable_templates(self):
        for entry in ({"command": "${PYTHON}", "args": []},
                      {"command": "python", "args": ["project", "${HOME}/example"]}):
            for kind in ("claude-code", "antigravity"):
                with self.subTest(kind=kind), self.assertRaises(Invalid):
                    render(kind, entry)
            self.assertEqual(render("json", entry)["mcpServers"]["memorystrata"], entry)
            self.assertEqual(tomllib.loads(render("codex", entry))["mcp_servers"]["memorystrata"], entry)


@unittest.skipUnless(which("git"), "requires Git")
class InstalledAdapters(unittest.TestCase):
    def fixture(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        target = root/"memorystrata.pyz"
        build(target)
        return Trial(root, target)

    def test_cli_dispatch_and_original_permission_gate(self):
        trial = self.fixture()
        trial.command("init")
        default = trial.command("connect")
        trial.connect()
        for format_name in RENDERERS:
            with self.subTest(format=format_name):
                options = ("--format", format_name)
                trial.command("connect", None, *options, "--scope", "unadmitted", fails=True)
                trial.command("connect", None, *options, "--root", str(trial.work), fails=True)
                if format_name == "codex":
                    continue  # trial.connect checked the installed TOML earlier.
                setup = trial.command("connect", None, *options)
                expected = default
                if format_name == "claude-code":
                    expected = {"mcpServers": {"memorystrata":
                                {"type": "stdio", **default["mcpServers"]["memorystrata"]}}}
                self.assertEqual(setup, expected)
        current = trial.admin("config")
        current["config"]["profiles"]["local"]["raw_access"] = True
        trial.admin("configure", policy=current["policy"], config=current["config"])
        for format_name in RENDERERS:
            with self.subTest(elevated_format=format_name):
                trial.command("connect", None, "--format", format_name, fails=True)

    def test_distinct_stdio_processes_share_a_versioned_handoff(self):
        report = scenario(self.fixture())
        self.assertEqual(report["result"], "passed")
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["real_harnesses"], [])


if __name__ == "__main__":
    unittest.main()
