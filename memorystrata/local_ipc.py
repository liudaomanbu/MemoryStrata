"""Local-only byte transport, not a Broker role, host credential or ledger API.

Standard-library native endpoints. This module does not open a workspace,
grant access, start an engine, run a provider or handle actual memory records.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import errno
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import sys
import threading
import time

MAX_REQUEST = 1024 * 1024  # bytes before LF (same bound for responses)
PROTOCOL_VERSION = 1
CHUNK = 8192
POLL = .05
MAX_INSTANCES = 64
DEFAULT_LISTENERS = 8
_MAX_DEPTH = 64

# GetOverlappedResult with a dedicated, already-signalled event still needs
# an actual completion result. Unknown API errors and pending/incomplete
# statuses are not a licence to release native OVERLAPPED storage.
_WIN_COMPLETED_ERRORS = frozenset((38, 109, 232, 233, 995))  # EOF / closed pipe / operation aborted


def _win_completion_verified(ok, error):
    return bool(ok) or error in _WIN_COMPLETED_ERRORS


def _win_disconnect_verified(ok, error):
    # ERROR_PIPE_NOT_CONNECTED means no process on the other end. In
    # contrast ERROR_NO_DATA can mean the previous client closed while
    # its server instance has not yet been disconnected.
    return bool(ok) or error == 233


def _native_shutdown_verified():
    return not (os.name == "nt" and _native_uncertain.is_set())


class IPCError(Exception):
    """Sanitized, fixed-code transport failure. Never echo request or key."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _seconds(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 600:
        raise ValueError("timeout must be finite and in (0, 600]")
    return float(value)


def _remaining(deadline, cancelled):
    if cancelled():
        raise IPCError("cancelled")
    if deadline is None:
        return POLL
    left = deadline - time.monotonic()
    if left <= 0:
        raise IPCError("timeout")
    return min(left, POLL)


def _pairs(items):
    result = {}
    for key, value in items:
        if key.lower() in result:
            raise IPCError("bad_frame")
        # Duplicate keys are rejected case-insensitively, without changing
        # the key spelling in the caller's actual payload.
        result[key.lower()] = (key, value)
    return dict(result.values())


def _bad_constant(_value):
    raise IPCError("bad_frame")


def _shape(value, depth=0, remaining=None):
    # Bound recursion and aggregate work even for trusted callback output.
    # The byte encoder below still enforces the exact serialized byte limit.
    if remaining is None:
        remaining = [MAX_REQUEST]
    remaining[0] -= 1
    if depth > _MAX_DEPTH:
        raise IPCError("bad_frame")
    if remaining[0] < 0:
        raise IPCError("frame_too_large")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str:
                raise IPCError("bad_frame")
            remaining[0] -= len(key)
            if remaining[0] < 0:
                raise IPCError("frame_too_large")
            _shape(child, depth + 1, remaining)
    elif type(value) is list:
        for child in value:
            _shape(child, depth + 1, remaining)
    elif type(value) is str:
        remaining[0] -= len(value)
        if remaining[0] < 0:
            raise IPCError("frame_too_large")
    elif type(value) is float:
        if not math.isfinite(value):
            raise IPCError("bad_frame")
    elif type(value) not in (int, bool, type(None)):
        raise IPCError("bad_frame")


def _encode(obj, limit=MAX_REQUEST):
    if type(obj) is not dict:
        raise IPCError("bad_frame")
    try:
        _shape(obj)
        out = bytearray()
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for part in encoder.iterencode(obj):
            data = part.encode("utf-8", "strict")
            if len(out) + len(data) > limit:
                raise IPCError("frame_too_large")
            out.extend(data)
        out.append(10)
        return bytes(out)
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise IPCError("bad_frame") from None


def _decode(raw):
    try:
        obj = json.loads(raw.decode("utf-8", "strict"), object_pairs_hook=_pairs,
                         parse_constant=_bad_constant)
        if type(obj) is not dict:
            raise IPCError("bad_frame")
        _shape(obj)
        return obj
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise IPCError("bad_frame") from None


class _Frames:
    def __init__(self, channel, cancelled, limit=MAX_REQUEST):
        self.channel, self.cancelled, self.limit = channel, cancelled, limit
        self.buffer = bytearray()

    def read(self, deadline):
        while True:
            _remaining(deadline, self.cancelled)
            line = self.buffer.find(b"\n")
            if line >= 0:
                if line > self.limit:
                    raise IPCError("frame_too_large")
                raw = bytes(self.buffer[:line])
                del self.buffer[:line + 1]
                return _decode(raw)
            if len(self.buffer) > self.limit:
                raise IPCError("frame_too_large")
            # At most limit+1 bytes held, including a possible delimiter.
            data = self.channel.read(min(CHUNK, self.limit + 1 - len(self.buffer)), deadline, self.cancelled)
            if not data:
                if self.buffer:
                    raise IPCError("bad_frame")
                raise EOFError
            self.buffer.extend(data)

    def write(self, obj, deadline):
        _remaining(deadline, self.cancelled)
        self.channel.write(_encode(obj, self.limit), deadline, self.cancelled)


def _identity(text):
    return isinstance(text, str) and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", text) is not None


def _digest(text):
    return type(text) is str and re.fullmatch("[0-9a-f]{64}", text) is not None


