"""Bounded, read-only open guidance. Configuration is supplied by the owner."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat

from .book import exact, names
from .security import screen
from .wire import Invalid, require

MAX_BYTES = 64 * 1024
MAX_ENTRIES = 128
SKILLS = (".agents", "skills")
SKILL = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PART = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*")
DEVICE = {"con", "prn", "aux", "nul", *(f"{p}{i}" for p in ("com", "lpt") for i in range(10))}


def _part(value):
    return bool(PART.fullmatch(value) and value.split(".")[0].casefold() not in DEVICE)


def _skill(value):
    return type(value) is str and len(value) <= 64 and bool(SKILL.fullmatch(value)) and _part(value)


def _skill_parts(mapping):
    layout = mapping.get("layout", "dot_agents")
    require(type(layout) is str and layout in ("dot_agents", "canonical"),
            "invalid open guidance layout")
    return SKILLS if layout == "dot_agents" else ("skills",)


def validate(mappings, scopes):
    require(type(mappings) is dict and mappings.keys() <= scopes.keys(), "invalid open guidance scopes")
    for mapping in mappings.values():
        exact(mapping, "root", "skills layout")
        _skill_parts(mapping)
        raw = mapping["root"]
        require(type(raw) is str and 0 < len(raw) <= 1024 and
                all(ord(c) >= 32 and c != "\x7f" for c in raw), "invalid open guidance root")
        root = Path(raw)
        require(root.is_absolute() and root != root.parent and ".." not in root.parts
                and not root.anchor.startswith(("//", "\\\\")), "invalid open guidance root")
        if os.name == "nt":
            require(all(":" not in p and not p.endswith((" ", ".")) for p in root.parts[1:]),
                    "invalid open guidance root")
        modes = mapping.get("skills", {})
        require(type(modes) is dict, "invalid open skill metadata")
        for name, mode in modes.items():
            exact(mode, "kind", "satisfied_by")
            require(_skill(name) and mode["kind"] in ("procedure", "capability")
                    and names(mode.get("satisfied_by", [])), "invalid open skill metadata")


def visible(declaration, verified_model):
    """A verified exact identity can suppress a capability, never a procedure."""
    return (declaration.get("kind") != "capability" or verified_model is None
            or verified_model not in declaration.get("satisfied_by", ()))


def _windows_check_handle(handle, path):
    from ctypes import WinDLL, create_unicode_buffer
    from ctypes.wintypes import DWORD, HANDLE, LPWSTR

    kernel = WinDLL("kernel32", use_last_error=True)
    final = kernel.GetFinalPathNameByHandleW
    final.argtypes = (HANDLE, LPWSTR, DWORD, DWORD)
    final.restype = DWORD
    result = create_unicode_buffer(32768)
    length = final(handle, result, len(result), 0)
    require(0 < length < len(result) and result.value.startswith("\\\\?\\")
            and Path(result.value[4:]) == path, "invalid open guidance location")


def _windows_stat(path, check):
    info = path.lstat()
    require(not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and check(info.st_mode),
            "invalid open guidance file")
    return info


@contextmanager
def _directory(path):
    with ExitStack() as stack:
        if os.name == "nt":
            from ctypes import WinDLL
            from ctypes.wintypes import DWORD, HANDLE, LPCWSTR, LPVOID

            # Keep the verified directory chain open without delete sharing.
            # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES (0x81) is read-only
            # and participates in sharing checks; attribute-only access does not.
            # Check both the opened object and the path before reading entries.
            kernel = WinDLL("kernel32", use_last_error=True)
            opened = kernel.CreateFileW
            opened.argtypes = (LPCWSTR, DWORD, DWORD, LPVOID, DWORD, DWORD, HANDLE)
            opened.restype = HANDLE
            closed = kernel.CloseHandle
            closed.argtypes = (HANDLE,)
            current = Path(path.anchor)
            for part in path.parts[1:]:
                current /= part
                _windows_stat(current, stat.S_ISDIR)
                handle = opened(str(current), 0x81, 3, None, 3, 0x02200000, None)
                require(handle not in (None, HANDLE(-1).value), "invalid open guidance directory")
                stack.callback(closed, handle)
                _windows_check_handle(handle, current)
                _windows_stat(current, stat.S_ISDIR)
            yield path
        else:
            # Directory-relative opens with no following, including ancestors
            # of the configured root. A replaceable absolute string is not a handle.
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            key = os.open(path.anchor, flags)
            stack.callback(os.close, key)
            for part in path.parts[1:]:
                key = os.open(part, flags, dir_fd=key)
                stack.callback(os.close, key)
            yield key


def _text(path):
    # File and all path components are checked before consuming any bytes.
    with _directory(path.parent) as folder, ExitStack() as stack:
        if os.name == "nt":
            from msvcrt import get_osfhandle

            first = _windows_stat(path, stat.S_ISREG)
            fd = os.open(path, os.O_RDONLY | os.O_BINARY)
            stack.callback(os.close, fd)
            opened = os.fstat(fd)
            require(os.path.samestat(first, opened), "invalid open guidance file")
            _windows_check_handle(get_osfhandle(fd), path)
        else:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            stack.callback(os.close, fd)
            opened = os.fstat(fd)
        require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1 and opened.st_size <= MAX_BYTES,
                "invalid open guidance file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            content = stream.read(MAX_BYTES + 1)
        require(len(content) <= MAX_BYTES, "open guidance file too large")
    result = content.decode("utf-8-sig")
    require("\x00" not in result and screen(result) == "public", "unsafe open guidance")
    return result


def _scalar(raw, continuation):
    if raw in (">", ">-", "|", "|-"):
        return " ".join(x.strip() for x in continuation if x.strip())
    require(not continuation, "invalid open skill frontmatter")
    if raw.startswith('"'):
        raw = json.loads(raw)
    elif raw.startswith("'"):
        require(len(raw) >= 2 and raw.endswith("'"), "invalid open skill scalar")
        raw = raw[1:-1].replace("''", "'")
    else:
        raw = raw.split(" #", 1)[0].rstrip()
        require(not raw.startswith(("!", "&", "*", "{", "[", "#")), "invalid open skill scalar")
    require(type(raw) is str, "invalid open skill scalar")
    return raw


# Iterate header lines only: no split or join of the instruction body at Level 1.
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")
_NONSPACE = re.compile(r"\S")


def _parse(raw, key, *, body):
    lines = _LINE.finditer(raw)
    opening = next(lines)
    require(opening.group().rstrip("\r\n") == "---", "missing open skill frontmatter")
    fields, start, current = {}, None, None
    for match in lines:
        line = match.group()
        if line.rstrip("\r\n") == "---":
            start = match.end()
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith(" "):
            require(current is not None, "invalid open skill frontmatter")
            fields[current][1].append(line)
        else:
            field, sep, value = line.partition(":")
            require(sep and bool(re.fullmatch(r"[a-z][a-z0-9_-]*", field)) and field not in fields,
                    "invalid open skill frontmatter")
            current = field
            fields[field] = value.strip(), []
    require(start is not None and _NONSPACE.search(raw, start) and {"name", "description"} <= fields.keys(),
            "invalid open skill frontmatter")
    desc = _scalar(*fields["description"])
    require(_scalar(*fields["name"]) == key and 0 < len(desc.strip()) <= 1024
            and not any(ord(c) < 32 or c == "\x7f" for c in desc) and screen(desc) == "public",
            "invalid open skill descriptor")
    return {"name": key, "trigger": desc}, raw[start:] if body else None


class OpenGuidance:
    """Bound scoped file reader; no mutable state, execution or network API."""

    def __init__(self, mapping):
        self.root = Path(mapping["root"])
        self.modes = mapping.get("skills", {})
        self._skills = _skill_parts(mapping)

    def rules(self):
        try:
            return _text(self.root / "AGENTS.md")
        except (OSError, Invalid, ValueError):
            return None

    def _load(self, key, verified_model, *, body):
        if not _skill(key) or not visible(self.modes.get(key, {}), verified_model):
            return None
        try:
            return _parse(_text(self.root.joinpath(*self._skills, key, "SKILL.md")), key, body=body)
        except (OSError, Invalid, ValueError):
            return None

    def summaries(self, reserved, verified_model):
        try:
            with _directory(self.root.joinpath(*self._skills)) as folder, os.scandir(folder) as entries:
                keys = [entry.name for entry in islice(entries, MAX_ENTRIES + 1)]
        except (OSError, Invalid, ValueError, NotImplementedError):
            return []
        if len(keys) > MAX_ENTRIES:
            return []
        result = []
        for key in sorted(keys):
            if key not in reserved and (item := self._load(key, verified_model, body=False)) is not None:
                result.append(item[0])
        return result

    def load(self, key, verified_model, resource):
        # A resource request never expands the filesystem permission surface.
        # Reject malformed selectors before opening even the parent instructions.
        if resource is not None:
            if type(resource) is not str or not 0 < len(resource) <= 160:
                return None
            folder, _, file = resource.partition("/")
            if folder not in ("references", "assets") or not _part(file) or Path(file).suffix not in (".md", ".txt"):
                return None
        item = self._load(key, verified_model, body=True)
        if item is None:
            return None
        body = item[1]
        if resource is None:
            return body
        # The *current* screened instructions, not a stale catalog entry, must
        # explicitly name this one resource. Never expand links in the result.
        if f"]({resource})" not in body and f"`{resource}`" not in body:
            return None
        try:
            return _text(self.root.joinpath(*self._skills, key, folder, file))
        except (OSError, Invalid, ValueError):
            return None
