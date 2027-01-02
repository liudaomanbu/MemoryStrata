"""Harness-neutral lifecycle records and an owned-stream compaction guard.

A record's shape never proves its source. The owner binds a verified, live
stream to a local guard. Public callbacks, MCP data and tool output cannot
be used as that stream, even when their fields look like host events.
"""
from dataclasses import dataclass
from enum import Enum
from threading import Lock, RLock
from weakref import WeakSet

from .wire import Invalid, require
from .security import DENIED, highest, protected, rank
from .workspace import Workspace

EVENT_BUDGET = 4096


class Kind(str, Enum):
    STARTUP = "startup"
    INPUT = "input"
    TURN_END = "turn_end"
    COMPACTION_REMINDER = "compaction_reminder"
    COMPACTION_START = "compaction_start"
    COMPACTION_END = "compaction_end"


@dataclass(frozen=True)
class LifecycleEvent:
    kind: Kind
    context_id: str | None = None
    turn_id: str | None = None
    operation_id: str | None = None
    terminal: str | None = None
    prompt: str | None = None


def valid_id(value):
    return type(value) is str and 0 < len(value) <= 512


def _lock_owned(lock):
    if lock is None:
        return False
    owned = getattr(lock, "_is_owned", None)
    if not callable(owned):
        # Conservative boundary: if current-thread ownership of a reentrant
        # lock cannot be proven false, never assume it is unheld.
        return True
    try:
        return bool(owned())
    except Exception:
        return True


class TrustedLifecycle:
    """One verified ordered event stream, one bound workspace and scope.

    `source` is a process-local identity kept by the adapter that owns and
    verifies the stream. It is not a bearer value to serialize or infer
    from the event, and does not attest an unverified OS callback.
    """

    def __init__(self, workspace, scope, context_id, *, source):
        require(valid_id(context_id) and source is not None, "trusted context binding required")
        self.scope, self.context_id = scope, context_id
        self.workspace = workspace
        self._source = source
        self._lock = RLock()
        self._events = set()
        self._pending = {}
        self._ended = {}
        self._fault = False
        self.rebind(workspace)

    def rebind(self, workspace):
        """Only after independent authorization by the verified host."""
        with self._lock:
            old = self.workspace
            require(not self._fault and not self._pending and type(workspace) is Workspace
                    and workspace.root == old.root and workspace.identity == old.identity
                    and workspace.scope_active(self.scope), "need a fresh authorized host binding")
            self.workspace = workspace

    def safe_to_dispatch(self):
        with self._lock:
            return not self._fault and not self._pending and self.workspace.scope_active(self.scope)

    def _reserve(self, key):
        if len(self._events) >= EVENT_BUDGET:
            self._fault = True
            require(False, "event capacity reached; bind a fresh native context")
        self._events.add(key)

    def _end_turn(self, turn, terminal):
        if not valid_id(turn) or terminal not in ("completed", "failed", "interrupted"):
            self._fault = True
            return
        if turn in self._ended:
            if self._ended[turn] != terminal:
                self._fault = True
            return
        # Keep completed turn IDs too: an out-of-order first compaction start
        # for an already ended turn must not rotate a newer authorization.
        if len(self._ended) >= EVENT_BUDGET:
            self._fault = True
            return
        self._ended[turn] = terminal
        for key in [k for k in self._pending if k[0] == turn]:
            if terminal == "completed" and not self._pending[key]:
                self._fault = True
            del self._pending[key]

    def observe(self, event, *, source):
        """Return true only when an accepted start retired the bound epoch."""
        if (source is not self._source or type(event) is not LifecycleEvent
                or event.context_id != self.context_id or type(event.kind) is not Kind):
            return False
        with self._lock:
            if self._fault:
                return False
            if event.kind is Kind.TURN_END:
                self._end_turn(event.turn_id, event.terminal)
                return False
            if event.kind not in (Kind.COMPACTION_START, Kind.COMPACTION_END):
                return False

            turn, identity = event.turn_id, event.operation_id
            if not (valid_id(turn) and valid_id(identity)):
                self._fault = True
                require(False, "native compaction identity required")
            key = (turn, identity)
            if event.kind is Kind.COMPACTION_END:
                if key in self._pending:
                    self._pending[key] = True
                elif key not in self._events:
                    # An orphan end has no verified starting generation.
                    self._fault = True
                return False
            if key in self._events:
                return False
            if turn in self._ended:
                self._fault = True
                return False
            self._reserve(key)
            self._pending[key] = False
            try:
                # Hold the authorization instance bound at acceptance; do not
                # reload to make a delayed event apply to a different epoch.
                return self.workspace.rotate_context(self.scope)
            except Exception:
                self._fault = True
                raise


