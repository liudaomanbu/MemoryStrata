"""Run unittest modules in parallel across worker processes using only stdlib.

Each test file is executed in an isolated worker subprocess using
``unittest.defaultTestLoader.discover`` and reports structured ``TestResult``
counts via a dedicated JSON result file so nested test stdout/stderr can never
corrupt outer pass/skip counts.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time
import unittest


DEFAULT_TIMEOUT = 900.0  # Seconds per worker, not time waiting in the queue.
MAX_OUTPUT_BYTES = 256 * 1024
_TRUNCATED = b"\n[worker output truncated]\n"


# Measured relative cost hints for heavy Git-backed test modules so long files
# start first (LPT scheduling) and avoid a slow tail at the end of a run.
HEAVY_HINTS = {
    "test_narrow_qualifier_scope": 526,
    "test_worker": 163,
    "test_owner_reserved_intake": 136,
    "test_installed_trial": 135,
    "test_owner_review_guard": 128,
    "test_backup_preflight": 126,
    "test_console": 108,
    "test_partial_review": 93,
    "test_console_owner_intake": 92,
    "test_use_guard": 88,
    "test_open_loops": 80,
    "test_installed_bounded_gap": 74,
    "test_exact_task_start": 71,
    "test_multi_scope_mount": 69,
    "test_harness_extensions": 67,
    "test_v1_acceptance_contract": 67,
    "test_extraction_audit": 60,
    "test_hybrid_recall_and_hints": 57,
    "test_synthesis": 57,
    "test_access": 56,
    "test_multi_harness": 54,
    "test_partial_current": 54,
    "test_owner_capture_basis": 54,
}


def discover_test_files(start_dir: Path, pattern: str = "test*.py") -> list[Path]:
    """Return matching test files under start_dir, sorted heaviest-first."""
    files = sorted(p for p in start_dir.rglob(pattern) if p.is_file())
    if not files:
        return []

    def sort_key(path: Path) -> tuple[int, int, str]:
        hint = HEAVY_HINTS.get(path.stem, 0)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return (-hint, -size, path.as_posix())

    return sorted(files, key=sort_key)


def default_workers() -> int:
    """Choose a balanced default worker count for the current host.

    Linux filesystems handle higher Git/SQLite subprocess concurrency cleanly,
    whereas macOS/Windows virtualized I/O benefits from capping at 2 workers to
    avoid disk contention timeouts on heavy subprocess tests.
    """
    cpus = os.cpu_count() or 2
    cap = 4 if sys.platform.startswith("linux") else 2
    return max(1, min(cpus, cap))


def _run_worker(start_dir: Path, top_level: Path, pattern: str, result_file: Path) -> int:
    """Execute one discovered unit in a child process and write structured counts."""
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=str(start_dir),
        pattern=pattern,
        top_level_dir=str(top_level),
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    payload = {
        "ran": result.testsRun,
        "skipped": len(result.skipped),
        "failures": len(result.failures),
        "errors": len(result.errors),
        "expected_failures": len(result.expectedFailures),
        "unexpected_successes": len(result.unexpectedSuccesses),
        "ok": result.wasSuccessful() and result.testsRun > 0,
    }
    result_file.write_text(json.dumps(payload), encoding="utf-8")
    return 0 if payload["ok"] else 1


def _read_worker_result(result_file: Path) -> tuple[dict, str]:
    try:
        meta = json.loads(result_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "worker result file is missing"
    except (OSError, ValueError):
        return {}, "worker result file is unreadable or contains invalid JSON"

    counts = ("ran", "skipped", "failures", "errors", "expected_failures", "unexpected_successes")
    if (not isinstance(meta, dict) or type(meta.get("ok")) is not bool
            or any(type(meta.get(k)) is not int or meta[k] < 0 for k in counts)):
        return {}, "worker result has invalid field types or counts"
    if meta["ok"] and (meta["failures"] or meta["errors"] or meta["unexpected_successes"]):
        return {}, "worker result contradicts its success status"
    return meta, ""


def _positive_timeout(value) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("worker timeout must be a finite positive number of seconds") from None
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("worker timeout must be a finite positive number of seconds")
    return seconds


def _timeout_arg(value: str) -> float:
    try:
        return _positive_timeout(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _limited_bytes(data: bytes) -> bytes:
    if len(data) <= MAX_OUTPUT_BYTES:
        return data
    side = (MAX_OUTPUT_BYTES - len(_TRUNCATED)) // 2
    return data[:side] + _TRUNCATED + data[-side:]


def _read_output(stream) -> str:
    """Read a bounded snapshot, retaining both start and end of long diagnostics."""
    size = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    if size <= MAX_OUTPUT_BYTES:
        data = stream.read(MAX_OUTPUT_BYTES)
    else:
        side = (MAX_OUTPUT_BYTES - len(_TRUNCATED)) // 2
        first = stream.read(side)
        stream.seek(size - side)
        data = first + _TRUNCATED + stream.read(side)
    return data.decode("utf-8", errors="replace")


def _diagnostics(stream) -> tuple[str, bool]:
    try:
        return _read_output(stream), True
    except OSError as exc:
        return f"worker diagnostic read failed ({type(exc).__name__})", False


def _failure(test_file: Path, elapsed: float | None, reason: str, output: str) -> dict:
    # Keep the legacy counters numeric for aggregation, but these are *zero
    # contributions*, not observed zero tests/skips. No final counts are known.
    return {
        "file": test_file.as_posix(), "returncode": None, "ok": False,
        "ran": 0, "skipped": 0, "elapsed": elapsed, "output": output,
        "reason": reason, "complete": False,
    }


def run_one_file(
    test_file: Path,
    start_dir: Path,
    result_dir: Path,
    index: int,
    python_exe: str = sys.executable,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """Execute a single test file in an isolated child process."""
    timeout = _positive_timeout(timeout)
    result_file = result_dir / f"result_{index}.json"
    cmd = [
        python_exe,
        "-m",
        "tools.run_tests_parallel",
        "--worker",
        "--start-dir",
        str(test_file.parent),
        "--top-level-dir",
        str(start_dir),
        "--pattern",
        test_file.name,
        "--result-file",
        str(result_file),
    ]
    t0 = time.monotonic()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    # A private ordinary temporary file avoids waiting for EOF on a PIPE that a
    # worker's descendants may still hold. subprocess.run(timeout=...) kills
    # and waits for its direct child on timeout; it does not prove that the
    # entire descendant tree has exited. Process creation itself is not always
    # interruptible by subprocess timeouts. Diagnostic reads are bounded, not a
    # live cap on bytes written to disk by the tests themselves.
    # Keep this file independent of result_dir: a remaining Windows descendant
    # holding the inherited output handle must not prevent result-dir cleanup.
    with TemporaryFile(mode="w+b") as stream:
        try:
            proc = subprocess.run(
                cmd,
                stdout=stream,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                env=env,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
        except subprocess.TimeoutExpired as exc:
            output, readable = _diagnostics(stream)
            # With file redirection the exception normally has no output.
            # Accept its optional partial bytes/text without duplicating the file.
            if (not output or not readable) and exc.output:
                partial = exc.output
                if isinstance(partial, str):
                    partial = partial.encode("utf-8", errors="replace")
                fallback = _limited_bytes(partial).decode("utf-8", errors="replace")
                output = f"{fallback}\n{output}".rstrip()
            message = (f"worker timed out after {timeout:g}s; no verified final counts. "
                       "Direct child cleanup does not establish descendant-tree exit.")
            return _failure(test_file, time.monotonic() - t0, "timeout",
                            f"{output.rstrip()}\n{message}".lstrip("\n"))
        except OSError as exc:
            return _failure(test_file, time.monotonic() - t0, "launch_error",
                            f"worker launch failed ({type(exc).__name__})")
        output, readable = _diagnostics(stream)
    returncode = proc.returncode
    meta, problem = _read_worker_result(result_file)
    if problem:
        output = f"{output.rstrip()}\n{problem}".lstrip("\n")
    elapsed = time.monotonic() - t0
    ran = meta.get("ran", 0)
    skipped = meta.get("skipped", 0)
    complete = not problem
    ok = returncode == 0 and readable and complete and meta.get("ok") is True and ran > 0
    return {
        "file": test_file.as_posix(),
        "returncode": returncode,
        "ok": ok,
        "ran": ran,
        "skipped": skipped,
        "elapsed": elapsed,
        "output": output,
        "reason": (None if ok else "invalid_result" if problem else
                   "diagnostic_error" if not readable else "test_failed"),
        "complete": complete,
    }


def _display(text: str, *, file=None, flush: bool = False) -> None:
    """Print a parent diagnostic without changing the worker result it came from."""
    stream = sys.stdout if file is None else file
    if stream is None:
        return
    line = text + "\n"
    try:
        stream.write(line)
    except UnicodeEncodeError as exc:
        encoding = getattr(stream, "encoding", None) or exc.encoding
        stream.write(line.encode(encoding, "backslashreplace").decode(encoding))
    if flush:
        stream.flush()


def run_all(
    start_dir: Path,
    *,
    pattern: str = "test*.py",
    workers: int | None = None,
    python_exe: str = sys.executable,
    verbose: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, list[dict]]:
    """Run all discovered test files in parallel and return (exit_code, results)."""
    timeout = _positive_timeout(timeout)
    files = discover_test_files(start_dir, pattern=pattern)
    if not files:
        _display(f"No test files matching {pattern!r} found under {start_dir}", file=sys.stderr)
        return 1, []

    worker_count = max(1, workers if workers is not None else default_workers())
    worker_count = min(worker_count, len(files))

    t0 = time.monotonic()
    _display(
        f"Running {len(files)} test files under {start_dir} with {worker_count} workers...",
        flush=True,
    )
    results: list[dict] = []
    failures: list[dict] = []

    with TemporaryDirectory(prefix="ms_parallel_tests_") as tmp:
        result_dir = Path(tmp)

        def execute(path: Path, index: int) -> dict:
            # Start the clock inside the executing thread, not at pool submission.
            started = time.monotonic()
            try:
                return run_one_file(path, start_dir, result_dir, index, python_exe,
                                    timeout=timeout)
            except Exception as exc:
                return _failure(path, time.monotonic() - started, "worker_error",
                                f"worker execution failed ({type(exc).__name__})")

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            future_map = {
                pool.submit(execute, path, idx): path
                for idx, path in enumerate(files)
            }
            for future in as_completed(future_map):
                try:
                    res = future.result()
                except Exception as exc:
                    # Executor-level failure: no trustworthy start time or counts.
                    res = _failure(future_map[future], None, "worker_error",
                                   f"worker future failed ({type(exc).__name__})")
                results.append(res)
                status = "PASS" if res["ok"] else "FAIL"
                if res["complete"]:
                    skip_note = f", skipped={res['skipped']}" if res["skipped"] else ""
                    counts = f"{res['ran']} tests{skip_note}"
                else:
                    counts = f"counts unavailable, {res['reason']}"
                elapsed = (f"{res['elapsed']:.1f}s" if res["elapsed"] is not None
                           else "elapsed unavailable")
                _display(f"[{status}] {res['file']} ({counts}, {elapsed})", flush=True)
                if verbose and res["ok"]:
                    _display(res["output"], flush=True)
                if not res["ok"]:
                    failures.append(res)

    wall = time.monotonic() - t0
    total_ran = sum(r["ran"] for r in results if r["complete"])
    total_skipped = sum(r["skipped"] for r in results if r["complete"])
    total_cpu = sum(r["elapsed"] for r in results if r["elapsed"] is not None)
    incomplete = sum(not r["complete"] for r in results)
    count_note = " (verified final counts only)" if incomplete else ""

    if failures:
        _display("\n=== FAILED TEST FILES ===", file=sys.stderr)
        for res in sorted(failures, key=lambda r: r["file"]):
            ran = res["ran"] if res["complete"] else "unknown"
            _display(
                f"\n--- {res['file']} (exit={res['returncode']}, ran={ran}, reason={res['reason']}) ---",
                file=sys.stderr,
            )
            _display(res["output"], file=sys.stderr)

    _display(
        f"\nSummary: {len(results) - len(failures)}/{len(results)} files passed, "
        f"{total_ran} tests ran, {total_skipped} skipped{count_note} "
        f"in {wall:.1f}s wall ({total_cpu:.1f}s cumulative)."
        + (f" Incomplete files (unknown counts): {incomplete}." if incomplete else ""),
        flush=True,
    )
    return (0 if not failures and total_ran > 0 else 1), results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-s",
        "--start-dir",
        default="tests",
        help="Directory to start discovery (default: tests)",
    )
    parser.add_argument(
        "-t",
        "--top-level-dir",
        default=None,
        help="Top-level directory for unittest discovery (default: same as --start-dir)",
    )
    parser.add_argument(
        "-p",
        "--pattern",
        default="test*.py",
        help="Filename pattern to match test files (default: test*.py)",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=None,
        help="Number of parallel worker processes (default: min(cpu_count, 4) on Linux, min(cpu_count, 2) on macOS/Windows)",
    )
    parser.add_argument(
        "--timeout",
        type=_timeout_arg,
        default=DEFAULT_TIMEOUT,
        help="Per-file worker timeout in seconds (default: 900; excludes queue time)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print full per-file unittest output even on success",
    )
    parser.add_argument(
        "--worker",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--result-file",
        default=None,
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    start_dir = Path(args.start_dir)
    if args.worker:
        if not args.result_file:
            parser.error("--result-file is required with --worker")
        top_level = Path(args.top_level_dir) if args.top_level_dir else start_dir
        return _run_worker(start_dir, top_level, args.pattern, Path(args.result_file))
    code, _ = run_all(
        start_dir,
        pattern=args.pattern,
        workers=args.workers,
        verbose=args.verbose,
        timeout=args.timeout,
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
