"""A synthetic workbench for reviewable Markdown corrections."""
from base64 import b64encode
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from uuid import uuid4

from . import demo, git_bridge, storage
from .ledger import Invalid, Reuse, Stale, ids, instant, package, replay, unpackage
from .wire import DEFAULT_EDITION, canonical, decode, digest, encode, require, sha

MARKER = "memorystrata-synthetic-manual"
MARKER_BYTES = b"synthetic-manual-workbench\n"
OP_ID = re.compile(r"manual-[0-9a-f]{32}\Z")
CONFLICT_LINE = re.compile(rb"^(?:<{7}|>{7}|\|{7})(?:[ \t]|$)")
META_KEYS = {"format", "scope", "record_id", "revision", "base", "base_receipt", "operation", "published_at"}
MAX_DRAFT = 256 * 1024


def _read_file(path):
    require(not path.is_symlink() and path.is_file(), "expected a normal workbench file")
    with path.open("rb") as f:
        b = f.read(MAX_DRAFT + 1)
    require(len(b) <= MAX_DRAFT, "draft exceeds the preview limit")
    return b


def _repo(path):
    root = Path(path)
    require(_read_file(root / MARKER) == MARKER_BYTES, "only the synthetic manual workbench is supported")
    oid, wire = git_bridge.pinned_git(root)
    s = unpackage(wire)
    require(s["level"] == "private", "manual preview only accepts the fixture's private partition")
    return root, oid, s


def init_lab(directory):
    """Create a dedicated synthetic authority; never mark an existing repo."""
    root = Path(directory)
    repo = root / "published.git"
    s = storage.from_operations(demo.fixture()[:3])
    git_bridge.import_git(repo, package(s))
    (repo / MARKER).write_bytes(MARKER_BYTES)
    return repo


def _allowed(r, scope):
    require(
        type(scope) is str and ids(scope) and r is not None and r["scope"] == scope,
        "edit denied for the selected operator scope",
    )
    require(
        r["kind"] == "state" and r["status"] == "accepted" and r["level"] == "private",
        "only an existing accepted state can be corrected in this preview",
    )
    return r


def _reviewed(view, r):
    known = {e["source"] for e in r["evidence"]}
    if r.get("decision"):
        known.update(view.decisions[r["decision"]]["reviewed"])
    return sorted(known)


def _markdown(value, reviewed, body):
    return b"---\n" + encode({"value": value, "reviewed": reviewed}) + b"\n---\n" + body.encode("utf-8")


def _outside_authority(repo, directory):
    path = Path(directory)
    require(not path.resolve().is_relative_to(Path(repo).resolve()),
            "work directory must be outside the published Git repository")
    return path


def stage(repo, directory, *, record_id, scope, published_at, operation=None):
    root, _, s = _repo(repo)
    path = _outside_authority(root, directory)
    view = replay(s)
    r = _allowed(view.latest.get(record_id), scope)
    require(not view.progress()["gaps"] and view.scanned == len(view.sources), "settle outstanding source intake first")
    require(instant(published_at) >= view.last, "synthetic recorded time would move backward")
    op = operation or "manual-" + uuid4().hex
    require(OP_ID.fullmatch(op) is not None, "invalid draft operation ID")
    meta = {
        "format": "manual-preview", "scope": scope,
        "record_id": r["id"], "revision": r["revision"],
        "base": view.version, "base_receipt": view.previous,
        "operation": op, "published_at": published_at,
    }
    path.mkdir(mode=0o700)
    (path / "review.json").write_bytes(encode(meta) + b"\n")
    (path / "draft.md").write_bytes(_markdown(r["value"], _reviewed(view, r), r["body"]))
    return {"operation": op, "base": view.version, "revision": r["revision"], "editable": "draft.md"}


