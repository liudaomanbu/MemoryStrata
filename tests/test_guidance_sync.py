"""Owner-controlled guidance synchronization; isolated fictional paths only."""
import json
import os
import re
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import guidance_sync as sync
from memorystrata.skills_open import OpenGuidance
from memorystrata.wire import Invalid


def skill(name, body="Fictional skill instruction."):
    return f"---\nname: {name}\ndescription: Example {name}.\n---\n{body}\n"


class GuidanceSyncTests(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.vault = self.lab/"vault"
        self.vault.mkdir(mode=0o700)
        self.root = sync.init_guidance(self.vault, ["project-a", "project-b"])
        self.global_root = self.root/"global"
        self.project = self.root/"scopes"/"project-a"
        self.host_a, self.host_b = self.lab/"fixture-a", self.lab/"fixture-b"
        self.host_a.mkdir(mode=0o700)
        self.host_b.mkdir(mode=0o700)

    def add(self, name, *, scope=None, kind="procedure", models=None, body=None, resources=None):
        return sync.add_skill(self.vault, name, skill(name, body or "Fictional skill instruction."),
                              scope=scope, kind=kind, satisfied_by=models, resources=resources)

    def config(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def catalog(self, scope=None):
        return [item["name"] for item in sync.list_skills(self.vault, scope=scope)]

    def test_authoritative_global_and_scope_rules_separate_and_idempotent(self):
        self.assertEqual(sync.init_guidance(self.vault, ["project-a"]), self.root)
        default = sync.read_rule(self.vault)
        self.assertIn("用户当下明确指令", default)
        self.assertEqual(sync.set_rule(self.vault, "# Synthetic rule\n")["status"], "updated")
        self.assertEqual(sync.set_rule(self.vault, "# Synthetic rule\n")["status"], "unchanged")
        self.assertEqual(sync.read_rule(self.vault, "project-a"), default)
        self.assertEqual(sync.set_rule(self.vault, "# Project rule\n", scope="project-a")["status"], "updated")
        self.assertEqual(sync.read_rule(self.vault), "# Synthetic rule\n")
        self.assertEqual(sync.read_rule(self.vault, "project-a"), "# Project rule\n")
        self.assertEqual(self.add("manual")["status"], "added")
        self.assertEqual(self.add("manual")["status"], "unchanged")
        self.assertEqual(self.add("manual", scope="project-a")["status"], "added")
        self.assertEqual(self.catalog(), ["manual"])
        self.assertEqual(self.catalog("project-a"), ["manual"])
        self.assertEqual(self.catalog("project-b"), [])
        with self.assertRaises(sync.Conflict):
            self.add("manual", body="Different fictional revision.")
        self.assertEqual(sync.remove_skill(self.vault, "manual")["status"], "removed")
        self.assertEqual(sync.remove_skill(self.vault, "manual")["status"], "absent")
        self.assertEqual(self.catalog("project-a"), ["manual"])

    def test_canonical_reader_uses_real_directory_and_original_disclosure_checks(self):
        self.add("checker", kind="capability", models=["verified-fixture"])
        self.add("manual", kind="procedure", models=["verified-fixture"],
                 body="Read [note](references/note.md) and scripts/check.py.",
                 resources={"references/note.md": "Fictional note.",
                            "scripts/check.py": "print('fictional')"})
        adapter = sync.CanonicalGuidance(self.vault)
        actual = sync._text
        seen = []

        def track(path):
            seen.append(path)
            return actual(path)

        with patch.object(sync, "_text", track):
            self.assertEqual([x["name"] for x in adapter.summaries(verified_model=None)], ["checker", "manual"])
            seen.clear()
            self.assertEqual([x["name"] for x in adapter.summaries(verified_model="verified-fixture")], ["manual"])
            self.assertNotIn(self.global_root/"skills"/"checker"/"SKILL.md", seen)
            self.assertIsNone(adapter.load("checker", "verified-fixture"))
            self.assertEqual(adapter.load("manual", "verified-fixture", "references/note.md"), "Fictional note.")
            self.assertIsNone(adapter.load("manual", "verified-fixture", "scripts/check.py"))
            self.assertIsNone(adapter.load("manual", None, "../outside.md"))
            self.assertIsNone(adapter.load("manual", None, "references/unlisted.md"))
        self.assertEqual(OpenGuidance({"root": str(self.global_root)}).summaries([], None), [])
        self.assertFalse((self.global_root/".agents").exists())
        self.assertEqual(adapter.rules(), sync.read_rule(self.vault))

    def test_zero_copy_global_scoped_and_rules_links_and_safe_unlink(self):
        one, two, project = self.host_a/"skills", self.host_b/"skills", self.host_b/"project-skills"
        rule = self.host_a/"rules"
        self.assertEqual(sync.map_directory(self.vault, one)["status"], "mapped")
        self.assertEqual(sync.map_directory(self.vault, two)["status"], "mapped")
        self.assertEqual(sync.map_directory(self.vault, project, scope="project-a")["status"], "mapped")
        self.assertEqual(sync.map_directory(self.vault, rule, kind="rules")["status"], "mapped")
        self.assertEqual(sync.map_directory(self.vault, one)["status"], "unchanged")
        self.add("common", resources={"references/note.md": "Fictional note"})
        self.add("local-only", scope="project-a")
        source = self.global_root/"skills"/"common"/"SKILL.md"
        original = source.read_bytes()
        for mapping in (one, two):
            self.assertTrue(os.path.samefile(mapping/"common"/"SKILL.md", source))
            self.assertFalse((mapping/"local-only").exists())
        self.assertTrue(os.path.samefile(project/"local-only"/"SKILL.md",
                                        self.project/"skills"/"local-only"/"SKILL.md"))
        self.assertFalse((project/"common").exists())
        sync.set_rule(self.vault, "# New fictional rule")
        self.assertEqual((rule/"AGENTS.md").read_text(encoding="utf-8"), "# New fictional rule")
        self.assertEqual(sync.unlink_target(self.vault, one)["status"], "unmapped")
        self.assertFalse(one.exists())
        self.assertEqual(source.read_bytes(), original)
        self.assertTrue(os.path.samefile(two/"common"/"SKILL.md", source))
        sync.remove_skill(self.vault, "common")
        self.assertFalse((two/"common").exists())
        self.assertTrue((project/"local-only"/"SKILL.md").exists())
        self.assertEqual(sync.unlink_target(self.vault, two)["status"], "unmapped")
        self.assertEqual(sync.unlink_target(self.vault, project)["status"], "unmapped")
        self.assertEqual(sync.unlink_target(self.vault, rule)["status"], "unmapped")
        self.assertEqual(sync.unlink_target(self.vault, one)["status"], "absent")
        self.assertTrue((self.project/"skills"/"local-only"/"SKILL.md").exists())
        self.assertEqual(sync.read_rule(self.vault), "# New fictional rule")

    def test_antigravity_explicit_filtering_preserves_existing_user_settings(self):
        path = self.host_a/"skills.json"
        original = {"entries": [{"path": "fixture-user-skills", "exclude": ["manual-user"]}],
                    "enabled": True, "number": 3, "nested": {"note": "Fictional setting"}}
        path.write_text(json.dumps(original), encoding="utf-8")
        self.add("checker", kind="capability", models=["verified-model"])
        self.add("manual", kind="procedure", models=["verified-model"])
        self.add("project-skill", scope="project-a")
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model=None)["exclude"], [])
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model="unknown-version")["exclude"], [])
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model="verified-model")["exclude"], ["checker"])
        sync.map_antigravity(self.vault, path, verified_model="verified-model")
        config = self.config(path)
        self.assertEqual(config["entries"][0], original["entries"][0])
        self.assertEqual(config["entries"][1]["exclude"], ["checker"])
        self.assertEqual(Path(config["entries"][1]["path"]), self.global_root/"skills")
        self.assertEqual(sync.map_antigravity(self.vault, path, verified_model="verified-model")["status"], "unchanged")
        sync.map_antigravity(self.vault, path, scope="project-a")
        self.assertEqual(len(self.config(path)["entries"]), 3)
        self.add("new-check", kind="capability", models=["verified-model"])
        # The live directory updates, but exclude is a static configuration hint.
        self.assertTrue((Path(self.config(path)["entries"][1]["path"])/"new-check"/"SKILL.md").exists())
        self.assertEqual(self.config(path)["entries"][1]["exclude"], ["checker"])
        sync.map_antigravity(self.vault, path, verified_model="verified-model")
        self.assertEqual(self.config(path)["entries"][1]["exclude"], ["checker", "new-check"])
        sync.map_antigravity(self.vault, path, verified_model=None)
        self.assertEqual(self.config(path)["entries"][1]["exclude"], [])
        self.assertEqual(sync.unlink_target(self.vault, path)["status"], "unmapped")
        self.assertEqual(self.config(path), original)
        self.assertEqual(self.catalog(), ["checker", "manual", "new-check"])

    def test_conflicting_user_file_or_directory_is_neither_adopted_nor_deleted(self):
        target = self.host_a/"skills"
        target.mkdir(mode=0o700)
        marker = target/"user.md"
        marker.write_text("Fictional owner file.", encoding="utf-8")
        with self.assertRaises(sync.Conflict):
            sync.map_directory(self.vault, target)
        with self.assertRaises(sync.Conflict):
            sync.unlink_target(self.vault, target)
        self.assertEqual(marker.read_text(encoding="utf-8"), "Fictional owner file.")
        config = self.host_b/"skills.json"
        entry = sync.plan_skill_entry(self.vault)
        # A lexical spelling of the same source is still a user-owned conflict.
        config.write_text(json.dumps({"entries": [{**entry, "path": entry["path"]+os.sep}]}), encoding="utf-8")
        before = config.read_bytes()
        with self.assertRaises(sync.Conflict):
            sync.map_antigravity(self.vault, config)
        with self.assertRaises(sync.Conflict):
            sync.unlink_target(self.vault, config)
        self.assertEqual(config.read_bytes(), before)

    def test_changed_managed_config_and_replaced_link_fail_closed(self):
        path = self.host_a/"skills.json"
        self.add("manual")
        sync.map_antigravity(self.vault, path)
        config = self.config(path)
        config["owner-setting"] = "Fictional manually edited setting"
        path.write_text(json.dumps(config), encoding="utf-8")
        edited = path.read_bytes()
        with self.assertRaises(sync.Conflict):
            sync.map_antigravity(self.vault, path, verified_model="new-model")
        with self.assertRaises(sync.Conflict):
            sync.unlink_target(self.vault, path)
        self.assertEqual(path.read_bytes(), edited)
        target = self.host_b/"skills"
        sync.map_directory(self.vault, target)
        # Ordinary fixture replacement, never follow/delete its old target.
        if getattr(target.lstat(), "st_reparse_tag", 0) == 0xA0000003:
            target.rmdir()
        else:
            target.unlink()
        target.mkdir(mode=0o700)
        (target/"replacement.md").write_text("Fictional replacement", encoding="utf-8")
        with self.assertRaises(Invalid):
            sync.unlink_target(self.vault, target)
        self.assertEqual((target/"replacement.md").read_text(encoding="utf-8"), "Fictional replacement")
        self.assertTrue((self.global_root/"skills"/"manual"/"SKILL.md").is_file())

    def test_public_only_full_frontmatter_and_resource_validation_before_publication(self):
        before = sync.read_rule(self.vault)
        for content in ("api_key: fictional-example", "passport: fictional-example", "invalid\x00text"):
            with self.subTest(content_type=content.split(":")[0]):
                with self.assertRaises(Invalid):
                    sync.set_rule(self.vault, content)
                self.assertEqual(sync.read_rule(self.vault), before)
                with self.assertRaises(Invalid):
                    self.add("refused", resources={"references/note.md": content})
                self.assertFalse((self.global_root/"skills"/"refused").exists())
        for text in ("No header", "---\nname: wrong\ndescription: X\n---\nBody.",
                     "---\nname: invalid\ndescription: [bad]\n---\nBody."):
            with self.assertRaises(Invalid):
                sync.add_skill(self.vault, "invalid", text)
        for relative in ("../outside.md", "references/../outside.md", "references/CON.txt",
                         "scripts/a/b.py", "scripts/../run.py"):
            with self.assertRaises(Invalid):
                self.add("invalid", resources={relative: "Fictional"})
        self.assertEqual(self.catalog(), [])

    def test_inventory_conflict_never_recursively_removes_extra_files(self):
        self.add("manual", resources={"references/a.txt": "Fictional reference."})
        target = self.global_root/"skills"/"manual"
        extra = target/"references"/"owner-added.txt"
        extra.write_text("Fictional owner addition.", encoding="utf-8")
        with self.assertRaises(Invalid):
            sync.remove_skill(self.vault, "manual")
        self.assertTrue((target/"SKILL.md").is_file())
        self.assertEqual(extra.read_text(encoding="utf-8"), "Fictional owner addition.")
        extra.unlink()
        sync.remove_skill(self.vault, "manual")
        self.assertFalse(target.exists())

    def test_no_adoption_of_unmanaged_authority_or_overlapping_link_destination(self):
        another = self.lab/"another"
        another.mkdir(mode=0o700)
        (another/"guidance").mkdir(mode=0o700)
        user_file = another/"guidance"/"existing.md"
        user_file.write_text("Fictional existing owner guidance.", encoding="utf-8")
        with self.assertRaises((Invalid, OSError)):
            sync.init_guidance(another)
        self.assertEqual(user_file.read_text(encoding="utf-8"), "Fictional existing owner guidance.")
        with self.assertRaises(Invalid):
            sync.map_directory(self.vault, self.global_root/"another-map")
        with self.assertRaises(Invalid):
            sync.map_directory(self.vault, self.lab)
        with self.assertRaises(Invalid):
            sync.add_skill(self.vault, "../outside", skill("manual"))
        with self.assertRaises(Invalid):
            sync.read_rule(self.vault, "../outside")

    def test_uncontrolled_links_in_source_and_target_parent_are_refused(self):
        self.add("manual", resources={"references/a.txt": "Fictional original"})
        path = self.global_root/"skills"/"manual"/"references"/"a.txt"
        actual = self.lab/"other.txt"
        actual.write_text("Fictional original", encoding="utf-8")
        path.unlink()
        try:
            path.symlink_to(actual)
            alias = self.lab/"parent-alias"
            alias.symlink_to(self.host_a, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("synthetic symlink unavailable")
        adapter = sync.CanonicalGuidance(self.vault)
        self.assertIsNone(adapter.load("manual", None, "references/a.txt"))
        with self.assertRaises((Invalid, OSError)):
            sync.remove_skill(self.vault, "manual")
        with self.assertRaises((Invalid, OSError)):
            sync.map_directory(self.vault, self.host_b/"skills")
        with self.assertRaises((Invalid, OSError)):
            sync.map_directory(self.vault, alias/"skills")
        self.assertEqual(actual.read_text(encoding="utf-8"), "Fictional original")
        self.assertFalse((self.host_a/"skills").exists())

    def test_rule_reference_and_hard_link_refusal(self):
        sync.set_rule(self.vault, "# Fictional rule")
        target = self.global_root/"AGENTS.md"
        if re.fullmatch(r"(?:[A-Za-z]:)?/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+", target.as_posix()):
            self.assertEqual(sync.rule_reference(self.vault, host="claude"), "@"+target.as_posix())
            self.assertEqual(sync.rule_reference(self.vault), "@[MemoryStrata]("+target.as_posix()+")")
        else:
            with self.assertRaises(Invalid):
                sync.rule_reference(self.vault)
        other = self.host_a/"rule-copy"
        try:
            os.link(target, other)
        except (OSError, NotImplementedError):
            self.skipTest("synthetic hard link unavailable")
        with self.assertRaises(Invalid):
            sync.set_rule(self.vault, "# Different fictional rule")
        self.assertEqual(other.read_text(encoding="utf-8"), "# Fictional rule")

    def test_rule_include_ambiguous_path_rejected_but_explicit_directory_mapping_works(self):
        alternate = self.lab/"vault with space"
        alternate.mkdir(mode=0o700)
        sync.init_guidance(alternate)
        for host in ("antigravity", "claude"):
            with self.subTest(host=host), self.assertRaises(Invalid):
                sync.rule_reference(alternate, host=host)
        target = self.host_a/"rules"
        sync.map_directory(alternate, target, kind="rules")
        self.assertTrue(os.path.samefile(target/"AGENTS.md", alternate/"guidance"/"global"/"AGENTS.md"))
        sync.unlink_target(alternate, target)
        self.assertTrue((alternate/"guidance"/"global"/"AGENTS.md").is_file())

    def test_rule_include_only_unambiguous_path_segments(self):
        # The host syntax has no verified general-purpose path codec. Names
        # containing separators, URL/Markdown characters, or Unicode remain
        # valid filesystem paths, but not unquoted cross-host include text.
        names = ["hash#fragment", "percent%20", "ampersand&literal", "路径"]
        if os.name != "nt":
            names += ["back\\slash", "question?mark", "colon:name"]
        for i, name in enumerate(names):
            with self.subTest(name=name):
                alternate = self.lab/name
                alternate.mkdir(mode=0o700)
                sync.init_guidance(alternate)
                rule_path = alternate/"guidance"/"global"/"AGENTS.md"
                original = rule_path.read_bytes()
                for host in ("antigravity", "claude"):
                    with self.subTest(host=host), self.assertRaises(Invalid):
                        sync.rule_reference(alternate, host=host)
                target = self.host_b/f"rules-{i}"
                sync.map_directory(alternate, target, kind="rules")
                self.assertTrue(os.path.samefile(target/"AGENTS.md", rule_path))
                sync.unlink_target(alternate, target)
                self.assertFalse(target.exists())
                self.assertEqual(rule_path.read_bytes(), original)

    @unittest.skipIf(os.name == "nt", "POSIX owner mode test")
    def test_non_private_parent_mode_refused(self):
        outside = self.lab/"writable"
        outside.mkdir(mode=0o777)
        outside.chmod(0o777)
        with self.assertRaises(Invalid):
            sync.map_directory(self.vault, outside/"skills")
        self.assertFalse((outside/"skills").exists())

    @unittest.skipIf(os.name == "nt", "POSIX ancestor/sticky ownership test")
    def test_private_leaf_below_uncontrolled_ancestor_denied_sticky_ancestor_allowed(self):
        shared = self.lab/"shared"
        shared.mkdir(mode=0o777)
        shared.chmod(0o777)
        leaf = shared/"owner-child"
        leaf.mkdir(mode=0o700)
        config = leaf/"skills.json"
        initial = {"entries": [{"path": "fictional-user-entry"}], "setting": "fictional"}
        config.write_text(json.dumps(initial), encoding="utf-8")
        before = config.read_bytes()
        with self.assertRaises(Invalid):
            sync.map_directory(self.vault, leaf/"skills")
        with self.assertRaises(Invalid):
            sync.map_antigravity(self.vault, config)
        self.assertEqual(config.read_bytes(), before)
        self.assertFalse((leaf/"skills").exists())
        shared.chmod(0o1777)
        sync.map_directory(self.vault, leaf/"skills")
        sync.map_antigravity(self.vault, config)
        sync.unlink_target(self.vault, config)
        sync.unlink_target(self.vault, leaf/"skills")
        self.assertEqual(self.config(config), initial)
        self.assertFalse((leaf/"skills").exists())


if __name__ == "__main__":
    unittest.main()
