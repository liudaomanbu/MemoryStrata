"""A synthetic, read-only, application boundary, not a Python/OS sandbox.

The host is trusted to supply routes and issue grants. Give the reader facade
to a narrow query adapter, never this controller or arbitrary Python code.
There is no identity proof, remote service, encryption, or genuine file ACL.
"""
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from threading import Lock
from types import MappingProxyType

from . import storage
from .ledger import day, ids, instant, replay
from .wire import LEVELS, Invalid, require


def _status(name):
    return {"status": name}


@dataclass(frozen=True, slots=True)
class _Grant:
    scopes: frozenset[str]
    levels: frozenset[str]


class Reader:
    """A narrow facade for the trusted host's synthetic session tests."""

    def __init__(self, gate, token):
        self._gate, self._token = gate, token

    def query(self, *, scope, anchor, valid_at, version=None, known_at=None):
        return self._gate._query(self._token, scope, anchor, valid_at, version, known_at)

    def submit(self, *, scope, operation):
        # There is deliberately no writer privilege or direct storage method
        # on the facade, including for an otherwise allowed scope.
        return _status("denied")


class Gate:
    """Host-only controller over an explicit catalogue and separate ledgers.

    A route designates the single required partition for its synthetic anchor.
    The controller deliberately has no fallback to a lower partition. This
    prototype does not discover dependencies or reconcile two fact timelines.
    """

    def __init__(self, *, routes, stores, minimum_versions=None):
        require(all(
            type(key) is tuple and len(key) == 2
            and all(type(part) is str for part in key) and ids(*key) and level in LEVELS
            for key, level in routes.items()
        ), "invalid synthetic routing catalogue")
        require(stores.keys() <= LEVELS, "invalid synthetic store level")
        files = {level: Path(path).resolve() for level, path in stores.items()}
        pairs = list(files.values())
        for i, path in enumerate(pairs):
            for other in pairs[:i]:
                require(path != other, "partition paths must be distinct")
                if path.exists() and other.exists():
                    require(not path.samefile(other), "partition files must be distinct")
        minimum = dict(minimum_versions or {})
        require(
            minimum.keys() <= LEVELS and all(type(n) is int and n >= 0 for n in minimum.values()),
            "invalid synthetic restoration floor",
        )
        self._routes = MappingProxyType(dict(routes))
        self._stores = MappingProxyType(files)
        self._minimum_versions = MappingProxyType(minimum)
        self._sessions = {}
        self._lock = Lock()

    def issue(self, *, scopes=(), levels=()):
        """Trusted-host wiring only. This does not authenticate a caller."""
        declared_scopes, declared_levels = frozenset(scopes), frozenset(levels)
        require(
            declared_levels <= LEVELS
            and all(type(s) is str and ids(s) for s in declared_scopes),
            "invalid synthetic grant",
        )
        token = object()
        with self._lock:
            self._sessions[token] = _Grant(declared_scopes, declared_levels)
        return Reader(self, token)

    def revoke(self, reader):
        """Invalidate a local authorization session; no result cache is kept."""
        require(type(reader) is Reader and reader._gate is self, "reader belongs to a different controller")
        with self._lock:
            self._sessions.pop(reader._token, None)

    def _query(self, token, scope, anchor, valid_at, version, known_at):
        if not all(type(v) is str for v in (scope, anchor, valid_at)) or not ids(scope, anchor) or not day(valid_at):
            return _status("denied")
        if version is not None and (type(version) is not int or version < 0 or known_at is not None):
            return _status("denied")
        if known_at is not None:
            try:
                require(type(known_at) is str, "invalid cutoff")
                instant(known_at)
            except Invalid:
                return _status("denied")
        with self._lock:
            grant = self._sessions.get(token)
            if grant is None or scope not in grant.scopes:
                return _status("denied")
            level = self._routes.get((scope, anchor))
            if level is None:
                return _status("denied")
            if level not in grant.levels:
                # Only an authorized scope's already known dependency can
                # yield this minimal prompt. Never try the lower database.
                return {"status": "permission_required", "required_level": level}
            path = self._stores.get(level)

        if path is None:
            result = _status("pending")
        else:
            result = self._read(
                path, level, self._minimum_versions.get(level, 0), scope, anchor, valid_at, version, known_at,
            )

        # This final check orders the reply against revocation. A revoke
        # ordered after this check cannot retract the reply or prevent file IO.
        with self._lock:
            if self._sessions.get(token) is not grant:
                return _status("denied")
            return result

    @staticmethod
    def _within_scope(view, refs, scope):
        # No cross-scope graph permission has been selected for the preview.
        # Treat even a transitive, known dependency as pending, not authority
        # to reveal the derived value through a narrower route.
        todo, seen = list(refs), set()
        while todo:
            ref = todo.pop()
            key = ref["id"], ref["revision"]
            if key in seen:
                continue
            seen.add(key)
            item = view.records.get(key)
            if item is None or item["scope"] != scope:
                return False
            todo.extend(item.get("links", []))
        return True

    @staticmethod
    def _read(path, level, floor, scope, anchor, valid_at, version, known_at):
        try:
            s, latest = storage.load(path)
            if latest.level != level or latest.version < floor:
                return _status("pending")
            view = latest if version is None and known_at is None else replay(s, version=version, known_at=known_at)
            answer = view.query(scope=scope, anchor=anchor, valid_at=valid_at)
            # An explicit allow-list prevents aggregate progress, file
            # details, evidence IDs, competing claims and other metadata
            # from escaping with the answer.
            if answer["status"] == "ready":
                if not Gate._within_scope(view, answer["records"], scope):
                    return _status("pending")
                return {"status": "ready", "value": answer["value"]}
            if answer["status"] in {"absent", "pending", "disputed"}:
                return _status(answer["status"])
        except (Invalid, OSError, TypeError, sqlite3.Error):
            pass
        return _status("pending")
