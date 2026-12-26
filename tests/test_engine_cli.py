"""Ordinary local-owner CLI fixtures only; no live hook, IPC or host mapping."""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


def skill(name, body="普通合成技能说明。"):
    return f"---\nname: {name}\ndescription: 合成说明。\n---\n{body}\n"


class EngineCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        cls.program = cls.build_dir / "memorystrata.pyz"
        built = subprocess.run(
            [sys.executable, "-I", str(ROOT / "tools" / "build_zipapp.py"), str(cls.program)],
            cwd=cls.build_dir, capture_output=True, check=False, timeout=60,
        )
        if built.returncode:
            raise RuntimeError("could not build synthetic test package")

    def setUp(self):
        self.lab = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.lab / "vault"
        self.home.mkdir(mode=0o700)
        self.out = self.lab / "preview"
        self.out.mkdir(mode=0o700)

    def cli(self, *args, payload=b"", code=0, packaged=False):
        command = ([sys.executable, "-I", str(self.program)] if packaged
                   else [sys.executable, "-B", "-m", "memorystrata"])
        result = subprocess.run(command + list(map(str, args)), input=payload,
                                cwd=self.lab if packaged else ROOT, capture_output=True,
                                timeout=60, check=False)
        self.assertEqual(result.returncode, code, result.stderr.decode("utf-8", "replace"))
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout.count(b"\n"), 1)
        return json.loads(result.stdout.decode("utf-8"))

    def guidance(self, *args, **options):
        return self.cli(*args, "--home", self.home, **options)

    def initialize(self, **options):
        return self.guidance("skill", "init", "--scope", "fixture-a", **options)

    def plugin(self, *args, **options):
        return self.cli("plugin", *args, "--home", self.home, "--root", self.out,
                        "--program", self.program, "--host", "agy", "--host-version", "fixture-v1",
                        "--scope", "fixture-a", "--binding-id", "fixture-binding", **options)

    def test_guidance_global_scoped_utf8_and_idempotency(self):
        self.assertEqual(self.initialize(), {"status": "ready"})
        for scope in ([], ["--scope", "fixture-a"]):
            data = skill("ordinary").encode("utf-8")
            self.assertEqual(self.guidance("skill", "add", "--name", "ordinary", *scope, payload=data),
                             {"status": "added"})
            self.assertEqual(self.guidance("skill", "add", "--name", "ordinary", *scope, payload=data),
                             {"status": "unchanged"})
            catalog = self.guidance("skill", "list", *scope)
            self.assertEqual([s["name"] for s in catalog["skills"]], ["ordinary"])
        self.assertEqual(self.guidance("skill", "remove", "--name", "ordinary"), {"status": "removed"})
        self.assertEqual(self.guidance("skill", "list")["skills"], [])
        scoped = self.guidance("skill", "list", "--scope", "fixture-a")
        self.assertEqual([s["name"] for s in scoped["skills"]], ["ordinary"])

    def test_guidance_public_resources_and_unverified_model_preview(self):
        self.initialize()
        data = json.dumps({"text": skill("checker", "阅读 [说明](references/note.md)。"),
                           "resources": {"references/note.md": "合成说明。"}}, ensure_ascii=False).encode("utf-8")
        result = self.guidance("skill", "add", "--name", "checker", "--kind", "capability",
                               "--satisfied-by", "fixture-model", "--input-format", "json", payload=data)
        self.assertEqual(result, {"status": "added"})
        entry = self.guidance("skill", "map")["entry"]
        self.assertEqual(entry["exclude"], [])
        self.assertEqual(Path(entry["path"]), self.home / "guidance" / "global" / "skills")
        self.assertEqual((Path(entry["path"]) / "checker" / "references" / "note.md").read_text("utf-8"), "合成说明。")

    def test_guidance_managed_name_conflict_is_structured(self):
        self.initialize()
        first, second = skill("ordinary"), skill("ordinary", "另一份合成说明。")
        self.guidance("skill", "add", "--name", "ordinary", payload=first.encode("utf-8"))
        conflict = self.guidance("skill", "add", "--name", "ordinary",
                                 payload=second.encode("utf-8"), code=1)
        self.assertEqual(conflict, {"status": "conflict"})
        self.assertEqual((self.home / "guidance" / "global" / "skills" / "ordinary" / "SKILL.md")
                         .read_bytes(), first.encode("utf-8"))

    def test_bounded_ordinary_text_and_json_errors(self):
        self.initialize()
        original = self.guidance("rule", "read")["text"]
        oversized = b"ordinary-fixture" * (1024 * 1024 // len(b"ordinary-fixture") + 1)
        self.assertEqual(self.guidance("rule", "set", payload=oversized, code=1),
                         {"status": "invalid"})
        self.assertEqual(self.guidance("skill", "add", "--name", "ordinary",
                                      "--input-format", "json", payload=b'{"text":"ordinary"}', code=1),
                         {"status": "invalid"})
        self.assertEqual(self.guidance("rule", "read")["text"], original)
        self.assertEqual(self.guidance("skill", "list")["skills"], [])

    def test_rule_read_set_and_scoped_preservation(self):
        self.initialize()
        old = self.guidance("rule", "read")["text"]
        payload = "# 普通项目规则\n".encode("utf-8")
        self.assertEqual(self.guidance("rule", "set", "--scope", "fixture-a", payload=payload),
                         {"status": "updated"})
        self.assertEqual(self.guidance("rule", "set", "--scope", "fixture-a", payload=payload),
                         {"status": "unchanged"})
        self.assertEqual(self.guidance("rule", "read", "--scope", "fixture-a")["text"], payload.decode())
        self.assertEqual(self.guidance("rule", "read")["text"], old)

    def test_rule_reference_existing_unambiguous_fixture(self):
        self.initialize()
        target = (self.home / "guidance" / "global" / "AGENTS.md").as_posix()
        if re.fullmatch(r"(?:[A-Za-z]:)?/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+", target) is None:
            self.skipTest("temporary fixture's path cannot use the original unquoted include syntax")
        agy = self.guidance("rule", "ref", "--host", "antigravity")
        claude = self.guidance("rule", "ref", "--host", "claude")
        self.assertEqual(agy["reference"], f"@[MemoryStrata]({target})")
        self.assertEqual(claude["reference"], f"@{target}")

    def test_plugin_plan_is_inert_and_legacy_capture_defaults_off(self):
        result = self.plugin("plan", "--legacy-prefix")
        preview = result["preview"]
        self.assertEqual(result["status"], "preview")
        self.assertTrue(preview["legacy_prefix"])
        self.assertFalse(preview["auto_capture"])
        self.assertFalse(preview["with_mcp"])
        self.assertFalse(preview["native_install_verified"])
        self.assertEqual(preview["program_sha256"], sha256(self.program.read_bytes()).hexdigest())
        self.assertEqual(self.plugin("plan", "--legacy-prefix"), result)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_inactive_hook_entry_has_no_native_output(self):
        # Ordinary fictional startup events in known dialects. No real
        # host source/endpoint, credential, capture or permission operation.
        startup = {"hook_event_name": "SessionStart", "source": "startup",
                   "session_id": "synthetic-conversation"}
        frames = {
            "agy": {"hookEventName": "SessionStart", "conversationId": "synthetic-conversation"},
            "codex": startup, "claude-code": startup,
        }
        for host, frame in frames.items():
            result = self.cli("hook-emit", "--host", host,
                              payload=json.dumps(frame).encode("utf-8"), code=1)
            self.assertEqual(result, {"status": "unavailable", "reason": "trusted_native_binding_required"})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_hook_normal_dialect_shapes_and_bounded_frame(self):
        input_frame = {"hookEventName": "PreInvocation", "conversationId": "synthetic-conversation",
                       "invocationNum": 0, "lastUserInput": "普通合成输入"}
        for frame, reason in ((input_frame, "trusted_native_binding_required"),
                              ({**input_frame, "invocationNum": 1}, "native_event_ignored")):
            result = self.cli("hook-emit", "--host", "agy",
                              payload=json.dumps(frame, ensure_ascii=False).encode("utf-8"), code=1)
            self.assertEqual(result, {"status": "unavailable", "reason": reason})
        # Unrecognized ordinary layout and oversized ordinary fixture are
        # input validation only, not an attempted capture or authority test.
        self.assertEqual(self.cli("hook-emit", "--host", "codex", payload=b"{}", code=1),
                         {"status": "invalid"})
        self.assertEqual(self.cli("hook-emit", "--host", "agy", payload=b"f" * (128 * 1024 + 1), code=1),
                         {"status": "invalid"})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_actual_portable_cli_from_outside_source_tree(self):
        self.assertEqual(self.initialize(packaged=True), {"status": "ready"})
        added = self.guidance("skill", "add", "--name", "ordinary",
                              payload=skill("ordinary").encode("utf-8"), packaged=True)
        self.assertEqual(added, {"status": "added"})
        self.assertEqual([s["name"] for s in self.guidance("skill", "list", packaged=True)["skills"]],
                         ["ordinary"])
        self.assertEqual(self.guidance("rule", "set", payload=b"# Fictional rule\n", packaged=True),
                         {"status": "updated"})
        self.assertEqual(self.guidance("rule", "read", packaged=True)["text"], "# Fictional rule\n")
        self.assertEqual(self.plugin("plan", packaged=True)["status"], "preview")
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
