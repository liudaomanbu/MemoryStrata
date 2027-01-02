"""Ordinary temporary Git fixtures only; no real vault/host or physical probes."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from memorystrata import vault_native as native


MANIFEST = ".strata/manifest.json"
RAW1 = ".strata/raw/one.md"
RAW2 = ".strata/raw/two.md"
PERSONA = "personas/neo/events/one.json"


def snapshot():
    return {RAW1: b"fixture one\n", RAW2: b"fixture two\n", PERSONA: b'{"after":null}\n'}


def sealed(files):
    return {**files, MANIFEST: json.dumps({k: sha256(v).hexdigest() for k, v in files.items()},
                                         sort_keys=True).encode() + b"\n"}


def replay(current, previous):
    # A genuinely checked synthetic manifest and append-only event closure.
    # This is NOT the project's future full Journal/persona replay integration.
    if not current:
        if previous:
            raise native.VaultError("fixture_original_removed")
        return frozenset()
    listed = json.loads(current[MANIFEST])
    for name, digest in listed.items():
        if sha256(current[name]).hexdigest() != digest:
            raise native.VaultError("fixture_blob_mismatch")
    for name, body in (previous or {}).items():
        if name != MANIFEST and current.get(name) != body:
            raise native.VaultError("fixture_original_removed")
    return frozenset(listed) | {MANIFEST}


@skipUnless(shutil.which("git"), "requires Git")
class VaultNativeTests(TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp).resolve()
        self.repo = self.root / "ordinary-vault"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "--initial-branch=main", "--template=")
        self.write(self.repo, "human.md", b"human old\n")
        self.write(self.repo, "notes/other.md", b"other\n")
        self.git(self.repo, "add", "human.md", "notes/other.md")
        self.git(self.repo, "commit", "-qm", "fixture root")
        self.base = self.head(self.repo)
        self.epoch = "fixture-policy-1"
        self.tier = "renamed-ordinary"
        self.requirements = frozenset({"ordinary_local"})
        self.capabilities = {"ordinary_local": True, "special_store": False}

    def git(self, root, *args, data=None):
        return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                               "-c", "user.name=Fixture", "-c", "user.email=synthetic@example.invalid",
                               "-C", str(root), *args], input=data, capture_output=True,
                              check=True, timeout=30).stdout

    def head(self, root):
        return self.git(root, "rev-parse", "HEAD").strip().decode()

    def write(self, root, name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def policy(self, _files):
        return native.Protection(self.tier, self.requirements, self.capabilities.copy(), self.epoch)

    def binding(self, root=None, branch="main", generation="generation-1", gd=None):
        root = root or self.repo
        if gd is None:
            gd = Path(os.fsdecode(self.git(root, "rev-parse", "--absolute-git-dir").strip())).resolve()
        return native.Binding.explicit(vault_id="fixture-vault", partition_id="fixture-partition", root=root,
                                       git_dir=gd, common_dir=self.repo / ".git", branch=branch,
                                       generation=generation, managed_prefixes=(".strata/", "personas/neo/"))

    def active(self, binding=None, **kw):
        binding = binding or self.binding()
        return native.VaultNative.activate(binding, expected_head=self.head(Path(binding.root)),
                                           verify_snapshot=replay, protection=self.policy,
                                           lock_timeout=0.04, **kw)

    def reopen(self, vault):
        return native.VaultNative(vault.binding, verify_snapshot=replay, protection=self.policy, lock_timeout=0.04)

    def publish(self, vault, *, operation="fixture-one", data=None, after=0):
        return vault.publish(operation, self.head(vault.root), sealed(snapshot()) if data is None else data,
                             after=after)

    def linked(self, branch="trial/one"):
        root = self.root / "linked vault"
        self.git(self.repo, "worktree", "add", "-qb", branch, str(root))
        return root

    def test_first_snapshot_keeps_human_index_and_worktree_and_next_commit(self):
        self.write(self.repo, "human.md", b"human staged\n")
        self.git(self.repo, "add", "human.md")
        self.write(self.repo, "human.md", b"human later uncommitted\n")
        self.write(self.repo, "untracked.md", b"not staged\n")
        self.write(self.repo, "notes/other.md", b"edited not staged\n")
        vault = self.active()
        human_index = vault._index_entries()[1]
        result = self.publish(vault)
        self.assertEqual(result.status, "published")
        self.assertNotEqual(result.commit, self.base)
        self.assertEqual(vault._index_entries()[1], human_index)
        self.assertEqual(self.git(self.repo, "show", result.commit + ":human.md"), b"human old\n")
        self.assertEqual(self.git(self.repo, "show", ":human.md"), b"human staged\n")
        self.assertEqual((self.repo / "human.md").read_bytes(), b"human later uncommitted\n")
        self.assertEqual((self.repo / "untracked.md").read_bytes(), b"not staged\n")
        self.assertEqual((self.repo / "notes/other.md").read_bytes(), b"edited not staged\n")
        self.assertEqual(dict(vault.read().files), sealed(snapshot()))
        self.git(self.repo, "commit", "-qm", "human ordinary commit")
        self.assertEqual(self.git(self.repo, "show", "HEAD:human.md"), b"human staged\n")
        self.assertEqual(self.git(self.repo, "show", "HEAD:" + RAW1), snapshot()[RAW1])
        self.assertEqual(dict(vault.read().files), sealed(snapshot()))

    def test_increment_and_same_original_idempotence(self):
        vault = self.active()
        one = self.publish(vault)
        retry = self.publish(vault)
        self.assertEqual(retry, one)
        with self.assertRaisesRegex(native.VaultError, "operation_id_conflict"):
            self.publish(vault, data=sealed({**snapshot(), ".strata/raw/extra.md": b"extra"}))
        two_files = sealed({**snapshot(), ".strata/raw/extra.md": b"extra"})
        two = self.publish(vault, operation="fixture-two", data=two_files, after=1)
        self.assertEqual(two.status, "published")
        self.assertEqual(dict(vault.read().files), two_files)
        self.assertEqual(self.git(self.repo, "show", two.commit + ":human.md"), b"human old\n")

    def test_after_zero_still_cannot_remove_original(self):
        vault = self.active()
        accepted = self.publish(vault).commit
        with self.assertRaisesRegex(native.VaultError, "snapshot_replay_failed"):
            self.publish(vault, operation="second", data=sealed({RAW2: b"fixture two\n"}), after=0)
        self.assertEqual(self.head(self.repo), accepted)

    def _assert_trial_human_path_rejected(self, *, expected_disk=None):
        linked = self.linked()
        human = linked / "human.md"
        # Checkout may materialize CRLF when Git core.autocrlf is enabled.
        # The human worktree bytes and the committed/staged blob are distinct.
        disk_before = human.read_bytes()
        self.assertIn(disk_before, (b"human old\n", b"human old\r\n"))
        if expected_disk is not None:
            self.assertEqual(disk_before, expected_disk)
        vault = self.active(self.binding(linked, "trial/one"))
        self.assertEqual(human.read_bytes(), disk_before)
        self.assertEqual(self.head(linked), self.base)
        self.assertEqual(self.head(self.repo), self.base)
        staged_oid = self.git(linked, "rev-parse", ":human.md").strip().decode()
        staged_before = self.git(linked, "cat-file", "blob", staged_oid)
        committed_before = self.git(linked, "show", self.base + ":human.md")
        self.assertEqual(staged_before, b"human old\n")
        self.assertEqual(committed_before, staged_before)
        index_before = vault.index.read_bytes()
        state_before = vault.state_path.read_bytes()
        objects_before = self.git(linked, "count-objects", "-v")
        self.assertFalse(vault.index_lock.exists())

        with self.assertRaisesRegex(native.VaultError, "^invalid_managed_snapshot$"):
            self.publish(vault, data=sealed({**snapshot(), "human.md": b"must not write"}))
        self.assertEqual(human.read_bytes(), disk_before)
        self.assertEqual(vault.index.read_bytes(), index_before)
        self.assertEqual(self.git(linked, "rev-parse", ":human.md").strip().decode(), staged_oid)
        self.assertEqual(self.git(linked, "cat-file", "blob", staged_oid), staged_before)
        self.assertEqual(self.git(linked, "show", self.base + ":human.md"), committed_before)
        self.assertEqual(self.head(linked), self.base)
        self.assertEqual(self.head(self.repo), self.base)
        self.assertEqual(vault.state_path.read_bytes(), state_before)
        self.assertEqual(self.git(linked, "count-objects", "-v"), objects_before)
        self.assertFalse(vault.index_lock.exists())
        self.assertFalse((linked / RAW1).exists())

    def test_human_paths_not_permitted_even_in_trial(self):
        self._assert_trial_human_path_rejected()

    def test_human_paths_not_permitted_even_in_trial_with_local_autocrlf(self):
        # Explicitly reproduce Git's CRLF checkout in this temporary fixture;
        # never alter the user's or runner's global Git configuration.
        self.git(self.repo, "config", "--local", "core.autocrlf", "true")
        self._assert_trial_human_path_rejected(expected_disk=b"human old\r\n")

    def test_wrong_worktree_and_branch_and_generation(self):
        linked = self.linked()
        with self.assertRaises(native.VaultError):
            self.binding(linked, "trial/one", gd=self.repo / ".git")
        with self.assertRaises(native.VaultError):
            self.binding(linked, "main")
        vault = self.active()
        with self.assertRaises(native.VaultError):
            self.active(self.binding(linked, "trial/one", generation="generation-2"))
        new = self.active(self.binding(linked, "trial/one", generation="generation-2"),
                          previous_generation="generation-1")
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            vault.read()
        self.assertEqual(self.publish(new).status, "published")
        self.assertEqual(self.head(self.repo), self.base)
        self.assertFalse((self.repo / RAW1).exists())

    def test_detached_checkout_invalidates_old_handle(self):
        vault = self.active()
        self.git(self.repo, "checkout", "--detach", "-q", self.base)
        with self.assertRaises(native.VaultError):
            vault.read()
        with self.assertRaises(native.VaultError):
            self.binding()

    def test_unreferenced_worktree_and_nested_persona_git_fail_closed(self):
        vault = self.active()
        self.write(self.repo, ".strata/orphan.md", b"unreferenced fixture")
        with self.assertRaises(native.VaultError):
            self.publish(vault)
        self.assertEqual((self.repo / ".strata/orphan.md").read_bytes(), b"unreferenced fixture")
        (self.repo / ".strata/orphan.md").unlink()  # fixture only
        self.write(self.repo, "personas/neo/.git/HEAD", b"fixture nested marker")
        with self.assertRaises(native.VaultError):
            self.publish(vault)
        self.assertEqual(self.head(self.repo), self.base)

    def test_unreferenced_candidate_and_path_alias_refused_before_objects(self):
        vault = self.active()
        original = native._git
        commands = []
        def record(root, *args, **kw):
            commands.append(args)
            return original(root, *args, **kw)
        with patch.object(native, "_git", side_effect=record):
            with self.assertRaisesRegex(native.VaultError, "unreferenced_or_unverified"):
                self.publish(vault, data={**sealed(snapshot()), ".strata/extra.md": b"unreferenced"})
            with self.assertRaises(native.VaultError):
                self.publish(vault, data=sealed({**snapshot(), ".STRATA/alias.md": b"alias"}))
        self.assertFalse(any(a[:2] == ("hash-object", "-w") or a[0] == "commit-tree" for a in commands))

    def test_protection_custom_tier_missing_or_unknown_before_object_write(self):
        vault = self.active()
        self.tier = "custom-renamed-tier"
        self.requirements = frozenset({"ordinary_local", "special_store"})
        original = native._git
        commands = []
        def record(root, *args, **kw):
            commands.append(args)
            return original(root, *args, **kw)
        for value in [False, None, "missing"]:
            if value == "missing":
                self.capabilities.pop("special_store", None)
            else:
                self.capabilities["special_store"] = value
            with patch.object(native, "_git", side_effect=record):
                with self.assertRaisesRegex(native.VaultError, "protection_capability_missing"):
                    self.publish(vault)
        self.assertFalse(any(a[:2] == ("hash-object", "-w") or a[0] == "commit-tree" for a in commands))
        self.assertEqual(self.head(self.repo), self.base)
        self.assertFalse((self.repo / RAW1).exists())

    def test_policy_change_after_preparation_stops_before_cas(self):
        vault = self.active()
        original = vault._stage
        def stage(*args):
            result = original(*args)
            self.epoch = "fixture-policy-2"
            return result
        with patch.object(vault, "_stage", side_effect=stage):
            with self.assertRaisesRegex(native.VaultError, "publish_policy_changed"):
                self.publish(vault)
        self.assertEqual(self.head(self.repo), self.base)

    def test_linked_worktree_actual_index_lock_precedes_cas(self):
        linked = self.linked()
        vault = self.active(self.binding(linked, "trial/one"))
        self.assertNotEqual(vault.gd, vault.cd)
        self.assertEqual(vault.index_lock, vault.gd / "index.lock")
        primary_lock = vault.cd / "index.lock"
        primary_lock.write_bytes(b"fixture unrelated primary lock")
        original = native._git
        checked = []
        def inspect(root, *args, **kw):
            if args[0] == "update-ref":
                self.assertTrue(vault.index_lock.is_file())
                self.assertIn(b"memorystrata-native-index-lock", vault.index_lock.read_bytes())
                self.assertEqual(primary_lock.read_bytes(), b"fixture unrelated primary lock")
                self.assertEqual(self.head(linked), self.base)
                checked.append(True)
            return original(root, *args, **kw)
        with patch.object(native, "_git", side_effect=inspect):
            self.assertEqual(self.publish(vault).status, "published")
        self.assertEqual(checked, [True])
        self.assertFalse(vault.index_lock.exists())
        self.assertEqual(primary_lock.read_bytes(), b"fixture unrelated primary lock")
        self.assertEqual(self.head(self.repo), self.base)

    def test_external_actual_index_lock_never_removed_and_no_cas(self):
        linked = self.linked()
        vault = self.active(self.binding(linked, "trial/one"))
        vault.index_lock.write_bytes(b"fixture external holder")
        result = self.publish(vault)
        self.assertEqual(result.status, "reconcile_required")
        self.assertEqual(self.head(linked), self.base)
        self.assertEqual(vault.index_lock.read_bytes(), b"fixture external holder")
        with self.assertRaisesRegex(native.VaultError, "unknown_index_lock_owner"):
            self.reopen(vault).reconcile()
        self.assertEqual(vault.index_lock.read_bytes(), b"fixture external holder")
        vault.index_lock.unlink()  # simulated external owner finishes
        self.assertEqual(self.reopen(vault).reconcile().status, "not_accepted")
        self.assertEqual(self.publish(vault).status, "not_accepted")

    def cas_fault(self, vault, *, applied):
        original = native._git
        calls = []
        def fault(root, *args, **kw):
            if args[0] == "update-ref":
                self.assertTrue(vault.index_lock.exists())
                calls.append(args)
                if applied:
                    original(root, *args, **kw)
                raise native._GitError("fixture_missing_cas_receipt")
            return original(root, *args, **kw)
        with patch.object(native, "_git", side_effect=fault):
            result = self.publish(vault)
        self.assertEqual(result.status, "reconcile_required")
        self.assertEqual(len(calls), 1)
        return calls[0][-2]

    def test_before_cas_failure_no_replay_or_human_change(self):
        vault = self.active()
        self.write(self.repo, "human.md", b"human staged\n")
        self.git(self.repo, "add", "human.md")
        target = self.cas_fault(vault, applied=False)
        self.assertEqual(self.head(self.repo), self.base)
        result = self.reopen(vault).reconcile()
        self.assertEqual(result.status, "not_accepted")
        self.assertNotEqual(target, self.base)
        self.assertEqual(self.git(self.repo, "show", ":human.md"), b"human staged\n")
        self.assertFalse((self.repo / RAW1).exists())
        self.assertEqual(self.publish(vault).status, "not_accepted")

    def test_after_cas_unknown_reads_current_and_reconcile_never_replays(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        self.assertEqual(self.head(self.repo), target)
        fresh = self.reopen(vault)
        view = fresh.read()
        self.assertTrue(view.materialization_pending)
        self.assertEqual(view.commit, target)
        self.assertEqual(dict(view.files), sealed(snapshot()))
        self.assertFalse((self.repo / RAW1).exists())
        original = native._git
        def no_cas(root, *args, **kw):
            if args[0] == "update-ref":
                self.fail("reconcile must not replay CAS")
            return original(root, *args, **kw)
        with patch.object(native, "_git", side_effect=no_cas):
            self.assertEqual(fresh.reconcile(), native.PublishResult("published", target))
            self.assertEqual(fresh.reconcile(), native.PublishResult("clean", target))
        self.assertEqual((self.repo / RAW1).read_bytes(), snapshot()[RAW1])
        self.assertEqual(self.publish(fresh).commit, target)

    def test_after_cas_rollback_is_not_misclassified_as_never_accepted(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        self.git(self.repo, "update-ref", "refs/heads/main", self.base, target)
        with self.assertRaises(native.VaultError):
            self.reopen(vault).reconcile()
        self.assertEqual(self.head(self.repo), self.base)
        self.assertEqual(self.git(self.repo, "show", target + ":" + RAW1), snapshot()[RAW1])

    def test_partial_path_materialization_and_old_index_recovered(self):
        vault = self.active()
        first = self.publish(vault)
        data = sealed({**snapshot(), ".strata/raw/three.md": b"three\n", ".strata/raw/four.md": b"four\n"})
        original = vault._materialize_path
        changed = []
        def stop(state, name, before, after):
            original(state, name, before, after)
            if before != after:
                changed.append(name)
                if len(changed) == 2:
                    raise OSError("fixture interruption")
        with patch.object(vault, "_materialize_path", side_effect=stop):
            result = self.publish(vault, operation="fixture-two", data=data, after=1)
        self.assertEqual(result.status, "accepted_pending")
        self.assertNotEqual(result.commit, first.commit)
        self.assertEqual(dict(self.reopen(vault).read().files), data)
        self.assertEqual(self.reopen(vault).reconcile().status, "published")
        self.assertEqual(dict(vault.read().files), data)
        self.assertEqual(vault._index_entries()[0], vault._tree(result.commit)[0])

    def test_index_already_new_but_files_old_reconcile_only_managed_paths(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        old, new = vault._tree(self.base)[0], vault._tree(target)[0]
        vault._update_index(vault.index, old, new)  # ordinary fixture partial-state construction
        self.write(self.repo, RAW1, snapshot()[RAW1])
        self.write(self.repo, "human.md", b"manual staged\n")
        self.git(self.repo, "add", "human.md")
        human = vault._index_entries()[1]
        self.assertEqual(self.reopen(vault).reconcile().status, "published")
        self.assertEqual(vault._index_entries()[1], human)
        self.assertEqual((self.repo / RAW2).read_bytes(), snapshot()[RAW2])

    def test_third_state_editor_value_preserved_no_partial_overwrite(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        self.write(self.repo, RAW2, b"fixture editor third state")
        fresh = self.reopen(vault)
        with self.assertRaisesRegex(native.VaultError, "third_state"):
            fresh.read()
        with self.assertRaisesRegex(native.VaultError, "third_state"):
            fresh.reconcile()
        self.assertEqual((self.repo / RAW2).read_bytes(), b"fixture editor third state")
        self.assertFalse((self.repo / RAW1).exists())
        self.assertEqual(self.head(self.repo), target)
        self.assertEqual(self.git(self.repo, "show", target + ":" + RAW2), snapshot()[RAW2])

    def test_external_index_third_state_preserved(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        self.write(self.repo, RAW2, b"fixture editor new")
        self.git(self.repo, "add", RAW2)
        with self.assertRaises(native.VaultError):
            self.reopen(vault).reconcile()
        self.assertEqual(self.git(self.repo, "show", ":" + RAW2), b"fixture editor new")
        self.assertEqual(self.head(self.repo), target)

    def test_own_crash_lock_marker_recovered_unknown_lock_not_deleted(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        pending = vault._load()["pending"]
        vault.index_lock.write_bytes(vault._lock_marker(pending))
        self.assertEqual(self.reopen(vault).reconcile(), native.PublishResult("published", target))
        self.assertFalse(vault.index_lock.exists())

    def test_frontier_rejects_human_removal_even_if_later_restores_same_tree(self):
        vault = self.active()
        accepted = self.publish(vault).commit
        self.git(self.repo, "rm", "--cached", "-q", RAW1)
        self.git(self.repo, "commit", "-qm", "fixture bad managed deletion")
        removed = self.head(self.repo)
        with self.assertRaisesRegex(native.VaultError, "accepted_managed_history_changed"):
            self.reopen(vault).read()
        self.git(self.repo, "add", RAW1)
        self.git(self.repo, "commit", "-qm", "fixture managed restored")
        self.assertEqual(vault._tree(self.head(self.repo))[0], vault._tree(accepted)[0])
        with self.assertRaisesRegex(native.VaultError, "accepted_managed_history_changed"):
            self.reopen(vault).read()
        self.assertEqual(self.git(self.repo, "show", accepted + ":" + RAW1), snapshot()[RAW1])
        self.assertNotEqual(self.head(self.repo), removed)

    def test_real_cas_blocks_concurrent_normal_commit_before_index_sync(self):
        vault = self.active()
        self.write(self.repo, "human.md", b"human staged\n")
        self.git(self.repo, "add", "human.md")
        before = self.head(self.repo)
        original = vault._materialize_path
        tried = []
        def attempt(*args):
            if not tried:
                raced = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                                        "-c", "user.name=Fixture", "-c", "user.email=synthetic@example.invalid",
                                        "-C", str(self.repo), "commit", "-qm", "fixture competing commit"],
                                       capture_output=True, timeout=20)
                self.assertNotEqual(raced.returncode, 0)
                self.assertIn(b"index.lock", raced.stderr)
                self.assertNotEqual(self.head(self.repo), before)
                tried.append(True)
            return original(*args)
        with patch.object(vault, "_materialize_path", side_effect=attempt):
            result = self.publish(vault)
        self.assertEqual(result.status, "published")
        self.assertEqual(tried, [True])
        self.git(self.repo, "commit", "-qm", "human after synchronization")
        self.assertEqual(self.git(self.repo, "show", "HEAD:" + RAW1), snapshot()[RAW1])
        self.assertEqual(dict(vault.read().files), sealed(snapshot()))

    def test_trial_merge_preflight_allows_human_only_main_and_rejects_parallel_reflect(self):
        linked = self.linked()
        vault = self.active(self.binding(linked, "trial/one"))
        trial = self.publish(vault).commit
        self.write(self.repo, "human.md", b"main human only")
        self.git(self.repo, "add", "human.md")
        self.git(self.repo, "commit", "-qm", "human during trial")
        main = self.head(self.repo)
        # Actual synthetic merged tree with no text conflicts, not a real merge.
        tree = self.git(self.repo, "merge-tree", "--write-tree", main, trial).splitlines()[0].decode()
        got = vault.preflight_trial_merge(expected_main=main, expected_trial=trial, base=self.base,
                                          candidate_tree=tree)
        self.assertEqual(got, native.PublishResult("managed_only_preflight_passed", tree))
        # An intentionally incomplete human-side candidate still may pass the
        # managed-only test: it must NOT be passed off as the full merge approval.
        trial_tree = self.git(linked, "rev-parse", trial + "^{tree}").strip().decode()
        self.assertNotEqual(trial_tree, tree)
        self.assertEqual(vault.preflight_trial_merge(expected_main=main, expected_trial=trial, base=self.base,
                                                     candidate_tree=trial_tree).status, "managed_only_preflight_passed")
        self.assertEqual(self.head(linked), trial)
        self.write(self.repo, "personas/neo/events/parallel.json", b'{"kind":"Reflect","after":null}')
        self.git(self.repo, "add", "personas/neo/events/parallel.json")
        self.git(self.repo, "commit", "-qm", "fixture unexpected parallel reflect")
        changed = self.head(self.repo)
        conflict_free = self.git(self.repo, "merge-tree", "--write-tree", changed, trial).splitlines()[0].decode()
        with self.assertRaisesRegex(native.VaultError, "accepted_managed_history_changed"):
            vault.preflight_trial_merge(expected_main=changed, expected_trial=trial, base=self.base,
                                        candidate_tree=conflict_free)
        self.assertEqual(self.head(self.repo), changed)
        self.assertEqual(self.head(linked), trial)

    def test_actual_path_alias_and_directory_alias_candidate_refused(self):
        vault = self.active()
        self.write(self.repo, ".STRATA/alias.md", b"fixture alias")
        with self.assertRaises(native.VaultError):
            self.publish(vault)
        self.assertEqual((self.repo / ".STRATA/alias.md").read_bytes(), b"fixture alias")
        (self.repo / ".STRATA/alias.md").unlink()
        (self.repo / ".STRATA").rmdir()
        with self.assertRaises(native.VaultError):
            self.publish(vault, data=sealed({**snapshot(), ".strata/Folder/a.md": b"a",
                                            ".strata/folder/b.md": b"b"}))
        self.assertEqual(self.head(self.repo), self.base)

    def test_unclean_managed_intent_to_add_or_unresolved_operation_blocks(self):
        vault = self.active()
        self.write(self.repo, RAW1, b"")
        self.git(self.repo, "add", "-N", RAW1)
        with self.assertRaises(native.VaultError):
            self.publish(vault)
        self.assertEqual(self.head(self.repo), self.base)
        self.git(self.repo, "rm", "--cached", "-q", "-f", RAW1)
        (self.repo / RAW1).unlink()
        (vault.gd / "MERGE_HEAD").write_text(self.base + "\n", encoding="ascii")
        with self.assertRaisesRegex(native.VaultError, "git_operation_in_progress"):
            self.publish(vault)
        self.assertEqual(self.head(self.repo), self.base)

    def test_reconcile_policy_change_preserves_pending_without_new_materialization(self):
        vault = self.active()
        target = self.cas_fault(vault, applied=True)
        self.epoch = "fixture-policy-2"
        with self.assertRaisesRegex(native.VaultError, "publish_policy_or_target_changed"):
            self.reopen(vault).reconcile()
        self.assertEqual(self.head(self.repo), target)
        self.assertFalse((self.repo / RAW1).exists())
        self.assertEqual(vault._load()["pending"]["target"], target)

    def test_last_moment_editor_replacement_retains_conflicting_original_inode(self):
        vault = self.active()
        self.assertEqual(self.publish(vault).status, "published")
        data = sealed({**snapshot(), ".strata/raw/extra.md": b"new"})
        rename = native.os.rename
        changed = []
        def race(src, dest):
            if src == self.repo / MANIFEST:
                src.write_bytes(b"editor changed manifest between check and move")
                changed.append(dest)
            return rename(src, dest)
        with patch.object(native.os, "rename", side_effect=race):
            result = self.publish(vault, operation="fixture-two", data=data, after=1)
        self.assertEqual(result.status, "accepted_pending")
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0].read_bytes(), b"editor changed manifest between check and move")
        self.assertEqual(self.head(self.repo), result.commit)
        with self.assertRaisesRegex(native.VaultError, "managed_hold_third_state"):
            self.reopen(vault).reconcile()
        self.assertEqual(changed[0].read_bytes(), b"editor changed manifest between check and move")
        self.assertEqual(self.git(self.repo, "show", result.commit + ":" + MANIFEST), data[MANIFEST])

    def test_user_staged_after_memory_cas_cannot_hide_prior_accepted_state(self):
        vault = self.active()
        accepted = self.publish(vault).commit
        self.write(self.repo, RAW1, b"user draft")
        with self.assertRaises(native.VaultError):
            vault.reconcile()
        self.assertEqual(self.head(self.repo), accepted)
        self.assertEqual((self.repo / RAW1).read_bytes(), b"user draft")

    def test_initial_prevalidation_can_retry_but_lost_control_not_fresh_binding(self):
        self.requirements = frozenset({"special_store"})
        with self.assertRaisesRegex(native.VaultError, "protection_capability_missing"):
            self.active()
        self.requirements = frozenset({"ordinary_local"})
        vault = self.active()
        # Simulate a missing control state in this temporary fixture only.
        vault.state_path.unlink()
        with self.assertRaisesRegex(native.VaultError, "unknown_previous_binding"):
            self.active()

    def test_human_git_attributes_do_not_transform_managed_bytes(self):
        self.write(self.repo, ".gitattributes", b"*.md text eol=crlf\n.strata/** export-ignore\n")
        self.git(self.repo, "add", ".gitattributes")
        self.git(self.repo, "commit", "-qm", "fixture human attributes")
        vault = self.active()
        data = sealed({**snapshot(), RAW1: b"first\nsecond\n"})
        self.assertEqual(self.publish(vault, data=data).status, "published")
        self.assertEqual((self.repo / RAW1).read_bytes(), data[RAW1])
        self.assertEqual(dict(vault.read().files), data)

    def test_linked_unicode_human_crlf_partial_stage_keeps_exact_bytes_and_blob(self):
        name = "notes/中文 合成草稿.md"
        original = b"fixture original\r\n"
        staged = b"fixture staged\r\n"
        later = b"fixture staged\r\nfixture later unstaged\r\n"
        self.write(self.repo, ".gitattributes", b"*.md text eol=crlf\n")
        self.write(self.repo, name, original)
        self.git(self.repo, "add", "--", ".gitattributes", name)
        self.git(self.repo, "commit", "-qm", "fixture Unicode CRLF attribute")
        old = self.head(self.repo)
        self.assertEqual(self.git(self.repo, "show", old + ":" + name), b"fixture original\n")

        linked = self.linked()
        self.assertEqual((linked / name).read_bytes(), original)
        self.write(linked, name, staged)
        self.git(linked, "add", "--", name)
        staged_oid = self.git(linked, "rev-parse", ":" + name).strip()
        staged_bytes = self.git(linked, "cat-file", "blob", staged_oid.decode())
        self.assertEqual(staged_bytes, b"fixture staged\n")
        self.write(linked, name, later)
        human_index = self.git(linked, "ls-files", "--stage", "-z", "--", name)
        self.assertTrue(self.git(linked, "diff", "--cached", "--", name))
        self.assertTrue(self.git(linked, "diff", "--", name))

        vault = self.active(self.binding(linked, "trial/one"))
        # Four human entries + six managed entries => DIRC count contains 0x0A.
        # Check the exact real binary index that the lock commits, not a simulated
        # newline converter or a Windows runtime claim.
        data = sealed({**snapshot(), RAW1: b"fixture first\nfixture second\n",
                       ".strata/raw/three.md": b"fixture three\n",
                       ".strata/raw/four.md": b"fixture four\n"})
        expected_indexes = []
        original_index = vault._new_active_index

        def capture_index(*args):
            prepared = original_index(*args)
            self.assertEqual(prepared[:4], b"DIRC")
            self.assertEqual(prepared[8:12], b"\x00\x00\x00\x0a")
            expected_indexes.append(prepared)
            return prepared

        with patch.object(vault, "_new_active_index", side_effect=capture_index):
            result = self.publish(vault, data=data)
        self.assertEqual(result.status, "published")
        self.assertEqual(len(expected_indexes), 1)
        self.assertEqual(vault.index.read_bytes(), expected_indexes[0])
        self.assertFalse(vault.index_lock.exists())
        self.assertEqual(self.head(self.repo), old)
        self.assertEqual(self.git(linked, "show", result.commit + ":" + name), b"fixture original\n")
        self.assertEqual(self.git(linked, "ls-files", "--stage", "-z", "--", name), human_index)
        self.assertEqual(self.git(linked, "rev-parse", ":" + name).strip(), staged_oid)
        self.assertEqual(self.git(linked, "cat-file", "blob", staged_oid.decode()), staged_bytes)
        self.assertEqual((linked / name).read_bytes(), later)
        self.assertEqual((linked / RAW1).read_bytes(), data[RAW1])
        self.assertEqual(dict(vault.read().files), data)
        self.assertEqual((self.repo / name).read_bytes(), original)

        self.git(linked, "commit", "-qm", "fixture human staged portion only")
        self.assertEqual(self.git(linked, "show", "HEAD:" + name), staged_bytes)
        self.assertEqual(self.git(linked, "show", "HEAD:" + RAW1), data[RAW1])
        self.assertEqual((linked / name).read_bytes(), later)
        self.assertEqual(dict(vault.read().files), data)

    def test_constructed_binding_cannot_expand_managed_prefixes_or_accept_no_change(self):
        from dataclasses import replace
        binding = self.binding()
        with self.assertRaises(native.VaultError):
            self.active(replace(binding, managed_prefixes=(".strata", "notes")))
        vault = self.active(binding)
        accepted = self.publish(vault).commit
        with self.assertRaisesRegex(native.VaultError, "managed_snapshot_unchanged"):
            self.publish(vault, operation="new-id")
        self.assertEqual(self.head(self.repo), accepted)

    def test_partial_recovery_path_already_new_then_reverts_before_final_check(self):
        vault = self.active()
        one = self.publish(vault)
        data = sealed({**snapshot(), ".strata/raw/extra.md": b"new"})
        original = vault._materialize_path
        def revert(state, name, before, after):
            original(state, name, before, after)
            if name == ".strata/raw/extra.md":
                (self.repo / MANIFEST).write_bytes(sealed(snapshot())[MANIFEST])
        with patch.object(vault, "_materialize_path", side_effect=revert):
            result = self.publish(vault, operation="fixture-two", data=data, after=1)
        self.assertEqual(result.status, "accepted_pending")
        self.assertNotEqual(result.commit, one.commit)
        with self.assertRaisesRegex(native.VaultError, "managed_worktree_third_state"):
            self.reopen(vault).reconcile()
        self.assertEqual((self.repo / MANIFEST).read_bytes(), sealed(snapshot())[MANIFEST])
        self.assertEqual(self.head(self.repo), result.commit)

    def test_observed_branch_departure_persists_retirement_and_explicit_new_generation(self):
        vault = self.active()
        prior = self.publish(vault).commit
        prior_state = vault._load()
        self.git(self.repo, "checkout", "-qb", "other")
        with self.assertRaisesRegex(native.VaultError, "inactive_or_wrong_branch"):
            vault.read()
        self.assertEqual(vault._load(check_binding=False)["revoked"], ["generation-1"])
        self.git(self.repo, "checkout", "-q", "main")
        for old in (vault, self.reopen(vault)):
            with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
                old.read()
            with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
                self.publish(old, operation="stale", data=sealed({**snapshot(), ".strata/raw/extra.md": b"extra"}))
        self.assertEqual(self.head(self.repo), prior)
        fresh = self.active(self.binding(generation="generation-2"), previous_generation="generation-1")
        state = fresh._load()
        self.assertEqual(state["frontier"], prior_state["frontier"])
        self.assertEqual(state["frontier_digest"], prior_state["frontier_digest"])
        self.assertEqual(state["operations"], prior_state["operations"])
        self.assertEqual(state["generations"], ["generation-1", "generation-2"])
        self.assertEqual(state["revoked"], ["generation-1"])
        self.assertEqual(dict(fresh.read().files), sealed(snapshot()))
        self.assertEqual(self.publish(fresh, operation="fixture-new", after=1,
            data=sealed({**snapshot(), ".strata/raw/extra.md": b"extra"})).status, "published")

    def test_new_generation_preserves_already_accepted_frontier_and_pending_original_intent(self):
        vault = self.active()
        first = self.publish(vault).commit
        wanted = sealed({**snapshot(), ".strata/raw/extra.md": b"extra"})
        real_git = native._git
        def lost(root, *args, **kw):
            output = real_git(root, *args, **kw)
            if args[0] == "update-ref":
                raise native._GitError("fixture_lost_reply")
            return output
        with patch.object(native, "_git", side_effect=lost):
            result = self.publish(vault, operation="fixture-pending", data=wanted, after=1)
        self.assertEqual(result.status, "reconcile_required")
        original = vault._load()
        pending = original["pending"]
        self.assertEqual(original["frontier"], first)
        self.assertEqual(pending["generation"], "generation-1")
        self.assertEqual(pending["phase"], "cas_started")
        # Actual Git branch switch at the same tip preserves the partial state.
        self.git(self.repo, "checkout", "-qb", "away")
        with self.assertRaises(native.VaultError):
            vault.reconcile()
        self.git(self.repo, "checkout", "-q", "main")
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            self.reopen(vault).reconcile()
        fresh = self.active(self.binding(generation="generation-2"), previous_generation="generation-1")
        now = fresh._load()
        self.assertEqual(now["frontier"], original["frontier"])
        self.assertEqual(now["frontier_digest"], original["frontier_digest"])
        self.assertEqual(now["operations"], original["operations"])
        self.assertEqual(now["pending"], pending)
        self.assertEqual(now["revoked"], ["generation-1"])
        self.assertEqual(self.head(self.repo), pending["target"])
        def no_cas(root, *args, **kw):
            if args[0] == "update-ref":
                self.fail("new binding must not replay earlier unknown CAS")
            return real_git(root, *args, **kw)
        with patch.object(native, "_git", side_effect=no_cas):
            self.assertEqual(fresh.reconcile(), native.PublishResult("published", pending["target"]))
        self.assertEqual(dict(fresh.read().files), wanted)
        self.assertEqual(fresh._load()["generations"], ["generation-1", "generation-2"])

    def test_human_commit_and_same_branch_checkout_do_not_retire_generation(self):
        vault = self.active()
        self.assertEqual(self.publish(vault).status, "published")
        self.write(self.repo, "human.md", b"ordinary human commit")
        self.git(self.repo, "add", "human.md")
        self.git(self.repo, "commit", "-qm", "human continuation")
        self.git(self.repo, "checkout", "-q", "main")
        self.assertEqual(dict(vault.read().files), sealed(snapshot()))
        self.assertEqual(vault._load()["generations"], ["generation-1"])
        self.assertEqual(vault._load()["revoked"], [])

    def test_unobserved_checkout_roundtrip_is_detected_by_actual_head_reflog(self):
        vault = self.active()
        self.git(self.repo, "checkout", "-qb", "unobserved")
        self.git(self.repo, "checkout", "-q", "main")
        # No module call at all while away. Reopen directly at main.
        with self.assertRaisesRegex(native.VaultError, "binding_lifecycle_departed"):
            self.reopen(vault).read()
        self.assertEqual(vault._load(check_binding=False)["revoked"], ["generation-1"])
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            vault.read()

    def test_no_head_reflog_is_explicitly_unobservable_and_lifecycle_notice_retires(self):
        # Only ordinary temporary fixture Git config/log. No physical link or
        # protection probes. A disabled HEAD log alone is not departure proof.
        self.git(self.repo, "config", "core.logAllRefUpdates", "false")
        (self.repo / ".git/logs/HEAD").unlink()
        vault = self.active()
        self.assertIsNone(vault._load()["head_log"])
        self.git(self.repo, "checkout", "-qb", "not_observable")
        self.git(self.repo, "checkout", "-q", "main")
        self.assertIsNone(vault._head_log())
        # Deliberate documented limitation: without actual log/callback the
        # completely invisible roundtrip cannot be inferred from current HEAD.
        self.assertEqual(vault.read().commit, self.base)
        self.assertEqual(vault._load()["revoked"], [])
        vault.invalidate_binding()  # trusted lifecycle owner observed departure
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            self.reopen(vault).read()
        fresh = self.active(self.binding(generation="generation-2"), previous_generation="generation-1")
        self.assertEqual(fresh.read().commit, self.base)

    def test_observed_checkout_with_no_head_reflog_still_retires_persistently(self):
        self.git(self.repo, "config", "core.logAllRefUpdates", "false")
        (self.repo / ".git/logs/HEAD").unlink()
        vault = self.active()
        self.git(self.repo, "checkout", "--detach", "-q", self.base)
        with self.assertRaisesRegex(native.VaultError, "inactive_or_wrong_branch"):
            vault.read()
        self.git(self.repo, "checkout", "-q", "main")
        self.assertIsNone(vault._head_log())
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            self.reopen(vault).read()

    def test_simulated_observed_identity_mismatch_retires_under_original_control(self):
        # Pure simulated identity evidence only; no real physical link/ACL/
        # reparse/mount probing and no movement of the actual control root.
        vault = self.active()
        with patch.object(native.Binding, "verify", side_effect=native.VaultError("binding_identity_changed")):
            with self.assertRaisesRegex(native.VaultError, "binding_identity_changed"):
                vault.read()
        with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
            self.reopen(vault).read()
        self.assertEqual(vault._load(check_binding=False)["revoked"], ["generation-1"])

    def test_unstable_head_log_read_is_not_invented_departure(self):
        vault = self.active()
        with patch.object(vault, "_head_log", side_effect=native.VaultError("file_changed_during_read")):
            with self.assertRaisesRegex(native.VaultError, "file_changed_during_read"):
                vault.read()
        self.assertEqual(vault._load()["revoked"], [])
        self.assertEqual(vault.read().commit, self.base)

    def test_linked_lifecycle_uses_its_own_head_log_not_primary_checkout(self):
        linked = self.linked()
        vault = self.active(self.binding(linked, "trial/one"))
        self.git(self.repo, "checkout", "-qb", "primary_other")
        self.git(self.repo, "checkout", "-q", "main")
        self.assertEqual(vault.read().commit, self.base)
        self.assertEqual(vault._load()["revoked"], [])
        self.git(linked, "checkout", "-qb", "trial/away")
        self.git(linked, "checkout", "-q", "trial/one")
        with self.assertRaisesRegex(native.VaultError, "binding_lifecycle_departed"):
            self.reopen(vault).read()
        self.assertEqual(vault._load(check_binding=False)["revoked"], ["generation-1"])

    def test_current_branch_rename_roundtrip_retires_old_generation_without_module_calls(self):
        vault = self.active()
        accepted = self.publish(vault).commit
        before = vault._load()
        self.git(self.repo, "branch", "-m", "main", "renamed-fixture")
        self.assertEqual(self.git(self.repo, "symbolic-ref", "HEAD").strip(), b"refs/heads/renamed-fixture")
        self.git(self.repo, "branch", "-m", "renamed-fixture", "main")
        self.assertEqual(self.git(self.repo, "symbolic-ref", "HEAD").strip(), b"refs/heads/main")
        suffix = vault._head_log()[before["head_log"]["size"]:]
        self.assertIn(b"Branch: renamed refs/heads/main to refs/heads/renamed-fixture", suffix)
        self.assertIn(b"Branch: renamed refs/heads/renamed-fixture to refs/heads/main", suffix)
        # Reopen first: the old process was not present at either rename.
        with self.assertRaisesRegex(native.VaultError, "binding_lifecycle_departed"):
            self.reopen(vault).read()
        for old in (vault, self.reopen(vault)):
            with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
                old.read()
            with self.assertRaisesRegex(native.VaultError, "binding_generation_changed"):
                self.publish(old, operation="stale-after-rename", after=1,
                             data=sealed({**snapshot(), ".strata/raw/extra.md": b"extra"}))
        state = vault._load(check_binding=False)
        self.assertEqual(state["revoked"], ["generation-1"])
        self.assertEqual(state["frontier"], accepted)
        self.assertEqual(state["operations"], before["operations"])
        self.assertEqual(self.head(self.repo), accepted)
        fresh = self.active(self.binding(generation="generation-2"), previous_generation="generation-1")
        self.assertEqual(dict(fresh.read().files), sealed(snapshot()))

    def test_unbound_branch_rename_and_ordinary_commit_subject_do_not_retire(self):
        vault = self.active()
        self.assertEqual(self.publish(vault).status, "published")
        self.git(self.repo, "branch", "unbound-fixture")
        self.git(self.repo, "branch", "-m", "unbound-fixture", "another-unbound-fixture")
        self.assertEqual(self.git(self.repo, "symbolic-ref", "HEAD").strip(), b"refs/heads/main")
        log = vault._head_log()
        mark = vault._load()["head_log"]
        self.assertNotIn(b"Branch: renamed refs/heads/unbound-fixture to refs/heads/another-unbound-fixture",
                         log[mark["size"]:])
        self.write(self.repo, "human.md", b"ordinary human commit")
        self.git(self.repo, "add", "human.md")
        self.git(self.repo, "commit", "-qm", "Branch: renamed refs/heads/main to refs/heads/word-only")
        self.assertEqual(dict(self.reopen(vault).read().files), sealed(snapshot()))
        self.assertEqual(vault._load()["generations"], ["generation-1"])
        self.assertEqual(vault._load()["revoked"], [])
        self.assertEqual(self.publish(vault, operation="ordinary-continued", after=1,
                       data=sealed({**snapshot(), ".strata/raw/extra.md": b"extra"})).status, "published")
