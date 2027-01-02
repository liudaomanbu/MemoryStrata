"""One trusted local engine for an explicitly configured ordinary private vault.

Transport pairing, registered host routes and Broker authority remain separate.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import errno
import math
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
from secrets import token_hex
import stat
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep

from . import harness_plugins, local_engine, local_ipc
from .book import exact, name
from .client import Client, SCHEMA
from .git_bridge import REF, _git
from .journal import parse, stable
from .layer1_cache import Budget
from .ledger import effective_time
from .local_engine import LocalEngineCore, NaturalRetirement
from .security import DENIED, PENDING, highest, rank, screen
from .wire import Invalid, require, sha
from .worker import NativeDigest
from .workspace import Workspace, atomic, locked, profile_for

FORMAT = "memorystrata.engine"
REGISTRY_FORMAT = "memorystrata.engine-bindings"
MAX_REGISTRY = 128
MAX_CONFIG = 256 * 1024
MAX_COMPACT_PENDING = 16
MAX_RETIRED = 128
REFRESH_REQUIRED = {"status": "session_refresh_required"}
MAX_RPC = 128 * 1024
MAX_DISPATCH = 32
POLL = .05
INSTANCE_START_WAIT = 10
# A single pre-RPC registry lookup may wait as long as the existing owner
# registration controls; this does not extend the dispatch lock lifetime.
REGISTRY_PREFLIGHT_WAIT = 10
HOSTS = harness_plugins.HOOKS
_CODES = frozenset(("offline", "unavailable", "invalid", "busy", "timeout",
                    "program_mismatch", "shutdown_unverified", "cleanup_unconfirmed"))
_HEX = re.compile(r"[0-9a-f]{64}\Z")


class EngineUnavailable(Invalid):
    """Fixed public code, never paths, events, keys or exception text."""

    def __init__(self, code="unavailable"):
        self.code = code if code in _CODES else "unavailable"
        super().__init__(self.code)


def _deadline(seconds):
    require(type(seconds) in (int, float) and math.isfinite(seconds)
            and 0 < seconds <= 600, "invalid engine timeout")
    return monotonic() + seconds


def _left(deadline):
    left = deadline - monotonic()
    if left <= 0:
        raise EngineUnavailable("timeout")
    return left


def _ordinary(info, directory=False):
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    require(mode(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) &
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            and (directory or info.st_nlink == 1), "ordinary engine path required")
    if os.name != "nt":
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600),
                "private engine path required")


def _read(path, maximum=MAX_CONFIG):
    info = path.lstat()
    _ordinary(info)
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "engine file changed")
        raw = stream.read(maximum+1)
    require(len(raw) <= maximum, "engine file too large")
    return parse(raw)


def _private_home(home):
    # A selected owner vault. Check its policy metadata before constructing
    # a Workspace/Broker; protected partition bodies are not opened.
    root = Path(home).resolve(strict=True)
    _ordinary(root.lstat(), directory=True)
    state = parse((root/"current.json").read_bytes())
    cfg = state["config"]
    require(cfg["levels"] == ["private"] and all(v == "private" for v in cfg["scopes"].values()),
            "single ordinary private vault required")
    directory = root/"runtime"
    _ordinary(directory.lstat(), directory=True)
    identity = parse((root/"identity").read_bytes())
    require(type(identity) is dict and set(identity) == {"vault"} and name(identity["vault"]),
            "invalid vault identity")
    endpoint = local_ipc.Endpoint("engine-"+sha(stable([identity["vault"]]))[:40], directory)
    return root, directory, identity["vault"], endpoint


@contextmanager
def _lock(path, deadline, *, try_only=False):
    """Independent, bounded stable engine lock; never broker.lock."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    acquired = False
    try:
        info = os.fstat(fd)
        _ordinary(info)
        require(os.path.samestat(info, path.lstat()), "engine lock changed")
        if not info.st_size:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"1")
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if try_only:
                    break
                sleep(min(POLL, _left(deadline)))
        yield acquired
    finally:
        try:
            if acquired:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _write(path, value):
    # All writers hold the corresponding stable metadata lock. Validate an
    # existing entry rather than replacing an unmanaged path.
    if path.exists() or path.is_symlink():
        _read(path)
    atomic(path, value)


def _empty_registry():
    return {"format": REGISTRY_FORMAT, "bindings": {}, "mute_all": False, "muted_scopes": [],
            "compact_pending": {}, "digests": {}}


def _registry(directory):
    try:
        value = _read(directory/"engine-bindings.json")
    except FileNotFoundError:
        return _empty_registry()
    exact(value, "format bindings mute_all muted_scopes compact_pending digests")
    require(value["format"] == REGISTRY_FORMAT and type(value["bindings"]) is dict
            and len(value["bindings"]) <= MAX_REGISTRY and type(value["mute_all"]) is bool
            and type(value["muted_scopes"]) is list
            and len(value["muted_scopes"]) <= MAX_REGISTRY
            and all(name(s) for s in value["muted_scopes"])
            and len(set(value["muted_scopes"])) == len(value["muted_scopes"]), "invalid engine registry")
    for key, rec in value["bindings"].items():
        require(harness_plugins._identity(key), "invalid binding")
        exact(rec, "host scope read_enabled auto_capture generation")
        require(rec["host"] in HOSTS and name(rec["scope"]) and type(rec["generation"]) is str and re.fullmatch(r"[0-9a-f]{32}", rec["generation"])
                and type(rec["read_enabled"]) is bool and type(rec["auto_capture"]) is bool,
                "invalid binding")
    plans = value["digests"]
    require(type(plans) is dict and plans.keys() <= value["bindings"].keys(), "invalid digest grants")
    for key, plan in plans.items():
        exact(plan, "epoch authority remaining todo cursor")
        require(type(plan["epoch"]) is str and re.fullmatch("[0-9a-f]{32}", plan["epoch"])
                and type(plan["authority"]) is str and _HEX.fullmatch(plan["authority"]) and type(plan["remaining"]) is int
                and 0 <= plan["remaining"] <= 64 and (plan["cursor"] is None or type(plan["cursor"]) is str
                and re.fullmatch("r-[0-9a-f]{52}", plan["cursor"])) and type(plan["todo"]) is dict
                and len(plan["todo"]) <= 64 and all(re.fullmatch("r-[0-9a-f]{52}", r)
                    and type(meta) is list and len(meta) == 3 and all(type(x) is str and _HEX.fullmatch(x)
                    for x in meta[:2]) and (meta[2] is None or type(meta[2]) is str
                    and re.fullmatch("[0-9a-f]{32}", meta[2]))
                    for r, meta in plan["todo"].items()), "invalid digest grant")
    require(sum(len(p["todo"]) for p in plans.values()) <= 256, "invalid digest grants")
    pending = value["compact_pending"]
    require(type(pending) is dict and pending.keys() <= value["bindings"].keys()
            and all(ids is None or (type(ids) is list and len(ids) <= MAX_COMPACT_PENDING
                                    and all(type(i) is str and _HEX.fullmatch(i) for i in ids)
                                    and len(set(ids)) == len(ids))
                    for ids in pending.values()), "invalid compaction markers")
    require(screen(value) == "public", "ordinary engine registry required")
    return value


