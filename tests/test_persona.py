"""Synthetic offline unit and CLI tests for Blueprint Chapter 12 persona cabins."""
from __future__ import annotations

import json
from io import BytesIO
import os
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


def _run_noninteractive(*args, **kwargs):
    """Keep the ordinary test Git/CLI subprocesses out of the Windows UI."""
    if os.name == "nt":
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    return subprocess.run(*args, **kwargs)


class PersonaSubprocessTests(unittest.TestCase):
    def setUp(self):
        self.cdir = Path(self.enterContext(TemporaryDirectory())) / "cabin"
        self.cdir.mkdir()
        (self.cdir / ".git").mkdir()

    def test_git_cabin_platform_preserves_exact_arguments(self):
        environ = {"PATH": "synthetic-path", "TMP": "synthetic-temp", "IGNORED": "fixture"}
        expected_env = {
            "PATH": "synthetic-path", "TMP": "synthetic-temp",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
        resolved = str(self.cdir.resolve())
        config = [
            "git", "-c", "core.hooksPath=" + os.devnull,
            "-c", "core.attributesFile=" + os.devnull,
            "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
            "-c", "commit.gpgsign=false", "-c", "user.name=MemoryStrata",
            "-c", "user.email=synthetic@example.invalid",
        ]
        flag = 0x08000000
        for platform in ("nt", "posix"):
            for init, args in ((True, ("init", "--quiet")), (False, ("status", "--porcelain"))):
                with self.subTest(platform=platform, init=init):
                    expected_kwargs = dict(env=expected_env, capture_output=True, check=True,
                                           timeout=60, cwd=resolved)
                    if platform == "nt":
                        expected_kwargs["creationflags"] = flag
                    with (patch.object(persona, "os", SimpleNamespace(name=platform, environ=environ,
                                                                        devnull=os.devnull)),
                          patch.object(subprocess, "CREATE_NO_WINDOW", flag, create=True),
                          patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=b"fixture")) as run):
                        self.assertEqual(persona._git_cabin(self.cdir, *args, init=init), b"fixture")
                    run.assert_called_once_with(config + ([] if init else ["-C", resolved]) + list(args),
                                                **expected_kwargs)

    def test_test_subprocess_wrapper_keeps_git_and_cli_parameters(self):
        flag = 0x08000000
        for platform in ("nt", "posix"):
            for command, kwargs in (
                (["git", "status"], dict(capture_output=True, text=True, encoding="utf-8", check=True)),
                ([sys.executable, "-m", "memorystrata"], dict(cwd=self.cdir, capture_output=True, timeout=30)),
                ([sys.executable, "-m", "memorystrata"], dict(cwd=self.cdir, capture_output=True, timeout=60,
                                                            creationflags=0x00000200)),
            ):
                with self.subTest(platform=platform, kwargs=kwargs):
                    expected = dict(kwargs)
                    if platform == "nt":
                        expected["creationflags"] = expected.get("creationflags", 0) | flag
                    response = SimpleNamespace(stdout=b"fixture")
                    with (patch(f"{__name__}.os", SimpleNamespace(name=platform)),
                          patch.object(subprocess, "CREATE_NO_WINDOW", flag, create=True),
                          patch.object(subprocess, "run", return_value=response) as run):
                        self.assertIs(_run_noninteractive(command, **kwargs), response)
                    run.assert_called_once_with(command, **expected)

    def test_successful_commit_then_failed_head_reply_is_not_retried(self):
        # Only the process call sequence is simulated; no actual Git or cabin
        # write, real interruption, or recovery operation is performed.
        cabin = {"persona_id": "fixture", "level": "private", "self_core": "", "owner_wishes": "",
                 "episodes": [], "recent_fluid": [], "consolidated_motifs": [], "carrier_log": []}
        flag = 0x08000000
        for platform in ("nt", "posix"):
            for failure in (subprocess.CalledProcessError(1, ["git", "rev-parse"]),
                            subprocess.TimeoutExpired(["git", "rev-parse"], 60)):
                with self.subTest(platform=platform, failure=type(failure).__name__):
                    with (patch.object(persona, "os", SimpleNamespace(name=platform, environ={},
                                                                        devnull=os.devnull)),
                          patch.object(persona, "_ensure_private_dir"),
                          patch.object(persona, "_atomic_json"),
                          patch.object(persona, "_atomic_bytes"),
                          patch.object(subprocess, "CREATE_NO_WINDOW", flag, create=True),
                          patch.object(subprocess, "run", side_effect=[SimpleNamespace(stdout=b""),
                                                                       SimpleNamespace(stdout=b""),
                                                                       failure]) as run):
                        with self.assertRaisesRegex(Invalid, r"^persona Git operation failed: rev-parse$"):
                            persona._persist_cabin_unlocked(self.cdir, cabin, commit_message="fixture")
                    resolved = str(self.cdir.resolve())
                    calls = run.call_args_list
                    self.assertEqual(len(calls), 3)
                    operations = [call.args[0][call.args[0].index("-C") + 2:] for call in calls]
                    self.assertEqual(operations, [["add", "--", *persona._CABIN_VIEW_FILES],
                                                  ["commit", "--quiet", "--allow-empty", "-m", "fixture"],
                                                  ["rev-parse", "--verify", "HEAD"]])
                    for call in calls:
                        self.assertEqual(call.kwargs["cwd"], resolved)
                        self.assertTrue(call.kwargs["check"])
                        self.assertEqual(call.kwargs["timeout"], 60)
                        if platform == "nt":
                            self.assertEqual(call.kwargs["creationflags"], flag)
                        else:
                            self.assertNotIn("creationflags", call.kwargs)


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
        git_status = _run_noninteractive(
            ["git", "-C", str(cdir), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(git_status.stdout.strip(), "")
        git_log = _run_noninteractive(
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
            *(json.dumps({"format": fmt, "persona_id": "companion-a", "level": "private"}).encode()
              for fmt in ("persona-classification-v1", "unknown-format")),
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

    def test_manifest_and_policy_readers_accept_only_the_canonical_format(self):
        persona.create_cabin(self.home, "sample", lineage="fixture", at="2031-06-01")
        persona.configure_policy(self.home, mode="global", global_persona="sample")
        root = self.home / "personas"
        cabin = json.loads((root / "sample" / "cabin.json").read_bytes())
        policy = json.loads((root / "policy.json").read_bytes())
        self.assertEqual(cabin["format"], "persona-cabin")
        self.assertEqual(policy["format"], "persona-policy")
        # Supply invalid synthetic input to each reader without rewriting the stored originals.
        for doc, read, message in (
            (cabin, lambda: persona._load_cabin_unlocked(root, "sample"), "corrupted persona cabin manifest"),
            (policy, lambda: persona.get_policy(self.home), "invalid persona policy"),
        ):
            for bad in (doc["format"] + "-v1", "unknown-format"):
                with self.subTest(expected=doc["format"], got=bad), patch.object(
                    Path, "read_bytes", return_value=persona.stable({**doc, "format": bad}),
                ), self.assertRaisesRegex(Invalid, message):
                    read()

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
        expected = {"format": "persona-classification",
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
        self.assertEqual(exported["capture_request"]["context"], "persona-perspective-duality")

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

        cdir = self.home / "personas" / "companion-a"
        manifest = json.loads((cdir / "cabin.json").read_bytes())
        fields = ["companion-a", "gemini-4", "deepseek-v4", persona._read_git_head(cdir),
                  manifest["self_core_file_sha256"], manifest["owner_wishes_file_sha256"]]
        self.assertEqual(aud["ticket"], persona.sha(persona.stable(["persona-handover", *fields])))
        for tag in ("persona-handover-v1", "unknown-format"):
            with self.subTest(tag=tag), self.assertRaises(Stale):
                persona.resolve_handover(
                    self.home, "companion-a", ticket=persona.sha(persona.stable([tag, *fields])),
                    decision="adopt", candidate_lineage="deepseek-v4", day="2031-06-02",
                )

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
            proc = _run_noninteractive(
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

    @staticmethod
    def _cabin_snapshot(cdir):
        """All ordinary worktree bytes, the literal Git index, and HEAD."""
        files = {p.relative_to(cdir).as_posix(): p.read_bytes()
                 for p in cdir.rglob("*")
                 if ".git" not in p.relative_to(cdir).parts and p.is_file()}
        return files, (cdir / ".git" / "index").read_bytes(), persona._read_git_head(cdir)

    @staticmethod
    def _birth_episode(at, eid="episode-a"):
        return {"session_id": "session-a", "recorded_at": at,
                "episode": {"episode_id": eid, "topic": "雨声",
                            "user_turn": "雨停了。", "ai_turn": "我喜欢雨声。"}}

    def test_newborn_rejects_unlabelled_prebirth_and_nested_fluid(self):
        # Use only an ordinary fictional predecessor and the normal newborn transition.
        persona.create_cabin(self.home, "old", lineage="fixture-old", at="2031-06-01")
        old = self._birth_episode("2031-06-02")
        persona.record_interaction(self.home, "old", old)
        aud = persona.prepare_handover_audition(
            self.home, "old", candidate_lineage="fixture-new", day="2031-06-03")
        born = persona.resolve_handover(
            self.home, "old", ticket=aud["ticket"], decision="newborn",
            candidate_lineage="fixture-new", new_persona_id="born",
            day="2031-06-03T12:00:00Z")
        self.assertEqual(born["newborn_episodes_total"], 0)
        cdir = self.home / "personas" / "born"
        original = self._cabin_snapshot(cdir)
        early_second = self._birth_episode("2031-06-03T11:59:59Z")
        nested = self._birth_episode("2031-06-03T12:01:00Z")
        nested["fluid"] = [{"motif": "taste.rain", "statement": "我喜欢雨声。",
                            "recorded_at": "2031-06-02"}]
        explicit_old = {**self._birth_episode("2031-06-03"), "source_persona_id": "old"}
        for payload, reason in ((old, "predates cabin birth"),
                                (early_second, "predates cabin birth"),
                                (nested, "predates cabin birth"),
                                (explicit_old, "cannot import episodes")):
            with self.subTest(reason=reason, at=payload["recorded_at"]):
                with self.assertRaisesRegex(Invalid, reason):
                    persona.record_interaction(self.home, "born", payload)
                self.assertEqual(self._cabin_snapshot(cdir), original)

        allowed = self._birth_episode("2031-06-03")
        allowed["fluid"] = [{"motif": "taste.rain", "statement": "我喜欢雨声。",
                             "recorded_at": "2031-06-03"}]
        recorded = persona.record_interaction(self.home, "born", allowed)
        rebuilt = persona.reconcile_cabin(self.home, "born")
        self.assertEqual(rebuilt["episodes_total"], 1)
        self.assertEqual(rebuilt["head_commit"], recorded["head_commit"])
        result = persona.parse((cdir / "cabin.json").read_bytes())
        self.assertEqual(result["created_at"], "2031-06-03T12:00:00Z")
        self.assertEqual(result["episodes"][0]["recorded_at"], "2031-06-03")
        self.assertEqual(result["recent_fluid"][0]["first_seen"], "2031-06-03")

    def test_seeded_cabin_birth_day_precision_and_exact_boundary(self):
        persona.create_cabin(self.home, "seeded", lineage="fixture",
                             at="2031-06-03T12:00:00Z")
        cdir = self.home / "personas" / "seeded"
        original = self._cabin_snapshot(cdir)
        for when in ("2031-06-02", "2031-06-03T11:59:59Z"):
            with self.assertRaisesRegex(Invalid, "predates cabin birth"):
                persona.record_interaction(self.home, "seeded", self._birth_episode(when))
            self.assertEqual(self._cabin_snapshot(cdir), original)
        persona.record_interaction(self.home, "seeded", self._birth_episode("2031-06-03"))
        second = persona.record_interaction(
            self.home, "seeded", self._birth_episode("2031-06-03T12:00:00Z", "episode-b"))
        self.assertEqual(persona.reconcile_cabin(self.home, "seeded")["head_commit"],
                         second["head_commit"])

    def test_reconcile_preserves_uncommitted_separate_drafts(self):
        for index, name in enumerate(("owner_wishes.md", "self_core.md")):
            with self.subTest(name=name):
                pid = f"draft-{index}"
                persona.create_cabin(self.home, pid, lineage="fixture", at="2031-06-01")
                cdir = self.home / "personas" / pid
                draft = cdir / name
                original = draft.read_bytes()
                draft.write_bytes(original + "普通合成草稿。\n".encode("utf-8"))
                # Also verify a staged draft is not swept into the publication.
                if index:
                    persona._git_cabin(cdir, "add", "--", name)
                self.assertEqual(persona.inspect_cabin(self.home, pid)["integrity"], "tampered")
                before = self._cabin_snapshot(cdir)
                with self.assertRaisesRegex(Invalid, name):
                    persona.reconcile_cabin(self.home, pid)
                self.assertEqual(self._cabin_snapshot(cdir), before)

    def test_reconcile_preserves_staged_only_persona_draft(self):
        persona.create_cabin(self.home, "staged", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "staged"
        path = cdir / "owner_wishes.md"
        original = path.read_bytes()
        path.write_bytes(original + "普通合成草稿。\n".encode("utf-8"))
        persona._git_cabin(cdir, "add", "--", path.name)
        path.write_bytes(original)  # Worktree intact, index still contains a draft.
        self.assertEqual(persona.inspect_cabin(self.home, "staged")["integrity"], "ok")
        before = self._cabin_snapshot(cdir)
        with self.assertRaisesRegex(Invalid, "uncommitted persona draft"):
            persona.reconcile_cabin(self.home, "staged")
        self.assertEqual(self._cabin_snapshot(cdir), before)

    @staticmethod
    def _event_objects(cdir, *, kind=None):
        result = {}
        for path in (cdir / "events").glob("*.json"):
            ev = persona.parse(path.read_bytes())
            if kind is not None and ev["kind"] != kind:
                continue
            h = persona.sha(persona.stable(ev))
            result[h] = ev
        return result

    @staticmethod
    def _write_synthetic_event(cdir, event):
        canonical = persona.stable(event)
        digest = persona.sha(canonical)
        rel = persona._event_rel(event, digest)
        (cdir / rel).write_bytes(canonical + b"\n")
        return digest, rel

    def test_v2_wishes_replay_full_causal_order_across_time_and_precision(self):
        import shutil

        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01T12:00:00Z")
        cdir = self.home / "personas" / "mind"
        other = self.home.parent / "other"
        shutil.copytree(self.home / "personas", other / "personas")
        root, = self._event_objects(cdir, kind="init")
        prev = root
        stamps = ("2031-06-03T12:00:00Z", "2031-06-03T12:00:00Z", "2031-06-02")
        for stamp, wish in zip(stamps, ("red", "blue", "red")):
            prior = set(self._event_objects(cdir))
            persona.set_owner_wishes(self.home, "mind", wish, at=stamp)
            events = self._event_objects(cdir)
            h, = events.keys() - prior
            self.assertEqual(events[h]["after"], [prev])
            self.assertEqual(events[h]["format"], "persona-event")
            self.assertEqual(events[h]["at"], stamp)
            prev = h
        root_ev = self._event_objects(cdir)[root]
        self.assertEqual(root_ev["after"], [])
        self.assertEqual(root_ev["format"], "persona-event")
        self.assertEqual(len(self._event_objects(cdir)), 4)
        other_dir = other / "personas" / "mind"
        for source in (cdir / "events").glob("*.json"):
            if not (other_dir / "events" / source.name).exists():
                shutil.copy2(source, other_dir / "events" / source.name)
        replayed = persona.reconcile_cabin(other, "mind")
        self.assertEqual(replayed["events_replayed"], 4)
        result = persona.parse((other_dir / "cabin.json").read_bytes())
        self.assertEqual(result["owner_wishes"], "red")
        self.assertEqual(result["updated_at"], stamps[-1])
        self.assertEqual(persona.reconcile_cabin(other, "mind")["head_commit"], replayed["head_commit"])

    def test_v2_offline_pure_record_tips_merge_and_duplicate_retry(self):
        import shutil

        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        other = self.home.parent / "other"
        shutil.copytree(self.home / "personas", other / "personas")
        other_dir = other / "personas" / "mind"
        root, = self._event_objects(cdir, kind="init")
        a = self._birth_episode("2031-06-03T12:00:00Z", "episode-a")
        b = self._birth_episode("2031-06-02", "episode-b")
        persona.record_interaction(self.home, "mind", a)
        persona.record_interaction(other, "mind", b)
        a_hash, = self._event_objects(cdir, kind="record")
        b_hash, = self._event_objects(other_dir, kind="record")
        self.assertEqual(self._event_objects(cdir)[a_hash]["after"], [root])
        self.assertEqual(self._event_objects(other_dir)[b_hash]["after"], [root])
        for source in (other_dir / "events").glob("*.json"):
            if not (cdir / "events" / source.name).exists():
                shutil.copy2(source, cdir / "events" / source.name)
        merged = persona.reconcile_cabin(self.home, "mind")
        self.assertEqual(merged["episodes_total"], 2)
        changed = persona.set_owner_wishes(self.home, "mind", "joined", at="2031-06-04")
        join_hash, = self._event_objects(cdir, kind="wishes")
        self.assertEqual(self._event_objects(cdir)[join_hash]["after"], sorted([a_hash, b_hash]))
        before = self._cabin_snapshot(cdir)
        self.assertEqual(persona.record_interaction(self.home, "mind", a)["head_commit"],
                         changed["head_commit"])
        self.assertEqual(self._cabin_snapshot(cdir), before)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])

    def test_v2_strict_predecessors_and_old_format_fail_without_writing(self):
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        persona.create_cabin(self.home, "other", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        other_dir = self.home / "personas" / "other"
        root, = self._event_objects(cdir, kind="init")
        other_root, = self._event_objects(other_dir, kind="init")
        ordinary = {"format": "persona-event", "persona_id": "mind", "kind": "wishes",
                    "at": "2031-06-03", "data": {"owner_wishes": "blue"}}
        for ev in (
            {**ordinary, "format": "persona-event-v1"},
            {**ordinary, "format": "persona-event-v1", "after": [root]},
            {**ordinary, "format": "persona-event-v2", "after": [root]},
            {**ordinary, "format": "unknown-format", "after": [root]},
            ordinary,
            {**ordinary, "after": []},
            {**ordinary, "after": [root, root]},
            {**ordinary, "after": [root[:16]]},
            {**ordinary, "after": ["A" * 64]},
            {**ordinary, "after": ["f" * 64]},
            {**ordinary, "after": [other_root]},
            {**ordinary, "after": sorted([root, other_root], reverse=True)},
            {**self._event_objects(cdir)[root], "after": [root]},
            {**self._event_objects(cdir)[root], "at": "2031-06-02"},
        ):
            with self.subTest(kind=ev["kind"], format=ev["format"], after=ev.get("after")):
                _, rel = self._write_synthetic_event(cdir, ev)
                before = self._cabin_snapshot(cdir)
                with self.assertRaises(Invalid):
                    persona.reconcile_cabin(self.home, "mind")
                self.assertEqual(self._cabin_snapshot(cdir), before)
                (cdir / rel).unlink()

    def test_v2_graph_rejects_cycles_and_self_reference_and_orders_root_first(self):
        h0, h1, h2, h3 = ("0" * 64, "1" * 64, "2" * 64, "3" * 64)
        init = {"kind": "init", "at": "2031-06-02T12:00:00Z", "after": [], "data": {}}
        rec = {"kind": "record", "at": "2031-06-02", "data": {}}
        late = {**rec, "at": "2031-06-05"}
        graph = {h0: init, h1: {**late, "after": [h0]},
                 h2: {**rec, "after": [h1]}, h3: {**rec, "after": [h0]}}
        ordered, tips = persona._persona_event_order(graph)
        self.assertEqual(ordered[0], h0)
        self.assertLess(ordered.index(h1), ordered.index(h2))
        self.assertEqual(tips, [h2, h3])
        for invalid_graph in (
            {h0: init, h1: {**rec, "after": [h1]}},
            {h0: init, h1: {**rec, "after": [h2]}, h2: {**rec, "after": [h1]}},
            {h0: init, h1: {**rec, "after": [h3]}},
            {h0: init, h1: init},
            {h1: {**rec, "after": [h2]}},
        ):
            with self.assertRaises(Invalid):
                persona._persona_event_order(invalid_graph)

    def test_v2_all_mutation_kinds_causal_and_newborn_independent_root(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-03")
        cdir = self.home / "personas" / "mind"
        root, = self._event_objects(cdir, kind="init")
        persona.record_interaction(self.home, "mind", self._birth_episode(stamp))
        persona.set_owner_wishes(self.home, "mind", "red", at=stamp)
        adopted = persona.prepare_handover_audition(self.home, "mind",
                                                     candidate_lineage="fixture-adopt", day=stamp)
        persona.resolve_handover(self.home, "mind", ticket=adopted["ticket"], decision="adopt",
                                 candidate_lineage="fixture-adopt", day=stamp)
        persona.apply_reflection(self.home, "mind",
                                 {"lineage": "fixture-adopt", "new_self_core": "", "promoted_motifs": []},
                                 day=stamp)
        # A same-date coarse seal after exact-second prior events is legal
        # now because the committed causal frontier proves the actual order.
        birth = persona.prepare_handover_audition(self.home, "mind",
                                                   candidate_lineage="fixture-new", day=stamp)
        newborn_dir = self.home / "personas" / "born"
        with patch.object(persona, "_persist_cabin_unlocked",
                          wraps=persona._persist_cabin_unlocked) as persist_spy:
            born = persona.resolve_handover(self.home, "mind", ticket=birth["ticket"], decision="newborn",
                                            candidate_lineage="fixture-new", new_persona_id="born",
                                            day="2031-06-03")
            self.assertEqual([call.args[0] for call in persist_spy.call_args_list],
                             [newborn_dir, cdir])
        newborn_root, = self._event_objects(newborn_dir)
        self.assertEqual(self._event_objects(newborn_dir)[newborn_root]["kind"], "newborn_init")
        self.assertEqual(self._event_objects(newborn_dir)[newborn_root]["after"], [])
        self.assertEqual(persona.reconcile_cabin(self.home, "born")["head_commit"], born["newborn_head_commit"])
        woke = persona.wake_cabin(self.home, "mind", lineage="fixture-adopt", at="2031-06-04")
        events = self._event_objects(cdir)
        ordered, tips = persona._persona_event_order(events)
        self.assertEqual([events[h]["kind"] for h in ordered],
                         ["init", "record", "wishes", "handover_adopt", "reflect", "seal_dormant", "wake"])
        self.assertEqual(ordered[0], root)
        self.assertEqual(tips, [ordered[-1]])
        self.assertEqual([events[h]["after"] for h in ordered[1:]], [[h] for h in ordered[:-1]])
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], woke["head_commit"])

    def test_v2_newborn_bad_committed_graph_refuses_before_mkdir_or_persist(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        persona.record_interaction(self.home, "mind", self._birth_episode(stamp))
        _, bad_rel = self._write_synthetic_event(cdir, {
            "format": "persona-event", "persona_id": "mind", "kind": "wishes",
            "at": stamp, "data": {"owner_wishes": "unverifiable"}, "after": ["f" * 64],
        })
        persona._git_cabin(cdir, "add", "--", bad_rel)
        persona._git_cabin(cdir, "commit", "--quiet", "-m", "Synthetic malformed event fixture")
        aud = persona.prepare_handover_audition(self.home, "mind",
                                                 candidate_lineage="fixture-new", day=stamp)
        before = self._cabin_snapshot(cdir)
        new_dir = self.home / "personas" / "born"
        ordinary_mkdir = Path.mkdir
        with patch.object(Path, "mkdir", autospec=True, side_effect=ordinary_mkdir) as mkdir_spy:
            with patch.object(persona, "_persist_cabin_unlocked",
                              wraps=persona._persist_cabin_unlocked) as persist_spy:
                with self.assertRaisesRegex(Invalid, "persona event predecessor"):
                    persona.resolve_handover(self.home, "mind", ticket=aud["ticket"],
                                             decision="newborn", candidate_lineage="fixture-new",
                                             new_persona_id="born", day="2031-06-03")
                persist_spy.assert_not_called()
            self.assertFalse(any(call.args and call.args[0] == new_dir for call in mkdir_spy.call_args_list))
        self.assertFalse(new_dir.exists())
        self.assertEqual(self._cabin_snapshot(cdir), before)

    def test_v2_offline_nonexchange_wishes_reject_all_time_precisions(self):
        import shutil

        stamps = (
            ("2031-06-03T12:00:00Z", "2031-06-03T12:00:00Z"),
            ("2031-06-03T12:00:00Z", "2031-06-04T12:00:00Z"),
            ("2031-06-03", "2031-06-03T12:00:00Z"),
        )
        for i, (at_a, at_b) in enumerate(stamps):
            with self.subTest(at_a=at_a, at_b=at_b):
                a = self.home.parent / f"branch-a-{i}"
                b = self.home.parent / f"branch-b-{i}"
                persona.create_cabin(a, "mind", lineage="fixture", at="2031-06-01")
                shutil.copytree(a / "personas", b / "personas")
                a_dir, b_dir = a / "personas" / "mind", b / "personas" / "mind"
                persona.set_owner_wishes(a, "mind", "red", at=at_a)
                persona.set_owner_wishes(b, "mind", "blue", at=at_b)
                for src, dest in ((a_dir, b_dir), (b_dir, a_dir)):
                    for source in (src / "events").glob("*.json"):
                        target = dest / "events" / source.name
                        if not target.exists():
                            shutil.copy2(source, target)
                for home, cdir in ((a, a_dir), (b, b_dir)):
                    before = self._cabin_snapshot(cdir)
                    with self.assertRaisesRegex(Invalid, "ambiguous concurrent persona event conflict"):
                        persona.reconcile_cabin(home, "mind")
                    self.assertEqual(self._cabin_snapshot(cdir), before)

    def test_v2_nonexchange_matrix_and_transitive_branch_order(self):
        h0, h1, h2, h3, h4 = (str(i) * 64 for i in range(5))
        def ev(kind, data=None, *, after, at="2031-06-03"):
            return {"kind": kind, "at": at, "after": after, "data": data or {}}
        init = ev("init", after=[], at="2031-06-01")
        wish = ("wishes", {})
        reflect = ("reflect", {"promoted_motifs": ["taste.rain"]})
        new_fluid_reflect = ("reflect", {"new_fluid": [{"motif": "taste.rain"}]})
        adopt = ("handover_adopt", {})
        seal = ("seal_dormant", {})
        wake = ("wake", {})
        carrier = ("record", {"carrier_model": "model-a"})
        rainy = ("record", {"fluid": [{"motif": "taste.rain"}]})
        other = ("record", {"fluid": [{"motif": "taste.sun"}]})
        candidates = [(wish, wish), (reflect, reflect), (reflect, adopt),
                      (reflect, rainy), (new_fluid_reflect, rainy)]
        transitions = (adopt, seal, wake, carrier)
        candidates.extend((left, right) for left in transitions for right in transitions)
        candidates.extend((left, right) for left in (seal, wake) for right in (wish, rainy, reflect))
        for left, right in candidates:
            for l, r in ((left, right), (right, left)):
                with self.subTest(left=l, right=r):
                    one = ev(*l, after=[h0], at="2031-06-02T12:00:00Z")
                    two = ev(*r, after=[h0], at="2031-06-04")
                    with self.assertRaisesRegex(Invalid, "ambiguous concurrent persona event conflict"):
                        persona._persona_event_order({h0: init, h1: one, h2: two})
                    ordered, tips = persona._persona_event_order(
                        {h0: init, h1: one, h2: {**two, "after": [h1]}})
                    self.assertEqual(ordered, [h0, h1, h2])
                    self.assertEqual(tips, [h2])
        # Pure records (including overlapping motifs) and disjoint reflect
        # and record remain compatible; timestamp is only a tie-break.
        for left, right in ((rainy, rainy), (rainy, other), (reflect, other), (wish, rainy)):
            _, tips = persona._persona_event_order(
                {h0: init, h1: ev(*left, after=[h0]), h2: ev(*right, after=[h0])})
            self.assertEqual(tips, [h1, h2])
        # A nonexchange predecessor may be an indirect ancestor while there
        # is an unrelated pure branch; it need not be a direct parent.
        graph = {h0: init,
                 h1: ev(*wish, after=[h0], at="2031-06-02"),
                 h2: ev(*rainy, after=[h0], at="2031-06-03"),
                 h3: ev(*rainy, after=[h1], at="2031-06-04"),
                 h4: ev(*wish, after=[h3], at="2031-06-05")}
        ordered, tips = persona._persona_event_order(graph)
        self.assertLess(ordered.index(h1), ordered.index(h4))
        self.assertEqual(tips, [h2, h4])
        graph[h4]["after"] = [h2]
        with self.assertRaisesRegex(Invalid, "ambiguous concurrent persona event conflict"):
            persona._persona_event_order(graph)

    def test_v2_newborn_event_name_collision_refuses_without_creating(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        persona.record_interaction(self.home, "mind", self._birth_episode(stamp))
        aud = persona.prepare_handover_audition(self.home, "mind",
                                                 candidate_lineage="fixture-new", day=stamp)
        _, cabin, _ = persona._load_cabin_unlocked(cdir.parent, "mind")
        _, rel, raw, _ = persona._prepare_cabin_event(cdir, cabin, {
            "kind": "seal_dormant", "at": stamp,
            "data": {"newborn_persona_id": "born", "note": "fixture seal"},
        })
        (cdir / rel).write_bytes(raw + b"\n")
        before = self._cabin_snapshot(cdir)
        new_dir = self.home / "personas" / "born"
        ordinary_mkdir = Path.mkdir
        with patch.object(Path, "mkdir", autospec=True, side_effect=ordinary_mkdir) as mkdir_spy:
            with patch.object(persona, "_persist_cabin_unlocked",
                              wraps=persona._persist_cabin_unlocked) as persist_spy:
                with self.assertRaisesRegex(Invalid, "persona event filename already contains different bytes"):
                    persona.resolve_handover(self.home, "mind", ticket=aud["ticket"],
                                             decision="newborn", candidate_lineage="fixture-new",
                                             new_persona_id="born", owner_note="fixture seal", day=stamp)
                persist_spy.assert_not_called()
            self.assertFalse(any(call.args and call.args[0] == new_dir for call in mkdir_spy.call_args_list))
        self.assertFalse(new_dir.exists())
        self.assertEqual(self._cabin_snapshot(cdir), before)

    def test_v2_offline_lifecycle_conflict_and_invalid_causal_state_preserve_bytes(self):
        import shutil

        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        other = self.home.parent / "other"
        shutil.copytree(self.home / "personas", other / "personas")
        replica = other / "personas" / "mind"
        persona.record_interaction(other, "mind", self._birth_episode("2031-06-02"))
        aud = persona.prepare_handover_audition(
            self.home, "mind", candidate_lineage="fixture-new", day=stamp)
        persona.resolve_handover(self.home, "mind", ticket=aud["ticket"], decision="newborn",
                                 candidate_lineage="fixture-new", new_persona_id="born", day=stamp)
        record_hash, = self._event_objects(replica, kind="record")
        record = self._event_objects(replica)[record_hash]
        seal_hash, = self._event_objects(cdir, kind="seal_dormant")
        seal = self._event_objects(cdir)[seal_hash]
        rr, sr = persona._event_rel(record, record_hash), persona._event_rel(seal, seal_hash)
        shutil.copy2(replica / rr, cdir / rr)
        shutil.copy2(cdir / sr, replica / sr)
        for home, path in ((self.home, cdir), (other, replica)):
            before = self._cabin_snapshot(path)
            with self.assertRaisesRegex(Invalid, "ambiguous concurrent persona event conflict"):
                persona.reconcile_cabin(home, "mind")
            self.assertEqual(self._cabin_snapshot(path), before)
        (cdir / rr).unlink()
        for kind, data, error in (
            ("wishes", {"owner_wishes": "quiet"}, "lifecycle mismatch"),
            ("record", record["data"], "lifecycle mismatch"),
            ("reflect", {"lineage": "fixture-old", "new_self_core": "", "promoted_motifs": []},
             "lifecycle mismatch"),
            ("seal_dormant", {"newborn_persona_id": "other", "note": "ordinary fixture"},
             "lifecycle mismatch"),
            ("wake", {"lineage": "other", "carrier_model": "fixture"}, "wake lineage mismatch"),
        ):
            _, rel = self._write_synthetic_event(cdir, {
                "format": "persona-event", "persona_id": "mind", "kind": kind,
                "at": stamp, "after": [seal_hash], "data": data,
            })
            before = self._cabin_snapshot(cdir)
            with self.assertRaisesRegex(Invalid, error):
                persona.reconcile_cabin(self.home, "mind")
            self.assertEqual(self._cabin_snapshot(cdir), before)
            (cdir / rel).unlink()

        persona.create_cabin(self.home, "active", lineage="fixture", at="2031-06-01")
        active = self.home / "personas" / "active"
        root, = self._event_objects(active)
        for kind, data, error in (
            ("wake", {"lineage": "fixture", "carrier_model": "fixture"}, "lifecycle mismatch"),
            ("handover_adopt", {"lineage": "fixture", "carrier_model": "fixture"}, "handover lineage mismatch"),
            ("reflect", {"lineage": "other", "new_self_core": "", "promoted_motifs": []},
             "reflect event lineage mismatch"),
        ):
            _, rel = self._write_synthetic_event(active, {
                "format": "persona-event", "persona_id": "active", "kind": kind,
                "at": stamp, "after": [root], "data": data,
            })
            before = self._cabin_snapshot(active)
            with self.assertRaisesRegex(Invalid, error):
                persona.reconcile_cabin(self.home, "active")
            self.assertEqual(self._cabin_snapshot(active), before)
            (active / rel).unlink()

    def test_v2_causal_birth_precedes_nested_event_time_not_true_participation(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture", at=stamp)
        cdir = self.home / "personas" / "mind"
        root, = self._event_objects(cdir)
        event = {"format": "persona-event", "persona_id": "mind", "kind": "record", "after": [root]}
        for at, data, error in (
            ("2031-06-03T11:59:59Z", {"session_id": "fixture"}, "predates cabin birth"),
            ("2031-06-03", {"session_id": "fixture", "fluid": [
                {"motif": "taste.rain", "statement": "雨声", "recorded_at": "2031-06-02"}]},
             "predates cabin birth"),
            ("2031-06-03", {"session_id": "fixture", "episode": {
                "episode_id": "ep-old", "session_id": "fixture", "recorded_at": "2031-06-02"}},
             "episode time or session differs"),
        ):
            _, rel = self._write_synthetic_event(cdir, {**event, "at": at, "data": data})
            before = self._cabin_snapshot(cdir)
            with self.assertRaisesRegex(Invalid, error):
                persona.reconcile_cabin(self.home, "mind")
            self.assertEqual(self._cabin_snapshot(cdir), before)
            (cdir / rel).unlink()

    def test_v2_reflect_overlapping_fluid_and_carrier_changes_replay_in_causal_order(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        persona.record_interaction(self.home, "mind", {
            "session_id": "first", "recorded_at": stamp,
            "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。", "resonance": 0.95}],
            "carrier_model": "model-a",
        })
        persona.apply_reflection(self.home, "mind", {
            "lineage": "fixture", "new_self_core": "我喜欢雨声。", "promoted_motifs": ["taste.rain"],
        }, day="2031-06-03")
        persona.record_interaction(self.home, "mind", {
            "session_id": "second", "recorded_at": stamp,
            "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。", "resonance": 0.95}],
            "carrier_model": "model-b",
        })
        payload = self._birth_episode("2031-06-02", "episode-last")
        payload["carrier_model"] = "model-a"
        changed = persona.record_interaction(self.home, "mind", payload)
        events = self._event_objects(cdir)
        ordered, _ = persona._persona_event_order(events)
        self.assertEqual([events[h]["kind"] for h in ordered], ["init", "record", "reflect", "record", "record"])
        self.assertEqual([events[h]["after"] for h in ordered[1:]], [[h] for h in ordered[:-1]])
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])
        result = persona.parse((cdir / "cabin.json").read_bytes())
        self.assertEqual(result["carrier_model"], "model-a")
        self.assertEqual(result["consolidated_motifs"][0]["sessions"], ["first"])
        self.assertEqual(result["recent_fluid"][0]["sessions"], ["second"])

    def test_v2_frontier_uses_committed_projection_and_explicit_reconcile(self):
        # Two legitimate, sequential synthetic states. No fault or concurrent
        # writer is induced. Import just the next ordinary original, as in an
        # offline handoff, before rebuilding the receiving cabin's views.
        import shutil
        stamp = "2031-06-02"
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        episode = self._birth_episode(stamp)
        episode["fluid"] = [{"motif": "rain", "statement": "我喜欢雨声。", "resonance": 0.95}]
        persona.record_interaction(self.home, "mind", episode)
        wanted = {"lineage": "fixture", "new_self_core": "我喜欢雨声。", "promoted_motifs": ["rain"]}
        root = self.home / "personas"
        here = root / "mind"
        other = self.home.parent / "peer"
        shutil.copytree(root, other / "personas")
        peer = other / "personas" / "mind"
        persona.apply_reflection(other, "mind", wanted, day=stamp)
        key, event = next(iter(self._event_objects(peer, kind="reflect").items()))
        rel = persona._event_rel(event, key)
        shutil.copyfile(peer / rel, here / rel)
        persona._git_cabin(here, "add", "--", rel)
        persona._git_cabin(here, "commit", "--quiet", "-m", "Import ordinary synthetic peer original")
        # Both local and HEAD manifests are unchanged, but originals are ahead.
        self.assertEqual((here / "cabin.json").read_bytes(), persona._git_cabin(here, "show", "HEAD:cabin.json"))
        before = self._cabin_snapshot(here)
        retry = {k: v for k, v in episode.items() if k != "fluid"}
        audition = persona.prepare_handover_audition(self.home, "mind", candidate_lineage="peer", day=stamp)
        for operation in (
            lambda: persona.record_interaction(self.home, "mind", retry),
            lambda: persona.set_owner_wishes(self.home, "mind", "rain", at=stamp),
            lambda: persona.apply_reflection(self.home, "mind", wanted, day=stamp),
            lambda: persona.resolve_handover(self.home, "mind", ticket=audition["ticket"], decision="newborn",
                                             new_persona_id="child", candidate_lineage="peer", day=stamp),
            lambda: persona.wake_cabin(self.home, "mind", lineage="fixture", at=stamp),
        ):
            with self.assertRaisesRegex(Invalid, "run persona reconcile first"):
                operation()
            self.assertEqual(self._cabin_snapshot(here), before)
            self.assertFalse((root / "child").exists())
        repaired = persona.reconcile_cabin(self.home, "mind")
        self.assertEqual(persona.record_interaction(self.home, "mind", retry)["status"], "already_recorded")
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], repaired["head_commit"])
        persona.record_interaction(self.home, "mind", {"session_id": "new", "recorded_at": stamp,
                                                      "fluid": episode["fluid"]})
        latest = persona.apply_reflection(self.home, "mind", wanted, day=stamp)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], latest["head_commit"])
        state = persona.parse((here / "cabin.json").read_bytes())
        self.assertEqual([m["sessions"] for m in state["consolidated_motifs"]], [["session-a"], ["new"]])

    def test_v2_frontier_rejects_view_ahead_of_committed_echoes(self):
        import shutil
        stamp = "2031-06-02"
        persona.create_cabin(self.home, "mind", lineage="fixture", at=stamp)
        here = self.home / "personas" / "mind"
        record = {"session_id": "one", "recorded_at": stamp,
                  "fluid": [{"motif": "rain", "statement": "我喜欢雨声。", "resonance": 0.4}]}
        persona.record_interaction(self.home, "mind", record)
        other = self.home.parent / "peer"
        shutil.copytree(here.parent, other / "personas")
        peer = other / "personas" / "mind"
        persona.record_interaction(other, "mind", {**record, "session_id": "two"})
        # Take the valid peer worktree snapshot only: the receiver's index
        # and committed frontier still represent the first session.
        added, = self._event_objects(peer).keys() - self._event_objects(here).keys()
        rel = persona._event_rel(self._event_objects(peer)[added], added)
        for name in (rel, "cabin.json", "fluid.md"):
            shutil.copyfile(peer / name, here / name)
        wanted = {"lineage": "fixture", "new_self_core": "我喜欢雨声。", "promoted_motifs": ["rain"]}
        before = self._cabin_snapshot(here)
        with self.assertRaisesRegex(Invalid, "run persona reconcile first"):
            persona.apply_reflection(self.home, "mind", wanted, day=stamp)
        self.assertEqual(self._cabin_snapshot(here), before)
        persona.reconcile_cabin(self.home, "mind")
        latest = persona.apply_reflection(self.home, "mind", wanted, day=stamp)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], latest["head_commit"])
        self.assertEqual(self._event_objects(here, kind="reflect").popitem()[1]["after"], [added])

    def test_v2_reserved_control_names_rejected_before_allocation(self):
        for name in ("policy.json", "persona.lock", "policy.json."):
            with self.subTest(name=name):
                with self.assertRaisesRegex(Invalid, "reserved persona cabin ID"):
                    persona.create_cabin(self.home, name, lineage="fixture", at="2031-06-01")
                self.assertFalse(self.home.exists())
        persona.create_cabin(self.home, "fixture", lineage="one", at="2031-06-01")
        here = self.home / "personas" / "fixture"
        aud = persona.prepare_handover_audition(self.home, "fixture", candidate_lineage="two", day="2031-06-02")
        before = self._cabin_snapshot(here)
        for rebind in (True, False):
            with self.subTest(rebind=rebind), patch.object(persona, "_read_policy_unlocked") as policy:
                with self.assertRaisesRegex(Invalid, "reserved persona cabin ID"):
                    persona.resolve_handover(self.home, "fixture", ticket=aud["ticket"], decision="newborn",
                                             candidate_lineage="two", new_persona_id="policy.json",
                                             rebind_policy=rebind, day="2031-06-02")
                policy.assert_not_called()
                self.assertFalse((here.parent / "policy.json").exists())
                self.assertEqual(self._cabin_snapshot(here), before)
        self.assertEqual(persona.get_policy(self.home)["mode"], "off")

    def test_v2_newborn_distinguishes_missing_archive_from_nondirectory(self):
        for kind in ("file", "missing"):
            with self.subTest(kind=kind):
                home = self.home / kind
                persona.create_cabin(home, "mind", lineage="one", at="2031-06-01")
                root = home / "personas"
                here = root / "mind"
                archive = here / "archive"
                archive.rename(here / "empty-fixture-dir")
                aud = persona.prepare_handover_audition(home, "mind", candidate_lineage="two", day="2031-06-02")
                def birth():
                    return persona.resolve_handover(home, "mind", ticket=aud["ticket"], decision="newborn",
                                                    new_persona_id="born", candidate_lineage="two", day="2031-06-02")
                if kind == "file":
                    archive.write_bytes(b"ordinary fixture")
                    self._assert_cabin_pre_reject_without_creation(here, root / "born", "must be a directory", birth)
                else:
                    self.assertEqual(birth()["status"], "newborn_created")
                    self.assertTrue(archive.is_dir())
                    self.assertTrue((root / "born" / "cabin.json").is_file())

    def test_v2_existing_same_event_bytes_publish_without_rewrite(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        _, cabin, _ = persona._load_cabin_unlocked(cdir.parent, "mind")
        _, rel, raw, _ = persona._prepare_cabin_event(cdir, cabin, {
            "kind": "wishes", "at": stamp, "data": {"owner_wishes": "blue"},
        })
        event_path = cdir / rel
        event_path.write_bytes(raw)
        with patch.object(persona, "_atomic_bytes", wraps=persona._atomic_bytes) as write_spy:
            changed = persona.set_owner_wishes(self.home, "mind", "blue", at=stamp)
            self.assertFalse(any(call.args and call.args[0] == event_path for call in write_spy.call_args_list))
        self.assertEqual(event_path.read_bytes(), raw)
        self.assertEqual(persona._git_cabin(cdir, "show", "HEAD:" + rel), raw)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])

    def test_v2_linear_same_score_anchors_keep_first_write_sequence_on_reconcile(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01",
                             budgets={"max_anchors": 1})
        cdir = self.home / "personas" / "mind"
        for eid in ("ep-z", "ep-a"):
            payload = self._birth_episode(stamp, eid)
            payload["episode"]["resonance"] = 0.8
            changed = persona.record_interaction(self.home, "mind", payload)
        # Equal time and salience: the newest causal write wins, not the
        # lexicographically larger episode_id. Compare FIRST replay to write.
        before = persona.build_reflect_package(self.home, "mind", day="2031-06-03")
        self.assertEqual([ep["episode_id"] for ep in before["active_anchors"]], ["ep-a"])
        view = self._cabin_snapshot(cdir)[0]
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])
        after = persona.build_reflect_package(self.home, "mind", day="2031-06-03")
        self.assertEqual(after["active_anchors"], before["active_anchors"])
        self.assertEqual(self._cabin_snapshot(cdir)[0], view)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])

    def test_v2_repeated_promotions_keep_each_history_entry_on_reconcile(self):
        persona.create_cabin(self.home, "mind", lineage="fixture", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        for i, day in enumerate(("2031-06-02", "2031-06-04")):
            persona.record_interaction(self.home, "mind", {
                "session_id": f"session-{i}", "recorded_at": day,
                "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。", "resonance": 0.95}],
            })
            changed = persona.apply_reflection(self.home, "mind", {
                "lineage": "fixture", "new_self_core": "我喜欢雨声。", "promoted_motifs": ["taste.rain"],
            }, day=day)
        cabin = persona.parse((cdir / "cabin.json").read_bytes())
        history = cabin["consolidated_motifs"]
        self.assertEqual([entry["motif"] for entry in history], ["taste.rain", "taste.rain"])
        self.assertEqual([entry["sessions"] for entry in history], [["session-0"], ["session-1"]])
        self.assertEqual([entry["promoted_at"] for entry in history], ["2031-06-02", "2031-06-04"])
        self.assertEqual(cabin["recent_fluid"], [])
        view = self._cabin_snapshot(cdir)[0]
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])
        after = persona.parse((cdir / "cabin.json").read_bytes())
        self.assertEqual(after["consolidated_motifs"], history)
        self.assertEqual(self._cabin_snapshot(cdir)[0], view)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], changed["head_commit"])

    def _assert_cabin_pre_reject_without_creation(self, existing, new_dir, error, operation):
        before = self._cabin_snapshot(existing)
        ordinary_mkdir = Path.mkdir
        with patch.object(Path, "mkdir", autospec=True, side_effect=ordinary_mkdir) as mkdir_spy:
            with patch.object(persona, "_persist_cabin_unlocked",
                              wraps=persona._persist_cabin_unlocked) as persist_spy:
                with self.assertRaisesRegex(Invalid, error):
                    operation()
                persist_spy.assert_not_called()
            self.assertFalse(any(call.args and call.args[0] == new_dir for call in mkdir_spy.call_args_list))
        self.assertFalse(new_dir.exists())
        self.assertEqual(self._cabin_snapshot(existing), before)

    def test_v2_ordinary_event_and_newborn_refuse_existing_staged_input(self):
        import shutil

        stamp = "2031-06-03T12:00:00Z"
        for kind in ("offline-event", "unrelated"):
            with self.subTest(kind=kind):
                home = self.home.parent / kind
                persona.create_cabin(home, "mind", lineage="fixture-old", at="2031-06-01")
                cdir = home / "personas" / "mind"
                if kind == "offline-event":
                    replica = home.parent / "replica"
                    shutil.copytree(home / "personas", replica / "personas")
                    persona.set_owner_wishes(replica, "mind", "remote wish", at=stamp)
                    other = replica / "personas" / "mind"
                    digest, = self._event_objects(other, kind="wishes")
                    event = self._event_objects(other)[digest]
                    rel = persona._event_rel(event, digest)
                    shutil.copy2(other / rel, cdir / rel)
                else:
                    rel = "ordinary-note.txt"
                    (cdir / rel).write_text("Synthetic unrelated note", encoding="utf-8")
                persona._git_cabin(cdir, "add", "--", rel)
                before = self._cabin_snapshot(cdir)
                with patch.object(persona, "_atomic_bytes", wraps=persona._atomic_bytes) as writer:
                    with self.assertRaisesRegex(Invalid, "requires a clean Git index"):
                        persona.set_owner_wishes(home, "mind", "local wish", at=stamp)
                    writer.assert_not_called()
                self.assertEqual(self._cabin_snapshot(cdir), before)

                aud = persona.prepare_handover_audition(
                    home, "mind", candidate_lineage="fixture-new", day=stamp)
                new_dir = home / "personas" / "born"
                self._assert_cabin_pre_reject_without_creation(
                    cdir, new_dir, "requires a clean Git index",
                    lambda: persona.resolve_handover(
                        home, "mind", ticket=aud["ticket"], decision="newborn",
                        candidate_lineage="fixture-new", new_persona_id="born", day=stamp))

    def test_v2_newborn_screens_complete_final_seal_and_root_before_creation(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        root, = self._event_objects(cdir)
        aud = persona.prepare_handover_audition(
            self.home, "mind", candidate_lineage="fixture-new", day=stamp)
        actual_screen = persona._screen_for_level
        for refused_kind in ("seal_dormant", "newborn_init"):
            with self.subTest(refused_kind=refused_kind):
                observed = []
                def check(payload, level):
                    # Every call still executes the real screen; the spy only
                    # adds a deterministic ordinary synthetic denial.
                    result = actual_screen(payload, level)
                    if type(payload) is dict and payload.get("kind") in ("seal_dormant", "newborn_init"):
                        self.assertEqual(set(payload), {"format", "persona_id", "kind", "at", "after", "data"})
                        self.assertEqual(payload["format"], "persona-event")
                        self.assertEqual(payload["after"], [root] if payload["kind"] == "seal_dormant" else [])
                        observed.append(payload["kind"])
                        if payload["kind"] == refused_kind:
                            raise Invalid("synthetic complete event refusal")
                    return result
                with patch.object(persona, "_screen_for_level", side_effect=check):
                    self._assert_cabin_pre_reject_without_creation(
                        cdir, self.home / "personas" / "born", "synthetic complete event refusal",
                        lambda: persona.resolve_handover(
                            self.home, "mind", ticket=aud["ticket"], decision="newborn",
                            candidate_lineage="fixture-new", new_persona_id="born", day=stamp))
                self.assertEqual(observed, ["seal_dormant"] if refused_kind == "seal_dormant"
                                 else ["seal_dormant", "newborn_init"])

    def test_v2_create_prepares_full_root_before_mkdir_and_allows_unstaged_wishes(self):
        stamp = "2031-06-03T12:00:00Z"
        actual_screen = persona._screen_for_level
        with patch.object(persona, "_screen_for_level", wraps=actual_screen) as screened:
            result = persona.create_cabin(self.home, "mind", lineage="fixture", at=stamp)
        cdir = self.home / "personas" / "mind"
        root, = self._event_objects(cdir).values()
        self.assertEqual(root["after"], [])
        self.assertIn(root, [call.args[0] for call in screened.call_args_list])
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], result["head_commit"])
        def check(payload, level):
            result = actual_screen(payload, level)
            if type(payload) is dict and payload.get("kind") == "init":
                self.assertEqual(payload["after"], [])
                self.assertEqual(set(payload), {"format", "persona_id", "kind", "at", "after", "data"})
                raise Invalid("synthetic init refusal")
            return result
        with patch.object(persona, "_screen_for_level", side_effect=check):
            self._assert_cabin_pre_reject_without_creation(
                cdir, self.home / "personas" / "new-mind", "synthetic init refusal",
                lambda: persona.create_cabin(self.home, "new-mind", lineage="fixture", at=stamp))
        # An unstaged explicit wishes draft remains a normal adoption, not
        # an excuse to accept unrelated staged Git changes.
        wishes = "Ordinary owner draft."
        (cdir / "owner_wishes.md").write_bytes(persona._format_wishes_md(wishes))
        result = persona.set_owner_wishes(self.home, "mind", wishes, at=stamp)
        self.assertEqual(persona.reconcile_cabin(self.home, "mind")["head_commit"], result["head_commit"])

    def test_v2_invalid_policy_refuses_before_newborn_but_no_rebind_does_not_read_it(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        policy_path = cdir.parent / "policy.json"
        persona.configure_policy(self.home, mode="global", global_persona="mind")
        invalid_policy = b'{"format":"ordinary-invalid"}'
        policy_path.write_bytes(invalid_policy)
        aud = persona.prepare_handover_audition(
            self.home, "mind", candidate_lineage="fixture-new", day=stamp)
        kwargs = dict(ticket=aud["ticket"], decision="newborn",
                      candidate_lineage="fixture-new", new_persona_id="born", day=stamp)
        self._assert_cabin_pre_reject_without_creation(
            cdir, cdir.parent / "born", "unexpected or missing fields",
            lambda: persona.resolve_handover(self.home, "mind", **kwargs))
        self.assertEqual(policy_path.read_bytes(), invalid_policy)
        with patch.object(persona, "_read_policy_unlocked",
                          side_effect=AssertionError("no-rebind must not read policy")):
            result = persona.resolve_handover(self.home, "mind", rebind_policy=False, **kwargs)
        self.assertFalse(result["policy_rebound"])
        self.assertEqual(policy_path.read_bytes(), invalid_policy)
        for pid, head in (("mind", result["dormant_head_commit"]), ("born", result["newborn_head_commit"])):
            self.assertEqual(persona.reconcile_cabin(self.home, pid)["head_commit"], head)
            self.assertEqual(persona.reconcile_cabin(self.home, pid)["head_commit"], head)

    def test_v2_prepared_rebound_policy_screen_refuses_before_dual_commit(self):
        stamp = "2031-06-03T12:00:00Z"
        persona.create_cabin(self.home, "mind", lineage="fixture-old", at="2031-06-01")
        cdir = self.home / "personas" / "mind"
        persona.configure_policy(self.home, mode="global", global_persona="mind",
                                 bind_scopes={"fixture": "mind"})
        policy_path = cdir.parent / "policy.json"
        before_policy = policy_path.read_bytes()
        aud = persona.prepare_handover_audition(
            self.home, "mind", candidate_lineage="fixture-new", day=stamp)
        actual_screen, observed = persona.screen, []
        def check(payload):
            level = actual_screen(payload)
            if (type(payload) is dict and payload.get("format") == persona.POLICY_FORMAT
                    and payload.get("global_persona") == "born"):
                self.assertEqual(payload["scope_bindings"], {"fixture": "born"})
                observed.append("prepared-policy")
                # Synthetic stricter classification only; never weaken the real screen.
                return "sensitive"
            return level
        with patch.object(persona, "screen", side_effect=check):
            self._assert_cabin_pre_reject_without_creation(
                cdir, cdir.parent / "born", "restricted identifiers in persona policy",
                lambda: persona.resolve_handover(
                    self.home, "mind", ticket=aud["ticket"], decision="newborn",
                    candidate_lineage="fixture-new", new_persona_id="born", day=stamp))
        self.assertEqual(observed, ["prepared-policy"])
        self.assertEqual(policy_path.read_bytes(), before_policy)

    def test_v2_normal_rebind_writes_exact_prepared_policy_only_after_dual_commit(self):
        stamp = "2031-06-03T12:00:00Z"
        for mode in ("global", "scoped", "no-match", "no-policy"):
            with self.subTest(mode=mode):
                home = self.home.parent / mode
                persona.create_cabin(home, "mind", lineage="fixture-old", at="2031-06-01")
                persona.create_cabin(home, "other", lineage="fixture-other", at="2031-06-01")
                cdir = home / "personas" / "mind"
                policy_path = cdir.parent / "policy.json"
                rebound = mode in ("global", "scoped")
                before_policy = None
                if mode != "no-policy":
                    bindings = {"spare": "other"}
                    if rebound:
                        bindings["fixture"] = "mind"
                    persona.configure_policy(home, mode="scoped" if mode == "no-match" else mode,
                                             global_persona="mind" if mode == "global" else None,
                                             bind_scopes=bindings, mute_scopes=["quiet"])
                    before_policy = persona.get_policy(home)
                aud = persona.prepare_handover_audition(
                    home, "mind", candidate_lineage="fixture-new", day=stamp)
                actual_persist, actual_write = persona._persist_cabin_unlocked, persona._atomic_json
                timeline = []
                def record_persist(path, *args, **kwargs):
                    result = actual_persist(path, *args, **kwargs)
                    timeline.append(path.name)
                    return result
                def record_write(path, value):
                    if path == policy_path:
                        self.assertEqual(timeline, ["born", "mind"])
                        timeline.append("policy")
                    return actual_write(path, value)
                with (patch.object(persona, "_persist_cabin_unlocked", side_effect=record_persist),
                      patch.object(persona, "_atomic_json", side_effect=record_write)):
                    result = persona.resolve_handover(
                        home, "mind", ticket=aud["ticket"], decision="newborn",
                        candidate_lineage="fixture-new", new_persona_id="born", day=stamp)
                self.assertEqual(result["policy_rebound"], rebound)
                self.assertEqual(timeline, ["born", "mind"] + (["policy"] if rebound else []))
                if mode == "no-policy":
                    self.assertFalse(policy_path.exists())
                else:
                    expected = before_policy
                    if rebound:
                        expected["scope_bindings"]["fixture"] = "born"
                        if mode == "global":
                            expected["global_persona"] = "born"
                    self.assertEqual(persona.get_policy(home), expected)
                for pid, head in (("mind", result["dormant_head_commit"]), ("born", result["newborn_head_commit"])):
                    snapshot = self._cabin_snapshot(cdir.parent / pid)[0]
                    self.assertEqual(persona.reconcile_cabin(home, pid)["head_commit"], head)
                    self.assertEqual(self._cabin_snapshot(cdir.parent / pid)[0], snapshot)
                    self.assertEqual(persona.reconcile_cabin(home, pid)["head_commit"], head)

    def test_v2_reflect_validate_promotion_in_write_and_causal_replay(self):
        # Ordinary synthetic equivalents of the same invalid Reflect input.
        # In the future-time case, the evidence exists but is not visible at at.
        cases = (
            ("empty", "2031-06-02", 0.95, [], None, "requires at least one promotable"),
            ("below", "2031-06-02", 0.4, ["taste.rain"], None, "has not reached"),
            ("future", "2031-06-05", 0.95, ["taste.rain"], None, "has not reached"),
            ("restage", "2031-06-02", 0.95, ["taste.rain"],
             [{"motif": "taste.rain", "statement": "我喜欢雨声。"}],
             "cannot be simultaneously re-staged"),
        )
        for name, evidence_day, resonance, promoted, nf, error in cases:
            with self.subTest(name=name):
                home = self.home.parent / name
                persona.create_cabin(home, "mind", lineage="fixture", at="2031-06-01")
                cdir = home / "personas" / "mind"
                persona.record_interaction(home, "mind", {
                    "session_id": "evidence", "recorded_at": evidence_day,
                    "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。",
                               "resonance": resonance}],
                })
                data = {"lineage": "fixture", "new_self_core": "我喜欢雨声。",
                        "promoted_motifs": promoted}
                if nf is not None:
                    data.update(new_fluid=nf, session_id="reflect-one")
                at = "2031-06-03"
                before = self._cabin_snapshot(cdir)
                with self.assertRaisesRegex(Invalid, error):
                    persona.apply_reflection(home, "mind", data, day=at)
                self.assertEqual(self._cabin_snapshot(cdir), before)
                _, tips = persona._persona_event_order(self._event_objects(cdir))
                reflect_hash, _ = self._write_synthetic_event(cdir, {
                    "format": "persona-event", "persona_id": "mind",
                    "kind": "reflect", "at": at, "after": tips, "data": data,
                })
                if name == "below":
                    # A later causal record would supply a second session and
                    # high resonance, but cannot retrospectively authorize this Reflect.
                    self._write_synthetic_event(cdir, {
                        "format": "persona-event", "persona_id": "mind",
                        "kind": "record", "at": "2031-06-05", "after": [reflect_hash],
                        "data": {"session_id": "later-evidence",
                                 "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。",
                                            "resonance": 0.99}]},
                    })
                before_replay = self._cabin_snapshot(cdir)
                with self.assertRaisesRegex(Invalid, error):
                    persona.reconcile_cabin(home, "mind")
                self.assertEqual(self._cabin_snapshot(cdir), before_replay)

    def test_v2_reflect_validate_same_input_shape_on_write_and_replay(self):
        base = {"lineage": "fixture", "new_self_core": "", "promoted_motifs": []}
        cases = (
            ("missing", {k: v for k, v in base.items() if k != "promoted_motifs"}),
            ("duplicates", {**base, "promoted_motifs": ["taste.rain", "taste.rain"]}),
            ("invalid-id", {**base, "promoted_motifs": ["not an id"]}),
            ("too-many", {**base, "new_fluid": [{"motif": "taste.rain"}] * 9}),
            ("not-list", {**base, "new_fluid": {"motif": "taste.rain"}}),
            ("not-object", {**base, "new_fluid": ["taste.rain"]}),
            ("invalid-fluid-id", {**base, "new_fluid": [
                {"motif": ["taste.rain"], "statement": "我喜欢雨声。"}]}),
        )
        for name, data in cases:
            with self.subTest(name=name):
                home = self.home.parent / name
                persona.create_cabin(home, "mind", lineage="fixture", at="2031-06-01")
                cdir = home / "personas" / "mind"
                before = self._cabin_snapshot(cdir)
                with self.assertRaises(Invalid):
                    persona.apply_reflection(home, "mind", data, day="2031-06-03")
                self.assertEqual(self._cabin_snapshot(cdir), before)
                root, = self._event_objects(cdir)
                self._write_synthetic_event(cdir, {
                    "format": "persona-event", "persona_id": "mind",
                    "kind": "reflect", "at": "2031-06-03", "after": [root],
                    "data": data,
                })
                before_replay = self._cabin_snapshot(cdir)
                with self.assertRaises(Invalid):
                    persona.reconcile_cabin(home, "mind")
                self.assertEqual(self._cabin_snapshot(cdir), before_replay)

    def test_v2_reflect_unrelated_concurrent_record_cannot_change_promotion(self):
        for resonance in (0.4, 0.95):
            with self.subTest(resonance=resonance):
                home = self.home.parent / ("low" if resonance < 0.9 else "high")
                persona.create_cabin(home, "mind", lineage="fixture", at="2031-06-01")
                cdir = home / "personas" / "mind"
                persona.record_interaction(home, "mind", {
                    "session_id": "rain-evidence", "recorded_at": "2031-06-02",
                    "fluid": [{"motif": "taste.rain", "statement": "我喜欢雨声。",
                               "resonance": resonance}],
                })
                _, tips = persona._persona_event_order(self._event_objects(cdir))
                data = {"lineage": "fixture", "new_self_core": "我喜欢雨声。",
                        "promoted_motifs": ["taste.rain"]}
                if resonance < 0.9:
                    before = self._cabin_snapshot(cdir)
                    with self.assertRaisesRegex(Invalid, "has not reached"):
                        persona.apply_reflection(home, "mind", data, day="2031-06-04")
                    self.assertEqual(self._cabin_snapshot(cdir), before)
                    reflect, _ = self._write_synthetic_event(cdir, {
                        "format": "persona-event", "persona_id": "mind",
                        "kind": "reflect", "at": "2031-06-04", "after": tips, "data": data,
                    })
                else:
                    persona.apply_reflection(home, "mind", data, day="2031-06-04")
                    reflect, = self._event_objects(cdir, kind="reflect")
                separate, _ = self._write_synthetic_event(cdir, {
                    "format": "persona-event", "persona_id": "mind",
                    "kind": "record", "at": "2031-06-03", "after": tips,
                    "data": {"session_id": "sun-evidence",
                             "fluid": [{"motif": "taste.sun", "statement": "我喜欢阳光。",
                                        "resonance": 0.99}]},
                })
                ordered, frontier = persona._persona_event_order(self._event_objects(cdir))
                self.assertLess(ordered.index(separate), ordered.index(reflect))
                self.assertEqual(set(frontier), {reflect, separate})
                if resonance < 0.9:
                    before = self._cabin_snapshot(cdir)
                    with self.assertRaisesRegex(Invalid, "has not reached"):
                        persona.reconcile_cabin(home, "mind")
                    self.assertEqual(self._cabin_snapshot(cdir), before)
                else:
                    rebuilt = persona.reconcile_cabin(home, "mind")
                    cabin = persona.parse((cdir / "cabin.json").read_bytes())
                    self.assertEqual(cabin["self_core"], "我喜欢雨声。")
                    self.assertEqual([(x["motif"], x["sessions"]) for x in cabin["consolidated_motifs"]],
                                     [("taste.rain", ["rain-evidence"])])
                    self.assertEqual([x["motif"] for x in cabin["recent_fluid"]], ["taste.sun"])
                    before = self._cabin_snapshot(cdir)
                    self.assertEqual(persona.reconcile_cabin(home, "mind")["head_commit"],
                                     rebuilt["head_commit"])
                    after = self._cabin_snapshot(cdir)
                    # A successful Git add may refresh index stat-cache bytes.
                    self.assertEqual((after[0], after[2]), (before[0], before[2]))

    def test_v2_create_preserve_simulated_publication_result_unknown(self):
        # A plain persistence mock models a side effect and a lost reply.
        # No actual Git commit failure, HEAD manipulation or cleanup is executed.
        for reason in ("synthetic commit outcome unknown", "synthetic HEAD reply missing"):
            with self.subTest(reason=reason):
                home = self.home.parent / reason.replace(" ", "-")
                cdir = home / "personas" / "mind"
                def simulated_publish(target, *args, **kwargs):
                    self.assertEqual(target, cdir)
                    self.assertTrue(target.is_dir())
                    (target / "synthetic-original").write_bytes(b"retained fixture")
                    (target / ".git").mkdir()
                    (target / ".git" / "synthetic-object").write_bytes(b"simulated history")
                    raise Invalid(reason)
                with (patch.object(persona, "_persist_cabin_unlocked", side_effect=simulated_publish) as persist,
                      patch.object(persona, "_cleanup_dir", create=True) as cleanup):
                    with self.assertRaises(Invalid) as caught:
                        persona.create_cabin(home, "mind", lineage="fixture", at="2031-06-01")
                persist.assert_called_once()
                cleanup.assert_not_called()
                self.assertEqual(str(caught.exception), persona._PUBLICATION_UNKNOWN)
                self.assertIn("outcome unknown", str(caught.exception))
                self.assertIn("read-only before retry", str(caught.exception))
                self.assertNotIn(reason, str(caught.exception))
                self.assertEqual((cdir / "synthetic-original").read_bytes(), b"retained fixture")
                self.assertEqual((cdir / ".git" / "synthetic-object").read_bytes(), b"simulated history")

    def test_v2_newborn_preserve_simulated_publication_result_unknown(self):
        for stage in ("newborn-commit", "newborn-reply", "old-reply", "policy"):
            with self.subTest(stage=stage):
                home = self.home.parent / stage
                persona.create_cabin(home, "mind", lineage="fixture-old", at="2031-06-01")
                persona.configure_policy(home, mode="global", global_persona="mind")
                cdir = home / "personas" / "mind"
                born_dir = cdir.parent / "born"
                policy_path = cdir.parent / "policy.json"
                old_before = self._cabin_snapshot(cdir)
                policy_before = policy_path.read_bytes()
                aud = persona.prepare_handover_audition(home, "mind",
                                                         candidate_lineage="fixture-new", day="2031-06-03")
                calls = []
                def simulated_publish(target, cabin, **kw):
                    calls.append(target)
                    self.assertTrue(target.is_dir())
                    # Simulated durable bytes only; no actual Git failure or deletion.
                    (target / "synthetic-original").write_bytes(b"retained fixture")
                    if target == born_dir:
                        (target / ".git").mkdir()
                    (target / ".git" / "synthetic-object").write_bytes(b"simulated history")
                    if ((target == born_dir and stage.startswith("newborn"))
                            or (target == cdir and stage == "old-reply")):
                        raise Invalid("synthetic publication reply not available")
                    return {**cabin, "head_commit": "a" * 40}
                def simulated_policy(path, data):
                    self.assertEqual(path, policy_path)
                    raise Invalid("synthetic policy publication reply not available")
                with (patch.object(persona, "_persist_cabin_unlocked", side_effect=simulated_publish),
                      patch.object(persona, "_atomic_json", side_effect=simulated_policy) as policy_write,
                      patch.object(persona, "_cleanup_dir", create=True) as cleanup):
                    with self.assertRaises(Invalid) as caught:
                        persona.resolve_handover(home, "mind", ticket=aud["ticket"], decision="newborn",
                                                 new_persona_id="born", candidate_lineage="fixture-new",
                                                 day="2031-06-03")
                cleanup.assert_not_called()
                self.assertEqual(str(caught.exception), persona._PUBLICATION_UNKNOWN)
                self.assertNotIn("synthetic", str(caught.exception))
                self.assertEqual(policy_path.read_bytes(), policy_before)
                old_called = not stage.startswith("newborn")
                self.assertEqual(calls, [born_dir, cdir] if old_called else [born_dir])
                if stage == "policy":
                    policy_write.assert_called_once()
                else:
                    policy_write.assert_not_called()
                for target in calls:
                    self.assertEqual((target / "synthetic-original").read_bytes(), b"retained fixture")
                    self.assertEqual((target / ".git" / "synthetic-object").read_bytes(), b"simulated history")
                after = self._cabin_snapshot(cdir)
                expected_files = dict(old_before[0])
                if old_called:
                    expected_files["synthetic-original"] = b"retained fixture"
                self.assertEqual(after, (expected_files, old_before[1], old_before[2]))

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
            proc = _run_noninteractive(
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
        # These are genuinely concurrent siblings: both timestamps and
        # kinds match, so the stable canonical event digest is the next key.
        sibling_records = []
        for path in sorted((cabin_a / "events").glob("*.json")):
            event = persona.parse(path.read_bytes())
            if event["kind"] == "record":
                sibling_records.append((persona.sha(persona.stable(event)), event["data"]["episode"]["episode_id"]))
        expected_ids = [episode_id for _, episode_id in sorted(sibling_records)]
        self.assertEqual(set(expected_ids), {"ep-desktop", "ep-laptop"})
        self.assertEqual([a["episode_id"] for a in pkg_a["active_anchors"]], expected_ids)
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