class _SessionEpoch:
    """Ordered compaction pairing for a single logical conversation.

    The caller owns the source and retirement of its actual Broker session.
    Unlike the legacy scope rotation, a completed pair is never itself a
    live session. Keep the bounded replay history across rebinds.
    """

    def __init__(self):
        self.generation = 1
        self.awaiting_rebind = False
        self.failed = False
        self._operations = set()
        self._op_ids = set()
        self._pending = {}
        self._ended = {}

    @property
    def ready_to_rebind(self):
        return self.awaiting_rebind and not self._pending and not self.failed

    def rebound(self):
        require(self.ready_to_rebind, "completed owned compaction required")
        self.generation += 1
        self.awaiting_rebind = False

    def _fail(self):
        self.failed = True
        return False

    def observe(self, event):
        """Return true only on the first start retiring a live generation."""
        if self.failed:
            return False
        if event.kind is Kind.TURN_END:
            turn, terminal = event.turn_id, event.terminal
            if not valid_id(turn) or terminal not in ("completed", "failed", "interrupted"):
                return self._fail()
            if turn in self._ended:
                return self._fail() if self._ended[turn] != terminal else False
            if len(self._ended) >= EVENT_BUDGET:
                return self._fail()
            if self.awaiting_rebind and (not self._pending or terminal != "completed" or
                                         any(key[0] != turn or not done
                                             for key, done in self._pending.items())):
                return self._fail()
            self._ended[turn] = terminal
            self._pending.clear()
            return False
        if event.kind not in (Kind.COMPACTION_START, Kind.COMPACTION_END):
            return False
        turn, operation = event.turn_id, event.operation_id
        if not (valid_id(turn) and valid_id(operation)):
            return self._fail()
        key = (turn, operation)
        if event.kind is Kind.COMPACTION_END:
            if key in self._pending:
                self._pending[key] = True
            elif key not in self._operations:
                return self._fail()
            return False
        if key in self._operations:
            return False
        # A second operation in this same, not yet settled turn may be
        # legitimate. It cannot retire a new authorization a second time.
        if (turn in self._ended or operation in self._op_ids
                or len(self._operations) >= EVENT_BUDGET
                or (self.awaiting_rebind and
                    (not self._pending or any(k[0] != turn for k in self._pending)
                     or not all(self._pending.values())))):
            return self._fail()
        self._operations.add(key)
        self._op_ids.add(operation)
        self._pending[key] = False
        first = not self.awaiting_rebind
        self.awaiting_rebind = True
        return first


class _SessionCompactionRegistry:
    """Private binding table for one trusted vault runtime.

    Host-owned Clients only. A registry lives for the runtime's logical
    contexts, including failed/retired contexts; never reconstruct it from
    a reconnect, a model, or a transcript. It issues no permissions.
    """

    def __init__(self, workspace):
        require(type(workspace) is Workspace and workspace.active(), "live workspace required")
        self._root, self._identity = workspace.root, workspace.identity
        self._lock = RLock()
        self._brokers_lock = Lock()
        self._brokers = WeakSet()
        self._remember_broker(workspace.broker)
        self._contexts = {}
        self._ids = set()
        self._sources = set()
        self._sessions = set()

    def _remember_broker(self, broker):
        if broker is not None:
            with self._brokers_lock:
                self._brokers.add(broker)

    def _probe_client_broker(self, client):
        from .client import Client
        if type(client) is not Client:
            return None
        gate, w = client.gate, client.w
        if (type(w) is Workspace and w.root == self._root
                and w.identity == self._identity and gate is w.broker):
            self._remember_broker(gate)
        return gate.lock if gate is not None else None

    def _any_broker_lock_owned(self):
        with self._brokers_lock:
            brokers = list(self._brokers)
        return any(_lock_owned(b.lock) for b in brokers)

    def _check_client(self, client):
        from .client import Client
        from .access import Session
        require(type(client) is Client and type(client.w) is Workspace
                and client.w.root == self._root and client.w.identity == self._identity
                and client.gate is client.w.broker and type(client.session) is Session,
                "independently authorized local client required")
        self._remember_broker(client.gate)

    def _claim(self, client):
        # Hold the registry and the Client's own Broker locks. The trusted
        # receiver must supply an independently issued, as-yet-undispatched
        # Client and retain exclusive ownership; empty handles alone are not
        # evidence of that provenance.
        g, s = client.gate, client.session
        require(g._live(s, client.scope) and client.w.scope_active(client.scope)
                and s.nonce not in self._sessions and len(self._sessions) < EVENT_BUDGET
                and not (s.pins or s.snapshots or s.mounts or s.direct_reads or client._wire_mounts)
                and not any(entry[0] == s.nonce for entry in g.approvals.values())
                and not any((s.active_scope, s.active_level, s.active_task, s.active_note)),
                "exclusive new authorized connection required")

    def _bind_context(self, client, context_id, *, source, decode):
        self._check_client(client)
        require(type(source) is object and valid_id(context_id) and callable(decode),
                "owned session binding required")
        with self._lock, client.gate.lock:
            key = (client.scope, context_id)
            require(key not in self._contexts and context_id not in self._ids
                    and source not in self._sources and len(self._contexts) < EVENT_BUDGET,
                    "context and receiver must be exclusive")
            self._claim(client)
            guard = _SessionAuthorityGuard(self, client, context_id, source, decode)
            self._contexts[key] = guard
            self._ids.add(context_id)
            self._sources.add(source)
            self._sessions.add(client.session.nonce)
            return guard


