"""Trusted local owner operations for one public, authoritative guidance tree.

This is not a model tool, permission grant, or OS sandbox. No host discovery,
script execution or network access is performed.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from uuid import uuid4

from .book import exact, name as valid_name, names
from .security import screen
from .skills_open import MAX_BYTES, MAX_ENTRIES, _directory, _parse, _part, _skill, _text, _windows_check_handle, visible
from .wire import Invalid, require, sha

FORMAT = "memorystrata.guidance"
ROOT_FILE = "manifest.json"
LOCK_FILE = ".guidance-lock"
MAPPINGS_FILE = "mappings.json"
RULE_FILE = "AGENTS.md"
SKILL_FILE = "SKILL.md"
SKILL_FOLDERS = ("references", "scripts")
DEFAULT_RULE = """# 基础规则

在不突破系统安全、权限及人工确权边界的前提下，冲突时依次遵循用户当下明确指令、
当前会话临时覆盖、当前任务临时覆盖、常规规则与持久记忆。
任何一级规则不自动授予新的访问、外发或执行权限；待核事实须先核验。
"""


class Conflict(Invalid):
    """A pre-existing or changed object must be resolved by the owner."""


class OwnerReceiptNotWired(Invalid):
    """Actual static activation awaits the genuine owner-control receipt."""


def _absolute(value):
    require(isinstance(value, (str, Path)), "absolute local path required")
    raw = str(value)
    p = Path(raw)
    require(0 < len(raw) <= 1024 and all(ord(c) >= 32 and c != "\x7f" for c in raw)
            and p.is_absolute() and p != p.parent and ".." not in p.parts
            and not p.anchor.startswith(("//", "\\\\")), "invalid local guidance path")
    if os.name == "nt":
        require(all(":" not in x and not x.endswith((" ", ".")) for x in p.parts[1:]),
                "invalid local guidance path")
    return p


def _scope(scope):
    require(scope is None or (valid_name(scope) and _part(scope) and len(scope) <= 64
                              and scope.casefold() == scope), "invalid guidance scope")
    return scope


def _public(value):
    require(type(value) is str and "\x00" not in value, "invalid guidance text")
    try:
        raw = value.encode("utf-8")
    except UnicodeError as exc:
        raise Invalid("invalid guidance UTF-8") from exc
    require(not value.startswith("\ufeff") and len(raw) <= MAX_BYTES
            and screen(value) == "public", "unsafe or oversized guidance")
    return raw


def _json_bytes(value):
    require(screen(value) == "public", "unsafe guidance metadata")
    return _public(json.dumps(value, ensure_ascii=False, allow_nan=False,
                              indent=2, sort_keys=True)+"\n")


def _json_value(raw):
    def pairs(items):
        result = {}
        seen = set()
        for key, value in items:
            require(key.casefold() not in seen, "duplicate guidance JSON key")
            seen.add(key.casefold())
            result[key] = value
        return result
    try:
        out = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                         parse_constant=lambda _: require(False, "invalid JSON constant"))
        require(type(out) is dict and screen(out) == "public", "invalid guidance metadata")
        return out
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("invalid guidance JSON") from exc


def _windows_owner(path, handle=None):
    """Verify the actual owner against the process token's approved identities."""
    from ctypes import WinDLL, byref, create_string_buffer, c_void_p, get_last_error, sizeof
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID

    kernel = WinDLL("kernel32", use_last_error=True)
    adv = WinDLL("advapi32", use_last_error=True)
    close = kernel.CloseHandle
    close.argtypes = (HANDLE,)
    close.restype = BOOL
    local_free = kernel.LocalFree
    local_free.argtypes = (LPVOID,)
    local_free.restype = LPVOID
    process = kernel.GetCurrentProcess
    process.restype = HANDLE
    open_token = adv.OpenProcessToken
    open_token.argtypes = (HANDLE, DWORD, LPVOID)
    open_token.restype = BOOL
    token_info = adv.GetTokenInformation
    token_info.argtypes = (HANDLE, DWORD, LPVOID, DWORD, LPVOID)
    token_info.restype = BOOL
    get_security = adv.GetSecurityInfo
    get_security.argtypes = (HANDLE, DWORD, DWORD, LPVOID, LPVOID, LPVOID, LPVOID, LPVOID)
    get_security.restype = DWORD
    equal = adv.EqualSid
    equal.argtypes = (LPVOID, LPVOID)
    equal.restype = BOOL
    token = HANDLE()
    own_handle = handle is None
    descriptor, owner = c_void_p(), c_void_p()
    if own_handle:
        opened = kernel.CreateFileW
        opened.argtypes = (LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
        opened.restype = HANDLE
        # READ_CONTROL, read/write sharing without delete sharing, OPEN_EXISTING,
        # BACKUP_SEMANTICS | OPEN_REPARSE_POINT. Never open an indirect target.
        handle = opened(str(path), 0x20000, 3, None, 3, 0x02200000, None)
        require(handle not in (None, HANDLE(-1).value), "cannot verify guidance owner")

    def token_sid(kind):
        # TOKEN_USER starts with SID_AND_ATTRIBUTES; TOKEN_OWNER starts with
        # PSID Owner. Both begin with a PSID into the returned token buffer.
        size = DWORD()
        sized = token_info(token, kind, None, 0, byref(size))
        require(not sized and get_last_error() == 122, "cannot verify local token owner")
        capacity = size.value
        require(sizeof(c_void_p) <= capacity <= 65536, "cannot verify local token owner")
        info = create_string_buffer(capacity)
        require(token_info(token, kind, info, capacity, byref(size))
                and sizeof(c_void_p) <= size.value <= capacity, "cannot verify local token owner")
        sid = c_void_p.from_buffer(info)
        require(bool(sid.value), "local token owner is missing")
        return info, sid

    try:
        require(open_token(process(), 0x0008, byref(token)) and bool(token.value),
                "cannot verify local token owner")
        user_info, user_sid = token_sid(1)  # TokenUser
        status = get_security(handle, 1, 1, byref(owner), None, None, None, byref(descriptor))
        require(status == 0, f"cannot query guidance owner (Windows error {status})")
        require(bool(owner.value), "guidance owner is missing")
        if equal(owner, user_sid):
            return
        # The separately approved compatibility case is the default owner of
        # this exact elevated token, not any administrator/group membership.
        elevation, size = DWORD(), DWORD()
        require(token_info(token, 20, byref(elevation), sizeof(elevation), byref(size))
                and size.value == sizeof(elevation), "cannot verify local token elevation")
        require(bool(elevation.value), "guidance is not owned by current user")
        owner_info, owner_sid = token_sid(4)  # TokenOwner, same token handle
        require(equal(owner, owner_sid), "guidance is not owned by current user or elevated default owner")
    finally:
        if descriptor.value:
            local_free(descriptor)
        if token.value:
            close(token)
        if own_handle:
            close(handle)


def _ordinary(info, check):
    require(check(info.st_mode) and not getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0), "non-ordinary guidance object")
    if os.name != "nt":
        require(info.st_uid == os.getuid() and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH),
                "guidance object is not privately controlled by the owner")


