"""Canonical guidance uses the same reader on ordinary local synthetic trees."""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import skills_open
from memorystrata.client import Client
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config, validate_config


class Fixtures:
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.base / "guidance" / "global"
        self.root.mkdir(parents=True)
        self.rules = "# 合成规则\r\n只核对虚构条目。\r\n"
        (self.root / "AGENTS.md").write_bytes(self.rules.encode())
        self.canonical = {"root": str(self.root), "layout": "canonical"}
        self.legacy = {"root": str(self.root)}

    def skill(self, key, body="核对合成数据。\n", *, canonical=True, root=None):
        root = self.root if root is None else root
        parts = ("skills",) if canonical else (".agents", "skills")
        leaf = root.joinpath(*parts, key)
        leaf.mkdir(parents=True, exist_ok=True)
        path = leaf / "SKILL.md"
        head = f"---\r\nname: {key}\r\ndescription: 合成核对。\r\n---\r\n"
        path.write_bytes((head + body).encode())
        return leaf



class Layouts(Fixtures, unittest.TestCase):
    def test_only_exact_layout_enum_and_no_additional_mapping_fields(self):
        cfg = default_config("unit")
        for mapping in (self.legacy, {**self.legacy, "layout": "dot_agents"}, self.canonical):
            cfg["open_guidance"] = {"unit": mapping}
            validate_config(cfg)
            self.assertEqual(skills_open.OpenGuidance(mapping).rules(), self.rules)
        for value in ("", "CANONICAL", "skills", ".agents/skills", "../skills", None, False, 1, [], {}):
            with self.subTest(value=value):
                mapping = {**self.legacy, "layout": value}
                cfg["open_guidance"] = {"unit": mapping}
                with self.assertRaises(Invalid):
                    validate_config(cfg)
                with self.assertRaises(Invalid):
                    skills_open.OpenGuidance(mapping)
        for extra in ({"directory": "skills"}, {"layout": "canonical", "level": "public"}):
            cfg["open_guidance"] = {"unit": {**self.legacy, **extra}}
            with self.assertRaises(Invalid):
                validate_config(cfg)

    def test_default_and_explicit_layouts_do_not_search_or_mix_other_tree(self):
        self.skill("shared", "canonical正文。\r\n")
        self.skill("shared", "dot-agents正文。\r\n", canonical=False)
        self.skill("only-new")
        self.skill("only-old", canonical=False)
        old = skills_open.OpenGuidance(self.legacy)
        explicit = skills_open.OpenGuidance({**self.legacy, "layout": "dot_agents"})
        new = skills_open.OpenGuidance(self.canonical)
        self.assertEqual(old.rules(), new.rules())
        self.assertEqual(old.summaries(set(), None), explicit.summaries(set(), None))
        self.assertEqual([x["name"] for x in old.summaries(set(), None)], ["only-old", "shared"])
        self.assertEqual([x["name"] for x in new.summaries(set(), None)], ["only-new", "shared"])
        self.assertEqual(old.load("shared", None, None), "dot-agents正文。\r\n")
        self.assertEqual(explicit.load("shared", None, None), old.load("shared", None, None))
        self.assertEqual(new.load("shared", None, None), "canonical正文。\r\n")
        self.assertIsNone(new.load("only-old", None, None))
        self.assertIsNone(old.load("only-new", None, None))
        only_new = self.base / "guidance" / "scopes" / "unit"
        self.skill("canonical", root=only_new)
        missing = skills_open.OpenGuidance({"root": str(only_new)})
        self.assertEqual(missing.summaries(set(), None), [])
        self.assertIsNone(missing.load("canonical", None, None))
        scoped = skills_open.OpenGuidance({"root": str(only_new), "layout": "canonical"})
        self.assertEqual(scoped.summaries(set(), None),
                         [{"name": "canonical", "trigger": "合成核对。"}])
        self.assertEqual(scoped.load("canonical", None, None), "核对合成数据。\n")

    def test_three_levels_use_same_fixed_path_and_current_reference(self):
        text = "请核对[模板](references/example.md)和 `assets/note.txt`。\r\n"
        leaf = self.skill("manual", text)
        (leaf / "references").mkdir()
        (leaf / "assets").mkdir()
        note = "虚构说明，提及 `references/extra.txt`。\r\n"
        (leaf / "references" / "example.md").write_bytes(note.encode())
        (leaf / "references" / "extra.txt").write_text("另一普通说明", encoding="utf8")
        (leaf / "assets" / "note.txt").write_text("合成附录", encoding="utf8")
        self.skill("assist")
        self.skill("reserved")
        self.skill("manual", "另一个布局不应被读取。", canonical=False)
        modes = {
            "assist": {"kind": "capability", "satisfied_by": ["fixture-rev-a"]},
            "manual": {"kind": "procedure", "satisfied_by": ["fixture-rev-a"]},
        }
        opened = skills_open.OpenGuidance({**self.canonical, "skills": modes})
        seen, bodies = [], []
        original_text, original_parse = skills_open._text, skills_open._parse

        def observed(path):
            seen.append(path.relative_to(self.root).as_posix())
            return original_text(path)

        def parsed(raw, key, *, body):
            bodies.append(body)
            return original_parse(raw, key, body=body)

        with patch.object(skills_open, "_text", observed), patch.object(skills_open, "_parse", parsed):
            self.assertEqual(opened.summaries({"reserved"}, "fixture-rev-a"),
                             [{"name": "manual", "trigger": "合成核对。"}])
            self.assertEqual(seen, ["skills/manual/SKILL.md"])
            self.assertEqual(bodies, [False])
            for model in (None, "fixture-rev-b"):
                seen.clear()
                self.assertEqual([x["name"] for x in opened.summaries({"reserved"}, model)],
                                 ["assist", "manual"])
                self.assertEqual(seen, ["skills/assist/SKILL.md", "skills/manual/SKILL.md"])
            seen.clear()
            self.assertIsNone(opened.load("assist", "fixture-rev-a", None))
            self.assertEqual(seen, [])
            self.assertEqual(opened.load("manual", "fixture-rev-a", None), text)
            seen.clear()
            self.assertEqual(opened.load("manual", "fixture-rev-a", "references/example.md"), note)
            self.assertEqual(seen, ["skills/manual/SKILL.md", "skills/manual/references/example.md"])
            seen.clear()
            self.assertEqual(opened.load("manual", None, "assets/note.txt"), "合成附录")
            self.assertEqual(seen, ["skills/manual/SKILL.md", "skills/manual/assets/note.txt"])
            seen.clear()
            self.assertIsNone(opened.load("manual", None, "references/extra.txt"))
            self.assertEqual(seen, ["skills/manual/SKILL.md"])
            self.skill("manual", "当前不再引用资料。\n")
            seen.clear()
            self.assertIsNone(opened.load("manual", None, "references/example.md"))
            self.assertEqual(seen, ["skills/manual/SKILL.md"])

    def test_current_regular_contents_keep_existing_public_screen(self):
        self.skill("sop", "patient_id: synthetic-only\n")
        (self.root / "AGENTS.md").write_text("password: synthetic-rule-fixture\n", encoding="utf8")
        opened = skills_open.OpenGuidance(self.canonical)
        self.assertIsNone(opened.rules())
        self.assertEqual(opened.summaries(set(), None), [])
        self.assertIsNone(opened.load("sop", None, None))
        leaf = self.skill("sop", "读取[合成说明](references/test.md)。\n")
        (leaf / "references").mkdir()
        resource = leaf / "references" / "test.md"
        resource.write_text("patient_id: synthetic-resource-fixture\n", encoding="utf8")
        self.assertEqual(opened.summaries(set(), None), [{"name": "sop", "trigger": "合成核对。"}])
        self.assertIsNone(opened.load("sop", None, "references/test.md"))
        resource.write_text("已核合成说明。", encoding="utf8")
        self.assertEqual(opened.load("sop", None, "references/test.md"), "已核合成说明。")

    def test_canonical_uses_same_bounded_file_and_entry_limits(self):
        self.skill("good")
        self.skill("oversized", "x" * (skills_open.MAX_BYTES + 1))
        invalid = self.skill("wrong")
        (invalid / "SKILL.md").write_bytes(b"\xff")
        opened = skills_open.OpenGuidance(self.canonical)
        self.assertEqual(opened.summaries(set(), None), [{"name": "good", "trigger": "合成核对。"}])
        self.assertIsNone(opened.load("oversized", None, None))
        self.assertIsNone(opened.load("wrong", None, None))
        # The same global inventory cap applies to the ordinary real directory.
        for i in range(skills_open.MAX_ENTRIES - 2):
            (self.root / "skills" / f"extra-{i}").mkdir()
        self.assertEqual(opened.summaries(set(), None), [])
        self.assertIsNotNone(opened.load("good", None, None))