def register_binding(home, *, binding_id, host, scope, read_enabled=True, auto_capture=False):
    """Trusted installation/control after explicit owner binding selection."""
    require(harness_plugins._identity(binding_id) and host in HOSTS and name(scope)
            and type(read_enabled) is bool and type(auto_capture) is bool
            and screen([binding_id, host, scope]) == "public", "invalid binding")
    root, directory, _, _ = _private_home(home)
    workspace = Workspace(root)
    profile = profile_for(workspace.config, "local")
    require(scope in workspace.config["scopes"] and scope in profile.scopes
            and profile.limit == "private" and profile.automatic == "private"
            and not profile.raw_access and profile.loopback_port is None
            and (not auto_capture or profile.collect), "ordinary binding unavailable")
    with _lock(directory/"engine-registry.lock", _deadline(10)):
        registry = _registry(directory)
        rec = {"host": host, "scope": scope, "read_enabled": read_enabled, "auto_capture": auto_capture}
        prior = registry["bindings"].get(binding_id)
        if prior is not None and {k: v for k, v in prior.items() if k != "generation"} == rec:
            return {"status": "ready"}
        require(prior is not None or len(registry["bindings"]) < MAX_REGISTRY, "binding capacity")
        registry["digests"].pop(binding_id, None)
        registry["bindings"][binding_id] = {**rec, "generation": token_hex(16)}
        _write(directory/"engine-bindings.json", registry)
    return {"status": "ready"}


def unregister_binding(home, binding_id):
    """Retire one explicit registration, not any source originals."""
    require(harness_plugins._identity(binding_id), "invalid binding")
    _, directory, _, _ = _private_home(home)
    with _lock(directory/"engine-registry.lock", _deadline(10)):
        registry = _registry(directory)
        if binding_id in registry["bindings"]:
            del registry["bindings"][binding_id]
            registry["digests"].pop(binding_id, None)
            registry["compact_pending"].pop(binding_id, None)
            _write(directory/"engine-bindings.json", registry)
    return {"status": "ready"}


def configure_native_digest(home, binding_id, attempts):
    """Local explicit control only, never exposed to the native or model RPC."""
    require(type(attempts) is int and 0 <= attempts <= 64, "invalid attempt budget")
    root, directory, _, _ = _private_home(home)
    w = Workspace(root)
    with _lock(directory/"engine-registry.lock", _deadline(10)):
        state = _registry(directory)
        rec = state["bindings"].get(binding_id)
        require(rec and rec["auto_capture"], "not a capture binding")
        if attempts:
            require(not state["mute_all"] and rec["scope"] not in state["muted_scopes"]
                    and w.scope_active(rec["scope"]), "inactive scope")
            client = Client(w, rec["scope"], "digest")
            try:
                NativeDigest(client)  # exact profile/endpoint, no model call
                authority = sha(stable(list(w.owner_authority(rec["scope"]))))
            finally:
                client.close()
            prior = state["digests"].get(binding_id)
            # Explicitly issued replacement budget, not a silent refill on wake.
            todo = prior["todo"] if prior and prior["authority"] == authority else {}
            state["digests"][binding_id] = {"epoch": token_hex(16), "authority": authority,
                                             "remaining": attempts, "todo": todo,
                                             "cursor": prior["cursor"] if todo else None}
        else:
            state["digests"].pop(binding_id, None)
        _write(directory/"engine-bindings.json", state)
    return {"status": "ready"}


def binding_registered(home, binding_id, *, host=None, scope=None):
    """Check the installed route, distinguishing absence from unavailable evidence."""
    try:
        _, directory, _, _ = _private_home(home)
        # One bounded wait before any business RPC. Dispatch will still
        # refresh the actual registration under this same authority.
        with _lock(directory/"engine-registry.lock", _deadline(REGISTRY_PREFLIGHT_WAIT)):
            rec = _registry(directory)["bindings"].get(binding_id)
            return rec is not None and (host is None or rec["host"] == host) and (
                scope is None or scope == rec["scope"])
    except EngineUnavailable:
        # EngineUnavailable subclasses Invalid: preserve its fixed code.
        raise
    except (Invalid, OSError, KeyError, TypeError):
        # A failed lookup cannot establish that the binding is absent.
        raise EngineUnavailable() from None


@dataclass
class _Session:
    binding_id: str
    native_id: str
    record: dict
    client: Client = field(repr=False)
    token: object = field(repr=False)


@dataclass(frozen=True)
class _Retired:
    record: dict = field(repr=False)
    natural: NaturalRetirement | None = field(repr=False)


