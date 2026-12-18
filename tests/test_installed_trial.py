import json
from pathlib import Path
from shutil import which
import subprocess
import sys
import unittest


@unittest.skipUnless(which("git"), "project acceptance needs Git")
class InstalledTrial(unittest.TestCase):
    def test_read_write_external_project(self):
        script = Path(__file__).resolve().parents[1]/"tools"/"accept_project.py"
        reply = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, timeout=360)
        self.assertEqual(reply.returncode, 0, reply.stderr.decode("utf-8", errors="replace")[-2000:])
        report = json.loads(reply.stdout)
        self.assertEqual(report["result"], "passed")
        self.assertTrue(report["synthetic"])
        self.assertEqual(report["source"], "markdown-git")
        self.assertEqual(report["unsettled_receipts"], 0)
        self.assertGreaterEqual(report["manual_decisions"], 5)
        self.assertIn("owner_markdown_correction", report["checks"])
        self.assertIn("portable_json_and_toml_launch", report["checks"])
        self.assertIn("file_admission_and_worker_rescan", report["checks"])
        self.assertIn("business_project_unchanged", report["checks"])
        self.assertIn("fresh_reader_change_guard", report["checks"])
        self.assertIn("question_navigation", report["checks"])
        self.assertIn("declared_condition_preserved", report["checks"])
        self.assertIn("calibrated_promotion_and_recompute", report["checks"])
        self.assertIn("selected_batch_atomic_and_read_only", report["checks"])
        self.assertIn("unknown_date_value_review_cross_session", report["checks"])
        self.assertIn("exact_effective_second_and_separate_knowledge",report["checks"])
        self.assertIn("revoke_backup_paused_restore_resume", report["checks"])