def _draft(path):
    path = Path(path)
    meta = decode(_read_file(path / "review.json"))
    require(type(meta) is dict and meta.keys() == META_KEYS and meta["format"] == "manual-preview",
            "malformed draft descriptor")
    raw = _read_file(path / "draft.md")
    require(not any(CONFLICT_LINE.match(line) for line in raw.splitlines()), "unresolved conflict marker")
    first, delim, tail = raw.partition(b"\n")
    require(delim and first.rstrip(b"\r") == b"---", "missing Markdown front matter")
    # Only normalize delimiter CRLF. Leave the reviewed body byte-for-byte.
    end = re.search(rb"\n---\r?\n", tail)
    require(end is not None, "missing Markdown body boundary")
    fields = decode(tail[:end.start()])
    require(type(fields) is dict and fields.keys() == {"value", "reviewed"}, "unknown or missing editable field")
    value, reviewed = fields["value"], fields["reviewed"]
    require(type(value) is str and bool(value.strip()) and len(value) <= 512 and "\n" not in value and "\r" not in value,
            "invalid structured value")
    require(type(reviewed) is list and all(type(x) is str and ids(x) for x in reviewed)
            and len(set(reviewed)) == len(reviewed), "invalid reviewed evidence IDs")
    try:
        body = tail[end.end():].decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("draft body is not UTF-8") from exc
    require(bool(body.strip()), "empty Markdown body")
    return meta, value, reviewed, body, raw


@dataclass(frozen=True)
class _Prepared:
    oid: str
    snapshot: dict
    pair: tuple[dict, dict]
    summary: dict
    previous: tuple[dict, dict] | None


def _prepare(repo, directory, scope):
    root, oid, s = _repo(repo)
    meta, value, reviewed, body, raw = _draft(_outside_authority(root, directory))
    require(type(scope) is str and ids(scope) and meta["scope"] == scope, "edit denied for the selected operator scope")
    require(type(meta["record_id"]) is str and ids(meta["record_id"]), "invalid record ID")
    op = meta["operation"]
    require(type(op) is str and OP_ID.fullmatch(op) is not None, "invalid draft operation ID")
    base = canonical({"id": meta["record_id"], "revision": meta["base"]}, "link")["revision"]
    revision = canonical({"id": meta["record_id"], "revision": meta["revision"]}, "link")["revision"]
    require(1 <= base <= len(s.get("history", [])), "invalid or missing draft base")
    view = replay(s, version=base)
    require(view.previous == meta["base_receipt"], "draft base belongs to a different publication")
    old = _allowed(view.latest.get(meta["record_id"]), scope)
    require(old["revision"] == revision, "draft targets a different record revision")
    require(set(reviewed) == set(_reviewed(view, old)), "draft must reference exactly the prior reviewed evidence")
    require(not view.progress()["gaps"] and view.scanned == len(view.sources), "settle outstanding source intake first")
    at = meta["published_at"]
    require(type(at) is str and instant(at) >= view.last, "synthetic recorded time would move backward")
    require(value != old["value"] or body != old["body"], "draft does not change the record")

    raw_proof = encode({"draft": meta, "markdown_base64": b64encode(raw).decode("ascii")})
    sid = "r-" + op
    did = "d-" + op
    seq = len(view.sources) + 1
    shared = {"level": "private", "policy": "manual-preview", "published_at": at}
    intake = canonical({
        **shared, "operation_id": op + "-receive", "base": base,
        "sources": [{
            "receipt_id": sid, "seq": seq, "origin": "synthetic-operator", "edition": DEFAULT_EDITION,
            "issued": at, "received": at, "sha256": sha(raw_proof),
            "bytes": b64encode(raw_proof).decode("ascii"),
        }],
    }, "mutation")
    correction = deepcopy(old)
    correction.update(
        revision=revision + 1, value=value, body=body, updated_at=at, author="synthetic-operator",
        confidence=None if value != old["value"] else old["confidence"], decision=did,
        evidence=[{"source": sid, "fragment": "manual-draft", "event_group": op, "direction": "for", "grade": "direct"}],
    )
    change = canonical({
        **shared, "operation_id": op + "-apply", "base": base + 1, "scan_to": seq,
        "records": [correction], "decisions": [{
            "id": did, "target": {"id": old["id"], "revision": revision + 1},
            "reviewed": sorted(reviewed) + [sid], "reviewer": "synthetic-operator",
            "at": at, "reason": "Reviewed earlier synthetic basis and confirmed this correction.",
        }],
    }, "mutation")
    pair = (intake, change)
    old_receipts = {e["receipt"]["operation_id"]: e["receipt"] for e in s.get("history", [])}
    matches = tuple(old_receipts.get(m["operation_id"]) for m in pair)
    previous = None
    if any(matches):
        if not all(x is not None and x["payload_sha256"] == digest(m) for m, x in zip(pair, matches)):
            raise Reuse("manual operation ID already used for a different or incomplete publication")
        previous = matches
    elif base != len(s.get("history", [])):
        raise Stale("draft is based on an old publication; stage a fresh edit")

    summary = {
        "approval_sha256": digest(list(pair)), "operation": op, "scope": scope, "record_id": old["id"],
        "base": base, "previous_revision": revision, "new_revision": revision + 1,
        "valid_from": old["valid_from"], "published_at": at,
        "old_value": old["value"], "new_value": value,
        "body_changed": old["body"] != body, "old_body": old["body"], "new_body": body,
        "reviewed": sorted(reviewed), "already_published": previous is not None,
    }
    if previous is None:
        view.append(intake)
        view.append(change)
    return root, _Prepared(oid, s, pair, summary, previous)


