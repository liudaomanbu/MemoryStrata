"""合成目录：开放说明与现有授权边界的回归测试。"""
from copy import deepcopy
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
import unittest

from memorystrata.client import Client
from memorystrata.skills_open import MAX_BYTES, MAX_ENTRIES
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config, validate_config
from tools.build_zipapp import build

DAY = "2025-01-02"
DENIED = {"status": "denied"}


@unittest.skipUnless(which("git"), "requires Git")
class OpenRulesAndSkills(unittest.TestCase):
    def setUp(self):
        # One isolated root per test process; never adopt an existing path.
        base = Path(gettempdir()).resolve() / f"memorystrata-open-rules-{os.getpid()}"
        # Preserve standard cross-platform cleanup of the isolated fixture.
        def cleanup():
            with TemporaryDirectory(dir=base.parent, ignore_cleanup_errors=False) as trash:
                base.rename(Path(trash) / base.name)

        base.mkdir(mode=0o700, exist_ok=False)
        self.addCleanup(cleanup)
        self.base = base.resolve()
        self.project = self.base / "project"
        self.skill_dir = self.project / ".agents" / "skills"
        self.skill_dir.mkdir(parents=True)
        self.config = default_config("unit")
        self.config["open_guidance"] = {"unit": {"root": str(self.project)}}

    def skill(self, key, body="逐项查验三个合成条目。\n", *, front=None):
        path = self.skill_dir / key / "SKILL.md"
        path.parent.mkdir(exist_ok=True)
        if front is None:
            front = f"name: {key}\ndescription: 在核对合成材料时使用。\n"
        path.write_bytes(f"---\n{front}---\n{body}".encode())
        return path

    def inline(self, key, **kwargs):
        return {"name": key, "scope": "unit", "trigger": "核对模板", "body": "原配置正文",
                "kind": "procedure", "satisfied_by": [], **kwargs}

    def open(self):
        workspace = Workspace.create(self.base / "vault", self.config)
        client = Client(workspace, "unit")
        self.addCleanup(client.close)
        return workspace, client

    def catalog(self, client):
        result = client.call({"action": "start", "day": DAY, "lines": 100})
        self.assertEqual(result["status"], "selected")
        return result["guidance"]

    def test_start_and_on_demand_retain_exact_markdown(self):
        rules = "# 合成项目\r\n\n只做数据核对。\r\n"
        (self.project / "AGENTS.md").write_bytes(rules.encode())
        self.config["rules"]["unit"] = {"style": "简洁"}
        body = "\r\n## 核对\r\n逐项查验；最后记录结果。\r\n"
        self.skill("check-data", body, front=(
            "name: check-data\n"
            'description: "核对合成材料，遇到缺项应停。"\n'
            "metadata:\n  scope: fixture-only\n  kind: internal\n  satisfied_by: not-for-model\n"
            "allowed-tools: Read\n"
        ))
        workspace, client = self.open()
        version = workspace.broker.stores["private"].read().version
        view = self.catalog(client)
        self.assertEqual(view["rules"], {"AGENTS.md": rules, "style": "简洁"})
        self.assertEqual(view["skills"], [{"name": "check-data", "trigger": "核对合成材料，遇到缺项应停。"}])
        self.assertNotIn("最后记录结果", json.dumps(view, ensure_ascii=False))
        self.assertNotIn(str(self.project), str(view))
        self.assertEqual(client.call({"action": "skill", "name": "check-data"}), {"status": "ready", "body": body})
        self.assertEqual(workspace.broker.stores["private"].read().version, version)
        self.assertNotIn(body.encode(), (workspace.root / "current.json").read_bytes())

    def test_legacy_higher_binding_retains_protection_while_new_skill_needs_no_level(self):
        self.config["levels"].append("sensitive")
        self.config["admitted"] = True
        self.config["profiles"]["high"] = {**self.config["profiles"]["local"], "clearance": "sensitive",
                                            "model_limit": "sensitive", "environment_limit": "sensitive",
                                            "automatic": "sensitive"}
        self.config["skills"] = [
            self.inline("portable"), self.inline("legacy", level="sensitive", body="旧配置受限流程")
        ]
        self.skill("legacy")
        workspace, low = self.open()
        self.assertEqual([r["name"] for r in self.catalog(low)["skills"]], ["portable"])
        self.assertEqual(low.call({"action": "skill", "name": "legacy"}), DENIED)
        self.assertEqual(low.call({"action": "skill", "name": "portable"})["body"], "原配置正文")
        high = Client(workspace, "unit", "high")
        self.addCleanup(high.close)
        self.assertEqual(high.call({"action": "skill", "name": "legacy"})["body"], "旧配置受限流程")
        self.assertEqual(high.session.taint, "sensitive")

    def test_only_verified_model_identity_filters_capabilities(self):
        self.config["profiles"]["local"]["model"] = "verified-model"
        self.config["open_guidance"]["unit"]["skills"] = {
            "assist": {"kind": "capability", "satisfied_by": ["verified-model"]},
            "operate": {"kind": "procedure", "satisfied_by": ["verified-model"]},
        }
        self.config["skills"] = [self.inline("inline-assist", kind="capability", satisfied_by=["verified-model"])]
        for key in ("assist", "operate"):
            self.skill(key)
        workspace, client = self.open()
        session = client.session
        self.assertEqual([r["name"] for r in self.catalog(client)["skills"]],
                         ["inline-assist", "assist", "operate"])
        self.assertEqual([r["name"] for r in workspace.guidance(
            session, "unit", verified_model="verified-model")["skills"]], ["operate"])
        self.assertEqual(workspace.guidance(session, "unit", skill="assist", verified_model="verified-model"), DENIED)
        self.assertEqual(workspace.guidance(session, "unit", skill="operate", verified_model="verified-model")["status"],
                         "ready")
        self.assertEqual(workspace.guidance(session, "unit", skill="assist", verified_model="other-model")["status"],
                         "ready")
        self.assertEqual(client.call({"action": "skill", "name": "assist", "verified_model": "other-model"}), DENIED)

    def test_scoped_activation_and_existing_policy_retirement(self):
        self.config["scopes"]["unmapped"] = "private"
        self.config["profiles"]["local"]["scopes"].append("unmapped")
        self.skill("accepted")
        workspace, client = self.open()
        self.assertEqual(workspace.guidance(client.session, "unmapped")["skills"], [])
        self.assertEqual(workspace.guidance(client.session, "unmapped", skill="accepted"), DENIED)
        self.assertTrue(workspace.rotate_context("unit"))
        self.assertEqual(client.call({"action": "skill", "name": "accepted"}), DENIED)

    def test_current_files_are_screened_before_any_disclosure(self):
        path = self.skill("matrix")
        workspace, client = self.open()
        self.assertEqual(len(self.catalog(client)["skills"]), 1)
        self.skill("matrix", "patient_id: synthetic-only\n")
        (self.project / "AGENTS.md").write_text("password: synthetic-rule-fixture\n", encoding="utf-8")
        self.assertEqual(self.catalog(client)["skills"], [])
        self.assertEqual(self.catalog(client)["rules"], {})
        self.assertEqual(client.call({"action": "skill", "name": "matrix"}), DENIED)
        self.skill("matrix", "[模板](references/rule.md)\n")
        resource = path.parent / "references" / "rule.md"
        resource.parent.mkdir()
        resource.write_text("patient_id: synthetic-resource-fixture\n", encoding="utf-8")
        self.assertEqual(workspace.guidance(client.session, "unit", skill="matrix", resource="references/rule.md"),
                         DENIED)

    def test_resource_is_a_separate_trusted_text_read_not_an_action(self):
        path = self.skill("assemble", "[模板](assets/check.md)\n[说明](references/other.txt)\n"
                                      "[脚本](scripts/apply.txt)\n")
        for folder, file in (("assets", "check.md"), ("assets", "unused.txt"),
                             ("references", "other.txt"), ("scripts", "apply.txt")):
            target = path.parent / folder / file
            target.parent.mkdir(exist_ok=True)
            target.write_text("合成资料 " + file, encoding="utf-8")
        workspace, client = self.open()

        def read(resource):
            return workspace.guidance(client.session, "unit", skill="assemble", resource=resource)

        self.assertEqual(read("assets/check.md"), {"status": "ready", "body": "合成资料 check.md"})
        self.assertEqual(read("references/other.txt"), {"status": "ready", "body": "合成资料 other.txt"})
        for target in ("assets/unused.txt", "scripts/apply.txt", "../fixture.md", "assets/sub/check.md",
                       "https://example.invalid/fake.md", "assets/CON.txt"):
            with self.subTest(target=target):
                self.assertEqual(read(target), DENIED)
        self.assertEqual(client.call({"action": "skill", "name": "assemble", "resource": "assets/check.md"}), DENIED)

    def test_bounded_and_malformed_files_fail_closed(self):
        self.skill("bad-front", front="name: bad-front\ndescription: 一\nname: duplicate\n")
        self.skill("mismatch", front="name: other\ndescription: 合成描述\n")
        self.skill("oversized", "x" * (MAX_BYTES + 1))
        self.skill("good", front="name: good\ndescription: >-\n  跨行\n  合成描述。\n")
        (self.skill_dir / "bad-encoding").mkdir()
        (self.skill_dir / "bad-encoding" / "SKILL.md").write_bytes(b"\xff")
        (self.skill_dir / "not-a-file" / "SKILL.md").mkdir(parents=True)
        _, client = self.open()
        self.assertEqual(self.catalog(client)["skills"], [{"name": "good", "trigger": "跨行 合成描述。"}])
        for value in ("invalid/identifier", "../good", "bad-front", "mismatch", "oversized", "bad-encoding",
                      "not-a-file", None):
            self.assertEqual(client.call({"action": "skill", "name": value}), DENIED)
        for i in range(MAX_ENTRIES):
            (self.skill_dir / f"extra-{i}").mkdir()
        self.assertEqual(self.catalog(client)["skills"], [])
        self.assertEqual(client.call({"action": "skill", "name": "good"})["status"], "ready")

    def test_file_and_directory_symbolic_links_are_rejected(self):
        unmounted = self.base / "unmounted"
        unmounted.mkdir()
        (unmounted / "SKILL.md").write_text("---\nname: linked-directory\ndescription: 合成目录\n---\n正文",
                                            encoding="utf-8")
        file = self.skill_dir / "linked-file" / "SKILL.md"
        file.parent.mkdir()
        try:
            file.symlink_to(unmounted / "SKILL.md")
            (self.skill_dir / "linked-directory").symlink_to(unmounted, target_is_directory=True)
            (self.project / "AGENTS.md").symlink_to(unmounted / "SKILL.md")
        except (OSError, NotImplementedError):
            self.skipTest("host cannot create synthetic symbolic links")
        _, client = self.open()
        self.assertEqual(self.catalog(client)["skills"], [])
        self.assertEqual(self.catalog(client)["rules"], {})
        self.assertEqual(client.call({"action": "skill", "name": "linked-directory"}), DENIED)
        self.assertEqual(client.call({"action": "skill", "name": "linked-file"}), DENIED)

    def test_noncanonical_root_and_unsafe_inline_config_are_invalid(self):
        for root in ("relative", str(self.project / ".." / "elsewhere")):
            cfg = deepcopy(self.config)
            cfg["open_guidance"]["unit"]["root"] = root
            with self.assertRaises(Invalid):
                validate_config(cfg)
        cfg = deepcopy(self.config)
        cfg["skills"] = [self.inline("sensitive-source", body="patient_id: synthetic-inline-fixture")]
        with self.assertRaises(Invalid):
            validate_config(cfg)

    def test_regular_files_with_multiple_hard_links_are_rejected(self):
        try:
            os.link(self.skill("hard-linked"), self.base / "linked-alias.md")
        except (OSError, NotImplementedError):
            self.skipTest("host cannot create synthetic hard links")
        _, client = self.open()
        self.assertEqual(self.catalog(client)["skills"], [])
        self.assertEqual(client.call({"action": "skill", "name": "hard-linked"}), DENIED)

    def test_installed_zipapp_exposes_only_existing_mcp_entries(self):
        self.skill("check-data", "便携包合成正文。\n")
        binary, config, home = (self.base / name for name in ("portable.pyz", "config.json", "vault"))
        build(binary)
        config.write_text(json.dumps(self.config), encoding="utf-8")
        app = [sys.executable, "-I", str(binary), "project"]

        def run(args, data=b""):
            result = subprocess.run(app + args + ["--home", str(home), "--scope", "unit"],
                                    input=data, capture_output=True, cwd=self.base, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            return result.stdout

        self.assertEqual(json.loads(run(["init", "--config", str(config)]))["status"], "initialized")
        frames = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": "memory_start", "arguments": {"day": DAY}}},
            {"id": 4, "method": "tools/call", "params": {"name": "memory_skill", "arguments": {"name": "check-data"}}},
        ]
        payload = "".join(json.dumps({"jsonrpc": "2.0", **f}) + "\n" for f in frames).encode()
        results = {row["id"]: row["result"] for row in map(json.loads, run(["mcp"], payload).splitlines())}
        schema = next(t["inputSchema"] for t in results[2]["tools"] if t["name"] == "memory_skill")
        self.assertEqual(list(schema["properties"]), ["name"])
        startup = json.loads(results[3]["content"][0]["text"])
        self.assertEqual(startup["status"], "selected")
        self.assertEqual(startup["guidance"]["skills"], [{"name": "check-data", "trigger": "在核对合成材料时使用。"}])
        self.assertEqual(json.loads(results[4]["content"][0]["text"]), {"status": "ready", "body": "便携包合成正文。\n"})


if __name__ == "__main__":
    unittest.main()
