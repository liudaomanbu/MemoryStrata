"""Channel 2: deterministic review suggestions, not an authority or a sender."""
from collections import Counter
from dataclasses import dataclass
import re

from .security import DENIED, highest, rank
from .wire import ORDER, require


@dataclass(frozen=True)
class Policy:
    """Operator-selected values. Windows are half-open UTC epoch-second bins."""
    window_seconds: int
    cap: int
    dormant_seconds: int
    ignored_windows: int
    quiet_windows: int       # number of full bins to leave empty after a delivery
    quiet_cap: int

    def __post_init__(self):
        for n in (self.window_seconds, self.cap, self.dormant_seconds,
                  self.ignored_windows, self.quiet_windows, self.quiet_cap):
            require(_uint(n), "invalid attention policy")
        require(self.window_seconds and self.dormant_seconds and self.ignored_windows
                and self.quiet_windows and self.quiet_cap <= self.cap, "invalid attention policy")


@dataclass(frozen=True)
class Card:
    """Current trusted metadata projection, never free text or a raw claim."""
    scope: str
    level: str
    key: str                # stable partition-local opaque token, not an anchor/title
    state: str              # pending | disputed | verify_change | permission_required | denied
    updated: int
    sources: int | None     # count of distinct evidence groups; unknown is not zero
    weak: bool
    heals: bool
    # Rule comparator, not a confidence score. All four axes are explicit.
    impact: bool
    difficult: bool
    tension: bool
    active: bool


@dataclass(frozen=True)
class Delivery:
    """Actual ordinary delivery, not a proposed result or an urgent warning."""
    scope: str
    level: str
    key: str
    at: int
    handled: bool           # explicit user action as of 'now'; not inferred consent


def _uint(value):
    return type(value) is int and value >= 0


def _key(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _order(card):
    return (not card.impact, not card.difficult, not card.tension, not card.active, card.key)


def plan(broker, session, scope, level, *, now, policy, cards, deliveries, _projection=None):
    """Plan one authorized partition. See docs/triage.md for host responsibilities."""
    with broker.lock:
        if level not in ORDER or not broker._live(session, scope):
            return DENIED.copy()
        if blocked := broker._access(session, scope, level):
            return blocked
        if level not in broker.stores or rank(session.taint) > rank(level):
            return DENIED.copy()
        require(type(policy) is Policy and _uint(now), "invalid attention request")
        # A controlled route cannot accept anonymous precomputed card/count
        # inputs. The client pins the actual authoritative Book before any
        # provider is consulted. Legacy trusted synthetic planning remains
        # independent of a disk index in an ordinary configuration.
        if broker._security_policy is not None and _projection is None:
            return {"status": "unverified"}
        if _projection is not None and (
                _projection.gate is not broker or _projection.session is not session
                or _projection.scope != scope or not _projection.whole_scope(level)):
            return {"status": "unverified"}
        result = _select((scope, level), now, policy, cards, deliveries)
        # Recheck after consuming input; caller-supplied iterators may take time.
        if blocked := broker._access(session, scope, level):
            return blocked
        if rank(session.taint) > rank(level):
            return DENIED.copy()
        if _projection is not None and not _projection.remember({level: _projection.sources(level)}):
            return {"status": "unverified"}
        session.taint = highest(session.taint, level)  # counts are information, too
        return result


def _select(partition, now, policy, cards, deliveries):
    current = now // policy.window_seconds
    seen, urgent, ordinary = {}, [], []
    warnings, filtered = set(), Counter()
    for row in cards:
        if (row.scope, row.level) != partition:
            continue  # do not validate, expose or count other partitions
        require(type(row) is Card and _key(row.key) and _uint(row.updated) and row.updated <= now
                and (row.sources is None or _uint(row.sources))
                and all(type(v) is bool for v in (row.weak, row.heals, row.impact, row.difficult,
                                                  row.tension, row.active)), "invalid review metadata")
        require(row.state in ("pending", "disputed", "verify_change", "permission_required", "denied"),
                "invalid review state")
        if row.key in seen:
            require(seen[row.key] == row, "inconsistent current review metadata")
            continue
        seen[row.key] = row
        if row.state in ("permission_required", "denied"):
            warnings.add(row.state)  # generic, no subject or count
        elif row.state != "pending":
            urgent.append({"key": row.key, "reason": row.state})
        elif now - row.updated >= policy.dormant_seconds:
            filtered["dormant"] += 1
        elif row.sources == 0 or (row.sources == 1 and row.weak):
            filtered["weak_evidence"] += 1
        elif row.heals:
            filtered["self_healing"] += 1
        elif not any((row.impact, row.difficult, row.tension, row.active)):
            filtered["no_review_signal"] += 1
        else:
            ordinary.append(row)

    used, already, history = 0, set(), {}
    for receipt in deliveries:
        if (receipt.scope, receipt.level) != partition:
            continue
        require(type(receipt) is Delivery and _key(receipt.key) and _uint(receipt.at)
                and receipt.at <= now and type(receipt.handled) is bool, "invalid delivery history")
        window = receipt.at // policy.window_seconds
        if window == current:
            used += 1
            already.add(receipt.key)
        else:
            history[window] = history.get(window, False) or receipt.handled

    recent = sorted(history, reverse=True)[:policy.ignored_windows]
    tired = len(recent) == policy.ignored_windows and not any(history[w] for w in recent)
    cap = policy.cap
    if tired:
        cap = 0 if current - recent[0] <= policy.quiet_windows else policy.quiet_cap
    eligible = [c.key for c in sorted(ordinary, key=_order) if c.key not in already]
    chosen = eligible[:max(0, cap - used)]
    return {"status": "review_only", "ordinary": chosen,
            "urgent": sorted(urgent, key=lambda u: u["key"]), "boundary_warnings": sorted(warnings),
            "filtered": dict(sorted(filtered.items())), "unselected": len(eligible) - len(chosen),
            "effective_cap": cap, "backoff": tired}
