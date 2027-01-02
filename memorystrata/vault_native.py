"""Explicitly bound, ordinary Git worktree publication core (Q-G3).

This is an in-process storage primitive, not a broker or a permission issuer.
The caller must already own the bound partition, serialize policy changes with
this operation, and supply its current closure/replay and physical protection
checks. No default policy, discovery, remote operation or host integration.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha1, sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
from tempfile import TemporaryDirectory
import time
from types import MappingProxyType
import unicodedata
from uuid import uuid4


MAX_MANAGED_BYTES = 64 * 1024 * 1024
MAX_CONTROL_BYTES = 64 * 1024 * 1024
MAX_HISTORY = 10000
MAX_MANAGED_PATHS = 50000
_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_INDEX_DEBUG = re.compile(rb"  ctime: [^\n]*\n  mtime: [^\n]*\n  dev: [^\n]*\n  uid: [^\n]*\n  size: [^\n]*\tflags: ([0-9a-f]+)\n")


class VaultError(ValueError):
    """Fixed reasons; never return Git stderr or arbitrary user paths."""


class _GitError(VaultError):
    pass


def _need(ok, reason):
    if not ok:
        raise VaultError(reason)


def _token(value):
    return type(value) is str and _TOKEN.fullmatch(value) is not None


def _oid(value):
    return type(value) is str and _OID.fullmatch(value) is not None


def _path_name(value):
    _need(type(value) is str and value and len(value.encode("utf-8")) <= 4096
          and value == unicodedata.normalize("NFC", value), "invalid_managed_path")
    parts = value.split("/")
    _need(all(p and p not in (".", "..") and p.casefold() != ".git"
              and not p.endswith((" ", ".")) and not PureWindowsPath(p).is_reserved()
              and not re.search(r'[\\:<>"|?*\x00-\x1f\x7f]', p)
              and not p.startswith(".native-hold-") for p in parts), "invalid_managed_path")
    return value


def _fold(value):
    return unicodedata.normalize("NFC", value).casefold()


def _prefixes(values):
    _need(type(values) in (tuple, list) and values, "managed_prefixes_required")
    out = tuple(sorted(_path_name(x.removesuffix("/")) for x in values if type(x) is str))
    _need(len(out) == len(values) == len({_fold(x) for x in out})
          and all(x == ".strata" or (x.startswith("personas/") and x.count("/") == 1)
                  for x in out) and ".strata" in out, "invalid_managed_prefixes")
    return out


def _id(info):
    _need(info.st_ino > 0, "filesystem_identity_unavailable")
    return info.st_dev, info.st_ino


def _plain(info):
    return not stat.S_ISLNK(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _checked_path(raw, *, directory):
    _need(isinstance(raw, (str, Path)), "invalid_binding_path")
    p = Path(raw)
    _need(p.is_absolute() and p != p.parent and ".." not in p.parts
          and not re.search(r"[\r\n\x00]", str(p)), "invalid_binding_path")
    current = Path(p.anchor)
    for part in p.parts[1:]:
        current /= part
        info = current.lstat()
        _need(_plain(info) and (stat.S_ISDIR(info.st_mode) if current != p or directory
                                else stat.S_ISREG(info.st_mode)), "linked_or_wrong_path_type")
    return p, _id(p.lstat())


def _git(root, *args, data=None, index=None):
    # Do not inherit alternate Git directories, indexes, config injection,
    # replace objects, hooks or model/host environment. No network commands.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP")
           if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ATTR_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1",
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    command = ["git", "-c", "core.hooksPath=" + os.devnull,
               "-c", "core.attributesFile=" + os.devnull,
               "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
               "-c", "core.splitIndex=false", "-c", "core.sparseCheckout=false",
               "-c", "commit.gpgsign=false", "-c", "user.name=MemoryStrata",
               "-c", "user.email=synthetic@example.invalid", "-C", str(root)]
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        return subprocess.run(command + list(args), input=data, env=env, capture_output=True,
                              timeout=60, check=True, **extra).stdout
    except (OSError, subprocess.SubprocessError):
        raise _GitError("git_outcome_unavailable") from None


def _git_text(root, *args):
    return _git(root, *args).rstrip(b"\r\n").decode("utf-8")


def _relative_git_path(root, value):
    p = Path(value)
    return Path(os.path.abspath(root / p if not p.is_absolute() else p))


@dataclass(frozen=True)
class Binding:
    vault_id: str
    partition_id: str
    root: str
    git_dir: str
    common_dir: str
    root_id: tuple
    git_id: tuple
    common_id: tuple
    ref: str
    generation: str
    managed_prefixes: tuple

    @classmethod
    def explicit(cls, *, vault_id, partition_id, root, git_dir, common_dir,
                 branch, generation, managed_prefixes):
        """Register only the caller-supplied exact location; no automatic binding."""
        _need(all(_token(x) for x in (vault_id, partition_id, generation)), "invalid_binding_id")
        _need(type(branch) is str and branch and not branch.startswith("-"), "invalid_branch")
        root, rid = _checked_path(root, directory=True)
        gd, gid = _checked_path(git_dir, directory=True)
        cd, cid = _checked_path(common_dir, directory=True)
        ref = "refs/heads/" + branch
        _git(root, "check-ref-format", ref)
        value = cls(vault_id, partition_id, str(root), str(gd), str(cd), rid, gid, cid,
                    ref, generation, _prefixes(managed_prefixes))
        value.verify()
        return value

    def verify(self):
        _need(all(_token(x) for x in (self.vault_id, self.partition_id, self.generation))
              and type(self.ref) is str and self.ref.startswith("refs/heads/")
              and type(self.managed_prefixes) is tuple and _prefixes(self.managed_prefixes) == self.managed_prefixes,
              "invalid_binding")
        root, rid = _checked_path(self.root, directory=True)
        gd, gid = _checked_path(self.git_dir, directory=True)
        cd, cid = _checked_path(self.common_dir, directory=True)
        _need((rid, gid, cid) == (self.root_id, self.git_id, self.common_id), "binding_identity_changed")
        marker = root / ".git"
        marker_info = marker.lstat()
        _need(_plain(marker_info), "invalid_git_marker")
        if stat.S_ISDIR(marker_info.st_mode):
            _need(marker == gd == cd, "wrong_git_directory")
        else:
            _need(stat.S_ISREG(marker_info.st_mode), "invalid_git_marker")
            raw = _small_file(marker, 4096).rstrip(b"\r\n")
            _need(raw.startswith(b"gitdir: ") and b"\n" not in raw and b"\r" not in raw, "invalid_git_marker")
            _need(_relative_git_path(root, os.fsdecode(raw[8:])) == gd, "wrong_git_directory")
            back = _small_file(gd / "gitdir", 4096).rstrip(b"\r\n")
            common = _small_file(gd / "commondir", 4096).rstrip(b"\r\n")
            _need(_relative_git_path(gd, os.fsdecode(back)) == marker
                  and _relative_git_path(gd, os.fsdecode(common)) == cd, "wrong_worktree_registration")
        _need(_relative_git_path(root, _git_text(root, "rev-parse", "--show-toplevel")) == root
              and _relative_git_path(root, _git_text(root, "rev-parse", "--absolute-git-dir")) == gd
              and _relative_git_path(root, _git_text(root, "rev-parse", "--git-common-dir")) == cd
              and _relative_git_path(root, _git_text(root, "rev-parse", "--git-path", "index")) == gd / "index",
              "wrong_worktree_registration")
        # A detached HEAD is an observed departure, not an undifferentiated
        # subprocess failure. Read this actual worktree's own HEAD first.
        _need(_small_file(gd / "HEAD", 4096).rstrip(b"\r\n") == b"ref: " + self.ref.encode("utf-8")
              and _git_text(root, "symbolic-ref", "-q", "HEAD") == self.ref, "inactive_or_wrong_branch")
        listing = _git_text(root, "worktree", "list", "--porcelain").splitlines()
        _need(listing.count("branch " + self.ref) == 1, "branch_has_multiple_worktrees")
        return self

    def record(self):
        return json.loads(json.dumps(asdict(self)))


@dataclass(frozen=True)
class Protection:
    """Explicit actual capabilities for the whole proposed source closure.

    Names/ordering of disclosure levels are deliberately not consulted. True
    means the caller has verified that property of this actual ordinary store;
    False/None/absence/unknown is not a usable capability.
    """
    tier_id: str
    required_capabilities: frozenset
    store_capabilities: dict
    policy_epoch: str

    def checked(self):
        _need(_token(self.tier_id) and _token(self.policy_epoch)
              and type(self.required_capabilities) is frozenset and self.required_capabilities
              and all(_token(x) for x in self.required_capabilities)
              and type(self.store_capabilities) is dict
              and all(_token(k) and (v is True or v is False or v is None)
                      for k, v in self.store_capabilities.items())
              and all(self.store_capabilities.get(k) is True for k in self.required_capabilities),
              "protection_capability_missing")
        return (self.tier_id, self.policy_epoch, tuple(sorted(self.required_capabilities)),
                tuple(sorted(self.store_capabilities.items())))


@dataclass(frozen=True)
class ReadView:
    commit: str
    files: MappingProxyType
    materialization_pending: bool = False


@dataclass(frozen=True)
class PublishResult:
    status: str
    commit: str | None = None


@dataclass(frozen=True)
class _Entry:
    mode: str
    oid: str


def _small_file(path, limit):
    info = path.lstat()
    _need(_plain(info) and stat.S_ISREG(info.st_mode) and info.st_size <= limit,
          "not_bounded_regular_file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        _need(_id(opened) == _id(info) and _plain(opened) and stat.S_ISREG(opened.st_mode),
              "file_identity_changed")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    _need(len(data) <= limit and after.st_size == opened.st_size == len(data)
          and after.st_mtime_ns == opened.st_mtime_ns, "file_changed_during_read")
    return data


def _sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_exclusive(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_dir(path.parent)


def _atomic_state(path, state):
    data = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    _need(len(data) <= MAX_CONTROL_BYTES, "control_capacity_exceeded")
    tmp = path.with_name("state-" + uuid4().hex)
    try:
        _write_exclusive(tmp, data)
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        # Only our uniquely created transient filename, never an unknown lock.
        if tmp.exists():
            tmp.unlink()


@contextmanager
def _center_lock(path, timeout):
    """One OS-owned advisory lock per common directory; releases on process exit."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        _need(_plain(info) and stat.S_ISREG(info.st_mode) and _id(info) == _id(path.lstat()),
              "invalid_center_lock")
        if not info.st_size:
            os.write(fd, b"0")
        deadline = time.monotonic() + timeout
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise VaultError("center_busy") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


