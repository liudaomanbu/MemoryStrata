"""Trusted administrative entry point, separate from all session tools."""
from __future__ import annotations

from . import git_bridge
from .book import POLICY, challenges, date_review_material, exact, name, owner_date_claim_id, text
from .ledger import effective_time, exact_effective
from .journal import read_snapshot, same_submission, stable
from .recall import Lexicon, Navigator, historical_urgent, review_queue, urgent_metadata, urgent_update
from .recovery import Kit
from .security import protected, utc
from .tasks import status
from .wire import DEFAULT_EDITION, Invalid, Reuse, Stale, encode, require, sha
from .workspace import Workspace, _local_route


_OWNER_READS = frozenset(("status", "receipt", "queue", "partial-review", "review",
                          "calibration", "history", "task", "review-update", "urgent-list",
                          "review-history", "owner-intake-prepare", "owner-intake-list",
                          "owner-intake-view"))


def _owner_visible(w, book, level, scope, roots, *, current=None, governance=None):
    if not w.security_enabled:
        return book.owner_sources_visible(roots, current=current, governance=governance)
    return (level == "private" and w.scope_active(scope)
            and book.owner_console_visible(w.security_policy, _local_route("", console=True),
                                           scope, roots, current=current))


def _owner_version_visible(w, book, level, scope, *, current=None):
    # Version, queue sequence numbers, rankings/cursors and progress can
    # disclose other events even when those events' bodies are filtered.
    # No new scoped-counter protocol: fail closed unless every contributor
    # to the existing global observation is independently displayable.
    full = book if current is None else current
    return (not w.security_enabled or
            _owner_visible(w, full, level, scope, set(full.events)))


def _receipt_governance_roots(book, roots):
    """Include governance identities exposed by an original receipt.

    Only receipt display uses these chronology references as additional
    route dependencies. Other Book projections keep their existing
    historical semantics.
    """
    pending, seen = list(roots), set()
    while pending:
        rid = pending.pop()
        if rid in seen:
            continue
        seen.add(rid)
        row = book.events.get(rid)
        require(row is not None, "unavailable receipt reference")
        op, data = row["op"], row["data"]
        if op in ("security-owner-turn", "security-consume"):
            frontier, epoch = data.get("governance_frontier"), data.get("policy_epoch")
            require(type(frontier) is str and bool(frontier)
                    and type(epoch) is str and bool(epoch), "invalid governance frontier")
            ref = frontier if frontier != epoch else None
        elif op == "security-governance":
            ref = data["previous"]
        else:
            continue
        if ref is not None:
            require(type(ref) is str and bool(ref)
                    and book.events.get(ref, {}).get("op") == "security-governance",
                    "unavailable governance reference")
            roots.add(ref)
            pending.append(ref)
    return roots


def _draft(w, book, level, scope, anchor, when):
    key = scope, anchor, when
    require(key in book.by_key, "no such review slot")
    require(_owner_version_visible(w, book, level, scope) and
            _owner_visible(w, book, level, scope, book.owner_anchor_sources(scope, anchor)),
            "review source unavailable at the current governance frontier")
    body = {"level": level, "scope": scope, "anchor": anchor, "when": when,
            "version": book.version, "policy": w.policy, "card": book.effective(key),
            "claims": [{k: v for k, v in c.items() if k != "key"}
                       for c in sorted(book.by_key[key], key=lambda x: x["id"])]}
    previous = book.reviews.get(key)
    if previous:
        # This is owner-only context: never copy a review reason into an
        # ordinary read, MCP response or the new receipt's evidence.
        decision = book.events[previous]["data"]
        body["prior_decision"] = {"id": previous, "reason": decision["reason"],
                                  "choose": decision["choose"], "reviewed": sorted(decision["reviewed"])}
    return {**body, "ticket": sha(stable(body))}


