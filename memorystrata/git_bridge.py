"""Verified Markdown/Git publication and portable import/export."""
from __future__ import annotations

from base64 import b64encode
from io import BytesIO
from pathlib import Path
import os
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from .ledger import _checked_package, attachment, empty, package, unpackage
from .wire import FORMAT, OWNER_REVIEW_FORMAT, Invalid, canonical, decode, encode, require, sha

REF = "refs/heads/published"
MAX_TREE_BYTES = 64 * 1024 * 1024
OBJECT_WRITE_BATCH = 512
_GIT_OPERATIONS = frozenset(("init", "rev-parse", "hash-object", "read-tree",
                            "update-index", "write-tree", "commit-tree",
                            "update-ref", "archive"))


class GitProcessError(Invalid):
    """Recognizable process failure; no claim about the published outcome."""

    def __init__(self, operation, *, returncode=None, timed_out=False):
        self.operation = operation if type(operation) is str and operation in _GIT_OPERATIONS else "unknown"
        self.timed_out = timed_out is True
        self.returncode = returncode if type(returncode) is int and not self.timed_out else None
        super().__init__("Git process unavailable; outcome unknown")


def _git(path, *args, data=None, index=None, init=False, cwd=None):
    system = ("PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TEMP", "TMP")
    env = {key: os.environ[key] for key in system if key in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ATTR_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    cfg = ["git", "-c", "core.hooksPath=" + os.devnull,
           "-c", "core.attributesFile=" + os.devnull, "-c", "commit.gpgsign=false",
           "-c", "user.name=MemoryStrata", "-c", "user.email=synthetic@example.invalid"]
    if not init:
        cfg.append("--git-dir=" + str(Path(path).resolve()))
    # Only Windows Git children suppress a new console. The engine's
    # process flags, non-Windows launches and all Git arguments stay intact.
    launch = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    operation = args[0] if args else None
    try:
        return subprocess.run(cfg + list(args), input=data, env=env, capture_output=True, check=True,
                              timeout=60, cwd=cwd, **launch).stdout
    except subprocess.CalledProcessError as exc:
        raise GitProcessError(operation, returncode=exc.returncode) from None
    except subprocess.TimeoutExpired:
        raise GitProcessError(operation, timed_out=True) from None
    except FileNotFoundError:
        raise GitProcessError(operation) from None


def _files(s, *, after=0, payload=None):
    out = {}
    for c in s.get("history", [])[after:]:
        op, ack = c["request"], c["receipt"]
        header = {"request": {k: v for k, v in op.items() if k not in {"sources","records","decisions"}}, "receipt": ack}
        entry = {"header": header}
        for src in op.get("sources", []):
            sid, digest = src["receipt_id"], src["sha256"]
            entry.setdefault("sources", []).append(sid)
            out[f"objects/{digest}.bin"] = attachment(src)
            meta = {k: v for k, v in src.items() if k != "bytes"}
            out[f"raw/{sid}.json"] = encode(meta) + b"\n"
        for d in op.get("decisions", []):
            did = d["id"]
            entry.setdefault("decisions", []).append(did)
            out[f"decisions/{did}.json"] = encode(d) + b"\n"
        for r in op.get("records", []):
            rid, rev = r["id"], r["revision"]
            entry.setdefault("records", []).append({"id": rid, "revision": rev})
            area = "inbox" if r["status"] == "candidate" else "facts"
            meta = {k: v for k, v in r.items() if k != "body"}
            out[f"scopes/{r['scope']}/{area}/{rid}/r{rev:06}.md"] = b"---\n" + encode(meta) + b"\n---\n" + r["body"].encode()
        out[f"manifest/{ack['version']:06}.json"] = encode(entry) + b"\n"
    out["manifest/header.json"] = encode({
        "format": s["format"], "level": s["level"], "version": len(s.get("history", [])), "package_sha256": sha(package(s) if payload is None else payload),
    }) + b"\n"
    return out


def _write_objects(root, directory, numbers):
    # Bound one Git invocation, not the logical publication. The index
    # and published ref stay untouched until every object is staged.
    oids = []
    for offset in range(0, len(numbers), OBJECT_WRITE_BATCH):
        batch = numbers[offset:offset+OBJECT_WRITE_BATCH]
        staged = _git(root, "hash-object", "-w", "--no-filters", "--stdin-paths",
                      data="".join(i + "\n" for i in batch).encode(), cwd=directory).splitlines()
        require(len(staged) == len(batch), "incomplete object write")
        oids.extend(staged)
    return oids


def _stage(root, snapshot, parent=None, *, after=0):
    require(type(after) is int and 0 <= after <= len(snapshot.get("history", []))
            and (after == 0 or parent is not None), "invalid Git staging prefix")
    expected = package(snapshot)
    # Build a new, unreachable tree in an isolated index. Readers continue
    # to pin their current ref even while another process stages its tree.
    with TemporaryDirectory(prefix="strata-index-", dir=Path(root).resolve()) as work:
        index = Path(work).resolve() / "index"
        if after:
            # Read the physically pinned old tree, never a caller's worktree.
            # Full verification after staging detects any misaligned prefix.
            _git(root, "read-tree", parent, index=index)
        files = _files(snapshot, after=after, payload=expected)
        # Do not use user paths, git filters, or a worktree. Batch blobs by
        # feeding Git generated filenames only. The temporary directory is
        # private and inside the same partition; this trades transient disk space for bounded process count.
        names = sorted(files)
        numbers = [str(i) for i in range(len(names))]
        for name, number in zip(names, numbers, strict=True):
            (index.parent / number).write_bytes(files[name])
        oids = _write_objects(root, index.parent, numbers)
        entries = [b"100644 " + oid + b"\t" + name.encode() + b"\0"
                   for name, oid in zip(names, oids, strict=True)]
        _git(root, "update-index", "-z", "--index-info", data=b"".join(entries), index=index)
        tree = _git(root, "write-tree", index=index).strip().decode("ascii")
        parents = ("-p", parent) if parent else ()
        commit = _git(root, "commit-tree", tree, *parents, "-m", "Publish verified ledger snapshot").strip().decode("ascii")
    require(_read(root, commit) == expected, "git readback differs")
    return commit


def import_git(path, payload):
    """Restore a fully self-contained snapshot into a fresh bare repository."""
    s = unpackage(payload)
    root = Path(path).resolve()
    # Reject a symlink even if its final target doesn't exist.
    Path(path).mkdir(mode=0o700)
    _git(root, "init", "--quiet", "--bare", "--initial-branch=published", "--template=", str(root), init=True)
    commit = _stage(root, s)
    _git(root, "update-ref", REF, commit, "")
    return commit


def _pinned_commit(path):
    return _git(path, "rev-parse", "--verify", REF).strip().decode("ascii")


def pinned_git(path):
    """Read one physically pinned verified portable view and its local ref token."""
    oid = _pinned_commit(path)
    return oid, _read(path, oid)


def pinned_snapshot(path):
    """Use the same verified tree, without reparsing its freshly encoded envelope."""
    oid = _pinned_commit(path)
    return oid, snapshot_archive(archive_bytes(path, oid))


def still_published(path, oid):
    """Check a previously verified publication without reading its tree again."""
    return _pinned_commit(path) == oid


def _publish_git(path, snapshot, expected, *, after=0):
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected), "invalid expected Git commit")
    commit = _stage(path, snapshot, expected, after=after)
    # A lock failure or a different reference leaves old readers untouched.
    _git(path, "update-ref", REF, commit, expected)
    return commit