def review(repo, directory, *, scope):
    return _prepare(repo, directory, scope)[1].summary


def query(repo, *, scope, anchor, valid_at, version=None, known_at=None):
    _, _, snapshot = _repo(repo)
    return replay(snapshot, version=version, known_at=known_at).query(
        scope=scope, anchor=anchor, valid_at=valid_at,
    )


def apply(repo, directory, *, scope, approve):
    root, p = _prepare(repo, directory, scope)
    require(type(approve) is str and p.summary["approval_sha256"] == approve,
            "approval does not match the current preview; review before publishing")
    if p.previous:
        intake, publication = p.previous
        return {"replayed": True, "intake_receipt": intake, "publication_receipt": publication}
    s = p.snapshot
    view = replay(s)
    intake, publication = [view.append(m) for m in p.pair]
    for req, ack in zip(p.pair, (intake, publication)):
        s["history"].append({"request": req, "receipt": ack})
    try:
        git_bridge._publish_git(root, s, p.oid)
    except Invalid:
        # A racing success is idempotent only when the exact approved payload
        # has been published. We never rebase an operator edit on newer data.
        current, _ = git_bridge.pinned_git(root)
        if current == p.oid:
            raise
        _, changed = _prepare(root, directory, scope)
        if changed.previous and changed.summary["approval_sha256"] == approve:
            intake, publication = changed.previous
            return {"replayed": True, "intake_receipt": intake, "publication_receipt": publication}
        raise Stale("published reference changed while editing")
    return {"replayed": False, "intake_receipt": intake, "publication_receipt": publication}


def run(root):
    root = Path(root)
    repo, work = init_lab(root), root / "editable"
    stage(repo, work, record_id="b", scope="launch", published_at=demo.moment(11))
    before = git_bridge.pinned_git(repo)
    _, _, reviewed, body, _ = _draft(work)
    (work / "draft.md").write_bytes(_markdown("B-corrected", reviewed, body + "\nSynthetic correction.\n"))
    require(before == git_bridge.pinned_git(repo), "editing a draft changed the authority")
    preview = review(repo, work, scope="launch")
    token = preview["approval_sha256"]
    receipt = apply(repo, work, scope="launch", approve=token)
    after = apply(repo, work, scope="launch", approve=token)
    require(after["replayed"] and after["publication_receipt"] == receipt["publication_receipt"], "receipt changed")
    params = {**demo.OPTIONS, "valid_at": demo.day(6)}
    early = query(repo, **params, known_at=demo.moment(6))
    old = query(repo, **params, version=3)
    raw = query(repo, **params, version=4)
    new = query(repo, **params)
    require((early.get("value"), old.get("value"), raw["status"], new.get("value")) == ("A","B","pending","B-corrected"),
            "manual edit changed temporal or intake semantics")
    return {
        "scope": "synthetic-only",
        "editable": "editable/draft.md",
        "authoritative": "published.git",
        "before_first_receipt": early["value"],
        "before_correction": old["value"],
        "intake_only": raw["status"],
        "corrected": new["value"],
        "receipt_versions": [receipt["intake_receipt"]["version"], receipt["publication_receipt"]["version"]],
        "same_retry_returned_original_receipts": after["replayed"],
    }
