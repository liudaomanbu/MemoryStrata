"""The operator's default store: one verified, immutable Markdown/Git head.

A revision number is portable; the physical commit guards the final swap.
This is NOT the API to expose to an untrusted writer.
"""
from pathlib import Path

from . import git_bridge as bridge
from .ledger import attachment, empty, package, replay, unpackage
from .wire import PROJECT_POLICY, Invalid, Stale, canonical, require, sha


def default_path():
    # Never automatically place data in the project checkout.
    return Path.home() / ".memorystrata.git"


def _require_ordinary_restore(snapshot):
    # The generic portable adapter cannot turn imported security metadata
    # into local authority. An authenticated historical digest does not prove
    # current revocations, consumed turns or the latest erasure frontier.
    from .journal import parse
    from .security import has_security_originals
    for item in snapshot.get("history", []):
        request = item["request"]
        if request["policy"] != PROJECT_POLICY:
            continue
        sources = request["sources"]
        require(len(sources) == 1, "invalid project restore history")
        event = parse(attachment(sources[0]))
        require(not has_security_originals([event]),
                "security frontier unverified; preserve backup in isolation")


def initialize(path, level="private", *, snapshot=None):
    if snapshot is not None:
        _require_ordinary_restore(snapshot)
    bridge.import_git(path, package(empty(level) if snapshot is None else snapshot))


def load(path):
    s = unpackage(bridge.export_git(path))
    return s, replay(s)


def export(path):
    return bridge.export_git(path)


def restore(path, payload):
    s = unpackage(payload)
    _require_ordinary_restore(s)
    bridge.import_git(path, payload)
    return {"published": len(s.get("history", [])), "level": s["level"]}


def migrate(old_db, path):
    """Read an explicit legacy source once; never edit or shadow it."""
    from . import storage
    payload = storage.export(old_db)
    result = restore(path, payload)
    require(export(path) == payload, "migration verification failed")
    return {**result, "authority": "markdown-git", "sha256": sha(payload)}


def commit(path, request):
    m = canonical(request, "mutation")
    oid, payload = bridge.pinned_git(path)
    s = unpackage(payload)
    head = replay(s)
    prior = head.matches(m)
    if prior is not None:
        return prior
    ack = head.append(m)
    s.setdefault("history", []).append({"request": m, "receipt": ack})
    try:
        bridge._publish_git(path, s, oid)
    except Invalid:
        # Never repeat the operation on a different base. This also handles
        # loss of the final Git response when publication actually succeeded.
        current, now = bridge.pinned_git(path)
        if current == oid:
            raise
        existing = replay(unpackage(now)).matches(m)
        if existing is None:
            raise Stale("published head changed; refresh and review before retry") from None
        return existing
    return ack
