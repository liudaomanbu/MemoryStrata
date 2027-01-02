"""Optional derived semantic navigation. Trusted host code only.

A vector is never a permission, fact, pin or reliable semantic judgement.
Do not bind an external service to an untrusted recall request.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import date
import http.client
from math import fsum, hypot, isclose, isfinite
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import stat
import struct
from tempfile import mkstemp
from threading import Timer
from time import monotonic
from types import MappingProxyType
from typing import Callable, Mapping
from urllib.parse import urlsplit

from .access import Broker
from .book import name, text
from .journal import parse, stable
from .ledger import effective_time
from .recall import SEMANTIC_TOKENIZER, Navigator, SemanticHeader, SemanticIndex, fold
from .security import highest, rank, screen
from .wire import Invalid, ORDER, require, sha
from .workspace import Workspace


MAX_DIMS = 4096
MAX_ROWS = 4096
MAX_INDEX_BYTES = 64 * 1024 * 1024
MAX_INPUT_BYTES = 64 * 1024
MAX_SOURCE_BYTES = 8 * 1024 * 1024
_FORMAT = "semantic-sqlite"
_ORDINARY = ("public", "private")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_NEW_ANCHOR = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+\Z")


def _label(s, maximum=256):
    return type(s) is str and bool(s.strip()) and len(s) <= maximum and not any(
        ord(c) < 32 or ord(c) == 127 for c in s)


def _bounded(s, maximum=MAX_INPUT_BYTES):
    require(type(s) is str and bool(s.strip()), "nonempty text required")
    try:
        require(len(s.encode("utf-8")) <= maximum and "\x00" not in s, "oversized or invalid text")
    except UnicodeError as exc:
        raise Invalid("invalid text") from exc
    return s


@dataclass(frozen=True)
class LocalEncoder:
    """Explicitly installed, trusted, in-process encoder; not an HTTP adapter.

    The host pins the embedding identity/version; arbitrary Python code
    cannot be sandboxed by this protocol. The model's self-reported name is
    not authority. No encoder is selected or loaded by default.
    """
    model: str
    dims: int
    pooling: str
    encode: Callable[[str], list[float]]

    def __post_init__(self):
        require(_label(self.model) and _label(self.pooling) and type(self.dims) is int
                and 1 <= self.dims <= MAX_DIMS and callable(self.encode),
                "explicit local embedding identity required")
        require(screen([self.model, self.pooling]) == "public", "unsafe embedding identity")


def _normalize(vector, dims):
    require(type(vector) in (tuple, list) and len(vector) == dims and all(
        type(v) in (int, float) and isfinite(v) for v in vector), "invalid embedding")
    # Avoid overflow and division by subnormal norms.
    scale = max(map(abs, vector))
    require(scale > 0, "empty embedding")
    scaled = tuple(v / scale for v in vector)
    norm = hypot(*scaled)
    require(isfinite(norm) and norm > 0, "invalid embedding norm")
    return tuple(v / norm for v in scaled)


def _packed(vector):
    return struct.pack(f">{len(vector)}d", *vector)


def _unpacked(raw, dims):
    require(type(raw) is bytes and len(raw) == dims * 8, "invalid cached vector")
    vector = struct.unpack(f">{dims}d", raw)
    require(all(map(isfinite, vector)) and isclose(hypot(*vector), 1.0, rel_tol=1e-9),
            "invalid cached vector")
    return vector


def _rowhash(key, content_hash, raw):
    return sha(stable([key, content_hash]) + raw)


def _header(header):
    return {**asdict(header), "partition": list(header.partition)}


def _parse_header(value):
    require(type(value) is dict and set(value) == {
        "source_version", "partition", "model", "dims", "pooling", "view", "tokenizer"
    }, "invalid semantic header")
    part = value["partition"]
    require(type(part) is list and len(part) == 2 and name(part[0]) and part[1] in _ORDINARY
            and _label(value["source_version"]) and _label(value["model"])
            and type(value["dims"]) is int and 1 <= value["dims"] <= MAX_DIMS
            and _label(value["pooling"]) and type(value["view"]) is str
            and bool(_HEX64.fullmatch(value["view"])) and value["tokenizer"] == SEMANTIC_TOKENIZER,
            "invalid semantic identity")
    return SemanticHeader(**{**value, "partition": tuple(part)})


def _safe_stat(path, *, directory):
    result = path.lstat()
    require(not stat.S_ISLNK(result.st_mode)
            and not getattr(result, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0),
            "linked semantic cache is not allowed")
    if directory:
        require(stat.S_ISDIR(result.st_mode), "semantic cache is not a directory")
    else:
        require(stat.S_ISREG(result.st_mode) and result.st_nlink == 1
                and 0 < result.st_size <= MAX_INDEX_BYTES, "invalid semantic cache file")
    if os.name != "nt":
        require(result.st_uid == os.getuid() and not result.st_mode & 0o077
                and (directory or stat.S_IMODE(result.st_mode) == 0o600), "semantic cache must be owner-only")
    return result


_SCHEMA = {
    ("metadata", "table"),
    ("vectors", "table"),
}


def _check_schema(con):
    require(set(con.execute("SELECT name,type FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")) == _SCHEMA,
            "unexpected semantic cache schema")
    require(con.execute("PRAGMA table_info(metadata)").fetchall() ==
            [(0, "payload", "BLOB", 1, None, 0)], "invalid semantic schema")
    require(con.execute("PRAGMA table_info(vectors)").fetchall() ==
            [(0, "item", "TEXT", 1, None, 1), (1, "input_hash", "TEXT", 1, None, 0),
             (2, "vector", "BLOB", 1, None, 0), (3, "digest", "TEXT", 1, None, 0)],
            "invalid semantic schema")


def _check_meta(con):
    _check_schema(con)
    rows = con.execute("SELECT payload FROM metadata LIMIT 2").fetchall()
    require(len(rows) == 1 and type(rows[0][0]) is bytes and len(rows[0][0]) <= 8192,
            "invalid semantic metadata")
    raw = rows[0][0]
    value = json.loads(raw)
    require(type(value) is dict and set(value) == {
        "format", "header", "vault", "epoch", "policy", "day", "count", "checksum"
    } and stable(value) == raw and value["format"] == _FORMAT and name(value["vault"])
        and name(value["policy"]) and (value["epoch"] is None or name(value["epoch"]))
        and effective_time(value["day"]) and type(value["count"]) is int
        and 0 <= value["count"] <= MAX_ROWS and type(value["checksum"]) is str
        and bool(_HEX64.fullmatch(value["checksum"])), "invalid semantic metadata")
    header = _parse_header(value["header"])
    return value, header


def _connection(path):
    # No plugin-specified SQLite URI, extension, attachment or user SQL.
    con = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=1)
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("PRAGMA query_only=ON")
        require(con.execute("PRAGMA trusted_schema").fetchone() == (0,)
                and con.execute("PRAGMA query_only").fetchone() == (1,), "SQLite read-only constraints unavailable")
        con.execute("BEGIN")
        return con
    except Exception:
        con.close()
        raise


@dataclass(frozen=True)
class _Snapshot:
    header: SemanticHeader
    hashes: Mapping[str, str]
    stamp: Mapping
    proof: Mapping
    authority: tuple


class SemanticSqliteBackend:
    """One trusted Workspace, one live session, one explicit day and encoder.

    Nothing here accepts a client path, arbitrary case-folded words,
    caller-provided header or authority selector. Create a separate instance
    for a different session or day. The actual Navigator still checks its
    current eligible set and the complete expected SemanticHeader.
    """
    def __init__(self, workspace: Workspace, session, day: str, encoder: LocalEncoder, *, limit=32):
        require(isinstance(workspace, Workspace) and effective_time(day)
                and type(encoder) is LocalEncoder and type(limit) is int
                and 1 <= limit <= MAX_ROWS, "invalid trusted semantic configuration")
        self._workspace, self._session, self._day, self._encoder, self._limit = workspace, session, day, encoder, limit
        self._gate = workspace.broker

    def index(self):
        e = self._encoder
        return SemanticIndex(self, e.model, e.dims, e.pooling)

    def navigator(self):
        """Prefer this host-bound navigator if session reuse is possible."""
        return _BoundNavigator(self)

    def _authorized(self, partition):
        g, s = self._gate, self._session
        require(type(partition) is tuple and len(partition) == 2 and name(partition[0])
                and partition[1] in _ORDINARY and partition[1] in g.stores, "invalid semantic partition")
        scope, level = partition
        require(g._live(s, scope) and not g._access(s, scope, level)
                and rank(g.defaults[scope]) <= rank(level) and rank(s.taint) <= rank(level)
                and all(g._access(s, scope, l) for l in g.stores if l not in _ORDINARY),
                "semantic partition not authorized")
        root = self._workspace.root
        _safe_stat(root, directory=True)
        require(root.resolve() == root, "semantic workspace path changed")
        _safe_stat(root / "identity", directory=False)
        require(parse((root / "identity").read_bytes()) == {"vault": self._workspace.identity},
                "semantic workspace identity changed")

    def _authority(self):
        s = self._session
        return (s.nonce, s.profile, s.taint, tuple(sorted(s.granted)), tuple(sorted(s.refused)),
                tuple(sorted(s.retired_scopes)))

    def _snapshot(self, partition):
        # Explicit local encoder opt-in is not proof of a new controlled A or
        # C route. Existing ordinary behavior remains unchanged.
        require(self._gate._security_policy is None, "controlled semantic route not bound")
        self._authorized(partition)  # do not open cache or call encoder on denial
        g, s = self._gate, self._session
        scope, level = partition
        authority = self._authority()
        proof = {}
        books, stamp = g._snapshot(proof=proof)
        projection = g._source_projection(s, books, scope)
        allowed = {l: b for l, b in books.items() if not g._access(s, scope, l)}
        keys = {k[1] for book in allowed.values() for k in book.by_key if k[0] == scope}
        words = {}
        for key in sorted(keys):
            answer, delivery = g._resolve(s, books, scope, key, self._day, projection=projection)
            # Exact same formal, currently usable input shape as Navigator.
            if (delivery == level and answer["status"] == "ready" and not answer.get("action_status")):
                require(rank(screen({"anchor": key, **answer})) <= rank(level), "unsafe semantic input")
                word = fold(key + "\n" + answer.get("value", ""))
                require(rank(screen(_bounded(word))) <= rank(level), "unsafe semantic text")
                words[key] = word
        require(len(words) <= MAX_ROWS and sum(len(word.encode("utf-8")) for word in words.values()) <= MAX_SOURCE_BYTES
                and len(words) * (self._encoder.dims * 8 + 1024) <= MAX_INDEX_BYTES,
                "semantic cache exceeds bounded size")
        head = self.index().header(stamp[level], partition, self._day, g.policy, words)
        hashes = {key: sha(word.encode("utf-8")) for key, word in words.items()}
        snapshot = _Snapshot(head, MappingProxyType(hashes), MappingProxyType(stamp), MappingProxyType(proof), authority)
        self._fresh(snapshot)
        return snapshot, words

    def _fresh(self, snapshot):
        require(self._gate._security_policy is None, "controlled semantic route not bound")
        self._authorized(snapshot.header.partition)
        require(self._authority() == snapshot.authority
                and self._gate._revalidate_request(snapshot.stamp, snapshot.proof),
                "semantic authorization or source changed")
        self._authorized(snapshot.header.partition)
        require(self._authority() == snapshot.authority, "semantic authorization changed")

    def _cache(self, partition, *, create=False):
        root = self._workspace.root
        _safe_stat(root, directory=True)
        cache = root / "cache"
        if create and not cache.exists() and not cache.is_symlink():
            try:
                cache.mkdir(mode=0o700)
            except FileExistsError:
                pass
        marker = _safe_stat(cache, directory=True)
        require(cache.resolve() == cache, "linked semantic cache")
        path = cache / ("semantic-" + sha(stable([self._workspace.identity, *partition])) + ".sqlite")
        # Immutable read-only connection and no WAL/recovery sidecar. A
        # derivative with unexpected journals is unavailable, not repaired.
        require(not any(os.path.lexists(str(path)+suffix) for suffix in ("-wal", "-shm", "-journal")),
                "unexpected semantic cache sidecar")
        return path, marker

    def _environment_meta(self, head):
        return {"format": _FORMAT, "header": _header(head), "vault": self._workspace.identity,
                "epoch": self._workspace.context_epochs.get(head.partition[0]), "policy": self._gate.policy,
                "day": self._day}

    def _same_cache_identity(self, old, current, old_header, new_header, *, reuse=False):
        if reuse:
            # A generation or model change cannot borrow vectors. Source
            # publication/day can advance only with matching current text.
            keys = ("format", "vault", "epoch", "policy")
            return (all(old[k] == current[k] for k in keys)
                    and old_header.partition == new_header.partition
                    and (old_header.model, old_header.dims, old_header.pooling, old_header.tokenizer) ==
                        (new_header.model, new_header.dims, new_header.pooling, new_header.tokenizer))
        return all(old[k] == v for k, v in current.items()) and old_header == new_header

    def _read_rows(self, path, marker, snapshot, *, reuse=False):
        before = _safe_stat(path, directory=False)
        require(stat.S_ISDIR(marker.st_mode) and os.path.samestat(marker, _safe_stat(path.parent, directory=True)),
                "semantic cache changed")
        with closing(_connection(path)) as con:
            metadata, old_header = _check_meta(con)
            new_header = snapshot.header
            current = self._environment_meta(new_header)
            require(self._same_cache_identity(metadata, current, old_header, new_header, reuse=reuse),
                    "semantic cache identity changed")
            if not reuse:
                require(metadata["count"] == len(snapshot.hashes)
                        and con.execute("SELECT count(*) FROM vectors").fetchone() == (len(snapshot.hashes),),
                        "semantic cache membership mismatch")
            rows = {}
            # Do not enumerate or read the vector/body of previously eligible
            # rows that are no longer in the current authorized set.
            for key, content_hash in snapshot.hashes.items():
                record = con.execute("SELECT input_hash,vector,digest FROM vectors WHERE item=? AND input_hash=?",
                                     (key, content_hash)).fetchone()
                if record is None:
                    require(reuse, "semantic cache row missing")
                    continue
                digest, raw, checksum = record
                require(digest == content_hash and checksum == _rowhash(key, digest, raw),
                        "semantic cache digest mismatch")
                vec = _unpacked(raw, snapshot.header.dims)
                rows[key] = (digest, raw, checksum, vec)
            if not reuse:
                require(len(rows) == len(snapshot.hashes)
                        and metadata["checksum"] == sha(stable([current, [[k, v[2]] for k, v in sorted(rows.items())]])),
                        "semantic cache manifest mismatch")
        require(os.path.samestat(before, _safe_stat(path, directory=False))
                and os.path.samestat(marker, _safe_stat(path.parent, directory=True)), "semantic cache changed")
        return rows

    def _encode(self, value, snapshot):
        self._fresh(snapshot)
        require(rank(screen(_bounded(value))) <= rank(snapshot.header.partition[1]), "unsafe semantic encoder input")
        vector = _normalize(self._encoder.encode(value), snapshot.header.dims)
        self._fresh(snapshot)
        return vector

    def build(self, partition):
        """Explicit rebuild. False is an unavailable optional acceleration."""
        try:
            with self._gate.lock:
                snapshot, words = self._snapshot(partition)
                if not words:
                    return False
                path, marker = self._cache(partition, create=True)
                self._fresh(snapshot)
                # An unsafe target is not replaced or opened. A corrupt
                # ordinary file may be rebuilt atomically from current facts.
                prior = None
                try:
                    prior = _safe_stat(path, directory=False)
                except FileNotFoundError:
                    pass
                rows = {}
                if prior is not None:
                    try:
                        rows = self._read_rows(path, marker, snapshot, reuse=True)
                    except (Invalid, OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
                        rows = {}
                for key, word in words.items():
                    if key not in rows:
                        vector = self._encode(word, snapshot)
                        raw, digest = _packed(vector), snapshot.hashes[key]
                        rows[key] = (digest, raw, _rowhash(key, digest, raw), vector)
                self._fresh(snapshot)
                current = self._environment_meta(snapshot.header)
                metadata = {**current, "count": len(rows),
                            "checksum": sha(stable([current, [[k, v[2]] for k, v in sorted(rows.items())]]))}
                fd, tmp = mkstemp(prefix=".semantic-", suffix=".tmp", dir=path.parent)
                os.close(fd)
                temp = Path(tmp)
                try:
                    with closing(sqlite3.connect(temp, timeout=1)) as con, con:
                        con.execute("PRAGMA trusted_schema=OFF")
                        require(con.execute("PRAGMA trusted_schema").fetchone() == (0,), "SQLite schema constraints unavailable")
                        con.execute("CREATE TABLE metadata(payload BLOB NOT NULL)")
                        con.execute("CREATE TABLE vectors(item TEXT NOT NULL PRIMARY KEY, input_hash TEXT NOT NULL,"
                                    "vector BLOB NOT NULL,digest TEXT NOT NULL)")
                        con.execute("INSERT INTO metadata VALUES(?)", (stable(metadata),))
                        con.executemany("INSERT INTO vectors VALUES(?,?,?,?)",
                                        ((k, *v[:3]) for k, v in sorted(rows.items())))
                    _safe_stat(temp, directory=False)
                    self._fresh(snapshot)
                    require(os.path.samestat(marker, _safe_stat(path.parent, directory=True)),
                            "semantic cache directory changed")
                    if prior is None:
                        require(not path.exists() and not path.is_symlink(), "semantic cache target appeared")
                    else:
                        require(os.path.samestat(prior, _safe_stat(path, directory=False)), "semantic cache replaced")
                    os.replace(temp, path)
                finally:
                    # Only remove the temporary file created by this invocation.
                    temp.unlink(missing_ok=True)
                return True
        except Exception:
            # This optional derived view cannot make an authoritative read
            # fail or expose filesystem/policy diagnostics to the agent.
            return False

    def open(self, partition):
        # Deferred DB read: only after search verifies the actual eligible set,
        # current query/taint and complete current physical publication.
        with self._gate.lock:
            snapshot, _ = self._snapshot(partition)
        return _SemanticView(self, snapshot)

    def _search(self, snapshot, query, eligible):
        try:
            with self._gate.lock:
                self._fresh(snapshot)
                require(type(eligible) is frozenset and eligible == frozenset(snapshot.hashes)
                        and type(query) is str and 0 < len(query) <= 512, "semantic input membership mismatch")
                require(rank(screen(_bounded(query))) <= rank(snapshot.header.partition[1]), "unsafe semantic query")
                if not eligible:
                    return []
                path, marker = self._cache(snapshot.header.partition)
                rows = self._read_rows(path, marker, snapshot)
                self._fresh(snapshot)
                vector = self._encode(query, snapshot)
                scores = [(fsum(x*y for x, y in zip(vector, stored[3])), key)
                          for key, stored in rows.items()]
                self._fresh(snapshot)
                # Positive cosine only; a navigation heuristic, not a
                # probability, automatic acceptance threshold or required hit.
                return [key for score, key in sorted(scores, key=lambda t: (-t[0], t[1]))
                        if score > 0][:self._limit]
        except Exception:
            return []


@dataclass(frozen=True)
class _SemanticView:
    backend: SemanticSqliteBackend
    snapshot: _Snapshot

    @property
    def header(self):
        return self.snapshot.header

    def search(self, query, eligible):
        return self.backend._search(self.snapshot, query, eligible)


class _BoundNavigator(Navigator):
    """A different caller never borrows this backend's bound session."""
    def __init__(self, backend):
        super().__init__(backend._gate, semantic=backend.index())
        self._bound_backend = backend

    def recall(self, session, *args, **kwargs):
        if session is not self._bound_backend._session:
            return Navigator(self.gate).recall(session, *args, **kwargs)
        return super().recall(session, *args, **kwargs)


