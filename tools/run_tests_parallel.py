"""Run unittest modules in parallel across worker processes using only stdlib.

Each test file is executed in an isolated ``python -m unittest discover``
subprocess so module-level fixtures, working directories, mocks, and sys.path
mutations cannot bleed across files while preserving standard discovery
semantics on Linux, macOS, and Windows.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import subprocess
import sys
import time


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

_RAN_RE = re.compile(r"^Ran (\d+) tests? in ([0-9.]+)s$", re.MULTILINE)
_SKIP_RE = re.compile(r"\bskipped=(\d+)\b")


def discover_test_files(start_dir: Path, pattern: str = "test_*.py") -> list[Path]:
    """Return all matching test files under start_dir, sorted heaviest-first."""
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


def parse_unittest_summary(output: str) -> tuple[int, int]:
    """Extract (tests_run, skipped) from unittest stderr/stdout output."""
    ran = 0
    for match in _RAN_RE.finditer(output):
        ran += int(match.group(1))
    skipped = 0
    for match in _SKIP_RE.finditer(output):
        skipped += int(match.group(1))
    return ran, skipped


def run_one_file(
    test_file: Path,
    start_dir: Path,
    python_exe: str = sys.executable,
) -> dict:
    """Execute a single test file via unittest discover in a child process."""
    rel_parent = test_file.parent
    cmd = [
        python_exe,
        "-m",
        "unittest",
        "discover",
        "-s",
        str(rel_parent),
        "-t",
        str(start_dir),
        "-p",
        test_file.name,
        "-v",
    ]
    t0 = time.monotonic()
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    elapsed = time.monotonic() - t0
    output = proc.stdout or ""
    ran, skipped = parse_unittest_summary(output)
    ok = proc.returncode == 0 and ran > 0
    return {
        "file": test_file.as_posix(),
        "returncode": proc.returncode,
        "ok": ok,
        "ran": ran,
        "skipped": skipped,
        "elapsed": elapsed,
        "output": output,
    }


def run_all(
    start_dir: Path,
    *,
    pattern: str = "test_*.py",
    workers: int | None = None,
    python_exe: str = sys.executable,
    verbose: bool = False,
) -> tuple[int, list[dict]]:
    """Run all discovered test files in parallel and return (exit_code, results)."""
    files = discover_test_files(start_dir, pattern=pattern)
    if not files:
        print(f"No test files matching {pattern!r} found under {start_dir}", file=sys.stderr)
        return 1, []

    worker_count = max(1, workers if workers is not None else default_workers())
    worker_count = min(worker_count, len(files))

    t0 = time.monotonic()
    print(
        f"Running {len(files)} test files under {start_dir} with {worker_count} workers...",
        flush=True,
    )
    results: list[dict] = []
    failures: list[dict] = []

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        future_map = {
            pool.submit(run_one_file, path, start_dir, python_exe): path
            for path in files
        }
        for future in as_completed(future_map):
            res = future.result()
            results.append(res)
            status = "PASS" if res["ok"] else "FAIL"
            skip_note = f", skipped={res['skipped']}" if res["skipped"] else ""
            print(
                f"[{status}] {res['file']} ({res['ran']} tests{skip_note}, {res['elapsed']:.1f}s)",
                flush=True,
            )
            if verbose and res["ok"]:
                print(res["output"], flush=True)
            if not res["ok"]:
                failures.append(res)

    wall = time.monotonic() - t0
    total_ran = sum(r["ran"] for r in results)
    total_skipped = sum(r["skipped"] for r in results)
    total_cpu = sum(r["elapsed"] for r in results)

    if failures:
        print("\n=== FAILED TEST FILES ===", file=sys.stderr)
        for res in sorted(failures, key=lambda r: r["file"]):
            print(
                f"\n--- {res['file']} (exit={res['returncode']}, ran={res['ran']}) ---",
                file=sys.stderr,
            )
            print(res["output"], file=sys.stderr)

    print(
        f"\nSummary: {len(results) - len(failures)}/{len(results)} files passed, "
        f"{total_ran} tests ran, {total_skipped} skipped "
        f"in {wall:.1f}s wall ({total_cpu:.1f}s cumulative).",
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
        "-p",
        "--pattern",
        default="test_*.py",
        help="Filename pattern to match test files (default: test_*.py)",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=int,
        default=None,
        help="Number of parallel worker processes (default: min(cpu_count, 8))",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print full per-file unittest output even on success",
    )
    args = parser.parse_args(argv)
    code, _ = run_all(
        Path(args.start_dir),
        pattern=args.pattern,
        workers=args.workers,
        verbose=args.verbose,
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
