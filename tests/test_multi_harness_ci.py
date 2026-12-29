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

    def test_triggers_report_required_check_even_when_handoff_not_applicable(self):
        events = self.config["on"]
        self.assertEqual(events, {"pull_request": {}, "push": {"branches": ["main"]},
                                  "workflow_dispatch": {}})
        self.assertEqual(set(self.config["jobs"]), {"scope", "handoff", "required"})
        scope = self.config["jobs"]["scope"]
        self.assertEqual(scope["outputs"], {"run_required": "${{ steps.scope.outputs.run_required }}"})
        self.assertEqual(scope["runs-on"], "ubuntu-latest")
        self.assertEqual(scope["timeout-minutes"], 5)
        self.assertEqual(scope["steps"][0]["with"], {"persist-credentials": False, "fetch-depth": 0})
        self.assertEqual(scope["steps"][-1]["env"], {
            "EVENT_NAME": "${{ github.event_name }}",
            "PR_BASE": "${{ github.event.pull_request.base.sha }}",
            "PR_HEAD": "${{ github.event.pull_request.head.sha }}",
            "PUSH_BEFORE": "${{ github.event.before }}",
        })
        self.assertEqual(self.job["needs"], ["scope"])
        self.assertEqual(self.job["if"], "needs.scope.outputs.run_required == 'true'")
        gate = self.config["jobs"]["required"]
        self.assertEqual(gate["name"], "required / multi-harness")
        self.assertEqual(gate["if"], "always()")
        self.assertEqual(gate["needs"], ["scope", "handoff"])
        self.assertEqual(gate["runs-on"], "ubuntu-latest")
        self.assertEqual(gate["timeout-minutes"], 5)
        self.assertEqual(gate["steps"][-1]["env"], {
            "SCOPE_RESULT": "${{ needs.scope.result }}",
            "RUN_REQUIRED": "${{ needs.scope.outputs.run_required }}",
            "TEST_RESULT": "${{ needs.handoff.result }}",
        })

    def test_three_platform_jobs_fail_independently_and_run_the_same_built_package(self):
        self.assertEqual(self.job["runs-on"], "${{ matrix.os }}")
        self.assertEqual(set(self.job["strategy"]["matrix"]["os"]),
                         {"ubuntu-latest", "windows-latest"})
        self.assertIs(self.job["strategy"]["fail-fast"], False)
        self.assertEqual(self.job["timeout-minutes"], 15)
        self.assertNotIn("continue-on-error", self.job)
        commands = [step["run"] for step in self.job["steps"] if "run" in step]
        self.assertEqual(commands, ["python -I tools/build_zipapp.py dist/memorystrata.pyz",
                                    "python -I tools/accept_cross_harness.py --program dist/memorystrata.pyz"])
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("if", step)
        ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("          - os: macos-15-intel\n            python: '3.11'\n", ci)
        self.assertIn(
            "      - name: Run cross-harness stdio MCP contract on macOS\n"
            "        if: matrix.os == 'macos-15-intel'\n"
            "        run: python -I tools/accept_cross_harness.py --program dist/memorystrata.pyz\n",
            ci,
        )

    def test_permissions_and_pinned_actions(self):
        self.assertEqual(self.config["permissions"], {"contents": "read"})
        for job_id, job in self.config["jobs"].items():
            with self.subTest(job=job_id):
                self.assertNotIn("permissions", job)
                self.assertNotIn("continue-on-error", job)
                actions = [s for s in job["steps"] if "uses" in s]
                self.assertEqual([s["uses"].partition("@")[0] for s in actions],
                                 ["actions/setup-python"] if job_id == "required" else
                                 ["actions/checkout", "actions/setup-python"])
                for step in job["steps"]:
                    self.assertNotIn("continue-on-error", step)
                    self.assertNotIn("if", step)
                for step in actions:
                    self.assertRegex(step["uses"], r"@[0-9a-f]{40}$")
                    if step["uses"].startswith("actions/checkout@"):
                        self.assertIs(step["with"]["persist-credentials"], False)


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