class EngineRuntime:
    """One Workspace and one owner dispatcher; no listener thread calls here.

    Registry lock -> core -> workspace -> gate. The owner loop holds the
    registry lock across business dispatch and tick; a registration change
    linearizes with actual admission/publication, not a stale earlier read.
    """

    def __init__(self, home, *, program_digest):
        root, self.runtime, self.identity, self.endpoint = _private_home(home)
        require(type(program_digest) is str and _HEX.fullmatch(program_digest), "invalid engine program")
        self.program_digest = program_digest
        self.workspace = Workspace(root)
        self.core = LocalEngineCore(self.workspace, ttl=300)
        self._digest_attempt = None
        self._digest_sync_error = {}
        self._sessions = {}
        self._retired = {}
        self._retired_overflow = False
        self._state = _empty_registry()
        self._task_pauses = set()
        self._paused = self.shutdown_requested = self._last_revoked = False

    def _muted(self, rec):
        return self._state["mute_all"] or rec["scope"] in self._state["muted_scopes"]

    def _remember_retired(self, pair, owned, proof=None):
        # No Client/token/raw state is kept here. Unknown retirement is
        # explicitly different from a clean natural-TTL observation.
        if pair not in self._retired and len(self._retired) >= MAX_RETIRED:
            self._retired_overflow = True
            return
        if (self._paused or self.shutdown_requested
                or any(scope == owned.record["scope"] for scope, _ in self._task_pauses)):
            proof = None
        self._retired[pair] = _Retired(dict(owned.record), proof)

    def _refresh(self):
        prior = self._state
        self._state = _registry(self.runtime)
        self._digest_sync_error = {k: e for k, e in self._digest_sync_error.items()
                                   if self._state["digests"].get(k, {}).get("epoch") == e}
        self._last_revoked = False
        for pair, retired in list(self._retired.items()):
            key, native_id = pair
            if (self._state["bindings"].get(key) != retired.record
                    or self._awaiting_revalidation(key, native_id)
                    or self._paused or self.shutdown_requested
                    or any(scope == retired.record["scope"] for scope, _ in self._task_pauses)):
                self._retired[pair] = _Retired(retired.record, None)
        for key, owned in list(self._sessions.items()):
            if (self._state["bindings"].get(owned.binding_id) != owned.record
                    or self._awaiting_revalidation(owned.binding_id, owned.native_id)):
                self.core.release(owned.token)
                del self._sessions[key]
                self._remember_retired(key, owned)
                self._last_revoked = True
            elif not self.core.session_active(owned.token):
                proof = self.core.take_natural_retirement(owned.token)
                del self._sessions[key]
                self._remember_retired(key, owned, proof)
                self._last_revoked |= proof is None
            elif self._muted(owned.record) != (prior["mute_all"] or
                    owned.record["scope"] in prior["muted_scopes"]):
                self.core.mute_capture(owned.token, self._muted(owned.record))

    def _select(self, body):
        key = body.get("binding")
        require(type(key) is str and key in self._state["bindings"], "binding unavailable")
        rec = self._state["bindings"][key]
        require(("host" not in body or body["host"] == rec["host"])
                and ("scope" not in body or body["scope"] == rec["scope"]), "binding unavailable")
        return key, rec

    def _compact_key(self, native_id):
        # Identity only; no original text, disclosable fact, pin or permission.
        return sha(stable(["compact", native_id]))

    def _awaiting_revalidation(self, key, native_id):
        markers = self._state["compact_pending"].get(key, [])
        return markers is None or self._compact_key(native_id) in markers

    def _retire_compact(self, key, rec, native_id):
        # Record retirement even when the previous process idled out. Changing
        # ordinary read/capture settings does not renew a compressed session.
        markers = self._state["compact_pending"].get(key, [])
        marker = self._compact_key(native_id)
        owned = self._sessions.pop((key, native_id), None)
        try:
            if markers is not None and marker not in markers:
                self._state["compact_pending"][key] = (
                    sorted([*markers, marker]) if len(markers) < MAX_COMPACT_PENDING else None)
                _write(self.runtime/"engine-bindings.json", self._state)
        except Exception:
            self._paused = True
            self.core.hold_workspace()
            self._sessions.clear()
            raise
        finally:
            if owned is not None:
                self.core.release(owned.token)
                self._remember_retired((key, native_id), owned)
        # Capacity retirement may apply to the whole binding. Never leave
        # another previously active session working after that marker.
        self._refresh()
        if self.core.runtime_state()["cleanup_unconfirmed"]:
            return {"status": "cleanup_unconfirmed"}
        if not rec["read_enabled"]:
            return {"status": "ready"}
        # The old Client is gone. No old projection or newly granted authority
        # is used to compose this fixed, non-factual navigation reminder.
        text = "Context was compacted. Verify current memory and authorization independently; no previous verification is carried forward."
        return {"status": "selected", "navigation_only": True, "text": text,
                "lines": 1, "bytes": len(text.encode("utf-8")), "truncated": False}

    def _current_authority(self, scope, proof):
        with locked(self.workspace.lockfile):
            return (self.workspace.scope_active(scope)
                    and parse((self.workspace.root/"identity").read_bytes()) == {"vault": self.workspace.identity}
                    and self.workspace.owner_authority(scope) == proof.authority)

    def _open(self, key, rec, native_id, *, renewal=None):
        require(harness_plugins._opaque(native_id) and self.workspace.active()
                and self.workspace.scope_active(rec["scope"])
                and not self._awaiting_revalidation(key, native_id), "binding unavailable")
        pair = (key, native_id)
        if pair in self._sessions:
            return self._sessions[pair]
        if renewal is None:
            require(pair not in self._retired and not self._retired_overflow, "new native session unavailable")
        else:
            require(not self.workspace.security_enabled, "controlled renewal unavailable")
            require(type(renewal) is NaturalRetirement and renewal.kind == "natural_ttl_clean_retired"
                    and self._current_authority(rec["scope"], renewal), "renewal unavailable")
        registered = dict(rec)
        if self.workspace.security_enabled:
            # Exact existing owner registration, not a model-supplied scope
            # or claimed identity. A issues the current local_bound Client.
            # This verifier runs at the authority commit lock and must not
            # recursively acquire core/workspace/gate or create a session.
            def registration_current():
                return (self._state["bindings"].get(key) == registered
                        and not self._awaiting_revalidation(key, native_id)
                        and not self._paused and not self.shutdown_requested)
            client = Client._from_native_binding(
                self.workspace, rec["scope"], binding_id=key, host=rec["host"],
                generation=rec["generation"], current=registration_current,
                native_session=native_id)
        else:
            client = Client(self.workspace, rec["scope"], "local", harness=rec["host"])
        token = None
        try:
            profile = client.session.profile
            require(profile.limit == "private" and profile.automatic == "private"
                    and (not rec["auto_capture"] or profile.collect)
                    and not profile.raw_access and profile.loopback_port is None, "ordinary binding unavailable")
            if renewal is not None:
                require(profile == renewal.profile and self._current_authority(rec["scope"], renewal),
                        "renewal authority changed")
            # Start at the ordinary partition ceiling. For a proven natural
            # expiry explicitly preserve the old observed taint, never copy
            # a prior grant, pin, receipt, queue, snapshot or approval.
            with client.gate.lock:
                client.session.taint = highest(client.session.taint, "private",
                                                renewal.taint if renewal is not None else "public")
            token = self.core.bind(client, lifecycle_check=lambda: self._state["bindings"].get(key) == rec,
                                   track_natural_retirement=True)
            self.core.mute_capture(token, self._muted(rec))
            for scope, task in self._task_pauses:
                if scope == rec["scope"]:
                    self.core.pause_task(token, task, True)
        except Exception:
            if token is not None:
                self.core.release(token)
            else:
                client.close()
            raise
        owned = _Session(key, native_id, dict(rec), client, token)
        self._sessions[pair] = owned
        return owned

    def _renew_read(self, key, rec, native_id):
        """Only normal current read/navigation/board may consume clean TTL."""
        pair = (key, native_id)
        retired = self._retired.get(pair)
        if (self.workspace.security_enabled or retired is None or type(retired.natural) is not NaturalRetirement
                or retired.record != rec or not rec["read_enabled"]
                or self._paused or self.shutdown_requested
                or self._awaiting_revalidation(key, native_id)
                or self.core.runtime_state()["cleanup_unconfirmed"]
                or any(scope == rec["scope"] for scope, _ in self._task_pauses)):
            return None
        # Consume exactly once before any fresh issue. Failure never makes
        # this observation a reusable authorization or automatic retry.
        self._retired[pair] = _Retired(retired.record, None)
        try:
            owned = self._open(key, rec, native_id, renewal=retired.natural)
        except Exception:
            return None
        del self._retired[pair]
        return owned

    def _native_owner(self, owned, raw, kind, turn, original, day):
        """Admitted installed same-account route; not a general proof factory.

        The fixed installed command has selected an owner registration before
        this serialized, paired local dispatch. All binding fields and
        currentness come from the registration and the actual owned Client.
        No proof, scope, epoch, permission or claimed source from an RPC body
        is ever accepted. A proof and its source identity live only during
        this admission; the existing NativeAdapter checks the complete frame
        and original again before a typed offer may reach the authority.
        """
        rec = owned.record
        binding = harness_plugins.Binding(rec["host"], rec["scope"], owned.binding_id,
                                         owned.native_id, rec["read_enabled"], rec["auto_capture"],
                                         navigation_bytes=8192, navigation_lines=120)
        source = object()
        epoch = int(rec["generation"], 16)

        def current():
            registered = (self._sessions.get((owned.binding_id, owned.native_id)) is owned
                          and self._state["bindings"].get(owned.binding_id) == rec
                          and not self._awaiting_revalidation(owned.binding_id, owned.native_id))
            muted = self._muted(rec)
            if self.workspace.security_enabled:
                # Called from the owner dispatcher under Registry, and from
                # the FIFO under Registry→Core→Workspace→Gate. This is a
                # pure observation; _find/session_active would reacquire
                # the non-reentrant workspace file lock during publication.
                # Core separately checks liveness and A revalidates the
                # actual Session, policy and governance under the write lock.
                bound = self.core._bindings.get(owned.token)
                live = (registered and bound is not None and bound.client is owned.client
                        and local_engine.monotonic() < bound.expires and not self.core._paused
                        and not self.core._stopping and not self.core._retirement_unconfirmed)
                if bound is not None:
                    muted = muted or bound.capture_muted
            else:
                live = registered and self.core.session_active(owned.token)
            return harness_plugins.RuntimeState(epoch, capture_muted=muted,
                                                workspace_paused=self._paused or self.shutdown_requested,
                                                revoked=not live)

        def verify(frame):
            if frame != raw or current().revoked:
                return None
            # Origin is selected by the already admitted host event route,
            # not a source field or model assertion within the frame.
            return harness_plugins.EventProof(sha256(raw).hexdigest(), binding, epoch, kind,
                "user_original" if kind == "input" else "host_event", turn,
                sha256(original.encode("utf-8")).hexdigest() if kind == "input" else None)

        projection = {}

        def navigation(state, event):
            reply = self.core.navigation(owned.token, day, budget=Budget(max_lines=115, max_bytes=7800))
            if reply.get("status") != "selected" or not reply.get("navigation_only"):
                return None
            projection.update(reply)
            return harness_plugins.Navigation(binding, state.epoch, reply["status"], reply["text"])

        adapter = harness_plugins.NativeAdapter(binding, source=source, state=current,
                                                verify=verify, navigation=navigation)
        return adapter, source, projection, current

    def _native(self, body):
        exact(body, "op binding event day", "host scope")
        key, rec = self._select(body)
        event = body["event"]
        require(type(event) is dict and effective_time(body["day"])
                and len(stable(event)) <= harness_plugins.MAX_EVENT
                and rank(screen(event)) <= rank("private"), "invalid native event")
        raw = stable(event)
        kind, turn, original = harness_plugins._parse_event(rec["host"], event)
        native_field = "conversationId" if rec["host"] == "agy" else "session_id"
        native_id = event.get(native_field)
        expected = {"capture": "input", "session_start": "startup", "compact_start": "compact_start"}[body["op"]]
        if kind == "ignored":
            return {"status": "ignored"}
        if kind != expected or not harness_plugins._opaque(native_id):
            return {"status": "manual_required"}
        if self._paused or self.shutdown_requested or not self.workspace.active():
            return DENIED.copy()
        if kind == "compact_start":
            return self._retire_compact(key, rec, native_id)
        if self._awaiting_revalidation(key, native_id):
            # A short native callback does not satisfy #305's independently
            # verified matched completion and newly connected Client.
            return {"status": "manual_required", "reason": "compaction_revalidation_required"}
        if kind == "startup":
            if not rec["read_enabled"] and not rec["auto_capture"]:
                return DENIED.copy()
            pair = (key, native_id)
            owned = self._sessions.get(pair)
            if (self.workspace.security_enabled and rec["host"] in ("codex", "claude-code")
                    and event.get("source") in ("resume", "fork")):
                # A native continuation is not a new clean context. A fresh
                # process/retired/other native window has no proof of all old
                # read and control sources. Only the exact, still-owned live
                # Client retains its complete observation closure; the native
                # callback label or ledger's after chain cannot reconstruct it.
                if owned is None or owned.record != rec or not self.core.session_active(owned.token):
                    return REFRESH_REQUIRED.copy()
            if owned is None:
                if pair in self._retired:
                    owned = self._renew_read(key, rec, native_id)
                    if owned is None:
                        return REFRESH_REQUIRED.copy()
                elif self._retired_overflow:
                    return REFRESH_REQUIRED.copy()
                else:
                    owned = self._open(key, rec, native_id)
            if not rec["read_enabled"]:
                return {"status": "ready"}
            adapter, source, projection, _ = self._native_owner(owned, raw, kind, turn, original, body["day"])
            result = adapter.startup(raw, source=source)
            # NativeAdapter already validates the complete provenance, actual
            # projection, bounds and currentness. The CLI formats the returned
            # projection for the installed host's fixed schema, not a pin.
            if result.get("status") is not None:
                return result
            if not projection:
                return {"status": "unverified"}
            persona = self.core.persona_mount_metadata(owned.token)
            if persona is None:
                return {"status": "unverified"}
            return {**projection, "persona": persona}
        if not rec["auto_capture"]:
            return {"status": "manual_required"}
        if not harness_plugins._opaque(turn):
            return {"status": "manual_required", "reason": "missing_native_turn_id"}
        if type(original) is not str or not original.strip() or len(original.encode("utf-8")) > harness_plugins.MAX_ORIGINAL:
            return {"status": "manual_required"}
        if self._muted(rec):
            return {"status": "denied", "reason": "capture_muted"}
        # An original write never renews a retired/missing Client. A
        # genuine startup or ordinary read on a proved clean TTL is needed.
        owned = self._sessions.get((key, native_id))
        if owned is None:
            return REFRESH_REQUIRED.copy()
        if self.workspace.security_enabled and not self.core.session_active(owned.token):
            return REFRESH_REQUIRED.copy()
        adapter, source, _, runtime_current = self._native_owner(owned, raw, kind, turn, original, body["day"])
        offer = adapter.capture(raw, source=source)
        if type(offer) is not harness_plugins.CaptureOffer:
            return offer
        if not adapter.offer_current(offer, source=source):
            return {"status": "manual_required"}
        context = "native-" + sha(stable([key, rec["generation"], native_id]))[:48]
        if self.workspace.security_enabled:
            # A controlled model route is not yet independently bound. Do
            # not create an old Digest prediction from this new admission.
            # The authority itself handles occurrence identity, exact replay
            # and current provenance; the old ordinary raw membership path
            # is unchanged. Keep the live offer and verifier in-process.
            def offer_identity():
                binding = offer.binding
                return (offer.capture_id, offer.epoch, offer.turn, offer.original,
                        binding.target, binding.scope, binding.binding_id, binding.session,
                        binding.auto_capture, binding.read_enabled, binding.levels,
                        binding.navigation_bytes, binding.navigation_lines)

            identity = offer_identity()

            def offer_validated():
                # Complete adapter check only outside Workspace→Gate.
                return (self.core.session_active(owned.token)
                        and adapter.offer_current(offer, source=source))

            def offer_current():
                # Passed to A inside its write transaction. A pure check
                # of the same already-validated immutable offer and live
                # route, no adapter lock, expiry cleanup or new authorization.
                state = runtime_current()
                return (offer_identity() == identity and state.epoch == offer.epoch
                        and not state.revoked and not state.workspace_paused
                        and not state.capture_muted and not state.work_paused)

            ticket, reply = self.core.submit_capture(
                owned.token, offer.capture_id, offer.original, context=context, automatic=True,
                native_offer=offer, native_validate=offer_validated, native_current=offer_current)
        else:
            self._admit_original(owned, offer)
            ticket, reply = self.core.submit_capture(owned.token, offer.capture_id, offer.original,
                                                     context=context, automatic=True)
        if ticket is None:
            return reply
        # Bounded serial publication only. The original authority alone may
        # return received and its receipt; queued is not actual storage.
        for _ in range(self.core.runtime_state()["queue_depth"]):
            current = self.core.result(owned.token, ticket)
            if current.get("status") != "queued":
                return current
            self.core.tick()
        return self.core.result(owned.token, ticket)

    def _admit_original(self, owned, offer):
        key, rec = owned.binding_id, owned.record
        plan = self._state["digests"].get(key)
        if not self._digest_live(key, plan) or not plan["remaining"]:
            return
        # Save only a bounded routing intent BEFORE publication. No received
        # status from this prediction: the worker must find an actual matching
        # committed raw at this exact receipt under its own grant.
        c = owned.client
        with locked(c.w.lockfile), c.gate.lock:
            level, rid, _ = c.gate._capture_fields(c.session, c.scope, offer.capture_id, offer.original,
                                                   edition=c.session.profile.edition)
            if level != "private" or c.gate._access(c.session, c.scope, level):
                return
            books, stamp = c.gate._snapshot()
            if rid in books[level].raw or not c.gate._current(stamp):
                return  # a replay must not re-admit another incarnation's original
        if rid not in plan["todo"] and len(plan["todo"]) < 64 and sum(
                len(p["todo"]) for p in self._state["digests"].values()) < 256:
            # The last slot is the grant in which a transient failure was
            # recorded; such an intent waits for a new explicit grant.
            plan["todo"][rid] = [sha(offer.original.encode()), self._compact_key(owned.native_id), None]
            self._save_digest()

    def _save_digest(self):
        for plan in self._state["digests"].values():
            if not plan["todo"]:
                plan["cursor"] = None
        _write(self.runtime/"engine-bindings.json", self._state)

    def _digest_live(self, key, plan):
        rec = self._state["bindings"].get(key)
        return (plan is not None and rec and rec["auto_capture"] and not self._muted(rec)
                and self._digest_sync_error.get(key) != plan["epoch"]
                and not self._paused and not self.shutdown_requested and self.workspace.scope_active(rec["scope"])
                and sha(stable(list(self.workspace.owner_authority(rec["scope"])))) == plan["authority"])

    @staticmethod
    def _digest_ready(plan):
        if not plan["remaining"]:
            return None
        # Registry JSON canonicalizes object keys. Walk eligible receipt IDs
        # in a ring; an in-memory pop/reinsert would be lost at the next tick.
        cursor = plan["cursor"] or ""
        return min(((rid, meta) for rid, meta in plan["todo"].items() if meta[2] != plan["epoch"]),
                   key=lambda entry: (entry[0] <= cursor, entry[0]), default=None)

    def _digest_current(self, state, key, epoch, rid, meta):
        plan, rec = state["digests"].get(key), state["bindings"].get(key)
        markers = state["compact_pending"].get(key, [])
        return (rec and plan and plan["epoch"] == epoch and plan["todo"].get(rid) == meta
                and markers is not None and meta[1] not in markers and not self._paused
                and not self.shutdown_requested and not state["mute_all"] and rec["scope"] not in state["muted_scopes"]
                and self.workspace.scope_active(rec["scope"])
                and sha(stable(list(self.workspace.owner_authority(rec["scope"])))) == plan["authority"])

    @contextmanager
    def _digest_send_guard(self, key, epoch, rid, meta):
        # Serialize final-byte handoff with registration changes, then drop
        # the guard BEFORE waiting for inference. Never take the core lock.
        with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
            require(self._digest_current(_registry(self.runtime), key, epoch, rid, meta),
                    "digest grant changed")
            yield

    def _digest_tick(self):
        # Only the owner dispatcher may select work, debit or commit. A single
        # bounded background thread returns data, never appends ledger events.
        attempt = self._digest_attempt
        if attempt is not None:
            key, epoch, rid, meta, worker, fingerprint, thread, answer = attempt
            if thread.is_alive():
                return
            self._digest_attempt = None
            try:
                plan = self._state["digests"].get(key)
                if self._digest_current(self._state, key, epoch, rid, meta):
                    committed = worker.commit_native(rid, meta[0], fingerprint, answer[0], epoch)
                    if committed == "recorded":
                        del plan["todo"][rid]
                        self._save_digest()
                    elif committed == "await_regrant":
                        plan["todo"][rid] = [*meta[:2], epoch]
                        self._save_digest()
                    # Unconfirmed publication or a changed snapshot needs a
                    # fresh evaluation, never the old decision. Retain the
                    # same intent; only explicitly granted attempts apply.
            finally:
                worker.client.close()
            return
        for key, plan in self._state["digests"].items():
            ready = self._digest_ready(plan)
            if ready is None or not self._digest_live(key, plan):
                continue
            rid, meta = ready
            epoch = plan["epoch"]
            if not self._digest_current(self._state, key, epoch, rid, meta):
                del plan["todo"][rid]
                self._save_digest()
                return
            client = None
            try:
                client = Client(self.workspace, self._state["bindings"][key]["scope"], "digest")
                worker = NativeDigest(client, send_guard=lambda: self._digest_send_guard(key, epoch, rid, meta))
                prepared = worker.prepare(rid, meta[0])
                if prepared is None:
                    del plan["todo"][rid]  # never captured, settled, or no longer admitted
                    self._save_digest()
                    client.close()
                    return
                if worker.failed_in_grant(rid, prepared, epoch):
                    # The Git event may have survived a stop before updating
                    # the advisory registry; still wait for an explicit grant.
                    plan["todo"][rid] = [*meta[:2], epoch]
                    self._save_digest()
                    client.close()
                    return
                # Persist the scheduling position with the debit BEFORE work:
                # a lost result neither refunds an attempt nor pins the head.
                plan["cursor"] = rid
                plan["remaining"] -= 1  # crash cannot mint another attempt
                self._save_digest()
                answer = []
                def evaluate():
                    try:
                        answer.append(worker.evaluate(rid, prepared))
                    except Exception:
                        answer.append({"outcome": "degraded", "claims": [], "reason": "processor_failed",
                                       "retry": "after authorized processor recovery"})
                thread = Thread(target=evaluate, name="native-digest", daemon=True)
                self._digest_attempt = (key, epoch, rid, meta, worker, prepared[2], thread, answer)
                thread.start()
                return
            except Exception:
                self._digest_attempt = None
                self._digest_sync_error[key] = epoch
                if client is not None:
                    client.close()
                raise

    def _ordinary(self, body):
        exact(body, "op binding session request", "host scope")
        key, rec = self._select(body)
        native_id, op, request = body["session"], body["op"], body["request"]
        require(type(request) is dict and "action" not in request and op in SCHEMA
                and harness_plugins._opaque(native_id), "invalid ordinary request")
        exact(request, *SCHEMA[op][:2])
        if (not rec["read_enabled"] or self._paused or self.shutdown_requested
                or self._awaiting_revalidation(key, native_id)
                or (op == "read" and "budget" in request)
                or (op == "board" and request.keys() & {"task", "note", "clear_focus"})):
            return DENIED.copy()
        owned = self._sessions.get((key, native_id))
        if owned is None:
            # Explicit read-only selection, not a general retry path after
            # denial. Old check/handoff and all writes cannot renew.
            if op not in ("read", "board"):
                return REFRESH_REQUIRED.copy()
            owned = self._renew_read(key, rec, native_id)
            if owned is None:
                return REFRESH_REQUIRED.copy()
        return self.core.call(owned.token, {"action": op, **request})

    def _semantic_owner(self, binding_id, native_id):
        # Registry lock held by the trusted owner dispatcher. No implicit
        # session creation/renewal, and no old opt-in survives retirement.
        self._refresh()
        owned = self._sessions.get((binding_id, native_id))
        if (owned is None or not owned.record["read_enabled"] or self._paused or self.shutdown_requested
                or not self.core.session_active(owned.token)):
            return None
        return owned

    def configure_semantic(self, binding_id, native_id, encoder=None):
        """Explicit trusted in-process opt-in, not an RPC/control action."""
        try:
            with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
                owned = self._semantic_owner(binding_id, native_id)
                return owned is not None and self.core.configure_semantic(owned.token, encoder)
        except (Invalid, OSError, TypeError, KeyError, AttributeError, ValueError):
            return False

    def build_semantic(self, binding_id, native_id, day):
        """Explicit trusted rebuild with the same bound session; no automatic indexing."""
        try:
            with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
                owned = self._semantic_owner(binding_id, native_id)
                return owned is not None and self.core.build_semantic(owned.token, day)
        except (Invalid, OSError, TypeError, KeyError, AttributeError, ValueError):
            return False

    def _control(self, body):
        action = body.get("action")
        if action == "mute_capture":
            exact(body, "op action muted", "scope")
            muted, scope = body["muted"], body.get("scope")
            require(type(muted) is bool and (scope is None or scope in self.workspace.config["scopes"]),
                    "invalid mute")
            if scope is None:
                self._state["mute_all"] = muted
                if not muted:
                    self._state["muted_scopes"] = []
            else:
                values = set(self._state["muted_scopes"])
                (values.add if muted else values.discard)(scope)
                require(len(values) <= MAX_REGISTRY, "too many scopes")
                self._state["muted_scopes"] = sorted(values)
            if muted:
                # Mute invalidates outstanding grants, even if later unmuted.
                # No draft replay; already published originals are untouched.
                for key in list(self._state["digests"]):
                    if scope is None or self._state["bindings"][key]["scope"] == scope:
                        plan = self._state["digests"][key]
                        plan.update(epoch=token_hex(16), todo={}, cursor=None)
            _write(self.runtime/"engine-bindings.json", self._state)
            for owned in self._sessions.values():
                self.core.mute_capture(owned.token, self._muted(owned.record))
            return {"status": "ready"}
        if action == "hold_workspace":
            exact(body, "op action")
            self._paused = True
            for plan in self._state["digests"].values():
                plan.update(epoch=token_hex(16), todo={}, cursor=None)
            self._save_digest()
            reply = self.core.hold_workspace()
            self._sessions.clear()
            self._retired.clear()
            return reply or {"status": "ready"}
        if action == "pause_task":
            exact(body, "op action scope task paused")
            require(body["scope"] in self.workspace.config["scopes"] and name(body["task"])
                    and type(body["paused"]) is bool, "invalid task pause")
            pair = (body["scope"], body["task"])
            if body["paused"]:
                require(pair in self._task_pauses or len(self._task_pauses) < 128, "too many paused tasks")
                self._task_pauses.add(pair)
            else:
                self._task_pauses.discard(pair)
            for owned in self._sessions.values():
                if owned.record["scope"] == body["scope"]:
                    self.core.pause_task(owned.token, body["task"], body["paused"])
            return {"status": "ready"}
        if action == "shutdown":
            exact(body, "op action")
            self.shutdown_requested = True
            return {"status": "stopping"}
        return DENIED.copy()

    def _status(self):
        state = self.core.runtime_state()
        # Only metadata: OID observation is NOT a verified projection.
        oid = None
        try:
            observed = _git(self.workspace.paths["private"], "rev-parse", "--verify", REF).strip().decode("ascii")
            if re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", observed):
                oid = observed
        except Exception:
            pass
        return {"status": "ready", "program_digest": self.program_digest, "vault_scope": "private",
                "published_commit_oid": oid, "active_sessions": state["active_sessions"],
                "queue_depth": state["queue_depth"], "digest_pending": bool(state["digest_pending"] or
                    self._digest_attempt or any(self._digest_ready(p) and self._digest_live(k, p)
                        for k, p in self._state["digests"].items())),
                "capture_muted": self._state["mute_all"] or bool(self._state["muted_scopes"]),
                "workspace_paused": self._paused or not self.workspace.active(), "revoked": self._last_revoked,
                "work_paused": state["work_paused"] or bool(self._task_pauses),
                "cleanup_unconfirmed": state["cleanup_unconfirmed"], "stopping": self.shutdown_requested,
                "native_route_ready": bool(self._state["bindings"])}

    def dispatch(self, body):
        try:
            require(type(body) is dict and len(stable(body)) <= MAX_RPC
                    and rank(screen(body)) <= rank("private"), "invalid engine request")
            with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
                self._refresh()
                op = body.get("op")
                if op == "status":
                    exact(body, "op")
                    return self._status()
                if op == "control":
                    return self._control(body)
                if op in ("session_start", "compact_start", "capture"):
                    return self._native(body)
                if op in ("read", "check", "recall", "handoff", "board"):
                    return self._ordinary(body)
                return DENIED.copy()
        except (Invalid, OSError, TypeError, KeyError, AttributeError, ValueError, OverflowError, RecursionError):
            return DENIED.copy()

    def tick(self):
        with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
            self._refresh()
            reply = self.core.tick()
            try:
                self._digest_tick()
            except (Invalid, OSError, KeyError, TypeError, ValueError):
                return {"status": "pending", "reason": "digest_unavailable"}
            return reply

    def may_stop(self, *, idle_seconds):
        with _lock(self.runtime/"engine-registry.lock", _deadline(5)):
            self._refresh()
            state = self.core.runtime_state()
            if state["cleanup_unconfirmed"]:
                return False
            if self._digest_attempt is not None:
                return False
            if not self.shutdown_requested and any(self._digest_ready(p) and self._digest_live(k, p)
                    for k, p in self._state["digests"].items()):
                return False
            if self.shutdown_requested:
                return state["queue_depth"] == 0 and not state["digest_pending"]
            return self.core.idle_ready(idle_seconds)

    def close(self):
        self.shutdown_requested = True
        if self._digest_attempt is not None:
            self._digest_attempt[4].client.close()
            self._digest_attempt = None
        return self.core.close()


