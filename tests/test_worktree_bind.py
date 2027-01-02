"""Actual Git worktrees and a wholly synthetic vault; no real host or data."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from dataclasses import replace
from io import BytesIO, StringIO
from pathlib import Path, PurePath
from shutil import which
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata import project_cli
from memorystrata import worktree_bind as binding
from memorystrata.client import Client
from memorystrata.transport import serve
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid, Stale
from test_workspace import handoff, task


class GitInvocation(unittest.TestCase):
    """Synthetic arguments only: never start Git or create a worktree."""

    binary = PurePath("fixture-bin", "git")
    cwd = PurePath("fixture-project")

    def test_platform_arguments_and_output(self):
        env = {"PATH": "fixture-path", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": "fixture-null", "GIT_CONFIG_SYSTEM": "fixture-null",
               "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
               "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
        flag = 0x08000000
        argv = [str(self.binary), "-C", str(self.cwd), "rev-parse", "--git-dir"]
        for platform, extras in (("nt", {"creationflags": flag}), ("posix", {})):
            with self.subTest(platform=platform):
                local_os = SimpleNamespace(name=platform, devnull="fixture-null",
                                           environ={"PATH": "fixture-path", "IGNORED": "fixture"})
                with (patch.object(binding, "os", local_os),
                      patch.object(subprocess, "CREATE_NO_WINDOW", flag, create=True),
                      patch.object(subprocess, "run") as run):
                    run.return_value.stdout = b"ok"
                    self.assertEqual(binding._git(self.binary, self.cwd, *argv[3:]), b"ok")
                    run.assert_called_once_with(argv, env=env, cwd=self.binary.parent,
                                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                timeout=15, check=True, **extras)

    def test_output_limit(self):
        with patch.object(binding, "MAX_GIT_OUTPUT", 2), patch.object(subprocess, "run") as run:
            run.return_value.stdout = b"ok"
            self.assertEqual(binding._git(self.binary, self.cwd, "version"), b"ok")
            run.return_value.stdout = b"big"
            with self.assertRaisesRegex(Invalid, "Git metadata too large"):
                binding._git(self.binary, self.cwd, "version")

    def test_nonzero_is_not_reinterpreted(self):
        failure = subprocess.CalledProcessError(7, ["fixture-git"])
        with patch.object(subprocess, "run", side_effect=failure), self.assertRaises(
                subprocess.CalledProcessError) as caught:
            binding._git(self.binary, self.cwd, "version")
        self.assertIs(caught.exception, failure)


@unittest.skipUnless(which("git"), "requires Git")
class WorktreeBind(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp).resolve()
        self.git = Path(which("git")).resolve(strict=True)
        self.app = self.root / "installed-app"
        self.app.mkdir()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.run_git(self.repo, "init", "-q")
        self.run_git(self.repo, "-c", "user.name=Fixture", "-c",
                     "user.email=synthetic@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        self.linked = self.root / "linked tree"
        self.run_git(self.repo, "worktree", "add", "-b", "fixture-linked", str(self.linked))
        self.w = Workspace.create(self.root / "vault", default_config("unit"))

    def run_git(self, cwd, *args):
        return subprocess.run([str(self.git), "-C", str(cwd), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True)

    def install(self, *, same=False, cwd=None, app=None, local=True):
        return binding.bind(self.w, "unit", self.repo if cwd is None else cwd,
                            app_root=self.app if app is None else app, git_executable=self.git,
                            local_environment=local, same_repo_worktrees=same)

    def locate(self, registered, cwd, *, local=True, prior=None):
        return binding.locate(self.w, registered, cwd, local_environment=local, prior=prior)

    def test_exact_tree_and_explicit_same_repo_are_navigation_not_grants(self):
        sub = self.repo / "ordinary"
        sub.mkdir()
        exact = self.install()
        self.assertIsNotNone(exact)
        self.assertEqual(exact.mode, binding.EXACT_TREE)
        self.assertEqual(self.locate(exact, self.repo), self.locate(exact, sub))
        self.assertIsNone(self.locate(exact, self.linked))
        same = self.install(same=True)
        left, right = self.locate(same, sub), self.locate(same, self.linked)
        self.assertEqual(same.mode, binding.SAME_REPO_WORKTREES)
        self.assertEqual((left.scope, left.git_common_dir), (right.scope, right.git_common_dir))
        self.assertNotEqual(left.root_id, right.root_id)
        self.assertIsNone(self.locate(same, self.linked, prior=left))
        self.assertEqual(self.locate(same, self.linked, prior=right), right)
        self.assertFalse(self.w.broker.sessions)
        self.assertEqual(list((self.w.root / "work").iterdir()), [])
        linked_exact = self.install(cwd=self.linked)
        self.assertIsNotNone(self.locate(linked_exact, self.linked))
        self.assertIsNone(self.locate(linked_exact, self.repo))

    def test_foreign_repo_and_unregistered_candidate_fail_closed(self):
        same = self.install(same=True)
        foreign = self.root / "foreign"
        foreign.mkdir()
        self.run_git(foreign, "init", "-q")
        self.run_git(foreign, "-c", "user.name=Fixture", "-c",
                     "user.email=synthetic@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        self.assertIsNone(self.locate(same, foreign))
        empty = self.root / "unregistered"
        empty.mkdir()
        self.assertIsNone(self.locate(same, empty))
        # Ordinary synthetic wrong marker: reciprocal registration belongs
        # to another tree; candidate must fail the existing check.
        fake = self.root / "invalid-marker"
        fake.mkdir()
        (fake / ".git").write_bytes((self.linked / ".git").read_bytes())
        self.assertIsNone(self.locate(same, fake))

    def test_git_environment_does_not_change_observed_repo(self):
        same = self.install(same=True)
        self.assertIsNotNone(same)
        foreign = self.root / "foreign"
        foreign.mkdir()
        self.run_git(foreign, "init", "-q")
        with patch.dict(os.environ, {"GIT_DIR": str(foreign / ".git"),
                                    "GIT_WORK_TREE": str(foreign),
                                    "GIT_COMMON_DIR": str(foreign / ".git"),
                                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.bare",
                                    "GIT_CONFIG_VALUE_0": "true"}):
            self.assertEqual(self.locate(same, self.linked).root, self.linked)
            self.assertIsNone(self.locate(same, foreign))

    def test_protected_roots_and_remote_environment_are_not_locations(self):
        same = self.install(same=True)
        with patch.object(binding, "_git", side_effect=AssertionError("must not call Git")):
            self.assertIsNone(self.locate(same, self.repo, local=False))
            self.assertIsNone(self.install(local=False))
        self.assertIsNone(self.locate(same, self.app))
        self.assertIsNone(self.locate(same, self.w.root))
        self.assertIsNone(self.locate(same, "//invalid-host/share"))
        self.assertIsNone(self.locate(same, "relative"))
        within = self.repo / "app"
        within.mkdir()
        self.assertIsNone(self.install(app=within))
        self.assertIsNone(self.install(same="yes"))

    def test_moved_anchor_invalidates_binding_even_for_linked_tree(self):
        same = self.install(same=True)
        self.assertIsNotNone(self.locate(same, self.linked))
        renamed = self.root / "new-project"
        self.repo.rename(renamed)
        self.assertIsNone(self.locate(same, renamed))
        self.assertIsNone(self.locate(same, self.linked))

    def test_removed_registration_and_moved_continuation(self):
        same = self.install(same=True)
        original = self.locate(same, self.linked)
        moved = self.root / "moved-linked"
        self.run_git(self.repo, "worktree", "move", str(self.linked), str(moved))
        self.assertIsNone(self.locate(same, self.linked))
        self.assertIsNone(self.locate(same, moved, prior=original))
        # A new explicitly local resolution may identify the new registered
        # tree; it cannot continue the prior host connection.
        self.assertIsNotNone(self.locate(same, moved))
        self.run_git(self.repo, "worktree", "remove", str(moved))
        moved.mkdir()
        self.assertIsNone(self.locate(same, moved))
        self.assertIsNotNone(self.locate(same, self.repo))

    def test_symlink_drift_is_not_a_continuation(self):
        same = self.install(same=True)
        link = self.root / "alias"
        try:
            link.symlink_to(self.repo, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("local symbolic link creation unavailable")
        self.assertIsNone(self.locate(same, link))
        link.unlink()
        link.symlink_to(self.linked, target_is_directory=True)
        self.assertIsNone(self.locate(same, link))

    def test_live_vault_state_is_checked_and_navigation_never_selects(self):
        same = self.install(same=True)
        self.assertEqual(binding.navigation(self.w, same, self.repo, local_environment=True),
                         {"status": "navigation_only", "navigation_only": True})
        self.assertIsNone(self.locate(same, self.repo, local=False))
        self.assertTrue(self.w.rotate_context("unit"))
        self.assertIsNone(self.locate(same, self.repo))
        fresh = Workspace(self.w.root)
        self.assertIsNotNone(binding.locate(fresh, same, self.repo, local_environment=True))

    def test_separate_rounds_blank_and_guarded_handoff(self):
        same = self.install(same=True)
        live = self.w.issue()
        self.w.owner("private", [task("round-a", "active", tid="alpha"),
                                 task("round-b", "active", tid="beta")], expected=0)
        first = self.w.handoff(live, "private", "unit", "alpha", content=handoff("alpha only"))
        second = self.w.handoff(live, "private", "unit", "beta", content=handoff("beta only"))
        initial = {p.name: p.read_bytes() for p in (self.w.root / "work").iterdir()}
        blank = binding.navigation(self.w, same, self.repo, local_environment=True)
        self.assertEqual(blank, {"status": "navigation_only", "navigation_only": True})
        for round_id, snapshot in (("alpha", first), ("beta", second)):
            ident = binding.HandoffExpectation(self.w.identity, "unit", "private", round_id,
                                                snapshot["generation"], snapshot["version"])
            with patch.object(self.w, "handoff", wraps=self.w.handoff) as core:
                self.assertEqual(binding.guarded_handoff(self.w, same, self.repo, live,
                                 expectation=ident, local_environment=True), snapshot)
                core.assert_called_once_with(live, "private", "unit", round_id, content=None,
                                             previous=snapshot["version"],
                                             expected_generation=snapshot["generation"])
        self.w.broker.revoke(live)
        self.assertEqual(initial, {p.name: p.read_bytes() for p in (self.w.root / "work").iterdir()})
        self.run_git(self.repo, "worktree", "remove", str(self.linked))
        self.assertIsNone(self.locate(same, self.linked))
        tasks = self.w.broker.stores["private"].read().tasks
        self.assertTrue(all(tasks["unit", name]["phase"] == "active" for name in ("alpha", "beta")))

    def test_original_transaction_checks_named_current_round_and_version(self):
        w = self.w
        initial = w.issue()
        w.owner("private", [task("round-old", "active", tid="alpha"),
                            task("other-round", "active", tid="beta")], expected=0)
        args = ("private", "unit", "alpha")
        self.assertEqual(w.handoff(initial, *args), {"status": "absent"})
        self.assertEqual(initial.taint, "public")
        old = w.handoff(initial, *args, expected_generation=None)
        self.assertEqual(old, {"status": "absent", "generation": "round-old", "version": None})
        self.assertEqual(initial.taint, "private")
        w.owner("private", [task("round-finish", "completed", "round-old", tid="alpha",
                                 confirm=True)], expected=2)
        self.assertEqual(w.handoff(initial, *args), {"status": "denied"})
        w.owner("private", [task("round-new", "active", "round-finish", tid="alpha",
                                 reopen=True)], expected=3)
        self.assertEqual(list((w.root / "work").iterdir()), [])
        with self.assertRaises(Stale):
            w.handoff(initial, *args, expected_generation=old["generation"],
                      previous=old["version"], content=handoff("old normal checkpoint"))
        self.assertEqual(list((w.root / "work").iterdir()), [])
        other = Workspace(w.root)
        current = other.issue()
        view = other.handoff(current, *args, expected_generation=None)
        self.assertEqual(view, {"status": "absent", "generation": "round-new", "version": None})
        with self.assertRaises(Invalid):
            other.handoff(current, *args, expected_generation=None, previous=None,
                          content=handoff("ordinary edit requires generation"))
        self.assertEqual(list((w.root / "work").iterdir()), [])
        with self.assertRaises(Invalid):
            other.handoff(current, *args, expected_generation=view["generation"],
                          content=handoff("missing version"))
        fresh = other.handoff(current, *args, expected_generation=view["generation"],
                              previous=view["version"], content=handoff("new round step one"))
        self.assertEqual(fresh["generation"], "round-new")
        self.assertEqual(w.handoff(initial, *args, expected_generation=fresh["generation"],
                                   previous=fresh["version"]), fresh)
        after = w.handoff(initial, *args, expected_generation=fresh["generation"],
                          previous=fresh["version"], content=handoff("new round step two"))
        with self.assertRaises(Stale):
            other.handoff(current, *args, expected_generation=fresh["generation"],
                          previous=fresh["version"])
        with self.assertRaises(Stale):
            other.handoff(current, *args, expected_generation=fresh["generation"],
                          previous=fresh["version"], content=handoff("old normal edit"))
        self.assertEqual(other.handoff(current, *args), after)
        # Existing legacy named-call behavior and a separate task still work;
        # no transport fields have been added.
        beta = w.handoff(initial, "private", "unit", "beta", content=handoff("beta step"))
        self.assertEqual(other.handoff(current, "private", "unit", "beta"), beta)
        self.assertEqual(w.handoff(initial, *args), after)

    def test_original_transaction_serializes_two_current_round_updates(self):
        w = self.w
        w.owner("private", [task("round-start", "active", tid="alpha")], expected=0)
        left, right = Workspace(w.root), Workspace(w.root)
        a, b = left.issue(), right.issue()
        args = ("private", "unit", "alpha")
        first = left.handoff(a, *args, expected_generation=None)
        self.assertEqual(right.handoff(b, *args, expected_generation=None), first)
        barrier = Barrier(2)

        def advance(workspace, session, step):
            barrier.wait(timeout=10)
            try:
                return workspace.handoff(session, *args, expected_generation=first["generation"],
                                         previous=first["version"], content=handoff(step))
            except Stale:
                return {"status": "stale"}

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(advance, left, a, "advance left"),
                    pool.submit(advance, right, b, "advance right")]
            results = [job.result(timeout=30) for job in jobs]
        self.assertEqual(sorted(r["status"] for r in results), ["ready", "stale"])
        winner = next(r for r in results if r["status"] == "ready")
        self.assertEqual(w.handoff(w.issue(), *args), winner)
        self.assertEqual(len(list((w.root / "work").iterdir())), 1)

    def test_config_indirection_is_not_a_standard_tree(self):
        same = self.install(same=True)
        config = self.repo / "fixture-config"
        config.write_text("[core]\n\tbare = false\n", encoding="utf-8")
        self.run_git(self.repo, "config", "--local", "include.path", str(config))
        self.assertIsNone(self.locate(same, self.repo))

    def test_portable_module_is_the_actual_installed_entry(self):
        self.w.owner("private", [task("portable-round", "active", tid="alpha")], expected=0)
        source = Path(__file__).resolve().parents[1]
        program = self.app / "memorystrata.pyz"
        subprocess.run([sys.executable, "-I", str(source / "tools/build_zipapp.py"), str(program)],
                       check=True, timeout=60, capture_output=True)
        script = r'''
import sys, json
sys.path.insert(0, sys.argv[1])
from pathlib import Path, PurePath
from memorystrata import worktree_bind as b
from memorystrata.workspace import Workspace
assert str(b.__file__).startswith(sys.argv[1])
w = Workspace(Path(sys.argv[2]))
owner = b.bind(w, "unit", Path(sys.argv[3]), app_root=Path(sys.argv[4]),
               git_executable=Path(sys.argv[5]), local_environment=True, same_repo_worktrees=True)
assert owner is not None
loc = b.locate(w, owner, Path(sys.argv[6]), local_environment=True)
assert loc is not None and loc.scope == "unit"
s = w.issue()
args = (s, "private", "unit", "alpha")
assert w.handoff(*args) == {"status": "absent"}
initial = w.handoff(*args, expected_generation=None)
assert initial == {"status": "absent", "generation": "portable-round", "version": None}
content = {"goal": "synthetic package", "next": "one step", "ruled_out": "",
           "constraints": "fixture only", "pointers": "local summary"}
current = w.handoff(*args, content=content, previous=initial["version"],
                    expected_generation=initial["generation"])
other = Workspace(w.root)
assert other.handoff(other.issue(), *args[1:], previous=current["version"],
                     expected_generation=current["generation"]) == current
print(json.dumps(b.navigation(w, owner, Path(sys.argv[6]), local_environment=True)))
'''
        run = subprocess.run([sys.executable, "-I", "-c", script, str(program), str(self.w.root), str(self.repo),
                              str(self.app), str(self.git), str(self.linked)], cwd=self.app,
                             check=True, timeout=60, capture_output=True)
        self.assertEqual(json.loads(run.stdout), {"status": "navigation_only", "navigation_only": True})


@unittest.skipUnless(which("git"), "requires Git")
class GuardedHandoff(unittest.TestCase):
    """Ordinary isolated local fixture, with no linked tree or real host."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.git = Path(which("git")).resolve(strict=True)
        self.app, self.repo = self.root / "fixture-app", self.root / "fixture-project"
        self.app.mkdir()
        self.repo.mkdir()
        subprocess.run([str(self.git), "-C", str(self.repo), "init", "-q"],
                       check=True, capture_output=True, timeout=30)
        subprocess.run([str(self.git), "-C", str(self.repo), "-c", "user.name=Fixture",
                        "-c", "user.email=synthetic@example.invalid", "commit",
                        "--allow-empty", "-qm", "fixture"],
                       check=True, capture_output=True, timeout=30)
        self.w = Workspace.create(self.root / "fixture-vault", default_config("unit"),
                                  device_id="fixture-device")
        self.w.owner("private", [task("fixture-round", "active", tid="alpha")], expected=0)
        self.owner = binding.bind(self.w, "unit", self.repo, app_root=self.app,
                                  git_executable=self.git, local_environment=True)
        self.assertIsNotNone(self.owner)
        self.location = binding.locate(self.w, self.owner, self.repo, local_environment=True)
        self.assertIsNotNone(self.location)
        self.live = self.w.issue(harness="codex")
        self.expectation = binding.HandoffExpectation(self.w.identity, "unit", "private",
                                                     "alpha", "fixture-round", None)

    def call(self, expectation=None, *, content=None, prior=None, session=None):
        return binding.guarded_handoff(
            self.w, self.owner, self.repo, self.live if session is None else session,
            expectation=self.expectation if expectation is None else expectation,
            content=content, local_environment=True, prior=prior)

    def current(self):
        # Independent authorized read of the known synthetic fixture only.
        return self.w.handoff(self.w.issue(), "private", "unit", "alpha",
                              expected_generation=None)

    def test_read_write_and_explicit_version(self):
        self.assertEqual(self.call(prior=self.location),
                         {"status": "absent", "generation": "fixture-round", "version": None})
        self.assertEqual(list((self.w.root / "work").iterdir()), [])
        with patch.object(self.w, "handoff", wraps=self.w.handoff) as core:
            first = self.call(content=handoff("first checkpoint"), prior=self.location)
            core.assert_called_once_with(self.live, "private", "unit", "alpha",
                                         content=handoff("first checkpoint"), previous=None,
                                         expected_generation="fixture-round")
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["device_id"], "fixture-device")
        self.assertEqual(first["harness"], "codex")
        self.assertTrue(first["same_device"])
        known = replace(self.expectation, previous_version=first["version"])
        self.assertEqual(self.call(known), first)
        second = self.call(known, content=handoff("next checkpoint"))
        self.assertNotEqual(second["version"], first["version"])
        self.assertEqual(second["content"], handoff("next checkpoint"))
        self.assertEqual(self.call(known), {"status": "stale"})
        self.assertEqual(self.call(known, content=handoff("outdated edit")), {"status": "stale"})
        self.assertEqual(self.current(), second)

    def test_late_ordinary_write_does_not_cross_generation(self):
        self.w.owner("private", [task("fixture-finish", "completed", "fixture-round",
                                     tid="alpha", confirm=True)], expected=1)
        self.assertEqual(self.call(), {"status": "denied"})
        self.w.owner("private", [task("fixture-reopen", "active", "fixture-finish",
                                     tid="alpha", reopen=True)], expected=2)
        with patch.object(self.w, "handoff", wraps=self.w.handoff) as core:
            self.assertEqual(self.call(content=handoff("late prior round")), {"status": "stale"})
            core.assert_called_once_with(self.live, "private", "unit", "alpha",
                                         content=handoff("late prior round"), previous=None,
                                         expected_generation="fixture-round")
        self.assertEqual(list((self.w.root / "work").iterdir()), [])
        self.assertEqual(self.call(), {"status": "stale"})
        self.assertEqual(self.current(), {"status": "absent",
                                         "generation": "fixture-reopen", "version": None})

    def test_bad_expectations_are_not_task_lookups(self):
        e = self.expectation

        class Derived(binding.HandoffExpectation):
            pass

        malformed = [
            object(), Derived(e.vault_identity, e.scope, e.level, e.task_id,
                              e.expected_generation, e.previous_version),
            replace(e, vault_identity="another-vault"), replace(e, vault_identity=1),
            replace(e, scope="another-scope"), replace(e, level="missing-level"),
            replace(e, level=["private"]), replace(e, task_id="invalid task"),
            replace(e, expected_generation=None), replace(e, expected_generation=""),
            replace(e, previous_version=1), replace(e, previous_version=""),
        ]
        with patch.object(binding, "locate", wraps=binding.locate) as locate, patch.object(
                self.w, "handoff", wraps=self.w.handoff) as core:
            for value in malformed:
                with self.subTest(value=value):
                    self.assertEqual(self.call(value), {"status": "denied"})
            locate.assert_not_called()
            core.assert_not_called()

    def test_prior_and_location_failures_do_not_reach_transaction(self):
        # These two opaque location results model normal stale registration
        # and replacement notifications; do not manipulate physical links.
        wrong = replace(self.location, root_id=("fixture-older-location",))
        with patch.object(self.w, "handoff", wraps=self.w.handoff) as core:
            self.assertEqual(self.call(prior=wrong), {"status": "denied"})
            with patch.object(binding, "locate", return_value=None):
                self.assertEqual(self.call(content=handoff("no location")), {"status": "denied"})
            core.assert_not_called()

    def test_unissued_and_revoked_sessions_are_denied(self):
        self.assertEqual(self.call(session=object()), {"status": "denied"})
        self.w.broker.revoke(self.live)
        self.assertEqual(self.call(content=handoff("no active session")), {"status": "denied"})
        self.assertEqual(self.current()["status"], "absent")

    def test_location_changes_hide_readback_and_do_not_retry_writes(self):
        first = self.call(content=handoff("first"))
        known = replace(self.expectation, previous_version=first["version"])
        with patch.object(binding, "locate", side_effect=[self.location, None]) as locate, patch.object(
                self.w, "handoff", wraps=self.w.handoff) as core:
            self.assertEqual(self.call(known), {"status": "denied"})
            self.assertEqual(locate.call_args.kwargs["prior"], self.location)
            self.assertEqual(core.call_count, 1)
        replacement = replace(self.location, root_id=("fixture-new-location",))
        with patch.object(binding, "locate", side_effect=[self.location, replacement]), patch.object(
                self.w, "handoff", wraps=self.w.handoff) as core:
            self.assertEqual(self.call(known, content=handoff("possible commit")),
                             {"status": "unconfirmed"})
            self.assertEqual(core.call_count, 1)
        self.assertEqual(self.current()["content"], handoff("possible commit"))

    def test_revocation_during_location_revalidation_hides_result(self):
        first = self.call(content=handoff("initial"))
        known = replace(self.expectation, previous_version=first["version"])
        for content, status in [(None, "denied"), (handoff("possible update"), "unconfirmed")]:
            with self.subTest(status=status):
                self.live = self.w.issue()

                def locate(*args, **kwargs):
                    if kwargs["prior"] is self.location:
                        self.w.broker.revoke(self.live)
                    return self.location

                with patch.object(binding, "locate", side_effect=locate), patch.object(
                        self.w, "handoff", wraps=self.w.handoff) as core:
                    self.assertEqual(self.call(known, content=content), {"status": status})
                    self.assertEqual(core.call_count, 1)
        self.assertEqual(self.current()["content"], handoff("possible update"))

    def test_lost_write_receipt_is_not_a_definite_denial(self):
        actual = self.w.handoff

        def lose_reply(*args, **kwargs):
            actual(*args, **kwargs)
            raise OSError("synthetic return failure")

        with patch.object(self.w, "handoff", side_effect=lose_reply) as core:
            self.assertEqual(self.call(content=handoff("accepted before reply failure")),
                             {"status": "unconfirmed"})
            self.assertEqual(core.call_count, 1)
        self.assertEqual(self.current()["content"], handoff("accepted before reply failure"))

    def test_portable_guarded_entry_point(self):
        # Import the ordinary packaged application in a separate process,
        # reusing only this test's fresh isolated fixture.
        source = Path(__file__).resolve().parents[1]
        program = self.app / "memorystrata.pyz"
        subprocess.run([sys.executable, "-I", str(source / "tools/build_zipapp.py"), str(program)],
                       check=True, timeout=60, capture_output=True)
        script = r'''
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from dataclasses import replace
from memorystrata import worktree_bind as b
from memorystrata.workspace import Workspace
assert str(b.__file__).startswith(sys.argv[1])
w = Workspace(Path(sys.argv[2]))
repo, app, git = map(Path, sys.argv[3:])
owner = b.bind(w, "unit", repo, app_root=app, git_executable=git, local_environment=True)
assert owner is not None
loc = b.locate(w, owner, repo, local_environment=True)
assert loc is not None
s = w.issue()
initial = w.handoff(s, "private", "unit", "alpha", expected_generation=None)
e = b.HandoffExpectation(w.identity, "unit", "private", "alpha", initial["generation"], initial["version"])
content = {"goal": "synthetic package", "next": "one step", "ruled_out": "",
           "constraints": "fixture only", "pointers": "local summary"}
def call(expectation, content=None):
    return b.guarded_handoff(w, owner, repo, s, expectation=expectation, content=content,
                             local_environment=True, prior=loc)
assert call(e) == initial
current = call(e, content)
assert current["status"] == "ready" and current["content"] == content
assert call(replace(e, previous_version=current["version"])) == current
'''
        subprocess.run([sys.executable, "-I", "-c", script, str(program), str(self.w.root),
                        str(self.repo), str(self.app), str(self.git)], cwd=self.app,
                       check=True, timeout=60, capture_output=True)