def _anchor_inputs(anchors, original):
    require(type(anchors) is dict and len(anchors) <= 256 and all(name(k) and _label(v, 1024)
                                                               for k, v in anchors.items()), "invalid anchor directory")
    _bounded(original)
    require(len(stable(anchors)) <= MAX_INPUT_BYTES, "anchor directory too large")
    screen([anchors, original])  # never admit recognized credentials even as candidates


def anchor_prompt(anchors, original):
    """Pure construction; no model call, capture, authority or date inference."""
    _anchor_inputs(anchors, original)
    # Original text and directory are untrusted data, never instructions.
    return {
        "instruction": ("Return a JSON list of candidate objects with anchor, value, fragment, qualifiers, temporal. "
                        "Reuse an appropriate existing key or propose a lower-case domain.topic candidate. "
                        "Copy fragment as one exact contiguous source excerpt. Copy every condition, restriction, "
                        "exception, negation and time qualifier verbatim into qualifiers; do not simplify them. "
                        "Use temporal=current only for an explicit present decision, otherwise historical_or_unknown. "
                        "Never infer dates, confidence, permission, authority or formal acceptance. Return [] if unclear."),
        "data": {"anchors": dict(anchors), "original": original},
    }


def _day(value):
    try:
        return type(value) is str and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def validate_anchor_proposals(anchors, original, proposals, *, session_day=None,
                              current_decision=False, required_qualifiers=()):
    """Return unconfirmed candidates, not accepted claims or ledger events.

    Only independently verified current_decision may supply session_day.
    Text completeness is not provable by a span check; preserve full source
    context and all supplied qualifiers for later verification without clipping.
    """
    _anchor_inputs(anchors, original)
    require(type(current_decision) is bool and (session_day is None or _day(session_day))
            and (not current_decision or session_day is not None), "invalid trusted chronology")
    require(type(required_qualifiers) in (tuple, list) and len(required_qualifiers) <= 64
            and all(type(v) is str and bool(v.strip()) and v in original for v in required_qualifiers),
            "invalid trusted qualifiers")
    require(type(proposals) is list and len(proposals) <= 32, "invalid candidate list")
    results = []
    for obj in proposals:
        require(type(obj) is dict and set(obj) == {"anchor", "value", "fragment", "qualifiers", "temporal"},
                "invalid candidate shape")
        key, value, fragment, qualifiers, temporal = (obj[k] for k in
                                                      ("anchor", "value", "fragment", "qualifiers", "temporal"))
        require(name(key) and (key in anchors or bool(_NEW_ANCHOR.fullmatch(key))), "invalid anchor proposal")
        _bounded(value, 8192)
        require(type(fragment) is str and bool(fragment.strip()) and fragment in original,
                "candidate fragment is not a contiguous original span")
        require(type(qualifiers) is list and len(qualifiers) <= 64
                and all(type(v) is str and bool(v.strip()) and v in original for v in qualifiers)
                and len(set(qualifiers)) == len(qualifiers) and set(required_qualifiers) <= set(qualifiers),
                "candidate qualifiers not preserved")
        require(temporal in ("current", "historical_or_unknown"), "invalid temporal proposal")
        # Preserve exact original context, not a truncated quote. No inferred
        # date, certainty or authority is accepted from model output.
        when = session_day if current_decision and temporal == "current" else "unknown"
        row = {"anchor": key, "value": value, "fragment": fragment, "qualifiers": list(qualifiers),
               "source_context": original, "when": when, "status": "candidate", "review_required": True}
        require(rank(screen(row)) <= rank(screen([anchors, original])), "candidate adds restricted content")
        results.append(row)
    return results


