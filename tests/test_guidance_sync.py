"""Owner-controlled guidance synchronization; isolated fictional paths only."""
import json
import os
import re
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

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

    def registered_config_fixture(self, target, *, scope=None, original=None):
        # Previously registered ordinary JSON fixture for withdrawal, NOT a
        # receipt or a way to invoke a new mapping without confirmation.
        original = {"entries": []} if original is None else original
        entry = sync.plan_skill_entry(self.vault, scope=scope)
        data = sync._json_bytes({**original, "entries": [*original["entries"], entry]})
        target.write_bytes(data)
        record = {"kind": "antigravity", "target": str(target),
                  "parent": sync._identity(target.parent.stat(), parent=True),
                  "identity": sync._identity(target.stat()), "digest": sync.sha(data),
                  "managed": [{"scope": scope, "entry": entry}]}
        with sync._lock(self.root) as registry:
            records, prior = sync._records(registry)
            sync._save_records(registry, [*records, record], prior)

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

    def test_format_mismatch_refuses_edits_and_withdrawal_without_changing_sources(self):
        self.add("manual", scope="project-a")
        target = self.host_a/"skills.json"
        self.registered_config_fixture(target, scope="project-a")
        skill_root = self.project/"skills"/"manual"
        objects = (
            (self.root/"manifest.json", lambda: sync.init_guidance(self.vault)),
            (self.project/"manifest.json", lambda: sync.set_rule(self.vault, "# Replacement", scope="project-a")),
            (skill_root/"manifest.json", lambda: sync.remove_skill(self.vault, "manual", scope="project-a")),
            (self.root/"mappings.json", lambda: sync.unlink_target(self.vault, target)),
        )
        reader = sync.CanonicalGuidance(self.vault, scope="project-a")
        self.assertIsNotNone(reader.load("manual"))
        preserved = (self.project/"AGENTS.md", skill_root/"SKILL.md", target, *(path for path, _ in objects))
        for path, operation in objects:
            original = path.read_bytes()
            meta = self.config(path)
            self.assertEqual(meta["format"], "memorystrata.guidance")
            for tag in ("memorystrata.guidance/1", "unknown-guidance"):
                with self.subTest(file=path.relative_to(self.root), tag=tag):
                    path.write_text(json.dumps({**meta, "format": tag}), encoding="utf-8")
                    before = [item.read_bytes() for item in preserved]
                    with self.assertRaisesRegex(Invalid, "unsupported guidance format"):
                        operation()
                    if path == skill_root/"manifest.json":
                        self.assertEqual(reader.summaries(), [])
                        self.assertIsNone(reader.load("manual"))
                    self.assertEqual([item.read_bytes() for item in preserved], before)
            path.write_bytes(original)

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

    def test_static_mapping_closure_pins_scope_target_rules_and_resources(self):
        self.add("common", resources={"references/note.md": "Fictional note"})
        self.add("local-only", scope="project-a")
        one, two, project = self.host_a/"skills", self.host_b/"skills", self.host_b/"project-skills"
        rule = self.host_a/"rules"
        config = self.host_a/"skills.json"
        registry = self.root/"mappings.json"
        original = registry.read_bytes()
        hashes = set()
        for mode, kind, target, scope in (("directory", "skills", one, None),
                                             ("directory", "skills", two, None),
                                             ("directory", "skills", project, "project-a"),
                                             ("directory", "rules", rule, None),
                                             ("antigravity", "skills", config, None)):
            plan = sync.plan_static_mapping(self.vault, target, scope=scope, mode=mode, kind=kind)
            hashes.add(plan["expected_closure"])
            self.assertIn("AGENTS.md", plan["closure"]["files"])
            if scope is None:
                self.assertIn("skills/common/references/note.md", plan["closure"]["files"])
            kwargs = {"scope": scope}
            mapper = sync.map_antigravity if mode == "antigravity" else sync.map_directory
            if mode == "directory":
                kwargs["kind"] = kind
            for missing in (None, "0"*64):
                with self.subTest(target=target.name), self.assertRaisesRegex(Invalid, "missing or changed static closure"):
                    mapper(self.vault, target, expected_closure=missing, **kwargs)
            with self.assertRaises(sync.OwnerReceiptNotWired):
                mapper(self.vault, target, expected_closure=plan["expected_closure"], **kwargs)
            self.assertFalse(target.exists())
        self.assertEqual(len(hashes), 5)
        self.assertEqual(registry.read_bytes(), original)
        old = sync.plan_static_mapping(self.vault, rule, mode="directory", kind="rules")
        sync.set_rule(self.vault, "# New fictional rule")
        with self.assertRaisesRegex(Invalid, "missing or changed static closure"):
            sync.map_directory(self.vault, rule, kind="rules", expected_closure=old["expected_closure"])
        self.assertFalse(rule.exists())
        old = sync.plan_static_mapping(self.vault, one)
        self.assertEqual(sync.remove_skill(self.vault, "common")["status"], "removed")
        self.add("common", resources={"references/note.md": "Changed fictional note"})
        self.assertNotEqual(sync.plan_static_mapping(self.vault, one)["expected_closure"],
                            old["expected_closure"])
        with self.assertRaisesRegex(Invalid, "missing or changed static closure"):
            sync.map_directory(self.vault, one, expected_closure=old["expected_closure"])

    def test_antigravity_explicit_filtering_is_preview_only(self):
        path = self.host_a/"skills.json"
        original = {"entries": [{"path": "fixture-user-skills", "exclude": ["manual-user"]}],
                    "enabled": True}
        path.write_text(json.dumps(original), encoding="utf-8")
        before = path.read_bytes()
        self.add("checker", kind="capability", models=["verified-model"])
        self.add("manual", kind="procedure", models=["verified-model"])
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model=None)["exclude"], [])
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model="unknown-version")["exclude"], [])
        self.assertEqual(sync.plan_skill_entry(self.vault, verified_model="verified-model")["exclude"], ["checker"])
        for mode, kind, target in (("antigravity", "skills", path),
                                   ("directory", "rules", self.host_b/"rules"),
                                   ("directory", "skills", self.host_b/"skills")):
            with self.assertRaisesRegex(Invalid, "non-procedure"):
                sync.plan_static_mapping(self.vault, target, mode=mode, kind=kind)
        with self.assertRaisesRegex(Invalid, "non-procedure"):
            sync.map_antigravity(self.vault, path, verified_model="verified-model", expected_closure="0"*64)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.catalog(), ["checker", "manual"])

    def test_existing_static_scopes_freeze_all_effective_changes_until_exact_unlink(self):
        path = self.host_a/"skills.json"
        self.add("manual", scope="project-a")
        original = {"entries": [{"path": "fixture-user-skills"}]}
        self.registered_config_fixture(path, scope="project-a", original=original)
        files = [self.project/"AGENTS.md", self.project/"skills"/"manual"/"SKILL.md",
                 self.root/"mappings.json", path]
        before = [file.read_bytes() for file in files]
        for operation in (lambda: self.add("new", scope="project-a"),
                          lambda: self.add("checker", scope="project-a", kind="capability"),
                          lambda: sync.remove_skill(self.vault, "manual", scope="project-a"),
                          lambda: sync.set_rule(self.vault, "# New rule", scope="project-a")):
            with self.assertRaises(sync.Conflict):
                operation()
        self.assertEqual([file.read_bytes() for file in files], before)
        self.assertEqual(self.add("manual", scope="project-a")["status"], "unchanged")
        self.assertEqual(self.add("new", scope="project-b")["status"], "added")
        self.assertEqual(sync.unlink_target(self.vault, path)["status"], "unmapped")
        self.assertEqual(self.config(path), original)
        self.assertEqual(self.add("new", scope="project-a")["status"], "added")

    def test_recorded_rules_parent_also_freezes_source_scope_when_target_is_absent(self):
        # Simulate a missing previously registered target using only ordinary
        # metadata and no link creation, so a lost target cannot unfreeze a
        # still-recorded mapping by silently abandoning its registration.
        target = self.host_a/"rules"
        prior_identity = sync._identity(self.host_a.stat())
        record = {"kind": "rules-link", "target": str(target), "source": str(self.global_root),
                  "scope": None, "parent": sync._identity(self.host_a.stat(), parent=True),
                  "identity": prior_identity}
        with sync._lock(self.root) as registry:
            _, prior = sync._records(registry)
            sync._save_records(registry, [record], prior)
        before = (self.root/"mappings.json").read_bytes()
        with self.assertRaises(sync.Conflict):
            self.add("new")
        with self.assertRaises(sync.Conflict):
            sync.set_rule(self.vault, "# Changed rule")
        self.assertEqual((self.root/"mappings.json").read_bytes(), before)
        self.assertFalse(target.exists())
        self.assertEqual(self.catalog(), [])

    def test_static_closure_rejects_unmanaged_resources_and_scripts(self):
        self.add("manual", resources={"references/note.md": "Fictional note"})
        extra = self.global_root/"skills"/"manual"/"references"/"extra.md"
        extra.write_text("Unregistered fictional resource.", encoding="utf-8")
        with self.assertRaises(Invalid):
            sync.plan_static_mapping(self.vault, self.host_a/"skills")
        extra.unlink()
        self.add("scripted", resources={"scripts/example.txt": "Fictional nonexecuted example."})
        with self.assertRaisesRegex(Invalid, "script activation"):
            sync.plan_static_mapping(self.vault, self.host_a/"skills")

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

    def test_changed_managed_config_fails_closed(self):
        path = self.host_a/"skills.json"
        self.add("manual")
        self.registered_config_fixture(path)
        config = self.config(path)
        config["owner-setting"] = "Fictional manually edited setting"
        path.write_text(json.dumps(config), encoding="utf-8")
        edited = path.read_bytes()
        with self.assertRaises(sync.Conflict):
            sync.map_antigravity(self.vault, path, verified_model="new-model")
        with self.assertRaises(sync.Conflict):
            sync.unlink_target(self.vault, path)
        self.assertEqual(path.read_bytes(), edited)
        # No new physical link is created while the owner receipt is unwired.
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

    def test_rule_include_ambiguous_path_rejected_but_directory_can_be_previewed(self):
        alternate = self.lab/"vault with space"
        alternate.mkdir(mode=0o700)
        sync.init_guidance(alternate)
        for host in ("antigravity", "claude"):
            with self.subTest(host=host), self.assertRaises(Invalid):
                sync.rule_reference(alternate, host=host)
        target = self.host_a/"rules"
        preview = sync.plan_static_mapping(alternate, target, kind="rules")
        with self.assertRaises(sync.OwnerReceiptNotWired):
            sync.map_directory(alternate, target, kind="rules", expected_closure=preview["expected_closure"])
        self.assertFalse(target.exists())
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
                preview = sync.plan_static_mapping(alternate, target, kind="rules")
                with self.assertRaises(sync.OwnerReceiptNotWired):
                    sync.map_directory(alternate, target, kind="rules", expected_closure=preview["expected_closure"])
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
        for mode, target, mapper in (("directory", leaf/"skills", sync.map_directory),
                                      ("antigravity", config, sync.map_antigravity)):
            preview = sync.plan_static_mapping(self.vault, target, mode=mode)
            with self.assertRaises(sync.OwnerReceiptNotWired):
                mapper(self.vault, target, expected_closure=preview["expected_closure"])
        self.assertEqual(self.config(config), initial)
        self.assertFalse((leaf/"skills").exists())


