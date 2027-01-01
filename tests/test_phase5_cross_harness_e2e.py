"""Ordinary synthetic Phase 5 acceptance, not the full physical/security matrix."""
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.accept_phase5_harnesses import AcceptanceFailure, TARGETS, _distribution, run_acceptance
from tools.build_zipapp import build


class Phase5OrdinaryTests(unittest.TestCase):
    def verify(self, result, *, mode, samples, digest):
        self.assertEqual(result["status"], "ordinary_stage_passed")
        self.assertIs(result["synthetic"], True)
        self.assertIs(result["complete_matrix"], False)
        self.assertEqual(result["real_external_harnesses"], [])
        self.assertEqual(result["model_network_calls"], 0)
        self.assertEqual(result["mode"], mode)
        self.assertEqual(result["program_sha256"], digest)
        checks = result["checks"]
        self.assertEqual(checks["ordinary_guidance"]["status"], "passed")
        self.assertEqual(checks["ordinary_guidance"]["scopes"], 2)
        self.assertEqual(checks["ordinary_guidance"]["physical_mappings"], "not_run")
        self.assertEqual(checks["current_layer1"]["status"], "passed")
        self.assertGreater(checks["current_layer1"]["lines"], 1)
        self.assertLessEqual(checks["current_layer1"]["bytes"], 7800)
        self.assertEqual(set(checks["dialect_formatters"]), set(TARGETS))
        for target in TARGETS:
            item = checks["dialect_formatters"][target]
            with self.subTest(target=target):
                self.assertEqual(item["startup_and_compact_formatter"], "passed")
                self.assertEqual(item["contract"], "internal_bridge" if target in ("dsh", "pi") else "hook_output")
                self.assertEqual(item["trusted_receiver"], "not_run")
        self.assertEqual(checks["ordinary_retrieval"],
                         {"status": "passed", "indexed_rows": 3, "local_encoder_calls": 5})
        timing = result["timings"]
        self.assertIs(timing["equivalent_output_verified"], True)
        self.assertIsNone(timing["ipc_roundtrip"])
        self.assertIsNone(timing["archive_free_fast_path"])
        for name in ("fresh_interpreter_render", "existing_client_render", "existing_client_cache_revalidation"):
            actual = timing[name]
            with self.subTest(timing=name):
                self.assertEqual(actual["samples"], samples)
                self.assertTrue(all(math.isfinite(actual[k]) for k in ("p50_ms", "p95_ms", "max_ms")))
                self.assertTrue(0 <= actual["p50_ms"] <= actual["p95_ms"] <= actual["max_ms"])
        self.assertEqual(result["wave2_components_tested"], [])
        self.assertTrue(set(result["wave2_components_detected"]) <=
                        {"anchor_extract", "local_engine", "engine_cli"})
        self.assertTrue({"F1_physical_mapping_and_unlink", "P5-2_native_ipc",
                         "worktree_generation_board_device_persona",
                         "four_stop_states_credentials_authorization", "P5-5_identity_mismatch",
                         "F4_trusted_event_source_and_capture"} <= set(result["not_run"]))
        self.assertTrue(all(v.startswith("not_run:") for v in result["not_run"].values()))

    def test_source_runs_real_ordinary_projection_and_retrieval(self):
        report = run_acceptance(samples=2)
        self.verify(report, mode="source", samples=2, digest=None)

    def test_portable_runner_outside_checkout(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        program = directory/"portable package"/"memorystrata.pyz"
        digest = build(program)
        self.assertEqual(sha256(program.read_bytes()).hexdigest(), digest)
        script = directory/"accept_phase5_harnesses.py"
        shutil.copyfile(Path(__file__).resolve().parents[1]/"tools"/script.name, script)
        # The copied tool has no neighbouring source tree and -I ignores PYTHONPATH.
        done = subprocess.run([sys.executable, "-I", str(script), "--program", str(program), "--samples", "2"],
                              cwd=directory, capture_output=True, timeout=180)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.verify(json.loads(done.stdout), mode="portable", samples=2, digest=digest)

    def test_nearest_rank_distribution_and_bounded_samples(self):
        self.assertEqual(_distribution([19_000_000, 2_000_000, 7_000_000]),
                         {"samples": 3, "p50_ms": 7., "p95_ms": 19., "max_ms": 19.})
        for count in (0, 21, True):
            with self.subTest(samples=count):
                with self.assertRaises(AcceptanceFailure):
                    run_acceptance(samples=count)


if __name__ == "__main__":
    unittest.main()
