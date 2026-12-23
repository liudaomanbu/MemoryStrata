"""Human console wiring, temporary stores and ordinary synthetic materials only."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import redact
from memorystrata.console import Console
from memorystrata.workspace import Workspace, default_config

LITERAL = "SYNTHETIC-VIOLET-UNIT"
TEXT = "Synthetic source phrase: " + LITERAL + " retained context"


@unittest.skipUnless(which("git"), "requires git")
class ConsoleRedaction(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))/"vault"
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        self.w = Workspace.create(self.root, cfg)
        self.capture("note", "unit", TEXT, 0)
        self.capture("sibling", "other", "Synthetic sibling text only", 1)
        self.output = []

    def capture(self, receipt, scope, content, version):
        self.w.owner("private", [{"id": receipt, "at": "2020-01-01T00:00:00Z",
            "scope": scope, "op": "capture", "data": {"origin": "fixture", "edition": "v1",
            "targets": ["colour"], "text": content}}], expected=version)

    def files(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def console(self, *answers, secret=None):
        stream = iter(answers)
        return Console(self.w, "unit", ask=lambda _: next(stream), say=self.output.append,
                       secret=secret or (lambda _: LITERAL))

    def no_body(self):
        output = "\n".join(self.output)
        for value in (LITERAL, TEXT, "Synthetic sibling text only", "retained context"):
            self.assertNotIn(value, output)

    def test_cancel_never_invokes_redaction_or_changes_workspace(self):
        files = self.files()
        c = self.console("11", "1", "note", "2", "1", "no", "11", "2", "")
        with patch.object(redact, "emergency_redact", side_effect=AssertionError):
            c.loop()
        self.assertIsNone(c._redaction)
        self.assertIn("其他会话和备份状态未知", "\n".join(self.output))
        self.assertEqual(self.files(), files)
        self.no_body()

    def test_confirm_redacts_copy_and_verifies_tombstone_on_restore(self):
        files = self.files()
        c = self.console("11", "1", "note", "2", "1", "YES", "11", "2", "")
        apply = redact.apply_before_restore
        with patch.object(redact, "apply_before_restore", wraps=apply) as restore:
            c.loop()
        restore.assert_called_once()
        source, manifest, rules = restore.call_args.args
        cleaned = c._redaction[2]
        self.assertEqual(source.records[0].content, TEXT)
        self.assertEqual(cleaned.records[0].content, TEXT.replace(LITERAL, "<REDACTED_CUSTOM_SECRET>"))
        self.assertEqual(manifest["revision"], source.revision)
        older = redact.Snapshot("unit", "earlier",
            (redact.Record("note", "original", (), "older " + LITERAL),))
        self.assertEqual(apply(older, manifest, rules, **restore.call_args.kwargs)
                         .records[0].content, "older <REDACTED_CUSTOM_SECRET>")
        self.assertIn("已核验 1 处角色墓碑", "\n".join(self.output))
        self.assertEqual(self.files(), files)
        self.no_body()

    def test_unavailable_original_is_pending_without_fallback(self):
        for receipt in ("absent", "sibling"):
            self.output.clear()
            files = self.files()
            c = self.console("11", "1", receipt, "", secret=lambda _: self.fail("no literal needed"))
            c.loop()
            self.assertIn("待核：未能核验原件、授权或清单", "\n".join(self.output))
            self.assertIsNone(c._redaction)
            self.assertEqual(self.files(), files)
            self.no_body()

    def test_changed_publication_or_authority_while_confirming_refuses(self):
        for operation in ("publish", "rotate"):
            with self.subTest(operation=operation):
                c = self.console("1", "note", "2", "1", "YES")
                previous = c.ask
                def before_reply(prompt):
                    if "YES" in prompt:
                        if operation == "publish":
                            self.capture("next", "unit", "synthetic next", 2)
                        else:
                            self.w.rotate_context("unit")
                    return previous(prompt)
                c.ask = before_reply
                with patch.object(redact, "emergency_redact", side_effect=AssertionError):
                    c.redaction()
                self.assertIsNone(c._redaction)
                self.assertIn("待核：", "\n".join(self.output))
                self.no_body()

    def test_tombstone_cannot_be_overwritten_or_reused_after_new_head(self):
        c = self.console("1", "note", "2", "1", "YES", "1", "2")
        c.redaction()
        initial = c._redaction
        self.assertIsNotNone(initial)
        c.redaction()
        self.assertIs(c._redaction, initial)
        self.capture("next", "unit", "synthetic next", 2)
        self.output.clear()
        c.redaction()
        self.assertIn("待核：", "\n".join(self.output))
        self.assertNotIn("已核验 1 处角色墓碑", "\n".join(self.output))
        self.no_body()

    def test_no_match_or_unverified_manifest_never_announces_success(self):
        files = self.files()
        c = self.console("1", "note", "2", "1", "YES", secret=lambda _: "SYNTHETIC-NOT-PRESENT")
        c.redaction()
        self.assertIsNone(c._redaction)
        self.assertIn("待核：", "\n".join(self.output))
        c = self.console("1", "note", "2", "1", "YES", "2")
        c.redaction()
        self.assertIsNotNone(c._redaction)
        self.output.clear()
        with patch.object(redact, "verify_manifest", side_effect=OSError("synthetic unavailable")):
            c.redaction()
        self.assertIn("待核：", "\n".join(self.output))
        self.assertNotIn("已核验 1 处角色墓碑", "\n".join(self.output))
        self.assertEqual(self.files(), files)
        self.no_body()

    def test_new_console_does_not_adopt_a_prior_session_claim(self):
        c = self.console("1", "note", "2", "1", "YES")
        c.redaction()
        self.assertIsNotNone(c._redaction)
        self.output.clear()
        new = self.console("2")
        new.redaction()
        self.assertIsNone(new._redaction)
        self.assertIn("其他会话和备份状态未知", "\n".join(self.output))
        self.no_body()
