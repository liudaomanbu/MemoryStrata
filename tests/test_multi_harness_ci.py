"""Check the workflow contract without a YAML dependency and exercise the program boundary."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import accept_cross_harness as accept


ROOT = Path(__file__).resolve().parents[1]
FLOW = ".github/workflows/multi-harness-contract.yml"


class WorkflowContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This small workflow uses the JSON subset of YAML. Parse the actual
        # event/job tree; searching for tokens also matches inactive comments.
        cls.config = json.loads((ROOT/FLOW).read_text(encoding="utf-8"))
        cls.job = cls.config["jobs"]["handoff"]

    def test_triggers_follow_the_same_build_and_handoff_inputs(self):
        events = self.config["on"]
        self.assertEqual(set(events), {"pull_request", "push", "workflow_dispatch"})
        self.assertEqual(events["push"]["branches"], ["main"])
        inputs = {FLOW, "memorystrata/**", "tools/build_zipapp.py", "tools/accept_project.py",
                  "tools/accept_cross_harness.py", "tests/test_multi_harness.py",
                  "tests/test_multi_harness_ci.py", "docs/harness-ci.md", "docs/harness-adapters.md", "LICENSE"}
        for trigger in ("pull_request", "push"):
            self.assertEqual(set(events[trigger]["paths"]), inputs)

    def test_three_platform_jobs_fail_independently_and_run_the_same_built_package(self):
        self.assertEqual(self.job["runs-on"], "${{ matrix.os }}")
        self.assertEqual(set(self.job["strategy"]["matrix"]["os"]),
                         {"ubuntu-latest", "macos-15-intel", "windows-latest"})
        self.assertIs(self.job["strategy"]["fail-fast"], False)
        self.assertIn(self.job["timeout-minutes"], range(5, 21))
        self.assertNotIn("continue-on-error", self.job)
        commands = [step["run"] for step in self.job["steps"] if "run" in step]
        self.assertEqual(commands, ["python -I tools/build_zipapp.py dist/memorystrata.pyz",
                                    "python -I tools/accept_cross_harness.py --program dist/memorystrata.pyz"])
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("if", step)

    def test_permissions_and_pinned_actions(self):
        self.assertEqual(self.config["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)
        actions = [s for s in self.job["steps"] if "uses" in s]
        self.assertEqual([s["uses"].partition("@")[0] for s in actions], ["actions/checkout", "actions/setup-python"])
        for s in actions:
            self.assertRegex(s["uses"], r"@[0-9a-f]{40}$")
        self.assertIs(actions[0]["with"]["persist-credentials"], False)


class ProgramSelection(unittest.TestCase):
    def test_reuses_explicit_package_without_rebuilding_or_using_its_directory_as_ledger(self):
        with TemporaryDirectory() as folder:
            package = Path(folder)/"standard fixture.pyz"
            package.touch()
            seen = []
            def inspect(trial):
                self.assertEqual(trial.program, package.resolve())
                self.assertNotEqual(trial.root, package.parent)
                self.assertEqual(trial.home.parent, trial.root)
                seen.append(trial.root)
                return {"synthetic": True}
            with patch.object(accept, "build") as build, patch.object(accept, "scenario", inspect), redirect_stdout(StringIO()):
                self.assertEqual(accept.main(["--program", str(package)]), 0)
                build.assert_not_called()
            self.assertEqual(len(seen), 1)
            self.assertFalse(seen[0].exists())
            self.assertEqual(list(Path(folder).iterdir()), [package])

    def test_invalid_inputs_do_not_echo_paths_or_accept_workspaces(self):
        err = StringIO()
        with patch.object(accept, "build") as build, patch.object(accept, "scenario") as trial, redirect_stderr(err):
            with self.assertRaises(SystemExit) as stopped:
                accept.main(["--home", "not-a-workspace-input"])
            self.assertEqual(stopped.exception.code, 2)
            self.assertEqual(accept.main(["--program", "//host.invalid/not-a-workspace-input.pyz"]), 1)
            self.assertNotIn("not-a-workspace-input", err.getvalue())
            build.assert_not_called()
            trial.assert_not_called()

    def test_missing_supplied_package_does_not_fall_back_to_a_fresh_build(self):
        with TemporaryDirectory() as folder, patch.object(accept, "build") as build, patch.object(accept, "scenario") as trial:
            err = StringIO()
            with redirect_stderr(err):
                self.assertEqual(accept.main(["--program", str(Path(folder)/"missing.pyz")]), 1)
            self.assertNotIn(folder, err.getvalue())
            build.assert_not_called()
            trial.assert_not_called()
