"""Provenance for an offline, original-receipt extraction audit."""

from collections import defaultdict


MODEL_RUN_FORMAT = "model-run-proof"


def review_projections(book):
    """Derived operator copies are later decisions, not original extraction inputs."""
    return {
        book.claims[event["data"]["choose"]]["receipt"]
        for event in book.events.values()
        if event["op"] == "review" and event["data"].get("partial_selection") is not None
    }


def proposals_by_original(book, projections):
    """Report proposals as recorded, not as revised by a later field review.

    The verified assessment events carry the original date and literal quote.
    Queue state vanishes on settlement, and an operator's reviewed copy has
    a new receipt and can supply a date the original assessor left unknown.
    """
    formal, staged = defaultdict(list), defaultdict(list)
    for claim in book.claims.values():
        receipt = claim["receipt"]
        if receipt not in projections:
            formal[receipt].append(claim)
    for event in book.events.values():
        if event["op"] != "assess":
            continue
        data = event["data"]
        if data["outcome"] == "partial":
            staged[data["receipt"]].extend(
                {"kind": "state", "direction": "for", **claim} for claim in data["claims"]
            )
    return formal, staged



def model_proposals(workspace, scope, book, stamp, proof):
    """Score only immutable assessment events from a trusted frozen Worker run."""
    from .book import exact, name
    from .journal import stable
    from .wire import require, sha

    exact(proof, "format workspace scope snapshot assessments model review_undated")
    require(name(proof["model"]) and type(proof["review_undated"]) is bool, "invalid model lane")
    require(proof["format"] == MODEL_RUN_FORMAT, "unsupported model audit proof format")
    require(proof["workspace"] == workspace.identity and
            proof["scope"] == scope and proof["snapshot"] == stamp["private"],
            "model audit proof does not match this pre-review snapshot")
    entries = proof["assessments"]
    require(type(entries) is list and 0 < len(entries) <= 50, "invalid model assessment inventory")
    formal, staged = defaultdict(list), defaultdict(list)
    observed = set()
    for row in entries:
        exact(row, "event sha256")
        uid = row["event"]
        require(name(uid) and uid in book.events, "unavailable model assessment")
        ev = book.events[uid]
        require(ev["op"] == "assess" and ev["scope"] == scope and row["sha256"] == sha(stable(ev)),
                "model assessment binding changed")
        rid, outcome = ev["data"]["receipt"], ev["data"]["outcome"]
        require(rid not in observed and rid in book.raw and book.events[rid]["scope"] == scope,
                "non-original or repeated model assessment")
        observed.add(rid)
        rows = formal if outcome == "ok" else staged
        if outcome in ("ok","partial"):
            rows[rid].extend({"kind":"state","direction":"for",**claim}
                             for claim in ev["data"]["claims"])
    return formal, staged, observed