def _owner_nomination_draft(w, book, level, scope, anchor, when):
    """Admin-only display from one snapshot; all evidence, limited selection."""
    require(level == "private" and w.config["scopes"][scope] == level and w.scope_active(scope),
            "owner nomination review requires an active private scope")
    require(name(anchor) and (when == "unknown" or effective_time(when)),
            "owner nomination review needs a field and valid time")
    authority = w.owner_authority(scope)
    draft = _draft(w, book, level, scope, anchor, when)
    key = (scope, anchor, when)
    stage = "date" if when == "unknown" else "decide"
    active = set(draft["card"]["active"])
    selectable = active if book.needs_review(key) else set()
    if stage == "decide" and draft["card"]["status"] == "ready":
        # A current decision stays in force until a new explicit review.
        # Use the same challenges as queue.new_evidence, but never reopen
        # old choices or enable ordinary evidence in this owner-only entry.
        prior = draft.get("prior_decision")
        choice = book.claims.get(prior["choose"]) if prior else None
        if choice is not None:
            selectable = {row["id"] for row in book.unreviewed(key) if challenges(row, choice)} & active
    eligible = []
    for claim in draft["claims"]:
        cid, rid = claim["id"], claim["receipt"]
        if cid not in selectable or claim["direction"] != "for":
            continue
        raw = book.raw[rid]
        if stage == "date":
            event = book.events[claim["assessment"]]
            if ("owner_review" in raw and event["op"] == "owner-intake-review"
                    and event["data"]["choice"] == "nominate" and event["data"]["receipt"] == rid):
                eligible.append(cid)
        elif ("owner_source" in raw and book.events[rid]["op"] == "owner-intake-date"
              and owner_date_claim_id(rid) == cid):
            eligible.append(cid)
    require(eligible, "no active owner nomination for this review stage")
    require(w.scope_active(scope), "owner nomination scope changed; review again")
    body = {**draft, "stage": stage, "eligible": eligible}
    return {**body, "ticket": sha(stable(["owner-nomination-review", list(authority), body]))}, authority


def _owner_nomination_check(w, store, current, level, scope, data, when, selected, *, replay):
    version = data["guard_version"]
    require(type(version) is int and 0 <= version <= current.version, "invalid nomination review version")
    if not replay and version != current.version:
        raise Stale("nomination review publication changed; review again")
    book = current if version == current.version else store.read(version=version)
    require(_owner_version_visible(w, book, level, scope, current=current) and
            _owner_visible(w, book, level, scope, book.owner_anchor_sources(scope, data["anchor"]), current=current),
            "nomination source no longer available")
    draft, authority = _owner_nomination_draft(w, book, level, scope, data["anchor"], when)
    require(data["ticket"] == draft["ticket"] and selected in draft["eligible"],
            "wrong or stale owner nomination review ticket or choice")
    return draft, authority


def _stamp(book, scope, uid, op, data):
    old = book.events.get(uid)
    event = {"scope": scope, "id": uid, "op": op, "at": old["at"] if old else utc(), "data": data}
    if old and not same_submission(event, old):
        raise Reuse("owner request changed on retry")
    return event


def _date_candidate(w, store, book, level, scope, data):
    exact(data, "anchor claim when ticket reason", "guard_version")
    protected_review = "guard_version" in data
    anchor, cid, when, ticket, reason = (data[k] for k in ("anchor", "claim", "when", "ticket", "reason"))
    require(not protected(level) and name(anchor) and name(cid) and effective_time(when)
            and text(ticket) and text(reason) and len(reason) <= 4096,
            "verified date and reason required")
    pending = book.claims.get(cid)
    require(pending and pending["key"] == (scope, anchor, "unknown")
            and pending["kind"] in ("state", "stop", "pattern") and pending["direction"] == "for",
            "select an undated standing proposal in this scope")
    require(_owner_visible(w, book, level, scope, book.owner_anchor_sources(scope, anchor)),
            "date review source unavailable")
    raw = book.raw[pending["receipt"]]
    require(not raw.get("authority") and "attachment" not in raw, "owner text proposal required")
    identity = [w.identity, w.policy, level, scope, ticket]
    if protected_review:
        identity.append("owner-nomination-review")
    base = "date-"+sha(stable(identity))[:44]
    sourced = base+"-source"
    authority = None
    if protected_review:
        require("owner_review" in raw, "guarded date review needs a reserved nomination")
        _, authority = _owner_nomination_check(
            w, store, book, level, scope, data, "unknown", cid, replay=sourced in book.events)
    if "owner_review" in raw:
        payload = {k: data[k] for k in ("claim", "when", "reason")}
        event = _stamp(book, scope, sourced, "owner-intake-date", payload)
        result = {"receipt": sourced, "claim": owner_date_claim_id(sourced), "anchor": anchor, "when": when}
        if sourced in book.events:
            return {**result, "status": "already_dated"}
        if not protected_review:
            draft = _draft(w, book, level, scope, anchor, "unknown")
            require(ticket == draft["ticket"] and cid in draft["card"]["active"], "stale date review ticket")
        w.owner_reserved(level, event, expected=book.version, expected_authority=authority)
        return {**result, "status": "dated_candidate"}
    if w.security_enabled:
        return {"status": "unavailable"}
    proposal = base+"-claim"
    # Retain the source and cited wording. The newly checked date is the
    # operator's evidence, not something retroactively attributed to the
    # original source. The two receipts share one lineage, never two votes.
    material = date_review_material(pending, when, reason)
    require(len(material) <= 65536, "select a smaller complete quoted passage")
    capture = {"origin": "owner-date-review", "edition": DEFAULT_EDITION, "text": material, "targets": [anchor],
               "trace": raw.get("trace", pending["receipt"]), "timezone": book.zones[scope, anchor]}
    cited = {"id": proposal, "anchor": anchor, "when": when, "grade": "reported",
             "kind": pending["kind"],
             "fragment": material if exact_effective(when) else pending["fragment"]}
    if pending["kind"] != "stop":
        cited["value"] = pending["value"]
    assess = {"receipt": sourced, "outcome": "ok", "claims": [cited]}
    withdraw = {"actor": "owner", "claims": [cid], "reason": f"Effective date reviewed in {sourced}."}
    events = [_stamp(book, scope, eid, op, body) for eid, op, body in (
        (sourced, "capture", capture), (base+"-assessment", "assess", assess),
        (base+"-withdrawal", "withdraw", withdraw))]
    recorded = [e["id"] in book.events for e in events]
    result = {"receipt": sourced, "claim": proposal, "anchor": anchor, "when": when}
    if all(recorded):
        return {**result, "status": "already_dated"}
    require(not any(recorded), "incomplete date review identity")
    draft = _draft(w, book, level, scope, anchor, "unknown")
    require(ticket == draft["ticket"] and cid in draft["card"]["active"], "stale date review ticket")
    w.owner(level, events, expected=book.version)
    return {**result, "status": "dated_candidate"}