class _IndexLock:
    """Actual per-worktree Git lockfile. Only its creator releases it."""

    def __init__(self, path, marker, timeout):
        self.path = path
        self.marker = marker
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise VaultError("index_busy") from None
                time.sleep(0.02)
        self.identity = _id(os.fstat(self.fd))
        self.finished = False
        self.expected_sha = sha256(marker).hexdigest()
        try:
            _need(os.write(self.fd, marker) == len(marker), "index_lock_marker_incomplete")
            os.fsync(self.fd)
            _sync_dir(path.parent)
        except BaseException:
            self.close()
            raise

    def _ours(self):
        try:
            info = self.path.lstat()
            return _plain(info) and stat.S_ISREG(info.st_mode) and _id(info) == self.identity
        except FileNotFoundError:
            return False

    def commit(self, data, index):
        _need(self._ours(), "index_lock_lost")
        self.expected_sha = sha256(data).hexdigest()
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.ftruncate(self.fd, 0)
        with os.fdopen(self.fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.close(self.fd)
        self.fd = None
        _need(self._ours() and sha256(_small_file(self.path, MAX_CONTROL_BYTES)).hexdigest() == self.expected_sha,
              "index_lock_lost")
        # Normal Git index.lock -> index atomic commit. Data was built from
        # the actual active index, not the prospective tree/temporary staging index.
        os.replace(self.path, index)
        self.finished = True
        _sync_dir(index.parent)

    def close(self):
        # A partial write or replaced path is not sufficient ownership proof.
        # Preserve an unrecognizable lock for explicit reconciliation rather
        # than deleting someone else's lock by name alone.
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if not self.finished and self._ours():
            try:
                known = sha256(_small_file(self.path, MAX_CONTROL_BYTES)).hexdigest() == self.expected_sha
            except (OSError, VaultError):
                known = False
            if known and self._ours():
                self.path.unlink()
                _sync_dir(self.path.parent)


class VaultNative:
    """One explicitly bound ordinary partition. No automatic migration.

    verify_snapshot(current, previous) -> frozenset of referenced paths:
    trusted caller fully replays the complete snapshot, including original
    history/control state and persona DAG. For a proposed transition previous
    is the previous committed map, not editable worktree bytes. For a read it
    is None; the verifier still validates the entire snapshot. Returning a
    path closure is mandatory; a Boolean availability flag is insufficient.

    protection(current) -> Protection: current stable tier, verified source
    closure requirements and actual store capabilities, not tier name. The
    caller coordinates policy mutations with the same central write control.
    """

    def __init__(self, binding, *, verify_snapshot, protection, lock_timeout=0.5):
        _need(type(binding) is Binding and callable(verify_snapshot) and callable(protection)
              and type(lock_timeout) in (int, float) and 0 <= lock_timeout <= 5, "invalid_native_contract")
        self.binding = binding
        self.verify_snapshot = verify_snapshot
        self.protection = protection
        self.timeout = lock_timeout
        self.root = Path(binding.root)
        self.gd = Path(binding.git_dir)
        self.cd = Path(binding.common_dir)
        self.control = self.cd / "memorystrata-vault-native"
        self.state_path = self.control / "state.json"
        self.initialized = self.control / "binding-initialized"
        self.index = self.gd / "index"
        self.index_lock = self.gd / "index.lock"
        self._local_departed = False

    @classmethod
    def activate(cls, binding, *, expected_head, verify_snapshot, protection,
                 previous_generation=None, lock_timeout=0.5):
        vault = cls(binding, verify_snapshot=verify_snapshot, protection=protection,
                    lock_timeout=lock_timeout)
        binding.verify()
        vault.control.mkdir(mode=0o700, exist_ok=True)
        with vault._locked(activation=True):
            current = vault._head(check_lifecycle=False)
            _need(current == expected_head, "unexpected_parent")
            if vault.state_path.exists():
                state = vault._load(check_binding=False)
                _need(state["binding"]["generation"] == previous_generation
                      and binding.generation not in state["generations"], "binding_already_active_or_unresolved")
                old = state["binding"]
                _need(all(old[key] == binding.record()[key] for key in
                          ("vault_id", "partition_id", "common_dir", "common_id", "managed_prefixes")),
                      "binding_partition_changed")
                if state["pending"] is None:
                    # Rebinding is explicit and only from a continuous known
                    # frontier. Final trial -> main activation is a later integration.
                    vault._frontier(state["frontier"], current, state["frontier_digest"])
                    entries, files, _ = vault._snapshot(current)
                    vault._validate(files, None)
                    vault._clean_managed(entries, files)
                else:
                    # A departed generation may have a CAS of unknown outcome.
                    # Rebind only the very same physical worktree/ref; do not
                    # infer, clear, replay or transfer its outstanding intent.
                    _need(previous_generation in state["revoked"] and all(
                        old[key] == value for key, value in binding.record().items() if key != "generation"),
                        "binding_already_active_or_unresolved")
                if previous_generation not in state["revoked"]:
                    state["revoked"].append(previous_generation)
                state["binding"] = binding.record()
                state["generations"].append(binding.generation)
                state["head_log"] = vault._head_log_mark(vault._head_log())
            else:
                _need(previous_generation is None and not vault.initialized.exists(), "unknown_previous_binding")
                entries, files, _ = vault._snapshot(current)
                _need(not entries, "initial_binding_requires_empty_managed_tree")
                vault._validate(files, None)
                vault._clean_managed(entries, files)
                state = {"format": 1, "binding": binding.record(), "generations": [binding.generation],
                         "frontier": current, "frontier_digest": vault._digest(entries),
                         "operations": {}, "pending": None, "revoked": [],
                         "head_log": vault._head_log_mark(vault._head_log())}
                # Do not infer a lost state file means "never bound". A
                # pre-validation failure may retry; an interrupted registration
                # after this durable marker requires explicit recovery.
                _write_exclusive(vault.initialized, b"vault-native-binding-v1\n")
            # Registration linearizes only while the caller's explicit ref is
            # still checked out. Capture an observation mark before the last
            # recheck so a later normal checkout cannot be silently swallowed.
            state["head_log"] = vault._head_log_mark(vault._head_log())
            _need(vault._head(check_lifecycle=False) == current, "unexpected_parent")
            vault._save(state)
        return vault

    @contextmanager
    def _common_locked(self):
        # The trusted common directory is independent of a linked worktree's
        # current HEAD. Never write a retirement record into a substituted
        # common directory merely because another binding check failed.
        _need(self.root == Path(self.binding.root) and self.gd == Path(self.binding.git_dir)
              and self.cd == Path(self.binding.common_dir) and self.control == self.cd / "memorystrata-vault-native"
              and self.state_path == self.control / "state.json" and self.initialized == self.control / "binding-initialized"
              and self.index == self.gd / "index" and self.index_lock == self.gd / "index.lock", "binding_identity_changed")
        try:
            _need(_checked_path(self.cd, directory=True)[1] == self.binding.common_id, "binding_identity_changed")
            _checked_path(self.control, directory=True)
        except (FileNotFoundError, VaultError):
            # Cannot persist to an unavailable/unverified physical control
            # root. This live object stays retired; if the original control
            # root returns, persist the recorded departure before use.
            self._local_departed = True
            raise VaultError("binding_control_unavailable") from None
        with _center_lock(self.control / "writer.guard", self.timeout):
            try:
                _need(_checked_path(self.cd, directory=True)[1] == self.binding.common_id, "binding_identity_changed")
            except (FileNotFoundError, VaultError):
                self._local_departed = True
                raise VaultError("binding_control_unavailable") from None
            yield

    @contextmanager
    def _locked(self, *, activation=False):
        with self._common_locked():
            if activation:
                self.binding.verify()
            else:
                state = self._load()
                mark = self._verify_lifecycle(state)
                # A normal commit appends a HEAD reflog entry, but does not
                # change the binding generation. Advance only observation cursor.
                if mark != state["head_log"]:
                    state["head_log"] = mark
                    self._save(state)
            yield

    def _retire(self, state):
        _need(state["binding"] == self.binding.record(), "binding_generation_changed")
        generation = self.binding.generation
        # Keep this live object retired even if the durable write fails.
        self._local_departed = True
        if generation not in state["revoked"]:
            state["revoked"].append(generation)
            self._save(state)

    def invalidate_binding(self):
        """Trusted in-process lifecycle notice of a real departure.

        The future worktree lifecycle owner calls this on branch/checkout/
        physical binding departure even when no operation was in flight and
        HEAD reflog is disabled. It does not grant or choose a new binding.
        """
        self._local_departed = True
        with self._common_locked():
            state = self._load(check_binding=False)
            self._retire(state)

    def _head_log(self):
        # Precisely this checkout's HEAD reflog, not the branch reflog used
        # to prove a CAS. Linked worktrees have distinct HEAD logs.
        path = self.gd / "logs" / "HEAD"
        try:
            _checked_path(path, directory=False)
            return _small_file(path, MAX_CONTROL_BYTES)
        except FileNotFoundError:
            return None

    @staticmethod
    def _head_log_mark(log):
        return None if log is None else {"size": len(log), "sha": sha256(log).hexdigest()}

    def _verify_lifecycle(self, state):
        _need(state["binding"] == self.binding.record(), "binding_generation_changed")
        _need(self.binding.generation not in state["revoked"], "binding_generation_changed")
        if self._local_departed:
            self._retire(state)
            raise VaultError("binding_generation_changed")
        try:
            self.binding.verify()
            log = self._head_log()
            mark = state["head_log"]
            if mark is not None:
                _need(log is not None and len(log) >= mark["size"] and
                      sha256(log[:mark["size"]]).hexdigest() == mark["sha"], "binding_head_log_continuity_lost")
            if log is not None:
                # Raw standard Git reflog messages distinguish checkout/switch
                # from ordinary commits and our own branch update-ref CAS.
                # When no log existed at activation, a newly created log is
                # observed from its first entry. No claim for unobservable
                # offline roundtrips with both log and lifecycle notices absent.
                suffix = log[mark["size"] if mark is not None else 0:]
                short = self.binding.ref.removeprefix("refs/heads/").encode("utf-8")
                same = b"checkout: moving from " + short + b" to " + short
                for row in suffix.splitlines():
                    _, separator, message = row.partition(b"\t")
                    _need(separator, "binding_head_log_continuity_lost")
                    # Git updates this checkout's HEAD reflog when its current
                    # branch is renamed, even though its commit OID is unchanged.
                    # Match the complete standard message and only the bound ref
                    # as source; unrelated branch names or commit subjects are
                    # not actual departure evidence.
                    renamed = re.fullmatch(rb"Branch: renamed (refs/heads/[^\s]+) to (refs/heads/[^\s]+)", message)
                    left_bound_ref = (renamed is not None and renamed[1] == self.binding.ref.encode("utf-8")
                                      and renamed[2] != renamed[1])
                    if (left_bound_ref or (message.startswith(b"checkout: moving from ") and message != same)
                            or message.startswith((b"rebase (start): checkout ",
                                                   b"rebase (finish): returning to ",
                                                   b"rebase (abort): returning to "))):
                        raise VaultError("binding_lifecycle_departed")
            return self._head_log_mark(log)
        except _GitError:
            # Git transient failure is not positive departure evidence. Fail
            # this call closed but do not invent a lifecycle observation.
            raise
        except FileNotFoundError:
            self._retire(state)
            raise VaultError("binding_identity_changed") from None
        except VaultError as error:
            # Another ordinary Git commit can append the log during our read.
            # An unstable read is not proof of departure: reject this attempt,
            # leave the old cursor intact and verify it again next time.
            if str(error) not in ("file_changed_during_read", "file_identity_changed"):
                self._retire(state)
            raise

    def _load(self, *, check_binding=True):
        try:
            _need(_small_file(self.initialized, 64) == b"vault-native-binding-v1\n", "invalid_control_state")
            state = json.loads(_small_file(self.state_path, MAX_CONTROL_BYTES))
            _need(type(state) is dict and set(state) == {"format", "binding", "generations", "frontier",
                                                       "frontier_digest", "operations", "pending", "revoked", "head_log"}
                  and state["format"] == 1 and type(state["binding"]) is dict
                  and type(state["generations"]) is list and bool(state["generations"])
                  and all(_token(g) for g in state["generations"])
                  and len(set(state["generations"])) == len(state["generations"])
                  and state["binding"]["generation"] == state["generations"][-1]
                  and type(state["revoked"]) is list and len(set(state["revoked"])) == len(state["revoked"])
                  and set(state["revoked"]) <= set(state["generations"])
                  and (state["head_log"] is None or (type(state["head_log"]) is dict
                       and set(state["head_log"]) == {"size", "sha"} and type(state["head_log"]["size"]) is int
                       and state["head_log"]["size"] >= 0 and type(state["head_log"]["sha"]) is str
                       and re.fullmatch(r"[0-9a-f]{64}", state["head_log"]["sha"]) is not None))
                  and _oid(state["frontier"]) and type(state["frontier_digest"]) is str
                  and type(state["operations"]) is dict
                  and all(_token(k) and type(v) is dict and v.get("status") in ("published", "not_accepted")
                          and _oid(v.get("commit")) for k, v in state["operations"].items())
                  and (state["pending"] is None or type(state["pending"]) is dict), "invalid_control_state")
            if check_binding:
                _need(state["binding"] == self.binding.record() and self.binding.generation not in state["revoked"],
                      "binding_generation_changed")
            if state["pending"] is not None:
                self._check_intent(state["pending"])
                _need(state["pending"]["generation"] in state["generations"], "invalid_publish_intent")
            return state
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            raise VaultError("invalid_control_state") from None

    def _save(self, state):
        _atomic_state(self.state_path, state)

    def _check_intent(self, p):
        _need(set(p) == {"operation", "parent", "target", "digest", "policy", "nonce", "phase",
                         "log_size", "log_sha", "lock_id", "index_sha", "installed", "generation"}
              and _token(p["operation"]) and _token(p["generation"]) and _oid(p["parent"]) and _oid(p["target"])
              and type(p["digest"]) is str and type(p["policy"]) is list and _token(p["nonce"])
              and p["phase"] in ("prepared", "cas_started", "accepted")
              and type(p["log_size"]) is int and p["log_size"] >= 0 and type(p["log_sha"]) is str
              and (p["lock_id"] is None or (type(p["lock_id"]) is list and len(p["lock_id"]) == 2))
              and (p["index_sha"] is None or type(p["index_sha"]) is str)
              and type(p["installed"]) is list and len(set(p["installed"])) == len(p["installed"])
              and all(self._managed(_path_name(x)) for x in p["installed"]), "invalid_publish_intent")

    def _head(self, *, check_lifecycle=True):
        if check_lifecycle:
            self._verify_lifecycle(self._load())
        else:
            self.binding.verify()
        head = _git_text(self.root, "rev-parse", "--verify", "HEAD^{commit}")
        ref = _git_text(self.root, "rev-parse", "--verify", self.binding.ref + "^{commit}")
        if check_lifecycle:
            self._verify_lifecycle(self._load())
        _need(_oid(head) and head == ref, "ref_changed_during_read")
        return head

    def _quiescent(self):
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
            try:
                (self.gd / name).lstat()
            except FileNotFoundError:
                continue
            raise VaultError("git_operation_in_progress")

    def _managed(self, name):
        for prefix in self.binding.managed_prefixes:
            if name.startswith(prefix + "/"):
                return True
            if _fold(name) == _fold(prefix) or _fold(name).startswith(_fold(prefix) + "/"):
                raise VaultError("managed_path_alias_or_root_file")
        return False

    def _tree(self, revision):
        _need(_oid(revision), "invalid_tree_identity")
        raw = _git(self.root, "ls-tree", "-r", "-t", "-z", revision)
        managed, other, tree_dirs = {}, {}, set()
        for row in raw.split(b"\0")[:-1]:
            meta, path = row.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split()
            name = path.decode("utf-8", errors="surrogateescape")
            # The root/ancestors of managed subtrees necessarily get new tree
            # OIDs; no non-managed leaf or wholly non-managed subtree may change.
            if kind == "tree" and any(name == p or p.startswith(name + "/")
                                      for p in self.binding.managed_prefixes):
                if name in self.binding.managed_prefixes:
                    tree_dirs.add(name)
                continue
            if self._managed(name):
                _path_name(name)
                if kind == "tree":
                    tree_dirs.add(name)
                    continue
                _need(kind == "blob" and mode == "100644" and _oid(oid), "unsafe_managed_tree_entry")
                managed[name] = _Entry(mode, oid)
            else:
                other[path] = (mode, kind, oid)
        _need(len(managed) <= MAX_MANAGED_PATHS and self._distinct_paths(managed), "managed_capacity_or_alias")
        implied = {"/".join(k.split("/")[:i]) for k in managed for i in range(1, len(k.split("/")))
                   if any("/".join(k.split("/")[:i]) == p or "/".join(k.split("/")[:i]).startswith(p + "/")
                          for p in self.binding.managed_prefixes)}
        _need(tree_dirs == implied, "unreferenced_managed_tree")
        return managed, other

    @staticmethod
    def _distinct_paths(names):
        seen = {}
        for name in names:
            parts = name.split("/")
            for count in range(1, len(parts) + 1):
                current = "/".join(parts[:count])
                folded = _fold(current)
                if folded in seen and seen[folded] != current:
                    return False
                seen[folded] = current
        return True

    @staticmethod
    def _digest(entries):
        return sha256(json.dumps([[k, v.mode, v.oid] for k, v in sorted(entries.items())],
                                 ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()

    def _snapshot(self, revision):
        entries, other = self._tree(revision)
        files, total = {}, 0
        if not entries:
            return entries, files, other
        # Direct object reads, not Git archive or worktree filters. Batch
        # metadata first so a large untrusted object cannot inflate the read.
        oids = list(dict.fromkeys(entry.oid for entry in entries.values()))
        requests = b"".join(oid.encode("ascii") + b"\n" for oid in oids)
        checks = _git(self.root, "cat-file", "--batch-check", data=requests).splitlines()
        _need(len(checks) == len(oids), "managed_blob_missing")
        sizes = {}
        for oid, row in zip(oids, checks, strict=True):
            fields = row.split()
            _need(len(fields) == 3 and fields[0] == oid.encode() and fields[1] == b"blob"
                  and fields[2].isdigit(), "managed_blob_missing")
            sizes[oid] = int(fields[2])
        total = sum(sizes[entry.oid] for entry in entries.values())
        _need(total <= MAX_MANAGED_BYTES, "managed_capacity_exceeded")
        raw = _git(self.root, "cat-file", "--batch", data=requests)
        blobs, cursor = {}, 0
        for oid in oids:
            size = sizes[oid]
            header = f"{oid} blob {size}\n".encode("ascii")
            _need(raw[cursor:cursor + len(header)] == header, "managed_blob_mismatch")
            cursor += len(header)
            data = raw[cursor:cursor + size]
            cursor += size
            hasher = sha1(usedforsecurity=False) if len(oid) == 40 else sha256()
            hasher.update(f"blob {size}\0".encode("ascii"))
            hasher.update(data)
            _need(raw[cursor:cursor + 1] == b"\n" and len(data) == size and hasher.hexdigest() == oid,
                  "managed_blob_mismatch")
            cursor += 1
            blobs[oid] = data
        _need(cursor == len(raw), "managed_blob_mismatch")
        return entries, {name: blobs[entry.oid] for name, entry in entries.items()}, other

    def _validate(self, files, previous):
        _need(type(files) is dict and len(files) <= MAX_MANAGED_PATHS
              and all(type(v) is bytes and self._managed(_path_name(k)) for k, v in files.items())
              and self._distinct_paths(files)
              and sum(map(len, files.values())) <= MAX_MANAGED_BYTES, "invalid_managed_snapshot")
        frozen = MappingProxyType(dict(files))
        prior = MappingProxyType(dict(previous)) if previous is not None else None
        try:
            refs = self.verify_snapshot(frozen, prior)
        except Exception:
            raise VaultError("snapshot_replay_failed") from None
        _need(type(refs) is frozenset and refs == frozenset(files), "unreferenced_or_unverified_managed_file")
        return self._policy(files)

    def _policy(self, files):
        try:
            policy = self.protection(MappingProxyType(dict(files)))
        except Exception:
            raise VaultError("protection_capability_missing") from None
        _need(type(policy) is Protection, "protection_capability_missing")
        return json.loads(json.dumps(policy.checked()))

    def _parents_since(self, base, head, *, first=False):
        if head == base:
            return []
        args = ["rev-list", "--parents", "--max-count=" + str(MAX_HISTORY + 1)]
        if first:
            args.append("--first-parent")
        rows = _git_text(self.root, *args, head, "^" + base).splitlines()
        _need(0 < len(rows) <= MAX_HISTORY, "history_capacity_or_divergence")
        return [row.split() for row in rows]

    def _frontier(self, base, head, digest):
        _need(self._digest(self._tree(base)[0]) == digest, "accepted_frontier_mismatch")
        chain = self._parents_since(base, head, first=True)
        _need(not chain or (len(chain[-1]) > 1 and chain[-1][1] == base), "accepted_frontier_diverged")
        # Every introduced commit must preserve its own first parent's managed
        # tree. This catches rollback/rewrite-then-restore and off-axis writes,
        # without treating ordinary human-only side branch commits as a change.
        for ancestors in self._parents_since(base, head):
            _need(len(ancestors) > 1 and self._tree(ancestors[0])[0] == self._tree(ancestors[1])[0],
                  "accepted_managed_history_changed")
        _need(self._digest(self._tree(head)[0]) == digest, "accepted_managed_history_changed")

    def _working_path(self, name, *, create=False):
        _path_name(name)
        path = self.root
        for part in name.split("/")[:-1]:
            self._check_alias(path, part)
            path /= part
            try:
                info = path.lstat()
            except FileNotFoundError:
                if not create:
                    return self.root / name
                path.mkdir()
                info = path.lstat()
            _need(_plain(info) and stat.S_ISDIR(info.st_mode), "unsafe_managed_directory")
        self._check_alias(path, name.split("/")[-1])
        return self.root / name

    @staticmethod
    def _check_alias(parent, part):
        aliases = [p.name for p in parent.iterdir() if _fold(p.name) == _fold(part)]
        _need(not aliases or aliases == [part], "managed_path_alias")

    def _work_value(self, path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        _need(_plain(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
              and (os.name == "nt" or not info.st_mode & 0o111), "unsafe_managed_workfile")
        return _small_file(path, MAX_MANAGED_BYTES)

    def _inventory(self, *, holds=()):
        found = set()
        holds = set(holds)
        for prefix in self.binding.managed_prefixes:
            base = self._working_path(prefix + "/placeholder").parent
            try:
                info = base.lstat()
            except FileNotFoundError:
                continue
            _need(_plain(info) and stat.S_ISDIR(info.st_mode), "unsafe_managed_directory")
            todo = [base]
            while todo:
                for path in todo.pop().iterdir():
                    name = path.relative_to(self.root).as_posix()
                    info = path.lstat()
                    _need(_plain(info), "unsafe_managed_workfile")
                    if name in holds:
                        _need(stat.S_ISREG(info.st_mode), "unsafe_owned_hold")
                        continue
                    _path_name(name)
                    if stat.S_ISDIR(info.st_mode):
                        todo.append(path)
                    else:
                        _need(stat.S_ISREG(info.st_mode), "unsafe_managed_workfile")
                        found.add(name)
                    _need(len(found) + len(todo) <= MAX_MANAGED_PATHS, "managed_capacity_exceeded")
        return found

    def _index_entries(self, index=None):
        raw = _git(self.root, "ls-files", "--stage", "--debug", "-z", index=index)
        entries, other = {}, {}
        cursor = 0
        while cursor < len(raw):
            end = raw.find(b"\0", cursor)
            _need(end >= 0, "invalid_index_listing")
            meta, path = raw[cursor:end].split(b"\t", 1)
            mode, oid, stage = meta.decode("ascii").split()
            debug = _INDEX_DEBUG.match(raw, end + 1)
            _need(debug is not None, "invalid_index_listing")
            flags = int(debug[1], 16)
            cursor = debug.end()
            name = path.decode("utf-8", errors="surrogateescape")
            if self._managed(name):
                _path_name(name)
                _need(stage == "0" and flags == 0 and mode == "100644" and name not in entries,
                      "unsettled_managed_index")
                entries[name] = _Entry(mode, oid)
            else:
                other[(path, stage)] = (mode, oid, debug[0])
        return entries, other

    def _clean_managed(self, entries, files):
        _need(self._index_entries()[0] == entries and self._inventory() == set(files),
              "unsettled_managed_index_or_worktree")
        for name, data in files.items():
            _need(self._work_value(self._working_path(name)) == data, "unsettled_managed_worktree")

    def _stage(self, parent, files):
        old, other = self._tree(parent)
        # Complete parent tree, even after=0; never initialize from an empty index.
        with TemporaryDirectory(prefix="prepare-", dir=self.control) as tmp:
            index = Path(tmp) / "index"
            _git(self.root, "read-tree", parent, index=index)
            desired = {}
            for name, data in sorted(files.items()):
                oid = _git(self.root, "hash-object", "-w", "--no-filters", "--stdin", data=data).strip().decode("ascii")
                _need(_oid(oid), "invalid_written_blob")
                desired[name] = _Entry("100644", oid)
            self._update_index(index, old, desired)
            tree = _git(self.root, "write-tree", index=index).strip().decode("ascii")
            got, replay, retained = self._snapshot(tree)
            _need(got == desired and replay == files and retained == other, "prepared_tree_mismatch")
        return tree, desired

    def _update_index(self, index, old, new):
        rows = []
        for name in sorted(old.keys() | new.keys()):
            if old.get(name) == new.get(name):
                continue
            entry = new.get(name)
            if entry is None:
                rows.append(b"0 " + b"0" * len(old[name].oid) + b"\t" + name.encode() + b"\0")
            else:
                rows.append(entry.mode.encode() + b" " + entry.oid.encode() + b"\t" + name.encode() + b"\0")
        if rows:
            _git(self.root, "update-index", "-z", "--index-info", data=b"".join(rows), index=index)

    def _new_active_index(self, old, new):
        actual, nonmanaged = self._index_entries()
        _need(all(actual.get(k) in (old.get(k), new.get(k)) for k in old.keys() | new.keys())
              and actual.keys() <= old.keys() | new.keys(), "managed_index_third_state")
        # Clone the locked current index, not HEAD / the prepared snapshot.
        # Git updates only explicitly named managed entries; compare all human
        # entries/stages/stat/flags to ensure their exact preservation.
        with TemporaryDirectory(prefix="index-update-", dir=self.gd) as tmp:
            index = Path(tmp) / "index"
            _write_exclusive(index, _small_file(self.index, MAX_CONTROL_BYTES))
            self._update_index(index, actual, new)
            current, human = self._index_entries(index)
            _need(current == new and human == nonmanaged, "human_index_would_change")
            return _small_file(index, MAX_CONTROL_BYTES)

    def _reflog(self):
        path = self.cd / "logs" / self.binding.ref
        try:
            _checked_path(path, directory=False)
            return _small_file(path, MAX_CONTROL_BYTES)
        except FileNotFoundError:
            return b""

    @staticmethod
    def _marker(p):
        return ("memorystrata-vault-native " + p["nonce"] + " " + p["operation"]).encode("ascii")

    @staticmethod
    def _lock_marker(p):
        return b"memorystrata-native-index-lock " + p["nonce"].encode("ascii") + b"\n"

    def _cas_logged(self, p):
        log = self._reflog()
        size = p["log_size"]
        _need(len(log) >= size and sha256(log[:size]).hexdigest() == p["log_sha"], "unknown_reflog_history")
        hits = [line for line in log[size:].splitlines() if line.partition(b"\t")[2] == self._marker(p)]
        if hits:
            _need(len(hits) == 1 and hits[0].split(b" ", 2)[:2] ==
                  [p["parent"].encode(), p["target"].encode()], "unknown_cas_outcome")
        return bool(hits)

    def _intent_outcome(self, state, head):
        p = state["pending"]
        if p["phase"] == "prepared":
            self._frontier(state["frontier"], head, state["frontier_digest"])
            return False
        if p["phase"] == "accepted":
            self._frontier(p["target"], head, p["digest"])
            return True
        if self._cas_logged(p):
            self._frontier(p["target"], head, p["digest"])
            return True
        _need(p["log_size"] > 0 and head != p["target"], "unknown_cas_outcome")
        self._frontier(state["frontier"], head, state["frontier_digest"])
        return False

    def _owned_lock_cleanup(self, p):
        try:
            info = self.index_lock.lstat()
        except FileNotFoundError:
            return
        _need(_plain(info) and stat.S_ISREG(info.st_mode), "unknown_index_lock_owner")
        data = _small_file(self.index_lock, MAX_CONTROL_BYTES)
        proven = data == self._lock_marker(p) or (p["lock_id"] == list(_id(info))
                 and p["index_sha"] is not None and sha256(data).hexdigest() == p["index_sha"])
        _need(proven and _id(self.index_lock.lstat()) == _id(info), "unknown_index_lock_owner")
        self.index_lock.unlink()
        _sync_dir(self.gd)

    def _hold(self, p, name):
        path = self._working_path(name)
        return path.with_name(".native-hold-" + p["nonce"] + "-" + sha256(name.encode()).hexdigest()[:24])

    def _work_three_state(self, p, old, new, *, complete=False):
        names = old.keys() | new.keys()
        hold_names = {self._hold(p, k).relative_to(self.root).as_posix() for k in old if old[k] != new.get(k)}
        _need(self._inventory(holds=hold_names) <= names, "unreferenced_managed_workfile")
        for name in sorted(names):
            path = self._working_path(name)
            actual = self._work_value(path)
            hold = self._hold(p, name)
            held = self._work_value(hold)
            before, after = old.get(name), new.get(name)
            if held is not None:
                _need(before is not None and before != after and held == before, "managed_hold_third_state")
            own_gap = held is not None and actual is None and name not in p["installed"]
            _need(actual in (before, after) or own_gap, "managed_worktree_third_state")
            if complete or name in p["installed"]:
                _need(actual == after, "managed_worktree_third_state")

    def _materialize_path(self, state, name, before, after):
        p = state["pending"]
        path = self._working_path(name, create=after is not None)
        hold = self._hold(p, name)
        actual, held = self._work_value(path), self._work_value(hold)
        if actual == after:
            if before != after and name not in p["installed"]:
                p["installed"].append(name)
                self._save(state)
            return
        _need(name not in p["installed"] and (actual == before or
              (actual is None and held == before and before is not None)), "managed_worktree_third_state")
        if before is not None and actual == before:
            _need(held is None, "managed_hold_already_present")
            # Preserve the exact old inode before installing a new file. The
            # exclusive create never overwrites an editor's intervening file.
            _need(self._work_value(path) == before, "managed_worktree_third_state")
            os.rename(path, hold)
            _sync_dir(path.parent)
            _need(self._work_value(hold) == before, "managed_hold_third_state")
        elif held is not None:
            _need(held == before, "managed_hold_third_state")
        if after is not None:
            _write_exclusive(path, after)
        _need(self._work_value(path) == after, "managed_worktree_third_state")
        p["installed"].append(name)
        self._save(state)

    def _finish(self, state, lock, old, previous, new, desired, data, pinned_head):
        p = state["pending"]
        # Full snapshot replay/lineage and tree preparation already completed
        # outside the active index lock; this is only the materialization window.
        _need(self._head() == pinned_head and self._policy(desired) == p["policy"],
              "publish_policy_or_ref_changed")
        self._work_three_state(p, previous, desired)
        p["lock_id"], p["index_sha"] = list(lock.identity), sha256(data).hexdigest()
        self._save(state)
        for name in sorted(previous.keys() | desired.keys()):
            self._materialize_path(state, name, previous.get(name), desired.get(name))
        self._work_three_state(p, previous, desired, complete=True)
        _need(self._inventory(holds={self._hold(p, k).relative_to(self.root).as_posix()
                                     for k in previous if previous[k] != desired.get(k)}) == set(desired),
              "managed_worktree_not_complete")
        _need(self._head() == pinned_head, "ref_changed_during_publication")
        # Cleanup only exact own, old-valued holds after all target paths are new;
        # an interruption before index publication still has committed new bytes.
        # The actual Git index lock remains held throughout.
        for name, before in previous.items():
            if before != desired.get(name):
                hold = self._hold(p, name)
                if self._work_value(hold) is not None:
                    _need(self._work_value(hold) == before and
                          self._work_value(self._working_path(name)) == desired.get(name), "managed_hold_third_state")
                    hold.unlink()
                    _sync_dir(hold.parent)
        self._work_three_state(p, previous, desired, complete=True)
        _need(self._head() == pinned_head and self._policy(desired) == p["policy"], "publish_policy_or_ref_changed")
        lock.commit(data, self.index)
        state["operations"][p["operation"]] = {"status": "published", "commit": p["target"]}
        state["frontier"], state["frontier_digest"], state["pending"] = p["target"], p["digest"], None
        self._save(state)
        return PublishResult("published", p["target"])

    def read(self):
        """Current verified committed bytes; never use an editable or stale projection."""
        with self._locked():
            state = self._load()
            head = self._head()
            p = state["pending"]
            if p is None:
                self._frontier(state["frontier"], head, state["frontier_digest"])
                entries, files, _ = self._snapshot(head)
                self._clean_managed(entries, files)
            else:
                accepted = self._intent_outcome(state, head)
                if not accepted:
                    entries, files, _ = self._snapshot(head)
                    self._clean_managed(entries, files)
                else:
                    old, previous, _ = self._snapshot(p["parent"])
                    new, files, _ = self._snapshot(head)
                    actual = self._index_entries()[0]
                    _need(actual.keys() <= old.keys() | new.keys() and
                          all(actual.get(k) in (old.get(k), new.get(k)) for k in old.keys() | new.keys()),
                          "managed_index_third_state")
                    self._work_three_state(p, previous, files)
            self._validate(files, None)
            _need(self._head() == head, "ref_changed_during_read")
            return ReadView(head, MappingProxyType(files), p is not None)

    def publish(self, operation_id, expected_parent, files, *, after):
        """Prepare full snapshot, then one CAS with the actual index locked."""
        _need(_token(operation_id) and _oid(expected_parent) and type(after) is int and after >= 0,
              "invalid_publish_request")
        _need(type(files) is dict, "invalid_managed_snapshot")
        files = dict(files)
        with self._locked():
            state = self._load()
            head = self._head()
            _need(state["pending"] is None, "reconcile_required")
            self._frontier(state["frontier"], head, state["frontier_digest"])
            old, previous, _ = self._snapshot(head)
            self._clean_managed(old, previous)
            self._validate(previous, None)
            if operation_id in state["operations"]:
                receipt = state["operations"][operation_id]
                _need(receipt["status"] == "not_accepted" or self._snapshot(receipt["commit"])[1] == files,
                      "operation_id_conflict")
                return PublishResult(receipt["status"], receipt["commit"] if receipt["status"] == "published" else None)
            _need(head == expected_parent, "unexpected_parent")
            self._quiescent()
            policy = self._validate(files, previous)  # BEFORE any shared object write
            _need(files != previous, "managed_snapshot_unchanged")
            tree, desired = self._stage(head, files)
            _need(self._validate(files, previous) == policy, "publish_policy_changed")
            nonce = uuid4().hex
            target = _git(self.root, "commit-tree", tree, "-p", head, "-m",
                          "Vault-Native publication " + operation_id + " " + nonce).strip().decode("ascii")
            _need(_oid(target), "invalid_target_commit")
            log = self._reflog()
            p = {"operation": operation_id, "parent": head, "target": target, "digest": self._digest(desired),
                 "policy": policy, "nonce": nonce, "phase": "prepared", "generation": self.binding.generation,
                 "log_size": len(log),
                 "log_sha": sha256(log).hexdigest(), "lock_id": None, "index_sha": None, "installed": []}
            state["pending"] = p
            self._save(state)
            lock = None
            try:
                lock = _IndexLock(self.index_lock, self._lock_marker(p), self.timeout)
                self._verify_lifecycle(self._load())
                self._quiescent()
                _need(self._head() == head, "unexpected_parent")
                self._clean_managed(old, previous)
                _need(self._policy(files) == policy and self._reflog() == log,
                      "publish_policy_or_ref_changed")
                # Prove index update can preserve every human entry before CAS.
                index_data = self._new_active_index(old, desired)
                p["lock_id"], p["index_sha"], p["phase"] = list(lock.identity), sha256(index_data).hexdigest(), "cas_started"
                self._save(state)
                _git(self.root, "update-ref", "--create-reflog", "-m", self._marker(p).decode("ascii"),
                     self.binding.ref, target, head)
                _need(self._head() == target and self._cas_logged(p), "unknown_cas_outcome")
                p["phase"] = "accepted"
                self._save(state)
                return self._finish(state, lock, old, previous, desired, files, index_data, target)
            except (OSError, VaultError):
                # A return/timeout is not proof of a failed CAS. No second
                # update-ref and no cleanup of an unknown lock or third state.
                return PublishResult("accepted_pending" if p["phase"] == "accepted" else
                                     "reconcile_required", target if p["phase"] == "accepted" else None)
            finally:
                if lock is not None:
                    lock.close()

    def reconcile(self):
        """Reconcile the same durable operation. Never issue a CAS or retry it."""
        with self._locked():
            state = self._load()
            head = self._head()
            p = state["pending"]
            if p is None:
                self._frontier(state["frontier"], head, state["frontier_digest"])
                entries, files, _ = self._snapshot(head)
                self._validate(files, None)
                self._clean_managed(entries, files)
                _need(self._head() == head, "ref_changed_during_read")
                return PublishResult("clean", head)
            accepted = self._intent_outcome(state, head)
            self._owned_lock_cleanup(p)
            if not accepted:
                state["operations"][p["operation"]] = {"status": "not_accepted", "commit": p["target"]}
                state["pending"] = None
                self._save(state)
                return PublishResult("not_accepted")
            p["phase"] = "accepted"
            self._save(state)
            # Perform the pinned full replay outside the actual index lock.
            old, previous, _ = self._snapshot(p["parent"])
            new, desired, _ = self._snapshot(p["target"])
            _need(self._digest(new) == p["digest"] and self._validate(desired, previous) == p["policy"],
                  "publish_policy_or_target_changed")
            lock = _IndexLock(self.index_lock, self._lock_marker(p), self.timeout)
            try:
                self._verify_lifecycle(self._load())
                self._quiescent()
                _need(self._head() == head, "ref_changed_during_publication")
                data = self._new_active_index(old, new)
                return self._finish(state, lock, old, previous, new, desired, data, head)
            finally:
                lock.close()

    def preflight_trial_merge(self, *, expected_main, expected_trial, base, candidate_tree):
        """Managed-only preflight; NOT approval of the complete human+managed tree.

        A subsequent trusted integration must freeze dispatch and separately
        verify the standard full merge tree and current refs. Never merge,
        push, switch branches or authorize a real repository action here.
        """
        _need(self.binding.ref.startswith("refs/heads/trial/") and
              all(_oid(x) for x in (expected_main, expected_trial, base, candidate_tree)), "invalid_trial_preflight")
        with self._locked():
            state = self._load()
            _need(state["pending"] is None and self._head() == expected_trial, "reconcile_required")
            self._frontier(state["frontier"], expected_trial, state["frontier_digest"])
            _need(_git_text(self.root, "rev-parse", "--verify", "refs/heads/main^{commit}") == expected_main,
                  "main_ref_changed")
            _need(_git_text(self.root, "merge-base", "--all", expected_main, expected_trial) == base,
                  "trial_merge_base_changed")
            _need(_git_text(self.root, "cat-file", "-t", candidate_tree) == "tree", "invalid_trial_candidate_tree")
            initial = self._tree(base)[0]
            # Check history, not just equal endpoints or Git text conflicts.
            self._frontier(base, expected_main, self._digest(initial))
            entries, files, _ = self._snapshot(expected_trial)
            merged, proposed, _ = self._snapshot(candidate_tree)
            _need(merged == entries and proposed == files, "trial_managed_merge_mismatch")
            self._validate(proposed, None)
            self._clean_managed(entries, files)
            _need(self._head() == expected_trial and
                  _git_text(self.root, "rev-parse", "--verify", "refs/heads/main^{commit}") == expected_main,
                  "trial_ref_changed")
            return PublishResult("managed_only_preflight_passed", candidate_tree)
