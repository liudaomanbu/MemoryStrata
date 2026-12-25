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
import os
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