class WindowsOwnerContract(unittest.TestCase):
    """Synthetic API return contract only; never query a real token or file."""

    def evaluate(self, *, object_owner=101, elevated=0, security_status=0,
                 elevation_ok=True, elevation_size=None, failed_kind=None,
                 null_sid_kind=None, size_error_kind=None, returned_size_kind=None,
                 sizing_failure_kind=None, expected_error=None, expected_kinds=(1, 1), borrowed=False):
        import ctypes
        from ctypes.wintypes import DWORD

        # These integers are opaque test symbols, not real SID addresses.
        user, default = 101, 202
        path = "fictional-owner-path"
        kernel, adv = Mock(), Mock()
        kernel.GetCurrentProcess.return_value = 11
        kernel.CreateFileW.return_value = 22

        def open_token(process, access, output):
            self.assertEqual((process, access), (11, 0x0008))
            output._obj.value = 33
            return 1

        adv.OpenProcessToken.side_effect = open_token
        kinds = []

        def token_info(token, kind, buffer, size, returned):
            self.assertEqual(token.value, 33)
            kinds.append(kind)
            if kind == 20:
                self.assertEqual(size, ctypes.sizeof(DWORD))
                buffer._obj.value = elevated
                returned._obj.value = size if elevation_size is None else elevation_size
                return int(elevation_ok)
            self.assertIn(kind, (1, 4))
            if buffer is None:
                self.assertEqual(size, 0)
                returned._obj.value = 65537 if size_error_kind == kind else 64
                return 0  # Expected ERROR_INSUFFICIENT_BUFFER sizing call.
            self.assertEqual(size, 64)
            if failed_kind == kind:
                return 0
            ctypes.c_void_p.from_buffer(buffer).value = (
                0 if null_sid_kind == kind else user if kind == 1 else default)
            returned._obj.value = 65 if returned_size_kind == kind else 64
            return 1

        adv.GetTokenInformation.side_effect = token_info

        def security(handle, object_type, flags, owner, group, dacl, sacl, descriptor):
            self.assertEqual((handle, object_type, flags), (22, 1, 1))
            self.assertEqual((group, dacl, sacl), (None, None, None))
            owner._obj.value = object_owner
            descriptor._obj.value = 44
            return security_status

        adv.GetSecurityInfo.side_effect = security
        adv.EqualSid.side_effect = lambda a, b: int(a.value == b.value)

        def dll(name, *, use_last_error):
            self.assertTrue(use_last_error)
            return {"kernel32": kernel, "advapi32": adv}[name]

        with patch.object(ctypes, "WinDLL", create=True, side_effect=dll), patch.object(
                          ctypes, "get_last_error", create=True,
                          side_effect=lambda: 5 if sizing_failure_kind == kinds[-1] else 122):
            if expected_error is None:
                self.assertIsNone(sync._windows_owner(path, 22 if borrowed else None))
            else:
                with self.assertRaises(Invalid) as error:
                    sync._windows_owner(path, 22 if borrowed else None)
                self.assertEqual(str(error.exception), expected_error)
                self.assertNotIn(path, str(error.exception))
                for symbol in (user, default, object_owner):
                    self.assertNotIn(str(symbol), str(error.exception))
        self.assertEqual(tuple(kinds), expected_kinds)
        self.assertEqual([call.args[0].value if isinstance(call.args[0], ctypes.c_void_p)
                          else call.args[0] for call in kernel.CloseHandle.call_args_list],
                         [33] if borrowed else [33, 22])
        if adv.GetSecurityInfo.called:
            kernel.LocalFree.assert_called_once()
        else:
            kernel.LocalFree.assert_not_called()
        if borrowed:
            kernel.CreateFileW.assert_not_called()
        else:
            kernel.CreateFileW.assert_called_once_with(path, 0x20000, 3, None, 3, 0x02200000, None)

    def test_current_token_user_is_accepted_without_elevation_dependency(self):
        self.evaluate(elevation_ok=False)
        self.evaluate(elevation_ok=False, borrowed=True)

    def test_elevated_current_default_owner_is_accepted(self):
        self.evaluate(object_owner=202, elevated=1, expected_kinds=(1, 1, 20, 4, 4))

    def test_non_elevated_default_owner_is_refused(self):
        self.evaluate(object_owner=202, expected_error="guidance is not owned by current user",
                      expected_kinds=(1, 1, 20))

    def test_unrelated_owner_is_refused(self):
        self.evaluate(object_owner=303, elevated=1,
                      expected_error="guidance is not owned by current user or elevated default owner",
                      expected_kinds=(1, 1, 20, 4, 4))

    def test_object_owner_query_failure_or_missing_owner_is_refused(self):
        self.evaluate(security_status=5, expected_error="cannot query guidance owner (Windows error 5)")
        self.evaluate(object_owner=0, expected_error="guidance owner is missing")

    def test_elevation_query_failure_or_wrong_size_is_refused(self):
        for options in ({"elevation_ok": False}, {"elevation_size": 0}):
            with self.subTest(options=options):
                self.evaluate(object_owner=202, elevated=1, **options,
                              expected_error="cannot verify local token elevation",
                              expected_kinds=(1, 1, 20))

    def test_default_owner_query_failure_missing_sid_or_bad_size_is_refused(self):
        for options, kinds, error in (
                ({"failed_kind": 4}, (1, 1, 20, 4, 4), "cannot verify local token owner"),
                ({"null_sid_kind": 4}, (1, 1, 20, 4, 4), "local token owner is missing"),
                ({"size_error_kind": 4}, (1, 1, 20, 4), "cannot verify local token owner"),
                ({"sizing_failure_kind": 4}, (1, 1, 20, 4), "cannot verify local token owner"),
                ({"returned_size_kind": 4}, (1, 1, 20, 4, 4), "cannot verify local token owner")):
            with self.subTest(options=options):
                self.evaluate(object_owner=202, elevated=1, **options,
                              expected_error=error, expected_kinds=kinds)

    def test_original_token_user_query_failure_missing_sid_or_bad_size_is_refused(self):
        for options, kinds, error in (
                ({"failed_kind": 1}, (1, 1), "cannot verify local token owner"),
                ({"null_sid_kind": 1}, (1, 1), "local token owner is missing"),
                ({"size_error_kind": 1}, (1,), "cannot verify local token owner"),
                ({"sizing_failure_kind": 1}, (1,), "cannot verify local token owner"),
                ({"returned_size_kind": 1}, (1, 1), "cannot verify local token owner")):
            with self.subTest(options=options):
                self.evaluate(**options, expected_error=error, expected_kinds=kinds)


if __name__ == "__main__":
    unittest.main()
