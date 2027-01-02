"""Edit a state outside the journal. Only the trusted owner can accept an edit."""
from __future__ import annotations

import os
from pathlib import Path

from .book import name, text
from .ledger import effective_time
from .intake import _selected
from .git_bridge import pinned_snapshot, still_published
from .journal import parse, read_snapshot, stable
from .operator import _draft, _stamp
from .security import rank, screen
from .wire import Invalid, require, sha
from .workspace import locked


def _baseline(w, book, scope, anchor, day):
    require(name(anchor) and effective_time(day), "choose an anchor and its effective date")
    require(w.scope_active(scope)
            and book.owner_sources_visible(book.owner_anchor_sources(scope, anchor)),
            "draft source unavailable at current governance frontier")
    current = book.query(scope, anchor, day)
    require(current["status"] == "ready" and current["kind"] == "state"
            and current["from"] == day, "choose an accepted state at its exact boundary")
    review = _draft(w, book, "private", scope, anchor, day)
    meta = {"format": "state", "vault": w.identity, "scope": scope,
            "anchor": anchor, "day": day, "version": book.version, "baseline": review["ticket"]}
    return meta, current, review


def _stage(path, w, book, scope, anchor, day, *, oid):
    meta, current, _ = _baseline(w, book, scope, anchor, day)
    data = b"---\n"+stable(meta)+b"\n---\n"+current["value"].encode("utf-8")+b"\n"
    require(len(data) <= 262144 and rank(screen(current["value"])) <= rank("private"),
            "not suitable for a private text draft")
    require(w.scope_active(scope) and still_published(w.broker.stores["private"].path, oid)
            and book.owner_sources_visible(book.owner_anchor_sources(scope, anchor)),
            "draft source frontier changed")
    # This owner-only .md destination has no complete controlled-tier
    # storage route yet. Do not treat a private filesystem path as a grant.
    require(not w.security_enabled, "controlled draft storage route not integrated")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    return {"status": "staged", "anchor": anchor, "day": day, "version": book.version}


def _parse(raw):
    try:
        original = raw.decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("expected a UTF-8 draft") from exc
    lines = original.removeprefix("\ufeff").split("\n", 3)
    require(len(lines) == 4 and lines[0].rstrip("\r") == lines[2].rstrip("\r") == "---",
            "keep the original three header lines")
    header = lines[1].removesuffix("\r").encode("utf-8")
    meta = parse(header)
    require(type(meta) is dict and meta.keys() == {"format", "vault", "scope", "anchor", "day", "version", "baseline"}
            and meta["format"] == "state" and name(meta["anchor"]) and effective_time(meta["day"])
            and type(meta["version"]) is int and meta["version"] >= 0 and stable(meta) == header, "draft identity changed")
    body = lines[-1]
    fragment = body.removesuffix("\n").removesuffix("\r")
    value = fragment.replace("\r\n", "\n")
    require(text(value) and "\x00" not in value and "\r" not in value
            and all(not line.lstrip().startswith(("<<<<<<<", "=======", ">>>>>>>", "|||||||"))
                    for line in value.splitlines()), "empty draft or unresolved conflict")
    return original, header, meta, fragment, value


def edit(w, scope, path, *, anchor=None, day=None, reason=None, approve=None):
    """Stage, preview or confirm. A draft and its digest are never authentication."""
    path = Path(path)
    require(w.active() and w.config["levels"] == ["private"] and scope in w.config["scopes"],
            "requires an active private workspace")
    require(path.suffix.lower() == ".md" and not path.is_symlink() and w.root not in path.resolve().parents,
            "use a separate Markdown file outside the workspace")
    with locked(w.lockfile):
        store = w.broker.stores["private"]
        oid, publication = pinned_snapshot(store.path)
        _, _, book = read_snapshot(publication)

        def current_sources(roots):
            require(w.scope_active(scope) and still_published(store.path, oid)
                    and book.owner_sources_visible(roots), "draft source frontier changed")

        if anchor is not None or day is not None:
            require(reason is None and approve is None, "stage separately before reviewing")
            return _stage(path, w, book, scope, anchor, day, oid=oid)
        raw = _selected(path, w, 262144)
        original, header, meta, fragment, value = _parse(raw)
        require(text(reason) and rank(screen([original, reason])) <= rank("private"),
                "a non-sensitive correction reason is required")
        require((meta.get("vault"), meta.get("scope")) == (w.identity, scope), "not the selected workspace")
        anchor, day = meta.get("anchor"), meta.get("day")
        ticket = sha(stable([w.identity, scope, w.policy, sha(raw), reason]))
        require(approve is None or approve == ticket, "the reviewed text, reason or destination changed")
        src, cid, rid, uid = [prefix+ticket[:52] for prefix in ("edit-", "state-", "extract-", "review-")]
        if uid in book.events:
            current_sources({src} | book.owner_anchor_sources(scope, anchor))
            require(not w.security_enabled, "controlled draft destination not integrated")
            claim = book.claims.get(cid)
            recorded = book.events[uid]
            require(src in book.raw and claim is not None and recorded["op"] == "review" and recorded["scope"] == scope
                    and recorded["data"]["choose"] == cid and recorded["data"]["reason"] == reason
                    and claim["receipt"] == src and book.raw[src]["text"] == original,
                    "edit identity already used")
            return {"status": "already_recorded", "decision": uid, "receipt": src}
        expected, before, review = _baseline(w, book, scope, anchor, day)
        require(stable(expected) == header, "stale draft; stage a new file from the current state")
        require(value != before["value"].replace("\r\n", "\n"), "state did not change")
        current_sources(book.owner_anchor_sources(scope, anchor))
        require(not w.security_enabled, "controlled draft destination not integrated")
        if approve is None:
            return {"status": "preview", "scope": scope, "anchor": anchor, "from": day,
                    "until": before["until"], "timezone": before["timezone"], "reason": reason,
                    "before": before["value"], "after": value, "version": book.version,
                    "existing": review["claims"], "active": review["card"]["active"], "approve": ticket}
        claim = {"anchor": anchor, "id": cid, "grade": "direct", "fragment": fragment,
                 "when": day, "value": value}
        # Only inherit an explicit end. A later reality change is an independent boundary.
        if "until" in review["card"]:
            claim["until"] = review["card"]["until"]
        events = [
            _stamp(book, scope, src, "capture", {"origin": "owner", "edition": "state",
                   "text": original, "targets": [anchor], "timezone": before["timezone"]}),
            _stamp(book, scope, rid, "assess", {"receipt": src, "outcome": "ok", "claims": [claim]}),
            _stamp(book, scope, uid, "review", {"anchor": anchor, "when": day, "actor": "owner",
                   "reviewed": [c["id"] for c in review["claims"]]+[cid], "choose": cid, "reason": reason}),
        ]
        current_sources(book.owner_anchor_sources(scope, anchor))
    # The existing owner commit reacquires the same authority lock.  The
    # exact accepted version blocks any intervening governance append, and
    # the owner's existing active-policy check rejects a policy replacement.
    w.owner("private", events, expected=book.version)
    return {"status": "recorded", "decision": uid, "receipt": src}
