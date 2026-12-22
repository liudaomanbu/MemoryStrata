"""On-demand, extractive synthesis for an already trusted local workspace owner.

Not a model-facing read tool. Never accepts prose, executes a citation, writes
the ledger, or reads a previous page body when preparing its successor.
"""
from contextlib import contextmanager
from copy import deepcopy

from .book import name, names
from .journal import stable
from .ledger import synthesis_inputs
from .wire import Invalid, require
from .workspace import locked


@contextmanager
def _pinned(workspace, scope, expected):
    require(name(scope) and type(expected) is int and expected >= 0,
            "explicit scope and published version required")
    # Mixed partitions need authorized consolidation, not a private-only view.
    require(workspace.config["levels"] == ["private"]
            and workspace.config["scopes"].get(scope) == "private", "unsupported workspace or scope")
    with locked(workspace.lockfile):
        require(workspace.scope_active(scope), "inactive scope")
        books, stamp = workspace.broker._snapshot()
        book = books["private"]
        yield book if book.version == expected else None
        require(workspace.scope_active(scope) and workspace.broker._current(stamp),
                "workspace changed; discard the result")


def _excerpt(book, scope, ref):
    kind, uid = ref["kind"], ref["id"]
    if kind == "source":
        return {**ref, "text": book._original(scope, uid)["text"]}
    if kind == "pattern":
        return {**ref, **book.pattern_view(scope, uid)["fields"]}
    claim = book.claims[uid]
    entry = {**ref, **{k: claim[k] for k in ("receipt", "anchor", "when", "value",
                                              "direction", "fragment")}}
    card = book.effective(claim["key"])
    if "until" in card:
        entry["until"] = card["until"]
    return entry


def read_page(workspace, scope, page, *, expected):
    """Read the current page at the required version, never a stale body."""
    require(name(page), "invalid page")
    with _pinned(workspace, scope, expected) as book:
        return {"status": "pending"} if book is None else book.synthesis_view(scope, page)


def prepare_page(workspace, scope, page, *, expected, revision, upstream, navigation=()):
    """Produce a preview and an explicit project admin/submit request, not a write.

    Inputs are direct typed references. The returned body is canonical JSON
    containing only cited material; it is not an interpretation or new fact.
    """
    require(name(page) and name(revision), "invalid page or revision")
    require(isinstance(navigation, (list, tuple)) and names(list(navigation)), "invalid navigation")
    links = sorted(navigation)
    with _pinned(workspace, scope, expected) as book:
        if book is None or book._coverage(scope) is None:
            return {"status": "pending"}
        require(revision not in book.events, "revision identity is already in use")
        require(all((scope, p) in book.syntheses for p in links), "unavailable navigation target")
        old = book.syntheses.get((scope, page))
        try:
            synthesis_inputs(book, scope, upstream)
        except Invalid:
            # A previously accepted input can be demoted without a new capture.
            # Never return the old text or an otherwise submittable draft then.
            if (old and type(upstream) is list and len(upstream) == len(old["upstream"])
                    and all(r in upstream for r in old["upstream"])):
                return {"status": "pending"}
            raise
        refs = sorted(deepcopy(upstream), key=lambda r: (r["kind"], r["id"]))
        body = stable([_excerpt(book, scope, r) for r in refs]).decode("utf-8")
        data = {"page": page, "previous": old["revision"] if old else None, "upstream": refs,
                "body": body, "navigation": links}
        item = {"id": revision, "op": "synthesis-revision", "data": data}
        return {"status": "prepared", "scope": scope, "version": expected,
                "covered_through": book._coverage(scope),
                "request": {"action": "submit", "events": [item], "expected": expected}}