@unittest.skipUnless(which("git"), "requires Git")
class WorkspaceCanonical(Fixtures, unittest.TestCase):
    def test_workspace_actual_existing_client_and_trusted_resource(self):
        leaf = self.skill("manual", "核对[合成说明](references/guide.txt)。\n")
        (leaf / "references").mkdir()
        (leaf / "references" / "guide.txt").write_text("普通合成附录。", encoding="utf8")
        self.skill("assist", "合成能力说明。\n")
        self.skill("legacy-only", canonical=False)
        modes = {"manual": {"kind": "procedure", "satisfied_by": ["fixture-rev-a"]},
                 "assist": {"kind": "capability", "satisfied_by": ["fixture-rev-a"]}}
        cfg = default_config("unit")
        cfg["open_guidance"] = {"unit": {**self.canonical, "skills": modes}}
        cfg["profiles"]["local"]["model"] = "fixture-rev-a"
        workspace = Workspace.create(self.base / "vault", deepcopy(cfg))
        client = Client(workspace, "unit")
        self.addCleanup(client.close)
        actual = client.call({"action": "start", "day": "2030-01-01", "lines": 100})
        self.assertEqual(actual["status"], "selected")
        guide = actual["guidance"]
        self.assertEqual(guide["rules"]["AGENTS.md"], self.rules)
        self.assertEqual(guide["skills"], [{"name": name, "trigger": "合成核对。"}
                                          for name in ("assist", "manual")])
        self.assertEqual(client.call({"action": "skill", "name": "assist"}),
                         {"status": "ready", "body": "合成能力说明。\n"})
        current = workspace.guidance(client.session, "unit", verified_model="fixture-rev-a")
        self.assertEqual(current["skills"], [{"name": "manual", "trigger": "合成核对。"}])
        result = workspace.guidance(client.session, "unit", skill="manual",
                                    resource="references/guide.txt", verified_model="fixture-rev-a")
        self.assertEqual(result, {"status": "ready", "body": "普通合成附录。"})
        self.assertEqual(client.call({"action": "skill", "name": "manual"}),
                         {"status": "ready", "body": "核对[合成说明](references/guide.txt)。\n"})
        self.assertEqual(client.call({"action": "skill", "name": "legacy-only"}), {"status": "denied"})
        self.assertEqual(client.call({"action": "skill", "name": "manual", "resource": "references/guide.txt"}),
                         {"status": "denied"})


if __name__ == "__main__":
    unittest.main()