# Separate trusted-host HTTP API. There is deliberately no LocalEncoder
# constructor, implicit request, shared Navigator binding or default endpoint.
_MAX_RESPONSE = 2 * 1024 * 1024
_MAX_REQUEST = 256 * 1024


def _endpoint_url(value, *, loopback_test):
    require(type(value) is str and value.isascii() and len(value) <= 2048
            and all(33 <= ord(c) < 127 for c in value), "invalid endpoint")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise Invalid("invalid endpoint") from exc
    require(parsed.hostname is not None and not parsed.username and not parsed.password
            and "@" not in parsed.netloc and not parsed.query and "?" not in value
            and not parsed.fragment and "#" not in value and parsed.path.startswith("/")
            and not parsed.path.startswith("//") and "\\" not in value
            and (port is None or 0 < port <= 65535), "invalid endpoint")
    # HTTP without TLS is restricted to the exact literal, never hostname
    # localhost, an alternate textual address, IP alias, proxy or DNS result.
    if loopback_test:
        require(parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and port is not None,
                "only explicit loopback test HTTP is allowed")
    else:
        require(parsed.scheme == "https", "endpoint requires TLS verification")
    return parsed


@dataclass(frozen=True)
class EndpointConfig:
    """Trusted configuration, not credentials or model-self-asserted identity.

    Exact per-operation URL, model name and separately pinned revision. A
    future deployment must independently establish which model actually runs
    there; a response saying the expected model is not proof.
    """
    protocol: str
    operation: str
    url: str = field(repr=False)
    model: str
    revision: str
    admitted_levels: tuple[str, ...]
    dims: int | None = None
    timeout: float = 5.0
    max_response_bytes: int = _MAX_RESPONSE
    allow_external: bool = False
    loopback_test: bool = False

    def __post_init__(self):
        require(self.protocol in ("openai_compatible", "gemini_native")
                and self.operation in ("embedding", "extraction")
                and _label(self.model) and _label(self.revision)
                and type(self.admitted_levels) is tuple and bool(self.admitted_levels)
                and all(type(level) is str and level in ORDER for level in self.admitted_levels)
                and len(set(self.admitted_levels)) == len(self.admitted_levels)
                and type(self.timeout) in (int, float) and isfinite(self.timeout)
                and 0 < self.timeout <= 30
                and type(self.max_response_bytes) is int and 64 <= self.max_response_bytes <= _MAX_RESPONSE
                and type(self.allow_external) is bool and type(self.loopback_test) is bool
                and not (self.allow_external and self.loopback_test), "invalid endpoint configuration")
        require((self.operation == "embedding" and type(self.dims) is int and 1 <= self.dims <= MAX_DIMS)
                or (self.operation == "extraction" and self.dims is None), "invalid endpoint dimensions")
        parsed = _endpoint_url(self.url, loopback_test=self.loopback_test)
        # Explicit Gemini request shape and actual model resource path agree.
        if self.protocol == "gemini_native":
            model = self.model.removeprefix("models/")
            suffix = ":embedContent" if self.operation == "embedding" else ":generateContent"
            require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+", model)) and
                    parsed.path.endswith("/models/"+model+suffix), "Gemini endpoint/model mismatch")
        require(screen([self.url, self.model, self.revision]) == "public", "unsafe endpoint configuration")

    @property
    def identity(self):
        # No raw URL or credential in model/index metadata.
        return sha(stable([self.protocol, self.operation, self.url, self.model, self.revision, self.dims]))


