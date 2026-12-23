"""Unit tests for the stdlib parallel unittest runner."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import run_tests_parallel as runner


class ParallelRunnerTests(unittest.TestCase):
    def test_discovers_test_star_and_runs_passing_modules_in_parallel(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "tests"
            tdir.mkdir()
            (tdir / "test_alpha.py").write_text(
                "import unittest\n"
                "class A(unittest.TestCase):\n"
                "    def test_one(self): self.assertEqual(1 + 1, 2)\n"
                "    @unittest.skip('demo skip')\n"
                "    def test_two(self): pass\n",
                encoding="utf-8",
            )
            # Matches default unittest discover pattern `test*.py` without underscore.
            (tdir / "testbeta.py").write_text(
                "import unittest\n"
                "class B(unittest.TestCase):\n"
                "    def test_three(self): self.assertTrue(True)\n",
                encoding="utf-8",
            )
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 0)
            self.assertEqual(len(results), 2)
            self.assertEqual(sum(r["ran"] for r in results), 3)
            self.assertEqual(sum(r["skipped"] for r in results), 1)
            self.assertTrue(all(r["ok"] for r in results))

    def test_nested_unittest_output_does_not_corrupt_outer_counts(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "tests"
            tdir.mkdir()
            (tdir / "test_nested.py").write_text(
                "import unittest\n"
                "class N(unittest.TestCase):\n"
                "    def test_prints_fake_summary(self):\n"
                "        print('Ran 99 tests in 0.001s')\n"
                "        print('OK (skipped=7)')\n"
                "        print('中文输出验证')\n",
                encoding="utf-8",
            )
            # Emulate a non-UTF-8 inherited worker stream on any platform.
            with patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252"}):
                code, results = runner.run_all(tdir, workers=1)
            self.assertEqual(code, 0)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["ran"], 1)
            self.assertEqual(results[0]["skipped"], 0)
            self.assertTrue(results[0]["ok"])
            self.assertIn("中文输出验证", results[0]["output"].splitlines())

    def test_reports_nonzero_on_test_failure_and_error(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "tests"
            tdir.mkdir()
            (tdir / "test_fail.py").write_text(
                "import unittest\n"
                "class F(unittest.TestCase):\n"
                "    def test_bad(self): self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )
            (tdir / "test_boom.py").write_text(
                "import unittest\n"
                "class E(unittest.TestCase):\n"
                "    def test_err(self): raise RuntimeError('boom')\n",
                encoding="utf-8",
            )
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 1)
            self.assertEqual(len(results), 2)
            self.assertTrue(all(not r["ok"] for r in results))
            self.assertEqual(sum(r["ran"] for r in results), 2)

    def test_reports_nonzero_on_zero_test_file_and_import_error(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "tests"
            tdir.mkdir()
            (tdir / "test_empty.py").write_text("X = 1\n", encoding="utf-8")
            (tdir / "test_broken.py").write_text("import nonexistent_pkg_xyz\n", encoding="utf-8")
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 1)
            by_name = {Path(r["file"]).name: r for r in results}
            self.assertFalse(by_name["test_empty.py"]["ok"])
            self.assertEqual(by_name["test_empty.py"]["ran"], 0)
            self.assertFalse(by_name["test_broken.py"]["ok"])

    def test_worker_launch_error_remains_a_named_file_failure(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            (tdir / "test_worker.py").touch()
            with patch.object(runner.subprocess, "run", side_effect=FileNotFoundError):
                code, results = runner.run_all(tdir, workers=1)
            self.assertEqual(code, 1)
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0]["ok"])
            self.assertIsNone(results[0]["returncode"])
            self.assertEqual(Path(results[0]["file"]).name, "test_worker.py")
            self.assertIn("worker launch failed", results[0]["output"])

    def test_missing_or_malformed_worker_result_is_a_named_file_failure(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            (tdir / "test_worker.py").touch()
            for payload, expected in (
                (None, "file is missing"),
                ("{", "invalid JSON"),
                ("[]", "invalid field types"),
                ('{"ran": "invalid", "skipped": 0, "ok": true}', "invalid field types"),
            ):
                with self.subTest(payload=payload):
                    def fake_worker(cmd, **kwargs):
                        if payload is not None:
                            Path(cmd[-1]).write_text(payload, encoding="utf-8")
                        return subprocess.CompletedProcess(cmd, 0, stdout="child finished")

                    with patch.object(runner.subprocess, "run", side_effect=fake_worker):
                        code, results = runner.run_all(tdir, workers=1)
                    self.assertEqual(code, 1)
                    self.assertEqual(len(results), 1)
                    self.assertFalse(results[0]["ok"])
                    self.assertEqual(results[0]["ran"], 0)
                    self.assertEqual(Path(results[0]["file"]).name, "test_worker.py")
                    self.assertIn(expected, results[0]["output"])

    def test_reports_nonzero_when_no_tests_discovered(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "empty"
            tdir.mkdir()
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 1)
            self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