def _partial_draft(w, book, level, scope, receipt, anchor):
    require(level == "private" and name(receipt) and name(anchor), "partial review is private and scoped")
    queued = book.queue.get(receipt, {})
    raw = book.raw.get(receipt, {})
    require(queued and book.events[receipt]["scope"] == scope and anchor in raw["targets"]
            and anchor not in queued.get("partial_approved", []), "no such pending target")
    candidates = [row for row in queued.get("partial_candidates", []) if row["anchor"] == anchor]
    require(candidates, "no grounded candidates for this field")
    require(_owner_version_visible(w, book, level, scope) and
            _owner_visible(w, book, level, scope, book.owner_anchor_sources(scope, anchor) | {receipt}),
            "partial review source unavailable")
    body = {"receipt": receipt, "scope": scope, "anchor": anchor, "version": book.version,
            "policy": w.policy, "level": level, "candidates": candidates, "original": raw["text"],
            "remaining": sorted(set(raw["targets"]) - set(queued.get("partial_approved", []))),
            "other_blockers": book.other_pending_sources(scope, anchor, receipt),
            "current": [book.effective(key) for key in sorted(book.slots(scope, anchor))]}
    return {**body, "ticket": sha(stable([w.identity, "partial-review", body]))}


def _partial_decide(w, book, level, scope, data):
    if w.security_enabled:
        return {"status": "unavailable"}
    exact(data, "receipt anchor ticket choose when reason")
    rid, anchor, ticket, select, when, reason = (data[k] for k in
        ("receipt", "anchor", "ticket", "choose", "when", "reason"))
    require(level == "private" and all(name(x) for x in (rid, anchor, select))
            and text(ticket) and len(ticket) <= 128 and text(reason) and len(reason) <= 4096
            and effective_time(when), "explicit partial decision, date and review reason required")
    require(book.owner_sources_visible(book.owner_anchor_sources(scope, anchor) | {rid}),
            "partial review source no longer available")
    base = "partial-owner-"+sha(stable([w.identity, level, scope, ticket]))[:40]
    source, proposal, decision = base+"-source", base+"-claim", base+"-review"
    if decision in book.events:
        old = book.events[decision]["data"]
        require(old.get("partial_selection") == {"receipt": rid, "candidate": select}
                and all(old[k] == data[k] for k in ("anchor", "when", "reason")),
                "partial ticket already used for a different decision")
        return {"status": "already_recorded", "decision": decision}
    draft = _partial_draft(w, book, level, scope, rid, anchor)
    require(draft["ticket"] == ticket, "stale partial review ticket")
    candidate = next((row for row in draft["candidates"] if row["id"] == select), None)
    require(candidate and (candidate["when"] == when
                           or (candidate["when"] == "unknown" and not exact_effective(when))),
            "verify the effective date; do not alter a dated option")
    raw = book.raw[rid]
    capture = {"origin": "owner-partial-review", "edition": DEFAULT_EDITION, "targets": [anchor],
               "text": raw["text"], "trace": raw.get("trace", rid), "timezone": raw.get("timezone", "UTC")}
    cited = {**candidate, "id": proposal, "when": when}
    assess = {"receipt": source, "outcome": "ok", "claims": [cited]}
    review = {"anchor": anchor, "when": when, "choose": proposal, "reason": reason,
              "actor": "owner", "partial_selection": {"receipt": rid, "candidate": select},
              "reviewed": sorted([p["id"] for p in book.by_key.get((scope, anchor, when), [])] + [proposal])}
    events = [_stamp(book, scope, eid, op, body) for eid, op, body in (
        (source, "capture", capture), (base+"-assess", "assess", assess), (decision, "review", review))]
    w.owner(level, events, expected=book.version)
    return {"status": "recorded", "decision": decision}