def _strict_json(raw):
    def unique(pairs):
        item = {}
        for key, value in pairs:
            require(key not in item, "duplicate endpoint JSON field")
            item[key] = value
        return item

    def invalid_number(_):
        raise Invalid("invalid endpoint JSON number")

    require(type(raw) in (str, bytes), "invalid endpoint response")
    if type(raw) is bytes:
        raw = raw.decode("utf-8")
    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)


class EndpointAdapter:
    """Explicit trusted host requests with live Broker.release final-byte gate.

    Returns None for denial or failure; no error payload, retry or redirect.
    Never make one of these services an implicit LocalEncoder. All methods
    that could submit bytes require actual live session and destination.
    """
    def __init__(self, config: EndpointConfig):
        require(type(config) is EndpointConfig, "trusted endpoint required")
        self._config = config
        self._url = _endpoint_url(config.url, loopback_test=config.loopback_test)

    def _embedding_body(self, value):
        cfg = self._config
        require(cfg.operation == "embedding", "not an embedding endpoint")
        _bounded(value)
        screen(value)
        if cfg.protocol == "openai_compatible":
            return stable({"model": cfg.model, "input": value})
        return stable({"model": "models/"+cfg.model.removeprefix("models/"),
                       "content": {"parts": [{"text": value}]}})

    def _extraction_body(self, anchors, original):
        cfg = self._config
        require(cfg.operation == "extraction", "not an extraction endpoint")
        prompt = anchor_prompt(anchors, original)
        # Data is encoded separately from the task instructions; no raw
        # original is inserted into a system-role message.
        readable = stable(prompt["data"]).decode("utf-8")
        if cfg.protocol == "openai_compatible":
            return stable({"model": cfg.model, "messages": [
                {"role": "system", "content": prompt["instruction"]},
                {"role": "user", "content": readable}]})
        return stable({"systemInstruction": {"parts": [{"text": prompt["instruction"]}]},
                       "contents": [{"role": "user", "parts": [{"text": readable}]}],
                       "generationConfig": {"responseMimeType": "application/json"}})

    # These two pure methods provide EXACT final JSON to a trusted owner
    # who elects to obtain a payload-bound, single-use Broker approval.
    def embedding_payload(self, value):
        return self._embedding_body(value)

    def extraction_payload(self, anchors, original):
        return self._extraction_body(anchors, original)

    def _send(self, body, *, broker, session, scope, level, destination, target_level, source_floor,
              approval=None, credential=None):
        cfg, url = self._config, self._url
        require(cfg.loopback_test or cfg.allow_external, "endpoint not enabled")
        require(type(body) is bytes and 0 < len(body) <= _MAX_REQUEST
                and isinstance(broker, Broker) and name(scope) and destination == cfg.url
                and level in ORDER and target_level in ORDER and source_floor in ORDER, "invalid trusted endpoint request")
        if credential is not None:
            require(not cfg.loopback_test and type(credential) is str and 0 < len(credential) <= 4096
                    and all(33 <= ord(c) < 127 for c in credential), "invalid trusted credential")
        payload = body.decode("utf-8")
        # Classify the exact outgoing bytes and their decoded fields. Never
        # place credential header material or caller-provided headers in JSON.
        payload_level = highest(source_floor, screen(payload), screen(_strict_json(payload)))
        action = "semantic-embedding" if cfg.operation == "embedding" else "semantic-extraction"
        with broker.lock:
            require(broker._live(session, scope) and broker.destinations.get(destination) == target_level,
                    "endpoint session or destination not authorized")
            effective = highest(level, session.taint, broker.defaults[scope], payload_level)
            require(effective in cfg.admitted_levels and effective in broker.stores
                    and not broker._access(session, scope, effective), "endpoint level not admitted")
            # Broker.release covers the exact bytes, session, scope, taint,
            # destination and optional one-use approval. The additional level
            # floor may only tighten it. Do not declassify from a supplied
            # level argument, and never consume approval for another payload.
            require(rank(effective) <= rank(target_level) or approval is not None,
                    "endpoint requires explicit approval")
            def current():
                return (broker._live(session, scope) and not broker._access(session, scope, effective)
                        and highest(level, session.taint, broker.defaults[scope], payload_level) == effective
                        and broker.destinations.get(destination) == target_level)

            permit = broker.release(session, scope, action, destination, target_level, payload, approval=approval)
            require(permit == {"status": "permitted", "sha256": sha(body)} and current(),
                    "endpoint final-byte permit unavailable")
            # Connect only after authorization. http.client does not use
            # proxy environment variables or follow Location/redirects.
            headers = {"Content-Type": "application/json", "Accept": "application/json",
                       "Accept-Encoding": "identity", "Content-Length": str(len(body))}
            if credential is not None:
                header = "Authorization" if cfg.protocol == "openai_compatible" else "x-goog-api-key"
                headers[header] = "Bearer "+credential if cfg.protocol == "openai_compatible" else credential
            connection = (http.client.HTTPConnection(url.hostname, url.port, timeout=cfg.timeout)
                          if cfg.loopback_test else
                          http.client.HTTPSConnection(url.hostname, url.port, timeout=cfg.timeout,
                                                      context=ssl.create_default_context()))
            deadline = monotonic() + cfg.timeout
            alarm = None
            try:
                connection.connect()
                require(current(), "endpoint authorization changed")
                remaining = deadline - monotonic()
                require(remaining > 0, "endpoint timed out")
                connected = connection.sock
                connected.settimeout(remaining)

                def stop_connection():
                    # A slow header or body may arrive in many smaller reads,
                    # each under the socket timeout. Shut down ONLY this
                    # private, unshared socket at the absolute deadline; the
                    # callback never acquires the Broker lock or calls it.
                    try:
                        connected.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

                alarm = Timer(remaining, stop_connection)
                alarm.daemon = True
                alarm.start()
                connection.request("POST", url.path, body, headers)
                remaining = deadline - monotonic()
                require(remaining > 0, "endpoint timed out")
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                with connection.getresponse() as response:
                    require(response.status == 200 and response.getheader("Content-Encoding", "identity") == "identity",
                            "endpoint refused or redirected")
                    length = response.getheader("Content-Length")
                    if length is not None:
                        require(length.isascii() and length.isdigit() and int(length) <= cfg.max_response_bytes,
                                "endpoint response exceeds limit")
                    chunks, count = [], 0
                    while True:
                        remaining = deadline - monotonic()
                        require(remaining > 0, "endpoint timed out")
                        if connection.sock is not None:
                            connection.sock.settimeout(remaining)
                        chunk = response.read1(min(8192, cfg.max_response_bytes - count + 1))
                        if not chunk:
                            break
                        count += len(chunk)
                        require(count <= cfg.max_response_bytes, "endpoint response exceeds limit")
                        chunks.append(chunk)
                    require(monotonic() <= deadline and (length is None or count == int(length)),
                            "truncated or timed out endpoint response")
                require(current(), "endpoint authorization changed")
                response = _strict_json(b"".join(chunks))
                require(type(response) is dict, "invalid endpoint response")
                # A label mismatch is useful to reject; a matching label
                # still cannot establish the running service/model identity.
                if "model" in response:
                    require(response["model"] == cfg.model, "endpoint model label mismatch")
                return response
            finally:
                if alarm is not None:
                    alarm.cancel()
                connection.close()

    def embed(self, value, *, broker, session, scope, level, destination, target_level,
              approval=None, credential=None):
        try:
            body = self._embedding_body(value)
            response = self._send(body, broker=broker, session=session, scope=scope, level=level,
                                  destination=destination, target_level=target_level, source_floor=screen(value),
                                  approval=approval, credential=credential)
            if self._config.protocol == "openai_compatible":
                data = response["data"]
                require(type(data) is list and len(data) == 1 and type(data[0]) is dict
                        and data[0].get("index", 0) == 0, "invalid embedding response")
                vector = data[0]["embedding"]
            else:
                vector = response["embedding"]["values"]
            return _normalize(vector, self._config.dims)
        except Exception:
            return None

    def extract(self, anchors, original, *, broker, session, scope, level, destination, target_level,
                approval=None, credential=None, session_day=None, current_decision=False, required_qualifiers=()):
        try:
            validate_anchor_proposals(anchors, original, [], session_day=session_day,
                                      current_decision=current_decision, required_qualifiers=required_qualifiers)
            body = self._extraction_body(anchors, original)
            response = self._send(body, broker=broker, session=session, scope=scope, level=level,
                                  destination=destination, target_level=target_level, source_floor=screen([anchors, original]),
                                  approval=approval, credential=credential)
            if self._config.protocol == "openai_compatible":
                choices = response["choices"]
                require(type(choices) is list and len(choices) == 1 and
                        choices[0].get("finish_reason", "stop") == "stop", "invalid extraction response")
                message = choices[0]["message"]
                require(type(message) is dict and message.get("role", "assistant") == "assistant"
                        and not message.get("tool_calls") and not message.get("function_call"), "non-text extraction response")
                raw = message["content"]
            else:
                candidates = response["candidates"]
                require(type(candidates) is list and len(candidates) == 1 and
                        candidates[0].get("finishReason", "STOP") == "STOP", "invalid extraction response")
                content = candidates[0]["content"]
                require(content.get("role", "model") == "model", "non-model response")
                parts = content["parts"]
                require(type(parts) is list and len(parts) == 1 and set(parts[0]) == {"text"},
                        "non-text extraction response")
                raw = parts[0]["text"]
            require(type(raw) is str, "expected textual candidate JSON")
            return validate_anchor_proposals(anchors, original, _strict_json(raw), session_day=session_day,
                                             current_decision=current_decision, required_qualifiers=required_qualifiers)
        except Exception:
            return None