class _SessionAuthorityGuard:
    """Exclusive local receiver and business dispatcher for one context.

    Only the trusted receiver holds the source object and the Clients. All
    business dispatch and ordered lifecycle delivery use this guard. It is
    not a wire control; the existing Client and Broker remain the authority.
    """

    def __init__(self, registry, client, context_id, source, decode):
        self._registry, self._client, self._source = registry, client, source
        self._decode = decode
        self.scope, self.context_id = client.scope, context_id
        self._origin = client.w
        self._authority = client.w.owner_authority(self.scope)
        self._lock = RLock()
        self._cleanup_lock = Lock()
        self._retired_sessions = set()
        self._pending_releases = []
        self._epoch = _SessionEpoch()
        self._sequence = 0
        self._taint_floor = highest("public", client.session.taint)

    def _live_scope(self):
        return self._origin.scope_active(self.scope)

    def _remember_taint(self):
        # Called under the actual Broker lock. Accept no claimed level from
        # a record, user, model or previous summary.
        s = self._client.session
        self._taint_floor = highest(self._taint_floor, s.taint)
        s.taint = self._taint_floor
        return self._taint_floor

    def _enqueue_thread_release(self, origin, gate, session):
        nonce = session.nonce
        with self._cleanup_lock:
            if nonce not in self._retired_sessions:
                self._retired_sessions.add(nonce)
                self._pending_releases.append((origin, gate, session))

    def _flush_retired_threads(self, *, extra_lock=None):
        if not self._pending_releases:
            return
        if (_lock_owned(extra_lock) or _lock_owned(self._lock)
                or _lock_owned(self._registry._lock)
                or _lock_owned(self._origin.broker.lock)
                or _lock_owned(self._client.gate.lock)
                or self._registry._any_broker_lock_owned()):
            return
        with self._cleanup_lock:
            if not self._pending_releases or any(_lock_owned(item[1].lock)
                                                 for item in self._pending_releases):
                return
            ready = list(self._pending_releases)
            self._pending_releases.clear()
        for origin, _gate, session in ready:
            try:
                origin.release_thread(session)
            except Exception:
                # Thread leases are navigation hints only; cleanup failure must
                # never undo authoritative revocation or leak internal paths.
                pass

    def _retire_locked(self):
        # Always attempt Broker revocation under g.lock and fuse this guard on
        # any unexpected exception. Only enqueue best-effort navigation-lease
        # cleanup once g.sessions confirms removal; lease presence or absence
        # never proves Broker authorization or completed revocation.
        c = self._client
        origin, g, s = c.w, c.gate, c.session
        with g.lock:
            try:
                self._remember_taint()
            except Exception:
                self._epoch.failed = True
                raise
            finally:
                try:
                    g.revoke(s)
                except Exception:
                    self._epoch.failed = True
                    raise
                finally:
                    if g.sessions.get(s.nonce) is not s:
                        self._enqueue_thread_release(origin, g, s)

    def _retire(self):
        try:
            with self._lock:
                self._retire_locked()
        finally:
            self._flush_retired_threads()

    def _fail(self):
        try:
            with self._lock:
                self._epoch.failed = True
                self._retire_locked()
        finally:
            self._flush_retired_threads()

    @property
    def session_epoch(self):
        with self._lock:
            return self._epoch.generation

    @property
    def effective_taint(self):
        with self._lock, self._client.gate.lock:
            return highest(self._taint_floor, self._client.session.taint)

    @property
    def failed(self):
        with self._lock:
            return self._epoch.failed

    def safe_to_dispatch(self):
        try:
            with self._lock, self._client.gate.lock:
                if self._epoch.failed:
                    return False
                if not self._live_scope():
                    self._fail()
                    return False
                if self._epoch.awaiting_rebind:
                    return False
                if not self._client.gate._live(self._client.session, self.scope):
                    self._fail()
                    return False
                self._remember_taint()
                return True
        finally:
            self._flush_retired_threads()

    def record_taint(self, *, source):
        """Checkpoint only the actual bound Session's monotonic watermark."""
        require(source is self._source, "owned receiver required")
        try:
            with self._lock, self._client.gate.lock:
                require(self.safe_to_dispatch(), "live context required")
                return self._remember_taint()
        finally:
            self._flush_retired_threads()

    def call(self, request, *, source):
        """Dispatch ordinary Client operations; never expose a Client reference."""
        require(source is self._source, "owned receiver required")
        try:
            with self._lock:
                if not self.safe_to_dispatch():
                    return DENIED.copy()
                # Client.call uses the existing workspace and Broker locks. Do
                # not hold a Broker lock across it (opposite lock order). The
                # private context lock serializes this receiver's own delivery.
                try:
                    result = self._client.call(request)
                finally:
                    with self._client.gate.lock:
                        self._remember_taint()
                return result if self.safe_to_dispatch() else DENIED.copy()
        finally:
            self._flush_retired_threads()

    def stop(self, *, source):
        """The receiver reports a verified source loss/continuity gap."""
        require(source is self._source, "owned receiver required")
        try:
            with self._lock:
                if not self._epoch.failed:
                    self._fail()
        finally:
            self._flush_retired_threads()

    def observe(self, record, *, source, sequence, settled=False):
        """Consume one event on the receiver-owned, verified ordered stream.

        The receiver supplies the contiguous local delivery number and
        independently verified stable terminal status out of band. Neither
        is a native vendor field or an attestation from a notification.
        """
        if source is not self._source:
            return False
        try:
            with self._lock, self._client.gate.lock:
                if self._epoch.failed:
                    return False
                if not self._live_scope() or (not self._epoch.awaiting_rebind
                        and not self._client.gate._live(self._client.session, self.scope)):
                    self._fail()
                    return False
                try:
                    require(type(sequence) is int and sequence == self._sequence + 1
                            and sequence <= (1 << 63) - 1 and type(settled) is bool,
                            "owned delivery continuity required")
                    self._sequence = sequence
                    event = self._decode(record, self.context_id)
                    if event is None:
                        require(not settled, "stable terminal event required")
                        return False
                    require(type(event) is LifecycleEvent and type(event.kind) is Kind
                            and event.context_id == self.context_id, "exclusive context required")
                    require(not settled or event.kind is Kind.TURN_END,
                            "stable terminal event required")
                    if event.kind is Kind.TURN_END and event.terminal == "completed":
                        require(settled, "independently verified stable terminal required")
                    retired = self._epoch.observe(event)
                    if retired or self._epoch.failed:
                        self._retire()
                    return retired
                except Exception:
                    # Decoder exceptions may contain the native record. Never
                    # echo its text or continue on a discontinuous binding.
                    try:
                        self._fail()
                    except Exception:
                        pass
                    raise Invalid("unreadable owned lifecycle event; stop this binding") from None
        finally:
            self._flush_retired_threads()

    def rebind_context(self, client, *, source):
        """Rebind a new independently authorized Client before any dispatch."""
        require(source is self._source, "owned receiver required")
        r = self._registry
        extra_lock = r._probe_client_broker(client)
        try:
            with self._lock:
                if not self._live_scope():
                    self._fail()
                    require(False, "workspace authority changed")
                require(self._epoch.ready_to_rebind, "completed owned compaction required")
                # A failed rebind never transfers authority to the proposed
                # Client. Its own trusted owner remains responsible for closing
                # that connection; do not retire a different context's Session.
                try:
                    self._retire_locked()
                    r._check_client(client)
                    with r._lock, client.gate.lock:
                        require(client.scope == self.scope
                                and client.w.owner_authority(self.scope) == self._authority
                                and self._live_scope(), "unchanged workspace authority required")
                        r._claim(client)
                        s = client.session
                        effective = highest(self._taint_floor, s.taint)
                        require(rank(effective) <= rank(s.profile.limit)
                                and (not protected(effective) or client.gate.admitted),
                                "new connection cannot carry inherited context")
                        # Only a trusted receiver can give us a Client; never
                        # copy old grants, refusals, approvals or other handles.
                        self._epoch.rebound()
                        s.taint = effective
                        self._taint_floor = effective
                        self._client = client
                        r._sessions.add(s.nonce)
                        return effective
                except Exception:
                    try:
                        self._fail()
                    except Exception:
                        pass
                    raise
        finally:
            self._flush_retired_threads(extra_lock=extra_lock)
