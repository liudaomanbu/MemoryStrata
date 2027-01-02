"""Trusted local Worktree navigation. A location is never a session grant."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from .book import name
from .journal import parse
from .security import DENIED
from .wire import Invalid, Stale, require
from .workspace import Workspace

EXACT_TREE = "exact_tree"
SAME_REPO_WORKTREES = "same_repo_worktrees"
MAX_PATH = 4096
MAX_GIT_OUTPUT = 1024 * 1024
MAX_MOUNTS = 4 * 1024 * 1024
# Unknown/remote/FUSE/autofs are not local by inference.
_LINUX_LOCAL = frozenset({
    "ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "jfs",
    "reiserfs", "vfat", "exfat", "ntfs3", "tmpfs", "ramfs", "overlay",
})
_BAD = re.compile(r"[\x00-\x1f\x7f]")
_ESCAPE = re.compile(rb"\\(040|011|012|134)")


def _unescape_mount(raw):
    return os.fsdecode(_ESCAPE.sub(lambda m: bytes([int(m[1], 8)]), raw))


def _mounts_linux():
    with open("/proc/self/mountinfo", "rb") as stream:
        raw = stream.read(MAX_MOUNTS + 1)
    require(len(raw) <= MAX_MOUNTS, "cannot verify local filesystem")
    entries = []
    for row in raw.splitlines():
        left, separator, right = row.partition(b" - ")
        fields, kind = left.split(), right.split()
        require(separator and len(fields) >= 6 and len(kind) >= 3,
                "cannot verify local filesystem")
        point = Path(_unescape_mount(fields[4]))
        require(point.is_absolute(), "cannot verify local filesystem")
        # A subdirectory mount may be a bind alias into a protected root.
        # A root mount is relative to the process's own mount namespace.
        entries.append((point, kind[0].decode("ascii") in _LINUX_LOCAL,
                        point == Path("/") or fields[3] == b"/"))
    return entries


def _mounts_darwin():
    # Apple's statfs64 ABI, getfsstat(MNT_NOWAIT); do not query a candidate
    # network mount itself or fall back to treating an unknown volume as local.
    import ctypes
    from platform import machine

    class StatFS64(ctypes.Structure):
        _fields_ = [
            ("bsize", ctypes.c_uint32), ("iosize", ctypes.c_int32),
            ("blocks", ctypes.c_uint64 * 5), ("fsid", ctypes.c_int32 * 2),
            ("owner", ctypes.c_uint32), ("type", ctypes.c_uint32),
            ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
            ("fstype", ctypes.c_char * 16), ("mount", ctypes.c_char * 1024),
            ("source", ctypes.c_char * 1024), ("reserved", ctypes.c_uint32 * 8),
        ]

    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    # Intel has a legacy ABI at the unsuffixed symbol. Never pass the
    # statfs64 structure to that ABI. Modern arm64 has only the 64-bit ABI.
    arch = machine()
    require(arch in ("x86_64", "arm64"), "cannot verify local filesystem")
    symbol = "getfsstat$INODE64" if arch == "x86_64" else "getfsstat"
    getfs = getattr(lib, symbol, None)
    if getfs is None and arch == "x86_64":
        getfs = getattr(lib, "getfsstat64", None)
    require(getfs is not None and ctypes.sizeof(StatFS64) == 2168,
            "cannot verify local filesystem")
    getfs.argtypes = [ctypes.POINTER(StatFS64), ctypes.c_int, ctypes.c_int]
    getfs.restype = ctypes.c_int
    count = getfs(None, 0, 2)  # MNT_NOWAIT
    require(0 < count <= 4096, "cannot verify local filesystem")
    # Spare entries let us detect an incomplete/racing snapshot.
    slots = min(4097, count + 32)
    buf = (StatFS64 * slots)()
    actual = getfs(buf, ctypes.sizeof(buf), 2)
    require(0 < actual < slots, "cannot verify local filesystem")
    entries = []
    for row in buf[:actual]:
        root = Path(os.fsdecode(row.mount))
        require(root.is_absolute(), "cannot verify local filesystem")
        # MNT_LOCAL, excluding union/automounted locations whose underlying
        # identity cannot be inferred from a single mount point.
        entries.append((root, bool(row.flags & 0x1000),
                        not bool(row.flags & (0x20 | 0x400000))))
    return entries


def _local_mounts():
    if os.name == "nt":
        return None
    if sys.platform.startswith("linux"):
        return _mounts_linux()
    if sys.platform == "darwin":
        return _mounts_darwin()
    raise Invalid("cannot verify local filesystem")


def _local(path, mounts, *, physical=True):
    if os.name == "nt":
        from ctypes import WinDLL, create_unicode_buffer
        from ctypes.wintypes import DWORD, LPCWSTR, LPWSTR, BOOL

        kernel = WinDLL("kernel32", use_last_error=True)
        drive = kernel.GetDriveTypeW
        drive.argtypes, drive.restype = [LPCWSTR], DWORD
        volume = kernel.GetVolumePathNameW
        volume.argtypes, volume.restype = [LPCWSTR, LPWSTR, DWORD], BOOL
        # Reject mapped/UNC drives before resolving their paths.
        require(drive(path.anchor) in (3, 6), "cannot verify local filesystem")
        root = create_unicode_buffer(32768)
        require(volume(str(path), root, len(root)) and drive(root.value) in (3, 6),
                "cannot verify local filesystem")
        return
    matches = [(len(root.parts), local, standard) for root, local, standard in mounts
               if path == root or root in path.parents]
    require(matches, "cannot verify local filesystem")
    deepest = max(length for length, _, _ in matches)
    selected = [(local, standard) for length, local, standard in matches if length == deepest]
    require(len(selected) == 1 and selected[0][0] and (not physical or selected[0][1]),
            "cannot verify local filesystem")


def _lexical(raw):
    require(isinstance(raw, (str, Path)), "invalid local path")
    value = os.fspath(raw)
    path = Path(value)
    require(0 < len(value) <= MAX_PATH and not _BAD.search(value)
            and path.is_absolute() and path != path.parent
            and ".." not in path.parts and not value.startswith(("//", "\\\\"))
            and not path.anchor.startswith(("//", "\\\\")), "invalid local path")
    if os.name == "nt":
        require(re.fullmatch(r"[A-Za-z]:\\", path.anchor) is not None
                and all(":" not in p and not p.endswith((" ", "."))
                        for p in path.parts[1:]), "invalid local path")
        # Python <3.13 does not have os.path.isreserved.
        require(not any(Path(p).is_reserved() for p in path.parts[1:]), "invalid local path")
    return path


def _id(info):
    require(info.st_ino > 0, "filesystem identity unavailable")
    return info.st_dev, info.st_ino


def _checked(raw, mounts, *, file=False, physical=True):
    path = _lexical(raw)
    # Check each physical component before following a child. In particular a
    # symlink/junction cannot make a lexically local path read a remote tree.
    current = Path(path.anchor)
    _local(current, mounts, physical=physical)
    first = current.lstat()
    require(stat.S_ISDIR(first.st_mode), "invalid local path")
    chain = [_id(first)]
    for i, component in enumerate(path.parts[1:]):
        current /= component
        if os.name != "nt":
            _local(current, mounts, physical=physical)
        info = current.lstat()
        require(not stat.S_ISLNK(info.st_mode) and
                not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0),
                "linked local path")
        if os.name == "nt":
            _local(current, mounts, physical=physical)
        leaf = i == len(path.parts) - 2
        require((stat.S_ISREG if leaf and file else stat.S_ISDIR)(info.st_mode),
                "invalid local path")
        chain.append(_id(info))
    resolved = path.resolve(strict=True)
    require(resolved == path and _id(resolved.stat()) == chain[-1],
            "local path changed")
    return resolved, chain[-1], tuple(chain)


def _separate(a, b):
    # Include ancestor identities, not just names, to reject aliases of either
    # entire root on file systems with case-insensitive spellings.
    require(a[0] != b[0] and a[0] not in b[0].parents and b[0] not in a[0].parents
            and a[1] not in b[2] and b[1] not in a[2], "protected roots overlap")


def _pointer(path, mounts, *, prefix=b""):
    checked = _checked(path, mounts, file=True)
    info = path.lstat()
    require(info.st_nlink == 1 and info.st_size <= MAX_PATH, "invalid Git pointer")
    with path.open("rb") as stream:
        require(_id(os.fstat(stream.fileno())) == checked[1], "Git pointer changed")
        raw = stream.read(MAX_PATH + 1)
        require(_id(os.fstat(stream.fileno())) == checked[1], "Git pointer changed")
    require(len(raw) <= MAX_PATH and _checked(path, mounts, file=True) == checked
            and raw.startswith(prefix), "invalid Git pointer")
    raw = raw[len(prefix):]
    if raw.endswith(b"\r\n"):
        raw = raw[:-2]
    elif raw.endswith(b"\n"):
        raw = raw[:-1]
    value = os.fsdecode(raw)
    require(value and not _BAD.search(value) and not value.startswith(("//", "\\\\")),
            "invalid Git pointer")
    target = Path(value)
    if target.is_absolute():
        return _lexical(target)
    require(not target.drive and not target.root, "invalid Git pointer")
    # Relative worktree pointers may include parent traversals. Verify each
    # intermediate actual directory rather than collapsing a symlink + '..'.
    current = path.parent
    for i, part in enumerate(target.parts):
        if part == "..":
            current = current.parent
        else:
            current /= part
        if i < len(target.parts) - 1 and current != Path(current.anchor):
            _checked(current, mounts)
    return _lexical(current)


def _marker(cwd, mounts):
    for directory in (cwd, *cwd.parents):
        marker = directory / ".git"
        if os.name != "nt":
            _local(marker, mounts)
        try:
            info = marker.lstat()
        except FileNotFoundError:
            continue
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0),
                "invalid Git marker")
        if os.name == "nt":
            _local(marker, mounts)
        require(".git" not in cwd.relative_to(directory).parts, "not a worktree directory")
        return directory, marker, info
    raise Invalid("unregistered worktree")


def _git(binary, cwd, *args):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")
           if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_SYSTEM=os.devnull, GIT_ATTR_NOSYSTEM="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    result = subprocess.run([str(binary), "-C", str(cwd), *args], env=env,
                            cwd=binary.parent, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=15, check=True, **options)
    require(len(result.stdout) <= MAX_GIT_OUTPUT, "Git metadata too large")
    return result.stdout



def _local_git_config(binary, common, git_dir, mounts):
    # No repo-controlled config indirection into other directories. Inspect
    # only the already verified ordinary Git configuration files, with
    # includes explicitly disabled, before the actual discovery commands.
    for path in {common / "config", git_dir / "config.worktree"}:
        if os.name != "nt":
            _local(path, mounts)
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        checked = _checked(path, mounts, file=True)
        require(info.st_nlink == 1 and info.st_size <= MAX_GIT_OUTPUT,
                "invalid Git configuration")
        raw = _git(binary, binary.parent, "config", "--file", str(path),
                   "--no-includes", "--null", "--list")
        require(not raw or raw.endswith(b"\0"), "invalid Git configuration")
        for item in raw.split(b"\0"):
            key = item.partition(b"\n")[0].lower()
            require(not key.startswith((b"include.", b"includeif.")), "indirect Git configuration")
        require(_checked(path, mounts, file=True) == checked, "Git configuration changed")


def _registered(raw, root):
    # NUL porcelain is Git's unambiguous format, including names with spaces.
    require(raw.endswith(b"\0\0"), "invalid Git worktree registration")
    matches = []
    for record in raw[:-2].split(b"\0\0"):
        fields = record.split(b"\0")
        require(fields and fields[0].startswith(b"worktree "), "invalid Git worktree registration")
        try:
            directory = _lexical(os.fsdecode(fields[0][9:]))
        except Invalid:
            # An unrelated unusual/remote entry is not a candidate. Never
            # inspect its filesystem or return its details to the caller.
            continue
        if directory != root:
            continue
        tags = [field.split(b" ", 1)[0] for field in fields[1:]]
        require(len(tags) == len(set(tags))
                and set(tags) <= {b"HEAD", b"branch", b"detached", b"locked", b"prunable", b"bare"},
                "invalid Git worktree registration")
        head = next((v[5:] for v in fields[1:] if v.startswith(b"HEAD ")), b"")
        matches.append(bool(re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", head)
                            and ((b"branch" in tags) != (b"detached" in tags))
                            and not set(tags) & {b"bare", b"prunable"}))
    require(matches == [True], "unregistered worktree")


def _inspect(cwd, vault, app, binary, mounts, *, known_common=None):
    observed = _checked(cwd, mounts)
    _separate(observed, vault)
    _separate(observed, app)
    root, marker, marker_info = _marker(observed[0], mounts)
    root_info = _checked(root, mounts)
    _separate(root_info, vault)
    _separate(root_info, app)
    _separate(root_info, binary)
    if stat.S_ISDIR(marker_info.st_mode):
        git_dir = common = marker
        if known_common is not None:
            require(common == known_common, "different Git repository")
    else:
        require(stat.S_ISREG(marker_info.st_mode), "invalid Git marker")
        git_dir = _pointer(marker, mounts, prefix=b"gitdir: ")
        # A standard linked Worktree has a per-tree administration directory
        # under the common Git directory and an exact reciprocal pointer.
        require(git_dir.parent.name == "worktrees", "nonstandard Git marker")
        common = git_dir.parent.parent
        if known_common is not None:
            require(common == known_common, "different Git repository")
    common_info = _checked(common, mounts)
    _separate(common_info, vault)
    _separate(common_info, app)
    if known_common is not None:
        require(common_info[0] == known_common, "different Git repository")
    git_info = _checked(git_dir, mounts)
    if git_dir != common:
        require(_pointer(git_dir / "gitdir", mounts) == marker
                and _pointer(git_dir / "commondir", mounts) == common,
                "invalid Git worktree registration")
    marker_state = _id(marker_info)
    _local_git_config(binary[0], common, git_dir, mounts)
    raw = _git(binary[0], observed[0], "rev-parse", "--path-format=absolute",
               "--show-toplevel", "--git-dir", "--git-common-dir", "--is-inside-work-tree")
    lines = raw.splitlines()
    require(len(lines) == 4 and lines[-1] == b"true"
            and [_lexical(os.fsdecode(item)) for item in lines[:3]] == [root, git_dir, common],
            "Git worktree identity changed")
    _registered(_git(binary[0], root, "worktree", "list", "--porcelain", "-z"), root)
    # Recheck all participating path and reciprocal identities after Git's
    # observation; never treat this as authorization or an enduring path lock.
    require(_checked(cwd, mounts) == observed and _checked(root, mounts) == root_info
            and _checked(common, mounts) == common_info and _checked(git_dir, mounts) == git_info
            and _id(marker.lstat()) == marker_state, "Git worktree changed")
    if git_dir != common:
        require(_pointer(marker, mounts, prefix=b"gitdir: ") == git_dir
                and _pointer(git_dir / "gitdir", mounts) == marker
                and _pointer(git_dir / "commondir", mounts) == common,
                "Git worktree changed")
    return root_info, common_info


@dataclass(frozen=True)
class WorktreeBinding:
    """Owner-controlled record. Store only in the vault, never in a project."""
    scope: str
    vault_identity: str
    mode: str
    root: Path
    root_id: tuple
    git_common_dir: Path
    common_id: tuple
    vault: Path
    vault_id: tuple
    app: Path
    app_id: tuple
    git: Path
    git_id: tuple


@dataclass(frozen=True)
class ProjectLocation:
    """Trusted host navigation result, not public/model-facing metadata."""
    scope: str
    vault_identity: str
    root: Path
    root_id: tuple
    git_common_dir: Path
    common_id: tuple


_FAILURE = (Invalid, OSError, ValueError, TypeError, AttributeError, RuntimeError,
            subprocess.SubprocessError, UnicodeError, OverflowError)


def _trusted_workspace(workspace, scope, local_environment):
    require(local_environment is True and type(workspace) is Workspace and name(scope)
            and workspace.scope_active(scope), "unavailable local binding")


def _current_vault(workspace, mounts):
    # The workspace identity is from the controlled vault, not caller input.
    path = workspace.root / "identity"
    checked = _checked(path, mounts, file=True)
    with path.open("rb") as stream:
        require(_id(os.fstat(stream.fileno())) == checked[1], "vault identity changed")
        payload = stream.read(MAX_PATH + 1)
    require(len(payload) <= MAX_PATH and _checked(path, mounts, file=True) == checked
            and parse(payload) == {"vault": workspace.identity}, "vault identity changed")


def bind(workspace, scope, cwd, *, app_root, git_executable,
         local_environment=False, same_repo_worktrees=False):
    """Explicit owner install/preview only; caller supplies a trusted local cwd.

    No new authorization is granted and no configuration file is written.
    The trusted installer records this result in the controlled vault.
    """
    try:
        _trusted_workspace(workspace, scope, local_environment)
        require(type(same_repo_worktrees) is bool, "invalid local binding mode")
        mounts = _local_mounts()
        vault = _checked(workspace.root, mounts)
        _current_vault(workspace, mounts)
        app = _checked(app_root, mounts)
        binary = _checked(git_executable, mounts, file=True, physical=False)
        _separate(vault, app)
        _separate(vault, binary)
        root, common = _inspect(cwd, vault, app, binary, mounts)
        require(_checked(workspace.root, _local_mounts()) == vault
                and _checked(app_root, _local_mounts()) == app
                and _checked(git_executable, _local_mounts(), file=True, physical=False) == binary,
                "installation path changed")
        _current_vault(workspace, _local_mounts())
        _trusted_workspace(workspace, scope, local_environment)
        return WorktreeBinding(scope, workspace.identity,
                               SAME_REPO_WORKTREES if same_repo_worktrees else EXACT_TREE,
                               root[0], root[1], common[0], common[1],
                               vault[0], vault[1], app[0], app[1], binary[0], binary[1])
    except _FAILURE:
        return None


def locate(workspace, binding, cwd, *, local_environment=False, prior=None):
    """Locate a registered local tree without authorizing it.

    A continuing host must supply its previously verified location. A move or
    replacement is never a continuation even in explicit same-repo mode.
    Re-run this check at every host connection/revalidation boundary.
    """
    try:
        require(type(binding) is WorktreeBinding and binding.mode in (EXACT_TREE, SAME_REPO_WORKTREES),
                "invalid owner binding")
        _trusted_workspace(workspace, binding.scope, local_environment)
        require(workspace.identity == binding.vault_identity, "different vault")
        mounts = _local_mounts()
        vault = _checked(workspace.root, mounts)
        _current_vault(workspace, mounts)
        app = _checked(binding.app, mounts)
        binary = _checked(binding.git, mounts, file=True, physical=False)
        require((vault[0], vault[1]) == (binding.vault, binding.vault_id)
                and app[1] == binding.app_id and binary[1] == binding.git_id,
                "binding path changed")
        _separate(vault, app)
        _separate(vault, binary)
        current = _checked(cwd, mounts)
        _separate(current, vault)
        _separate(current, app)
        if binding.mode == EXACT_TREE:
            require(current[0] == binding.root or binding.root in current[0].parents,
                    "tree not selected")
        # The originally installed tree must remain physically present and
        # registered, even when another linked tree is eligible for navigation.
        anchor, anchor_common = _inspect(binding.root, vault, app, binary, mounts,
                                         known_common=binding.git_common_dir)
        require(anchor[1] == binding.root_id and anchor_common[1] == binding.common_id,
                "installation tree changed")
        root, common = _inspect(current[0], vault, app, binary, mounts,
                                known_common=binding.git_common_dir)
        require(common[1] == binding.common_id and
                (binding.mode == SAME_REPO_WORKTREES or
                 (root[0], root[1]) == (binding.root, binding.root_id)),
                "tree not selected")
        result = ProjectLocation(binding.scope, binding.vault_identity, root[0], root[1],
                                 common[0], common[1])
        require(prior is None or type(prior) is ProjectLocation and prior == result,
                "continuing worktree changed")
        fresh_mounts = _local_mounts()
        require(_checked(cwd, fresh_mounts) == current and _checked(root[0], fresh_mounts) == root
                and _checked(common[0], fresh_mounts) == common and
                _checked(binding.root, fresh_mounts) == anchor
                and _checked(workspace.root, fresh_mounts) == vault
                and _checked(binding.app, fresh_mounts) == app
                and _checked(binding.git, fresh_mounts, file=True, physical=False) == binary,
                "binding path changed")
        _current_vault(workspace, fresh_mounts)
        _trusted_workspace(workspace, binding.scope, local_environment)
        return result
    except _FAILURE:
        return None


@dataclass(frozen=True)
class HandoffExpectation:
    """Explicit round identity/version, never a permission or a task lookup."""
    vault_identity: str
    scope: str
    level: str
    task_id: str
    expected_generation: str
    previous_version: str | None


def navigation(workspace, binding, cwd, *, local_environment=False, prior=None):
    """Blank session only. No task auto-selection, body, path or action pin."""
    location = locate(workspace, binding, cwd, local_environment=local_environment, prior=prior)
    if location is None:
        return DENIED.copy()
    return {"status": "navigation_only", "navigation_only": True}


def guarded_handoff(workspace, binding, cwd, session, *, expectation, content=None,
                    local_environment=False, prior=None):
    """Locate, then use the existing authorized generation/version transaction.

    A location is never a grant. The caller must supply its observed round
    and version, including an explicit None when no checkpoint exists.
    Do not infer a newer round, retry a write or hold the workspace lock
    while locating a Git worktree.
    """
    try:
        require(type(workspace) is Workspace and type(binding) is WorktreeBinding
                and type(expectation) is HandoffExpectation
                and name(expectation.vault_identity)
                and type(binding.vault_identity) is str
                and expectation.vault_identity == binding.vault_identity == workspace.identity
                and name(expectation.scope) and type(binding.scope) is str
                and expectation.scope == binding.scope
                and name(expectation.level) and expectation.level in workspace.paths
                and name(expectation.task_id) and name(expectation.expected_generation)
                and (expectation.previous_version is None or name(expectation.previous_version)),
                "invalid handoff expectation")
        location = locate(workspace, binding, cwd, local_environment=local_environment, prior=prior)
        if location is None:
            return DENIED.copy()
    except _FAILURE:
        return DENIED.copy()

    try:
        result = workspace.handoff(
            session, expectation.level, expectation.scope, expectation.task_id,
            content=content, previous=expectation.previous_version,
            expected_generation=expectation.expected_generation)
    except Stale:
        # The original transaction reports this conflict before replacement.
        result = {"status": "stale"}
    except Exception:
        # An exception may follow a successful atomic checkpoint replacement.
        # Never instruct the caller to replay that potentially completed write.
        return DENIED.copy() if content is None else {"status": "unconfirmed"}

    if result == DENIED:
        return DENIED.copy()
    # A completed write with a lost location or permission must not disclose
    # its checkpoint (or be mistaken for a write that definitely did not run).
    hidden = ({"status": "unconfirmed"}
              if content is not None and result.get("status") != "stale" else DENIED.copy())
    try:
        if locate(workspace, binding, cwd, local_environment=local_environment,
                  prior=location) != location:
            return hidden
        # Location revalidation can take time. Use the original Broker gate
        # again before releasing any response body or task metadata. Neither
        # the Git calls nor the handoff above were made under this extra lock.
        gate = workspace.broker
        with gate.lock:
            if gate._access(session, expectation.scope, expectation.level):
                return hidden
            return result
    except Exception:
        return hidden
