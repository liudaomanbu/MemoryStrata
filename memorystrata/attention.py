"""Scoped, non-authoritative startup ordering and append-only wake evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from math import exp2, fsum
from threading import RLock

from .calibration import name
from .wire import require


class Stage(Enum):
    RETRIEVED = "retrieved"
    INJECTED = "injected"
    ADOPTED = "adopted"


class AdoptionEvidence(Enum):
    CONFIRMED_USE = "confirmed_use"


class View(Enum):
    STARTUP = "startup"
    EXACT = "exact"
    HISTORY = "history"


def _utc(value):
    require(type(value) is datetime and value.utcoffset() is not None,
            "attention clock must be timezone-aware")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class WakeSignal:
    """One observation from the trusted caller, never a fact intake request."""

    scope: str
    memory_id: str
    interaction_id: str
    stage: Stage
    observed_at: datetime
    evidence: AdoptionEvidence | None = None

    def __post_init__(self):
        require(all(name(x) for x in (self.scope, self.memory_id, self.interaction_id)),
                "invalid attention identity")
        require(type(self.stage) is Stage and (
            type(self.evidence) is AdoptionEvidence if self.stage is Stage.ADOPTED
            else self.evidence is None
        ), "adoption requires independent evidence")
        object.__setattr__(self, "observed_at", _utc(self.observed_at))


@dataclass(frozen=True)
class UserMention:
    """An explicit user mention wakes attention without asserting adoption."""

    scope: str
    memory_id: str
    interaction_id: str
    observed_at: datetime

    def __post_init__(self):
        require(all(name(x) for x in (self.scope, self.memory_id, self.interaction_id)),
                "invalid attention identity")
        object.__setattr__(self, "observed_at", _utc(self.observed_at))


@dataclass(frozen=True)
class Observation:
    retrieved: WakeSignal | None
    injected: WakeSignal | None
    adopted: WakeSignal | None
    user_mention: UserMention | None


@dataclass(frozen=True)
class Candidate:
    """Already authorized optional startup metadata, not an access decision."""

    scope: str
    memory_id: str
    first_recorded_at: datetime | None
    pinned: bool = False
    protected: bool = False

    def __post_init__(self):
        require(name(self.scope) and name(self.memory_id), "invalid attention identity")
        require(type(self.pinned) is bool and type(self.protected) is bool,
                "invalid attention flag")
        if self.first_recorded_at is not None:
            object.__setattr__(self, "first_recorded_at", _utc(self.first_recorded_at))


def _capacity(recent, display):
    require(type(recent) is int and recent >= 0 and type(display) is int and display >= 0,
            "invalid startup counts")


@dataclass(frozen=True)
class ScopeDecay:
    scope: str
    half_life: timedelta
    minimum_half_life: timedelta

    def __post_init__(self):
        require(name(self.scope) and type(self.half_life) is timedelta
                and type(self.minimum_half_life) is timedelta
                and timedelta(0) < self.minimum_half_life <= self.half_life,
                "invalid scope half-life")

    def effective_seconds(self, recent, display):
        """If crowded, shorten by display/candidate ratio, bounded by its floor."""
        _capacity(recent, display)
        base = self.half_life.total_seconds()
        return (max(self.minimum_half_life.total_seconds(), base * (display / recent))
                if 0 < display < recent else base)


class WakeAudit:
    """In-memory view of one scoped attention stream.

    This has no filesystem, extract, publish or host callbacks. A trusted
    caller can rebuild it from an independently authorized audit stream.
    No signal here authenticates itself or grants access to a memory.
    """

    def __init__(self, scope, replay=()):
        require(name(scope), "invalid attention scope")
        self._scope = scope
        self._lock = RLock()
        self._records = []
        self._indexed = {}
        self._wakes = {}
        for signal in replay:
            self.append(signal)

    @property
    def scope(self):
        return self._scope

    @property
    def records(self):
        with self._lock:
            return tuple(self._records)

    def append(self, signal):
        """An identical retry is a no-op; a competing observation cannot overwrite."""
        require(type(signal) in (WakeSignal, UserMention) and signal.scope == self.scope,
                "attention observation outside its scope")
        stage = signal.stage if type(signal) is WakeSignal else None
        key = signal.memory_id, signal.interaction_id, stage
        with self._lock:
            prior = self._indexed.get(key)
            if prior is not None:
                require(prior == signal, "conflicting attention observation")
                return False
            self._records.append(signal)
            self._indexed[key] = signal
            if stage in (None, Stage.ADOPTED):
                cues = self._wakes.setdefault(signal.memory_id, {})
                cues.setdefault(signal.interaction_id, []).append(signal.observed_at)
            return True

    def observation(self, memory_id, interaction_id):
        """Absent evidence is unknown, not an observation of non-use."""
        require(name(memory_id) and name(interaction_id), "invalid attention identity")
        with self._lock:
            return Observation(*(self._indexed.get((memory_id, interaction_id, stage))
                                 for stage in (*Stage, None)))

    def _check_candidate(self, candidate):
        require(type(candidate) is Candidate and candidate.scope == self.scope,
                "attention candidate outside its scope")

    def _check_policy(self, policy):
        require(type(policy) is ScopeDecay and policy.scope == self.scope,
                "attention policy outside its scope")

    def _heat(self, candidate, now, seconds):
        start = candidate.first_recorded_at
        if start is None or start > now:
            return None
        terms = [start]
        # A mention and confirmed use in one interaction are still one wake.
        for cues in self._wakes.get(candidate.memory_id, {}).values():
            first = min((t for t in cues if start <= t <= now), default=None)
            if first is not None:
                terms.append(first)
        if candidate.pinned:
            return float(len(terms))
        return fsum(exp2(-(now - t).total_seconds() / seconds) for t in terms)

    def heat(self, candidate, *, now, policy, recent=0, display=0):
        """A trial weight in arbitrary units, not a probability or promotion rule."""
        self._check_candidate(candidate)
        self._check_policy(policy)
        at, seconds = _utc(now), policy.effective_seconds(recent, display)
        with self._lock:
            return self._heat(candidate, at, seconds)

    def order(self, candidates, *, view, now, policy=None, recent=0, display=0):
        """Order authorized optional startup items; exact/history retain all rows."""
        require(type(view) is View, "invalid attention view")
        items = tuple(candidates)
        for candidate in items:
            self._check_candidate(candidate)
        if view is not View.STARTUP:
            return items
        _capacity(recent, display)
        at = _utc(now)
        if policy is None:
            return items
        self._check_policy(policy)
        if not 0 < display < recent:
            return items
        seconds = policy.effective_seconds(recent, display)
        pinned, known, unknown = [], [], []
        with self._lock:
            for candidate in items:
                if candidate.pinned:
                    pinned.append(candidate)
                else:
                    score = self._heat(candidate, at, seconds)
                    if score is None:
                        unknown.append(candidate)
                    else:
                        known.append((score, candidate))
        # Python's stable sort preserves the existing order for exact ties.
        known.sort(key=lambda row: row[0], reverse=True)
        return (*pinned, *(candidate for _, candidate in known), *unknown)
