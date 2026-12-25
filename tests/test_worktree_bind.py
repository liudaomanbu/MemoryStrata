"""Actual Git worktrees and a wholly synthetic vault; no real host or data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import which
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from memorystrata import worktree_bind as binding
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid, Stale
from test_workspace import handoff, task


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

    def test_separate_rounds_blank_and_fail_closed_guard(self):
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
            with patch.object(self.w, "handoff", side_effect=AssertionError("legacy handoff forbidden")):
                self.assertEqual(binding.guarded_handoff(self.w, same, self.linked, live,
                                 expectation=ident, local_environment=True), {"status": "denied"})
                self.assertEqual(binding.guarded_handoff(self.w, same, self.linked, live,
                                 expectation=ident, content=handoff("changed"),
                                 local_environment=True), {"status": "denied"})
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
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
