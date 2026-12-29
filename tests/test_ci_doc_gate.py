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


def change(status, path, modes=None, *, old_oid=None, new_oid=None):
    old, new = modes or {"A": ("000000", "100644"), "D": ("100644", "000000")}.get(
        status, ("100644", "100644"))
    oo = old_oid if old_oid is not None else ("0" if old == "000000" else "a") * 40
    no = new_oid if new_oid is not None else ("0" if new == "000000" else "b") * 40
    return f":{old} {new} {oo} {no} {status}\0{path}\0".encode()


def tree(*files, side="b", modes=None):
    entries = {}
    modes = modes or {}
    for path in files:
        parts = path.split("/")
        for end in range(1, len(parts)):
            entries["/".join(parts[:end])] = ("040000", "tree", "c" * 40)
        entries[path] = (modes.get(path, "100644"), "blob", side * 40)
    return b"".join(f"{m} {t} {oid}\t{p}\0".encode()
                    for p, (m, t, oid) in sorted(entries.items()))


def old(*files):
    return tree(*files, side="a")


def skill(key):
    return f"---\nname: {key}\ndescription: synthetic example\n---\nPractice.\n".encode()


class DocGate(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scope = workflow_classifier()

    def classify(self, raw, before, after):
        records, complete = self.scope["changes"](raw)
        return self.scope["docs_only"](records, complete, before, after)

    def _run_preflight(self, diff, before, after, *, event="pull_request", base="a" * 40,
                       head="b" * 40, common="c" * 40, topic=None, fail_tree=None,
                       fail_diff=False, fail_merge=False, merge_output=None,
                       fail_topic=False, blobs=None, sizes=None, error=False):
        calls = []
        blobs = {} if blobs is None else blobs
        topic_raw = diff if topic is None else topic
        def git(args, *, capture_output):
            self.assertTrue(capture_output)
            calls.append(args)
            if args[1] == "diff":
                if args[-1] == "--":
                    self.assertEqual(args, ["git", "diff", "--raw", "--no-abbrev",
                                            "--no-renames", "-z", common, head, "--"])
                    rc, data = int(fail_topic), topic_raw
                else:
                    self.assertEqual(args, ["git", "diff", "--raw", "--no-abbrev",
                                            "--no-renames", "-z", base, "HEAD"])
                    rc, data = int(fail_diff), diff
            elif args[1] == "merge-base":
                self.assertEqual(args, ["git", "merge-base", "--all", "--", base, head])
                rc = int(fail_merge)
                data = (common + "\n").encode("ascii") if merge_output is None else merge_output
            elif args[1] == "ls-tree":
                self.assertEqual(args[:-1], ["git", "ls-tree", "--full-tree", "-r", "-t", "-z"])
                self.assertIn(args[-1], (base, "HEAD"))
                rc, data = int(args[-1] == fail_tree), before if args[-1] == base else after
            else:
                kind, oid = args[2:]
                self.assertEqual(args[:2], ["git", "cat-file"])
                self.assertIn(kind, ("-s", "blob"))
                rc, data = int(oid not in blobs), blobs.get(oid, b"")
                if kind == "-s":
                    data = (sizes or {}).get(oid, f"{len(data)}\n".encode())
            return SimpleNamespace(returncode=rc, stdout=data)
        output, printed = mock.mock_open(), StringIO()
        env = {"EVENT_NAME": event, "PR_BASE": base, "PUSH_BEFORE": base,
               "GITHUB_OUTPUT": "synthetic-output"}
        if head is not None:
            env["PR_HEAD"] = head
        with mock.patch.dict(self.scope, {"subprocess": SimpleNamespace(run=git), "open": output}), \
                mock.patch.dict(os.environ, env, clear=True), redirect_stdout(printed):
            if error:
                with self.assertRaisesRegex(SystemExit, r"^preflight: (incomplete guidance object evidence|invalid guidance blob or format)$"):
                    self.scope["main"]()
                output.assert_not_called()
                self.assertEqual(printed.getvalue(), "")
            else:
                self.scope["main"]()
        sink = output.return_value.__enter__.return_value
        return "".join(call.args[0] for call in sink.write.call_args_list), calls

    def test_original_ordinary_new_modified_deleted_and_chinese_paths(self):
        self.assertTrue(self.classify(
            change("M", "README.md") + change("A", "docs/指南 中文.md") + change("D", "docs/sub/old.md"),
            old("README.md", "docs/sub/old.md", "docs/ref.md"),
            tree("README.md", "docs/指南 中文.md", "docs/ref.md")))
        self.assertTrue(self.classify(change("A", "README.md"), b"", tree("README.md")))
        self.assertTrue(self.classify(change("D", "README.md"), old("README.md"), b""))

    def test_html_docs_under_docs_exempt_matrix_without_widening_other_paths(self):
        from tools.build_zipapp import APP_FILES, SUPPORT
        self.assertFalse(any(p.endswith(".html") for p in (*APP_FILES, *SUPPORT)))
        html_main = "docs/confidentiality-and-permissions-visual-guide.html"
        html_sub = "docs/sub/图解 离线.html"
        for event in ("pull_request", "push"):
            self.assertEqual(
                self._run_preflight(change("A", html_sub), b"", tree(html_sub), event=event)[0],
                "run_matrix=false\n",
            )
            self.assertEqual(
                self._run_preflight(change("M", html_main), old(html_main), tree(html_main), event=event)[0],
                "run_matrix=false\n",
            )
            result, calls = self._run_preflight(
                change("M", html_main) + change("A", html_sub) + change("M", "docs/architecture.md"),
                old(html_main, "docs/architecture.md"),
                tree(html_main, html_sub, "docs/architecture.md"),
                event=event,
            )
            self.assertEqual(result, "run_matrix=false\n")
            expected_calls = (["diff", "ls-tree", "ls-tree", "merge-base", "diff"]
                              if event == "pull_request" else ["diff", "ls-tree", "ls-tree"])
            self.assertEqual([c[1] for c in calls], expected_calls)
        self.assertTrue(self.classify(change("D", html_main), old(html_main), b""))
        for src, dst, expected in (
            ("docs/a.html", "docs/sub/b.html", True),
            ("docs/a.md", "docs/a.html", True),
            ("docs/a.html", "index.html", False),
            ("handbook/a.html", "docs/a.html", False),
        ):
            with self.subTest(src=src, dst=dst):
                result, _ = self._run_preflight(change("D", src) + change("A", dst),
                                                old(src), tree(dst))
                self.assertEqual(result, "run_matrix=false\n" if expected else "run_matrix=true\n")
        for bad_html in (
            "index.html", "README.html", "Docs/guide.html", "docs/guide.HTML",
            "docs/guide.Html", "docs/guide.htm", "docs/.html", "docs/.notes/guide.html",
            "docs/a\\b.html", "desktop/windows/index.html", "memorystrata/view.html",
            "tools/report.html", "skills/a/guide.html", ".agents/skills/a/guide.html",
        ):
            with self.subTest(bad_html=bad_html):
                self.assertFalse(self.classify(change("A", bad_html), b"", tree(bad_html)))
        self.assertFalse(self.classify(
            change("A", "docs/guide.html"), old("docs/Guide.html"),
            tree("docs/guide.html", "docs/Guide.html")))
        self.assertFalse(self.classify(
            change("M", html_main, ("100644", "100755")), old(html_main), tree(html_main)))
        self.assertFalse(self.classify(
            change("M", html_main) + change("M", "memorystrata/access.py"),
            old(html_main, "memorystrata/access.py"),
            tree(html_main, "memorystrata/access.py")))

    def test_a1_both_original_sides_of_moves_must_be_allowed(self):
        for src, dst, expected in (
            ("docs/a/intro.md", "docs/b/intro.md", True), ("README.md", "docs/intro.md", True),
            ("AGENTS.md", "docs/intro.md", True), ("skills/topic/SKILL.md", "docs/intro.md", True),
            ("handbook/ref.md", "docs/ref.md", False), ("docs/ref.md", "handbook/ref.md", False),
            ("docs/AGENTS.md", "docs/ref.md", False), ("docs/ref.md", "docs/sub/SkIlL.md", False),
            ("docs/ref.md", "docs/Collaboration.md", False), ("docs/ref.md", "docs/ref.txt", False),
        ):
            with self.subTest(src=src, dst=dst):
                result, calls = self._run_preflight(change("D", src) + change("A", dst),
                                                    old(src), tree(dst))
                self.assertEqual(result, "run_matrix=false\n" if expected else "run_matrix=true\n")
                self.assertNotIn("cat-file", [c[1] for c in calls])

    def test_root_governance_only_recognized_paths(self):
        accepted = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "CONTRIBUTING.md", "docs/collaboration.md"}
        for name in ("AGENTS", "CLAUDE", "GEMINI", "CONTRIBUTING", "SKILL", "collaboration"):
            for base in (name + ".md", name.swapcase() + ".md"):
                for folder in ("", "docs/", "docs/nested/deeper/"):
                    path = folder + base
                    with self.subTest(path=path):
                        result, _ = self._run_preflight(change("M", path), old(path), tree(path),
                                                       blobs={"b" * 40: b"ordinary rule"})
                        self.assertEqual(result, "run_matrix=false\n" if path in accepted else "run_matrix=true\n")
        paths = ("AGENTS.md", "docs/persona.md")  # actual #358 shape
        result, calls = self._run_preflight(b"".join(change("M", p) for p in paths),
                                            old(*paths), tree(*paths), blobs={"b"*40: b"rule\n"})
        self.assertEqual(result, "run_matrix=false\n")
        self.assertEqual([c[2] for c in calls if c[1] == "cat-file"], ["-s", "blob"])

    def test_exact_original_spelling_and_consumer_skill_ids(self):
        bad = ["readme.md", "README.MD", "Docs/intro.md", "docs/intro.MD", "handbook/intro.md",
               "docs/.notes/intro.md", ".github/x.md", "desktop/windows/README.md",
               "docs/../file.md", "docs//a.md", "docs/a\\b.md", "docs/\tfilename.md",
               "skills/a/references/x.md", ".agents/other/x/SKILL.md", "skills/a/skill.md",
               ".agents/skills/deep/a/SKILL.md", "skills/./SKILL.md"]
        for layout in ("skills", ".agents/skills"):
            for key in ("a", "text-42", "a"*64):
                path = f"{layout}/{key}/SKILL.md"
                result, _ = self._run_preflight(change("A", path), b"", tree(path),
                                                blobs={"b"*40: b"\xef\xbb\xbf" + skill(key)})
                self.assertEqual(result, "run_matrix=false\n")
            bad.extend(f"{layout}/{key}/SKILL.md" for key in
                       ("A", "two--parts", "-tag", "tag-", "a"*65, "con", "aux", "com0", "lpt9", "x.y"))
        for path in bad:
            with self.subTest(path=path):
                self.assertFalse(self.classify(change("A", path), b"", tree(path)))

    def test_aliases_check_changed_path_and_parents_across_both_trees(self):
        for src, dst in (("docs/Title.md", "docs/title.md"), ("docs/title.md", "docs/Title.md"),
                         ("docs/Guide/one.md", "docs/guide/two.md")):
            self.assertFalse(self.classify(change("D", src) + change("A", dst), old(src), tree(dst)))
        for path, alias in (("docs/topic.md", "docs/Topic.md"), ("README.md", "readme.md"),
                            ("docs/Straße.md", "docs/STRASSE.md"), ("docs/guide/new.md", "docs/Guide/old.md")):
            self.assertFalse(self.classify(change("A", path), old(alias), tree(path, alias)))
            self.assertFalse(self.classify(change("M", path), old(alias, path), tree(path, alias)))
            self.assertFalse(self.classify(change("D", path), old(alias, path), tree(alias)))

    def test_nonordinary_raw_mode_status_oid_and_tree_evidence_need_matrix(self):
        path = "docs/a.md"
        raw, before, after = change("M", path), old(path), tree(path)
        for raw_bad in (b"", b"not a diff\0", raw[:-1], raw + raw,
                        change("M", path) + change("M", "memorystrata/example.py"),
                        change("M", path, ("100644", "100755")), change("M", path, ("100644", "120000")),
                        change("A", path, ("000000", "160000")), change("R100", path), change("T", path),
                        change("M", path, old_oid="0"*40), change("M", path, new_oid="0"*40),
                        change("A", path, old_oid="a"*40), change("D", path, new_oid="b"*40),
                        change("M", path, new_oid="b"*64), change("M", path, old_oid="z"*40)):
            self.assertFalse(self.classify(raw_bad, before, after))
        for bt, ht in ((None, after), (before, None), (b"", after), (before, b""),
                       (before[:-1], after), (before, b"docs\0"), (before, after + b"\0"),
                       (before, after.replace(b"b"*40, b"f"*40)), (old(path, path.upper()), after),
                       (before.replace(b"a"*40, b"f"*40), after),
                       (before, after.replace(b"100644 blob", b"160000 commit")),
                       (before, after.replace(b"040000 tree", b"100644 blob")),
                       (before, after.split(b"\0", 1)[1]),
                       (before, after + b"100644 blob "+b"b"*40+b"\tbad\xff\0")):
            self.assertFalse(self.classify(raw, bt, ht))
        self.assertFalse(self.classify(change("A", path), before, after))
        self.assertFalse(self.classify(change("D", path), before, after))

    def test_workflow_matrix_fallback_and_tree_queries(self):
        path = "docs/ordinary.md"
        raw, before, after = change("M", path), old(path), tree(path)
        for event in ("pull_request", "push"):
            result, calls = self._run_preflight(raw, before, after, event=event)
            self.assertEqual(result, "run_matrix=false\n")
            expected_calls = (["diff", "ls-tree", "ls-tree", "merge-base", "diff"]
                              if event == "pull_request" else ["diff", "ls-tree", "ls-tree"])
            self.assertEqual([c[1] for c in calls], expected_calls)
        for revision in ("a"*40, "HEAD"):
            result, _ = self._run_preflight(raw, before, after, fail_tree=revision)
            self.assertEqual(result, "run_matrix=true\n")
        for vals, opts, n in (((change("M", "code.py"), b"", b""), {}, 1),
                              ((raw, before, after), {"fail_diff": True}, 1),
                              ((raw, before, after), {"event": "push", "base": "0"*40}, 0),
                              ((raw, before, after), {"event": "workflow_dispatch"}, 0)):
            result, calls = self._run_preflight(*vals, **opts)
            self.assertEqual((result, len(calls)), ("run_matrix=true\n", n))

    def test_mixed_skill_static_validation_independent_of_order_and_matrix(self):
        path, code = ".agents/skills/format/SKILL.md", ".github/workflows/ci.yml"
        a, m = change("A", path), change("M", code)
        for raw, before, after, expected in (
            (a, b"", tree(path), "false"), (m + a, old(code), tree(code, path), "true"),
            (a + m, old(code), tree(code, path), "true"),
        ):
            result, _ = self._run_preflight(raw, before, after, blobs={"b"*40: skill("format")})
            self.assertEqual(result, f"run_matrix={expected}\n")
            self._run_preflight(raw, before, after, blobs={"b"*40: b"missing header"}, error=True)

    def test_guidance_actual_bytes_and_format_fail_without_disclosure(self):
        key, oid = "format", "b"*40
        path = f"skills/{key}/SKILL.md"
        good = skill(key)
        for data in (good.replace(b"name: format", b"name: other"), good.replace(b"description:", b"other:"),
                     good.replace(b"Practice.", b" "), good + b"\xff", good + b"\0",
                     good + b"patient_id: SYNTHETIC", good + b"x"*(65537-len(good))):
            self._run_preflight(change("M", path), old(path), tree(path), blobs={oid: data}, error=True)
        for size in (b"65537\n", b"-1\n", b"garbage\n", b"7\n"):
            _, calls = self._run_preflight(change("M", path), old(path), tree(path), blobs={oid: good},
                                           sizes={oid: size}, error=True)
            if size != b"7\n":
                self.assertNotIn(["git", "cat-file", "blob", oid], calls)
        result, _ = self._run_preflight(change("A", path), b"", tree(path),
                                        blobs={oid: good+b"x"*(65536-len(good))})
        self.assertEqual(result, "run_matrix=false\n")
        for data in (b"\0", b"\xff", b"patient_id: SYNTHETIC"):
            self._run_preflight(change("A", "AGENTS.md"), b"", tree("AGENTS.md"), blobs={oid: data}, error=True)

    def test_identified_skill_missing_evidence_fails_before_writing_output(self):
        path, other = "skills/alpha/SKILL.md", ".agents/skills/alpha/SKILL.md"
        oid, body = "b"*40, skill("alpha")
        for bt, ht in ((old(path), b""), (b"", tree(path)),
                       (old(path), tree(other)), (old(path), tree(path).replace(b"b"*40, b"f"*40)),
                       (old(path), tree(path).replace(b"100644 blob", b"100755 blob")),
                       (old(path, other), tree(path, other).replace(b"b"*40+b"\t"+path.encode(),
                                                                    b"f"*40+b"\t"+path.encode())),
                       (old(path), tree(path).split(b"\0", 1)[1])):
            self._run_preflight(change("M", path), bt, ht, blobs={oid: body}, error=True)
        for raw in (change("M", path, new_oid="0"*40), change("M", path, old_oid="a"*64),
                    change("M", path) * 2, change("M", path)[:-1],
                    b":broken M\0" + path.encode() + b"\0"):
            self._run_preflight(raw, old(path), tree(path), blobs={oid: body}, error=True)
        self._run_preflight(change("M", path), old(path), tree(path), blobs={}, error=True)
        self._run_preflight(change("M", path), old(path), tree(path), fail_tree="HEAD", error=True)

    def test_skill_moves_check_new_id_and_does_not_read_deleted_blob(self):
        src, dst = "skills/old/SKILL.md", ".agents/skills/new/SKILL.md"
        raw = change("D", src) + change("A", dst, new_oid="a"*40)
        _, calls = self._run_preflight(raw, old(src), old(dst), blobs={"a"*40: skill("old")}, error=True)
        self.assertEqual([c for c in calls if c[1] == "cat-file"],
                         [["git", "cat-file", "-s", "a"*40], ["git", "cat-file", "blob", "a"*40]])
        output, calls = self._run_preflight(change("D", src), old(src), b"")
        self.assertEqual(output, "run_matrix=false\n")
        self.assertFalse(any(c[1] == "cat-file" for c in calls))

    def _guidance_regular_mode_cases(self):
        # These modes exist only in synthetic Git metadata, not on disk.
        for path in ("AGENTS.md", "skills/alpha/SKILL.md", ".agents/skills/alpha/SKILL.md"):
            body = b"ordinary rule\n" if path == "AGENTS.md" else skill("alpha")
            for status, om, nm, old_side in (
                ("A", "000000", "100644", "a"),
                ("A", "000000", "100755", "a"),
                ("M", "100644", "100644", "a"),
                ("M", "100644", "100755", "a"),
                ("M", "100755", "100755", "a"),
                ("M", "100755", "100644", "a"),
                # A pure executable-bit change can leave the blob OID unchanged.
                ("M", "100644", "100755", "b"),
                ("M", "100755", "100644", "b"),
            ):
                oo = "0"*40 if status == "A" else old_side*40
                raw = change(status, path, (om, nm), old_oid=oo)
                before = b"" if status == "A" else tree(path, side=old_side, modes={path: om})
                after = tree(path, modes={path: nm})
                yield (path, status, om, nm, old_side), body, raw, before, after

    def test_regular_guidance_modes_validate_content_independently_of_matrix(self):
        code = change("M", "example.py", old_oid="d"*40, new_oid="e"*40)
        oid = "b"*40
        for case, body, raw, before, after in self._guidance_regular_mode_cases():
            _, _, om, nm, _ = case
            for diff, bt, ht, expected in (
                (raw, before, after, "true" if "100755" in (om, nm) else "false"),
                (raw + code, before + tree("example.py", side="d"),
                 after + tree("example.py", side="e"), "true"),
                (code + raw, before + tree("example.py", side="d"),
                 after + tree("example.py", side="e"), "true"),
            ):
                with self.subTest(case=case, mixed=diff != raw, code_first=diff.startswith(code)):
                    output, calls = self._run_preflight(diff, bt, ht, blobs={oid: body})
                    self.assertEqual(output, f"run_matrix={expected}\n")
                    self.assertEqual([c for c in calls if c[1] == "cat-file"],
                                     [["git", "cat-file", "-s", oid], ["git", "cat-file", "blob", oid]])
                    self._run_preflight(diff, bt, ht, blobs={oid: body + b"\0"}, error=True)

    def test_regular_guidance_modes_bad_bytes_or_format_fail_closed(self):
        for case, body, raw, before, after in self._guidance_regular_mode_cases():
            path, *_ = case
            malformed = [body + b"\xff", body + b"\0", body + b"patient_id: SYNTHETIC",
                         body + b"x"*(65537-len(body))]
            if path != "AGENTS.md":
                malformed += [b"missing header", body.replace(b"Practice.", b" "),
                              body.replace(b"name: alpha", b"name: other")]
            for index, bad in enumerate(malformed):
                with self.subTest(case=case, invalid=index):
                    self._run_preflight(raw, before, after, blobs={"b"*40: bad}, error=True)

    def test_regular_guidance_modes_require_complete_matching_git_evidence(self):
        for case, body, raw, before, after in self._guidance_regular_mode_cases():
            path, _, _, nm, _ = case
            wrong_mode = "100644" if nm == "100755" else "100755"
            entry = f"{nm} blob {'b'*40}\t{path}\0".encode()
            wrong_oid = entry.replace(b"b"*40, b"f"*40)
            for index, (diff, bt, ht) in enumerate((
                (raw, before, after.replace(entry, wrong_oid)),
                (raw, before, after.replace(entry, entry.replace(nm.encode(), wrong_mode.encode(), 1))),
                (raw, before, None),
                (raw, None, after),
                (raw[:-1], before, after),  # identifiable record, incomplete raw diff
                (raw + raw, before, after),
            )):
                with self.subTest(case=case, incomplete_evidence=index):
                    _, calls = self._run_preflight(diff, bt, ht, blobs={"b"*40: body}, error=True)
                    self.assertFalse(any(c[1] == "cat-file" for c in calls))
            with self.subTest(case=case, missing_blob=True):
                _, calls = self._run_preflight(raw, before, after, blobs={}, error=True)
                self.assertEqual([c for c in calls if c[1] == "cat-file"],
                                 [["git", "cat-file", "-s", "b"*40]])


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
        for macos_step in (
            "        if: matrix.os == 'macos-15-intel'",
            "        run: python -I tools/accept_cross_harness.py --program dist/memorystrata.pyz",
            "        run: npm ci --prefix tools/host-ci --ignore-scripts --no-audit --no-fund",
            "          python -I tools/build_zipapp.py --bundle dist/trial.zip",
            "        run: python -I dist/installed/MemoryStrata/tools/accept_codex_host.py --program dist/installed/MemoryStrata/memorystrata.pyz --node-entry tools/host-ci/node_modules/@openai/codex/bin/codex.js",
        ):
            self.assertIn(macos_step, smoke.splitlines())
        self.assertEqual(smoke.splitlines().count("        if: matrix.os == 'macos-15-intel'"), 4)
        for other_flow in ("multi-harness-contract.yml", "codex-host.yml", "desktop-windows.yml"):
            self.assertNotIn("macos", (WORKFLOWS / other_flow).read_text(encoding="utf-8").lower())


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
        self.assertIn("        os: [ubuntu-latest, windows-latest]", host.splitlines())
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
            "README.md", "docs/x.md", "docs/visual-guide.html", "docs/sub/图解.html", "AGENTS.md",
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

    def test_joint_pr_preview_and_topic_macos_host_coverage_and_gates(self):
        ci_scope = workflow_classifier()
        doc_exceptions = {"docs/harness-ci.md", "docs/harness-adapters.md"}
        self.assertEqual(
            set(ci_scope["HOST_EXACT"]) | doc_exceptions,
            self.FLOWS["codex-host.yml"][0] | self.FLOWS["multi-harness-contract.yml"][0],
        )
        self.assertEqual(
            set(ci_scope["HOST_PREFIXES"]),
            self.FLOWS["codex-host.yml"][1] | self.FLOWS["multi-harness-contract.yml"][1],
        )
        codex_ns, _ = workflow_program("codex-host.yml", "scope", "SCOPE")
        multi_ns, _ = workflow_program("multi-harness-contract.yml", "scope", "SCOPE")
        gate_ns, _ = workflow_program("ci.yml", "required", "GATE")

        helper = DocGate()
        helper.scope = ci_scope

        md_doc, html_doc = "docs/architecture.md", "docs/guide.html"
        harness_doc = "docs/harness-ci.md"
        code_file = "memorystrata/access.py"
        codex_tool = "tools/accept_codex_host.py"
        multi_tool = "tools/accept_cross_harness.py"

        cases = (
            # Topic touched memorystrata/ code + MD, main already absorbed code so preview only has MD
            (change("M", md_doc), old(md_doc), tree(md_doc),
             change("M", md_doc) + change("M", code_file),
             ("true", "true", "true")),
            # Topic touched codex host tool + HTML, preview only has HTML
            (change("M", html_doc), old(html_doc), tree(html_doc),
             change("M", html_doc) + change("M", codex_tool),
             ("true", "true", "false")),
            # Topic touched cross-harness tool + MD, preview only has MD
            (change("M", md_doc), old(md_doc), tree(md_doc),
             change("M", md_doc) + change("M", multi_tool),
             ("true", "false", "true")),
            # Actual preview + topic code + MD
            (change("M", md_doc) + change("M", code_file),
             old(md_doc, code_file), tree(md_doc, code_file),
             change("M", md_doc) + change("M", code_file),
             ("true", "true", "true")),
            # Explicit prose-only harness doc exception: Linux/Windows multi-harness runs, macOS smoke skipped
            (change("M", harness_doc), old(harness_doc), tree(harness_doc),
             change("M", harness_doc),
             ("false", "false", "true")),
            # A directory record is not a leaf raw-diff mode; all scopes
            # conservatively run even when the preview is ordinary prose.
            (change("M", md_doc), old(md_doc), tree(md_doc),
             change("M", "docs", ("040000", "040000")),
             ("true", "true", "true")),
            # Pure ordinary MD + HTML on both preview and topic
            (change("M", md_doc) + change("M", html_doc),
             old(md_doc, html_doc), tree(md_doc, html_doc),
             change("M", md_doc) + change("M", html_doc),
             ("false", "false", "false")),
        )
        for preview, before_t, after_t, topic, expected in cases:
            with self.subTest(expected=expected, topic=topic):
                local_out, _ = helper._run_preflight(
                    preview, before_t, after_t, event="pull_request", topic=topic)
                codex_out, _ = self.run_scope(
                    codex_ns, event="pull_request", raw=preview, topic=topic)
                multi_out, _ = self.run_scope(
                    multi_ns, event="pull_request", raw=preview, topic=topic)
                actual = (
                    local_out.strip().split("=")[1],
                    codex_out.strip().split("=")[1],
                    multi_out.strip().split("=")[1],
                )
                self.assertEqual(actual, expected)
                # Verify required gate blocks skipped macOS smoke whenever local_out == 'true'
                if actual[0] == "true":
                    self.assertEqual(gate_ns["gate_result"]("success", "true", "skipped")[0], 1)
                    self.assertEqual(gate_ns["gate_result"]("success", "true", "success")[0], 0)
                else:
                    self.assertEqual(gate_ns["gate_result"]("success", "false", "skipped")[0], 0)

        # Incomplete/ambiguous PR topic evidence conservatively runs Local matrix (including macOS)
        preview_md = change("M", md_doc)
        bt, at = old(md_doc), tree(md_doc)
        for bad_opts in (
            {"head": None},
            {"head": ""},
            {"head": "0" * 40},
            {"head": "not-hex"},
            {"fail_merge": True},
            {"merge_output": b""},
            {"merge_output": b"\xff"},
            {"merge_output": b"c" * 40 + b"\n" + b"d" * 40 + b"\n"},
            {"fail_topic": True},
            {"topic": b"broken"},
            {"topic": preview_md[:-1]},
        ):
            with self.subTest(bad_opts=bad_opts):
                out, _ = helper._run_preflight(preview_md, bt, at, event="pull_request", **bad_opts)
                self.assertEqual(out, "run_matrix=true\n")

        # Preview guidance static check still consumes exact merge-preview blob before topic scope
        helper._run_preflight(
            change("M", "AGENTS.md"), old("AGENTS.md"), tree("AGENTS.md"),
            event="pull_request", topic=change("M", "AGENTS.md") + change("M", code_file),
            blobs={"b" * 40: b"\0"}, error=True,
        )
        valid_out, calls = helper._run_preflight(
            change("M", "AGENTS.md"), old("AGENTS.md"), tree("AGENTS.md"),
            event="pull_request", topic=change("M", "AGENTS.md") + change("M", code_file),
            blobs={"b" * 40: b"valid rule\n"},
        )
        self.assertEqual(valid_out, "run_matrix=true\n")
        self.assertIn(["git", "cat-file", "blob", "b" * 40], calls)