def _take(files, name):
    require(name in files, "missing referenced Git object")
    return files.pop(name)


def _parse(files):
    h = decode(_take(files, "manifest/header.json"))
    require(type(h) is dict and set(h) == {"format", "level", "version", "package_sha256"}, "bad Git manifest")
    try:
        count = int(h["version"])
    except (ValueError, TypeError) as exc:
        raise Invalid("bad Git version") from exc
    require(0 <= count <= len(files), "invalid Git version")
    records = {}
    for name in list(files):
        if not name.startswith("scopes/") or not name.endswith(".md"):
            continue
        data = files.pop(name)
        require(data.startswith(b"---\n"), "missing Markdown front matter")
        meta, delim, body = data[4:].partition(b"\n---\n")
        require(delim, "truncated Markdown metadata")
        r = decode(meta)
        require(type(r) is dict and "body" not in r, "duplicated Markdown body")
        r["body"] = body.decode("utf-8")
        r = canonical(r, "record")
        area = "inbox" if r["status"] == "candidate" else "facts"
        require(name.startswith(f"scopes/{r['scope']}/{area}/"), "Markdown scope or candidate area mismatch")
        key = r["id"], r["revision"]
        require(key not in records, "duplicate Markdown identity")
        records[key] = r
    s = empty(h["level"])
    require(h["format"] == FORMAT
            or (h["format"] == OWNER_REVIEW_FORMAT and h["level"] == "private"), "unsupported Git format")
    s["format"] = h["format"]
    blobs = set()
    for i in range(1, count + 1):
        entry = decode(_take(files, f"manifest/{i:06}.json"))
        require(type(entry) is dict and "header" in entry and entry.keys() <= {"header","records","sources","decisions"}, "Git operation envelope")
        c = entry["header"]
        require(type(c) is dict and set(c) == {"request","receipt"} and type(c["request"]) is dict, "Git operation header")
        op = c["request"]
        require(not (op.keys() & {"sources","records","decisions"}), "duplicate inline Markdown data")
        for sid in entry.get("sources", []):
            src = decode(_take(files, f"raw/{sid}.json"))
            require(type(src) is dict and src.get("receipt_id") == sid and "bytes" not in src, "Git source metadata")
            name = f"objects/{src.get('sha256')}.bin"
            require(name in files, "missing raw bytes")
            src["bytes"] = b64encode(files[name]).decode()
            blobs.add(name)
            op.setdefault("sources", []).append(src)
        for did in entry.get("decisions", []):
            d = decode(_take(files, f"decisions/{did}.json"))
            require(type(d) is dict and d.get("id") == did, "Git decision identity mismatch")
            op.setdefault("decisions", []).append(d)
        for ref in entry.get("records", []):
            link = canonical(ref, "link")
            key = link["id"], link["revision"]
            require(key in records, "missing Markdown version")
            op.setdefault("records", []).append(records.pop(key))
        s.setdefault("history", []).append(c)
    for name in blobs:
        files.pop(name)
    require(not records and not files, "unreferenced Git data")
    verified, payload = _checked_package(s)
    require(sha(payload) == h["package_sha256"], "Git manifest digest mismatch")
    return verified, payload


def archive_bytes(path, oid):
    # A commit (not the tree expression) also pins the archive timestamp.
    # Read the actual tree on every access, including warm-cache hits.
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid), "invalid Git object identity")
    raw = _git(path, "archive", "--format=tar", oid)
    require(len(raw) <= MAX_TREE_BYTES, "Git tree too large for this experiment")
    return raw


def _read(path, oid):
    return parse_archive(archive_bytes(path, oid))


def parse_archive(raw):
    return _verified_archive(raw)[1]


def snapshot_archive(raw):
    """Same full verification as export, without reading the freshly built envelope twice."""
    return _verified_archive(raw)[0]


def _verified_archive(raw):
    files = {}
    try:
        # Do not extract paths or honor symlinks, permissions, or devices.
        with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
            for m in archive:
                if m.isdir():
                    continue
                require(m.isfile() and m.name not in files, "unexpected Git tree member")
                member = archive.extractfile(m)
                require(member is not None, "unreadable Git member")
                files[m.name] = member.read()
        return _parse(files)
    except (UnicodeError, KeyError, ValueError, TypeError, tarfile.TarError) as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("unreadable Markdown/Git snapshot") from exc


def export_git(path):
    return pinned_git(path)[1]