def _review_update(w, store, level, scope, data):
    exact(data, "anchor when", "since")
    anchor, when = data["anchor"], data["when"]
    require(name(anchor) and (when == "unknown" or effective_time(when)),
            "urgent update requires one key and effective boundary")
    oid, snapshot = git_bridge.pinned_snapshot(store.path)
    _, head, current = read_snapshot(snapshot)
    if (not _owner_version_visible(w, current, level, scope) or
            not _owner_visible(w, current, level, scope, current.owner_anchor_sources(scope, anchor))):
        return {"status": "unavailable"}

    def cursor(version):
        prefix = snapshot["history"][version-1]["receipt"] if version else None
        return {"version": version, "digest": sha(stable([
            "urgent-update", w.identity, w.policy, level, scope, anchor, when,
            version, prefix]))}

    before = None
    if "since" in data:
        old = data["since"]
        exact(old, "version digest")
        version = old["version"]
        require(type(version) is int and 0 <= version <= head.version and old == cursor(version),
                "review cursor does not match this publication history or policy")
        before = current if version == head.version else read_snapshot(snapshot, version=version)[2]
        if not _owner_visible(w, before, level, scope, before.owner_anchor_sources(scope, anchor), current=current):
            return {"status": "unavailable"}
    result = urgent_update(before, current, scope, anchor, when)
    latest = cursor(head.version)
    require(git_bridge.still_published(store.path, oid) and w.active(),
            "refresh the workspace after a publication or policy change")
    return {"status": "urgent_update", "anchor": anchor, "when": when,
            **result, "cursor": latest}


def _urgent_list(w, store, level, scope, data):
    exact(data, "", "limit after")
    limit = data.get("limit", 25)
    require(type(limit) is int and 1 <= limit <= 100, "urgent page limit must be 1–100")
    oid, snapshot = git_bridge.pinned_snapshot(store.path)
    book = read_snapshot(snapshot)[2]
    if (not _owner_version_visible(w, book, level, scope) or
            not _owner_visible(w, book, level, scope, book.owner_scope_sources(scope))):
        return {"status": "unavailable"}

    def cursor(anchor, when):
        return {"anchor": anchor, "when": when, "digest": sha(stable([
            "urgent-list", w.identity, w.policy, level, scope, oid, anchor, when]))}

    after = "", ""
    if "after" in data:
        old = data["after"]
        exact(old, "anchor when digest")
        after = old["anchor"], old["when"]
        require(name(after[0]) and (after[1] == "unknown" or effective_time(after[1]))
                and old == cursor(*after), "urgent page cursor changed; start a new listing")
    items, more = urgent_metadata(book, scope, after, limit)
    next_page = cursor(items[-1]["anchor"], items[-1]["when"]) if more else None
    require(git_bridge.still_published(store.path, oid) and w.active(),
            "refresh the workspace after a publication or policy change")
    return {"status": "urgent_list", "version": book.version, "items": items, "next": next_page}


def _owner_intake_ticket(w, b, level, scope, rid):
    require(level == "private" and name(rid) and b.events.get(rid, {}).get("scope") == scope
            and b.queue.get(rid, {}).get("status") == "owner_review_pending",
            "no such pending owner-reserved receipt")
    require(_owner_version_visible(w, b, level, scope) and
            _owner_visible(w, b, level, scope, {rid}), "owner intake source unavailable")
    raw = b.raw[rid]
    require(w.active(), "workspace changed during owner review")
    basis = sha(encode(raw))
    return {"receipt": rid, "field": raw["targets"][0], "status": "owner_review_pending",
            "source": raw["text"], "draft": raw["owner_review"], "basis": basis,
            "ticket": sha(stable([w.identity, w.policy, level, scope, rid, b.version, basis]))}


