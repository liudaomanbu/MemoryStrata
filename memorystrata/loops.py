"""Open-loop planning and read-only report routing on the existing task ledger.

No storage, transport registration, access-policy change or publication lives
here. Only the existing owner entry point may commit a proposed task event.
"""
from copy import deepcopy
from dataclasses import dataclass

from .book import date_ok, exact, name, text
from .client import Client
from .ledger import effective_time, instant
from .security import DENIED, PENDING
from .tasks import PHASES, TERMINAL, _matches, validate_report
from .wire import ORDER, Invalid, require


@dataclass(frozen=True, slots=True)
class LoopRef:
    scope: str
    level: str
    task: str

    def __post_init__(self):
        require(name(self.scope) and self.level in ORDER and name(self.task),
                "explicit loop scope, level and task required")


def _criteria(requirements, match):
    require(type(requirements) is dict and
            all(name(key) and (value is None or text(value)) for key, value in requirements.items()),
            "invalid loop requirements")
    if match is not None:
        exact(match, "subject batch category start end")
        require(all(name(match[key]) for key in ("subject", "batch", "category"))
                and date_ok(match["start"]) and date_ok(match["end"]) and match["start"] <= match["end"]
                and all(requirements.values()) and requirements, "invalid loop evidence window")


def _state(ref, current):
    require(type(current) is dict and current.get("scope") == ref.scope and current.get("task") == ref.task
            and current.get("phase") in PHASES and name(current.get("event")),
            "wrong loop revision or scope")


@dataclass(frozen=True, slots=True)
class OwnerProjection:
    """Owner-side task view tagged with its scope and partition at acquisition."""

    ref: LoopRef
    state: dict

    def __post_init__(self):
        require(type(self.ref) is LoopRef, "explicit owner loop scope required")
        _state(self.ref, self.state)


def _observed(ref, view):
    require(type(view) is OwnerProjection and view.ref == ref, "wrong owner loop partition")
    _state(ref, view.state)
    return view.state


def prepare_transition(ref, *, version, event, phase, reason, current=None, goal=None,
                       requirements=None, match=None, confirm=False, reopen=False):
    """Compose an existing owner-submit request without granting or using authority.

    current is the trusted OwnerProjection from this exact scope/level and
    version (or None for initialization). The real owner preview/publish path
    rechecks stale revisions, human confirmation, evidence and partition rules.
    """
    require(type(ref) is LoopRef and type(version) is int and version >= 0
            and name(event) and phase in PHASES and text(reason)
            and type(confirm) is bool and type(reopen) is bool, "invalid loop transition")
    payload = {"task": ref.task, "phase": phase, "previous": None, "reason": reason}
    if current is None:
        require(text(goal) and not reopen, "new loop requires a goal; it cannot reopen")
        criteria = {} if requirements is None else requirements
        _criteria(criteria, match)
        payload.update(goal=goal, requirements=deepcopy(criteria))
        if match is not None:
            payload["match"] = deepcopy(match)
    else:
        current = _observed(ref, current)
        require(goal is None and requirements is None and match is None,
                "transition cannot replace the agreed objective or evidence")
        prior = current["phase"]
        require(event != current["event"] and phase != prior, "no new phase transition")
        require(reopen == (prior in TERMINAL) and (not reopen or phase not in TERMINAL),
                "closed loops require an explicit reopen into an open phase")
        criteria = current["requirements"]
        _criteria(criteria, current.get("match"))
        payload["previous"] = current["event"]
    require(phase != "awaiting_evidence" or criteria, "waiting requires explicit evidence anchors")
    require(confirm == (phase == "completed"), "explicit completion confirmation required")
    if reopen:
        payload["reopen"] = True
    if confirm:
        payload["confirm"] = True
    return {"scope": ref.scope, "request": {"action": "submit", "level": ref.level,
            "expected": version, "events": [{"id": event, "op": "task", "data": payload}]}}


