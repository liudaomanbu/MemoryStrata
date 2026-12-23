"""Unit tests for the stdlib parallel unittest runner."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import run_tests_parallel as runner


class ParallelRunnerTests(unittest.TestCase):
    def test_discovers_and_runs_passing_modules_in_parallel(self):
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
            (tdir / "test_beta.py").write_text(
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

    def test_reports_nonzero_on_test_failure(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "tests"
            tdir.mkdir()
            (tdir / "test_fail.py").write_text(
                "import unittest\n"
                "class F(unittest.TestCase):\n"
                "    def test_bad(self): self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )
            code, results = runner.run_all(tdir, workers=1)
            self.assertEqual(code, 1)
            self.assertEqual(len(results), 1)
            self.assertFalse(results[0]["ok"])

    def test_reports_nonzero_when_no_tests_discovered(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "empty"
            tdir.mkdir()
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 1)
            self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
