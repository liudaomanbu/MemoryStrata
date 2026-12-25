"""Progressive disclosure through the existing trusted entry, synthetic fixtures only."""
import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import skills_open
from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config


@unittest.skipUnless(os.name == "nt", "requires Windows directory sharing semantics")
class WindowsDirectory(unittest.TestCase):
    def test_ordinary_directory_rename_requires_released_handle(self):
        # Only the test's own new, empty leaf directory; no concurrent operations.
        with TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            leaf, renamed = parent/"leaf", parent/"renamed"
            leaf.mkdir()
            with skills_open._directory(leaf):
                with self.assertRaises(OSError) as refused:
                    os.rename(leaf, renamed)
                # Windows may report sharing violation or access denied.
                self.assertIn(refused.exception.winerror, (32, 5))
                self.assertTrue(leaf.is_dir())
                self.assertFalse(renamed.exists())
            os.rename(leaf, renamed)
            self.assertFalse(leaf.exists())
            self.assertTrue(renamed.is_dir())


@unittest.skipUnless(which("git"), "requires Git")
class Disclosure(unittest.TestCase):
    def setUp(self):
        project = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = project/"fixture"
        self.skills = self.root/".agents"/"skills"
        self.note = "references/tool.txt"
        self.body = "仅在需要核对工具名时读[说明](references/tool.txt)。\r\n"
        modes = {key: {"kind": kind, "satisfied_by": ["fixture-rev-a"]}
                 for key, kind in (("check", "capability"), ("manual", "procedure"))}
        cfg = default_config("orchard")
        cfg["open_guidance"] = {"orchard": {"root": str(self.root), "skills": modes}}
        cfg["scopes"]["grove"] = "private"
        cfg["profiles"]["local"]["scopes"].append("grove")
        for key in ("check", "manual"):
            path = self.skills/key
            (path/"references").mkdir(parents=True)
            self.write(key, self.body)
            (path/self.note).write_text("虚构工具标识 fixture-check，只作引用。", encoding="utf8")
        self.w = Workspace.create(project/"vault", cfg)
        self.c = Client(self.w, "orchard")
        self.addCleanup(self.c.close)

    def write(self, key, body):
        path = self.skills/key/"SKILL.md"
        path.write_bytes((f"---\r\nname: {key}\r\ndescription: 合成核对。\r\n---\r\n"+body).encode())

    def lookup(self, **kwargs):
        return self.w.guidance(self.c.session, "orchard", **kwargs)

    def test_catalog_body_and_explicit_resource_read_different_parts(self):
        calls = []
        checked = skills_open._text

        def tracked(path):
            calls.append(path.relative_to(self.root).as_posix())
            return checked(path)

        with patch.object(skills_open, "_text", tracked):
            catalog = self.lookup()
            self.assertEqual(catalog["skills"], [{"name": k, "trigger": "合成核对。"} for k in ("check", "manual")])
            self.assertFalse(any("references/" in p for p in calls))
            self.assertNotIn("fixture-check", str(catalog))
            calls.clear()
            self.assertEqual(self.lookup(skill="check"), {"status": "ready", "body": self.body})
            self.assertEqual(calls, [".agents/skills/check/SKILL.md"])
            calls.clear()
            resource = self.lookup(skill="check", resource=self.note)
            self.assertEqual(resource, {"status": "ready", "body": "虚构工具标识 fixture-check，只作引用。"})
            self.assertEqual(calls, [".agents/skills/check/SKILL.md", ".agents/skills/check/references/tool.txt"])

    def test_catalog_never_constructs_a_separate_instruction_body(self):
        # A level-one result must not slice out the body, including for longer
        # SOPs. The safety screen still checks the original file as a whole.
        class NoBodyCopy(str):
            def __getitem__(self, key):
                if isinstance(key, slice):
                    raise AssertionError("catalog must not construct the instruction body")
                return super().__getitem__(key)

        raw = NoBodyCopy("---\r\nname: manual\r\ndescription: 合成核对。\r\n---\r\n"+self.body)
        descriptor, body = skills_open._parse(raw, "manual", body=False)
        self.assertEqual(descriptor, {"name": "manual", "trigger": "合成核对。"})
        self.assertIsNone(body)

    def test_unsupported_selectors_do_not_open_a_file(self):
        with patch.object(skills_open, "_text", side_effect=AssertionError("must not open a file")):
            for selector in ("../outside.md", "scripts/fixture.py", "references/a/b.txt",
                             "references/file.bin", "https://example.invalid/file", "assets/CON.txt"):
                with self.subTest(selector=selector):
                    self.assertEqual(self.lookup(skill="manual", resource=selector), {"status": "denied"})

    def test_catalog_filters_before_opening_and_point_reads_recheck_current_model(self):
        seen = []
        checked = skills_open._text

        def tracked(path):
            seen.append(path)
            return checked(path)

        with patch.object(skills_open, "_text", tracked):
            for model, names in ((None, ["check", "manual"]), ("fixture-rev-b", ["check", "manual"]),
                                 ("fixture-rev-a", ["manual"])):
                seen.clear()
                self.assertEqual([s["name"] for s in self.lookup(verified_model=model)["skills"]], names)
                self.assertEqual(self.skills/"check"/"SKILL.md" in seen, "check" in names)
            seen.clear()
            for resource in (None, self.note):
                self.assertEqual(self.lookup(skill="check", resource=resource, verified_model="fixture-rev-a"),
                                 {"status": "denied"})
            self.assertEqual(seen, [])
            self.assertEqual(self.lookup(skill="manual", resource=self.note, verified_model="fixture-rev-a")["status"],
                             "ready")
            self.assertEqual(self.lookup(skill="check", resource=self.note, verified_model="fixture-rev-b")["status"],
                             "ready")

    def test_resource_requires_current_reference_and_does_not_expand_other_resources(self):
        second = self.skills/"manual"/"references"/"second.txt"
        second.write_text("synthetic second body", encoding="utf8")
        note = self.skills/"manual"/self.note
        note.write_text("见 `references/second.txt` 和 `scripts/fixture.py`。", encoding="utf8")
        self.assertEqual(self.lookup(skill="manual", resource=self.note)["body"], note.read_text(encoding="utf8"))
        self.assertEqual(self.lookup(skill="manual", resource="references/second.txt"), {"status": "denied"})
        self.write("manual", "说明已不再引用工具。")
        self.assertEqual(self.lookup(skill="manual", resource=self.note), {"status": "denied"})

    def test_linked_resource_is_not_read_and_no_target_path_returned(self):
        reference = self.skills/"manual"/self.note
        reference.unlink()
        try:
            reference.symlink_to(self.skills/"check"/self.note)
        except (OSError, NotImplementedError):
            self.skipTest("synthetic symlink unavailable")
        self.assertEqual(self.lookup(skill="manual", resource=self.note), {"status": "denied"})

    def test_no_skill_level_binding_and_current_workspace_authorization_is_required(self):
        self.assertNotIn("level", self.w.config["open_guidance"]["orchard"]["skills"]["manual"])
        self.assertEqual(self.lookup(skill="manual", resource=self.note)["status"], "ready")
        self.assertEqual(self.w.guidance(self.c.session, "grove", skill="manual", resource=self.note),
                         {"status": "denied"})
        self.assertTrue(self.w.rotate_context("orchard"))
        for kwargs in ({}, {"skill": "manual"}, {"skill": "manual", "resource": self.note}):
            self.assertEqual(self.lookup(**kwargs), {"status": "denied"})
