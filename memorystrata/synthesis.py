"""On-demand synthesis inside the existing trusted owner and broker boundaries.

Lineage, journal publication and session permissions remain authoritative. A
Markdown body is a view, not a fact, an instruction or a recheckable pin.
"""
from contextlib import contextmanager
from copy import deepcopy

from .book import name, names, text
from .journal import stable
from .ledger import synthesis_inputs
from .security import DENIED, PENDING, highest, protected, rank, screen
from .wire import Invalid, require
from .workspace import locked


# Only explicit prose is given these additional authoring bounds. The original
# deterministic excerpt path retains its existing journal/transport limits.
MAX_MARKDOWN_BYTES = 65536
MAX_FOOTNOTE_BYTES = 4096
FOOTNOTE_HEADING = "\n\n---\n\n### 修订注脚\n\n"


def _selected(defaults, stores, scope, level):
    require(name(scope) and scope in defaults, "unknown synthesis scope")
    selected = defaults[scope] if level is None else level
    require(type(selected) is str and selected in stores
            and rank(selected) >= rank(defaults[scope]), "invalid synthesis partition")
    return selected


def _other_levels(books, scope, selected):
    """Only the trusted mediator sees this inventory; no bodies are returned.

    A page is a scope summary, not a point lookup. Without a verified
    cross-partition dependency plan we cannot exclude another partition's
    same-scope evidence from its coverage. Do not manufacture a lower view.
    """
    return [level for level, book in books.items() if level != selected and (
        any(book.events[rid]["scope"] == scope for rid in book.raw)
        or any(key[0] == scope for key in book.by_key)
        or any(key[0] == scope for key in book.patterns)
        or any(key[0] == scope for key in book.syntheses))]