def phase_intervals(ref, current, receipts):
    """Project half-open phase intervals in authoritative receipt order.

    receipts contains only this authorized loop's original task events drawn
    from the same pinned view as current. Event IDs are the interval bounds;
    original timestamps are attached unchanged and may coincide. This is not
    an independent valid-time axis, data migration or a historical write.
    """
    require(type(ref) is LoopRef, "explicit loop required")
    _state(ref, current)
    events = current.get("history")
    require(type(events) is list and events and all(map(name, events)) and
            len(events) == len(set(events)) and current["event"] == events[-1]
            and type(receipts) is dict and receipts.keys() >= set(events),
            "loop receipt chain unavailable")
    out, previous = [], None
    for uid in events:
        receipt = receipts[uid]
        require(type(receipt) is dict and receipt.get("id") == uid and receipt.get("scope") == ref.scope
                and receipt.get("op") == "task" and type(receipt.get("at")) is str and instant(receipt["at"]), "invalid loop receipt")
        data = receipt.get("data")
        require(type(data) is dict and data.get("task") == ref.task and "previous" in data
                and data["previous"] == previous and data.get("phase") in PHASES, "broken loop receipt chain")
        bound = {"event": uid, "at": receipt["at"]}
        if not out or out[-1]["phase"] != data["phase"]:
            if out:
                out[-1]["end_before"] = bound.copy()
            out.append({"phase": data["phase"], "from": bound, "end_before": None, "events": [uid]})
        else:
            # Legacy repeated-phase updates are audit evidence, not new phase histories.
            out[-1]["events"].append(uid)
        previous = uid
    require(out[-1]["phase"] == current["phase"], "loop revision no longer current")
    return out


def suggest_report_link(client, *, scope, level, day, field, report, load_criteria):
    """Return at most one waiting anchor, never an award, read value or write.

    Ask only the existing Client for its authorized live awaiting items.
    load_criteria is trusted code supplying the owner-approved task projection
    for one exact LoopRef, not an untrusted classifier nor a fallback query.
    A missing or stale projection leaves the result pending.
    """
    if (type(client) is not Client or not name(scope) or client.scope != scope
            or level not in ORDER or not effective_time(day)
            or not name(field) or not callable(load_criteria)):
        return DENIED.copy()
    try:
        validate_report(report)
        reply = client.call({"action": "tasks", "day": day, "level": level})
        if reply["status"] != "ready":
            return PENDING.copy() if reply["status"] == "pending" else DENIED.copy()
        matches = []
        for row in reply["items"]:
            if row["effective_phase"] != "awaiting_evidence" or field not in row["missing"]:
                continue
            ref = LoopRef(scope, level, row["task"])
            # Do not ask for metadata outside the live, authorized list.
            observed = load_criteria(ref)
            if observed is None:
                return PENDING.copy()
            view = _observed(ref, observed)
            if view.get("effective_phase") != row["effective_phase"] or view.get("missing") != row["missing"]:
                return PENDING.copy()
            criteria, match = view["requirements"], view.get("match")
            _criteria(criteria, match)
            if (field not in criteria or match is None or not _matches(report, match)
                    or report["units"].get(field) != criteria[field]):
                continue
            # A single row may route; an unchecked/partial report is not completion.
            if "rows" in report and len(report["checked_pages"]) != report["pages"]:
                return PENDING.copy()
            matches.append(ref.task)
        # Recheck the scoped view after consulting the local criteria provider.
        # This adds no access/acceptance pin; consumers must recheck before use.
        again = client.call({"action": "tasks", "day": day, "level": level})
        if again["status"] != "ready":
            return PENDING.copy() if again["status"] == "pending" else DENIED.copy()
        if again != reply:
            return PENDING.copy()
        if len(matches) > 1:
            return {"status": "ambiguous"}
        if not matches:
            return {"status": "not_matched"}
        return {"status": "suggested", "anchor": {"scope": scope, "level": level,
                                                   "task": matches[0], "field": field}}
    except (Invalid, KeyError, TypeError, ValueError, AttributeError):
        return DENIED.copy()
    except OSError:
        return PENDING.copy()