def _owner_capture_basis(authority, level, scope, anchor, when, version):
    return {"when": when, "version": version, "proof": sha(stable([
        "owner-capture", list(authority), level, scope, anchor, when, version]))}


def _prepare_owner_capture(w, store, level, scope, data):
    exact(data, "anchor when")
    anchor, when = data["anchor"], data["when"]
    require(level == "private" and name(anchor) and effective_time(when),
            "private field and valid query time required")
    require(w.scope_active(scope), "owner intake scope changed")
    oid, snapshot = git_bridge.pinned_snapshot(store.path)
    book = read_snapshot(snapshot)[2]
    if w.security_enabled or not _owner_visible(w, book, level, scope, book.owner_anchor_sources(scope, anchor)):
        return {"status": "unavailable"}
    authority = w.owner_authority(scope)
    # Field status and version come from the same pinned publication.
    field = book.query(scope, anchor, when)
    if not git_bridge.still_published(store.path, oid) or not w.scope_active(scope):
        raise Stale("owner intake field changed; review again")
    return {"status": "owner_capture_prepared", "field": field,
            "basis": _owner_capture_basis(authority, level, scope, anchor, when, book.version)}


def _owner_intake(w, b, level, scope, op, data):
    require(level == "private", "owner-reserved intake is private-only")
    if op == "owner-intake-capture":
        if w.security_enabled:
            return {"status": "unavailable"}
        exact(data, "id anchor source value rationale", "expected_version basis")
        guarded = "basis" in data
        expected = data.get("expected_version", b.version)
        require(type(expected) is int and expected >= 0, "invalid expected version")
        if guarded:
            require("expected_version" not in data, "choose one owner intake precondition")
            supplied = data["basis"]
            exact(supplied, "when version proof")
            expected = supplied["version"]
            require(type(expected) is int and expected >= 0 and effective_time(supplied["when"]),
                    "invalid owner intake basis")
            authority = w.owner_authority(scope)
            if (not w.scope_active(scope) or supplied != _owner_capture_basis(
                    authority, level, scope, data["anchor"], supplied["when"], expected)):
                raise Stale("owner intake authority or field changed; review again")
        uid = data["id"]
        require(name(uid) and name(data["anchor"]) and text(data["source"])
                and len(data["source"]) <= 4096, "invalid reserved receipt")
        raw = {"origin": "owner-reserved", "edition": "owner-intake", "text": data["source"],
               "targets": [data["anchor"]],
               "owner_review": {"value": data["value"], "rationale": data["rationale"]}}
        if uid in b.raw and "owner_review" in b.raw[uid]:
            # Read the original optional zone on retries. A field may have
            # established its zone after this undated receipt was recorded.
            zone = b.raw[uid].get("timezone")
        else:
            zone = b.zones.get((scope, data["anchor"]))
        if zone is not None:
            raw["timezone"] = zone
        event = _stamp(b, scope, uid, "capture", raw)
        if uid in b.events:
            queued = uid in b.queue
            return {"status": "owner_review_pending" if queued else "already_reviewed", "receipt": uid}
        if expected != b.version:
            raise Stale("owner intake publication changed; review again")
        if guarded:
            w.owner_reserved(level, event, expected=expected, expected_authority=authority)
        else:
            w.owner_reserved(level, event, expected=expected)
        return {"status": "owner_review_pending", "receipt": uid}
    if op == "owner-intake-list":
        exact(data, "")
        require(w.active(), "workspace changed during owner review")
        return {"receipts": [{"receipt": rid, "field": b.raw[rid]["targets"][0]}
                             for rid, q in b.queue.items()
                             if q["status"] == "owner_review_pending" and b.events[rid]["scope"] == scope
                             and _owner_visible(w, b, level, scope, {rid})]}
    if op == "owner-intake-view":
        exact(data, "receipt")
        return _owner_intake_ticket(w, b, level, scope, data["receipt"])
    exact(data, "receipt ticket choice reason")
    rid = data["receipt"]
    require(name(rid) and text(data["ticket"]), "receipt and review ticket required")
    require(b.owner_sources_visible({rid}), "owner intake source no longer available")
    # One review per source ticket. Replaying identical reviewed bytes is a
    # read of its receipt, not another nomination or a way to edit scope.
    uid = "owner-intake-" + sha(stable([w.identity, level, scope, rid, data["ticket"]]))[:44]
    prior = b.events.get(uid)
    if prior:
        require(prior["op"] == "owner-intake-review" and prior["scope"] == scope
                and all(prior["data"][k] == data[k] for k in ("receipt", "choice", "reason")),
                "owner intake review changed on retry")
        return {"status": "already_reviewed", "receipt": rid, "review": uid}
    view = _owner_intake_ticket(w, b, level, scope, rid)
    require(data["ticket"] == view["ticket"], "stale owner intake review")
    payload = {k: data[k] for k in ("receipt", "choice", "reason")}
    payload["basis"] = view["basis"]
    w.owner_reserved(level, _stamp(b, scope, uid, "owner-intake-review", payload), expected=b.version)
    return {"status": "reviewed", "receipt": rid, "review": uid}


