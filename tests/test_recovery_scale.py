"""Small, synthetic checks; the default 103/1000 measurements stay out of CI."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import measure_recovery

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "measure_recovery.py"


class RecoveryScaleTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.scratch = self.temp / "measurement-only"
        self.scratch.mkdir()

    def call(self, *args):
        env = dict(os.environ, TMPDIR=str(self.scratch), TEMP=str(self.scratch), TMP=str(self.scratch))
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args],
                              capture_output=True, timeout=90, cwd=self.temp, env=env)

    @unittest.skipUnless(which("git"), "Git required")
    def test_fresh_installed_runs_and_missing_member_are_separate(self):
        proc = self.call("--originals", "3", "5", "--samples", "2")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["synthetic"] and result["includes_fresh_process_startup"])
        self.assertFalse(result["os_caches_cleared"])
        self.assertEqual(result["reserved_originals_per_sample"], 1)
        self.assertGreaterEqual(result["build_ms"], 0)
        self.assertEqual(result["negative_control"], {
            "status": "missing_member_refused", "restore_exit_code": 1})
        self.assertEqual([(g["originals"], g["events"], g["successes"]) for g in result["groups"]],
                         [(3, 7, 2), (5, 11, 2)])
        for group in result["groups"]:
            self.assertGreater(group["archive_bytes"]["min"], 0)
            self.assertEqual(set(group["timings_ms"]),
                             {"seed_ms", "kit_ms", "backup_ms", "restore_ms", "verify_ms"})
            for band in [group["archive_bytes"], *group["timings_ms"].values()]:
                self.assertLessEqual(0, band["min"])
                self.assertLessEqual(band["min"], band["median"])
                self.assertLessEqual(band["median"], band["max"])
        self.assertTrue(all(v not in proc.stdout for v in
                            (b"measurement-only", b"owner-draft", b"Fictional", b"policy.bundle")))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_refuse_external_paths_and_unbounded_work(self):
        for args, diagnostic in [
            (("--archive", "private-do-not-echo"), b"invalid_arguments"),
            (("--originals", "2"), b"measurement_limits"),
            (("--originals", "10001"), b"measurement_limits"),
            (("--samples", "0"), b"measurement_limits"),
            (("--originals", "3", "3"), b"measurement_limits"),
        ]:
            with self.subTest(args=args):
                proc = self.call(*args)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, b"")
                self.assertIn(diagnostic, proc.stderr)
                self.assertNotIn(b"private-do-not-echo", proc.stderr)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_failure_never_emits_partial_success_and_cleans_directories(self):
        def fail_negative(root, program, originals, *, missing_member=False):
            (root / "synthetic").write_text("fixture", encoding="utf-8")
            if missing_member:
                raise measure_recovery.MeasurementError("missing_member_not_refused")
            return {"originals": originals, "events": 2 * originals + 1, "archive_bytes": 3,
                    **dict.fromkeys(("seed_ms", "kit_ms", "backup_ms", "restore_ms", "verify_ms"), 2)}

        out, err = io.StringIO(), io.StringIO()
        with (patch.object(tempfile, "tempdir", str(self.scratch)),
              patch.object(measure_recovery, "one_sample", side_effect=fail_negative),
              redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(measure_recovery.main(["--originals", "3", "--samples", "1"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().strip(), "measurement refused: missing_member_not_refused")
        self.assertEqual(list(self.scratch.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
