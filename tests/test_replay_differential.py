"""Fixed, disposable differential checks; fault injection exists only in tests."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
import unittest
from unittest.mock import patch

from tools import compare_replay_views as differential

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "compare_replay_views.py"


@unittest.skipUnless(which("git"), "Git required")
class ReplayDifferentialTest(unittest.TestCase):
    def test_public_entry_with_two_real_seeded_sequences(self):
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), "--seeds", "7", "13"],
                             capture_output=True, timeout=180)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stderr, b"")
        result = json.loads(out.stdout)
        self.assertEqual((result["status"], result["synthetic"]), ("matched", True))
        self.assertEqual(result["query_orders"], 2)
        self.assertEqual(result["unrelated_orders"], 2)
        self.assertEqual([r["seed"] for r in result["runs"]], [7, 13])
        for row in result["runs"]:
            self.assertEqual((row["publications"], row["events"], row["differences"]), (9, 18, 0))
            self.assertEqual(row["comparisons"], {"current": 63, "historical": 44, "live_pin": 6,
                                  "revoked": 3, "stale_pin": 8, "unrelated": 27, "warm_reuse": 9})
        self.assertTrue(all(v not in out.stdout for v in
                            (b"amber", b"evidence", b"reader", b"correction-source", b"tmp")))

    def capture_cli(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = differential.main(["--seeds", "7"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        return json.loads(stderr.getvalue())

    def test_skipping_the_same_day_correction_cannot_pass(self):
        read = differential.read_warm

        def missed_correction(reader, anchor, day, known_at):
            observed = read(reader, anchor, day, known_at)
            if known_at is None and observed.get("value") == "amber":
                return {**observed, "value": "green"}
            return observed

        with patch.object(differential, "read_warm", side_effect=missed_correction):
            report = self.capture_cli()
        self.assertEqual(report, {"status": "mismatch", "seed": 7,
                                  "step": "corrected", "difference": "value"})

    def test_reusing_an_old_value_during_new_pending_intake_fails(self):
        read = differential.read_warm

        def stale_value(reader, anchor, day, known_at):
            observed = read(reader, anchor, day, known_at)
            if observed.get("status") == "pending" and known_at is None:
                return {**observed, "value": "blue"}
            return observed

        with patch.object(differential, "read_warm", side_effect=stale_value):
            report = self.capture_cli()
        self.assertEqual(report, {"status": "mismatch", "seed": 7,
                                  "step": "late-intake", "difference": "pending_redaction"})

    def test_missing_a_phase_or_colliding_publication_times_cannot_pass(self):
        plan = differential.plan

        def missing(rng):
            return [p for p in plan(rng) if p.name != "corrected"]

        with patch.object(differential, "plan", side_effect=missing):
            self.assertEqual(self.capture_cli(), {"status": "mismatch", "seed": 7, "step": "plan",
                                                 "difference": "missing_required_phase"})

        def collision(rng):
            phases = plan(rng)
            phases[1].events[-1]["at"] = phases[0].events[-1]["at"]
            return phases

        with patch.object(differential, "plan", side_effect=collision):
            self.assertEqual(self.capture_cli(), {"status": "mismatch", "seed": 7, "step": "late-intake",
                                                 "difference": "publication_identity"})

    def test_no_existing_input_parameter(self):
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), "--home", "unrelated-path"],
                             capture_output=True, timeout=30)
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, b"")
        self.assertEqual(out.stderr.strip(), b"comparison refused: invalid_arguments")


if __name__ == "__main__":
    unittest.main()