@dataclass
class _Call:
    body: dict = field(repr=False)
    context: object = field(repr=False)
    done: Event = field(default_factory=Event, repr=False)
    answer: dict | None = field(default=None, repr=False)


def _program(program=None):
    archive = getattr(__loader__, "archive", None)
    actual = Path(archive).resolve(strict=True) if archive else Path(__file__).resolve().parents[1]
    target = Path(program).resolve(strict=True) if program is not None else actual
    require(target == actual, "engine must use the actual executing program")
    if target.is_file():
        require(target.suffix == ".pyz", "portable program required")
        digest = sha256(target.read_bytes()).hexdigest()
    else:
        paths = sorted([*(target/"memorystrata").glob("*.py"), *(target/"memorystrata"/"data").glob("*.json")])
        require(paths and all(p.is_file() and not p.is_symlink() for p in paths), "invalid program")
        digest = sha(stable([[p.relative_to(target).as_posix(), sha256(p.read_bytes()).hexdigest()] for p in paths]))
    return target, digest


def _active(directory):
    try:
        record = _read(directory/"engine-active.json")
    except FileNotFoundError:
        return None
    exact(record, "format vault instance program_digest pairing phase")
    require(record["format"] == FORMAT and name(record["vault"]) and name(record["instance"])
            and type(record["program_digest"]) is str and _HEX.fullmatch(record["program_digest"])
            and type(record["pairing"]) is str and _HEX.fullmatch(record["pairing"])
            and record["phase"] in ("active", "cleanup_unconfirmed"), "invalid engine record")
    return record