@contextmanager
def _pinned(workspace, scope, expected, level):
    require(type(expected) is int and expected >= 0,
            "explicit scope and published version required")
    gate = workspace.broker
    selected = _selected(gate.defaults, gate.stores, scope, level)
    require(not protected(selected) or gate.admitted, "partition is not admitted")
    # Existing owner interface remains a trusted control-plane operation,
    # never handed out to a session.
    with locked(workspace.lockfile), gate.lock:
        require(workspace.scope_active(scope), "inactive scope")
        proof = {}
        books, stamp = gate._snapshot(proof=proof)
        book = books[selected]
        # A trusted human's read is not permission to revive a cleared
        # original. Use the current full authority (not an old cutoff).
        index = book.security_history.view(accepted=book.version, governance=book.version)
        roots = [rid for rid in book.raw if book.events[rid]["scope"] == scope]
        present = all((rid not in book.security_history.admissions or
                       index.get(rid, {}).get("status") == "admitted") for rid in roots)
        if gate._security_policy is not None:
            # Existing synthesis records have no independently declared
            # logical tier. Do not infer one from shared physical storage.
            present = False
        yield (book if present and book.version == expected and not _other_levels(books, scope, selected)
               else None), selected
        require(workspace.scope_active(scope) and gate._revalidate_request(stamp, proof),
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


def _checked_markdown(value, level, limit):
    require(text(value), "nonempty Markdown text required")
    try:
        byte_count = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise Invalid("invalid Markdown text") from exc
    require(byte_count <= limit and all(c in "\t\r\n" or ord(c) >= 32 and ord(c) != 127
                                       for c in value), "invalid or oversized Markdown text")
    require(rank(screen(value)) <= rank(level), "requires a higher partition")
    return value


def _markdown(body, footnote, level):
    body = _checked_markdown(body, level, MAX_MARKDOWN_BYTES)
    if footnote is not None:
        note = _checked_markdown(footnote, level, MAX_FOOTNOTE_BYTES)
        body += FOOTNOTE_HEADING + note
        # Preserve the on-disk event schema and screen the exact joined text.
        _checked_markdown(body, level, MAX_MARKDOWN_BYTES)
    return body


def _disputed(book, scope, page):
    # A warning is not a newly accepted citation. Check only direct pointers
    # in this already published page, never return competing values or IDs.
    row = book.syntheses.get((scope, page))
    if row is None:
        return False
    for ref in row["upstream"]:
        if ref["kind"] == "pattern":
            if book.pattern_view(scope, ref["id"])["status"] == "disputed":
                return True
        elif ref["kind"] in ("state", "event"):
            claim = book.claims.get(ref["id"])
            if claim and claim["key"][0] == scope and book.effective(claim["key"])["status"] == "disputed":
                return True
    return False


def read_page(workspace, scope, page, *, expected, level=None):
    """Trusted owner read at the required version, never a stale body."""
    require(name(page), "invalid page")
    with _pinned(workspace, scope, expected, level) as (book, _):
        return PENDING.copy() if book is None else book.synthesis_view(scope, page)


def prepare_page(workspace, scope, page, *, expected, revision, upstream, navigation=(),
                 body=None, footnote=None, level=None):
    """Produce a preview and explicit project admin/submit request, not a write.

    The default remains canonical JSON of direct cited material. Only the
    trusted owner may provide Markdown prose; structural citations and a
    local shape screen do not prove semantic fidelity or declassification.
    """
    require(name(page) and name(revision), "invalid page or revision")
    require(isinstance(navigation, (list, tuple)) and names(list(navigation)), "invalid navigation")
    require(footnote is None or body is not None, "a revision footnote needs a Markdown body")
    links = sorted(navigation)
    with _pinned(workspace, scope, expected, level) as (book, selected):
        if book is None or book._coverage(scope) is None:
            return PENDING.copy()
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
                return PENDING.copy()
            raise
        refs = sorted(deepcopy(upstream), key=lambda r: (r["kind"], r["id"]))
        rendered = (stable([_excerpt(book, scope, r) for r in refs]).decode("utf-8")
                    if body is None else _markdown(body, footnote, selected))
        data = {"page": page, "previous": old["revision"] if old else None, "upstream": refs,
                "body": rendered, "navigation": links}
        if body is not None:
            require(rank(screen(data)) <= rank(selected), "requires a higher partition")
        item = {"id": revision, "op": "synthesis-revision", "data": data}
        request = {"action": "submit", "events": [item], "expected": expected}
        if selected != workspace.config["scopes"][scope]:
            request["level"] = selected
        return {"status": "prepared", "scope": scope, "version": expected,
                "covered_through": book._coverage(scope), "request": request}


def read_authorized_page(broker, session, *, scope, page):
    """Read a named view inside a trusted mediator; never expose broker objects.

    A page may contain verbatim originals, including a default extract or
    owner-authored Markdown. Retain the existing raw-reading role guard.
    No owner operations, policy changes, pin or invocation is produced.
    """
    with broker.lock:
        if (not name(scope) or not name(page) or not broker._live(session, scope)
                or not session.profile.raw_access):
            return DENIED.copy()
        default = broker.defaults[scope]
        denied = broker._access(session, scope, default)
        if denied:
            return denied
        try:
            proof = {}
            books, stamp = broker._snapshot(proof=proof)
            # Exact named lookup only, not enumeration to the session. A more
            # protected same-name page cannot silently fall back to a low copy.
            candidates = [level for level, book in books.items()
                          if rank(level) >= rank(default) and (scope, page) in book.syntheses]
            selected = highest(default, *candidates)
            other = _other_levels(books, scope, selected)

            def access():
                for level in sorted({default, selected, *other}, key=rank, reverse=True):
                    denied = broker._access(session, scope, level)
                    if denied:
                        return denied
                return None

            before = access()
            # Do not compute a page body for any access-denied or mixed scope.
            result = PENDING.copy()
            projection = None
            roots = set()
            if before is None and not other:
                book = books[selected]
                projection = broker._source_projection(session, books, scope)
                # Coverage and navigation depend on all same-scope originals,
                # not just the convenient surviving citations.
                roots = projection.sources(selected)
                row = book.syntheses.get((scope, page))
                if row:
                    for ref in row["upstream"]:
                        ident, kind = ref["id"], ref["kind"]
                        if kind == "source":
                            roots.add(ident)
                        elif kind in ("state", "event"):
                            claim = book.claims.get(ident)
                            if not claim or claim["key"][0] != scope:
                                return PENDING.copy()
                            roots.add(claim["receipt"])
                            roots.update(projection.anchor_sources(selected, claim["key"][1]))
                        elif kind == "pattern":
                            versions = book.patterns.get((scope, ident))
                            if not versions:
                                return PENDING.copy()
                            pattern = versions[-1]
                            fields = pattern["fields"]
                            roots.add(pattern["basis"]["receipt"])
                            roots.add(fields["statement"]["receipt"])
                            roots.update(r["receipt"] for k in ("conditions", "exceptions") for r in fields[k])
                            if pattern["rule_claim"] is not None:
                                claim = book.claims.get(pattern["rule_claim"])
                                if not claim:
                                    return PENDING.copy()
                                roots.add(claim["receipt"])
                                roots.update(projection.anchor_sources(selected, claim["key"][1]))
                # The existing page itself has no new explicit logical
                # tier. Its content cannot inherit permission from roots.
                if broker._security_policy is not None or not projection.permits(selected, roots):
                    return DENIED.copy()
                result = book.synthesis_view(scope, page)
                if result["status"] == "pending" and _disputed(book, scope, page):
                    result = {**PENDING, "warning": "disputed"}
                if result["status"] == "ready":
                    require(rank(screen(result)) <= rank(selected), "classification mismatch")
            if (not broker._revalidate_request(stamp, proof)
                    or not broker._live(session, scope)):
                return PENDING.copy()
            if not session.profile.raw_access:
                return DENIED.copy()
            denied = access()
            if denied:
                return denied
            if before:
                # A new grant cannot turn an unchecked read into a response.
                return PENDING.copy()
            if projection is not None and not projection.remember({selected: roots}):
                return DENIED.copy()
            if result["status"] == "ready":
                session.taint = highest(session.taint, selected)
                return {**result, "level": selected, "untrusted": True, "view_only": True}
            if result.get("warning") == "disputed":
                session.taint = highest(session.taint, selected)
            return result
        except (OSError, Invalid, UnicodeError):
            return PENDING.copy()
