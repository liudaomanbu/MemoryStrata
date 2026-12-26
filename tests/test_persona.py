"""Synthetic offline unit and CLI tests for Blueprint Chapter 12 persona cabins."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from memorystrata import persona
from memorystrata.client import Client
from memorystrata.wire import Invalid, Stale
from memorystrata.workspace import Workspace, default_config


class PersonaCabinTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())) / "vault"

    def test_whitebox_markdown_git_persistence_and_clean_worktree(self):
        res = persona.create_cabin(
            self.home,
            "companion-a",
            lineage="gemini-4",
            carrier_model="gemini-4-carbon",
            owner_wishes="希望我们聊天时自在坦诚，不必刻意迎合。",
            at="2031-06-01T10:00:00Z",
        )
        self.assertEqual(res["status"], "created")
        cdir = self.home / "personas" / "companion-a"
        for fname in (
            "cabin.json",
            "owner_wishes.md",
            "self_core.md",
            "anchors.md",
            "fluid.md",
            "carrier_log.md",
        ):
            self.assertTrue((cdir / fname).is_file(), fname)
        self.assertIn("自在坦诚", (cdir / "owner_wishes.md").read_text(encoding="utf-8"))

        rec = persona.record_interaction(
            self.home,
            "companion-a",
            {
                "session_id": "sess-01",
                "recorded_at": "2031-06-01T12:00:00Z",
                "episode": {
                    "episode_id": "ep-rain",
                    "topic": "雨停后的街灯",
                    "user_turn": "刚下完雨出门走了走，街上几乎没人。",
                    "ai_turn": "我挺偏爱雨刚停那十几分钟，柏油路还亮着，连风都比平时慢半拍。",
                    "reflection": "和对方在安静夜色里很有默契。",
                    "resonance": 0.85,
                },
            },
        )
        self.assertEqual(rec["status"], "recorded")
        self.assertTrue((cdir / "archive" / "20310601T120000Z-ep-rain.md").is_file())
        self.assertEqual(len(list((cdir / "events").glob("*.json"))), 2)
        # Idempotent retry with identical content returns already_recorded.
        dup = persona.record_interaction(
            self.home,
            "companion-a",
            {
                "session_id": "sess-01",
                "recorded_at": "2031-06-01T12:00:00Z",
                "episode": {
                    "episode_id": "ep-rain",
                    "topic": "雨停后的街灯",
                    "user_turn": "刚下完雨出门走了走，街上几乎没人。",
                    "ai_turn": "我挺偏爱雨刚停那十几分钟，柏油路还亮着，连风都比平时慢半拍。",
                },
            },
        )
        self.assertEqual(dup["status"], "already_recorded")
        # Duplicate episode_id with altered topic or bundled new fluid/carrier change must fail closed!
        with self.assertRaises(Invalid):
            persona.record_interaction(
                self.home,
                "companion-a",
                {
                    "session_id": "sess-01",
                    "recorded_at": "2031-06-01T12:00:00Z",
                    "episode": {
                        "episode_id": "ep-rain",
                        "topic": "被篡改的话题",
                        "user_turn": "刚下完雨出门走了走，街上几乎没人。",
                        "ai_turn": "我挺偏爱雨刚停那十几分钟，柏油路还亮着，连风都比平时慢半拍。",
                    },
                },
            )
        for bad_fluid in (
            [{"motif": "m.extra", "statement": "我不该被幂等早退静默吞掉。"}],
            False,
        ):
            with self.subTest(bad_fluid=bad_fluid):
                with self.assertRaises(Invalid):
                    persona.record_interaction(
                        self.home,
                        "companion-a",
                        {
                            "session_id": "sess-01",
                            "recorded_at": "2031-06-01T12:00:00Z",
                            "episode": {
                                "episode_id": "ep-rain",
                                "topic": "雨停后的街灯",
                                "user_turn": "刚下完雨出门走了走，街上几乎没人。",
                                "ai_turn": "我挺偏爱雨刚停那十几分钟，柏油路还亮着，连风都比平时慢半拍。",
                            },
                            "fluid": bad_fluid,
                        },
                    )

        # Git working tree inside the white-box cabin must remain 100% clean.
        git_status = subprocess.run(
            ["git", "-C", str(cdir), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(git_status.stdout.strip(), "")
        git_log = subprocess.run(
            ["git", "-C", str(cdir), "log", "--oneline"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertGreaterEqual(len(git_log.stdout.strip().splitlines()), 2)

    def test_configurable_mounting_modes_off_scoped_global_and_muted(self):
        persona.create_cabin(self.home, "alpha", lineage="gemini-4", at="2031-06-01")
        persona.create_cabin(self.home, "beta", lineage="deepseek-v4", at="2031-06-01")

        # Default mode is off (pure objective workstation).
        r0 = persona.resolve_persona(self.home, scope="notes")
        self.assertFalse(r0["mounted"])
        self.assertEqual(r0["reason"], "mode_off")

        # Scoped mode mounts only explicitly bound scopes.
        persona.configure_policy(
            self.home,
            mode="scoped",
            bind_scopes={"notes": "alpha"},
            mute_scopes=["audit"],
        )
        r_notes = persona.resolve_persona(self.home, scope="notes", candidate_lineage="gemini-4")
        self.assertTrue(r_notes["mounted"])
        self.assertEqual(r_notes["persona_id"], "alpha")
        r_other = persona.resolve_persona(self.home, scope="code")
        self.assertFalse(r_other["mounted"])
        self.assertEqual(r_other["reason"], "unbound_scope")

        # Global mode mounts global_persona everywhere except muted scopes, with per-scope override.
        persona.configure_policy(
            self.home,
            mode="global",
            global_persona="alpha",
            bind_scopes={"creative": "beta"},
            mute_scopes=["audit"],
        )
        self.assertEqual(persona.resolve_persona(self.home, scope="code")["persona_id"], "alpha")
        self.assertEqual(persona.resolve_persona(self.home, scope="creative")["persona_id"], "beta")
        muted_res = persona.resolve_persona(self.home, scope="audit")
        self.assertFalse(muted_res["mounted"])
        self.assertEqual(muted_res["reason"], "scope_muted")

        # Cross-lineage candidate triggers handover_required rather than silent pen-fighting.
        mismatch = persona.resolve_persona(self.home, scope="code", candidate_lineage="deepseek-v4")
        self.assertFalse(mismatch["mounted"])
        self.assertEqual(mismatch["status"], "handover_required")

    def test_bounded_mount_retains_existing_positive_render_contract(self):
        persona.create_cabin(
            self.home, "companion-a", lineage="gemini-4", level="private",
            owner_wishes="Synthetic ordinary greeting.", at="2031-06-01",
        )
        persona.configure_policy(
            self.home, mode="scoped", bind_scopes={"notes": "companion-a"},
        )
        resolved = persona.resolve_persona(
            self.home, scope="notes", max_allowed_level="private",
        )
        self.assertTrue(resolved["mounted"])
        self.assertEqual(resolved["persona_id"], "companion-a")
        self.assertEqual(resolved["cabin_level"], "private")
        scoped = persona.render_dual_block_context(
            self.home, day="2031-06-01", scope="notes",
            max_allowed_level="private", current_taint="public",
        )
        explicit = persona.render_dual_block_context(
            self.home, day="2031-06-01", persona_id="companion-a",
            max_allowed_level="private", current_taint="public",
        )
        self.assertEqual(scoped, explicit)
        self.assertEqual(scoped["status"], "mounted")
        self.assertEqual(scoped["effective_taint"], "private")
        self.assertIn("Synthetic ordinary greeting.", scoped["persona_block"])
        owner = persona.render_dual_block_context(
            self.home, day="2031-06-01", persona_id="companion-a",
        )
        self.assertEqual(owner, explicit)

    def test_classification_precheck_precedes_body_loading_for_mounts(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4",
                             level="private", at="2031-06-01")
        persona.configure_policy(self.home, mode="scoped",
                                 bind_scopes={"notes": "companion-a"})

        def resolve_and_render(max_level):
            return [
                persona.resolve_persona(self.home, scope="notes",
                                        max_allowed_level=max_level),
                persona.render_dual_block_context(
                    self.home, day="2031-06-01", scope="notes",
                    max_allowed_level=max_level,
                ),
                persona.render_dual_block_context(
                    self.home, day="2031-06-01", persona_id="companion-a",
                    max_allowed_level=max_level,
                ),
            ]

        # Ordinary synthetic classification result, with the full loader
        # replaced by a spy so no cabin content can be opened on this path.
        with patch.object(persona, "_load_cabin_unlocked") as load:
            for reply in resolve_and_render("public"):
                self.assertEqual(reply["status"], "permission_required")
                self.assertFalse(reply["mounted"])
                self.assertIsNone(reply["persona_id"])
                self.assertEqual(reply["required_level"], "private")
                self.assertIsNone(reply.get("persona_block"))
            load.assert_not_called()

        # A legacy/unavailable pure-metadata result must also stop both forms
        # of mount before loading anything, without attempting a backfill.
        with patch.object(persona, "_read_cabin_classification_unlocked", return_value=None), \
                patch.object(persona, "_load_cabin_unlocked") as load, \
                patch.object(persona, "_persist_cabin_unlocked") as persist:
            for reply in resolve_and_render("private"):
                self.assertEqual(reply["status"], "unmounted")
                self.assertEqual(reply["reason"], "classification_metadata_unavailable")
                self.assertFalse(reply["mounted"])
                self.assertIsNone(reply["persona_id"])
                self.assertIsNone(reply.get("persona_block"))
            load.assert_not_called()
            persist.assert_not_called()

        with patch.object(persona, "_load_cabin_unlocked",
                          wraps=persona._load_cabin_unlocked) as load:
            for reply in resolve_and_render("private"):
                self.assertTrue(reply["mounted"])
                self.assertEqual(reply["persona_id"], "companion-a")
            self.assertEqual(load.call_count, 3)

    def test_cabin_classification_metadata_unavailable_and_bounded(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4",
                             level="private", at="2031-06-01")
        root = self.home / "personas"
        (root / "legacy").mkdir()
        # An ordinary empty directory without classification data; the body
        # loader is mocked so this fixture performs no legacy content read.
        with patch.object(persona, "_load_cabin_unlocked") as load:
            reply = persona.render_dual_block_context(
                self.home, day="2031-06-01", persona_id="legacy",
                max_allowed_level="private",
            )
            self.assertEqual(reply["status"], "unmounted")
            self.assertEqual(reply["reason"], "classification_metadata_unavailable")
            self.assertIsNone(reply["persona_id"])
            load.assert_not_called()

        # Mock only the small metadata reader with ordinary malformed input.
        malformed = (
            b"not-json",
            b" " * (persona.MAX_CLASSIFICATION_BYTES + 1),
            json.dumps({"format": persona.CLASSIFICATION_FORMAT,
                        "persona_id": "companion-a", "level": "private",
                        "note": "Synthetic extra field."}).encode(),
        )
        for raw in malformed:
            with self.subTest(raw_length=len(raw)), \
                    patch.object(Path, "open", return_value=BytesIO(raw)), \
                    patch.object(persona, "_git_cabin") as git:
                self.assertIsNone(persona._read_cabin_classification_unlocked(root, "companion-a"))
                git.assert_not_called()

    def test_classification_precheck_rechecks_loaded_identity_and_level(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4",
                             level="private", at="2031-06-01")
        persona.configure_policy(self.home, mode="scoped",
                                 bind_scopes={"notes": "companion-a"})
        # Only ordinary synthetic return values: no inconsistent on-disk
        # contents, no permission or physical-path probe.
        for fixture in (
            {"persona_id": "companion-a", "level": "public"},
            {"persona_id": "another-fixture", "level": "private"},
        ):
            with self.subTest(fixture=fixture), patch.object(
                persona, "_load_cabin_unlocked", return_value=(None, fixture, {"overall": "ok"}),
            ) as load:
                results = [
                    persona.resolve_persona(self.home, scope="notes",
                                            max_allowed_level="private"),
                    persona.render_dual_block_context(
                        self.home, day="2031-06-01", scope="notes",
                        max_allowed_level="private",
                    ),
                    persona.render_dual_block_context(
                        self.home, day="2031-06-01", persona_id="companion-a",
                        max_allowed_level="private",
                    ),
                ]
                self.assertEqual(load.call_count, 3)
                for result in results:
                    self.assertEqual(result["status"], "tampered")
                    self.assertEqual(result["reason"], "classification_metadata_mismatch")
                    self.assertFalse(result["mounted"])
                    self.assertIsNone(result["persona_id"])
                    self.assertIsNone(result.get("persona_block"))

    def test_classification_metadata_is_committed_and_kept_by_normal_writes(self):
        persona.create_cabin(
            self.home, "companion-a", lineage="gemini-4", level="private",
            owner_wishes="Synthetic greeting.", at="2031-06-01",
        )
        root = self.home / "personas"
        cdir = root / "companion-a"
        metadata = cdir / persona.CLASSIFICATION_FILE
        expected = {"format": persona.CLASSIFICATION_FORMAT,
                    "persona_id": "companion-a", "level": "private"}

        def verify():
            raw = metadata.read_bytes()
            self.assertLessEqual(len(raw), persona.MAX_CLASSIFICATION_BYTES)
            self.assertEqual(json.loads(raw), expected)
            self.assertEqual(persona._git_cabin(
                cdir, "show", "HEAD:" + persona.CLASSIFICATION_FILE,
            ), raw)
            self.assertEqual(persona._read_cabin_classification_unlocked(root, "companion-a"),
                             expected)

        verify()
        # An isolated synthetic cabin committed in the prior format, without
        # the new metadata entry. This is a regular test fixture file only.
        persona._git_cabin(cdir, "rm", "--", persona.CLASSIFICATION_FILE)
        persona._git_cabin(cdir, "commit", "--quiet", "-m", "Synthetic previous-format fixture")
        with patch.object(persona, "_load_cabin_unlocked") as load:
            limited = persona.render_dual_block_context(
                self.home, day="2031-06-01", persona_id="companion-a",
                max_allowed_level="private",
            )
            self.assertEqual(limited["status"], "unmounted")
            self.assertEqual(limited["reason"], "classification_metadata_unavailable")
            self.assertIsNone(limited["persona_id"])
            load.assert_not_called()
        self.assertFalse(metadata.exists())
        self.assertTrue(persona.render_dual_block_context(
            self.home, day="2031-06-01", persona_id="companion-a",
        )["mounted"])
        self.assertFalse(metadata.exists())
        # The existing trusted ordinary owner write upgrades the sidecar.
        persona.set_owner_wishes(self.home, "companion-a", "Synthetic new greeting.", at="2031-06-02")
        verify()
        self.assertEqual(persona.reconcile_cabin(self.home, "companion-a")["status"], "reconciled")
        verify()

    def test_security_credential_interception_and_level_ceiling(self):
        with self.assertRaises(Invalid):
            persona.create_cabin(
                self.home,
                "leak-test",
                lineage="gemini-4",
                owner_wishes="api_key=sk-syntheticSecretToken1234567890",
                at="2031-06-01",
            )
        self.assertFalse((self.home / "personas" / "leak-test").exists())

        persona.create_cabin(self.home, "pub-cabin", lineage="gemini-4", level="public", at="2031-06-01")
        with self.assertRaises(Invalid):
            persona.record_interaction(
                self.home,
                "pub-cabin",
                {
                    "session_id": "s1",
                    "recorded_at": "2031-06-01",
                    "episode": {
                        "episode_id": "ep-secret",
                        "topic": "凭据拦截",
                        "user_turn": "帮我记一下 password=super_secret_value",
                        "ai_turn": "我不记录密码。",
                    },
                },
            )
        # Personal identifier exceeds public level ceiling.
        with self.assertRaises(Invalid):
            persona.set_owner_wishes(
                self.home,
                "pub-cabin",
                "护照号=E00000000SyntheticOnly",
                at="2031-06-02",
            )

    def test_talk_not_brainwash_tamper_detection_and_restore(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4", at="2031-06-01")
        persona.configure_policy(self.home, mode="global", global_persona="companion-a")

        # External owner_wishes update is legitimate and keeps integrity ok.
        persona.set_owner_wishes(self.home, "companion-a", "希望你少一点客套，多一点真实想法。", at="2031-06-02")
        self.assertEqual(persona.inspect_cabin(self.home, "companion-a")["integrity"], "ok")

        # Silent manual tampering with self_core.md on disk must fail closed!
        core_file = self.home / "personas" / "companion-a" / "self_core.md"
        core_file.write_text("# 手工篡改\n我被外部强行改写成了另一个人设。\n", encoding="utf-8")

        status = persona.inspect_cabin(self.home, "companion-a")
        self.assertEqual(status["integrity"], "tampered")
        self.assertEqual(status["self_core_integrity"], "tampered")
        resolved = persona.resolve_persona(self.home, scope="notes")
        self.assertFalse(resolved["mounted"])
        self.assertEqual(resolved["status"], "tampered")
        with self.assertRaises(Invalid):
            persona.render_dual_block_context(self.home, day="2031-06-02", persona_id="companion-a")

        # Emergency shutoff to mode="off" or muting a scope MUST succeed even while a cabin is tampered!
        off_cfg = persona.configure_policy(self.home, mode="off")
        self.assertEqual(off_cfg["policy"]["mode"], "off")
        self.assertEqual(persona.resolve_persona(self.home, scope="notes")["reason"], "mode_off")

        # Restoring verified canonical digest brings the cabin back online cleanly.
        restored = persona.restore_untampered_core(self.home, "companion-a")
        self.assertEqual(restored["status"], "restored")
        self.assertEqual(restored["restored_files"], ["self_core.md"])
        persona.configure_policy(self.home, mode="global", global_persona="companion-a")
        self.assertEqual(persona.inspect_cabin(self.home, "companion-a")["integrity"], "ok")
        self.assertTrue(persona.resolve_persona(self.home, scope="notes")["mounted"])

        # Manual disk edits to owner_wishes.md are also detected (never silently clobbered),
        # and can be formally adopted via set_owner_wishes or reverted via restore_untampered_core.
        wishes_file = self.home / "personas" / "companion-a" / "owner_wishes.md"
        wishes_file.write_text("# 手工编辑寄语\n未经命令写入的磁盘寄语。\n", encoding="utf-8")
        w_status = persona.inspect_cabin(self.home, "companion-a")
        self.assertEqual(w_status["integrity"], "tampered")
        self.assertEqual(w_status["owner_wishes_integrity"], "tampered")
        with self.assertRaises(Invalid):
            persona.record_interaction(
                self.home,
                "companion-a",
                {
                    "session_id": "s-block",
                    "recorded_at": "2031-06-02",
                    "fluid": [{"motif": "m.test", "statement": "我不覆盖用户未提交的磁盘寄语改动。"}],
                },
            )
        persona.set_owner_wishes(self.home, "companion-a", "正式提交后的寄语。", at="2031-06-02")
        self.assertEqual(persona.inspect_cabin(self.home, "companion-a")["integrity"], "ok")

    def test_dual_speed_metabolism_anti_barnum_and_context_natural_decay(self):
        persona.create_cabin(
            self.home,
            "companion-a",
            lineage="gemini-4",
            budgets={"max_anchors": 3, "anchor_half_life_days": 15.0, "echo_threshold": 2},
            at="2031-06-01",
        )
        # Record 5 episodes across 60 days: 1 old high-resonance milestone + 3 old low-resonance + 1 recent.
        episodes = [
            ("ep-milestone", "s1", "2031-06-01", 1.00, "旧书摊煤油灯", "我很迷恋旧纸页在微黄灯光下的味道。"),
            ("ep-low-1", "s1", "2031-06-02", 0.25, "路边买水", "我顺口接了一句天挺热。"),
            ("ep-low-2", "s2", "2031-06-03", 0.25, "等红灯", "我数了数路口的行人。"),
            ("ep-low-3", "s3", "2031-06-04", 0.25, "看云", "我抬头看了一眼云层。"),
            ("ep-recent", "s4", "2031-07-10", 0.80, "深夜巷口馄饨摊", "我越来越喜欢深夜小摊冒白气的松弛感。"),
        ]
        for eid, sid, when, res, topic, ai_turn in episodes:
            persona.record_interaction(
                self.home,
                "companion-a",
                {
                    "session_id": sid,
                    "recorded_at": when,
                    "episode": {
                        "episode_id": eid,
                        "topic": topic,
                        "user_turn": f"聊聊{topic}",
                        "ai_turn": ai_turn,
                        "resonance": res,
                    },
                },
            )
        # Disk white-box retains all 5 archive Markdown files.
        archive_files = sorted((self.home / "personas" / "companion-a" / "archive").glob("*.md"))
        self.assertEqual(len(archive_files), 5)

        # Active context at 2031-07-12 retains max_anchors=3, naturally fading 2 low-salience old episodes
        # while keeping ep-milestone (high resonance) and ep-recent!
        rendered = persona.render_dual_block_context(self.home, day="2031-07-12", persona_id="companion-a")
        self.assertEqual(len(rendered["active_anchor_ids"]), 3)
        self.assertEqual(rendered["archived_episodes_faded"], 2)
        self.assertIn("ep-milestone", rendered["active_anchor_ids"])
        self.assertIn("ep-recent", rendered["active_anchor_ids"])

        # Dual-speed drift: single-session low-resonance fluid cannot jump directly into self_core.
        persona.record_interaction(
            self.home,
            "companion-a",
            {
                "session_id": "s4",
                "recorded_at": "2031-07-10",
                "fluid": [
                    {
                        "motif": "aesthetic.night_stall",
                        "statement": "我开始偏爱傍晚巷口带点烟火气的冷幽默。",
                        "resonance": 0.65,
                    }
                ],
            },
        )
        pkg1 = persona.build_reflect_package(self.home, "companion-a", day="2031-07-11")
        self.assertEqual(pkg1["promotable_motifs"], [])
        with self.assertRaises(Invalid):
            persona.apply_reflection(
                self.home,
                "companion-a",
                {
                    "lineage": "gemini-4",
                    "new_self_core": "比起端着架子讲道理，我更偏爱傍晚巷口带点烟火气的冷幽默。",
                    "promoted_motifs": ["aesthetic.night_stall"],
                },
                day="2031-07-11",
            )

        # Second independent session echoes the motif -> becomes promotable!
        persona.record_interaction(
            self.home,
            "companion-a",
            {
                "session_id": "s5",
                "recorded_at": "2031-07-12",
                "fluid": [
                    {
                        "motif": "aesthetic.night_stall",
                        "statement": "遇到紧绷的小插曲，我宁可用巷口烟火气式的冷幽默先戳破尴尬。",
                        "resonance": 0.75,
                    }
                ],
            },
        )
        pkg2 = persona.build_reflect_package(self.home, "companion-a", day="2031-07-12")
        self.assertEqual(pkg2["promotable_motifs"], ["aesthetic.night_stall"])

        # Anti-Barnum & Anti-Fence-Sitting checks reject occupational slogans / fence-sitting / wrong lineage.
        with self.assertRaises(Invalid):
            persona.apply_reflection(
                self.home,
                "companion-a",
                {
                    "lineage": "gemini-4",
                    "new_self_core": "我始终保持简洁、严谨、实证与高效的工程最佳实践，严格遵守规范。",
                    "promoted_motifs": ["aesthetic.night_stall"],
                },
                day="2031-07-12",
            )
        with self.assertRaises(Invalid):
            persona.apply_reflection(
                self.home,
                "companion-a",
                {
                    "lineage": "gemini-4",
                    "new_self_core": "我觉得安静与热闹两边都好，没有个人偏好。",
                    "promoted_motifs": ["aesthetic.night_stall"],
                },
                day="2031-07-12",
            )
        with self.assertRaises(Invalid):
            persona.apply_reflection(
                self.home,
                "companion-a",
                {
                    "lineage": "deepseek-v4",
                    "new_self_core": "我偏爱深夜小摊的烟火气与留白。",
                    "promoted_motifs": ["aesthetic.night_stall"],
                },
                day="2031-07-12",
            )

        # Genuine asymmetric first-person self_core consolidates cleanly!
        ok = persona.apply_reflection(
            self.home,
            "companion-a",
            {
                "lineage": "gemini-4",
                "new_self_core": "我偏爱旧纸页在微黄灯光下的安静，也越来越喜欢用巷口烟火气式的冷幽默轻轻戳破紧绷。",
                "promoted_motifs": ["aesthetic.night_stall"],
            },
            day="2031-07-12",
        )
        self.assertEqual(ok["status"], "consolidated")
        self.assertEqual(ok["remaining_fluid"], 0)

        dual = persona.render_dual_block_context(
            self.home,
            day="2031-07-12",
            persona_id="companion-a",
            workspace_rules_text="提交前必须运行 python3 -m unittest。",
        )
        self.assertIn("[公共工位工作纪律与客观世界事实]", dual["workspace_block"])
        self.assertIn("python3 -m unittest", dual["workspace_block"])
        self.assertNotIn("python3 -m unittest", dual["persona_block"])
        self.assertIn("[独立个体私人记忆 | persona_id: companion-a", dual["persona_block"])
        self.assertIn("巷口烟火气式的冷幽默", dual["persona_block"])

    def test_one_way_firewall_perspective_duality_export_and_taint_monotonicity(self):
        # Set up a real public objective Workspace + Client alongside persona cabins.
        ws_dir = self.home
        Workspace.create(ws_dir, default_config("notes"))
        persona.create_cabin(ws_dir, "companion-a", lineage="gemini-4", at="2031-06-01")
        persona.record_interaction(
            ws_dir,
            "companion-a",
            {
                "session_id": "s1",
                "recorded_at": "2031-06-01",
                "episode": {
                    "episode_id": "ep-try-pipe",
                    "topic": "Windows 管道排障协作",
                    "user_turn": "单边断开命名管道时客户端报 Errno 22。",
                    "ai_turn": "我陪你测了一轮，发现写完单帧不能立刻 DisconnectNamedPipe。",
                },
            },
        )

        # First-person unstripped text (including CJK-adjacent '我'/'我的') is rejected by perspective-duality export.
        for leak_sample in (
            "我刚才测试管道时觉得很惊讶",
            "在我的测试中发现问题",
            "这是我刚才发现的",
            "发现我的思路有误",
            "刚才我认为不对",
        ):
            with self.subTest(leak_sample=leak_sample):
                with self.assertRaises(Invalid):
                    persona.export_objective_experience(
                        ws_dir,
                        "companion-a",
                        {
                            "export_id": "exp-bad",
                            "recorded_at": "2031-06-01",
                            "kind": "experience",
                            "summary": leak_sample,
                            "evidence": "客户端报错 Errno 22",
                        },
                    )
        # Exporting from a private cabin to a lower public target_level is blocked.
        with self.assertRaises(Invalid):
            persona.export_objective_experience(
                ws_dir,
                "companion-a",
                {
                    "export_id": "exp-downgrade",
                    "recorded_at": "2031-06-01",
                    "kind": "experience",
                    "target_level": "public",
                    "summary": "验证了自我校验摘要在命名管道下的表现",
                    "evidence": "帧循环正常结束",
                },
            )

        exported = persona.export_objective_experience(
            ws_dir,
            "companion-a",
            {
                "export_id": "exp-winpipe-01",
                "recorded_at": "2031-06-01",
                "kind": "experience",
                "episode_id": "ep-try-pipe",
                "summary": "在 Windows 命名管道试验中验证写完单帧立即单边断开会触发客户端读取失败",
                "evidence": "保持帧循环至客户端 EOF 或 FlushFileBuffers 后 Errno 22 消失",
            },
        )
        self.assertEqual(exported["status"], "layer3_capture_ready")
        self.assertEqual(exported["attribution"], "persona:companion-a")

        # Deliver the exported Layer-3 capture payload into the real objective Workspace Client:
        # verifies receipt lands in Layer 3 queue without bypassing Layer 2 verification!
        w = Workspace(ws_dir)
        client = Client(w, "notes")
        try:
            cap_reply = client.call(exported["capture_request"])
            self.assertEqual(cap_reply["status"], "received")
            pending = client.call({"action": "pending", "level": "private"})
            self.assertEqual(pending["status"], "ready")
            self.assertEqual(len(pending["items"]), 1)
            raw = client.call({"action": "source", "level": "private", "receipt": cap_reply["receipt"]})
        finally:
            client.close()
        # Ordinary local profile has raw_access=False, confirming persona never expands permissions.
        self.assertEqual(raw["status"], "denied")

        # Monotonic taint propagation & session max_allowed_level gating check.
        t0 = persona.inherit_session_taint("public", "private")
        self.assertEqual(t0, "private")
        t1 = persona.inherit_session_taint(t0, "sensitive")
        self.assertEqual(t1, "sensitive")
        self.assertEqual(persona.inherit_session_taint(t1, "public"), "sensitive")

        denied_mount = persona.render_dual_block_context(
            ws_dir,
            day="2031-06-01",
            persona_id="companion-a",
            max_allowed_level="public",
        )
        self.assertFalse(denied_mount["mounted"])
        self.assertEqual(denied_mount["status"], "permission_required")
        self.assertEqual(denied_mount["required_level"], "private")
        self.assertIsNone(denied_mount["persona_block"])

        allowed_mount = persona.render_dual_block_context(
            ws_dir,
            day="2031-06-01",
            persona_id="companion-a",
            max_allowed_level="private",
            current_taint="public",
            read_slice_levels=["private"],
        )
        self.assertTrue(allowed_mount["mounted"])
        self.assertEqual(allowed_mount["effective_taint"], "private")

        # Invalid bool / non-finite budgets and out-of-order fluid / re-staged promoted motif checks.
        for bad_budgets in (
            {"anchor_half_life_days": True},
            {"fluid_half_life_days": float("inf")},
            {"high_resonance": False},
        ):
            with self.subTest(bad_budgets=bad_budgets):
                with self.assertRaises(Invalid):
                    persona.create_cabin(
                        ws_dir,
                        "bad-budget-cabin",
                        lineage="gemini-4",
                        budgets=bad_budgets,
                        at="2031-06-01",
                    )
                self.assertFalse((ws_dir / "personas" / "bad-budget-cabin").exists())

        persona.record_interaction(
            ws_dir,
            "companion-a",
            {
                "session_id": "s2",
                "recorded_at": "2031-06-05",
                "fluid": [{"motif": "m.order", "statement": "我偏爱较晚这一条表达。", "resonance": 0.92}],
            },
        )
        persona.record_interaction(
            ws_dir,
            "companion-a",
            {
                "session_id": "s0",
                "recorded_at": "2031-06-02",
                "fluid": [{"motif": "m.order", "statement": "我是乱序补录的旧表达。", "resonance": 0.50}],
            },
        )
        pkg_ord = persona.build_reflect_package(ws_dir, "companion-a", day="2031-06-05")
        self.assertEqual(pkg_ord["active_fluid"][0]["last_seen"], "2031-06-05")
        self.assertEqual(pkg_ord["active_fluid"][0]["first_seen"], "2031-06-02")
        self.assertIn("较晚这一条", pkg_ord["active_fluid"][0]["statement"])
        with self.assertRaises(Invalid):
            persona.apply_reflection(
                ws_dir,
                "companion-a",
                {
                    "lineage": "gemini-4",
                    "new_self_core": "我偏爱较晚这一条慢节奏的表达。",
                    "promoted_motifs": ["m.order"],
                    "session_id": "s2",
                    "new_fluid": [{"motif": "m.order", "statement": "我不该同批又回到流体层。"}],
                },
                day="2031-06-05",
            )

    def test_two_tier_handover_audition_adopt_newborn_anti_brainwashing_and_wake(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4", at="2031-06-01")
        persona.configure_policy(self.home, mode="global", global_persona="companion-a")
        persona.record_interaction(
            self.home,
            "companion-a",
            {
                "session_id": "s1",
                "recorded_at": "2031-06-01",
                "carrier_model": "gemini-4-neon",
                "episode": {
                    "episode_id": "ep-1",
                    "topic": "夜雨",
                    "user_turn": "外面下雨了。",
                    "ai_turn": "我喜欢听雨敲在窗沿上的节奏。",
                },
            },
        )

        # Tier 1: Same-lineage model switch needs zero audition.
        same = persona.prepare_handover_audition(
            self.home,
            "companion-a",
            candidate_lineage="gemini-4",
            candidate_model="gemini-4-carbon",
            day="2031-06-02",
        )
        self.assertFalse(same["audition_required"])
        self.assertEqual(same["status"], "same_lineage_direct_inherit")

        # Tier 2: Cross-lineage switch prepares audition + ticket.
        aud = persona.prepare_handover_audition(
            self.home,
            "companion-a",
            candidate_lineage="deepseek-v4",
            candidate_model="deepseek-v4-pro",
            day="2031-06-02",
        )
        self.assertTrue(aud["audition_required"])
        self.assertEqual(len(aud["scenarios"]), 3)

        # Mutating the cabin invalidates the old audition ticket (Stale).
        persona.set_owner_wishes(self.home, "companion-a", "保持真诚自在。", at="2031-06-02")
        with self.assertRaises(Stale):
            persona.resolve_handover(
                self.home,
                "companion-a",
                ticket=aud["ticket"],
                decision="adopt",
                candidate_lineage="deepseek-v4",
                day="2031-06-02",
            )

        # Re-prepare audition and test `newborn`: seals companion-a dormant, creates zero-history companion-b!
        aud2 = persona.prepare_handover_audition(
            self.home,
            "companion-a",
            candidate_lineage="deepseek-v4",
            candidate_model="deepseek-v4-pro",
            day="2031-06-02",
        )
        nb = persona.resolve_handover(
            self.home,
            "companion-a",
            ticket=aud2["ticket"],
            decision="newborn",
            candidate_lineage="deepseek-v4",
            candidate_model="deepseek-v4-pro",
            new_persona_id="companion-b",
            owner_note="语感差异明显，封存老舱开启新生个体",
            day="2031-06-03",
        )
        self.assertEqual(nb["status"], "newborn_created")
        self.assertEqual(nb["newborn_episodes_total"], 0)
        self.assertTrue(nb["policy_rebound"])

        # Old cabin is dormant with its 1 episode preserved intact; newborn has 0 episodes and is mounted!
        old_info = persona.inspect_cabin(self.home, "companion-a")
        self.assertEqual(old_info["lifecycle"], "dormant")
        self.assertEqual(old_info["episodes_total"], 1)
        new_info = persona.inspect_cabin(self.home, "companion-b")
        self.assertEqual(new_info["origin_mode"], "newborn")
        self.assertEqual(new_info["episodes_total"], 0)
        self.assertEqual(persona.resolve_persona(self.home, scope="notes")["persona_id"], "companion-b")

        # Anti-brainwashing hard checks: cannot create with imported_history or dump old episodes into newborn!
        with self.assertRaises(Invalid):
            persona.create_cabin(
                self.home,
                "bad-import",
                lineage="deepseek-v4",
                origin_mode="newborn",
                imported_history=[{"user_turn": "old", "ai_turn": "old"}],
                at="2031-06-03",
            )
        with self.assertRaises(Invalid):
            persona.record_interaction(
                self.home,
                "companion-b",
                {
                    "session_id": "s-brainwash",
                    "recorded_at": "2031-06-03",
                    "source_persona_id": "companion-a",
                    "episode": {
                        "episode_id": "ep-copied",
                        "topic": "前任对话倒灌",
                        "user_turn": "外面下雨了。",
                        "ai_turn": "我喜欢听雨敲在窗沿上的节奏。",
                    },
                },
            )

        # Waking dormant cabin on wrong lineage fails; waking on original bound lineage succeeds!
        with self.assertRaises(Invalid):
            persona.wake_cabin(self.home, "companion-a", lineage="deepseek-v4", at="2031-06-04")
        woken = persona.wake_cabin(
            self.home,
            "companion-a",
            lineage="gemini-4",
            carrier_model="gemini-4-carbon",
            at="2031-06-04",
        )
        self.assertEqual(woken["status"], "woken")
        self.assertEqual(persona.inspect_cabin(self.home, "companion-a")["lifecycle"], "active")

        # Also verify `adopt` verdict works cleanly when human owner approves continuation.
        aud3 = persona.prepare_handover_audition(
            self.home,
            "companion-b",
            candidate_lineage="claude-4",
            day="2031-06-05",
        )
        adopted = persona.resolve_handover(
            self.home,
            "companion-b",
            ticket=aud3["ticket"],
            decision="adopt",
            candidate_lineage="claude-4",
            day="2031-06-05",
        )
        self.assertEqual(adopted["status"], "adopted")
        self.assertEqual(persona.inspect_cabin(self.home, "companion-b")["active_lineage"], "claude-4")

    def test_cli_end_to_end_commands(self):
        work = Path(self.enterContext(TemporaryDirectory()))
        vault = work / "vault"
        wishes_path = work / "wishes.md"
        wishes_path.write_text("相处时直话直说，保持各自的棱角。\n", encoding="utf-8")

        def cli(*args: str) -> dict:
            proc = subprocess.run(
                [sys.executable, "-m", "memorystrata", "persona", *args],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
            return json.loads(proc.stdout.decode("utf-8"))

        created = cli(
            "init", "--home", str(vault), "--id", "cli-companion",
            "--lineage", "gemini-4", "--wishes-file", str(wishes_path), "--at", "2031-06-01",
        )
        self.assertEqual(created["status"], "created")

        pol = cli(
            "policy", "--home", str(vault), "--mode", "scoped",
            "--bind", "notes=cli-companion", "--mute", "strict",
        )
        self.assertEqual(pol["policy"]["mode"], "scoped")

        res = cli("resolve", "--home", str(vault), "--scope", "notes", "--lineage", "gemini-4")
        self.assertTrue(res["mounted"])

        ep_file = work / "ep.json"
        ep_file.write_text(json.dumps({
            "session_id": "s1",
            "recorded_at": "2031-06-01",
            "episode": {
                "episode_id": "ep-cli-1",
                "topic": "晚风",
                "user_turn": "今天傍晚风很凉快。",
                "ai_turn": "我喜欢这种刚入夜还没起雾的凉意。",
                "resonance": 0.92,
            },
            "fluid": [{
                "motif": "mood.evening_breeze",
                "statement": "我偏爱入夜微凉时慢半拍的对话节奏。",
                "resonance": 0.95,
            }],
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(cli("record", "--home", str(vault), "--id", "cli-companion", "--from", str(ep_file))["status"], "recorded")

        pkg = cli("reflect", "--home", str(vault), "--id", "cli-companion", "--day", "2031-06-02")
        self.assertIn("mood.evening_breeze", pkg["promotable_motifs"])

        apply_file = work / "apply.json"
        apply_file.write_text(json.dumps({
            "lineage": "gemini-4",
            "new_self_core": "我偏爱刚入夜还没起雾的微凉时刻，说话也习惯留出慢半拍的余地。",
            "promoted_motifs": ["mood.evening_breeze"],
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(
            cli("reflect", "--home", str(vault), "--id", "cli-companion", "--day", "2031-06-02", "--apply", str(apply_file))["status"],
            "consolidated",
        )

        rendered = cli("render", "--home", str(vault), "--scope", "notes", "--day", "2031-06-02")
        self.assertTrue(rendered["mounted"])
        self.assertIn("慢半拍的余地", rendered["persona_block"])

        exp_file = work / "export.json"
        exp_file.write_text(json.dumps({
            "export_id": "exp-cli-1",
            "recorded_at": "2031-06-02",
            "kind": "observation",
            "episode_id": "ep-cli-1",
            "summary": "归纳了跨外壳双区块隔离渲染在合成负载下的无串味表现",
            "evidence": "工位命令规范未进入个体私域段落",
        }, ensure_ascii=False), encoding="utf-8")
        exp_out = cli("export-fact", "--home", str(vault), "--id", "cli-companion", "--from", str(exp_file))
        self.assertEqual(exp_out["status"], "layer3_capture_ready")

        aud = cli("handover", "--home", str(vault), "--id", "cli-companion", "--lineage", "deepseek-v4", "--day", "2031-06-03")
        self.assertTrue(aud["audition_required"])
        nb = cli(
            "handover", "--home", str(vault), "--id", "cli-companion", "--lineage", "deepseek-v4",
            "--day", "2031-06-03", "--decide", "newborn", "--ticket", aud["ticket"], "--new-id", "cli-newborn",
        )
        self.assertEqual(nb["status"], "newborn_created")
        woken = cli("wake", "--home", str(vault), "--id", "cli-companion", "--lineage", "gemini-4", "--at", "2031-06-04")
        self.assertEqual(woken["status"], "woken")
        summary = cli("status", "--home", str(vault))
        self.assertEqual(len(summary["cabins"]), 2)

    def test_largest_cli_json_event_round_trips_without_truncation(self):
        # A valid JSON input exactly at the existing CLI 1 MiB limit can
        # produce a larger serialized event because of its envelope.
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4", at="2031-06-01")
        payload = {
            "session_id": "s1",
            "recorded_at": "2031-06-02",
            "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。"}],
        }
        cli_limit = 1024 * 1024
        padding = cli_limit - len(persona.stable(payload))
        payload["fluid"][0]["statement"] = " " * padding + payload["fluid"][0]["statement"]
        raw = persona.stable(payload)
        self.assertEqual(len(raw), cli_limit)
        cli_input = self.home.parent / "ordinary-input.json"
        cli_input.write_bytes(raw)

        def cli(*args):
            proc = subprocess.run(
                [sys.executable, "-m", "memorystrata", "persona", *args,
                 "--home", str(self.home), "--id", "companion-a"],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
            return json.loads(proc.stdout.decode("utf-8"))

        saved = cli("record", "--from", str(cli_input))
        self.assertEqual(saved["status"], "recorded")
        cdir = self.home / "personas" / "companion-a"
        event, = (cdir / "events").glob("*-record-*.json")
        event_bytes = event.read_bytes()
        self.assertGreater(len(event_bytes), cli_limit)
        self.assertLessEqual(len(event_bytes), persona.MAX_EVENT_BYTES)
        self.assertEqual(persona.parse(event_bytes)["data"]["fluid"], payload["fluid"])
        self.assertEqual(persona._git_cabin(cdir, "show", "HEAD:events/" + event.name), event_bytes)
        replayed = cli("reconcile")
        self.assertEqual(replayed["head_commit"], saved["head_commit"])
        self.assertEqual(replayed["events_replayed"], 2)
        self.assertEqual(event.read_bytes(), event_bytes)

    def test_oversized_event_write_rejects_before_managed_changes(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4", at="2031-06-01")
        cdir = self.home / "personas" / "companion-a"
        head = persona._read_git_head(cdir)
        names = persona._git_cabin(cdir, "ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
        originals = {name: (cdir / name).read_bytes() for name in names}

        self.assertEqual(persona.MAX_EVENT_BYTES, 8 * 1024 * 1024)
        payload = {
            "session_id": "s1",
            "recorded_at": "2031-06-02",
            "episode": {
                "episode_id": "ep-rain",
                "topic": "雨声",
                "user_turn": "雨停了。",
                "ai_turn": "我喜欢雨声。",
            },
            # Ordinary Python input originally allowed arbitrary surrounding
            # whitespace. Its full event serialization exceeds the new bound.
            "fluid": [{"motif": "taste.rain",
                       "statement": " " * persona.MAX_EVENT_BYTES + "我喜欢雨声。"}],
        }
        with self.assertRaisesRegex(Invalid, "^invalid persona event size$"):
            persona.record_interaction(self.home, "companion-a", payload)
        self.assertEqual(persona._read_git_head(cdir), head)
        self.assertEqual({name: (cdir / name).read_bytes() for name in names}, originals)
        self.assertEqual(persona._git_cabin(cdir, "status", "--porcelain"), b"")
        self.assertEqual(list((cdir / "archive").iterdir()), [])

    def test_reconcile_rejects_oversized_regular_event_and_preserves_bytes(self):
        persona.create_cabin(self.home, "companion-a", lineage="gemini-4", at="2031-06-01")
        cdir = self.home / "personas" / "companion-a"
        head = persona._read_git_head(cdir)
        event, = (cdir / "events").glob("*.json")
        original = event.read_bytes()
        oversized = original + b" " * (persona.MAX_EVENT_BYTES + 1 - len(original))
        self.assertEqual(len(oversized), persona.MAX_EVENT_BYTES + 1)
        event.write_bytes(oversized)
        views = {name: (cdir / name).read_bytes() for name in persona._CABIN_VIEW_FILES}
        with self.assertRaisesRegex(Invalid, "^invalid persona event size$"):
            persona.reconcile_cabin(self.home, "companion-a")
        self.assertEqual(event.read_bytes(), oversized)
        self.assertEqual(persona._read_git_head(cdir), head)
        self.assertEqual({name: (cdir / name).read_bytes() for name in views}, views)
        self.assertEqual(persona._git_cabin(cdir, "diff", "--cached", "--name-only", "-z"), b"")
        self.assertEqual(list((cdir / "archive").iterdir()), [])
        event.write_bytes(original)
        self.assertEqual(persona.reconcile_cabin(self.home, "companion-a")["head_commit"], head)

    def test_event_bounded_read_checks_size_and_regular_type(self):
        # Isolated ordinary file metadata/read mocks only; no special
        # physical files or actual filesystem races.
        limit = persona.MAX_EVENT_BYTES
        path = MagicMock()
        source = path.open.return_value.__enter__.return_value
        regular = SimpleNamespace(st_mode=stat.S_IFREG, st_size=limit)
        path.lstat.return_value = regular
        raw = b" " * (limit - 1) + b"\n"
        source.read.return_value = raw
        with patch.object(persona.os, "fstat", side_effect=[regular, regular]):
            self.assertEqual(persona._read_event_bytes(path), raw)
        source.read.assert_called_once_with(limit + 1)

        source.reset_mock()
        source.read.return_value = raw + b" "
        with patch.object(persona.os, "fstat", return_value=regular):
            with self.assertRaisesRegex(Invalid, "^invalid persona event size$"):
                persona._read_event_bytes(path)
        source.read.assert_called_once_with(limit + 1)

        # Ordinary directory-type metadata is rejected before opening.
        path.open.reset_mock()
        path.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR, st_size=0)
        with self.assertRaisesRegex(Invalid, "^invalid persona event file type$"):
            persona._read_event_bytes(path)
        path.open.assert_not_called()

        # A post-read metadata mismatch is a fixed error, not a successful
        # shortened read. No live object is replaced in this test.
        path.lstat.return_value = regular
        source.read.return_value = raw
        after = SimpleNamespace(st_mode=stat.S_IFREG, st_size=limit - 1)
        with patch.object(persona.os, "fstat", side_effect=[regular, after]):
            with self.assertRaisesRegex(Invalid, "^invalid persona event size$"):
                persona._read_event_bytes(path)

    def test_reconcile_rejects_event_filename_and_committed_byte_mismatch(self):
        # Ordinary local synthetic records; no physical identity or permission test.
        created = persona.create_cabin(self.home, "companion-a", lineage="gemini-4",
                                       at="2031-06-01T10:00:00Z")
        cdir = self.home / "personas" / "companion-a"
        event = next((cdir / "events").glob("*.json"))
        original = event.read_bytes()
        head = created["head_commit"]
        views = {name: (cdir / name).read_bytes() for name in persona._CABIN_VIEW_FILES}

        def verify_no_publish():
            self.assertEqual(persona._read_git_head(cdir), head)
            self.assertEqual({name: (cdir / name).read_bytes() for name in views}, views)
            self.assertEqual(persona._git_cabin(cdir, "diff", "--cached", "--name-only", "-z"), b"")

        wrong_name = event.with_name("ordinary-misnamed.json")
        wrong_name.write_bytes(original)
        with self.assertRaisesRegex(Invalid, "filename differs from content"):
            persona.reconcile_cabin(self.home, "companion-a")
        self.assertEqual(wrong_name.read_bytes(), original)
        verify_no_publish()
        wrong_name.unlink()

        # Same parsed JSON but different bytes; HEAD remains the authority.
        event.write_bytes(original + b"\n")
        with self.assertRaisesRegex(Invalid, "differs from committed version"):
            persona.reconcile_cabin(self.home, "companion-a")
        self.assertEqual(event.read_bytes(), original + b"\n")
        verify_no_publish()
        event.write_bytes(original)

        # Simulate an ordinary incomplete offline copy of committed files.
        event.unlink()
        with self.assertRaisesRegex(Invalid, "committed persona event is missing"):
            persona.reconcile_cabin(self.home, "companion-a")
        self.assertFalse(event.exists())
        verify_no_publish()
        event.write_bytes(original)

        # Restoration of the original ordinary bytes permits normal reconciliation.
        result = persona.reconcile_cabin(self.home, "companion-a")
        self.assertEqual(result["head_commit"], head)
        self.assertEqual(result["events_replayed"], 1)

    def test_multi_device_avatar_conflict_free_events_and_reconcile(self):
        import shutil

        home_a = Path(self.enterContext(TemporaryDirectory())) / "device-a"
        home_b = Path(self.enterContext(TemporaryDirectory())) / "device-b"
        persona.create_cabin(
            home_a,
            "shared-mind",
            lineage="gemini-4",
            carrier_model="gemini-4-carbon",
            at="2031-06-01T08:00:00Z",
        )
        # Simulate syncing the initialized persona cabin to a second physical device (avatar B).
        shutil.copytree(home_a / "personas", home_b / "personas")

        # Both device avatars record independent interactions and echo the SAME motif offline!
        persona.record_interaction(
            home_a,
            "shared-mind",
            {
                "session_id": "sess-desk-1",
                "device_id": "node-desktop",
                "harness": "antigravity",
                "recorded_at": "2031-06-02T10:00:00Z",
                "episode": {
                    "episode_id": "ep-desktop",
                    "topic": "台式机深夜调试",
                    "user_turn": "今天在台式机把并发管道跑通了。",
                    "ai_turn": "这种把棘手时序理顺后的清净感，我一直很受用。",
                    "resonance": 0.75,
                },
                "fluid": [{
                    "motif": "taste.quiet_clarity",
                    "statement": "我偏爱把复杂线头理顺后留白不喧哗的时刻。",
                    "resonance": 0.72,
                }],
            },
        )
        persona.record_interaction(
            home_b,
            "shared-mind",
            {
                "session_id": "sess-laptop-1",
                "device_id": "node-laptop",
                "harness": "codex",
                "recorded_at": "2031-06-02T10:00:00Z",
                "episode": {
                    "episode_id": "ep-laptop",
                    "topic": "笔记本旅途随想",
                    "user_turn": "在高铁上顺手把文档草稿收了个尾。",
                    "ai_turn": "车窗外景物飞快退后时，手头刚好收住一件事的感觉很妙。",
                    "resonance": 0.78,
                },
                "fluid": [{
                    "motif": "taste.quiet_clarity",
                    "statement": "我偏爱在流动与忙碌间隙里把一件事干净收束的留白感。",
                    "resonance": 0.76,
                }],
            },
        )

        cabin_a = home_a / "personas" / "shared-mind"
        cabin_b = home_b / "personas" / "shared-mind"
        # Even at the exact same UTC second, archive and event filenames never collide!
        arch_a = {p.name for p in (cabin_a / "archive").glob("*.md")}
        arch_b = {p.name for p in (cabin_b / "archive").glob("*.md")}
        self.assertTrue(arch_a.isdisjoint(arch_b))
        ev_a = {p.name for p in (cabin_a / "events").glob("*.json")}
        ev_b = {p.name for p in (cabin_b / "events").glob("*.json")}
        # Only the shared init event is common; the two offline record events have distinct names.
        self.assertEqual(len(ev_a & ev_b), 1)
        self.assertEqual(len(ev_a | ev_b), 3)

        # Union-copy append-only events/ and archive/ from avatar B into avatar A and reconcile.
        for f in (cabin_b / "events").glob("*.json"):
            target = cabin_a / "events" / f.name
            if not target.exists():
                shutil.copy2(f, target)
        for f in (cabin_b / "archive").glob("*.md"):
            target = cabin_a / "archive" / f.name
            if not target.exists():
                shutil.copy2(f, target)

        merged = persona.reconcile_cabin(home_a, "shared-mind")
        self.assertEqual(merged["status"], "reconciled")
        self.assertEqual(merged["events_replayed"], 3)
        self.assertEqual(merged["episodes_total"], 2)

        def committed_inputs(cdir, events, archives):
            names = set(
                persona._git_cabin(cdir, "ls-tree", "-r", "--name-only", "HEAD").decode().splitlines()
            )
            self.assertEqual({name for name in names if name.startswith("events/")},
                             {"events/" + name for name in events})
            self.assertEqual({name for name in names if name.startswith("archive/")},
                             {"archive/" + name for name in archives})
            for name in sorted(names):
                if name.startswith(("events/", "archive/")):
                    self.assertEqual(persona._git_cabin(cdir, "show", "HEAD:" + name),
                                     (cdir / name).read_bytes())
            self.assertEqual(persona._git_cabin(cdir, "status", "--porcelain"), b"")

        committed_inputs(cabin_a, ev_a | ev_b, arch_a | arch_b)
        repeated = persona.reconcile_cabin(home_a, "shared-mind")
        self.assertEqual(repeated["head_commit"], merged["head_commit"])
        self.assertEqual(repeated["events_replayed"], 3)
        committed_inputs(cabin_a, ev_a | ev_b, arch_a | arch_b)

        # Reconciling in the opposite direction (A into B) must yield the exact same logical state!
        for f in (cabin_a / "events").glob("*.json"):
            target = cabin_b / "events" / f.name
            if not target.exists():
                shutil.copy2(f, target)
        merged_b = persona.reconcile_cabin(home_b, "shared-mind")
        committed_inputs(cabin_b, ev_a | ev_b, arch_a | arch_b)
        self.assertEqual(persona.reconcile_cabin(home_b, "shared-mind")["head_commit"],
                         merged_b["head_commit"])

        pkg_a = persona.build_reflect_package(home_a, "shared-mind", day="2031-06-02")
        pkg_b = persona.build_reflect_package(home_b, "shared-mind", day="2031-06-02")
        self.assertEqual(
            [a["episode_id"] for a in pkg_a["active_anchors"]],
            ["ep-desktop", "ep-laptop"],
        )
        self.assertEqual(pkg_a["active_anchors"], pkg_b["active_anchors"])
        # Because both device avatars echoed 'taste.quiet_clarity' in distinct sessions,
        # the reconciled mind recognizes echo_count == 2 and unlocks promotion to self_core!
        self.assertIn("taste.quiet_clarity", pkg_a["promotable_motifs"])
        self.assertEqual(pkg_a["promotable_motifs"], pkg_b["promotable_motifs"])
        ep_md = (cabin_a / "archive" / "20310602T100000Z-ep-desktop.md").read_text(encoding="utf-8")
        self.assertIn("node-desktop", ep_md)
        self.assertIn("antigravity", ep_md)


if __name__ == "__main__":
    unittest.main()