def _upgrade_record(path):
    record = _read(path)
    exact(record, "format instance program_digest")
    require(record["format"] == FORMAT and name(record["instance"])
            and type(record["program_digest"]) is str and _HEX.fullmatch(record["program_digest"]),
            "invalid engine upgrade record")
    return record


def _request_upgrade(directory, instance, program_digest):
    # The caller holds the launch lock. Only an understood existing
    # one-shot control record may be replaced, never unknown metadata.
    path = directory/"engine-upgrade.json"
    try:
        _upgrade_record(path)
    except FileNotFoundError:
        pass
    atomic(path, {"format": FORMAT, "instance": instance, "program_digest": program_digest})


class EngineClient:
    """Normal paired client. Never automatically replay a business frame."""

    def __init__(self, connection, *, request_timeout=10):
        self._connection = connection
        self._request_timeout = request_timeout

    def request(self, body, *, timeout=None):
        try:
            require(type(body) is dict and len(stable(body)) <= MAX_RPC
                    and rank(screen(body)) <= rank("private"), "invalid request")
            return self._connection.request(body, timeout=self._request_timeout if timeout is None else timeout)
        except Invalid:
            raise EngineUnavailable("invalid") from None
        except local_ipc.IPCError as exc:
            raise EngineUnavailable(exc.code) from None

    def close(self):
        return self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        if not self.close() and kind is None:
            raise EngineUnavailable("shutdown_unverified")
        return False


