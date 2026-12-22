"""Run opt-in synthetic acceptance checks against a clean, trusted checkout."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, PIPE, run
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
CASES = ("worker-interruption", "authority-invalidation", "vector-mismatch")
SCRIPT_NAMES = {
    "worker-interruption": "worker_interruption.py",
    "vector-mismatch": "vector_mismatch.py",
}
AUTHORITY_TESTS = (
    "test_trusted_compaction.Compaction",
    "test_startup_pinned_view.PinnedStartup",
    "test_access.Access.test_outbound_permits_and_revocation",
)
AUTHORITY = """
import json
import pathlib
import sys
import tempfile
import unittest

app, scratch, tests, *names = sys.argv[1:]
sys.path[:0] = [app, tests]
tempfile.tempdir = scratch
import memorystrata
app_path = pathlib.Path(app).resolve()
if app_path not in pathlib.Path(memorystrata.__file__).resolve().parents:
    raise RuntimeError("authority tests did not load the built app")
suite = unittest.defaultTestLoader.loadTestsFromNames(names)
result = unittest.TextTestRunner(stream=sys.stderr).run(suite)
if not result.wasSuccessful() or not result.testsRun or result.skipped:
    raise SystemExit(1)
print(json.dumps({"tests_ran": result.testsRun, "source": "built zipapp",
                  "events": "synthetic trusted-host replay",
                  "standard_desktop_tested": False}))
"""


def child(args, scratch, *, timeout):
    completed = run(
        [sys.executable, "-I", "-B", *map(str, args)], cwd=scratch,
        stdin=DEVNULL, stdout=PIPE, stderr=PIPE, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {completed.stderr[-4000:]}")
    return completed.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, action="append",
                        help="select one or more checks (default: all)")
    args = parser.parse_args()
    if not which("git"):
        parser.error("Git is required for this ledger-backed suite")
    chosen = tuple(dict.fromkeys(args.case or CASES))
    with TemporaryDirectory(prefix="memorystrata-synthetic-") as raw:
        scratch = Path(raw).resolve()
        program = scratch / "memorystrata.pyz"
        child((ROOT / "tools" / "build_zipapp.py", program), scratch, timeout=30)
        results = {}
        for case in chosen:
            scoped = scratch / case
            scoped.mkdir()
            if case == "authority-invalidation":
                command = ("-c", AUTHORITY, program, scoped, ROOT / "tests",
                           *AUTHORITY_TESTS)
            else:
                command = (ROOT / "tools" / "acceptance" / SCRIPT_NAMES[case],
                           program, scoped, ROOT / "tests")
            results[case] = json.loads(child(command, scoped, timeout=180))
        report = {
            "result": "passed",
            "synthetic_only": True,
            "model_calls": 0,
            "program_sha256": sha256(program.read_bytes()).hexdigest(),
            "cases": results,
        }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
