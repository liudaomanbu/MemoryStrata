"""Provenance for an offline, original-receipt extraction audit."""

from collections import defaultdict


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