class EngineServer:
    """One existing native transport, one owner dispatch loop."""

    def __init__(self, home, *, program=None, idle_seconds=60):
        require(type(idle_seconds) is int and 1 <= idle_seconds <= 3600, "invalid idle time")
        self.home, self.directory, self.identity, self.endpoint = _private_home(home)
        self.program, self.digest = _program(program)
        self.idle_seconds = idle_seconds
        self._requests = Queue(maxsize=MAX_DISPATCH)

    def _handle(self, body, context):
        context.check()
        if len(stable(body)) > MAX_RPC or rank(screen(body)) > rank("private"):
            return DENIED.copy()
        item = _Call(body, context)
        try:
            self._requests.put_nowait(item)
        except Full:
            return {"status": "pending", "reason": "dispatch_full"}
        while not item.done.wait(POLL):
            context.check()
        context.check()
        return item.answer if item.answer is not None else PENDING.copy()

    def _upgrade_requested(self, instance):
        try:
            return _upgrade_record(self.directory/"engine-upgrade.json") == {
                "format": FORMAT, "instance": instance, "program_digest": self.digest}
        except (FileNotFoundError, Invalid, OSError):
            return False

    def serve(self):
        # A launcher or status probe may briefly own the same lock. Wait
        # boundedly for the *actual* single-instance lock, rather than
        # treating that ordinary probe window as a failed child startup.
        with _lock(self.directory/"engine-instance.lock", _deadline(INSTANCE_START_WAIT)) as won:
            if not won:
                raise EngineUnavailable("busy")
            prior = _active(self.directory)
            if prior is not None:
                require(prior["vault"] == self.identity and prior["phase"] == "active",
                        "engine cleanup unconfirmed")
                # Actual instance lock is free. Only this stale instance
                # metadata is removed, never a guessed native endpoint.
                (self.directory/"engine-active.json").unlink()
            runtime = EngineRuntime(self.home, program_digest=self.digest)
            key, instance = local_ipc.new_key(), token_hex(16)
            server = local_ipc.LocalServer(self.endpoint, key, self.digest, self._handle, frame_timeout=60)
            record = {"format": FORMAT, "vault": self.identity, "instance": instance,
                      "program_digest": self.digest, "pairing": key.hex(), "phase": "active"}
            published, cleanup, closed = False, False, False
            try:
                server.start()
                _write(self.directory/"engine-active.json", record)
                published = True
                while True:
                    try:
                        item = self._requests.get(timeout=POLL)
                    except Empty:
                        item = None
                    if item is not None:
                        try:
                            item.context.check()  # deadline before business admission
                            item.answer = runtime.dispatch(item.body)
                        except Exception:
                            item.answer = PENDING.copy()
                        finally:
                            item.done.set()
                    if runtime.tick().get("status") == "cleanup_unconfirmed":
                        raise EngineUnavailable("cleanup_unconfirmed")
                    if self._upgrade_requested(instance):
                        runtime.shutdown_requested = True
                    if (self._requests.empty() and server.active_connections == 0
                            and runtime.may_stop(idle_seconds=self.idle_seconds)):
                        break
            finally:
                try:
                    cleanup = runtime.close() is None
                except Exception:
                    cleanup = False
                try:
                    closed = server.close()
                except Exception:
                    closed = False
                if published:
                    current = _active(self.directory)
                    if current is not None and current["instance"] == instance:
                        if closed and cleanup:
                            (self.directory/"engine-active.json").unlink()
                            if self._upgrade_requested(instance):
                                (self.directory/"engine-upgrade.json").unlink()
                        else:
                            _write(self.directory/"engine-active.json", {**record, "phase": "cleanup_unconfirmed"})
            if not (closed and cleanup):
                raise EngineUnavailable("cleanup_unconfirmed")