@dataclass(frozen=True)
class Endpoint:
    """A trusted caller supplies an identity and existing private runtime dir.

    Scope/path claims from a protocol request cannot construct this object.
    On Windows the directory is unused and the path is always machine-local.
    """
    workspace: str
    runtime_dir: Path | None = None

    def __post_init__(self):
        if not _identity(self.workspace):
            raise ValueError("workspace must be a short local identifier")
        if os.name != "nt":
            if self.runtime_dir is None:
                raise ValueError("private runtime directory required")
            path = Path(self.runtime_dir)
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError("absolute private runtime directory required")
            object.__setattr__(self, "runtime_dir", path)

    @property
    def name(self):
        token = hashlib.sha256(self.workspace.encode("ascii")).hexdigest()[:24]
        if os.name == "nt":
            return "\\\\.\\pipe\\memorystrata-" + token
        return str(self.runtime_dir / ("ms-" + token + ".sock"))


def _same_stat(a, b):
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _unix_dir(endpoint):
    if not (sys.platform.startswith("linux") or sys.platform == "darwin" or "bsd" in sys.platform):
        raise IPCError("endpoint_denied")
    if not hasattr(os, "getuid") or os.getuid() != os.geteuid():
        raise IPCError("endpoint_denied")
    try:
        s = endpoint.runtime_dir.lstat()
        if (not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid()
                or stat.S_IMODE(s.st_mode) != 0o700):
            raise IPCError("endpoint_denied")
        return s
    except OSError:
        raise IPCError("endpoint_denied") from None


def _unix_node(endpoint):
    s = os.lstat(endpoint.name)
    if not stat.S_ISSOCK(s.st_mode) or s.st_uid != os.getuid() or stat.S_IMODE(s.st_mode) != 0o600:
        raise IPCError("endpoint_denied")
    return s


def _peer_uid(conn):
    """Mac LOCAL_PEERCRED is not Linux's struct ucred; use getpeereid."""
    if hasattr(socket, "SO_PEERCRED") and sys.platform.startswith("linux"):
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", raw)[1]
    if sys.platform == "darwin" or "bsd" in sys.platform:
        import ctypes as c
        lib = c.CDLL(None, use_errno=True)
        func = lib.getpeereid
        func.argtypes = [c.c_int, c.POINTER(c.c_uint), c.POINTER(c.c_uint)]
        func.restype = c.c_int
        uid, gid = c.c_uint(), c.c_uint()
        if func(conn.fileno(), c.byref(uid), c.byref(gid)) == 0:
            return uid.value
    raise IPCError("peer_denied")


class _UnixChannel:
    def __init__(self, conn):
        self.conn = conn

    def read(self, count, deadline, cancelled):
        while True:
            self.conn.settimeout(_remaining(deadline, cancelled))
            try:
                return self.conn.recv(count)
            except (socket.timeout, InterruptedError):
                continue

    def write(self, data, deadline, cancelled):
        view = memoryview(data)
        while view:
            self.conn.settimeout(_remaining(deadline, cancelled))
            try:
                n = self.conn.send(view)
                if not n:
                    raise EOFError
                view = view[n:]
            except (socket.timeout, InterruptedError):
                continue

    def close(self):
        self.conn.close()


class _UnixListener:
    """An owned flock and an inode fence; never unlink unknown entries."""
    def __init__(self, endpoint, backlog):
        import fcntl
        self.endpoint, self.dir = endpoint, _unix_dir(endpoint)
        self.sock = None
        self.node = None
        self.lockfd = None
        try:
            lockpath = endpoint.name + ".lock"
            fd = self.lockfd = os.open(lockpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
                                     | os.O_NONBLOCK, 0o600)
            s = os.fstat(fd)
            if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.getuid()
                    or stat.S_IMODE(s.st_mode) != 0o600 or not _same_stat(s, os.lstat(lockpath))):
                raise IPCError("endpoint_denied")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise IPCError("endpoint_busy") from None
            self._check_dir()
            try:
                old = _unix_node(endpoint)
            except FileNotFoundError:
                old = None
            if old is not None:
                # Refused connect is the only stale result accepted. An
                # inaccessible, saturated or ambiguous peer stays untouched.
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(.25)
                    try:
                        probe.connect(endpoint.name)
                    except OSError as exc:
                        if exc.errno != errno.ECONNREFUSED:
                            raise IPCError("endpoint_busy") from None
                    else:
                        raise IPCError("endpoint_busy")
                self._check_dir()
                if not _same_stat(old, _unix_node(endpoint)):
                    raise IPCError("endpoint_denied")
                os.unlink(endpoint.name)
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(endpoint.name)
            self.node = os.lstat(endpoint.name)
            self._check_dir()
            # Directory is inaccessible to other users even during bind/chmod.
            os.chmod(endpoint.name, 0o600)
            if not _same_stat(self.node, _unix_node(endpoint)):
                raise IPCError("endpoint_denied")
            self.sock.listen(backlog)
            self.sock.settimeout(POLL)
        except (OSError, IPCError):
            self.close()
            raise

    def _check_dir(self):
        if not _same_stat(self.dir, _unix_dir(self.endpoint)):
            raise IPCError("endpoint_denied")

    def accept(self, cancelled):
        while True:
            _remaining(None, cancelled)
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, InterruptedError):
                continue
            try:
                if _peer_uid(conn) != os.getuid():
                    raise IPCError("peer_denied")
                return _UnixChannel(conn)
            except (IPCError, OSError):
                conn.close()
                # Do not consume one listener permanently for a denied peer.
                continue

    def close(self):
        try:
            if self.sock:
                self.sock.close()
            if self.node:
                # Only remove the exact socket this listener created.
                try:
                    self._check_dir()
                    current = os.lstat(self.endpoint.name)
                    if stat.S_ISSOCK(current.st_mode) and _same_stat(self.node, current):
                        os.unlink(self.endpoint.name)
                except (OSError, IPCError):
                    pass
        finally:
            if self.lockfd is not None:
                os.close(self.lockfd)
                self.lockfd = None
            self.node = None


