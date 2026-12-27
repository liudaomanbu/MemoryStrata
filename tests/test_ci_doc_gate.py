"""Offline regression of the actual Local ledger preflight classifier (#289).

All inputs are synthetic original NUL-delimited diff and tree path records.
No repository checkout, user paths, permissions or filesystem aliases are
created here. The workflow's own Python is loaded without invoking main.
"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import itertools
import json
import os
import re
import textwrap


def workflow_classifier():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text(
        encoding="utf-8")
    start = "          python - <<'PY'\n"
    end = "\n          PY"
    if workflow.count(start) != 1:
        raise AssertionError("expected exactly one preflight Python classifier")
    script, tail = workflow.split(start, 1)[1].split(end, 1)
    if not tail.startswith("\n"):
        raise AssertionError("invalid preflight script boundary")
    scope = {"__name__": "ci_doc_gate_under_test"}
    exec(compile(textwrap.dedent(script), "<actual ci.yml preflight>", "exec"), scope)
    return scope


def change(status, path, modes=None):
    if modes is None:
        modes = {"A": ("000000", "100644"), "M": ("100644", "100644"),
                 "D": ("100644", "000000")}.get(status, ("100644", "100644"))
    old, new = modes
    old_oid = "0" * 40 if old == "000000" else "a" * 40
    new_oid = "0" * 40 if new == "000000" else "b" * 40
    return f":{old} {new} {old_oid} {new_oid} {status}\x00{path}\x00".encode("utf-8")


def tree(*files):
    # Produce the same shape as ls-tree -r -t --name-only -z: original
    # entries include parents as well as leaves. This is fixture data,
    # not a second implementation of the decision rule.
    entries = set()
    for path in files:
        pieces = path.split("/")
        entries.update("/".join(pieces[:end]) for end in range(1, len(pieces) + 1))
    return b"".join(item.encode("utf-8") + b"\0" for item in sorted(entries))


class DocGate(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scope = workflow_classifier()
        cls.classify = staticmethod(cls.scope["is_pure_ordinary_docs_diff"])

    def test_original_ordinary_new_modified_deleted_and_chinese_paths(self):
        raw = (change("M", "README.md") + change("A", "docs/指南 中文.md")
               + change("D", "docs/sub/old.md"))
        self.assertTrue(self.classify(
            raw, tree("README.md", "docs/sub/old.md", "docs/ref.md"),
            tree("README.md", "docs/指南 中文.md", "docs/ref.md")))
        self.assertTrue(self.classify(
            change("A", "README.md"), b"", tree("README.md")))
        self.assertTrue(self.classify(
            change("D", "README.md"), tree("README.md"), b""))

    def test_a1_both_original_sides_of_moves_must_be_ordinary(self):
        def move(old, new):
            return self.classify(change("D", old) + change("A", new),
                                 tree(old), tree(new))
        self.assertTrue(move("docs/a/intro.md", "docs/b/intro.md"))
        self.assertTrue(move("README.md", "docs/intro.md"))
        for old, new in (
            ("handbook/ref.md", "docs/ref.md"),
            ("docs/ref.md", "handbook/ref.md"),
            ("docs/AGENTS.md", "docs/ref.md"),
            ("docs/ref.md", "docs/sub/SkIlL.md"),
            ("docs/ref.md", "docs/Collaboration.md"),
            ("docs/ref.md", "docs/ref.txt"),
        ):
            with self.subTest(old=old, new=new):
                self.assertFalse(move(old, new))

    def test_governance_and_instruction_basenames_at_any_depth_and_case(self):
        for name in ("AGENTS", "CLAUDE", "GEMINI", "CONTRIBUTING", "SKILL", "collaboration"):
            for base in (name + ".md", name.swapcase() + ".md"):
                for folder in ("", "docs/", "docs/nested/deeper/"):
                    path = folder + base
                    with self.subTest(path=path):
                        self.assertFalse(self.classify(change("M", path), tree(path), tree(path)))
        self.assertTrue(self.classify(
            change("M", "docs/nested/ordinary.md"),
            tree("docs/nested/ordinary.md"), tree("docs/nested/ordinary.md")))

    def test_allowlist_original_spelling_and_suffix_never_expand(self):
        for path in ("readme.md", "README.MD", "Docs/intro.md",
                     "docs/intro.MD", "handbook/intro.md", "docs/.notes/intro.md"):
            with self.subTest(path=path):
                self.assertFalse(self.classify(change("A", path), b"", tree(path)))

    def test_case_only_moves_compare_across_both_trees(self):
        for old, new in (("docs/Title.md", "docs/title.md"),
                         ("docs/title.md", "docs/Title.md"),
                         ("docs/Guide/one.md", "docs/guide/two.md")):
            with self.subTest(old=old, new=new):
                self.assertFalse(self.classify(change("D", old) + change("A", new),
                                               tree(old), tree(new)))

    def test_changed_path_conflicts_with_even_unchanged_tree_entry(self):
        ordinary, alias = "docs/topic.md", "docs/Topic.md"
        self.assertFalse(self.classify(change("A", ordinary), tree(alias),
                                       tree(alias, ordinary)))
        self.assertFalse(self.classify(change("M", ordinary), tree(alias, ordinary),
                                       tree(alias, ordinary)))
        self.assertFalse(self.classify(change("D", ordinary), tree(alias, ordinary),
                                       tree(alias)))
        self.assertFalse(self.classify(change("M", "README.md"),
                                       tree("README.md", "readme.md"),
                                       tree("README.md", "readme.md")))
        self.assertFalse(self.classify(change("A", "docs/Straße.md"),
                                       tree("docs/STRASSE.md"),
                                       tree("docs/STRASSE.md", "docs/Straße.md")))
        # Distinct leaves do not make two differently cased *directory*
        # entries unambiguous on case-insensitive filesystems.
        self.assertFalse(self.classify(change("A", "docs/guide/new.md"),
                                       tree("docs/Guide/old.md"),
                                       tree("docs/Guide/old.md", "docs/guide/new.md")))

    def test_nonordinary_modes_mixed_and_unknown_diff_fail_closed(self):
        path = "docs/a.md"
        actual = tree(path)
        for raw in (
            b"", b"not a diff\x00", change("M", path)[:-1],
            change("M", path, ("100644", "100755")),
            change("M", path, ("100644", "120000")),
            change("A", path, ("000000", "160000")),
            change("R100", path), change("T", path),
            change("M", path) + change("M", "memorystrata/example.py"),
            change("M", path) + change("M", path),
        ):
            with self.subTest(raw=raw):
                self.assertFalse(self.classify(raw, actual, actual))

    def test_missing_or_inconsistent_tree_evidence_fails_closed(self):
        path = "docs/a.md"
        actual, raw = tree(path), change("M", path)
        for before, after in ((None, actual), (actual, None),
                              (b"", actual), (actual, b""),
                              (actual[:-1], actual), (actual, b"docs\0"),
                              (b"docs/a.md\0", b"docs/a.md\0"),
                              (actual, actual + b"\0")):
            with self.subTest(before=before, after=after):
                self.assertFalse(self.classify(raw, before, after))
        self.assertFalse(self.classify(change("A", path), actual, actual))
        self.assertFalse(self.classify(change("D", path), actual, actual))

    def _run_preflight(self, diff, before, after, *, event="pull_request",
                       base="a" * 40, fail_tree=None, fail_diff=False):
        replies = []
        def git(args, *, capture_output):
            self.assertTrue(capture_output)
            replies.append(args)
            if args[1] == "diff":
                self.assertEqual(args, ["git", "diff", "--raw", "--no-abbrev",
                                        "--no-renames", "-z", base, "HEAD"])
                return SimpleNamespace(returncode=int(fail_diff), stdout=diff)
            self.assertEqual(args[:-1], ["git", "ls-tree", "--full-tree",
                                         "-r", "-t", "--name-only", "-z"])
            self.assertIn(args[-1], (base, "HEAD"))
            data = before if args[-1] == base else after
            return SimpleNamespace(returncode=int(args[-1] == fail_tree), stdout=data)
        output = mock.mock_open()
        environment = {"EVENT_NAME": event, "PR_BASE": base, "PUSH_BEFORE": base,
                       "GITHUB_OUTPUT": "synthetic-output"}
        # Exercise the actual workflow main, with ordinary synthetic command
        # results and an in-memory output. No subprocess or disk action.
        with mock.patch.dict(self.scope, {"subprocess": SimpleNamespace(run=git), "open": output}), \
                mock.patch.dict(os.environ, environment, clear=True), redirect_stdout(StringIO()):
            self.scope["main"]()
        sink = output.return_value.__enter__.return_value
        return "".join(call.args[0] for call in sink.write.call_args_list), replies

    def test_actual_workflow_both_tree_queries_and_fail_closed_gate(self):
        path = "docs/ordinary.md"
        raw, paths = change("M", path), tree(path)
        result, commands = self._run_preflight(raw, paths, paths)
        self.assertEqual(result, "run_matrix=false\n")
        self.assertEqual([cmd[1] for cmd in commands], ["diff", "ls-tree", "ls-tree"])
        for revision in ("a" * 40, "HEAD"):
            result, commands = self._run_preflight(raw, paths, paths, fail_tree=revision)
            self.assertEqual(result, "run_matrix=true\n")
        result, commands = self._run_preflight(
            raw, paths, tree(path, "docs/Ordinary.md"))
        self.assertEqual(result, "run_matrix=true\n")
        result, commands = self._run_preflight(
            change("M", "memorystrata/example.py"), b"", b"")
        self.assertEqual(result, "run_matrix=true\n")
        self.assertEqual([cmd[1] for cmd in commands], ["diff"])
        result, commands = self._run_preflight(raw, paths, paths, fail_diff=True)
        self.assertEqual(result, "run_matrix=true\n")
        self.assertEqual([cmd[1] for cmd in commands], ["diff"])
        result, commands = self._run_preflight(raw, paths, paths, event="push")
        self.assertEqual(result, "run_matrix=false\n")
        result, commands = self._run_preflight(raw, paths, paths, event="push", base="0" * 40)
        self.assertEqual(result, "run_matrix=true\n")
        self.assertEqual(commands, [])
        result, commands = self._run_preflight(raw, paths, paths, event="workflow_dispatch")
        self.assertEqual(result, "run_matrix=true\n")
        self.assertEqual(commands, [])


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def yaml_job(filename, job_id):
    # These three repository workflows use fixed, two-space-indented job IDs.
    # Anchor the active job block; do not match tokens inside comments or scripts.
    text = (WORKFLOWS / filename).read_text(encoding="utf-8")
    start = f"  {job_id}:\n"
    if text.count(start) != 1:
        raise AssertionError(f"expected one active {filename}/{job_id} job")
    return re.split(r"(?m)^  [A-Za-z0-9_-]+:\n", text.split(start, 1)[1], maxsplit=1)[0]


def workflow_program(filename, job_id, marker):
    opening = f"python - <<'{marker}'"
    if filename == "multi-harness-contract.yml":
        jobs = json.loads((WORKFLOWS / filename).read_text(encoding="utf-8"))["jobs"]
        runs = [step["run"] for step in jobs[job_id]["steps"]
                if step.get("run", "").startswith(opening + "\n")]
        if len(runs) != 1:
            raise AssertionError("expected one actual JSON workflow run block")
        lines = runs[0].splitlines()
        if lines[0] != opening or lines[-1] != marker:
            raise AssertionError("invalid workflow script boundary")
        script = "\n".join(lines[1:-1])
    else:
        block = yaml_job(filename, job_id)
        start = "          " + opening + "\n"
        end = "\n          " + marker + "\n"
        if block.count(start) != 1 or block.count(end) != 1:
            raise AssertionError("expected one actual YAML workflow run block")
        script = textwrap.dedent(block.split(start, 1)[1].split(end, 1)[0])
    namespace = {"__name__": "workflow_program_under_test"}
    exec(compile(script, f"<{filename}/{job_id}>", "exec"), namespace)
    return namespace, script


class RequiredGate(TestCase):
    def assert_gate(self, filename):
        gate, _ = workflow_program(filename, "required", "GATE")
        # Enumerate actual needs outputs and missing/unknown values, rather
        # than reimplement the gate in the test. Require an explicit exit code.
        statuses = ("success", "failure", "cancelled", "skipped", "", "unknown")
        applicable = ("true", "false", "", "unknown")
        for prerequisite, required, heavy in itertools.product(statuses, applicable, statuses):
            expected = (prerequisite == "success" and
                        (required, heavy) in (("true", "success"), ("false", "skipped")))
            with self.subTest(workflow=filename, prerequisite=prerequisite,
                              required=required, heavy=heavy):
                environment = {"SCOPE_RESULT": prerequisite, "RUN_REQUIRED": required,
                               "TEST_RESULT": heavy}
                out = StringIO()
                with mock.patch.dict(os.environ, environment, clear=True), redirect_stdout(out):
                    self.assertEqual(gate["main"](), 0 if expected else 1)
                self.assertEqual("not-applicable" in out.getvalue(),
                                 expected and required == "false")
        out = StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stdout(out):
            self.assertEqual(gate["main"](), 1)

    def test_local_gate_requires_preflight_and_exact_smoke_outcome(self):
        self.assert_gate("ci.yml")
        block = yaml_job("ci.yml", "required")
        for line in (
            "    name: required / local-ledger", "    needs: [preflight, smoke]",
            "    if: always()", "    runs-on: ubuntu-latest", "    timeout-minutes: 5",
            "          SCOPE_RESULT: ${{ needs.preflight.result }}",
            "          RUN_REQUIRED: ${{ needs.preflight.outputs.run_matrix }}",
            "          TEST_RESULT: ${{ needs.smoke.result }}",
        ):
            self.assertIn(line, block.splitlines())
        self.assertNotIn("continue-on-error", block)
        self.assertNotIn("actions/checkout@", block)
        smoke = yaml_job("ci.yml", "smoke")
        self.assertIn("    if: needs.preflight.outputs.run_matrix == 'true'", smoke.splitlines())
        self.assertIn("    needs: [preflight]", smoke.splitlines())
        self.assertIn("      fail-fast: false", smoke.splitlines())
        self.assertIn("    timeout-minutes: 40", smoke.splitlines())
        self.assertNotIn("continue-on-error", smoke)
        self.assertEqual(re.findall(r"(?m)^          - os: ([^\n]+)\n            python: '([^']+)'$", smoke), [
            ("ubuntu-latest", "3.11"), ("ubuntu-latest", "3.14"),
            ("macos-15-intel", "3.11"), ("windows-latest", "3.11"), ("windows-latest", "3.14"),
        ])


    def test_other_gates_use_same_closed_contract_and_fixed_names(self):
        _, script = workflow_program("ci.yml", "required", "GATE")
        for filename, name, heavy in (
            ("codex-host.yml", "codex-host", "host"),
            ("multi-harness-contract.yml", "multi-harness", "handoff"),
            ("desktop-windows.yml", "desktop", "desktop"),
        ):
            with self.subTest(workflow=filename):
                self.assert_gate(filename)
                _, other_script = workflow_program(filename, "required", "GATE")
                self.assertEqual(other_script, script)
                if filename == "multi-harness-contract.yml":
                    # The actual parsed JSON structure is also asserted in the
                    # multi-harness workflow contract tests.
                    continue
                gate = yaml_job(filename, "required")
                for line in (
                    f"    name: required / {name}", f"    needs: [scope, {heavy}]",
                    "    if: always()", "    runs-on: ubuntu-latest", "    timeout-minutes: 5",
                    "          SCOPE_RESULT: ${{ needs.scope.result }}",
                    "          RUN_REQUIRED: ${{ needs.scope.outputs.run_required }}",
                    f"          TEST_RESULT: ${{{{ needs.{heavy}.result }}}}",
                ):
                    self.assertIn(line, gate.splitlines())
                self.assertNotIn("actions/checkout@", gate)
                job = yaml_job(filename, heavy)
                self.assertIn("    needs: [scope]", job.splitlines())
                self.assertIn("    if: needs.scope.outputs.run_required == 'true'", job.splitlines())
                scope = yaml_job(filename, "scope")
                self.assertIn("      run_required: ${{ steps.scope.outputs.run_required }}", scope.splitlines())
                self.assertIn("          fetch-depth: 0", scope.splitlines())
                self.assertIn("          persist-credentials: false", scope.splitlines())
                self.assertIn("          PR_BASE: ${{ github.event.pull_request.base.sha }}", scope.splitlines())
                self.assertIn("          PR_HEAD: ${{ github.event.pull_request.head.sha }}", scope.splitlines())
                self.assertIn("          PUSH_BEFORE: ${{ github.event.before }}", scope.splitlines())

    def test_original_yaml_event_matrix_actions_and_desktop_checkout_contract(self):
        for filename, triggers in (
            ("ci.yml", "  pull_request:\n  push:\n    branches: [main]\n  workflow_dispatch:"),
            ("codex-host.yml", "  workflow_dispatch:\n  pull_request:\n  push:\n    branches: [main]"),
            ("desktop-windows.yml", "  pull_request:\n  workflow_dispatch:"),
        ):
            raw = (WORKFLOWS / filename).read_text(encoding="utf-8")
            self.assertEqual(raw.split("\non:\n", 1)[1].split("\npermissions:", 1)[0].strip("\n"),
                             triggers)
            self.assertIn("\npermissions:\n  contents: read\n", raw)
            self.assertEqual(len(re.findall(r"(?m)^[ \t]+permissions:", raw)), 0)
            self.assertNotIn("continue-on-error", raw)
            actions = re.findall(r"(?m)^\s+- uses: ([^\n #]+)", raw)
            self.assertTrue(actions)
            for action in actions:
                self.assertRegex(action, r"^actions/(?:checkout|setup-python)@[0-9a-f]{40}$")
            self.assertEqual(sum(a.startswith("actions/checkout@") for a in actions),
                             len(re.findall(r"(?m)^\s+persist-credentials: false$", raw)))
        host = yaml_job("codex-host.yml", "host")
        self.assertIn("        os: [ubuntu-latest, macos-15-intel, windows-latest]", host.splitlines())
        self.assertIn("      fail-fast: false", host.splitlines())
        self.assertIn("    timeout-minutes: 10", host.splitlines())
        self.assertIn("      - run: npm ci --prefix tools/host-ci --ignore-scripts --no-audit --no-fund",
                      host.splitlines())
        self.assertIn("      - run: python -I dist/installed/MemoryStrata/tools/accept_codex_host.py --program dist/installed/MemoryStrata/memorystrata.pyz --node-entry tools/host-ci/node_modules/@openai/codex/bin/codex.js",
                      host.splitlines())
        desktop = yaml_job("desktop-windows.yml", "desktop")
        for line in (
            "    runs-on: windows-latest", "    timeout-minutes: 6",
            "          ref: ${{ github.event.pull_request.head.sha || github.sha }}",
            "          EXPECTED_HEAD: ${{ github.event.pull_request.head.sha || github.sha }}",
            "      - run: python -I -O -B tools/check_desktop_windows.py",
            "          $actual = git rev-parse HEAD",
            "          if ($LASTEXITCODE -or $actual -cne $env:EXPECTED_HEAD) { throw 'Checkout is not the expected exact commit.' }",
            "          $tree = git rev-parse 'HEAD^{tree}'",
            "          if ($LASTEXITCODE) { throw 'Could not resolve the checked-out tree.' }",
            "          python -I -O -B tools/check_desktop_windows_installer.py $env:EXPECTED_HEAD $tree",
            "          if ($LASTEXITCODE) { exit $LASTEXITCODE }",
        ):
            self.assertIn(line, desktop.splitlines())


class ScopeContract(TestCase):
    FLOWS = {
        "codex-host.yml": (
            {".github/workflows/codex-host.yml", "tools/accept_codex_host.py",
             "tools/build_zipapp.py"}, {"tools/host-ci/", "memorystrata/"}),
        "multi-harness-contract.yml": (
            {".github/workflows/multi-harness-contract.yml", "tools/build_zipapp.py",
             "tools/accept_project.py", "tools/accept_cross_harness.py",
             "tests/test_multi_harness.py", "tests/test_multi_harness_ci.py",
             "docs/harness-ci.md", "docs/harness-adapters.md", "LICENSE"},
            {"memorystrata/"}),
        "desktop-windows.yml": (set(), {"desktop/windows/"}),
    }

    def test_exact_former_path_filters_and_recursive_prefixes(self):
        sample_paths = (
            "README.md", "docs/x.md", "AGENTS.md",
            "docs/harness-ci.md", "docs/harness-adapters.md", "docs/harness-ci.md.backup",
            "memorystrata/a.py", "memorystrata/nested/中文.py", "memorystrata-other/a.py",
            "MemoryStrata/a.py", "tools/build_zipapp.py", "tools/host-ci/package.json",
            "tools/host-ci/nested/file.js", "tools/host-ci-extra/package.json",
            "tools/accept_codex_host.py", "tools/accept_project.py", "tools/accept_cross_harness.py",
            "tests/test_multi_harness.py", "tests/test_multi_harness_ci.py", "LICENSE",
            ".github/workflows/codex-host.yml", ".github/workflows/multi-harness-contract.yml",
            ".github/workflows/desktop-windows.yml", "desktop/windows/README.md",
            "desktop/windows/nested/x.py", "desktop/windows-old/x.py",
        )
        same_implementation = None
        for filename, (exact, prefixes) in self.FLOWS.items():
            namespace, script = workflow_program(filename, "scope", "SCOPE")
            self.assertEqual(set(namespace["EXACT_PATHS"]), exact)
            self.assertEqual(set(namespace["PREFIX_PATHS"]), prefixes)
            # The algorithms are byte-identical; only the original path sets vary.
            implementation = re.sub(r"(?m)^(?:EXACT_PATHS|PREFIX_PATHS) = .*\n", "", script)
            if same_implementation is None:
                same_implementation = implementation
            self.assertEqual(implementation, same_implementation)
            for path in sample_paths:
                expected = path in exact or any(path.startswith(prefix) for prefix in prefixes)
                with self.subTest(workflow=filename, path=path):
                    parsed = namespace["diff_paths"](change("M", path))
                    self.assertEqual(parsed, (path,))
                    self.assertEqual(namespace["applies"](parsed), expected)
            self.assertEqual(namespace["diff_paths"](b""), ())
            self.assertFalse(namespace["applies"](()))
            # Detect a relevant path even beyond the former hosted filter's file limit.
            target = sorted(exact)[0] if exact else sorted(prefixes)[0] + "last.md"
            large = b"".join(change("M", f"docs/file-{i}.md") for i in range(3100)) + change("M", target)
            self.assertTrue(namespace["applies"](namespace["diff_paths"](large)))
            # Original NUL diff sees both sides of moves (--no-renames).
            for source, dest in ((target, "docs/unrelated.md"), ("docs/unrelated.md", target)):
                self.assertTrue(namespace["applies"](namespace["diff_paths"](
                    change("D", source) + change("A", dest))))

    def test_unknown_raw_diff_and_modes_fail_conservatively(self):
        path = "docs/a.md"
        malformed = (
            None, b"unparseable\0", change("M", path)[:-1],
            change("R100", path), change("M", path) + change("M", path),
            change("A", path, ("100644", "100644")), change("D", path, ("100644", "100755")),
            change("M", path, ("100644", "999999")), change("M", "../docs/a.md"),
            change("M", "docs//a.md"), change("M", "docs/a\\b.md"),
            change("M", path).replace(b"docs/a.md", b"docs/\xff.md"),
        )
        for filename in self.FLOWS:
            namespace, _ = workflow_program(filename, "scope", "SCOPE")
            for raw in malformed:
                with self.subTest(workflow=filename, raw=raw):
                    self.assertIsNone(namespace["diff_paths"](raw))
                    self.assertTrue(namespace["applies"](namespace["diff_paths"](raw)))
            # Original path rules care about paths, not file modes. Nonordinary
            # modes in docs still trigger the unchanged Local ledger matrix.
            self.assertEqual(namespace["diff_paths"](change("T", path, ("100644", "120000"))), (path,))

    def run_scope(self, namespace, *, event="push", base="a" * 40, head="b" * 40,
                  common="c" * 40, raw=b"", topic=b"", fail=False, error=False,
                  merge_output=None, merge_fail=False, merge_error=False,
                  topic_fail=False, topic_error=False):
        commands = []
        def git(args, *, capture_output):
            commands.append(args)
            self.assertTrue(capture_output)
            if args[1] == "merge-base":
                self.assertEqual(args, ["git", "merge-base", "--all", "--", base, head])
                if merge_error:
                    raise OSError("synthetic merge-base failure")
                contents = (common + "\n").encode("ascii") if merge_output is None else merge_output
                return SimpleNamespace(returncode=int(merge_fail), stdout=contents)
            initial = ["git", "diff", "--raw", "--no-abbrev", "--no-renames", "-z"]
            if args == initial + [base, "HEAD", "--"]:
                if error:
                    raise OSError("synthetic unavailable")
                return SimpleNamespace(returncode=int(fail), stdout=raw)
            self.assertEqual(args, initial + [common, head, "--"])
            if topic_error:
                raise OSError("synthetic topic diff failure")
            return SimpleNamespace(returncode=int(topic_fail), stdout=topic)
        output = mock.mock_open()
        environment = {"EVENT_NAME": event, "PR_BASE": base, "PUSH_BEFORE": base,
                       "GITHUB_OUTPUT": "synthetic-output"}
        if head is not None:
            environment["PR_HEAD"] = head
        with mock.patch.dict(namespace, {"subprocess": SimpleNamespace(run=git), "open": output}), \
                mock.patch.dict(os.environ, environment, clear=True), redirect_stdout(StringIO()):
            namespace["main"]()
        sink = output.return_value.__enter__.return_value
        return "".join(call.args[0] for call in sink.write.call_args_list), commands

    def test_scope_actual_push_missing_base_dispatch_and_failed_diff(self):
        for filename, (exact, prefixes) in self.FLOWS.items():
            namespace, _ = workflow_program(filename, "scope", "SCOPE")
            target = sorted(exact)[0] if exact else sorted(prefixes)[0] + "run.md"
            with self.subTest(workflow=filename):
                self.assertEqual(self.run_scope(namespace, raw=change("M", "docs/x.md"))[0],
                                 "run_required=false\n")
                self.assertEqual(self.run_scope(namespace, raw=change("M", target))[0],
                                 "run_required=true\n")
                self.assertEqual(self.run_scope(namespace, raw=b"")[0], "run_required=false\n")
                for base in ("", "0" * 40, "not-a-commit"):
                    self.assertEqual(self.run_scope(namespace, base=base), ("run_required=true\n", []))
                self.assertEqual(self.run_scope(namespace, event="workflow_dispatch"),
                                 ("run_required=true\n", []))
                self.assertEqual(self.run_scope(namespace, raw=b"", fail=True)[0],
                                 "run_required=true\n")
                self.assertEqual(self.run_scope(namespace, error=True)[0], "run_required=true\n")
                self.assertEqual(self.run_scope(namespace, raw=b"bad")[0], "run_required=true\n")


    def test_scope_actual_pr_preserves_preview_and_topic_union(self):
        for filename, (exact, prefixes) in self.FLOWS.items():
            namespace, _ = workflow_program(filename, "scope", "SCOPE")
            target = sorted(exact)[0] if exact else sorted(prefixes)[0] + "run.md"
            ordinary, relevant = change("M", "docs/x.md"), change("M", target)
            for preview, topic, expected in (
                (ordinary, ordinary, False), (b"", b"", False),
                (relevant, ordinary, True), (ordinary, relevant, True),
                (relevant, relevant, True), (b"", relevant, True),
            ):
                with self.subTest(workflow=filename, preview=preview, topic=topic):
                    output, commands = self.run_scope(namespace, event="pull_request",
                                                      raw=preview, topic=topic)
                    self.assertEqual(output, f"run_required={'true' if expected else 'false'}\n")
                    self.assertEqual([c[1] for c in commands], ["diff", "merge-base", "diff"])
                    self.assertEqual(commands[1], ["git", "merge-base", "--all", "--",
                                                  "a" * 40, "b" * 40])
                    self.assertEqual(commands[-1][-3:], ["c" * 40, "b" * 40, "--"])
            # A valid 64-hex commit ID must also be accepted, with no shell
            # interpolation and the same preview/topic comparison contract.
            output, commands = self.run_scope(namespace, event="pull_request",
                                               base="a" * 64, head="b" * 64, common="c" * 64,
                                               raw=ordinary, topic=ordinary)
            self.assertEqual(output, "run_required=false\n")
            self.assertEqual(len(commands), 3)

    def test_scope_actual_pr_incomplete_or_ambiguous_evidence_runs(self):
        for filename in self.FLOWS:
            namespace, _ = workflow_program(filename, "scope", "SCOPE")
            for value in ("", "0" * 40, "x" * 40, "--", "a" * 39, "a" * 65):
                with self.subTest(workflow=filename, invalid=value):
                    self.assertEqual(self.run_scope(namespace, event="pull_request", base=value),
                                     ("run_required=true\n", []))
                    self.assertEqual(self.run_scope(namespace, event="pull_request", head=value),
                                     ("run_required=true\n", []))
            self.assertEqual(self.run_scope(namespace, event="pull_request", head=None),
                             ("run_required=true\n", []))
            for kwargs, commands_count in (
                ({"fail": True}, 1), ({"error": True}, 1), ({"raw": b"bad"}, 1),
                ({"merge_fail": True}, 2), ({"merge_error": True}, 2),
                ({"merge_output": b""}, 2), ({"merge_output": b"\xff"}, 2),
                ({"merge_output": b"bad\n"}, 2), ({"merge_output": b"0" * 40 + b"\n"}, 2),
                ({"merge_output": b"c" * 40 + b"\n" + b"d" * 40 + b"\n"}, 2),
                ({"topic_fail": True}, 3), ({"topic_error": True}, 3),
                ({"topic": b"bad"}, 3), ({"topic": change("M", "docs/x.md")[:-1]}, 3),
            ):
                with self.subTest(workflow=filename, failure=kwargs):
                    output, commands = self.run_scope(namespace, event="pull_request", **kwargs)
                    self.assertEqual(output, "run_required=true\n")
                    self.assertEqual(len(commands), commands_count)
