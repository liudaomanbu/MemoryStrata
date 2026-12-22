"""Small ordinary synthetic cases; scale timings never gate CI."""
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
import unittest

from tools import measure_visible_recall as measure


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "measure_visible_recall.py"


class VisibleRecallContract(unittest.TestCase):
    def response(self):
        fields = measure.VALUES
        case = next(c for c in measure.CASES if c.name == "zh_phrase")
        row = {"anchor": measure.ZH, "value": fields[measure.ZH], "status": "ready",
               "evidence": [{"level": "private", "receipt": "fixture"}]}
        return case, {"status": "selected", "items": [row], "truncated": False,
                      "bytes": measure.size_of([row])}

    def test_wrong_anchor_or_missing_qualifier_fails(self):
        case, output = self.response()
        measure.validate(case, output, measure.VALUES)
        output["items"][0]["value"] = "会场在西厅"
        with self.assertRaises(measure.Mismatch) as no_condition:
            measure.validate(case, output, measure.VALUES)
        self.assertEqual(no_condition.exception.category, "complete_condition")
        output["items"][0]["anchor"] = measure.ZH_NEAR
        with self.assertRaises(measure.Mismatch) as wrong:
            measure.validate(case, output, measure.VALUES)
        self.assertEqual(wrong.exception.category, "ordered_hits")

    def test_partial_required_output_or_wrong_bytes_fails(self):
        refusal = next(c for c in measure.CASES if c.denied_budget)
        with self.assertRaises(measure.Mismatch) as partial:
            measure.validate(refusal, {"status": "budget_exceeded", "items": []}, measure.VALUES)
        self.assertEqual(partial.exception.category, "partial_required_result")
        case, output = self.response()
        output["bytes"] -= 1
        with self.assertRaises(measure.Mismatch) as size:
            measure.validate(case, output, measure.VALUES)
        self.assertEqual(size.exception.category, "item_bytes")

    def test_dropped_sample_and_budget_counter_are_not_silently_accepted(self):
        cases = [c for c in measure.CASES if c.mode == "question"]
        counters = measure.Counts()
        for case in cases[:-1]:
            counters.record(case, 1.0, len(case.expected), 30)
        with self.assertRaises(measure.Mismatch) as absent:
            counters.report("question", 1)
        self.assertEqual(absent.exception.category, "missing_metrics")
        counters.record(cases[-1], 1.0, len(cases[-1].expected), 30)
        baseline = counters.report("question", 1)
        self.assertEqual(baseline["latency_ms"], {"min": 1, "median": 1, "max": 1})
        self.assertEqual(baseline["response_bytes"]["total"], 150)
        counters.tallies["budget_refused"] = 0
        with self.assertRaises(measure.Mismatch) as under:
            counters.report("question", 1)
        self.assertEqual(under.exception.category, "incorrect_metrics")
        self.assertEqual(measure.spectrum(range(1, 21))["p95"], 19)

    @unittest.skipUnless(which("git"), "Git required")
    def test_public_run_uses_warm_session_and_installed_first_requests(self):
        run = subprocess.run([sys.executable, "-I", str(SCRIPT), "--fields", "8", "--seed", "7",
                              "--warm-samples", "1", "--cold-samples", "1"], capture_output=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, b"")
        report = json.loads(run.stdout)
        self.assertTrue(report["synthetic"] and report["cold_includes_process_start"])
        self.assertFalse(report["os_caches_cleared"])
        group, = report["groups"]
        self.assertEqual((group["visible_confirmed_fields"], group["events"], group["read_check_count"]),
                         (8, 24, 2))
        for series in ("warm_same_session", "cold_first_request"):
            for mode, expected in (("literal", (1, 3)), ("question", (3, 6))):
                m = group[series][mode]
                self.assertEqual((m["samples"], m["hits"], m["misses"], m["budget_refused"],
                                  m["mismatches"], m["truncated"], m["result_rows"]),
                                 (5, 3, 1, 1, 0, *expected))
        for phrase in ("会场", "Green Hall", "anchor", "receipt", "pin"):
            self.assertNotIn(phrase.encode(), run.stdout)

    def test_cli_refuses_external_path_inputs(self):
        run = subprocess.run([sys.executable, "-I", str(SCRIPT), "--home", "private-path"],
                             capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, b"")
        self.assertEqual(run.stderr.strip(), b"measurement refused: invalid_arguments")


if __name__ == "__main__":
    unittest.main()
