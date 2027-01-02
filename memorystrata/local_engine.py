"""Trusted, local scheduling core. Not a transport or an authority.

All business work uses an already bound, original Workspace/Client and its
existing Broker/Journal checks. The in-process objects below are not wire
credentials. The caller transfers ownership of each Client to this pump.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from threading import Event, RLock
from time import monotonic

from .book import exact, name, text
from .client import Client, SCHEMA, _IntakeScheduleUnavailable
from .git_bridge import GitProcessError
from .harness_plugins import CaptureOffer
from .journal import parse, stable
from .security import DENIED, PENDING, rank, screen
from .wire import Invalid, require, sha
from .worker import Worker
from .workspace import Workspace, locked

MAX_SESSIONS = 32
MAX_QUEUE = 32
MAX_CAPTURE_BYTES = 65536
MAX_RESULTS = 128
MAX_REQUEST_BYTES = 65536
# Reuse ordinary Client operations only. Handoff writes carry the existing
# generation/version fence, never retry through a weaker path.
_CALL_ACTIONS = frozenset(("start", "refresh", "read", "check", "recall",
                           "reflect", "tasks", "board", "loop_phase", "skill", "handoff"))


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def stop_reason(*, workspace_paused=False, revoked=False, capture_muted=False,
                work_paused=False, operation):
    """Conservative local scheduling decisions, never a permit to use data.

    The caller still independently performs the original Broker check even if
    there is no runtime stop. A work pause is only a host scheduling signal.
    """
    if workspace_paused:
        return "workspace_paused"
    if revoked:
        return "revoked"
    if capture_muted and operation == "new_capture":
        return "capture_muted"
    if work_paused and operation == "task_work":
        return "work_paused"
    return None


class Binding:
    """Opaque in-process identity, not serializable as an authorization."""
    __slots__ = ()


class Ticket:
    """In-memory queue ticket, not a durable capture receipt or a read pin."""
    __slots__ = ()


@dataclass
class _Bound:
    client: Client
    expires: float
    check: object = None
    worker: Worker | None = None
    attempts: int = 0
    digest_pending: bool = False
    capture_muted: bool = False
    paused_tasks: set = field(default_factory=set)
    track_natural_retirement: bool = False


@dataclass(frozen=True)
class NaturalRetirement:
    """Pure process-local lifecycle evidence; no Client, Session or old grant."""
    authority: tuple
    taint: str
    profile: object = field(repr=False)
    kind: str = "natural_ttl_clean_retired"


@dataclass
class _Queued:
    binding: Binding
    ticket: Ticket
    request: dict
    fingerprint: str
    level: str
    automatic: bool = False
    native_offer: CaptureOffer | None = field(default=None, repr=False)
    native_validate: object = field(default=None, repr=False)
    native_current: object = field(default=None, repr=False)


class LocalEngineCore:
    """Bounded, fail-closed, cooperative single-writer pump.

    An already trusted in-process host supplies the workspace and Clients.
    No on-wire scope, identity, session, program path, model or key is
    accepted. Ordinary reads still use Broker's physical archive validation;
    this class never alters its verified-cache or snapshots.
    """

    def __init__(self, workspace, *, sessions=8, capacity=16, ttl=300):
        require(type(workspace) is Workspace
                and set(workspace.paths) <= {"public", "private"}
                and _integer(sessions, 1, MAX_SESSIONS)
                and _integer(capacity, 1, MAX_QUEUE)
                and _integer(ttl, 1, 3600), "ordinary workspace and bounded runtime required")
        self._workspace = workspace
        self._sessions, self._capacity, self._ttl = sessions, capacity, ttl
        self._lock = RLock()
        self._bindings = OrderedDict()
        self._queue = deque()
        self._results = OrderedDict()
        self._natural_retirements = OrderedDict()
        self._last = monotonic()
        self._paused = False
        self._stopping = False
        # True if a prior scheduled digestion did not establish eligible
        # work drained. Never mistake a revoked/expired processor for drain.
        self._undrained = False
        # Sticky for the life of this pump: unconfirmed retirement is not
        # idle, successful drain or an invitation to rebind the old session.
        self._retirement_unconfirmed = False

    def _touch(self):
        self._last = monotonic()

    def _live(self, bound):
        c = bound.client
        try:
            # A trusted host's optional lifecycle guard may only deny.
            if bound.check is not None and bound.check() is not True:
                return False
            with locked(c.w.lockfile), c.gate.lock:
                return (c.w.active() and c.gate._live(c.session, c.scope)
                        and rank(c.session.taint) <= rank("private"))
        except Exception:
            # A callback/physical failure never establishes authority and may
            # not echo its source, payload, path or exception to a caller.
            return False

    def _retire(self, token):
        bound = self._bindings.pop(token, None)
        if bound is None:
            return
        self._queue = deque(job for job in self._queue if job.binding is not token)
        self._results = OrderedDict((ticket, result) for ticket, result in self._results.items()
                                    if result[0] is not token)
        if bound.digest_pending:
            self._undrained = True
        c = bound.client
        closed = revoked = False
        try:
            c.close()
            closed = True
        except Exception:
            # Failure of thread-lease cleanup cannot prove retirement.
            # Do not expose the exception or its underlying path.
            pass
        finally:
            # The existing Client closes its thread before revoking the
            # original session. Even if the former raises, use the SAME
            # Broker, under its own lock, for explicit revocation. Checking
            # scope liveness alone would not prove registry removal.
            try:
                with c.gate.lock:
                    c.gate.revoke(c.session)
                    revoked = c.gate.sessions.get(c.session.nonce) is not c.session
            except Exception:
                pass
        if not (closed and revoked):
            self._retirement_unconfirmed = True
            self._stopping = True
        self._touch()

    def _retire_all(self):
        # One retirement failure must never skip the remaining bindings.
        self._natural_retirements.clear()
        for token in list(self._bindings):
            self._retire(token)

    def _forget(self, token):
        self._natural_retirements.pop(token, None)
        self._retire(token)
        if self._retirement_unconfirmed:
            self._retire_all()

    def _cleanup_status(self):
        return {"status": "cleanup_unconfirmed"} if self._retirement_unconfirmed else None

    def _natural_snapshot(self, bound):
        """Only before actual natural expiry, never infer a cause from absence."""
        if (not bound.track_natural_retirement or self._paused or self._stopping
                or self._retirement_unconfirmed or bound.paused_tasks):
            return None
        c = bound.client
        try:
            if bound.check is not None and bound.check() is not True:
                return None
            with locked(c.w.lockfile), c.gate.lock:
                # A controlled context carries per-source C/Kc/Ki history.
                # The old scalar natural-retirement proof cannot certify an
                # independently clean replacement; only ordinary TTL remains.
                if c.w.security_enabled:
                    return None
                s = c.session
                if (not c.w.scope_active(c.scope)
                        or parse((c.w.root/"identity").read_bytes()) != {"vault": c.w.identity}
                        or not c.gate._live(s, c.scope)
                        or s.refused or s.granted or s.retired_scopes
                        or s.profile.limit != "private" or s.profile.automatic != "private"
                        or rank(s.taint) > rank("private")
                        or c.gate._access(s, c.scope, "private") is not None):
                    return None
                return NaturalRetirement(c.w.owner_authority(c.scope), s.taint, s.profile)
        except Exception:
            return None

    def _expire(self):
        now = monotonic()
        for token, bound in list(self._bindings.items()):
            if now >= bound.expires:
                mark = self._natural_snapshot(bound)
                self._forget(token)
                if mark is not None and not self._retirement_unconfirmed:
                    # Only the original clean retirement itself can create
                    # this bounded observation. It cannot reissue a token.
                    if len(self._natural_retirements) >= MAX_SESSIONS:
                        self._natural_retirements.popitem(last=False)
                    self._natural_retirements[token] = mark

    def take_natural_retirement(self, token):
        """Consume a prior observed clean expiry once, not a session permit.

        The owning service must independently check its same trusted route
        and still-current owner authority before issuing a new Client.
        """
        with self._lock:
            if self._paused or self._stopping or self._retirement_unconfirmed:
                return None
            return self._natural_retirements.pop(token, None) if type(token) is Binding else None

    def _find(self, token):
        self._expire()
        bound = self._bindings.get(token) if type(token) is Binding else None
        if bound is None:
            return None
        if not self._live(bound):
            self._forget(token)
            return None
        return bound

    def bind(self, client, *, lifecycle_check=None, digest_budget=0, track_natural_retirement=False):
        """Transfer ownership of one verified Client; no reissue or rebinding.

        The optional check receives neither data nor tokens and can only block.
        Digestion is the original local structured Worker, with a fixed maximum
        attempt budget; no provider callback is accepted. An explicit
        ordinary service owner may track actual clean natural expiration;
        this does not extend TTL or issue/transfer any authorization.
        """
        require(type(client) is Client and client.w is self._workspace
                and client.gate is self._workspace.broker
                and (lifecycle_check is None or callable(lifecycle_check))
                and _integer(digest_budget, 0, 100000)
                and type(track_natural_retirement) is bool, "invalid trusted binding")
        with self._lock:
            self._expire()
            require(not self._paused and not self._stopping
                    and len(self._bindings) < self._sessions
                    and all(b.client.session is not client.session for b in self._bindings.values()),
                    "runtime binding unavailable")
            bound = _Bound(client, monotonic()+self._ttl, check=lifecycle_check,
                           attempts=digest_budget, track_natural_retirement=track_natural_retirement)
            require(self._live(bound), "original binding unavailable")
            if digest_budget:
                require(client.session.profile.loopback_port is None,
                        "structured processor only")
                bound.worker = Worker(client)
                bound.digest_pending = True
            token = Binding()
            self._bindings[token] = bound
            self._touch()
            return token

    def release(self, token):
        """Close the original session; report only unconfirmed cleanup, or None."""
        with self._lock:
            if type(token) is Binding:
                self._forget(token)
            return self._cleanup_status()

    def hold_workspace(self):
        """Restrict this runtime only, not a replacement for owner pause.

        No resume/regrant is inferred. Accepted, uncommitted tickets are
        discarded; a missing result never proves a capture was published.
        """
        with self._lock:
            self._paused = True
            self._retire_all()
            return self._cleanup_status()

    def mute_capture(self, token, muted):
        require(type(muted) is bool, "invalid local mute")
        with self._lock:
            b = self._find(token)
            require(b is not None, "binding unavailable")
            b.capture_muted = muted
            if muted:
                # Only not-yet-published automatic drafts are discarded.
                # Existing explicitly selected manual work and receipts stay.
                retained = deque()
                for item in self._queue:
                    if item.binding is token and item.automatic:
                        self._remember_result(item, {"status": "discarded", "reason": "capture_muted"})
                    else:
                        retained.append(item)
                self._queue = retained
            self._touch()

    def pause_task(self, token, task, paused):
        """Trusted host's volatile construction pause, never a task transition."""
        require(name(task) and type(paused) is bool, "invalid local task pause")
        with self._lock:
            b = self._find(token)
            require(b is not None, "binding unavailable")
            if paused:
                require(len(b.paused_tasks) < 128 or task in b.paused_tasks,
                        "too many local pause markers")
                b.paused_tasks.add(task)
            else:
                b.paused_tasks.discard(task)
            self._touch()

    def wake_digest(self, token):
        """A trusted host may request another bounded authority rescan.

        A notification is never the source of truth or a new attempt budget.
        """
        with self._lock:
            b = self._find(token)
            if (b is None or self._paused or self._stopping
                    or b.worker is None or not b.attempts):
                return False
            b.digest_pending = True
            self._touch()
            return True

    def task_dispatch_status(self, token, task):
        """A scheduling hint only; no new task write or authorization."""
        require(name(task), "invalid task")
        with self._lock:
            b = self._find(token)
            reason = stop_reason(workspace_paused=self._paused, revoked=b is None,
                                 work_paused=b is not None and task in b.paused_tasks,
                                 operation="task_work")
            return {"status": "denied", "reason": reason} if reason else {"status": "not_blocked_locally"}

    def call(self, token, request):
        """Serialize ordinary reads and generation-bound handoff; no cached answer.

        A read carrying a processing budget is rejected here: the explicit
        bounded worker pump is the only background-processing entry in this
        core. Existing Client interfaces are unchanged.
        """
        try:
            require(type(request) is dict and type(request.get("action")) is str
                    and request["action"] in _CALL_ACTIONS, "unsupported operation")
            op = request["action"]
            exact({k: v for k, v in request.items() if k != "action"}, *SCHEMA[op][:2])
            require(not (op == "read" and "budget" in request)
                    and not (op == "board" and request.keys() & {"task", "note", "clear_focus"})
                    and not (op == "handoff" and request.get("content") is not None
                             and (request.get("expected_generation") is None
                                  or "previous" not in request)),
                    "use the original authorized operation")
            raw = stable(request)
            require(len(raw) <= MAX_REQUEST_BYTES, "request too large")
            clean = parse(raw)
            require(rank(screen(clean)) <= rank("private"), "ordinary request required")
        except (Invalid, TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
            return DENIED.copy()
        with self._lock:
            b = self._find(token)
            if b is None or self._paused or self._stopping:
                return DENIED.copy()
            if op == "handoff" and clean.get("content") is not None and clean["task"] in b.paused_tasks:
                return {"status": "denied", "reason": "work_paused"}
            self._touch()
            # Original Client performs all authorization, currentness,
            # taint, physical data integrity and pin semantics.
            result = b.client.call(clean)
            # A semantic query can run an explicitly admitted local encoder.
            # Never deliver recall after the original runtime binding expires
            # or is otherwise lost while the query is being evaluated.
            if op == "recall" and (self._find(token) is not b or self._paused or self._stopping):
                return DENIED.copy()
            return result

    def configure_semantic(self, token, encoder=None):
        """Trusted host opt-in for the original live binding; no wire action."""
        with self._lock:
            bound = self._find(token)
            if bound is None or self._paused or self._stopping:
                return False
            return bound.client.configure_semantic(encoder)

    def build_semantic(self, token, day):
        """Explicit trusted maintenance, never part of ordinary reads/ticks."""
        with self._lock:
            bound = self._find(token)
            if bound is None or self._paused or self._stopping:
                return False
            built = bound.client.build_semantic(day)
            return bool(built and self._find(token) is bound and not self._paused and not self._stopping)

    def session_active(self, token):
        """Check the original binding, without returning a session credential."""
        with self._lock:
            return self._find(token) is not None and not self._paused and not self._stopping

    def navigation(self, token, day, *, budget):
        """Render with the owned ordinary Client and original authority checks."""
        from .layer1_cache import render_layer1
        with self._lock:
            bound = self._find(token)
            if bound is None or self._paused or self._stopping:
                return DENIED.copy()
            self._touch()
            return render_layer1(bound.client, day, budget=budget)

    def persona_mount_metadata(self, token):
        """Resolve only an owned, current ordinary binding, never cabin text.

        The existing persona classification precheck is authoritative. Hold
        the original Core -> Workspace -> Broker order and take the persona
        lock only inside the bounded resolver; no new Session or permit.
        """
        from .layer1_cache import _ordinary
        from .persona import resolve_persona

        with self._lock:
            bound = self._find(token)
            if bound is None or self._paused or self._stopping:
                return None
            c = bound.client
            try:
                with locked(c.w.lockfile), c.gate.lock:
                    if _ordinary(c) != "private" or monotonic() >= bound.expires:
                        return None
                    try:
                        resolution = resolve_persona(c.w.root, scope=c.scope, max_allowed_level="private")
                    except (Invalid, OSError, TypeError, KeyError, ValueError, AttributeError,
                            UnicodeError, RecursionError, OverflowError):
                        resolution = None
                    # An ordinary persona lookup is not a lease renewal. Do
                    # not release its result after expiry or scope change.
                    if _ordinary(c) != "private" or monotonic() >= bound.expires:
                        return None
            except (Invalid, OSError, TypeError, KeyError, ValueError, AttributeError,
                    UnicodeError, RecursionError, OverflowError):
                return None

            # The resolver may know cabin identity, content and lineage. Only
            # this fixed, body-free metadata schema leaves the center.
            unknown = {"status": "unverified", "mounted": False}
            if type(resolution) is not dict:
                return unknown
            status, mounted, mode = (resolution.get(k) for k in ("status", "mounted", "mode"))
            if (status not in ("ready", "unmounted", "tampered", "dormant",
                               "handover_required", "permission_required")
                    or type(mounted) is not bool or mounted != (status == "ready")
                    or mode not in ("off", "scoped", "global")):
                return unknown
            result = {"status": status, "mounted": mounted, "mode": mode}
            if status == "permission_required":
                level = resolution.get("required_level")
                if level not in ("sensitive", "restricted"):
                    return unknown
                result["required_level"] = level
            return result

    def runtime_state(self):
        """Current scheduling metadata, never queued originals."""
        with self._lock:
            self._expire()
            return {"active_sessions": len(self._bindings), "queue_depth": len(self._queue),
                    "digest_pending": self._undrained or any(b.digest_pending for b in self._bindings.values()),
                    "cleanup_unconfirmed": self._retirement_unconfirmed,
                    "workspace_paused": self._paused,
                    "stopping": self._stopping,
                    "work_paused": any(b.paused_tasks for b in self._bindings.values())}

    def _capture_level(self, bound, request, *, native_offer=None, native_validate=None, native_current=None):
        c = bound.client
        if c.w.security_enabled:
            # The exact host-owned offer and verifier are in-process only;
            # neither is part of Client.SCHEMA, nor serialized in the queue.
            require(type(native_offer) is CaptureOffer and callable(native_validate)
                    and callable(native_current)
                    and request["id"] == native_offer.capture_id
                    and request["text"] == native_offer.original
                    and request.get("edition") == c.session.profile.edition,
                    "controlled native offer required")
            try:
                validated = native_validate()
                current = native_current()
            except Exception:
                raise Invalid("native offer unavailable") from None
            require(validated is True and current is True, "native offer unavailable")
            # Full adapter validation above runs before Workspace lock. A
            # owns the final Workspace→Gate checks using only the pure,
            # lockless current verifier, not the adapter lock or _find.
            level = c._native_capture_level(native_offer, current=native_current,
                                             context=request.get("context"))
            require(level == "private", "intake unavailable")
            return level
        require(native_offer is None and native_validate is None and native_current is None,
                "ordinary capture required")
        # Existing capture validation/routing only. This is an advisory
        # pre-check under the original lock; actual publication goes through
        # Client.call, which repeats all authority checks.
        with locked(c.w.lockfile), c.gate.lock:
            level, _, data = c.gate._capture_fields(
                c.session, c.scope, request["id"], request["text"],
                edition=request.get("edition", c.session.profile.edition),
                context=request.get("context"))
            require(level in c.w.paths and rank(level) <= rank("private")
                    and not c.gate._access(c.session, c.scope, level)
                    and rank(screen(data)) <= rank(level), "intake unavailable")
            return level

    def submit_capture(self, token, external_id, content, *, edition=None, context=None, automatic=False,
                       native_offer=None, native_validate=None, native_current=None):
        """Queue an explicitly selected original from the trusted caller.

        The ticket is process-local, NOT publication. Reject before buffering
        any bytes when source/shape/screen/capacity fail. No exception text,
        original, fingerprint, secret or task state is returned. Provenance
        of ordinary automatic host-origin input is not established by this
        module. Controlled input carries its exact host-owned offer and
        verifier in-process only, rechecked again before actual publication.
        """
        request = {"action": "capture", "id": external_id, "text": content}
        try:
            require(type(automatic) is bool and name(external_id) and text(content)
                    and len(content) <= MAX_CAPTURE_BYTES, "invalid capture")
            if edition is not None:
                require(name(edition), "invalid edition")
                request["edition"] = edition
            if context is not None:
                require(name(context), "invalid context")
                request["context"] = context
            require(len(content.encode("utf-8")) <= MAX_CAPTURE_BYTES,
                    "capture byte budget")
            require(rank(screen(request)) <= rank("private"), "ordinary capture required")
            raw = stable(request)
            require(len(raw) <= MAX_REQUEST_BYTES, "capture byte budget")
        except (Invalid, TypeError, ValueError, UnicodeError, OverflowError, RecursionError):
            return None, DENIED.copy()
        with self._lock:
            b = self._find(token)
            reason = stop_reason(workspace_paused=self._paused, revoked=b is None,
                                 capture_muted=b is not None and b.capture_muted,
                                 operation="new_capture")
            if reason or self._stopping:
                return None, {"status": "denied", "reason": reason or "stopping"}
            try:
                # Omitted edition and the same explicit default are one
                # logical operation, as in the original Client.
                request.setdefault("edition", b.client.session.profile.edition)
                require(rank(screen(request)) <= rank("private"), "ordinary capture required")
                raw = stable(request)
                require(len(raw) <= MAX_REQUEST_BYTES, "capture byte budget")
                require(native_offer is None or automatic, "native input must be automatic")
                level = self._capture_level(b, request, native_offer=native_offer,
                                            native_validate=native_validate, native_current=native_current)
            except (Invalid, OSError, TypeError, ValueError):
                return None, DENIED.copy()
            fingerprint = sha(raw)
            for item in self._queue:
                if (item.binding is token and item.request["id"] == external_id
                        and item.request.get("edition", b.client.session.profile.edition)
                        == request.get("edition", b.client.session.profile.edition)):
                    if (item.fingerprint == fingerprint and item.automatic is automatic
                            and (item.native_offer is None) == (native_offer is None)):
                        if item.native_offer is not None:
                            try:
                                require(self._capture_level(b, item.request, native_offer=item.native_offer,
                                                            native_validate=item.native_validate,
                                                            native_current=item.native_current) == item.level,
                                        "intake generation changed")
                            except (Invalid, OSError, TypeError, ValueError):
                                return None, DENIED.copy()
                        return item.ticket, {"status": "queued"}
                    return None, DENIED.copy()
            if len(self._queue) >= self._capacity:
                return None, {"status": "pending", "reason": "queue_full"}
            ticket = Ticket()
            self._queue.append(_Queued(token, ticket, parse(raw), fingerprint, level, automatic,
                                       native_offer, native_validate, native_current))
            self._touch()
            return ticket, {"status": "queued"}

    @staticmethod
    def _level_live(bound, level):
        c = bound.client
        try:
            with locked(c.w.lockfile), c.gate.lock:
                return c.w.active() and not c.gate._access(c.session, c.scope, level)
        except (Invalid, OSError, TypeError, ValueError):
            return False

    def result(self, token, ticket):
        """Poll only a live binding's approved receipt; no replay or new pin."""
        with self._lock:
            if self._paused or self._stopping:
                return DENIED.copy()
            b = self._find(token)
            if b is None or self._paused or self._stopping or type(ticket) is not Ticket:
                return DENIED.copy()
            for item in self._queue:
                if item.ticket is ticket and item.binding is token:
                    if self._level_live(b, item.level):
                        return {"status": "queued"}
                    self._queue.remove(item)
                    return DENIED.copy()
            got = self._results.get(ticket)
            if got is None or got[0] is not token:
                return DENIED.copy()
            if not self._level_live(b, got[1]):
                del self._results[ticket]
                return DENIED.copy()
            return dict(got[2])

    def _remember_result(self, job, result):
        if len(self._results) >= MAX_RESULTS:
            self._results.popitem(last=False)
        self._results[job.ticket] = (job.binding, job.level, result)

    def tick(self):
        """Perform at most one serial capture or one structured worker attempt.

        No automatic repeat of a failed/uncertain capture. A client retry
        must explicitly reuse the original input/operation ID; the original
        authority alone decides idempotence. Digestion always rescans it.
        """
        with self._lock:
            self._expire()
            if self._retirement_unconfirmed:
                return self._cleanup_status()
            if self._paused or self._stopping:
                return {"status": "paused"}
            if self._queue:
                job = self._queue.popleft()
                b = self._find(job.binding)
                if self._retirement_unconfirmed:
                    return self._cleanup_status()
                if b is None:
                    return {"status": "discarded"}
                if job.automatic and b.capture_muted:
                    self._remember_result(job, {"status": "discarded", "reason": "capture_muted"})
                    self._touch()
                    return {"status": "discarded"}
                try:
                    # Refuse if the initial classification is already
                    # changed; the subsequent existing Client authority
                    # call does its own final checks under its own lock.
                    require(self._capture_level(b, job.request, native_offer=job.native_offer,
                                                native_validate=job.native_validate,
                                                native_current=job.native_current) == job.level,
                            "intake generation changed")
                    if job.native_offer is None:
                        result = b.client.call(job.request)
                    else:
                        # Only the original owner FIFO writes. A rechecks
                        # the same live offer under its actual authority lock
                        # and records the real admission frontier and bytes.
                        # No independently proved native human input is
                        # available here: local_bound is not an owner receipt.
                        result = b.client._commit_native_capture(
                            job.native_offer, current=job.native_current,
                            context=job.request.get("context"), owner_evidence=None)
                    # Retain only a real authority capture receipt. Treat
                    # all non-receipts conservatively without raw metadata.
                    if ((result.get("status") == "received"
                         or (job.native_offer is not None and result.get("status") == "already_recorded"))
                            and name(result.get("receipt"))
                            and result["receipt"].startswith("r-")):
                        safe = {"status": result["status"], "receipt": result["receipt"]}
                        # A protected admission never adds an old processor
                        # intent, including on authoritative idempotent reply.
                        if job.native_offer is None and b.worker is not None:
                            b.digest_pending = True
                    elif result.get("status") == "unavailable":
                        safe = {"status": "unavailable"}
                    else:
                        safe = DENIED.copy() if result.get("status") == "denied" else PENDING.copy()
                except GitProcessError:
                    # This queue item was already removed; never repeat a
                    # possibly published write or fabricate a receipt.
                    safe = {"status": "unavailable"}
                except (Invalid, OSError, TypeError, ValueError, AttributeError):
                    safe = PENDING.copy()
                if job.native_offer is not None and self._retirement_unconfirmed:
                    # An outside-lock verifier may have discovered failure
                    # to retire another expired binding. Preserve the pump
                    # stop signal rather than report a normal dispatch.
                    return self._cleanup_status()
                self._remember_result(job, safe)
                self._touch()
                return {"status": "capture_dispatched", "outcome": safe["status"]}

            # Round-robin over owned, explicitly enabled processors so one
            # bounded retry stream does not starve another binding.
            for token in list(self._bindings):
                b = self._find(token)
                if self._retirement_unconfirmed:
                    return self._cleanup_status()
                if b is None or b.worker is None or not b.digest_pending or not b.attempts:
                    continue
                self._bindings.move_to_end(token)
                try:
                    counts = b.worker.step(limit=1, checks=0)
                except _IntakeScheduleUnavailable:
                    # The sole slot never reached its processor. Preserve
                    # the fixed authorization budget and keep pending; run()
                    # waits its ordinary interval before the next tick.
                    self._touch()
                    return {"status": "digest_pending"}
                except (Invalid, OSError, TypeError, ValueError, AttributeError):
                    b.attempts -= 1
                    self._touch()
                    return {"status": "digest_pending"}
                if not counts:
                    b.digest_pending = False
                    self._touch()
                    return {"status": "digest_drained"}
                b.attempts -= 1
                self._touch()
                return {"status": "digest_dispatched"}
            if self._undrained or any(b.digest_pending for b in self._bindings.values()):
                return {"status": "digest_pending"}
            return {"status": "idle"}

    def idle_ready(self, idle_seconds):
        """Read-only scheduling predicate, not a verified transport shutdown."""
        require(_integer(idle_seconds, 1, 3600), "invalid idle time")
        with self._lock:
            return (not self._bindings and not self._queue and not self._undrained
                    and not self._retirement_unconfirmed
                    and not self._paused and not self._stopping
                    and monotonic()-self._last >= idle_seconds)

    def run(self, stop: Event, *, interval=1, idle_seconds=60):
        """Cooperative background pump for a trusted host's own thread.

        No native listener, process launch or real host discovery occurs.
        Stop is a scheduling request, never a guarantee of drained work.
        """
        require(isinstance(stop, Event) and _integer(interval, 1, 60)
                and _integer(idle_seconds, 1, 3600), "invalid local run bounds")
        while not stop.is_set():
            state = self.tick()["status"]
            if state == "cleanup_unconfirmed":
                return {"status": state}
            if self.idle_ready(idle_seconds):
                return {"status": "drained_idle"}
            if state in ("idle", "digest_pending", "paused"):
                if stop.wait(interval):
                    break
        with self._lock:
            return self._cleanup_status() or {"status": "stopped_not_certified_drained"}

    def close(self):
        """Retire all objects; None is never proof of an engine/native exit."""
        with self._lock:
            self._stopping = True
            self._retire_all()
            return self._cleanup_status()