def _unix_connect(endpoint, deadline, cancelled):
    directory = _unix_dir(endpoint)
    while True:
        _remaining(deadline, cancelled)
        try:
            node = _unix_node(endpoint)
        except FileNotFoundError:
            time.sleep(_remaining(deadline, cancelled))
            continue
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.settimeout(_remaining(deadline, cancelled))
            conn.connect(endpoint.name)
            if (_peer_uid(conn) != os.getuid()
                    or not _same_stat(node, _unix_node(endpoint))
                    or not _same_stat(directory, _unix_dir(endpoint))):
                raise IPCError("peer_denied")
            return _UnixChannel(conn)
        except (socket.timeout, ConnectionRefusedError, FileNotFoundError):
            conn.close()
            time.sleep(_remaining(deadline, cancelled))
        except BaseException:
            conn.close()
            raise


if os.name == "nt":
    import ctypes as _c
    from ctypes import wintypes as _w

    _kernel = _c.WinDLL("kernel32", use_last_error=True)
    _adv = _c.WinDLL("advapi32", use_last_error=True)
    _HANDLE = _w.HANDLE
    _DWORD = _w.DWORD
    _BOOL = _w.BOOL
    _P = _c.c_void_p
    _LPDWORD = _c.POINTER(_DWORD)
    _INVALID = _c.c_void_p(-1).value
    _OVERLAPPED_FLAG = 0x40000000
    _FIRST_INSTANCE = 0x00080000
    _REJECT_REMOTE = 0x08
    _BAD_PIPE = (109, 232, 233)  # closed / no data / not connected

    def _api(lib, name, result, *args):
        f = getattr(lib, name)
        f.restype, f.argtypes = result, args
        return f

    class _SecurityAttributes(_c.Structure):
        _fields_ = [("nLength", _DWORD), ("lpSecurityDescriptor", _P), ("bInheritHandle", _BOOL)]

    class _Overlapped(_c.Structure):
        _fields_ = [("Internal", _c.c_size_t), ("InternalHigh", _c.c_size_t),
                    ("Offset", _DWORD), ("OffsetHigh", _DWORD), ("hEvent", _HANDLE)]

    class _SidAttributes(_c.Structure):
        _fields_ = [("Sid", _P), ("Attributes", _DWORD)]

    class _ACL(_c.Structure):
        _fields_ = [("revision", _w.BYTE), ("reserved", _w.BYTE), ("size", _w.WORD),
                    ("count", _w.WORD), ("reserved2", _w.WORD)]

    class _AceHeader(_c.Structure):
        _fields_ = [("kind", _w.BYTE), ("flags", _w.BYTE), ("size", _w.WORD), ("mask", _DWORD)]

    _close_handle = _api(_kernel, "CloseHandle", _BOOL, _HANDLE)
    _local_free = _api(_kernel, "LocalFree", _P, _P)
    _current_process = _api(_kernel, "GetCurrentProcess", _HANDLE)
    _open_process = _api(_kernel, "OpenProcess", _HANDLE, _DWORD, _BOOL, _DWORD)
    _open_token = _api(_adv, "OpenProcessToken", _BOOL, _HANDLE, _DWORD, _c.POINTER(_HANDLE))
    _token_info = _api(_adv, "GetTokenInformation", _BOOL, _HANDLE, _c.c_int, _P, _DWORD, _LPDWORD)
    _sid_string = _api(_adv, "ConvertSidToStringSidW", _BOOL, _P, _c.POINTER(_P))
    _sddl = _api(_adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", _BOOL,
                _w.LPCWSTR, _DWORD, _c.POINTER(_P), _LPDWORD)
    _get_security_info = _api(_adv, "GetSecurityInfo", _DWORD, _HANDLE, _c.c_int, _DWORD,
                              _c.POINTER(_P), _c.POINTER(_P), _c.POINTER(_P),
                              _c.POINTER(_P), _c.POINTER(_P))
    _valid_acl = _api(_adv, "IsValidAcl", _BOOL, _P)
    _sd_control = _api(_adv, "GetSecurityDescriptorControl", _BOOL,
                      _P, _c.POINTER(_w.WORD), _LPDWORD)
    _sd_dacl = _api(_adv, "GetSecurityDescriptorDacl", _BOOL,
                   _P, _c.POINTER(_BOOL), _c.POINTER(_P), _c.POINTER(_BOOL))
    _get_ace = _api(_adv, "GetAce", _BOOL, _P, _DWORD, _c.POINTER(_P))
    _valid_sid = _api(_adv, "IsValidSid", _BOOL, _P)
    _create_pipe = _api(_kernel, "CreateNamedPipeW", _HANDLE, _w.LPCWSTR,
                       _DWORD, _DWORD, _DWORD, _DWORD, _DWORD, _DWORD,
                       _c.POINTER(_SecurityAttributes))
    _create_file = _api(_kernel, "CreateFileW", _HANDLE, _w.LPCWSTR, _DWORD, _DWORD,
                       _P, _DWORD, _DWORD, _HANDLE)
    _connect_pipe = _api(_kernel, "ConnectNamedPipe", _BOOL, _HANDLE, _c.POINTER(_Overlapped))
    _disconnect_pipe = _api(_kernel, "DisconnectNamedPipe", _BOOL, _HANDLE)
    _server_pid = _api(_kernel, "GetNamedPipeServerProcessId", _BOOL, _HANDLE, _LPDWORD)
    _client_pid = _api(_kernel, "GetNamedPipeClientProcessId", _BOOL, _HANDLE, _LPDWORD)
    _create_event = _api(_kernel, "CreateEventW", _HANDLE, _P, _BOOL, _BOOL, _w.LPCWSTR)
    _wait = _api(_kernel, "WaitForSingleObject", _DWORD, _HANDLE, _DWORD)
    _read_file = _api(_kernel, "ReadFile", _BOOL, _HANDLE, _P, _DWORD,
                      _LPDWORD, _c.POINTER(_Overlapped))
    _write_file = _api(_kernel, "WriteFile", _BOOL, _HANDLE, _P, _DWORD,
                       _LPDWORD, _c.POINTER(_Overlapped))
    _overlapped_result = _api(_kernel, "GetOverlappedResult", _BOOL,
                              _HANDLE, _c.POINTER(_Overlapped), _LPDWORD, _BOOL)
    _cancel_io = _api(_kernel, "CancelIoEx", _BOOL, _HANDLE, _c.POINTER(_Overlapped))

    # An unexpected cancellation non-completion must not free native buffers
    # or continue with another instance. Fail closed for the remainder of this
    # process, retaining only operations already in flight; never claim clean
    # shutdown. These buffers are not shared between channels.
    _native_uncertain = threading.Event()
    _native_guard = threading.Lock()
    _retained_native = []
    _native_slots = threading.BoundedSemaphore(2 * MAX_INSTANCES)

    def _win_check(ok, code="endpoint_denied"):
        if not ok:
            raise IPCError(code)

    def _native_cleanup_failed():
        _native_uncertain.set()
        raise IPCError("native_io_unverified") from None

    def _close_owned_handle(handle):
        # A zero BOOL is a failure, not an already-closed success. Never
        # retry a potentially stale/recycled handle after an unknown result.
        if not _close_handle(handle):
            _native_cleanup_failed()

    def _free_owned_memory(ptr):
        # LocalFree returns NULL on success; a non-NULL result is failure.
        if _local_free(ptr):
            _native_cleanup_failed()

    def _disconnect_instance(handle):
        if _native_uncertain.is_set():
            raise IPCError("native_io_unverified")
        ok = _disconnect_pipe(handle)
        error = 0 if ok else _c.get_last_error()
        if not _win_disconnect_verified(ok, error):
            _native_cleanup_failed()

    def _sid_text(sid):
        _win_check(_valid_sid(sid))
        ptr = _P()
        _win_check(_sid_string(sid, _c.byref(ptr)))
        try:
            result = _c.wstring_at(ptr)
            _win_check(re.fullmatch(r"S-1-(?:\d+-)*\d+", result))
            return result
        finally:
            _free_owned_memory(ptr)

    def _process_sid(process):
        token = _HANDLE()
        _win_check(_open_token(process, 8, _c.byref(token)))  # TOKEN_QUERY
        try:
            size = _DWORD()
            _token_info(token, 1, None, 0, _c.byref(size))  # TokenUser
            _win_check(0 < size.value <= 65536)
            info = _c.create_string_buffer(size.value)
            _win_check(_token_info(token, 1, info, size, _c.byref(size)))
            return _sid_text(_SidAttributes.from_buffer(info).Sid)
        finally:
            _close_owned_handle(token)

    def _own_sid():
        return _process_sid(_current_process())

    def _pipe_peer(handle, server_side, expected):
        pid = _DWORD()
        _win_check((_client_pid if server_side else _server_pid)(handle, _c.byref(pid)), "peer_denied")
        process = _open_process(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        _win_check(process, "peer_denied")
        try:
            _win_check(_process_sid(process) == expected, "peer_denied")
        finally:
            _close_owned_handle(process)

    def _pipe_acl(handle, expected):
        # Named pipes are documented securable file objects. Ask the
        # existing open handle via GetSecurityInfo(SE_FILE_OBJECT), not a
        # path or GetKernelObjectSecurity's process/event/token API.
        sd, acl = _P(), _P()
        result = _get_security_info(handle, 1, 4, None, None, _c.byref(acl),
                                    None, _c.byref(sd))  # SE_FILE_OBJECT / DACL_SECURITY_INFORMATION
        _win_check(result == 0 and sd.value)
        try:
            # Validate the *actual* DACL. Missing / NULL DACL, inherited,
            # broad or extra ACEs fail, even if the process SID is correct.
            flags, rev = _w.WORD(), _DWORD()
            _win_check(_sd_control(sd, _c.byref(flags), _c.byref(rev)))
            _win_check(flags.value & 0x1000)  # SE_DACL_PROTECTED
            present, defaulted, actual = _BOOL(), _BOOL(), _P()
            _win_check(_sd_dacl(sd, _c.byref(present), _c.byref(actual), _c.byref(defaulted)))
            _win_check(present.value and actual.value and actual.value == acl.value
                       and not defaulted.value and _valid_acl(actual))
            header = _ACL.from_address(actual.value)
            _win_check(header.count == 1 and header.size >= _c.sizeof(_ACL) + _c.sizeof(_AceHeader))
            ace = _P()
            _win_check(_get_ace(actual, 0, _c.byref(ace)))
            _win_check(ace.value and actual.value + _c.sizeof(_ACL) <= ace.value
                       and ace.value + _c.sizeof(_AceHeader) <= actual.value + header.size)
            entry = _AceHeader.from_address(ace.value)
            _win_check(entry.kind == 0 and entry.flags == 0
                       and entry.size >= _c.sizeof(_AceHeader) + 8
                       and ace.value + entry.size <= actual.value + header.size
                       and entry.mask in (0x10000000, 0x001F01FF))  # GA / FILE_ALL_ACCESS
            _win_check(_sid_text(ace.value + _c.sizeof(_AceHeader)) == expected)
        finally:
            _free_owned_memory(sd)

    def _pipe_create(endpoint, sid, first, max_instances):
        desc = _P()
        _win_check(_sddl("D:P(A;;GA;;;" + sid + ")", 1, _c.byref(desc), None))
        try:
            attrs = _SecurityAttributes(_c.sizeof(_SecurityAttributes), desc, False)
            flags = 3 | _OVERLAPPED_FLAG | (_FIRST_INSTANCE if first else 0)
            h = _create_pipe(endpoint.name, flags, _REJECT_REMOTE, max_instances,
                             65536, 65536, 100, _c.byref(attrs))
            if h == _INVALID or not h:
                code = _c.get_last_error()
                raise IPCError("endpoint_busy" if first and code == 5 else "endpoint_denied")
        except BaseException:
            _free_owned_memory(desc)
            raise
        try:
            # CreateNamedPipe has consumed the security attributes. If
            # descriptor cleanup or subsequent verification fails, the
            # newly owned handle is still accounted for and closed.
            _free_owned_memory(desc)
            _pipe_acl(h, sid)
            return h
        except BaseException:
            _close_owned_handle(h)
            raise

    def _overlap(handle, operation, buffer, count, deadline, cancelled):
        while True:
            if _native_uncertain.is_set():
                raise IPCError("native_io_unverified")
            if _native_slots.acquire(timeout=_remaining(deadline, cancelled)):
                break
        retained = False
        event = None
        try:
            if _native_uncertain.is_set():
                raise IPCError("native_io_unverified")
            event = _create_event(None, True, False, None)
            _win_check(event, "native_io")
            ov = _Overlapped(hEvent=event)
            transferred = _DWORD()
            if operation == "connect":
                ok = _connect_pipe(handle, _c.byref(ov))
            else:
                fn = _read_file if operation == "read" else _write_file
                ok = fn(handle, buffer, count, _c.byref(transferred), _c.byref(ov))
            if ok:
                return transferred.value
            err = _c.get_last_error()
            if operation == "connect" and err == 535:  # client connected before ConnectNamedPipe
                return 0
            if err in _BAD_PIPE:
                raise EOFError
            if err != 997:  # ERROR_IO_PENDING
                raise IPCError("native_io")
            def unverified():
                nonlocal retained
                _native_uncertain.set()
                with _native_guard:
                    _retained_native.append((handle, event, ov, buffer, transferred))
                retained = True
                raise IPCError("native_io_unverified") from None

            def completion():
                # The event belongs to this one operation. Even after its
                # signal, require successful completion or a known terminal
                # I/O error; 996 (ERROR_IO_INCOMPLETE), 997 (IO_PENDING), and
                # ambiguous API failures are deliberately not terminal proof.
                try:
                    complete = _overlapped_result(handle, _c.byref(ov), _c.byref(transferred), False)
                    status = 0 if complete else _c.get_last_error()
                except BaseException:
                    unverified()
                if not _win_completion_verified(complete, status):
                    unverified()
                return complete, status

            try:
                while True:
                    ms = max(1, math.ceil(_remaining(deadline, cancelled) * 1000))
                    result = _wait(event, ms)
                    if result == 0:
                        break
                    if result != 258:
                        raise IPCError("native_io")
            except BaseException:
                try:
                    _cancel_io(handle, _c.byref(ov))
                    result = _wait(event, 2000)
                except BaseException:
                    unverified()
                # Cancellation may race with success or ERROR_NOT_FOUND.
                # Verify the actual completion, not the cancellation call;
                # neither a timeout nor a mere event signal releases storage.
                if result != 0:
                    unverified()
                completion()
                raise
            complete, status = completion()
            if not complete:
                if status in _BAD_PIPE or status == 38:  # ERROR_HANDLE_EOF
                    raise EOFError
                raise IPCError("native_io")
            return transferred.value
        finally:
            if not retained:
                try:
                    if event:
                        _close_owned_handle(event)
                finally:
                    _native_slots.release()

    class _WinChannel:
        def __init__(self, handle, *, server_side):
            self.handle, self.server_side = handle, server_side

        def read(self, count, deadline, cancelled):
            buffer = _c.create_string_buffer(count)
            try:
                n = _overlap(self.handle, "read", buffer, count, deadline, cancelled)
                return buffer.raw[:n]
            except EOFError:
                return b""

        def write(self, data, deadline, cancelled):
            offset = 0
            while offset < len(data):
                part = data[offset:offset + CHUNK]
                buf = _c.create_string_buffer(part)
                n = _overlap(self.handle, "write", buf, len(part), deadline, cancelled)
                if not 0 < n <= len(part):
                    raise EOFError
                offset += n

        def close(self):
            if self.handle is not None:
                handle, self.handle = self.handle, None
                if self.server_side:
                    # Called after EOF, bounded terminal drain or
                    # cancellation. A failed disconnect poisons reuse and
                    # leaves handle ownership with the listener for closure.
                    # If already quarantined, never recycle the instance.
                    if not _native_uncertain.is_set():
                        _disconnect_instance(handle)
                else:
                    _close_owned_handle(handle)

    class _WinListener:
        def __init__(self, endpoint, listeners, max_instances):
            if _native_uncertain.is_set():
                raise IPCError("native_io_unverified")
            self.handles, self.sid = [], _own_sid()
            try:
                for i in range(listeners):
                    self.handles.append(_pipe_create(endpoint, self.sid, i == 0, max_instances))
            except BaseException:
                self.close()
                raise

        def accept(self, index, cancelled):
            handle = self.handles[index]
            while True:
                _remaining(None, cancelled)
                try:
                    _overlap(handle, "connect", None, 0, None, cancelled)
                except EOFError:
                    _disconnect_instance(handle)
                    continue
                try:
                    _pipe_acl(handle, self.sid)
                    _pipe_peer(handle, True, self.sid)
                    return _WinChannel(handle, server_side=True)
                except IPCError:
                    _disconnect_instance(handle)

        def close(self):
            handles, self.handles = self.handles, []
            failed = False
            # Attempt every individually owned handle once, even if one
            # fails. An uncertain handle is not given another use or a
            # blind second close; the process remains quarantined.
            for handle in handles:
                try:
                    _close_owned_handle(handle)
                except IPCError:
                    failed = True
            if failed:
                raise IPCError("native_io_unverified")

    def _win_connect(endpoint, deadline, cancelled):
        if _native_uncertain.is_set():
            raise IPCError("native_io_unverified")
        sid = _own_sid()
        while True:
            _remaining(deadline, cancelled)
            # Local name only. Request exact rights (not FILE_GENERIC_WRITE,
            # whose append bit is also FILE_CREATE_PIPE_INSTANCE). SQOS bounds
            # any server impersonation to identification.
            handle = _create_file(endpoint.name, 0x00120083, 0, None, 3,
                                  _OVERLAPPED_FLAG | 0x00110000, None)
            if handle and handle != _INVALID:
                try:
                    _pipe_acl(handle, sid)
                    _pipe_peer(handle, False, sid)
                    return _WinChannel(handle, server_side=False)
                except BaseException:
                    _close_owned_handle(handle)
                    raise
            if _c.get_last_error() not in (2, 231):  # absent / pipe busy
                raise IPCError("endpoint_denied")
            time.sleep(min(.01, _remaining(deadline, cancelled)))


def new_key():
    """Generate an ephemeral transport secret. Storage/admission is external."""
    return secrets.token_bytes(32)


def _config(endpoint, key, program_digest, version):
    if (type(endpoint) is not Endpoint or type(key) is not bytes or len(key) != 32
            or not _digest(program_digest) or type(version) is not int or not 1 <= version <= 65535):
        raise ValueError("invalid trusted IPC configuration")


def _proof(key, role, version, workspace, digest, challenge, nonce):
    message = b"MemoryStrata-local-ipc-v1\0" + b"\0".join(
        s.encode("ascii") for s in (role, str(version), workspace, digest, challenge, nonce))
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _exact(obj, kind, keys):
    return type(obj) is dict and obj.get("type") == kind and obj.keys() == set(keys) | {"type"}


def _server_auth(frames, endpoint, key, digest, deadline):
    challenge = secrets.token_hex(32)
    frames.write({"type": "challenge", "server_challenge": challenge}, deadline)
    hello = frames.read(deadline)
    if not _exact(hello, "hello", ("protocol_version", "workspace_id", "program_digest", "client_nonce", "proof")):
        raise IPCError("denied")
    v, space, program, nonce, proof = (hello[k] for k in
                                     ("protocol_version", "workspace_id", "program_digest", "client_nonce", "proof"))
    if (type(v) is not int or not 1 <= v <= 65535 or not _identity(space)
            or not all(_digest(x) for x in (program, nonce, proof))):
        raise IPCError("denied")
    wanted = _proof(key, "client", v, space, program, challenge, nonce)
    if not hmac.compare_digest(wanted, proof) or space != endpoint.workspace:
        raise IPCError("denied")
    if v != PROTOCOL_VERSION:
        raise IPCError("protocol_mismatch")
    if program != digest:
        raise IPCError("program_mismatch")
    frames.write({"type": "authenticated", "proof": _proof(
        key, "server", v, space, program, challenge, nonce)}, deadline)


_ERROR_CODES = frozenset(("denied", "protocol_mismatch", "program_mismatch", "bad_frame",
                          "frame_too_large", "timeout", "cancelled", "callback_failed",
                          "response_too_large", "native_io", "native_io_unverified", "closed"))


def _terminal_error(obj):
    if _exact(obj, "error", ("code",)):
        code = obj["code"]
        raise IPCError(code if type(code) is str and code in _ERROR_CODES else "bad_frame")


def _client_auth(frames, endpoint, key, digest, version, deadline):
    reply = frames.read(deadline)
    _terminal_error(reply)
    if not _exact(reply, "challenge", ("server_challenge",)) or not _digest(reply["server_challenge"]):
        raise IPCError("denied")
    challenge, nonce = reply["server_challenge"], secrets.token_hex(32)
    context = (version, endpoint.workspace, digest, challenge, nonce)
    frames.write({"type": "hello", "protocol_version": version, "workspace_id": endpoint.workspace,
                  "program_digest": digest, "client_nonce": nonce,
                  "proof": _proof(key, "client", *context)}, deadline)
    reply = frames.read(deadline)
    _terminal_error(reply)
    if (not _exact(reply, "authenticated", ("proof",)) or not _digest(reply["proof"])
            or not hmac.compare_digest(reply["proof"], _proof(key, "server", *context))):
        raise IPCError("denied")


@dataclass(frozen=True)
class RequestContext:
    """Trusted callback context, never derived from the request body.

    The event and absolute monotonic deadline permit cooperative cancellation.
    This is not a role, task identity, authorization or commit receipt.
    """
    connection_id: str
    deadline: float
    cancelled: threading.Event = field(repr=False)

    def check(self):
        _remaining(self.deadline, self.cancelled.is_set)


def _end_error(frames, code, timeout=.25):
    # Best effort fatal diagnosis while time permits. Keep the pipe connected
    # after writing until the peer closes or a bounded drain expires.
    if code not in _ERROR_CODES:
        code = "closed"
    deadline = time.monotonic() + timeout
    try:
        frames.write({"type": "error", "code": code}, deadline)
        consumed = 0
        while consumed < CHUNK:
            data = frames.channel.read(CHUNK - consumed, deadline, frames.cancelled)
            if not data:
                break
            consumed += len(data)
    except (IPCError, OSError, EOFError):
        pass


class LocalConnection:
    """One paired local stream. Failure after sending never triggers replay."""
    def __init__(self, channel, cancelled, frames, timeout):
        self._channel, self._cancelled, self._frames = channel, cancelled, frames
        self._timeout, self._lock = timeout, threading.Lock()
        self._failed = False

    def __enter__(self):
        return self

    def __exit__(self, kind, *_args):
        if not self.close() and kind is None:
            raise IPCError("shutdown_unverified")

    def _close_locked(self):
        self._cancelled.set()
        if self._channel is not None:
            channel, self._channel = self._channel, None
            try:
                channel.close()
            except Exception:
                self._failed = True  # unknown cleanup is not retried or called verified
        return not self._failed and _native_shutdown_verified()

    def close(self, timeout=3):
        self._cancelled.set()
        if not self._lock.acquire(timeout=_seconds(timeout)):
            return False  # active I/O sees cancellation; never free its buffers here
        try:
            return self._close_locked()
        finally:
            self._lock.release()

    def request(self, body, *, timeout=None):
        if type(body) is not dict:
            raise IPCError("bad_frame")
        deadline = time.monotonic() + (self._timeout if timeout is None else _seconds(timeout))
        if not self._lock.acquire(timeout=max(0, deadline-time.monotonic())):
            raise IPCError("timeout")
        try:
            if self._channel is None or self._cancelled.is_set():
                raise IPCError("closed")
            try:
                # If any part of a business frame may have reached the server,
                # no automatic re-open, replay, or classification as unexecuted.
                self._frames.write({"type": "request", "body": body}, deadline)
                response = self._frames.read(deadline)
                _terminal_error(response)
                if not _exact(response, "response", ("body",)) or type(response["body"]) is not dict:
                    raise IPCError("bad_frame")
                _remaining(deadline, self._cancelled.is_set)
                return response["body"]
            except (IPCError, OSError, EOFError) as exc:
                if not self._close_locked():
                    raise IPCError("shutdown_unverified") from None
                if isinstance(exc, IPCError):
                    raise
                raise IPCError("closed") from None
        finally:
            if self._cancelled.is_set():
                self._close_locked()
            self._lock.release()


def connect(endpoint, key, program_digest, *, timeout=5, protocol_version=PROTOCOL_VERSION):
    """Open the peer-checked native stream and verify mutual hello once."""
    _config(endpoint, key, program_digest, protocol_version)
    timeout = _seconds(timeout)
    deadline = time.monotonic() + timeout
    cancelled = threading.Event()
    channel = None
    try:
        native = _win_connect if os.name == "nt" else _unix_connect
        channel = native(endpoint, deadline, cancelled.is_set)
        frames = _Frames(channel, cancelled.is_set)
        _client_auth(frames, endpoint, key, program_digest, protocol_version, deadline)
        return LocalConnection(channel, cancelled, frames, timeout)
    except (IPCError, OSError, EOFError) as exc:
        if channel is not None:
            channel.close()
        if isinstance(exc, IPCError):
            raise
        raise IPCError("endpoint_denied") from None


def request_once(endpoint, key, program_digest, body, *, timeout=5):
    with connect(endpoint, key, program_digest, timeout=timeout) as stream:
        return stream.request(body, timeout=timeout)


class LocalServer:
    """Fixed worker/listener count, no unbounded application request queue.

    Handlers are trusted, cooperative, short-time callbacks. This transport
    cannot compensate, roll back or terminate an entered callback. Real
    memory/Broker integration must separately validate each action.
    """
    def __init__(self, endpoint, key, program_digest, handler, *, listeners=DEFAULT_LISTENERS,
                 max_instances=MAX_INSTANCES, frame_timeout=5, idle_timeout=None, idle_ready=None):
        _config(endpoint, key, program_digest, PROTOCOL_VERSION)
        if (not callable(handler) or type(listeners) is not int or type(max_instances) is not int
                or not 1 <= listeners <= max_instances <= MAX_INSTANCES
                or idle_ready is not None and not callable(idle_ready)):
            raise ValueError("invalid bounded listener configuration")
        self.endpoint, self._key, self._digest, self._handler = endpoint, key, program_digest, handler
        self._count, self._max = listeners, max_instances
        self._timeout = _seconds(frame_timeout)
        self._idle = None if idle_timeout is None else _seconds(idle_timeout)
        self._idle_ready = idle_ready
        self._guard = threading.Lock()
        self._stop, self._closed = threading.Event(), threading.Event()
        self._idle_done = threading.Event()
        if self._idle is None:
            self._idle_done.set()
        self._connections = {}
        self._last = time.monotonic()
        self._threads = []
        self._listener = None
        self._remaining_workers = 0
        self._started = False
        self._failed = False

    @property
    def stopped(self):
        """Verified transport shutdown, not merely worker/monitor exit."""
        return (self._closed.is_set() and self._idle_done.is_set()
                and not self._failed and _native_shutdown_verified())

    @property
    def active_connections(self):
        with self._guard:
            return len(self._connections)

    def start(self):
        with self._guard:
            if self._started or self._stop.is_set():
                raise IPCError("closed")
            try:
                self._listener = (_WinListener(self.endpoint, self._count, self._max)
                                  if os.name == "nt" else _UnixListener(self.endpoint, self._max))
            except OSError:
                raise IPCError("endpoint_denied") from None
            self._started = True
            self._last = time.monotonic()
            self._remaining_workers = 0
            try:
                for i in range(self._count):
                    t = threading.Thread(target=self._worker, args=(i,), daemon=True)
                    t.start()
                    self._remaining_workers += 1
                    self._threads.append(t)
                if self._idle is not None:
                    threading.Thread(target=self._idle_monitor, daemon=True).start()
            except BaseException:
                self._failed = True
                self._stop.set()
                self._idle_done.set()
                if self._remaining_workers == 0:
                    try:
                        self._listener.close()
                    except Exception:
                        pass  # failure recorded before publishing completion
                    finally:
                        self._closed.set()
                raise IPCError("native_io") from None
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self, kind, *_args):
        if not self.close() and kind is None:
            raise IPCError("shutdown_unverified")

    def _signal_locked(self):
        self._stop.set()
        for cancel in self._connections.values():
            cancel.set()

    def revoke(self, connection_id):
        """Trusted host stops a specific transport connection, not a Broker grant."""
        with self._guard:
            event = self._connections.get(connection_id)
            if not event:
                return False
            event.set()
            return True

    def _wait_closed(self, deadline):
        return (self._closed.wait(max(0, deadline-time.monotonic()))
                and self._idle_done.wait(max(0, deadline-time.monotonic())))

    def close(self, timeout=3):
        deadline = time.monotonic() + _seconds(timeout)
        with self._guard:
            self._signal_locked()
            if not self._started:
                self._closed.set()
                self._idle_done.set()
        return self._wait_closed(deadline) and self.stopped

    def wait(self, timeout=5):
        """Observe verified closure without requesting cancellation."""
        return self._wait_closed(time.monotonic()+_seconds(timeout)) and self.stopped

    def _idle_monitor(self):
        try:
            self._idle_loop()
        finally:
            self._idle_done.set()

    def _idle_loop(self):
        while not self._stop.wait(POLL):
            with self._guard:
                if self._connections or time.monotonic() - self._last < self._idle:
                    continue
                stamp = self._last
            # A trusted host may additionally check its queue. No process-wide
            # engine idle/empty claim is inferred by the transport.
            if self._idle_ready is not None:
                try:
                    if self._idle_ready() is not True:
                        continue
                except Exception:
                    continue
            with self._guard:
                if not self._connections and self._last == stamp:
                    self._signal_locked()
                    return

    def _worker(self, index):
        try:
            while not self._stop.is_set():
                try:
                    if os.name == "nt":
                        channel = self._listener.accept(index, self._stop.is_set)
                    else:
                        channel = self._listener.accept(self._stop.is_set)
                except IPCError as exc:
                    if exc.code == "cancelled":
                        break
                    raise
                ident, cancelled = secrets.token_hex(24), threading.Event()
                try:
                    with self._guard:
                        if self._stop.is_set():
                            continue
                        self._connections[ident] = cancelled
                        self._last = time.monotonic()
                    self._serve_channel(channel, ident, cancelled)
                finally:
                    try:
                        channel.close()
                    finally:
                        with self._guard:
                            self._connections.pop(ident, None)
                            self._last = time.monotonic()
        except Exception:
            with self._guard:
                # Expected transport cancellation was handled above; any
                # unexpected worker or cleanup failure remains a failure even
                # when the stop request arrived first.
                self._failed = True
                self._signal_locked()
        finally:
            with self._guard:
                self._remaining_workers -= 1
                if self._remaining_workers == 0:
                    try:
                        self._listener.close()
                    except Exception:
                        self._failed = True
                    finally:
                        self._closed.set()

    def _serve_channel(self, channel, ident, cancelled):
        frames = _Frames(channel, cancelled.is_set)
        try:
            _server_auth(frames, self.endpoint, self._key, self._digest, time.monotonic() + self._timeout)
            while True:
                deadline = time.monotonic() + self._timeout
                request = frames.read(deadline)
                if not _exact(request, "request", ("body",)) or type(request["body"]) is not dict:
                    raise IPCError("bad_frame")
                context = RequestContext(ident, deadline, cancelled)
                with self._guard:
                    # Admission to a callback is linearized before close/revoke.
                    context.check()
                    if self._stop.is_set():
                        raise IPCError("cancelled")
                try:
                    answer = self._handler(request["body"], context)
                except IPCError:
                    raise IPCError("callback_failed") from None
                except Exception:
                    raise IPCError("callback_failed") from None
                context.check()  # no response from an expired/revoked callback
                if type(answer) is not dict:
                    raise IPCError("callback_failed")
                try:
                    frames.write({"type": "response", "body": answer}, deadline)
                except IPCError as exc:
                    if exc.code == "frame_too_large":
                        raise IPCError("response_too_large") from None
                    raise
        except EOFError:
            pass
        except IPCError as exc:
            if exc.code == "native_io_unverified":
                raise
            _end_error(frames, exc.code)
        except OSError:
            # Closed peer, not an opportunity to re-enter a handler or retry.
            pass