class _Folder:
    """Keep a verified parent open; on POSIX all entry operations are relative."""

    def __init__(self, path, handle):
        self.path = path
        self.fd = None if os.name == "nt" else handle

    def stat(self, name):
        try:
            if self.fd is None:
                return (self.path/name).lstat()
            return os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def keys(self):
        with os.scandir(self.path if self.fd is None else self.fd) as items:
            result = []
            for item in items:
                result.append(item.name)
                require(len(result) <= MAX_ENTRIES + 8, "too many guidance entries")
        return sorted(result)

    def mkdir(self, name):
        try:
            if self.fd is None:
                (self.path/name).mkdir()
            else:
                os.mkdir(name, mode=0o700, dir_fd=self.fd)
        except FileExistsError as exc:
            raise Conflict("existing guidance directory") from exc

    def open(self, name, flags):
        if self.fd is None:
            return os.open(self.path/name, flags | os.O_BINARY, 0o600)
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd)

    def replace(self, source, destination):
        if self.fd is None:
            os.replace(self.path/source, self.path/destination)
        else:
            os.replace(source, destination, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def rename(self, source, destination):
        if self.fd is None:
            os.rename(self.path/source, self.path/destination)
        else:
            os.rename(source, destination, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def unlink(self, name):
        if self.fd is None:
            (self.path/name).unlink()
        else:
            os.unlink(name, dir_fd=self.fd)

    def rmdir(self, name):
        if self.fd is None:
            (self.path/name).rmdir()
        else:
            os.rmdir(name, dir_fd=self.fd)


@contextmanager
def _posix_directory(path):
    # The final directory being owner-controlled is insufficient if an
    # unrelated account can replace one of its named ancestors. A sticky
    # owner/root-controlled temporary directory may safely contain our entry.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(path.anchor, flags)
        stack.callback(os.close, fd)
        for part in path.parts[1:]:
            info = os.fstat(fd)
            require(info.st_uid in (0, os.getuid()) and
                    (not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or info.st_mode & stat.S_ISVTX),
                    "guidance path has an uncontrolled ancestor")
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            require(os.fstat(fd).st_uid in (0, os.getuid()), "guidance path has an uncontrolled owner")
        yield fd


@contextmanager
def _folder(path):
    path = _absolute(path)
    with (_directory(path) if os.name == "nt" else _posix_directory(path)) as handle:
        info = path.lstat() if os.name == "nt" else os.fstat(handle)
        _ordinary(info, stat.S_ISDIR)
        if os.name == "nt":
            _windows_owner(path)
        yield _Folder(path, handle)


@contextmanager
def _read_fd(folder, name, flags=os.O_RDONLY):
    first = folder.stat(name)
    require(first is not None, "missing guidance file")
    _ordinary(first, stat.S_ISREG)
    require(first.st_nlink == 1 and first.st_size <= MAX_BYTES, "invalid guidance file")
    fd = folder.open(name, flags)
    try:
        opened = os.fstat(fd)
        _ordinary(opened, stat.S_ISREG)
        require(opened.st_nlink == 1 and opened.st_size <= MAX_BYTES
                and os.path.samestat(first, opened), "guidance file changed")
        if os.name == "nt":
            from msvcrt import get_osfhandle
            native = get_osfhandle(fd)
            _windows_check_handle(native, folder.path/name)
            _windows_owner(folder.path/name, native)
        yield fd, opened
    finally:
        os.close(fd)


def _read(folder, name):
    with _read_fd(folder, name) as (fd, opened), os.fdopen(fd, "rb", closefd=False) as stream:
        data = stream.read(MAX_BYTES + 1)
        after = folder.stat(name)
        require(len(data) <= MAX_BYTES and after is not None and os.path.samestat(opened, after),
                "guidance file changed while being read")
    try:
        value = data.decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("invalid guidance UTF-8") from exc
    _public(value)
    return data


def _write_new(folder, name, data):
    require(type(data) is bytes and len(data) <= MAX_BYTES, "invalid guidance write")
    try:
        fd = folder.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError as exc:
        raise Conflict("existing guidance file") from exc
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _replace_file(folder, name, data, expected):
    """Preserve an existing owner's edit; never follow a destination link."""
    if _read(folder, name) != expected:
        raise Conflict("guidance file changed")
    temporary = ".guidance-"+token_hex(12)+".tmp"
    _write_new(folder, temporary, data)
    try:
        if _read(folder, name) != expected:
            raise Conflict("guidance file changed")
        folder.replace(temporary, name)
    finally:
        if folder.stat(temporary) is not None:
            folder.unlink(temporary)


def _publish_new(folder, name, data):
    temporary = ".guidance-"+token_hex(12)+".tmp"
    _write_new(folder, temporary, data)
    try:
        if folder.stat(name) is not None:
            raise Conflict("existing guidance file")
        folder.rename(temporary, name)
    finally:
        if folder.stat(temporary) is not None:
            folder.unlink(temporary)


@contextmanager
def _lock(root):
    with _folder(root) as folder, _read_fd(folder, LOCK_FILE, os.O_RDWR) as (fd, _):
        require(os.fstat(fd).st_size == 1, "invalid guidance lock")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield folder
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield folder


def _require_format(value):
    require(value["format"] == FORMAT, "unsupported guidance format")


def _meta(folder):
    result = _json_value(_read(folder, ROOT_FILE))
    exact(result, "format owner scope")
    _require_format(result)
    require(type(result["owner"]) is str
            and len(result["owner"]) == 32, "unmanaged guidance directory")
    return result


def _init_scope(path, owner, scope):
    with _folder(path) as folder:
        folder.mkdir("skills")
        _write_new(folder, RULE_FILE, _public(DEFAULT_RULE))
        _write_new(folder, ROOT_FILE, _json_bytes({"format": FORMAT, "owner": owner, "scope": scope}))


def init_guidance(vault, scopes=()):
    """Explicit owner initialization in an existing, real local vault directory."""
    vault = _absolute(vault)
    require(type(scopes) in (tuple, list) and len(scopes) <= MAX_ENTRIES
            and all(s is not None and _scope(s) for s in scopes) and len(scopes) == len(set(scopes)),
            "invalid guidance scope inventory")
    root = vault/"guidance"
    with _folder(vault) as parent:
        if parent.stat("guidance") is None:
            parent.mkdir("guidance")
            owner = uuid4().hex
            with _folder(root) as folder:
                folder.mkdir("global")
                folder.mkdir("scopes")
                _init_scope(root/"global", owner, None)
                _write_new(folder, LOCK_FILE, b"1")
                _write_new(folder, MAPPINGS_FILE, _json_bytes({"format": FORMAT, "entries": []}))
                # Last: do not adopt an interrupted initialization.
                _write_new(folder, ROOT_FILE, _json_bytes({"format": FORMAT, "owner": owner, "scope": "root"}))
    with _lock(root) as folder:
        meta = _meta(folder)
        require(meta["scope"] == "root" and set(folder.keys()) ==
                {ROOT_FILE, LOCK_FILE, MAPPINGS_FILE, "global", "scopes"}, "unmanaged guidance root")
        _records(folder)
        with _folder(root/"global") as global_folder:
            require(_meta(global_folder) == {**meta, "scope": None}, "unmanaged global guidance")
            _read(global_folder, RULE_FILE)
            with _folder(root/"global"/"skills"):
                pass
        with _folder(root/"scopes") as scope_folder:
            for scope in sorted(scopes):
                path = root/"scopes"/scope
                if scope_folder.stat(scope) is None:
                    scope_folder.mkdir(scope)
                    _init_scope(path, meta["owner"], scope)
                else:
                    with _folder(path) as existing:
                        require(_meta(existing) == {**meta, "scope": scope}, "unmanaged scoped guidance")
                        _read(existing, RULE_FILE)
                        with _folder(path/"skills"):
                            pass
    return root


@contextmanager
def _scope_folder(vault, scope):
    root = _absolute(vault)/"guidance"
    _scope(scope)
    with _lock(root) as root_folder:
        meta = _meta(root_folder)
        require(meta["scope"] == "root", "unmanaged guidance root")
        path = root/"global" if scope is None else root/"scopes"/scope
        with _folder(path) as folder:
            require(_meta(folder) == {**meta, "scope": scope}, "unmanaged scoped guidance")
            yield root, path, folder, meta["owner"]


def read_rule(vault, scope=None):
    with _scope_folder(vault, scope) as (_, _, folder, _):
        return _read(folder, RULE_FILE).decode("utf-8")


def set_rule(vault, text, *, scope=None):
    data = _public(text)
    require(bool(text.strip()), "empty guidance rule")
    with _scope_folder(vault, scope) as (root, _, folder, _):
        old = _read(folder, RULE_FILE)
        if old != data:
            _require_unmapped(root, scope)
            _replace_file(folder, RULE_FILE, data, old)
        return {"status": "unchanged" if old == data else "updated"}


def _skill_payload(name, text, kind, satisfied_by, resources, owner):
    require(_skill(name) and kind in ("procedure", "capability") and names(satisfied_by)
            and len(satisfied_by) <= MAX_ENTRIES, "invalid skill metadata")
    require(type(resources) is dict and len(resources) <= MAX_ENTRIES, "invalid skill resources")
    data = {SKILL_FILE: _public(text)}
    # Use exactly the same limited YAML frontmatter and public screen as the
    # existing reader; no YAML execution, expanded includes, or parser changes.
    try:
        _parse(text, name, body=False)
    except (StopIteration, ValueError) as exc:
        raise Invalid("invalid open skill frontmatter") from exc
    folded = set()
    for relative, value in resources.items():
        require(type(relative) is str and len(relative) <= 160, "invalid skill resource")
        folder, sep, leaf = relative.partition("/")
        require(sep and folder in SKILL_FOLDERS and _part(leaf) and relative.casefold() not in folded,
                "invalid skill resource")
        folded.add(relative.casefold())
        data[relative] = _public(value)
    meta = {"format": FORMAT, "owner": owner, "name": name, "kind": kind,
            "satisfied_by": sorted(satisfied_by), "files": {key: sha(raw) for key, raw in sorted(data.items())}}
    return data, _json_bytes(meta)


def _skill_inventory(path, owner, name):
    with _folder(path) as folder:
        raw = _read(folder, ROOT_FILE)
        meta = _json_value(raw)
        exact(meta, "format owner name kind satisfied_by files")
        _require_format(meta)
        require(meta["owner"] == owner and meta["name"] == name
                and meta["kind"] in ("procedure", "capability") and names(meta["satisfied_by"])
                and type(meta["files"]) is dict and SKILL_FILE in meta["files"],
                "unmanaged skill")
        data = {SKILL_FILE: _read(folder, SKILL_FILE)}
        dirs = set()
        for relative in meta["files"]:
            if relative == SKILL_FILE:
                continue
            sub, sep, leaf = relative.partition("/")
            require(sep and sub in SKILL_FOLDERS and _part(leaf), "invalid skill inventory")
            dirs.add(sub)
            with _folder(path/sub) as resource:
                data[relative] = _read(resource, leaf)
        require(meta["files"] == {key: sha(value) for key, value in data.items()},
                "skill content changed; review before removing")
        require(set(folder.keys()) == {ROOT_FILE, SKILL_FILE, *dirs}, "unmanaged skill contents")
        for sub in dirs:
            with _folder(path/sub) as resource:
                require(set(resource.keys()) == {k.split("/", 1)[1] for k in data if k.startswith(sub+"/")},
                        "unmanaged skill resources")
    descriptor, _ = _parse(data[SKILL_FILE].decode("utf-8"), name, body=False)
    return meta, raw, data, descriptor


def add_skill(vault, name, text, *, scope=None, kind="procedure", satisfied_by=None, resources=None):
    satisfied_by = [] if satisfied_by is None else satisfied_by
    resources = {} if resources is None else resources
    with _scope_folder(vault, scope) as (root, path, _, owner):
        data, meta = _skill_payload(name, text, kind, satisfied_by, resources, owner)
        with _folder(path/"skills") as skills:
            if skills.stat(name) is not None:
                _, old, files, _ = _skill_inventory(path/"skills"/name, owner, name)
                if old == meta and files == data:
                    return {"status": "unchanged"}
                raise Conflict("existing skill differs")
            _require_unmapped(root, scope)
            require(len(skills.keys()) < MAX_ENTRIES, "too many skills")
            skills.mkdir(name)
            with _folder(path/"skills"/name) as folder:
                for sub in sorted({key.split("/", 1)[0] for key in data if "/" in key}):
                    folder.mkdir(sub)
                    with _folder(folder.path/sub) as resource:
                        for relative, value in data.items():
                            if relative.startswith(sub+"/"):
                                _write_new(resource, relative.split("/", 1)[1], value)
                _write_new(folder, ROOT_FILE, meta)
                # Publish SKILL.md last, after all metadata/resources exist.
                _publish_new(folder, SKILL_FILE, data[SKILL_FILE])
        return {"status": "added"}


def _catalog(path, owner):
    with _folder(path/"skills") as folder:
        names_in_tree = folder.keys()
        require(len(names_in_tree) <= MAX_ENTRIES, "too many skills")
        result = []
        for key in names_in_tree:
            require(_skill(key), "unmanaged skill entry")
            meta, _, _, descriptor = _skill_inventory(path/"skills"/key, owner, key)
            result.append({**descriptor, "kind": meta["kind"], "satisfied_by": meta["satisfied_by"]})
        return result


def list_skills(vault, *, scope=None):
    with _scope_folder(vault, scope) as (_, path, _, owner):
        return _catalog(path, owner)


def remove_skill(vault, name, *, scope=None):
    require(_skill(name), "invalid skill name")
    with _scope_folder(vault, scope) as (root, path, _, owner), _folder(path/"skills") as skills:
        if skills.stat(name) is None:
            return {"status": "absent"}
        skill = path/"skills"/name
        _, meta, files, _ = _skill_inventory(skill, owner, name)
        _require_unmapped(root, scope)
        with _folder(skill) as folder:
            # No recursive removal. After checking the entire exact managed
            # inventory, remove the host entry first, then known resources.
            require(_read(folder, SKILL_FILE) == files[SKILL_FILE], "skill changed")
            folder.unlink(SKILL_FILE)
            for sub in sorted({key.split("/", 1)[0] for key in files if "/" in key}):
                with _folder(skill/sub) as resource:
                    for relative, data in files.items():
                        if relative.startswith(sub+"/"):
                            leaf = relative.split("/", 1)[1]
                            require(_read(resource, leaf) == data, "skill resource changed")
                            resource.unlink(leaf)
                    require(not resource.keys(), "unmanaged skill resources")
                folder.rmdir(sub)
            require(_read(folder, ROOT_FILE) == meta, "skill manifest changed")
            folder.unlink(ROOT_FILE)
            require(not folder.keys(), "unmanaged skill contents")
        skills.rmdir(name)
        return {"status": "removed"}


class CanonicalGuidance:
    """Read-only adapter for the one real v4 skills directory.

    Explicitly NOT a replacement of the existing Workspace/OpenGuidance
    authorization entry point. A trusted caller must choose scope and model.
    """

    def __init__(self, vault, scope=None):
        self.vault = _absolute(vault)
        self.scope = _scope(scope)

    def rules(self):
        try:
            return read_rule(self.vault, self.scope)
        except (OSError, Invalid, ValueError):
            return None

    @staticmethod
    def _load(path, owner, key, verified_model, *, body):
        if not _skill(key):
            return None
        skill = path/"skills"/key
        try:
            with _folder(skill) as folder:
                meta = _json_value(_read(folder, ROOT_FILE))
                exact(meta, "format owner name kind satisfied_by files")
                _require_format(meta)
                require(meta["owner"] == owner and meta["name"] == key
                        and meta["kind"] in ("procedure", "capability") and names(meta["satisfied_by"])
                        and type(meta["files"]) is dict, "unmanaged skill")
                if not visible(meta, verified_model):
                    return None
                # Original hardened reader verifies all actual path components,
                # no reparse links or hard links, bounded screened UTF-8.
                checked = _read(folder, SKILL_FILE)
                raw = _text(skill/SKILL_FILE)
                require(raw.encode("utf-8") == checked and sha(checked) == meta["files"].get(SKILL_FILE),
                        "skill changed; reconcile the inventory")
                descriptor, instructions = _parse(raw, key, body=body)
                return descriptor, instructions, meta
        except (OSError, Invalid, ValueError, StopIteration):
            return None

    def summaries(self, reserved=(), verified_model=None):
        try:
            _model(verified_model)
            result = []
            with _scope_folder(self.vault, self.scope) as (_, path, _, owner), _folder(path/"skills") as folder:
                keys = folder.keys()
                if len(keys) > MAX_ENTRIES:
                    return []
                for key in keys:
                    if key not in reserved and (item := self._load(path, owner, key, verified_model, body=False)):
                        result.append(item[0])
            return result
        except (OSError, Invalid, ValueError, NotImplementedError):
            return []

    def load(self, key, verified_model=None, resource=None):
        if resource is not None:
            if type(resource) is not str or not 0 < len(resource) <= 160:
                return None
            folder, _, file = resource.partition("/")
            if folder != "references" or not _part(file) or Path(file).suffix not in (".md", ".txt"):
                return None
        try:
            _model(verified_model)
            with _scope_folder(self.vault, self.scope) as (_, path, _, owner):
                item = self._load(path, owner, key, verified_model, body=True)
                if item is None:
                    return None
                _, body, meta = item
                if resource is None:
                    return body
                if f"]({resource})" not in body and f"`{resource}`" not in body:
                    return None
                actual = path/"skills"/key/resource
                with _folder(actual.parent) as folder:
                    checked = _read(folder, actual.name)
                    raw = _text(actual)
                require(raw.encode("utf-8") == checked and sha(checked) == meta["files"].get(resource),
                        "skill resource changed")
                return raw
        except (OSError, Invalid, ValueError):
            return None


def _scope_path(root, scope):
    _scope(scope)
    return root/"global" if scope is None else root/"scopes"/scope


def _model(value):
    require(value is None or valid_name(value), "verified model identity must be explicit")
    if value is not None:
        require(screen(value) == "public", "invalid verified model identity")
    return value


def _entry(path, owner, verified_model):
    return {"path": str(path/"skills"),
            "exclude": [item["name"] for item in _catalog(path, owner) if not visible(item, _model(verified_model))]}


def plan_skill_entry(vault, *, scope=None, verified_model=None):
    """Pure configuration mapping; caller, never model text, establishes identity."""
    _model(verified_model)
    with _scope_folder(vault, scope) as (_, path, _, owner):
        return _entry(path, owner, verified_model)


def rule_reference(vault, *, scope=None, host="antigravity"):
    """Render an explicit include; never edit a host's rules file."""
    require(host in ("antigravity", "claude"), "unsupported rule reference host")
    with _scope_folder(vault, scope) as (_, path, folder, _):
        _read(folder, RULE_FILE)
        target = (path/RULE_FILE).as_posix()
        # The blueprint defines unquoted includes, not a verified escaping
        # or encoding contract. Allow only absolute ASCII path segments and
        # an optional Windows drive, without altering actual filesystem paths.
        # Other valid names require an explicitly chosen directory mapping.
        require(re.fullmatch(r"(?:[A-Za-z]:)?/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+", target) is not None,
                "rule reference requires an unambiguous path; use an explicit directory mapping")
        return f"@[MemoryStrata]({target})" if host == "antigravity" else f"@{target}"


def _same_path(a, b):
    return _path_key(a) == _path_key(b)


def _path_key(path):
    # Lexical alias detection only. In particular, never resolve another
    # host's paths or follow a user-provided link to guess its target.
    return os.path.normcase(os.path.normpath(str(path)))


def _target(vault, target):
    vault, target = _absolute(vault), _absolute(target)
    require(_part(target.name) and not target.is_relative_to(vault) and not vault.is_relative_to(target),
            "mapping target must be outside the vault")
    return target


def _identity(info, *, parent=False):
    require(info is not None and info.st_ino, "unverifiable mapping identity")
    result = [hex(info.st_dev), hex(info.st_ino)]
    return result if parent else result + [hex(info.st_ctime_ns),
                                          hex(getattr(info, "st_reparse_tag", 0))]


def _parent_identity(folder):
    return _identity(folder.path.lstat() if folder.fd is None else os.fstat(folder.fd), parent=True)


def _records(folder):
    raw = _read(folder, MAPPINGS_FILE)
    registry = _json_value(raw)
    exact(registry, "format entries")
    _require_format(registry)
    require(type(registry["entries"]) is list
            and len(registry["entries"]) <= MAX_ENTRIES, "invalid managed mappings")
    seen = set()
    for item in registry["entries"]:
        require(type(item) is dict and item.get("kind") in ("skills-link", "rules-link", "antigravity"),
                "invalid managed mapping")
        if item["kind"] == "antigravity":
            exact(item, "kind target parent identity digest managed")
            require(type(item["managed"]) is list and 0 < len(item["managed"]) <= MAX_ENTRIES
                    and type(item["digest"]) is str and len(item["digest"]) == 64
                    and all(c in "0123456789abcdef" for c in item["digest"]), "invalid managed entries")
            scopes, paths = set(), set()
            for entry in item["managed"]:
                exact(entry, "scope entry")
                _scope(entry["scope"])
                exact(entry["entry"], "path exclude")
                path = _absolute(entry["entry"]["path"])
                exclusions = entry["entry"]["exclude"]
                require(type(exclusions) is list and all(_skill(k) for k in exclusions)
                        and exclusions == sorted(set(exclusions)) and entry["scope"] not in scopes
                        and _path_key(path) not in paths,
                        "invalid managed entry")
                scopes.add(entry["scope"])
                paths.add(_path_key(path))
        else:
            exact(item, "kind target parent identity scope source")
            _scope(item["scope"])
            _absolute(item["source"])
        target = str(_absolute(item["target"]))
        key = _path_key(target)
        require(key not in seen and type(item["parent"]) is list and len(item["parent"]) == 2
                and type(item["identity"]) is list and len(item["identity"]) == 4
                and all(type(v) is str and v.startswith("0x") for v in [*item["parent"], *item["identity"]]),
                "duplicate managed mapping")
        seen.add(key)
    return registry["entries"], raw


def _recorded(entries, target):
    return next((item for item in entries if _same_path(item["target"], target)), None)


def _save_records(folder, entries, prior):
    require(len(entries) <= MAX_ENTRIES, "too many managed mappings")
    data = _json_bytes({"format": FORMAT, "entries": sorted(entries, key=lambda item: item["target"])})
    if data != prior:
        _replace_file(folder, MAPPINGS_FILE, data, prior)


def _require_unmapped(root, scope):
    # Caller holds the guidance lock throughout the check and mutation.
    with _folder(root) as registry:
        records, _ = _records(registry)
    for record in records:
        scopes = ([item["scope"] for item in record["managed"]]
                  if record["kind"] == "antigravity" else [record["scope"]])
        if scope in scopes:
            raise Conflict("retire the static mapping before changing its scope")


def _static_closure(root, path, folder, owner, target, scope, mode, kind):
    # Content identity only: neither an authorization, a receipt nor a
    # guarantee against writes by software outside this managed interface.
    # Include the rule and scope metadata even for skills-only mappings.
    require(set(folder.keys()) == {ROOT_FILE, RULE_FILE, "skills"},
            "unmanaged scoped guidance contents")
    files = {ROOT_FILE: sha(_read(folder, ROOT_FILE)),
             RULE_FILE: sha(_read(folder, RULE_FILE))}
    with _folder(path/"skills") as skills:
        inventory = skills.keys()
        require(len(inventory) <= MAX_ENTRIES, "too many skills")
        for name in inventory:
            require(_skill(name), "unmanaged skill entry")
            meta, raw, data, _ = _skill_inventory(path/"skills"/name, owner, name)
            require(meta["kind"] == "procedure", "non-procedure in static guidance")
            require(not any(key.startswith("scripts/") for key in data),
                    "script activation closure not wired")
            prefix = "skills/" + name + "/"
            files[prefix + ROOT_FILE] = sha(raw)
            files.update({prefix + key: sha(value) for key, value in data.items()})
    return {"vault": str(root.parent), "target": str(target), "scope": scope,
            "mode": mode, "kind": kind, "files": files}


def _static_target(vault, target, mode, kind):
    require(mode in ("directory", "antigravity") and kind in ("skills", "rules"),
            "unsupported guidance mapping")
    target = _target(vault, target)
    if mode == "antigravity":
        require(kind == "skills" and target.name == "skills.json", "expected a skills.json target")
    return target


def _closure_digest(closure):
    # Canonical JSON, but not a bounded on-disk guidance file: a complete
    # in-memory inventory can exceed the per-file size limit.
    return sha(json.dumps(closure, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")).encode("utf-8"))


def plan_static_mapping(vault, target, *, scope=None, mode="directory", kind="skills"):
    """Read-only pin of an explicit candidate; not an authorization."""
    target = _static_target(vault, target, mode, kind)
    with _scope_folder(vault, scope) as (root, path, folder, owner), _folder(target.parent):
        closure = _static_closure(root, path, folder, owner, target, scope, mode, kind)
        return {"status": "preview", "closure": closure,
                "expected_closure": _closure_digest(closure),
                "owner_receipt_verified": False, "host_load_verified": False}


def _require_static_closure(root, path, folder, owner, target, scope, mode, kind, expected):
    closure = _static_closure(root, path, folder, owner, target, scope, mode, kind)
    require(type(expected) is str and expected == _closure_digest(closure),
            "missing or changed static closure")


def _junction(target, source):
    """Windows ordinary directory junction; no shell or path interpolation."""
    from ctypes import WinDLL, byref, create_string_buffer
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID
    from struct import pack

    kernel = WinDLL("kernel32", use_last_error=True)
    opened = kernel.CreateFileW
    opened.restype = HANDLE
    opened.argtypes = (LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
    control = kernel.DeviceIoControl
    control.restype = BOOL
    control.argtypes = (HANDLE, DWORD, LPVOID, DWORD, LPVOID, DWORD, LPVOID, LPVOID)
    close = kernel.CloseHandle
    close.argtypes = (HANDLE,)
    # A mount-point reparse record needs an absolute DOS path in NT namespace.
    substitute = ("\\??\\" + str(source)).encode("utf-16-le")
    display = str(source).encode("utf-16-le")
    strings = substitute + b"\x00\x00" + display + b"\x00\x00"
    raw = pack("<IHHHHHH", 0xA0000003, 8+len(strings), 0, 0,
               len(substitute), len(substitute)+2, len(display)) + strings
    initial = target.lstat()
    handle = opened(str(target), 0x40000000, 3, None, 3, 0x02200000, None)
    require(handle not in (None, HANDLE(-1).value), "cannot create controlled directory junction")
    try:
        require(os.path.samestat(initial, target.lstat()), "junction destination changed")
        count = DWORD()
        data = create_string_buffer(raw)
        require(control(handle, 0x000900A4, data, len(raw), None, 0, byref(count), None),
                "cannot create controlled directory junction")
    finally:
        close(handle)


def _link_source(folder, target):
    info = folder.stat(target.name)
    if info is None:
        raise Conflict("managed mapping is missing")
    tag = getattr(info, "st_reparse_tag", 0)
    if os.name == "nt":
        require(tag in (0xA0000003, 0xA000000C), "target is not a managed directory link")
        _windows_owner(target)
        raw = os.readlink(target)
        if raw.startswith("\\\\?\\"):
            raw = raw[4:]
        elif raw.startswith("\\??\\"):
            raw = raw[4:]
    else:
        require(stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid(), "target is not an owned directory link")
        raw = os.readlink(target.name, dir_fd=folder.fd)
    identity = _identity(info)
    require(_identity(folder.stat(target.name)) == identity, "mapping changed during verification")
    return _absolute(raw), identity, tag


def _check_link(folder, target, record, source):
    try:
        actual, identity, tag = _link_source(folder, target)
    except (OSError, Invalid) as exc:
        raise Conflict("managed directory link changed") from exc
    if (_parent_identity(folder) != record["parent"] or identity != record["identity"]
            or not _same_path(actual, source) or not _same_path(record["source"], source)):
        raise Conflict("managed directory link changed")
    return tag


def _remove_link(folder, target, record, source):
    tag = _check_link(folder, target, record, source)
    if os.name == "nt" and tag == 0xA0000003:
        # Remove the junction entry only, never recursively delete its source.
        folder.rmdir(target.name)
    else:
        folder.unlink(target.name)


def map_directory(vault, target, *, scope=None, kind="skills", expected_closure=None):
    """Check an explicit static candidate; never activate without owner authority."""
    target = _static_target(vault, target, "directory", kind)
    with _scope_folder(vault, scope) as (root, path, folder, owner), _folder(root) as registry, _folder(target.parent) as out:
        entries, _ = _records(registry)
        record = _recorded(entries, target)
        source = path/"skills" if kind == "skills" else path
        if record is not None:
            require(record["kind"] == kind+"-link" and record["scope"] == scope, "different managed mapping")
            _check_link(out, target, record, source)
        elif out.stat(target.name) is not None:
            raise Conflict("target already exists; not a managed link")
        _require_static_closure(root, path, folder, owner, target, scope, "directory", kind, expected_closure)
        # The exact closure is only content identity. No verified Sink-4
        # owner receipt/control-plane connection is available in this version.
        raise OwnerReceiptNotWired("owner_receipt_not_wired")


def _config(raw):
    config = _json_value(raw)
    items = config.get("entries", [])
    require(type(items) is list and len(items) <= MAX_ENTRIES, "invalid skills configuration")
    seen = set()
    for item in items:
        require(type(item) is dict and type(item.get("path")) is str and item["path"],
                "invalid skills mapping entry")
        # Compare literal paths only. Never read or follow an unrelated host
        # entry, or silently treat its relative path as our canonical source.
        key = _path_key(item["path"])
        require(key not in seen, "duplicate skills configuration path")
        seen.add(key)
    return config, items


def _matching(items, source):
    return [i for i, item in enumerate(items) if _same_path(item["path"], source)]


def _managed_config(folder, target, record, root):
    if (_parent_identity(folder) != record["parent"]
            or folder.stat(target.name) is None
            or _identity(folder.stat(target.name)) != record["identity"]):
        raise Conflict("managed host configuration changed; review before syncing")
    raw = _read(folder, target.name)
    if sha(raw) != record["digest"]:
        raise Conflict("managed host configuration changed; review before syncing")
    config, items = _config(raw)
    for managed in record["managed"]:
        source = _scope_path(root, managed["scope"])/"skills"
        require(_same_path(managed["entry"]["path"], source), "invalid managed skills source")
        indexes = _matching(items, source)
        if len(indexes) != 1 or items[indexes[0]] != managed["entry"]:
            raise Conflict("managed host mapping changed")
    return raw, config, items


def map_antigravity(vault, target, *, scope=None, verified_model=None, expected_closure=None):
    """Check an explicit skills.json candidate without activating it."""
    target = _static_target(vault, target, "antigravity", "skills")
    _model(verified_model)
    with _scope_folder(vault, scope) as (root, path, folder, owner), _folder(root) as registry, _folder(target.parent) as out:
        records, _ = _records(registry)
        previous = _recorded(records, target)
        if previous is not None:
            require(previous["kind"] == "antigravity", "different managed mapping")
            _managed_config(out, target, previous, root)
        elif out.stat(target.name) is not None:
            _, items = _config(_read(out, target.name))
            if _matching(items, path/"skills"):
                raise Conflict("existing user skills entry; not a managed mapping")
        _require_static_closure(root, path, folder, owner, target, scope, "antigravity", "skills", expected_closure)
        raise OwnerReceiptNotWired("owner_receipt_not_wired")


def unlink_target(vault, target):
    """Remove only the exact mapping recorded by this vault, not source files."""
    target = _target(vault, target)
    root = _absolute(vault)/"guidance"
    with _lock(root) as registry, _folder(target.parent) as out:
        meta = _meta(registry)
        require(meta["scope"] == "root", "unmanaged guidance root")
        records, prior = _records(registry)
        record = _recorded(records, target)
        if record is None:
            if out.stat(target.name) is not None:
                raise Conflict("target is not registered; nothing removed")
            return {"status": "absent"}
        if record["kind"] == "antigravity":
            old, config, items = _managed_config(out, target, record, root)
            # Exact registered entries only. All unrelated JSON fields and
            # entries are preserved. An empty config remains a valid config.
            owned = {_path_key(m["entry"]["path"]) for m in record["managed"]}
            remaining = [item for item in items if _path_key(item["path"]) not in owned]
            _replace_file(out, target.name, _json_bytes({**config, "entries": remaining}), old)
        else:
            source = _scope_path(root, record["scope"])
            if record["kind"] == "skills-link":
                source /= "skills"
            _remove_link(out, target, record, source)
        _save_records(registry, [r for r in records if r is not record], prior)
        return {"status": "unmapped"}
