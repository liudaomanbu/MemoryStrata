"""SQLite persistence for the local, trusted caller. No external services."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import os
import sqlite3

from .ledger import Ledger, empty, replay, unpackage
from .wire import FORMAT, OWNER_REVIEW_FORMAT, canonical, decode, digest, encode, require

META_SQL = """CREATE TABLE metadata(
    only_row INTEGER PRIMARY KEY CHECK(only_row = 1),
    format TEXT NOT NULL, level TEXT NOT NULL,
    published INTEGER NOT NULL, sha256 TEXT NOT NULL)"""
OP_SQL = """CREATE TABLE operations(
    version INTEGER PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    request BLOB NOT NULL,
    receipt BLOB NOT NULL)"""


@contextmanager
def connection(path, *, write=False):
    # rw does not create a silently empty database on a misspelling.
    uri = Path(path).resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _insert(conn, entry):
    request, receipt = entry["request"], entry["receipt"]
    conn.execute(
        "INSERT INTO operations VALUES (?, ?, ?, ?)",
        (receipt["version"], request["operation_id"], encode(request), encode(receipt)),
    )


def _read_verified(conn):
    """Validate all objects and receipts before returning any usable snapshot."""
    meta = conn.execute("SELECT format,level,published,sha256 FROM metadata WHERE only_row=1").fetchone()
    require(meta is not None, "database is not a published snapshot")
    fmt, level, published, checksum = meta
    require(fmt == FORMAT or (fmt == OWNER_REVIEW_FORMAT and level == "private"), "unsupported protocol")
    s = {"format": fmt, "level": level}
    p = Ledger(level)
    manifest = hashlib.sha256(b'{"format":' + encode(fmt) + b',"level":' + encode(level))
    history = []
    rows = conn.execute("SELECT version,operation_id,request,receipt FROM operations ORDER BY version")
    for n, oid, req, ack in rows:
        require(n == len(history) + 1, "operation sequence gap")
        req, ack = canonical(decode(req), "mutation"), canonical(decode(ack), "receipt")
        require(oid == req["operation_id"], "stored operation ID mismatch")
        expected, request_bytes, receipt_bytes = p._append(req)
        require(expected == ack, "missing or changed operation receipt")
        # Exactly the same canonical JSON as encode(s), streamed instead of
        # serializing the complete snapshot a second time. Bytes were produced
        # by replay above, never accepted directly from the SQL rows.
        manifest.update(b',' if history else b',"history":[')
        manifest.update(b'{"request":')
        manifest.update(request_bytes)
        manifest.update(b',"receipt":')
        manifest.update(receipt_bytes)
        manifest.update(b'}')
        history.append({"request": req, "receipt": ack})
    if history:
        s["history"] = history
        manifest.update(b']')
    manifest.update(b'}')
    verified = manifest.hexdigest()
    require(published == len(history) and checksum == verified, "database manifest mismatch")
    return s, p, verified


def _read(conn):
    s, p, _ = _read_verified(conn)
    return s, p


def initialize(path, level="private", *, snapshot=None):
    s = empty(level) if snapshot is None else canonical(snapshot, "snapshot")
    project = replay(s, _transport=True)
    checksum = digest(s)
    # Won't overwrite a file, symlink or another valid destination.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    with connection(path, write=True) as conn:
        conn.execute(META_SQL)
        conn.execute(OP_SQL)
        for entry in s.get("history", []):
            _insert(conn, entry)
        conn.execute("INSERT INTO metadata VALUES (1, ?, ?, ?, ?)", (s["format"], s["level"], project.version, checksum))
        _read(conn)


def load(path):
    with connection(path) as conn:
        snapshot, view = _read(conn)
        require(snapshot["format"] == FORMAT, "owner-review history is transport-only in SQLite")
        return snapshot, view


def commit(path, request):
    m = canonical(request, "mutation")
    with connection(path, write=True) as conn:
        snapshot, view = _read(conn)
        require(snapshot["format"] == FORMAT, "owner-review history is transport-only in SQLite")
        prior = view.matches(m)
        if prior is not None:
            return prior
        ack = view.append(m)
        entry = {"request": m, "receipt": ack}
        _insert(conn, entry)
        snapshot.setdefault("history", []).append(entry)
        conn.execute("UPDATE metadata SET published=?, sha256=? WHERE only_row=1", (ack["version"], digest(snapshot)))
        return ack


def export(path):
    with connection(path) as conn:
        snapshot, _, checksum = _read_verified(conn)
    return encode({"snapshot": snapshot, "sha256": checksum})


def restore(path, payload):
    s = unpackage(payload)
    initialize(path, snapshot=s)
    return {"published": len(s.get("history", [])), "level": s["level"]}


def from_operations(operations, level="private"):
    # Pure helper for fixtures and performance measurements.
    s, p = empty(level), replay(empty(level))
    for req in operations:
        m = canonical(req, "mutation")
        if p.matches(m) is not None:
            continue
        s.setdefault("history", []).append({"request": m, "receipt": p.append(m)})
    return s