def _child():
    try:
        EngineServer(sys.argv[1]).serve()
    except Exception:
        return 1
    return 0


def _launch(home, target):
    code = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from memorystrata.engine_service import _child; sys.exit(_child())")
    args = [sys.executable, "-I", "-c", code, str(target), str(home)]
    opts = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
            if os.name == "nt" else {"start_new_session": True})
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, cwd=home, **opts)


def ensure_engine(home, *, program=None, timeout=10, start=True):
    """Locate/start one exact program. Retry handshake only, never a write."""
    require(type(start) is bool, "invalid start")
    try:
        deadline = _deadline(timeout)
        root, directory, identity, endpoint = _private_home(home)
        target, digest = _program(program)
        child, prior_instance = None, None
        if not start and _active(directory) is None:
            raise EngineUnavailable("offline")
        with _lock(directory/"engine-launch.lock", deadline):
            while True:
                left = _left(deadline)
                # Once our one child was launched, no repeated parent
                # instance-lock probes contend with the child's startup.
                # This launcher still holds the separate launch lock.
                free = False
                if child is None:
                    with _lock(directory/"engine-instance.lock", deadline, try_only=True) as free:
                        pass
                active = _active(directory)
                if active is not None:
                    require(active["vault"] == identity, "different vault")
                    if active["phase"] != "active":
                        raise EngineUnavailable("cleanup_unconfirmed")
                if child is not None:
                    if child.poll() is not None:
                        raise EngineUnavailable()
                    # A stale prior record is not evidence of this child's
                    # readiness. Only a newly published instance can reach
                    # the actual native mutual handshake.
                    if active is None or active["instance"] == prior_instance:
                        sleep(min(POLL, _left(deadline)))
                        continue
                if free:
                    if not start:
                        raise EngineUnavailable("offline")
                    prior_instance = active["instance"] if active is not None else None
                    child = _launch(root, target)
                elif active is not None:
                    if active["program_digest"] != digest:
                        if not start:
                            raise EngineUnavailable("program_mismatch")
                        # Old instance owns its graceful drain. No pretending
                        # to execute the old digest, killing a PID or retrying work.
                        _request_upgrade(directory, active["instance"], active["program_digest"])
                    else:
                        try:
                            conn = local_ipc.connect(endpoint, bytes.fromhex(active["pairing"]), digest,
                                                     timeout=min(left, 1))
                            return EngineClient(conn, request_timeout=timeout)
                        except local_ipc.IPCError as exc:
                            if exc.code not in ("timeout", "closed"):
                                raise EngineUnavailable(exc.code) from None
                sleep(min(POLL, _left(deadline)))
    except EngineUnavailable:
        raise
    except (Invalid, OSError, KeyError, TypeError, ValueError, AttributeError):
        raise EngineUnavailable() from None
