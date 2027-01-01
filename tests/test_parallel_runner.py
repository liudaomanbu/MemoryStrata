"""Unit tests for the stdlib parallel unittest runner."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO, TextIOWrapper
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch, sentinel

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
            self.assertTrue(all(r["ok"] and r["complete"] and r["reason"] is None
                                for r in results))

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
            self.assertTrue(all(not r["ok"] and r["complete"] and r["reason"] == "test_failed"
                                for r in results))
            self.assertTrue(all(r["returncode"] == 1 for r in results))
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
            self.assertFalse(results[0]["complete"])
            self.assertEqual(results[0]["reason"], "launch_error")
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
                        kwargs["stdout"].write(b"child finished")
                        return subprocess.CompletedProcess(cmd, 0)

                    with patch.object(runner.subprocess, "run", side_effect=fake_worker):
                        code, results = runner.run_all(tdir, workers=1)
                    self.assertEqual(code, 1)
                    self.assertEqual(len(results), 1)
                    self.assertFalse(results[0]["ok"])
                    self.assertEqual(results[0]["ran"], 0)
                    self.assertEqual(results[0]["returncode"], 0)
                    self.assertFalse(results[0]["complete"])
                    self.assertEqual(results[0]["reason"], "invalid_result")
                    self.assertEqual(Path(results[0]["file"]).name, "test_worker.py")
                    self.assertIn(expected, results[0]["output"])

    def test_parent_display_preserves_encodable_text_and_worker_results(self):
        root = Path("café_合成")
        path = root / "test_好.py"
        output = "café 成功\n下一行"
        record = dict(file=path.as_posix(), output=output, ok=True, complete=True,
                      returncode=0, ran=2, skipped=1, reason=None, elapsed=1.0)
        for encoding, verbose in (("cp1252", True), ("ascii", False), ("utf-8", True)):
            with self.subTest(encoding=encoding, verbose=verbose):
                data = BytesIO()
                with (TextIOWrapper(data, encoding=encoding, errors="strict", newline="\n") as out,
                      redirect_stdout(out),
                      patch.object(runner, "discover_test_files", return_value=[path]),
                      patch.object(runner, "run_one_file", return_value=record),
                      patch.object(runner.time, "monotonic", return_value=0)):
                    code, results = runner.run_all(root, workers=1, verbose=verbose)
                    expected = (f"Running 1 test files under {root} with 1 workers...\n"
                                f"[PASS] {path.as_posix()} (2 tests, skipped=1, 1.0s)\n"
                                + (output + "\n" if verbose else "")
                                + "\nSummary: 1/1 files passed, 2 tests ran, 1 skipped "
                                  "in 0.0s wall (1.0s cumulative).\n")
                    self.assertEqual(data.getvalue(), expected.encode(encoding, "backslashreplace"))
                self.assertEqual(code, 0)
                self.assertEqual([r["output"] for r in results], [output])

    def test_strict_stderr_reports_complete_and_incomplete_without_mutation(self):
        paths = [Path("test_失败.py"), Path("test_超时.py")]
        records = {
            paths[0]: dict(file=paths[0].as_posix(), output="café 诊断", ok=False, complete=True,
                           returncode=1, ran=3, skipped=1, reason="test_failed", elapsed=1.0),
            paths[1]: dict(file=paths[1].as_posix(), output="超时", ok=False, complete=False,
                           returncode=None, ran=0, skipped=0, reason="timeout", elapsed=2.0),
        }
        data, out = BytesIO(), StringIO()
        with (TextIOWrapper(data, encoding="cp1252", errors="strict", newline="\n") as err,
              redirect_stderr(err), redirect_stdout(out),
              patch.object(runner, "discover_test_files", return_value=paths),
              patch.object(runner, "run_one_file", side_effect=lambda p, *a, **kw: records[p])):
            code, results = runner.run_all(Path("."), workers=2)
            err.flush()
            expected = ("\n=== FAILED TEST FILES ===\n"
                        "\n--- test_失败.py (exit=1, ran=3, reason=test_failed) ---\ncafé 诊断\n"
                        "\n--- test_超时.py (exit=None, ran=unknown, reason=timeout) ---\n超时\n")
            self.assertEqual(data.getvalue(), expected.encode("cp1252", "backslashreplace"))
        self.assertEqual(code, 1)
        self.assertEqual({r["file"]: r["output"] for r in results},
                         {paths[0].as_posix(): "café 诊断", paths[1].as_posix(): "超时"})
        self.assertIn("0/2 files passed, 3 tests ran, 1 skipped (verified final counts only)",
                      out.getvalue())
        self.assertIn("Incomplete files (unknown counts): 1.", out.getvalue())

    def test_empty_discovery_on_strict_stream_and_unrelated_io_errors(self):
        root = Path("空")
        data = BytesIO()
        with (patch.object(runner, "discover_test_files", return_value=[]),
              TextIOWrapper(data, encoding="ascii", errors="strict", newline="\n") as err,
              redirect_stderr(err)):
            self.assertEqual(runner.run_all(root), (1, []))
            err.flush()
            self.assertEqual(data.getvalue(), b"No test files matching 'test*.py' found under \\u7a7a\n")
        for error in (OSError("synthetic I/O error"), BrokenPipeError("synthetic closed pipe")):
            with (self.subTest(error=type(error)), patch("sys.stderr") as err,
                  patch.object(runner, "discover_test_files", return_value=[])):
                err.write.side_effect = error
                with self.assertRaises(type(error)) as failure:
                    runner.run_all(root)
                self.assertIs(failure.exception, error)

    @staticmethod
    def _successful_worker(cmd, stream):
        stream.write("普通文件正确完成".encode("utf-8"))
        Path(cmd[-1]).write_text(json.dumps({
            "ran": 2, "skipped": 1, "failures": 0, "errors": 0,
            "expected_failures": 0, "unexpected_successes": 0, "ok": True,
        }), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    def test_worker_window_flag_preserves_arguments_and_results_by_platform(self):
        # Replace only the runner's platform view. No real Windows process,
        # window, timeout or descendant probe is involved.
        for name, flags in (("posix", {}), ("nt", {"creationflags": sentinel.no_window})):
            for outcome, expected in (
                ("success", (0, True, True, None, 2, 1)),
                ("failed", (1, False, True, "test_failed", 2, 1)),
                ("timeout", (None, False, False, "timeout", 0, 0)),
                ("launch", (None, False, False, "launch_error", 0, 0)),
            ):
                with self.subTest(platform=name, outcome=outcome), TemporaryDirectory() as root:
                    base = Path(root)
                    file = base / "test_fixture.py"
                    platform = SimpleNamespace(name=name, environ={"FIXTURE_ENV": "ordinary"},
                                               SEEK_END=os.SEEK_END)
                    expected_cmd = ["fixture-python", "-m", "tools.run_tests_parallel",
                                    "--worker", "--start-dir", str(base),
                                    "--top-level-dir", str(base), "--pattern", file.name,
                                    "--result-file", str(base / "result_0.json")]

                    def fake_worker(command, **kwargs):
                        self.assertEqual(command, expected_cmd)
                        stream = kwargs["stdout"]
                        self.assertTrue(stream.writable())
                        self.assertEqual(kwargs, {
                            "stdout": stream, "stderr": subprocess.STDOUT, "timeout": 12.5,
                            "env": {"FIXTURE_ENV": "ordinary", "PYTHONIOENCODING": "utf-8"},
                            **flags,
                        })
                        if outcome == "timeout":
                            raise subprocess.TimeoutExpired(command, 12.5, output=b"partial")
                        if outcome == "launch":
                            raise OSError("fixture launch error")
                        stream.write("普通输出".encode("utf-8"))
                        ok = outcome == "success"
                        (base / "result_0.json").write_text(json.dumps({
                            "ran": 2, "skipped": 1, "failures": int(not ok), "errors": 0,
                            "expected_failures": 0, "unexpected_successes": 0, "ok": ok,
                        }), encoding="utf-8")
                        return subprocess.CompletedProcess(command, int(not ok))

                    with (patch.object(runner, "os", platform),
                          patch.object(subprocess, "CREATE_NO_WINDOW", sentinel.no_window, create=True),
                          patch.object(subprocess, "run", side_effect=fake_worker) as run):
                        result = runner.run_one_file(file, base, base, 0,
                                                     python_exe="fixture-python", timeout=12.5)
                    self.assertEqual(run.call_count, 1)
                    self.assertEqual(tuple(result[key] for key in
                                          ("returncode", "ok", "complete", "reason", "ran", "skipped")),
                                     expected)
                    self.assertEqual(result["file"], file.as_posix())
                    self.assertGreaterEqual(result["elapsed"], 0)
                    if outcome in ("success", "failed"):
                        self.assertIn("普通输出", result["output"])
                    elif outcome == "timeout":
                        self.assertIn("partial", result["output"])
                    else:
                        self.assertIn("worker launch failed", result["output"])

    def test_timeout_bytes_is_incomplete_and_other_file_still_finishes(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            (tdir / "test_slow.py").touch()
            (tdir / "test_normal.py").touch()

            def fake_worker(cmd, **kwargs):
                self.assertEqual(kwargs["timeout"], 12.5)
                self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
                self.assertEqual(kwargs["env"]["PYTHONIOENCODING"], "utf-8")
                self.assertTrue(kwargs["stdout"].writable())
                if "test_slow.py" in cmd:
                    # Even a completed-looking JSON cannot validate a timed-out
                    # subprocess. This is a normal mocked worker, not a deadlock.
                    Path(cmd[-1]).write_text(json.dumps({
                        "ran": 99, "skipped": 7, "failures": 0, "errors": 0,
                        "expected_failures": 0, "unexpected_successes": 0, "ok": True,
                    }), encoding="utf-8")
                    raise subprocess.TimeoutExpired(cmd, 12.5,
                                                    output="中文超时".encode("utf-8"))
                return self._successful_worker(cmd, kwargs["stdout"])

            out, err = StringIO(), StringIO()
            with patch.object(runner.subprocess, "run", side_effect=fake_worker) as run:
                with redirect_stdout(out), redirect_stderr(err):
                    code, results = runner.run_all(tdir, workers=2, timeout=12.5)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(code, 1)
            self.assertEqual(len(results), 2)
            by_name = {Path(r["file"]).name: r for r in results}
            timed_out = by_name["test_slow.py"]
            self.assertFalse(timed_out["ok"])
            self.assertFalse(timed_out["complete"])
            self.assertEqual(timed_out["reason"], "timeout")
            self.assertIsNone(timed_out["returncode"])
            self.assertEqual((timed_out["ran"], timed_out["skipped"]), (0, 0))
            self.assertGreaterEqual(timed_out["elapsed"], 0)
            self.assertIn("中文超时", timed_out["output"])
            self.assertIn("descendant-tree", timed_out["output"])
            normal = by_name["test_normal.py"]
            self.assertTrue(normal["ok"] and normal["complete"])
            self.assertEqual((normal["ran"], normal["skipped"]), (2, 1))
            self.assertEqual(normal["returncode"], 0)
            self.assertIn("普通文件正确完成", normal["output"])
            self.assertIn("counts unavailable, timeout", out.getvalue())
            self.assertIn("1/2 files passed, 2 tests ran, 1 skipped", out.getvalue())
            self.assertIn("(verified final counts only)", out.getvalue())
            self.assertIn("Incomplete files (unknown counts): 1.", out.getvalue())
            self.assertIn("ran=unknown", err.getvalue())

    def test_timeout_reads_bounded_file_diagnostics_without_pipe(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            file = tdir / "test_slow.py"
            file.touch()

            def fake_worker(cmd, **kwargs):
                self.assertEqual(kwargs["timeout"], runner.DEFAULT_TIMEOUT)
                stream = kwargs["stdout"]
                stream.write("首段中文\n".encode("utf-8"))
                stream.write(b"x" * (runner.MAX_OUTPUT_BYTES * 2))
                stream.write("\n尾段中文".encode("utf-8"))
                raise subprocess.TimeoutExpired(cmd, runner.DEFAULT_TIMEOUT,
                                                output=b"not duplicated")

            with patch.object(runner.subprocess, "run", side_effect=fake_worker) as run:
                result = runner.run_one_file(file, tdir, tdir, 0)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(result["reason"], "timeout")
            self.assertFalse(result["complete"])
            self.assertIn("首段中文", result["output"])
            self.assertIn("尾段中文", result["output"])
            self.assertIn("[worker output truncated]", result["output"])
            self.assertNotIn("not duplicated", result["output"])
            self.assertLessEqual(len(result["output"].encode("utf-8")),
                                 runner.MAX_OUTPUT_BYTES + 200)

    def test_unexpected_worker_exception_is_named_and_other_file_finishes(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            (tdir / "test_error.py").touch()
            (tdir / "test_normal.py").touch()

            def fake_worker(cmd, **kwargs):
                if "test_error.py" in cmd:
                    raise RuntimeError("ordinary mocked exception")
                return self._successful_worker(cmd, kwargs["stdout"])

            with patch.object(runner.subprocess, "run", side_effect=fake_worker) as run:
                code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(code, 1)
            self.assertEqual(len(results), 2)
            by_name = {Path(r["file"]).name: r for r in results}
            error = by_name["test_error.py"]
            self.assertFalse(error["ok"])
            self.assertFalse(error["complete"])
            self.assertEqual(error["reason"], "worker_error")
            self.assertIsNone(error["returncode"])
            self.assertGreaterEqual(error["elapsed"], 0)
            self.assertIn("worker execution failed (RuntimeError)", error["output"])
            self.assertTrue(by_name["test_normal.py"]["ok"])

    def test_diagnostic_error_preserves_observed_exit_and_timeout_state(self):
        with TemporaryDirectory() as root:
            tdir = Path(root)
            file = tdir / "test_normal.py"
            file.touch()

            def fake_worker(cmd, **kwargs):
                return self._successful_worker(cmd, kwargs["stdout"])

            with patch.object(runner, "_read_output", side_effect=OSError):
                with patch.object(runner.subprocess, "run", side_effect=fake_worker):
                    normal = runner.run_one_file(file, tdir, tdir, 0)
                timeout = subprocess.TimeoutExpired(["mock"], 1.0, output=b"partial")
                with patch.object(runner.subprocess, "run", side_effect=timeout):
                    expired = runner.run_one_file(file, tdir, tdir, 1, timeout=1.0)
            self.assertEqual(normal["returncode"], 0)
            self.assertTrue(normal["complete"])
            self.assertFalse(normal["ok"])
            self.assertEqual(normal["reason"], "diagnostic_error")
            self.assertIn("diagnostic read failed", normal["output"])
            self.assertIsNone(expired["returncode"])
            self.assertFalse(expired["ok"] or expired["complete"])
            self.assertEqual(expired["reason"], "timeout")
            self.assertIn("partial", expired["output"])
            self.assertIn("diagnostic read failed", expired["output"])

    def test_timeout_configuration_rejects_invalid_values_before_launch(self):
        for value in ("0", "-1", "nan", "inf", "-inf", "abc"):
            with self.subTest(value=value):
                with patch.object(runner.subprocess, "run") as run:
                    with redirect_stderr(StringIO()):
                        with self.assertRaises(SystemExit) as raised:
                            runner.main([f"--timeout={value}"])
                    self.assertEqual(raised.exception.code, 2)
                run.assert_not_called()
                with self.assertRaises(ValueError):
                    runner.run_all(Path("."), timeout=value)
        for value in (True, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                runner.run_all(Path("."), timeout=value)
        with patch.object(runner, "run_all", return_value=(0, [])) as run:
            self.assertEqual(runner.main(["--timeout", "12.5"]), 0)
        self.assertEqual(run.call_args.kwargs["timeout"], 12.5)

    def test_reports_nonzero_when_no_tests_discovered(self):
        with TemporaryDirectory() as root:
            tdir = Path(root) / "empty"
            tdir.mkdir()
            code, results = runner.run_all(tdir, workers=2)
            self.assertEqual(code, 1)
            self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