def operate(w: Workspace, scope, request):
    """Operator only. Never pass an arbitrary client payload to this function."""
    if (w.security_enabled and type(request) is dict and
            type(request.get("action")) is str and request["action"] in _OWNER_READS):
        try:
            return _operate(w, scope, request)
        except (Invalid, OSError, KeyError, TypeError, ValueError, AttributeError):
            # Missing, forbidden, stale and unverifiable selected items
            # have one outward answer; do not expose a lookup oracle.
            return {"status": "unavailable"}
    return _operate(w, scope, request)


def _operate(w: Workspace, scope, request):
    require(type(request) is dict and name(request.get("action")), "administrative action required")
    op = request["action"]
    data = {k: v for k, v in request.items() if k != "action"}
    if op == "config":
        exact(data, "")
        return {"policy": w.policy, "paused": w.state["paused"], "config": w.config}
    if op in ("configure", "pause", "resume"):
        exact(data, "policy config" if op == "configure" else "policy")
        require(data["policy"] == w.policy, "wrong policy version")
        new = w.change(cfg=data["config"]) if op == "configure" else w.change(paused=op == "pause")
        return {"policy": new.policy, "paused": new.state["paused"]}
    if op == "kit":
        exact(data, "path")
        Kit.create(data["path"], w)
        return {"status": "created"}
    if op == "backup":
        exact(data, "kit destination")
        return Kit(data["kit"]).backup(w, data["destination"])
    if op in ("quarantine-plan", "quarantine"):
        exact(data, "kit scopes target"+(" approve" if op == "quarantine" else ""))
        kit = Kit(data["kit"])
        if op == "quarantine-plan":
            return kit.plan(w, data["scopes"], data["target"])
        return kit.isolate(w, data["scopes"], data["target"], data["approve"])
    require(w.active() and scope in w.config["scopes"], "inactive workspace or scope")
    level = data.pop("level", w.config["scopes"][scope])
    require(level in w.paths, "unknown partition")
    store = w.broker.stores[level]
    if w.security_enabled and op in ("submit", "partial-decide"):
        return {"status": "unavailable"}
    if op == "owner-intake-prepare":
        return _prepare_owner_capture(w, store, level, scope, data)
    if op == "review-update":
        return _review_update(w, store, level, scope, data)
    if op == "urgent-list":
        return _urgent_list(w, store, level, scope, data)
    if op == "review-history":
        exact(data, "anchor when version")
        require(name(data["anchor"]) and effective_time(data["when"])
                and type(data["version"]) is int and data["version"] >= 0,
                "historical review requires one key and published version")
        oid, snapshot = git_bridge.pinned_snapshot(store.path)
        current = read_snapshot(snapshot)[2]
        b = read_snapshot(snapshot, version=data["version"])[2]
        if (not _owner_version_visible(w, b, level, scope, current=current) or
                not _owner_visible(w, b, level, scope, b.owner_anchor_sources(scope, data["anchor"]),
                                   current=current, governance=b.version)):
            return {"status": "unavailable"}
        urgent = historical_urgent(b, scope, data["anchor"], data["when"])
        require(w.active() and git_bridge.still_published(store.path, oid),
                "workspace or authority changed during historical replay")
        return {"status": "history", "version": b.version, "urgent": urgent}
    # Only the explicitly scoped read/review branches need an added
    # publication check. Do not change ordinary submit/withdraw/index.
    guarded_reads = {"owner-intake-list", "owner-intake-view", "receipt", "queue",
                     "partial-review", "review", "calibration", "task"}
    if w.security_enabled:
        guarded_reads.add("status")
    if op in guarded_reads:
        read_oid, read_package = git_bridge.pinned_snapshot(store.path)
        b = read_snapshot(read_package)[2]
    else:
        b = store.read()

    def checked_reply(value):
        return (value if w.scope_active(scope) and git_bridge.still_published(store.path, read_oid)
                else {"status": "unavailable"})

    if op in ("owner-intake-capture", "owner-intake-list", "owner-intake-view", "owner-intake-review"):
        result = _owner_intake(w, b, level, scope, op, data)
        return checked_reply(result) if op in guarded_reads else result
    if op == "status":
        exact(data, "")
        if not _owner_version_visible(w, b, level, scope):
            return {"status": "unavailable"}
        result = {"scope": scope, "level": level, "version": b.version, "policy": w.policy,
                  "policy_version": POLICY, "authority": "markdown-git",
                  "progress": b.progress(), "tasks": sum(k[0] == scope for k in b.tasks)}
        return checked_reply(result) if w.security_enabled else result
    if op == "submit":
        exact(data, "events expected")
        require(type(data["events"]) is list and data["events"], "event list required")
        events = []
        for item in data["events"]:
            exact(item, "id op data")
            events.append(_stamp(b, scope, item["id"], item["op"], item["data"]))
        return {"receipts": w.owner(level, events, expected=data["expected"])}
    if op == "receipt":
        exact(data, "id")
        uid = data["id"]
        require(uid in b.events and b.events[uid]["scope"] == scope, "unknown source")
        roots = {uid}
        if w.security_enabled:
            # The full receipt exposes these reference identities even
            # where they are chronology rather than content dependencies.
            admission = b.events[uid].get("admission")
            if admission is not None:
                roots.update(admission["after"])
                # The returned original includes a *global* acceptance
                # position, not a count scoped to this binding, route or
                # tier. Every earlier row contributes to that observation.
                # The pinned Book is in authoritative acceptance order;
                # verify the exact boundary and the current route for the
                # entire disclosed prefix, without touching the original.
                position = admission["acceptance_position"]
                require(type(position) is int and 1 <= position <= b.version,
                        "invalid acceptance position")
                prefix = tuple(b.events)[:position]
                require(len(prefix) == position and prefix[-1] == uid,
                        "invalid acceptance prefix")
                roots.update(prefix)
            _receipt_governance_roots(b, roots)
        if uid not in b.raw and b.events[uid]["op"] not in (
                "security-observe", "security-owner-turn", "security-governance", "security-consume"):
            # A non-source event can contain embedded claim/decision material.
            # Until its own complete dependency closure is explicit, never
            # allow it to revive an unavailable scope original.
            roots.update(b.owner_scope_sources(scope))
        if not _owner_visible(w, b, level, scope, roots):
            return {"status": "unavailable"}
        return checked_reply(b.events[uid])
    if op == "queue":
        exact(data, "", "focus quota ignored ranking alternate")
        if (not _owner_version_visible(w, b, level, scope) or
                not _owner_visible(w, b, level, scope, b.owner_scope_sources(scope))):
            return {"status": "unavailable"}
        cards = review_queue(b, scope, **data)
        cards["spotchecks"] = [info for rid, info in b.spotchecks.items()
                              if b.events[rid]["scope"] == scope and info["outcome"] != "consistent"]
        cards["pending"] = [{"receipt": uid, **info} for uid, info in b.queue.items()
                            if b.events[uid]["scope"] == scope]
        cards["candidates"] = [{"anchor": k[1], "when": k[2]} for k, c in b.cards.items()
                               if k[0] == scope and c["status"] == "candidate" and b.needs_review(k)]
        # Low-authority corrections do not automatically undo human
        # confirmation, but the reviewer still needs a way to discover them.
        cards["new_evidence"] = []
        for k, uid in sorted(b.reviews.items()):
            if k[0] != scope or b.effective(k)["status"] != "ready":
                continue
            old = b.events[uid]["data"]
            if old["choose"] is None:
                continue  # A distinct automatic result has no human choice.
            choice = b.claims[old["choose"]]
            if any(challenges(c, choice) for c in b.unreviewed(k)):
                cards["new_evidence"].append({"anchor": k[1], "when": k[2]})
        return checked_reply(cards)
    if op == "partial-review":
        exact(data, "receipt anchor")
        return checked_reply(_partial_draft(w, b, level, scope, **data))
    if op == "partial-decide":
        return _partial_decide(w, b, level, scope, data)
    if op == "review":
        exact(data, "anchor when", "owner_nomination")
        if "owner_nomination" in data:
            require(data["owner_nomination"] is True, "choose the owner nomination review explicitly")
            draft, _ = _owner_nomination_draft(w, b, level, scope, data["anchor"], data["when"])
            return checked_reply(draft)
        return checked_reply(_draft(w, b, level, scope, **data))
    if op == "date-candidate":
        return _date_candidate(w, store, b, level, scope, data)
    if op == "decide":
        exact(data, "anchor when ticket choose reason", "guard_version")
        require(b.owner_sources_visible(b.owner_anchor_sources(scope, data["anchor"])),
                "review source no longer available")
        require(text(data["ticket"]) and text(data["reason"]), "confirmation required")
        protected_review = "guard_version" in data
        identity = [w.identity, level, scope, data["ticket"]]
        if protected_review:
            require(effective_time(data["when"]) and name(data["choose"]),
                    "choose an explicitly dated nomination")
            identity.append("owner-nomination-review")
        uid = "d-" + sha(stable(identity))[:52]
        authority = None
        if protected_review:
            draft, authority = _owner_nomination_check(
                w, store, b, level, scope, data, data["when"], data["choose"], replay=uid in b.events)
        if uid in b.events:
            used = b.events[uid]
            require(used["op"] == "review" and all(
                used["data"][k] == data[k] for k in ("anchor", "when", "choose", "reason")),
                "ticket already used for another decision")
            return {"status": "already_recorded", "decision": uid}
        if not protected_review:
            draft = _draft(w, b, level, scope, data["anchor"], data["when"])
            require(data["ticket"] == draft["ticket"], "stale review ticket")
        spec = {**{k: data[k] for k in ("anchor", "when", "choose", "reason")},
                "actor": "owner", "reviewed": [c["id"] for c in draft["claims"]]}
        event = _stamp(b, scope, uid, "review", spec)
        if protected_review:
            w.owner(level, [event], expected=b.version, expected_authority=authority)
        else:
            w.owner(level, [event], expected=b.version)
        return {"status": "recorded", "decision": uid}
    if op == "withdraw":
        exact(data, "id claims reason expected")
        event = _stamp(b, scope, data["id"], "withdraw", {
            "actor": "owner", "reason": data["reason"], "claims": data["claims"]})
        return {"receipt": w.owner(level, [event], expected=data["expected"])[0]}
    if op == "calibration":
        exact(data, "anchor")
        field = scope, data["anchor"]
        require(field in b.models, "not calibrated")
        if (not _owner_version_visible(w, b, level, scope) or
                not _owner_visible(w, b, level, scope, b.owner_anchor_sources(scope, data["anchor"]))):
            return {"status": "unavailable"}
        return checked_reply({"parameters": b.parameters[field], **b.models[field].report()})
    if op == "history":
        exact(data, "anchor", "version known_at")
        oid, snapshot = git_bridge.pinned_snapshot(store.path)
        current = read_snapshot(snapshot)[2]
        cut = read_snapshot(snapshot, version=data.get("version"), known_at=data.get("known_at"))[2]
        key = scope, data["anchor"]
        if (not _owner_version_visible(w, cut, level, scope, current=current) or
                not _owner_visible(w, cut, level, scope, cut.owner_anchor_sources(scope, key[1]),
                                   current=current, governance=cut.version)):
            return {"status": "unavailable"}
        require(w.active() and git_bridge.still_published(store.path, oid),
                "workspace or authority changed during historical replay")
        return {"version": cut.version, "timeline": [cut.effective(k) for k in sorted(cut.cards) if k[:2] == key],
                "transitions": [t for t in cut.transitions if tuple(t["key"][:2]) == key]}
    if op == "task":
        exact(data, "task day")
        row = b.tasks.get((scope, data["task"]))
        if w.security_enabled:
            # Existing task events do not carry independently classified
            # control provenance; a task ID or physical private is not proof.
            return {"status": "unavailable"}
        if row and any(not b.owner_sources_visible(b.owner_anchor_sources(scope, anchor))
                       for anchor in row["requirements"]):
            return {"status": "unavailable"}
        return checked_reply(status(b, scope, data["task"], data["day"]))
    if op == "index":
        exact(data, "profile day")
        require(not protected(level), "restricted disk index not enabled")
        session = w.issue(data["profile"])
        try:
            require(not any(protected(part) and not w.broker._access(session, scope, part) for part in w.paths),
                    "do not build high-level disk indexes")
            index = Lexicon(w.root/"cache"/(sha(stable([w.policy, data["profile"], scope]))+".sqlite"))
            answer = Navigator(w.broker).recall(session, scope, data["day"], index=index, build=True)
            require(answer["status"] == "selected" and index.path.is_file(), "new index unavailable")
            return {"status": "built", "disposable": True}
        finally:
            w.broker.revoke(session)
    raise ValueError("unsupported owner action")