@unittest.skipUnless(which("git"), "requires Git")
class GenerationProtocol(unittest.TestCase):
    """Ordinary single-scope protocol tests; no physical Worktree binding."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.w = Workspace.create(self.root / "vault", default_config("unit"),
                                  device_id="fixture-device")
        self.w.owner("private", [task("fixture-round", "active", tid="alpha")], expected=0)
        self.named = {"action": "handoff", "task": "alpha", "level": "private"}

    def wire(self, requests, *, mcp=False):
        source = BytesIO(b"".join(json.dumps(req).encode("utf-8") + b"\n"
                                  for req in requests))
        output = BytesIO()
        # Real ordinary protocol, with its normal per-connection Client.
        # BytesIO carries only the invented fixture messages in this process.
        serve(Client(self.w, "unit", harness="codex"), source, output, mcp=mcp)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def jsonl(self, **fields):
        return self.wire([{**self.named, **fields}])[0]

    def mcp(self, **fields):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "memory_handoff",
                        "arguments": {"task": "alpha", "level": "private", **fields}}},
        ]
        init, listing, call = self.wire(requests, mcp=True)
        self.assertIn("protocolVersion", init["result"])
        schema = next(item["inputSchema"] for item in listing["result"]["tools"]
                      if item["name"] == "memory_handoff")
        self.assertEqual(set(schema["required"]), {"task", "level"})
        self.assertEqual(schema["properties"]["expected_generation"]["type"], ["string", "null"])
        self.assertEqual(schema["properties"]["previous"]["type"], ["string", "null"])
        self.assertNotIn("default", schema["properties"]["expected_generation"])
        self.assertNotIn("default", schema["properties"]["previous"])
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(call["result"]["isError"])
        return json.loads(call["result"]["content"][0]["text"])

    def ordinary_round(self, perform):
        # Legacy omission does not disclose metadata or select a round.
        self.assertEqual(perform(), {"status": "absent"})
        start = perform(expected_generation=None)
        self.assertEqual(start, {"status": "absent", "generation": "fixture-round", "version": None})
        self.assertEqual(list((self.w.root / "work").iterdir()), [])
        guard = {"expected_generation": start["generation"], "previous": start["version"]}
        first = perform(**guard, content=handoff("fictional first checkpoint"))
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["generation"], start["generation"])
        self.assertEqual(first["device_id"], "fixture-device")
        self.assertEqual(first["harness"], "codex")
        self.assertTrue(first["same_device"])
        second = perform(expected_generation=start["generation"], previous=first["version"],
                         content=handoff("fictional next checkpoint"))
        self.assertEqual(second["status"], "ready")
        self.assertNotEqual(first["version"], second["version"])
        before = [file.read_bytes() for file in (self.w.root / "work").iterdir()]
        self.assertEqual(perform(expected_generation=start["generation"], previous=second["version"]), second)
        self.assertEqual(perform(expected_generation=None), second)
        self.assertEqual(perform(), second)
        self.assertEqual([file.read_bytes() for file in (self.w.root / "work").iterdir()], before)

    def test_generation_jsonl_ordinary_protocol(self):
        self.ordinary_round(self.jsonl)

    def test_generation_mcp_ordinary_protocol(self):
        self.ordinary_round(self.mcp)


    def cli(self, *flags, content=None):
        # Exercise the real command, either the source or the actual zipapp
        # that loaded this test; never a replacement for the bound Worktree.
        program = getattr(project_cli.__loader__, "archive", None)
        command = ([sys.executable, "-I", program] if program else
                   [sys.executable, "-m", "memorystrata"])
        cwd = self.root if program else Path(__file__).resolve().parents[1]
        run = subprocess.run(
            command + ["project", "handoff", "--home", str(self.w.root),
                       "--scope", "unit", "--task", "alpha", "--level", "private",
                       "--harness", "codex", *flags],
            input=b"" if content is None else json.dumps(content).encode("utf-8"),
            cwd=cwd, capture_output=True, timeout=60, check=True,
        )
        return json.loads(run.stdout)

    def test_generation_cli_ordinary_protocol(self):
        self.assertEqual(self.cli(), {"status": "absent"})
        initial = self.cli("--acquire-generation")
        self.assertEqual(initial, {"status": "absent", "generation": "fixture-round", "version": None})
        generation = ("--expected-generation", initial["generation"])
        self.assertEqual(self.cli(*generation, "--previous-none"), initial)
        self.assertEqual(list((self.w.root / "work").iterdir()), [])
        first = self.cli(*generation, "--previous-none", "--write", content=handoff("ordinary first"))
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["generation"], initial["generation"])
        self.assertEqual(first["device_id"], "fixture-device")
        self.assertEqual(first["harness"], "codex")
        self.assertTrue(first["same_device"])
        second = self.cli(*generation, "--previous", first["version"], "--write",
                          content=handoff("ordinary second"))
        self.assertEqual(second["status"], "ready")
        self.assertEqual(second["content"], handoff("ordinary second"))
        self.assertNotEqual(first["version"], second["version"])
        before = [file.read_bytes() for file in (self.w.root / "work").iterdir()]
        self.assertEqual(self.cli(*generation, "--previous", second["version"]), second)
        self.assertEqual(self.cli("--acquire-generation"), second)
        self.assertEqual(self.cli(), second)
        self.assertEqual([file.read_bytes() for file in (self.w.root / "work").iterdir()], before)

    def test_cli_legacy_write_version_contract(self):
        self.assertEqual(self.cli(), {"status": "absent"})
        # All new flags omitted: existing first write and explicit previous
        # version update are still the same ordinary supported operations.
        first = self.cli("--write", content=handoff("legacy first"))
        self.assertEqual(first["status"], "ready")
        self.assertEqual(self.cli(), first)
        second = self.cli("--write", "--previous", first["version"], content=handoff("legacy second"))
        self.assertEqual(second["status"], "ready")
        self.assertEqual(second["content"], handoff("legacy second"))
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(self.cli(), second)


class GenerationCLIParameters(unittest.TestCase):
    """Pure argument-shape assertions, not an authorization or stale-write test."""

    def setUp(self):
        self.parser = ArgumentParser()
        project_cli.register(self.parser.add_subparsers(dest="command", required=True))
        self.base = ["project", "handoff", "--home", "unused-fixture-location",
                     "--task", "alpha", "--level", "private"]
        self.named = {"action": "handoff", "task": "alpha", "level": "private"}

    def parse(self, *options):
        return self.parser.parse_args([*self.base, *options])

    def test_normal_generation_parameter_shapes(self):
        # Only record what the CLI would send. This stub has no workspace,
        # no session/permission/ledger and performs no handoff operation.
        recorder = unittest.mock.Mock()
        recorder.call.side_effect = lambda request: request
        form = project_cli._one_shot_handoff
        self.assertEqual(form(recorder, self.parse()), self.named)
        self.assertEqual(form(recorder, self.parse("--acquire-generation")),
                         {**self.named, "expected_generation": None})
        self.assertEqual(form(recorder, self.parse("--expected-generation", "fixture-round", "--previous-none")),
                         {**self.named, "expected_generation": "fixture-round", "previous": None})
        self.assertEqual(form(recorder, self.parse("--expected-generation", "fixture-round",
                                                   "--previous", "fixture-version")),
                         {**self.named, "expected_generation": "fixture-round", "previous": "fixture-version"})
        payload = handoff("shape fixture")
        with patch.object(project_cli, "request", return_value=payload):
            self.assertEqual(form(recorder, self.parse("--write")),
                             {**self.named, "content": payload, "previous": None})
            # The previously unambiguous long-option prefixes stay usable.
            self.assertEqual(form(recorder, self.parse("--write", "--pre", "fixture-version")),
                             {**self.named, "content": payload, "previous": "fixture-version"})

    def test_generation_parameter_mutual_exclusion_and_format(self):
        recorder = unittest.mock.Mock()
        # These are parse/format failures only: none reaches the Client,
        # reads input, builds a workspace or attempts a handoff.
        for options in (
                ("--acquire-generation", "--expected-generation", "fixture-round"),
                ("--expected-generation", "fixture-round", "--previous", "fixture-version", "--previous-none")):
            with self.subTest(options=options), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                self.parse(*options)
        for options in (
                ("--acquire-generation", "--write"),
                ("--acquire-generation", "--previous", "fixture-version"),
                ("--acquire-generation", "--previous-none"),
                ("--expected-generation", "fixture-round"),
                ("--expected-generation", "fixture-round", "--write"),
                ("--expected-generation", "not a valid id", "--previous-none"),
                ("--previous-none",),
                ("--previous", "fixture-version")):
            with self.subTest(options=options), patch.object(project_cli, "request") as read:
                with self.assertRaises(Invalid):
                    project_cli._one_shot_handoff(recorder, self.parse(*options))
                read.assert_not_called()
        recorder.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
