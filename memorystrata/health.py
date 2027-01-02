"""Read-only health of one authorised scope in one pinned partition.

Trusted host API, not a model tool. No paths or caller-provided snapshots.
"""
from collections import defaultdict
from datetime import date

from .book import POLICY, date_ok, name
from .git_bridge import pinned_snapshot, still_published
from .journal import read_snapshot
from .ledger import replay
from .security import DENIED, ORDER, highest
from .wire import Invalid


def _report(findings, unknown):
    # Handles are report-local ordinals, never a hash of guessable field names.
    ids = {key: f"item-{i}" for i, key in enumerate(
        sorted({k for items in findings.values() for k in items}), 1)}
    checks = {kind: {"count": None if kind in unknown else len(items),
                     "observed": [ids[k] for k in sorted(items)]}
              for kind, items in findings.items()}
    return {"status": "verified", "summary": "attention" if ids else
            "incomplete" if unknown else "clear", "checks": checks}


def _scan(ledger, book, scope, reference, window):
    findings = {k: set() for k in ("aged_candidates", "provenance", "duplicate_current",
                                    "disputed_current", "pending_gaps")}
    unknown = set()

    def aged(key, at):
        elapsed = (reference - date.fromisoformat(at[:10])).days
        if elapsed < 0:
            unknown.add("aged_candidates")
        elif elapsed >= window:
            findings["aged_candidates"].add(key)

    today = reference.isoformat()
    if book is not None:
        # Replay's counters/watermarks are partition-wide. They are NOT scope metrics.
        for rid, entry in book.queue.items():
            source = book.events[rid]
            if source["scope"] == scope:
                findings["pending_gaps"].add(("inbox", rid))
        since = {}
        for step in book.transitions:
            key = tuple(step["key"])
            if key[0] == scope:
                if step["status"] in ("candidate", "pending"):
                    since.setdefault(key, step["at"])
                else:
                    since.pop(key, None)
        for key, at in since.items():
            if book.needs_review(key):
                aged(("slot", *key[1:]), at)
        for key in book.cards:
            if key[0] != scope:
                continue
            card = book.effective(key)
            # A forward correction is allowed to arrive before its target. From this
            # slot, an absent or out-of-slot target is equally unresolved.
            if "unresolved_correction" in card["causes"] or "cyclic_correction" in card["causes"]:
                findings["provenance"].add(("slot", *key[1:]))
        anchors = {key[1] for key in book.cards if key[0] == scope}
        for anchor in anchors:
            if book.precision_needed(scope, anchor, today):
                unknown.add("disputed_current")
                continue
            points = []
            for key in book.slots(scope, anchor):
                card = book.effective(key)
                if card["status"] not in ("ready", "pending", "disputed"):
                    continue
                if key[2] == "unknown":
                    unknown.add("disputed_current")
                elif key[2] <= today:
                    points.append((key[2], key, card))
            if not points:
                continue
            _, key, card = max(points, key=lambda p: p[0])
            if card["status"] == "disputed" and any(
                book.claims[c]["kind"] in ("state", "stop") for c in card["active"]
            ):
                findings["disputed_current"].add(("slot", *key[1:]))
            elif card["status"] == "pending":
                unknown.add("disputed_current")
        # Journal replay enforces a single current card per (scope, anchor, time).
        # Several independent confirmations of one card are not duplicate states.
    else:
        # Portable v1 has no scope for a standalone input gap; never expose the
        # whole-partition counter, even if it happens to be empty.
        unknown.add("pending_gaps")
        current = defaultdict(list)
        for rid, row in ledger.latest.items():
            if row["scope"] != scope:
                continue
            if row["status"] == "candidate":
                rev = row["revision"]
                while rev > 1 and ledger.records[rid, rev-1]["status"] == "candidate":
                    rev -= 1
                aged(("record", rid), ledger.records[rid, rev]["updated_at"])
            elif row["status"] != "retracted" and row["valid_from"] <= today:
                current[row["anchor"]].append(row)
        for anchor, rows in current.items():
            newest = max(r["valid_from"] for r in rows)
            active = [r for r in rows if r["valid_from"] == newest]
            options = {(r["kind"], r.get("value")) for r in active}
            key = ("slot", anchor, newest)
            if len(active) > 1 and any(r["kind"] == "state" for r in active):
                findings["duplicate_current"].add(key)
            if len(options) > 1 or any(r["status"] == "disputed" for r in active):
                findings["disputed_current"].add(key)
        # v1 source, pinned revision and decision pointers are verified on replay.
    return _report(findings, unknown)


def inspect_health(broker, session, *, scope, level, reference_day, candidate_age_days):
    """Inspect an explicit slice, not global health, a proposed fact or an action pin.

    A live processing role and ordinary mount permission are both required.
    Only an aggregate that passes the final access/ref check is delivered.
    """
    if (not name(scope) or type(level) is not str or level not in ORDER or
            not date_ok(reference_day) or type(candidate_age_days) is not int or candidate_age_days < 0):
        return {"status": "invalid_request"}
    with broker.lock:
        def allowed():
            return (broker._live(session, scope) and session.profile.process and
                    level in broker.stores and not broker._access(session, scope, level))
        try:
            if not allowed():
                return DENIED.copy()
            store = broker.stores[level]
            oid, view = pinned_snapshot(store.path)
            history = view.get("history", [])
            if view["level"] != level or len(history) < broker.floors.get(level, 0):
                return {"status": "unverified"}
            projection = None
            if not history or history[0]["request"]["policy"] == POLICY:
                _, ledger, book = read_snapshot(view)
                projection = broker._source_projection(session, {level: book}, scope)
                # A scope aggregate must not silently count (or imply zero
                # for) unavailable source material.
                if not projection.whole_scope(level):
                    return {"status": "unverified"}
            else:
                if broker._security_policy is not None:
                    return {"status": "unverified"}
                ledger, book = replay(view), None
            result = _scan(ledger, book, scope, date.fromisoformat(reference_day), candidate_age_days)
            if not still_published(store.path, oid):
                return {"status": "unverified"}
            if not allowed():
                return DENIED.copy()
            if projection is not None and not projection.remember({level: projection.sources(level)}):
                return {"status": "unverified"}
            # Required broker bookkeeping upon delivery, never persistent storage.
            session.taint = highest(session.taint, level)
            return result
        except (Invalid, OSError, UnicodeError):
            return {"status": "unverified"}
