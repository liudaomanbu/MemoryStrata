"""Local trusted broker. Expose an allow-listed protocol, never this object.

Session identities and attestations must come from a trusted host. There is
no network listener, file browsing, arbitrary tool or model-controlled grant.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from secrets import token_hex
from threading import RLock
from time import monotonic

from .book import name, names, qualified, text
from .ledger import effective_time
from .git_bridge import GitProcessError, REF, _git, archive_bytes, snapshot_archive
from .journal import Journal, _CommitOutcomeUnknown, read_snapshot, stable
from .wire import DEFAULT_EDITION, Invalid, require, sha

from .security import (DENIED, PENDING, ORDER, CompleteRoute, TierPolicy,
                       highest, protected, rank, screen, utc, route_allowed, validate_admission)

MAX_VERIFIED_TREE_BYTES = 16 * 1024 * 1024
MAX_DIRECT_ENTRIES = 32
MAX_DIRECT_BYTES = 8192


def _trusted_current(check):
    """A trusted read-only currentness callback may fail; failure is refusal."""
    try:
        return callable(check) and check() is True
    except Exception:
        return False


@dataclass(frozen=True)
class Profile:
    actor: str
    model: str
    environment: str
    scopes: tuple
    clearance: str = "private"
    model_limit: str = "private"
    environment_limit: str = "private"
    automatic: str = "private"
    collect: bool = False
    process: bool = False
    raw_access: bool = False
    source: str | None = None
    reader: str | None = None
    edition: str = DEFAULT_EDITION
    loopback_port: int | None = None
    device_id: str | None = None
    harness: str | None = None

    def __post_init__(self):
        require(all(name(x) for x in (self.actor, self.model, self.environment)) and
                type(self.scopes) is tuple and names(list(self.scopes)), "profile identity")
        require(all(type(x) is bool for x in (self.collect, self.process, self.raw_access)), "profile roles")
        require(name(self.edition) and all(v is None or name(v)
                for v in (self.source, self.reader, self.device_id, self.harness)),
                "invalid collection group")
        require(self.loopback_port is None or (type(self.loopback_port) is int and
                1024 <= self.loopback_port <= 65535 and self.model != "unspecified"), "invalid model binding")
        for level in (self.clearance, self.model_limit, self.environment_limit, self.automatic):
            rank(level)

    @property
    def limit(self):
        return min(self.model_limit, self.environment_limit, self.clearance, key=rank)


@dataclass(frozen=True)
class LocalBinding:
    """Declared identity from the trusted local workspace, never model input.

    This is not a portable signature, human credential or a capability by
    itself. The broker must still verify the issued session and live epoch.
    """
    vault: str
    scope: str
    principal_id: str
    device_id: str
    venue: str
    binding_id: str
    binding_epoch: str
    policy_epoch: str
    governance_frontier: str
    tier_id: str
    route: CompleteRoute
    native_host: str | None = None
    native_generation: str | None = None
    native_session: str | None = field(default=None, repr=False)
    owner_turns: bool = False
    registration_current: object = field(default=None, compare=False, repr=False)
    owner_verifier: object = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class _VerifiedNativeOwnerInput:
    """Return contract for an independent, trusted native-human verifier.

    The record alone is not a proof factory. No model, wire argument, role,
    or hash can invoke this verifier. A dispatcher without a genuine native
    human input witness must not supply the verifier at all.
    """
    offer: object = field(repr=False, compare=False)
    binding_epoch: str
    device_id: str
    native_host: str
    native_generation: str
    native_session: str = field(repr=False)
    occurrence_id: str
    original_sha256: str


@dataclass
class Session:
    profile: Profile
    nonce: str = field(default_factory=lambda: token_hex(24))
    taint: str = "public"
    granted: set = field(default_factory=set)
    refused: set = field(default_factory=set)
    pins: dict = field(default_factory=dict)
    snapshots: dict = field(default_factory=dict)
    direct_reads: dict = field(default_factory=dict)
    retired_scopes: set = field(default_factory=set)
    mounts: dict = field(default_factory=dict)  # Trusted host, read-only projection handles.
    active_scope: str | None = None
    active_level: str | None = None
    active_task: str | None = None
    active_note: str | None = None
    started_at: str = field(default_factory=utc)
    updated_at: str = field(default_factory=utc)
    _security_binding: LocalBinding | None = None
    _security_seen: set = field(default_factory=set)

    @property
    def thread_id(self) -> str:
        return "th-" + sha(self.nonce.encode())[:16]


class _SourceProjection:
    """Request-local eligibility over the one authoritative, unfiltered Book.

    This is an index of permitted source IDs, not a second ledger nor a
    truncated replay. In particular, a hidden newer value must not be
    replaced with an older visible value. History may select an accepted
    cutoff, but the policy and governance checks always use the full head.
    """

    def __init__(self, gate, session, scope, books, current=None):
        self.gate, self.session, self.scope = gate, session, scope
        self.books = books
        self.current = books if current is None else current
        self._indices = {}
        self._scope_ids = {}
        self._anchor_ids = {}

    def sources(self, level):
        if level not in self._scope_ids:
            b = self.books[level]
            self._scope_ids[level] = frozenset(
                rid for rid in b.raw if b.events[rid]["scope"] == self.scope)
        return set(self._scope_ids[level])

    def anchor_sources(self, level, anchor):
        b = self.books[level]
        # One index per fixed request/partition, not one full scan per key.
        # The decision is affected by earlier/corrected claims and unresolved
        # originals, including pending originals without declared anchors.
        if level not in self._anchor_ids:
            by_anchor, general = {}, set()
            for key, claims in b.by_key.items():
                if key[0] == self.scope:
                    by_anchor.setdefault(key[1], set()).update(c["receipt"] for c in claims)
            for rid in b.queue:
                if b.events[rid]["scope"] != self.scope:
                    continue
                targets = b.raw[rid]["targets"]
                if not targets:
                    general.add(rid)
                for target in targets:
                    by_anchor.setdefault(target, set()).add(rid)
            self._anchor_ids[level] = by_anchor, general
        by_anchor, general = self._anchor_ids[level]
        roots = set(by_anchor.get(anchor, ())) | general
        # A derived owner-dated source retains its actual original dependency.
        todo = list(roots)
        while todo:
            rid = todo.pop()
            parent = b.raw.get(rid, {}).get("owner_source")
            if parent and parent not in roots:
                roots.add(parent)
                todo.append(parent)
        return roots

    def permits(self, level, receipts, *, payload=""):
        try:
            g, s, scope = self.gate, self.session, self.scope
            roots = set(receipts)
            b, full = self.books[level], self.current[level]
            if g._access(s, scope, level) or any(
                    rid not in b.raw or rid not in full.raw or
                    b.events[rid]["scope"] != scope or full.events[rid] != b.events[rid]
                    for rid in roots):
                return False
            if g._security_policy is None:
                # The ordinary existing product paths keep their original
                # behavior. New security-labelled inputs must not silently
                # fall back to scalar policy if no current policy is loaded.
                return not any("admission" in full.events[r] for r in roots)
            binding = g._security_local_scope(s, scope, assigning=False)
            if level != "private" or next(reversed(full.security_history.governance),
                                            binding.policy_epoch) != binding.governance_frontier:
                return False
            if level not in self._indices:
                self._indices[level] = full.security_history.view(
                    accepted=full.version, governance=full.version)
            index = self._indices[level]
            # Actual source IDs only. The already-seen free reasoning window
            # remains in both secrecy and potential control dependencies.
            window = roots | s._security_seen
            closure = {"C": sorted(window), "K_c": sorted(window), "K_i": sorted(window)}
            return route_allowed(g._security_policy, binding.route,
                                 own_tier=binding.tier_id, payload=payload,
                                 sources=index, source_closure=closure,
                                 live=True, evidence_ok=True, authority_ok=True, sink="sink-0",
                                 protection_by_partition=g._security_protection, assigning=False)
        except (Invalid, KeyError, TypeError, AttributeError, OSError):
            return False

    def for_anchor(self, levels, anchor):
        return {l: self.anchor_sources(l, anchor) for l in levels}

    def allows(self, by_level):
        return all(self.permits(l, roots) for l, roots in by_level.items())

    def remember(self, by_level):
        # Caller has checked the actual latest authority and returned only
        # this selection. Never let a caller-supplied receipt ID mint a grant.
        if not self.allows(by_level):
            return False
        if self.gate._security_policy is not None:
            for roots in by_level.values():
                self.session._security_seen.update(roots)
        return True

    def whole_scope(self, level):
        return self.permits(level, self.sources(level))

    def task_allowed(self, level, task):
        # These existing task events do not yet carry stable logical tier and
        # source metadata. In a controlled configuration do not infer it from
        # a physical partition or title. Ordinary non-security workspaces
        # retain their current behavior and dependency checks.
        if self.gate._security_policy is not None:
            return False
        return all(self.permits(level, self.anchor_sources(level, anchor))
                   for anchor in task["requirements"])



class Broker:
    """One serialized broker per workspace. Acquire a fresh head at each use."""

    def __init__(self, paths, defaults, *, policy, admitted, floors=None, valid=None, destinations=None,
                 scope_valid=None, security_policy=None, security_locker=None,
                 protection_by_partition=None, security_epoch=None, security_valid=None):
        require(type(paths) is dict and paths and paths.keys() <= set(ORDER), "invalid partitions")
        require(name(policy) and type(admitted) is bool, "policy identity")
        self.stores = {k: Journal(p) for k, p in paths.items()}
        locations = [s.path.resolve() for s in self.stores.values()]
        require(len(set(locations)) == len(paths) and all(
            x not in y.parents for x in locations for y in locations), "separate partition roots required")
        self.defaults = dict(defaults)
        require(all(name(s) and level in paths for s, level in self.defaults.items()), "scope map")
        self.floors = dict(floors or {})
        require(all(k in ORDER and type(v) is int and v >= 0 for k, v in self.floors.items()),
                "invalid recovery floors")
        self.destinations = dict(destinations or {})
        require(all(text(k) and v in ORDER for k, v in self.destinations.items()), "destination map")
        self.policy = policy
        self.admitted = admitted
        self.valid = valid or (lambda: True)
        self.scope_valid = scope_valid
        self.lock = RLock()
        self.sessions = {}
        self.approvals = {}
        self.audit = {}
        self._verified = {}
        require(security_policy is None or type(security_policy) is TierPolicy,
                "invalid controlled local policy")
        self._security_policy = security_policy
        self._security_epoch = security_epoch
        self._security_valid = security_valid
        self._security_locker = security_locker
        self._security_protection = dict(protection_by_partition or {})

    def issue(self, profile, *, local_binding=None):
        require(isinstance(profile, Profile), "trusted profile required")
        with self.lock:
            if local_binding is not None:
                require(type(local_binding) is LocalBinding
                        and type(self._security_policy) is TierPolicy
                        and self._security_locker is not None and self._security_valid is not None
                        and local_binding.policy_epoch == self._security_epoch
                        and profile.scopes == (local_binding.scope,)
                        and local_binding.device_id == profile.device_id
                        and self._security_valid(local_binding, local_binding.scope)
                        and local_binding.venue == "local-bound"
                        and type(local_binding.route) is CompleteRoute,
                        "unverified controlled local binding")
            session = Session(profile, _security_binding=local_binding)
            self.sessions[session.nonce] = session
            return session

    def revoke(self, session):
        with self.lock:
            self.sessions.pop(session.nonce, None)
            self._verified.clear()
            session.pins.clear()
            session.snapshots.clear()
            session.mounts.clear()
            session.direct_reads.clear()
            session._security_seen.clear()
            self.approvals = {k: v for k, v in self.approvals.items() if v[0] != session.nonce}

    def authorize(self, session, scope, level, *, allow):
        with self.lock:
            require(self._live(session, scope) and level in self.stores and type(allow) is bool,
                    "invalid authorization")
            self._verified.clear()
            key = (scope, level)
            if allow:
                require(rank(level) <= rank(session.profile.limit) and
                        (not protected(level) or self.admitted), "model or environment not admitted")
                session.granted.add(key)
                session.refused.discard(key)
            else:
                session.refused.add(key)
                session.granted.discard(key)
            session.pins.clear()
            session.snapshots.clear()
            session.mounts.clear()
            session.direct_reads.clear()

    def _live(self, s, scope):
        if (type(s) is not Session or self.sessions.get(s.nonce) is not s or scope not in s.profile.scopes
                or scope not in self.defaults or scope in s.retired_scopes):
            return False
        current = self.scope_valid(scope) if self.scope_valid is not None else self.valid()
        if not current:
            if self.scope_valid is None:
                self._verified.clear()
                for issued in self.sessions.values():
                    issued.direct_reads.clear()
            else:
                s.retired_scopes.add(scope)
                s.granted.difference_update([grant for grant in s.granted if grant[0] == scope])
                for pin in [pin for pin, proof in s.pins.items() if proof[1] == scope]:
                    del s.pins[pin]
                for token in [token for token, view in s.snapshots.items() if view[0] == scope]:
                    del s.snapshots[token]
                for key in [key for key, view in s.mounts.items() if scope in view.scopes]:
                    del s.mounts[key]
                for key in [key for key in s.direct_reads if key[0] == scope]:
                    del s.direct_reads[key]
                for approval in [approval for approval, entry in self.approvals.items()
                                 if entry[:2] == (s.nonce, scope)]:
                    del self.approvals[approval]
            return False
        return True

    def _access(self, s, scope, level):
        if not self._live(s, scope) or (scope, level) in s.refused:
            return DENIED.copy()
        if (rank(level) > rank(s.profile.limit) or (protected(level) and not self.admitted) or
                (rank(level) > rank(s.profile.automatic) and (scope, level) not in s.granted)):
            return {"status": "permission_required", "required_level": level}
        return None

    def _mount_allowed(self, session, primary, scopes, level):
        # Intersection only. Check the host-issued identity and all memberships
        # before inspecting any scope's ledger, counts or anchor names.
        return (type(session) is Session and self.sessions.get(session.nonce) is session
                and type(scopes) is tuple and 1 <= len(scopes) <= 32
                and names(list(scopes)) and primary == scopes[0]
                and all(scope in session.profile.scopes for scope in scopes)
                and level in self.stores and rank(session.taint) <= rank(level)
                and all(self.defaults.get(scope) == level and not self._access(session, scope, level)
                        for scope in scopes))

    def _archive(self, level):
        path = self.stores[level].path
        oid = _git(path, "rev-parse", "--verify", REF).strip().decode("ascii")
        return oid, archive_bytes(path, oid)

    def _snapshot(self, known_at=None, *, preloaded=None, proof=None):
        require(self.floors.keys() <= self.stores.keys(), "incomplete workspace")
        books, stamp = {}, {}
        allow_cache = known_at is None and bool(self.sessions) and not any(map(protected, self.stores))
        for level in self.stores:
            oid, raw = (preloaded[level] if preloaded is not None and level in preloaded
                        else self._archive(level))
            stamp[level] = oid
            # Same ref alone is not enough: a missing or damaged object must
            # fail closed even while the previous view is warm. Never persist
            # the verified view or share mutable objects with callers.
            reuse = allow_cache and len(raw) <= MAX_VERIFIED_TREE_BYTES
            digest = sha(raw) if reuse or proof is not None else None
            if proof is not None:
                proof[level] = digest
            key = (oid, digest, self.floors.get(level, 0), self.policy) if reuse else None
            cached = self._verified.get(level)
            if reuse and cached and cached[0] == key:
                books[level] = deepcopy(cached[1])
                continue
            self._verified.pop(level, None)
            snap = snapshot_archive(raw)
            require(snap["level"] == level and len(snap.get("history", [])) >= self.floors.get(level, 0),
                    "partition missing or behind")
            books[level] = read_snapshot(snap, known_at=known_at)[2]
            if reuse:
                self._verified[level] = (key, deepcopy(books[level]))
        return books, stamp

    def _revalidate_request(self, stamp, proof):
        """Recheck physical bytes before reusing one request's verified views."""
        if stamp.keys() != self.stores.keys() or proof.keys() != stamp.keys() or not self._current(stamp):
            return False
        for level, expected in stamp.items():
            oid, raw = self._archive(level)
            if oid != expected or sha(raw) != proof[level]:
                return False
        return self._current(stamp)

    def _current(self, stamp):
        return self.valid() and all(
            _git(self.stores[level].path, "rev-parse", "--verify", REF).strip().decode() == oid
            for level, oid in stamp.items())

    def _route(self, books, scope, anchor):
        levels = {self.defaults[scope]}
        for level, b in books.items():
            if b.pending(scope, anchor) or b.slots(scope, anchor):
                levels.add(level)
        return sorted(levels, key=rank)

    def _source_projection(self, session, books, scope, *, current=None):
        return _SourceProjection(self, session, scope, books, current)

    def _resolve(self, session, books, scope, anchor, valid_at, *, projection=None):
        needed = self._route(books, scope, anchor)
        level = needed[-1]
        for item in reversed(needed):
            denied = self._access(session, scope, item)
            if denied:
                return denied, None
        view = projection if projection is not None else self._source_projection(session, books, scope)
        if not view.allows(view.for_anchor(needed, anchor)):
            return DENIED.copy(), None
        candidates = []
        for item in needed:
            b = books[item]
            result = b.query(scope, anchor, valid_at)
            if result["status"] == "pending":
                # This pending is a real authorized Book result, not a
                # stale/denied fallback. Keep its internal delivery level
                # in the controlled mode to record actual control sources,
                # without returning a value or a ready pin.
                delivery_level = level if self._security_policy is not None else None
                if result.get("reason") == "time_precision_required":
                    return {"status": "pending", "reason": "time_precision_required"}, delivery_level
                return PENDING.copy(), delivery_level
            if result["status"] == "disputed" and "from" not in result:
                return {"status": "disputed"}, level
            # Explicit stops/expired intervals still cut off older partitions.
            points = [b.cards[k] for k in b.slots(scope, anchor) if k[2] <= valid_at
                      and b.cards[k]["status"] in ("ready", "disputed")]
            if points:
                point = max(points, key=lambda c: c["when"])
                candidates.append((point["when"], item, result))
        if not candidates:
            return {"status": "absent"}, level
        latest = max(d for d, _, _ in candidates)
        matches = [(l, r) for d, l, r in candidates if d == latest]
        states = {(r["status"], r.get("kind"), r.get("value"), r.get("timezone")) for _, r in matches}
        if len(states) != 1 or any(r["status"] == "disputed" for _, r in matches):
            return {"status": "disputed", "from": latest}, level
        _, result = matches[-1]
        if result["status"] != "ready":
            return {"status": "absent"}, level
        answer = {k: v for k, v in result.items() if k != "version"}
        boundaries = [k[2] for l in needed for k in books[l].slots(scope, anchor)
                      if k[2] != "unknown" and k[2] > valid_at
                      and books[l].cards[k]["status"] in ("ready", "disputed")]
        if answer["until"]:
            boundaries.append(answer["until"])
        answer["until"] = min(boundaries) if boundaries else None
        answer["evidence"] = [{"level": l, "receipt": r} for l, m in matches for r in m["sources"]]
        del answer["sources"]
        confirmed = books[matches[-1][0]].effective((scope, anchor, latest))
        if any(books[l].requires_verification(scope, anchor, valid_at, confirmed) for l in needed):
            answer["action_status"] = "verify_change"
        return answer, level

    def _direct_view(self, session, scope, anchor, valid_at, known_at=None):
        # Large ordinary projects cannot retain an entire replayed Book. A
        # small authorized answer from this same live session is different:
        # its exact pinned on-disk tar bytes must still be verified each time.
        preloaded, fingerprint = None, None
        key = (scope, anchor, valid_at)
        if (known_at is None and self._security_policy is None and self.stores.keys() == {"private"}
                and self.defaults[scope] == "private" and not self._access(session, scope, "private")):
            oid, raw = self._archive("private")
            preloaded = {"private": (oid, raw)}
            if len(raw) > MAX_VERIFIED_TREE_BYTES:
                fingerprint = (self.policy, session.profile, oid, sha(raw), tuple(sorted(self.floors.items())))
                saved = session.direct_reads.get(key)
                if saved and saved[0] == fingerprint:
                    return deepcopy(saved[1]), "private", {"private": oid}, None
                session.direct_reads.pop(key, None)
        books, stamp = self._snapshot(known_at, preloaded=preloaded)
        full = None
        if known_at is not None and self._security_policy is not None:
            full, latest = self._snapshot()
            if stamp != latest:
                return PENDING.copy(), None, stamp, None
        view = self._source_projection(session, books, scope, current=full)
        roots = view.for_anchor(self._route(books, scope, anchor), anchor)
        result, level = self._resolve(session, books, scope, anchor, valid_at, projection=view)
        if (fingerprint is not None and level == "private" and result["status"] == "ready"
                and len(stable(result)) <= MAX_DIRECT_BYTES and rank(screen(result)) <= rank(level)
                and self._current(stamp)
                and not self._access(session, scope, "private")):
            if len(session.direct_reads) >= MAX_DIRECT_ENTRIES:
                session.direct_reads.pop(next(iter(session.direct_reads)))
            session.direct_reads[key] = (fingerprint, deepcopy(result))
        return result, level, stamp, (view, roots)

    def read(self, session, scope, anchor, valid_at, *, known_at=None):
        with self.lock:
            if not name(scope) or not name(anchor) or not effective_time(valid_at) or not self._live(session, scope):
                return DENIED.copy()
            try:
                result, level, stamp, delivery = self._direct_view(session, scope, anchor, valid_at, known_at)
                if not self._current(stamp) or not self._live(session, scope):
                    return PENDING.copy()
                if level and result["status"] in ("ready", "disputed", "absent", "pending"):
                    require(rank(screen(result)) <= rank(level), "classification mismatch")
                    if delivery is not None and not delivery[0].remember(delivery[1]):
                        return DENIED.copy()
                if level and result["status"] in ("ready", "disputed"):
                    require(rank(screen(result)) <= rank(level), "classification mismatch")
                    session.taint = highest(session.taint, level)
                    if result["status"] == "ready":
                        if known_at is not None:
                            # An explicit knowledge cutoff is an evidence view;
                            # it can never supply current authority or a pin.
                            return {**result, "status": "historical", "action_status": "historical_only"}
                        if result.get("action_status"):
                            reason = result["action_status"]
                            return {"status": "pending", "reason": reason, "action_status": reason}
                        token = token_hex(20)
                        if len(session.pins) >= 512:
                            session.pins.pop(next(iter(session.pins)))
                        session.pins[token] = (stamp, scope, anchor, valid_at, sha(stable(result)))
                        result["pin"] = token
                return result
            except (OSError, Invalid):
                return PENDING.copy()

    def recheck(self, session, pin, valid_at):
        """The dependent host must call this before using a prior answer."""
        with self.lock:
            if not isinstance(pin, str) or not effective_time(valid_at) or type(session) is not Session:
                return DENIED.copy()
            old = session.pins.get(pin)
            if not old or not self._live(session, old[1]):
                return DENIED.copy()
            stamp, scope, anchor, date_used, digest = old
            if date_used != valid_at:
                return PENDING.copy()
            try:
                fresh, _, now, _ = self._direct_view(session, scope, anchor, valid_at)
                if now != stamp or not self._current(now):
                    return PENDING.copy()
                if fresh["status"] != "ready":
                    return fresh
                if not self._current(now) or not self._live(session, scope) or sha(stable(fresh)) != digest:
                    return PENDING.copy()
                if fresh.get("action_status"):
                    return {"status": "pending", "reason": fresh["action_status"]}
                return {"status": "ready"}
            except (OSError, Invalid):
                return PENDING.copy()

    def raw(self, session, scope, level, receipt):
        """Explicit raw access. Never return subjects, paths or unrelated receipts."""
        with self.lock:
            if (not name(scope) or not name(receipt) or level not in self.stores
                    or not self._live(session, scope) or not session.profile.raw_access):
                return DENIED.copy()
            denied = self._access(session, scope, level)
            if denied:
                return denied
            try:
                books, stamp = self._snapshot()
                b = books[level]
                if (receipt not in b.raw or b.events[receipt]["scope"] != scope
                        or b.owner_only_source(receipt)):
                    return DENIED.copy()
                view = self._source_projection(session, books, scope)
                if not view.permits(level, {receipt}):
                    return DENIED.copy()
                data = b.raw[receipt]["text"]
                require(rank(screen(data)) <= rank(level), "unsafe source")
                if not self._current(stamp) or not self._live(session, scope):
                    return PENDING.copy()
                if not view.remember({level: {receipt}}):
                    return DENIED.copy()
                session.taint = highest(session.taint, level)
                return {"status": "ready", "text": data, "untrusted": True}
            except (OSError, Invalid):
                return PENDING.copy()

    def _capture_fields(self, session, scope, external_id, content, *, targets=None, edition=DEFAULT_EDITION, context=None):
        require(self._security_policy is None, "ordinary capture route not available under controlled security")
        return self._capture_record(session, scope, external_id, content,
                                    targets=targets, edition=edition, context=context)

    def _capture_record(self, session, scope, external_id, content, *, targets=None, edition=DEFAULT_EDITION, context=None):
        require(name(scope) and self._live(session, scope) and session.profile.collect
                and name(external_id) and name(edition) and text(content) and len(content) <= 65536
                and (targets is None or names(targets)) and (context is None or name(context)),
                "collection not available")
        level = highest(self.defaults[scope], session.taint, screen(content), screen(targets or []))
        actor = session.profile.actor
        uid = "r-" + sha(stable([actor, scope, external_id, edition]))[:52]
        data = {"origin": actor, "edition": edition, "text": content,
                "targets": targets or [], "trace": uid}
        if context is not None:
            data["context"] = context
        if edition == session.profile.edition:
            for key in ("source", "reader", "device_id", "harness"):
                group = getattr(session.profile, key)
                if group is not None:
                    data[key] = group
        return level, uid, data

    def collect(self, session, scope, external_id, content, *, targets=None, edition=DEFAULT_EDITION, context=None):
        """Untrusted collection cannot choose credentials, rank or provenance."""
        with self.lock:
            try:
                # Until the complete controlled read/write chain is wired,
                # do not create an ordinary unclassified fallback capture
                # in a workspace whose new security configuration is active.
                if self._security_policy is not None:
                    return DENIED.copy()
                level, uid, data = self._capture_fields(session, scope, external_id, content,
                                                      targets=targets, edition=edition, context=context)
                forbidden = self._access(session, scope, level)
                if forbidden or level not in self.stores:
                    return forbidden or DENIED.copy()
                return self._commit(session, scope, level, uid, "capture", data)
            except GitProcessError:
                # Only a recognizable process failure, never proof of no write.
                return {"status": "unavailable"}
            except (Invalid, OSError, ValueError):
                return DENIED.copy()

    def collect_selected(self, session, scope, level, selected):
        """Trusted intake only, with its workspace write lock and checked originals."""
        with self.lock:
            require(self._security_policy is None, "controlled selected intake not integrated")
            require(type(selected) is list and 1 <= len(selected) <= 32 and level in self.stores
                    and not protected(level) and self.defaults.get(scope) == level, "invalid selected intake")
            checked = [self._capture_fields(session, scope, **row) for row in selected]
            ids = [uid for _, uid, _ in checked]
            require(all(r[0] == level for r in checked) and len(ids) == len(set(ids))
                    and not self._access(session, scope, level), "selected intake outside approved scope")
            books, stamp = self._snapshot()
            book = books[level]
            require(not any(uid in other.events for uid in ids
                            for l, other in books.items() if l != level),
                    "cannot replay intake between partitions")
            now = utc()
            events = [{"id": uid, "op": "capture", "scope": scope, "data": data,
                       "at": book.events.get(uid, {}).get("at", now)} for _, uid, data in checked]
            require(self._current(stamp) and not self._access(session, scope, level),
                    "concurrent generation change")
            self.stores[level].commit(events, expected=book.version)
            return {"status": "received", "receipts": ids}

    def assess(self, session, scope, level, external_id, data):
        with self.lock:
            if not (name(scope) and level in self.stores and self._live(session, scope)
                    and name(external_id) and session.profile.process and type(data) is dict):
                return DENIED.copy()
            try:
                forbidden = self._access(session, scope, level)
                if forbidden:
                    return forbidden
                require(rank(highest(screen(data), session.taint)) <= rank(level), "unsafe projection")
                require(type(data.get("claims")) is list, "claims must be an array")
                data = {**data, "claims": [qualified(c) for c in data["claims"]]}
                require(not any(c.get("replaces") for c in data.get("claims", [])),
                        "model corrections require owner verification")
                uid = "p-" + sha(stable([session.profile.actor, scope, external_id]))[:52]
                return self._commit(session, scope, level, uid, "assess", data)
            except GitProcessError:
                return {"status": "unavailable"}
            except (Invalid, OSError, TypeError, ValueError, AttributeError):
                return DENIED.copy()

    def _commit(self, session, scope, level, uid, op, data):
        books, stamp = self._snapshot()
        b = books[level]
        require(not any(uid in other.events for k, other in books.items() if k != level),
                "cannot replay between partitions")
        if op == "assess":
            projection = self._source_projection(session, books, scope)
            require(projection.permits(level, {data.get("receipt")}),
                    "assessment source projection unavailable")
            raw = b.raw.get(data.get("receipt"))
            require(raw and not raw.get("authority") and not b.owner_only_source(data["receipt"]) and
                    (session.profile.raw_access or session.profile.actor == raw["origin"]),
                    "checked or unrelated input needs owner assessment")
            if data.get("outcome") == "partial":
                p = session.profile
                require(level == "private" and p.loopback_port and p.source is None and p.reader is None
                        and p.actor == raw["origin"] and p.edition == raw["edition"],
                        "partial publication requires the authorized uncalibrated local processor")
            if data.get("outcome") == "ok":
                from .book import covers_targets
                require(covers_targets(raw, data["claims"]),
                        "partial coverage needs owner review of the original")
            if "source" in raw or "reader" in raw:
                p = session.profile
                require(raw["origin"] == p.actor and raw.get("source") == p.source
                        and raw.get("reader") == p.reader and raw["edition"] == p.edition,
                        "wrong measurement channel")
        at = b.events.get(uid, {}).get("at", utc())
        event = {"id": uid, "op": op, "scope": scope, "at": at, "data": data}
        require(rank(screen(event)) <= rank(level), "invalid classification")
        if not self._current(stamp) or self._access(session, scope, level):
            return PENDING.copy()
        # A capture and its assessment are separate publications. Strip
        # unrelated global counters, physical IDs and other receipt metadata.
        self.stores[level].commit([event], expected=b.version)
        return {"status": "received" if op == "capture" else data["outcome"], "receipt": uid}

    def _security_local_scope(self, session, scope, *, assigning=True):
        """Only the explicitly bound, locally controlled private ingress."""
        require(type(session) is Session, "unverified security session")
        binding = session._security_binding
        require(type(binding) is LocalBinding and binding.scope == scope
                and binding.policy_epoch == self._security_epoch
                and type(self._security_policy) is TierPolicy and self._security_locker is not None
                and self._security_valid is not None and self._security_valid(binding, scope)
                and self.defaults.get(scope) == "private" and "private" in self.stores
                and self._live(session, scope) and self._access(session, scope, "private") is None
                and self._security_policy.resolve(binding.tier_id, new=assigning).physical_partition_id == "private",
                "controlled local ingress unavailable")
        return binding

    def _native_capture_details(self, session, scope, offer, *, current, context=None):
        """Valid only under the original workspace -> Broker locks."""
        from .harness_plugins import Binding, CaptureOffer, _opaque
        binding = self._security_local_scope(session, scope)
        require(type(offer) is CaptureOffer and type(offer.binding) is Binding and binding.native_host is not None
                and offer.binding.target == binding.native_host
                and offer.binding.binding_id == binding.binding_id
                and offer.binding.scope == scope
                and offer.binding.session == binding.native_session
                and offer.binding.auto_capture and offer.binding.levels == ("private",)
                and _opaque(offer.turn)
                and offer.capture_id == "h-" + sha(stable(["native-capture", scope, binding.binding_id,
                                                            binding.native_host, binding.native_session,
                                                            offer.turn]))[:52]
                and type(offer.epoch) is int and offer.epoch == int(binding.native_generation, 16)
                and _trusted_current(current),
                "native capture binding unavailable")
        level, uid, data = self._capture_record(session, scope, offer.capture_id, offer.original,
                                                edition=session.profile.edition, context=context)
        require(level == "private" and not self._access(session, scope, level),
                "native capture outside controlled route")
        books, stamp = self._snapshot()
        book = books["private"]
        frontier = next(reversed(book.security_history.governance), binding.policy_epoch)
        require(frontier == binding.governance_frontier
                and not any(uid in other.events for k, other in books.items() if k != level),
                "native capture frontier changed")
        existing = book.events.get(uid)
        if existing is not None:
            require(existing["op"] == "capture" and existing["scope"] == scope
                    and existing["data"] == data
                    and existing.get("admission", {}).get("occurrence_id") == offer.capture_id
                    and all(existing["admission"][key] == getattr(binding, key) for key in
                            ("principal_id", "binding_id", "binding_epoch", "policy_epoch",
                             "governance_frontier", "device_id", "tier_id", "venue")),
                    "native capture identity changed")
        index = book.security_history.view(accepted=book.version, governance=book.version)
        # A matching accepted original can itself be a current source, but
        # only after rechecking its full closure, current window and exact
        # route. The chronological after chain is not a grant.
        seen = sorted(session._security_seen | ({uid} if existing is not None else set()))
        require(route_allowed(self._security_policy, binding.route, own_tier=binding.tier_id,
                              payload=data, sources=index,
                              source_closure={"C":seen,"K_c":seen,"K_i":seen},
                              live=True, evidence_ok=True, authority_ok=True, sink="sink-1",
                              protection_by_partition=self._security_protection, assigning=existing is None),
                "native capture route denied")
        require(self._current(stamp) and self._security_local_scope(session, scope) == binding
                and _trusted_current(current), "native capture changed")
        return binding, book, stamp, uid, data, existing

    def _native_capture_level(self, session, scope, offer, *, current, context=None):
        require(self._security_locker is not None, "native capture unavailable")
        with self._security_locker(scope), self.lock:
            self._native_capture_details(session, scope, offer, current=current, context=context)
            return "private"

    def _commit_native_capture(self, session, scope, offer, *, current, context=None, owner_evidence=None):
        """The sole typed native FIFO write input; never a Client wire action."""
        try:
            require(self._security_locker is not None, "native capture unavailable")
            # An independent verifier is an in-process capability of the
            # trusted dispatcher, never a typed wire assertion. Hosts with
            # no actual native-human witness leave this absent.
            require(owner_evidence is None or callable(owner_evidence),
                    "native owner evidence requires an independent verifier")
            with self._security_locker(scope), self.lock:
                binding, book, stamp, uid, data, existing = self._native_capture_details(
                    session, scope, offer, current=current, context=context)
                if existing is not None:
                    # The current exact same offer may have committed just
                    # before an unknown reply and before this seen update.
                    # This already-verified source is not a second write or
                    # evidence of a new human submission/authorization.
                    session._security_seen.add(uid)
                    session.taint = highest(session.taint, "private")
                    return {"status": "already_recorded", "receipt": uid}
                seen = sorted(session._security_seen)
                previous = next((key for key, row in reversed(book.security_history.admissions.items())
                                 if row["scope"] == scope
                                 and row["admission"]["binding_id"] == binding.binding_id), None)
                admission = {"principal_id":binding.principal_id, "device_id":binding.device_id,
                             "venue":binding.venue, "binding_id":binding.binding_id,
                             "binding_epoch":binding.binding_epoch, "policy_epoch":binding.policy_epoch,
                             "governance_frontier":binding.governance_frontier,
                             "acceptance_position":book.version+1, "occurrence_id":offer.capture_id,
                             "roles":{"observer":binding.principal_id, "producer":"unknown",
                                      "signer":None, "authorizer":None, "executor":None},
                             "p_hist":[], "proof":{"observation":"local_bound", "producer":"unverified",
                                                     "authorization":"unverified", "execution":"unverified"},
                             "tier_id":binding.tier_id, "after":[previous] if previous else [],
                             "C":seen, "K_c":seen, "K_i":seen, "W_lock":None}
                validate_admission(admission)
                at = utc()
                batch = [{"id":uid,"op":"capture","scope":scope,"at":at,"data":data,
                          "admission":admission}]
                if owner_evidence is not None:
                    # The callback supplies actual independently verified
                    # human evidence for the very same already validated
                    # offer. It is lock-free/side-effect-free here; a mere
                    # Boolean, hash, EventProof with "user" role, or another
                    # session's evidence can never stand in for it.
                    require(binding.owner_turns and binding.principal_id == "owner"
                            and callable(binding.owner_verifier)
                            and owner_evidence is binding.owner_verifier,
                            "owner native verifier not independently bound")
                    try:
                        proof = owner_evidence(offer)
                    except Exception:
                        raise Invalid("native human verifier unavailable") from None
                    require(type(proof) is _VerifiedNativeOwnerInput and proof.offer is offer
                            and proof.binding_epoch == binding.binding_epoch
                            and proof.device_id == binding.device_id and proof.native_host == binding.native_host
                            and proof.native_generation == binding.native_generation
                            and proof.native_session == binding.native_session
                            and proof.occurrence_id == offer.capture_id
                            and proof.original_sha256 == sha(offer.original.encode()),
                            "unverified native human input")
                    from .security import validate_owner_turn, native_owner_turn_id
                    native_id = native_owner_turn_id(uid, binding.binding_id, offer.capture_id)
                    turn = {"ingress":"native-hook","principal_id":"owner","device_id":binding.device_id,
                            "binding_epoch":binding.binding_epoch,"policy_epoch":binding.policy_epoch,
                            "governance_frontier":binding.governance_frontier,
                            "native_id":native_id,"text":offer.original,"text_sha256":proof.original_sha256,
                            "proposal":None,"action_scope":"none","source_receipt":uid,
                            "native_binding_id":binding.binding_id,"native_host":binding.native_host,
                            "native_occurrence_id":offer.capture_id}
                    validate_owner_turn(turn)
                    receipt = "turn-"+sha(stable([binding.vault, native_id]))[:52]
                    require(receipt not in book.events, "native owner receipt identity changed")
                    batch.append({"id":receipt,"op":"security-owner-turn","scope":scope,"at":at,"data":turn})
                require(self._current(stamp) and self._security_local_scope(session, scope) == binding
                        and _trusted_current(current), "native capture changed before write")
                self.stores["private"]._commit_security(batch, expected=book.version)
                session._security_seen.add(uid)
                session.taint = highest(session.taint, "private")
                return {"status":"received","receipt":uid}
        except (_CommitOutcomeUnknown, GitProcessError):
            return {"status":"unavailable"}
        except (Invalid, OSError, TypeError, KeyError, ValueError, AttributeError):
            return DENIED.copy()

    def _observe_controlled_local(self, session, scope, occurrence, payload):
        """Trusted local adapter entry, not part of the model-facing protocol.

        The session must have been explicitly issued with a complete local
        binding; no caller-selected route, author, evidence grade or privileged
        action. This stores the observation and receipt in one Git publication.
        """
        require(self._security_locker is not None, "controlled local lock unavailable")
        with self._security_locker(scope), self.lock:
            binding = self._security_local_scope(session, scope)
            require(session.profile.collect and name(occurrence) and text(payload)
                    and len(payload) <= 65536 and screen(payload) == "public",
                    "controlled observation unavailable")
            books, stamp = self._snapshot()
            book = books["private"]
            frontier = next(reversed(book.security_history.governance), binding.policy_epoch)
            require(frontier == binding.governance_frontier, "controlled governance frontier changed")
            uid = "observe-" + sha(stable([binding.vault, binding.principal_id, scope, occurrence]))[:52]
            require(not any(uid in other.events for level, other in books.items() if level != "private"),
                    "observation identity crossed partitions")
            existing = book.events.get(uid)
            if existing is not None:
                require(existing["op"] == "security-observe" and existing["scope"] == scope
                        and existing["data"] == {"payload": payload}
                        and existing.get("admission", {}).get("occurrence_id") == occurrence,
                        "observation identity changed")
                # A retry returns the old acceptance fact, never an action
                # authorization or an assertion of fresh producer identity.
                return {"status": "already_recorded", "receipt": uid}
            source_index = book.security_history.view(accepted=book.version, governance=book.version)
            # A free reasoning window may choose what to record from what
            # it has read. Without an independent, fixed trusted control
            # slot we cannot silently clear its integrity-side dependencies.
            already_seen = sorted(session._security_seen)
            sources = {"C": already_seen, "K_c": already_seen, "K_i": already_seen}
            require(route_allowed(self._security_policy, binding.route, own_tier=binding.tier_id,
                                  payload=payload, sources=source_index, source_closure=sources,
                                  live=True, evidence_ok=True, authority_ok=True,
                                  sink="sink-1", protection_by_partition=self._security_protection),
                    "controlled observation route denied")
            admission = {"principal_id": binding.principal_id, "device_id": binding.device_id,
                         "venue": binding.venue, "binding_id": binding.binding_id,
                         "binding_epoch": binding.binding_epoch, "policy_epoch": binding.policy_epoch,
                         "governance_frontier": binding.governance_frontier,
                         "acceptance_position": book.version+1, "occurrence_id": occurrence,
                         "roles": {"observer": binding.principal_id, "producer": "unknown",
                                   "signer": None, "authorizer": None, "executor": None},
                         "p_hist": [], "proof": {"observation": "local_bound", "producer": "unverified",
                                                   "authorization": "unverified", "execution": "unverified"},
                         "tier_id": binding.tier_id,
                         "after": [prior] if (prior := next((key for key, row in
                                    reversed(book.security_history.admissions.items())
                                    if row["scope"] == scope and row["admission"]["binding_id"] == binding.binding_id),
                                    None)) is not None else [],
                         **sources, "W_lock": None}
            validate_admission(admission)
            require(self._current(stamp) and self._security_local_scope(session, scope) == binding,
                    "controlled acceptance frontier changed")
            self.stores["private"]._commit_security(
                [{"id": uid, "op": "security-observe", "scope": scope, "at": utc(),
                  "data": {"payload": payload}, "admission": admission}], expected=book.version)
            return {"status": "received", "receipt": uid}

    def _read_controlled_local(self, session, scope, receipt):
        """Internal read of the new observation type, never a generic raw lookup."""
        if self._security_locker is None:
            return DENIED.copy()
        with self._security_locker(scope), self.lock:
            try:
                binding = self._security_local_scope(session, scope, assigning=False)
                books, stamp = self._snapshot()
                book = books["private"]
                require(next(reversed(book.security_history.governance), binding.policy_epoch) ==
                        binding.governance_frontier, "controlled governance frontier changed")
                view = book.security_history.view(accepted=book.version, governance=book.version)
                actual = book.events.get(receipt)
                if (not actual or actual["scope"] != scope or actual["op"] != "security-observe"
                        or view.get(receipt, {}).get("status") != "admitted"):
                    return DENIED.copy()
                # Include the source itself AND all prior data in this bound
                # isolated context. A changed route cannot cleanse earlier input.
                closure = {"C": sorted(session._security_seen | {receipt}),
                           "K_c": sorted(session._security_seen),
                           "K_i": sorted(session._security_seen)}
                payload = actual["data"]["payload"]
                require(route_allowed(self._security_policy, binding.route,
                                      own_tier=view[receipt]["admission"]["tier_id"],
                                      payload=payload, sources=view, source_closure=closure,
                                      live=True, evidence_ok=True, authority_ok=True, sink="sink-0",
                                      protection_by_partition=self._security_protection),
                        "controlled observation route denied")
                require(self._current(stamp) and self._security_local_scope(session, scope, assigning=False) == binding,
                        "controlled read frontier changed")
                session._security_seen.add(receipt)
                session.taint = highest(session.taint, "private")
                return {"status": "ready", "text": payload, "untrusted": True}
            except (Invalid, KeyError, TypeError, OSError):
                return DENIED.copy()

    def approve(self, session, scope, action, destination, target_level, payload, *, ttl):
        """Owner-side, single use. Not an instruction to perform the action."""
        with self.lock:
            require(self._security_policy is None, "controlled outbound approval route not integrated")
            require(self._live(session, scope) and name(action) and text(destination)
                    and type(ttl) is int and 0 < ttl <= 3600 and text(payload), "invalid approval")
            require(self.destinations.get(destination) == target_level and target_level in ORDER, "unknown destination")
            screen(payload)
            nonce = token_hex(24)
            self.approvals[nonce] = (session.nonce, scope, action, destination, target_level,
                                     sha(payload.encode()), self.policy, session.taint, monotonic()+ttl)
            return nonce

    def release(self, session, scope, action, destination, target_level, payload, *, approval=None):
        """Final-byte permit for a trusted host. Does NOT transmit anything."""
        with self.lock:
            if (self._security_policy is not None or not self._live(session, scope)
                    or not name(action) or not text(destination) or not text(payload)):
                return DENIED.copy()
            try:
                require(self.destinations.get(destination) == target_level, "incorrect destination level")
                need = highest(screen(payload), session.taint, self.defaults[scope])
                digest = sha(payload.encode())
                permitted = rank(need) <= rank(target_level)
                if approval is not None:
                    entry = self.approvals.get(approval)
                    check = (session.nonce, scope, action, destination, target_level, digest,
                             self.policy, session.taint)
                    if not entry or entry[:-1] != check or monotonic() >= entry[-1]:
                        return DENIED.copy()
                    if not self._live(session, scope):
                        return DENIED.copy()
                    del self.approvals[approval]
                    self.audit[approval] = {"digest": digest, "status": "consumed"}
                    permitted = True
                if not permitted or not self._live(session, scope):
                    return DENIED.copy()
                return {"status": "permitted", "sha256": digest}
            except (Invalid, TypeError):
                return DENIED.copy()
