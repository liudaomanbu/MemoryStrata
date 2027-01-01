"""Synthetic fixtures and end-to-end demo. No models or network."""
from base64 import b64encode
from copy import deepcopy
from importlib.resources import files
from pathlib import Path

from . import storage
from .ledger import Invalid, Reuse, Stale, replay, unpackage
from .wire import DEFAULT_EDITION, canonical, encode, require, sha

VECTOR_DIGEST = "b68fda2339bb51e39a22b5b6d0a200e71b40074578b2559f85c924c6d802862a"
FULL_DIGEST = "d16d155daa195d223cbb0fce9279d33ae59f879845d74582df33b5772fce3880"
OPTIONS = {"scope": "launch", "anchor": "launch.channel"}


def day(d):
    return f"2031-03-{d:02}"


def moment(d):
    return day(d) + "T10:00:00Z"


def operation(n, date):
    return {
        "operation_id": f"o-{n}", "base": n - 1, "level": "private",
        "published_at": moment(date), "policy": "synthetic",
    }


def source(seq, sid, when):
    b = ("synthetic\0" + sid + "\n样本\r\n").encode() + b"\xff"
    return {
        "receipt_id": sid, "seq": seq, "origin": "dispatch", "edition": DEFAULT_EDITION, "issued": "unknown",
        "received": when, "sha256": sha(b), "bytes": b64encode(b).decode(),
    }


def evidence(sid):
    return {"source": sid, "fragment": "page-1", "event_group": "event-" + sid, "direction": "for", "grade": "direct"}


def record(rid, value, d, m, sid):
    return {
        "id": rid, "revision": 1, "kind": "state", "level": m["level"], **OPTIONS,
        "valid_from": day(d), "timezone": "Asia/Shanghai", "value": value, "status": "accepted",
        "confidence": 0.91, "created_at": m["published_at"], "updated_at": m["published_at"],
        "author": "fixture", "evidence": [evidence(sid)], "body": f"Synthetic transition {rid}.\n",
    }


def fixture():
    raw = files("memorystrata").joinpath("data/late-v3.json").read_bytes()
    baseline = unpackage(raw)
    a, c, b = [v["request"] for v in baseline["history"]]

    stop = operation(4, 11)
    end = record("end", "", 7, stop, "r-stop")
    end["kind"] = "stop"
    stop.update(sources=[source(4, "r-stop", moment(11))], scan_to=4, records=[end])

    correction = operation(5, 12)
    removed = deepcopy(end)
    removed.update(
        revision=2, updated_at=moment(12), status="retracted", evidence=[evidence("r-correction")],
        body="The stop was extracted in error; it was never a real transition.",
    )
    correction.update(sources=[source(5, "r-correction", moment(12))], scan_to=5, records=[removed])

    conflict = operation(6, 13)
    again = source(7, "r-b-again", moment(13))
    for k in ("sha256", "bytes"):
        again[k] = b["sources"][0][k]
    z = record("z", "Z", 5, conflict, "r-z")
    z["status"] = "disputed"
    guess = record("guess", "UNCONFIRMED", 6, conflict, "r-b-again")
    guess.update(status="candidate", confidence=None)
    guess["evidence"][0]["event_group"] = "event-r-b"
    conflict.update(sources=[source(6, "r-z", moment(13)), again], scan_to=7, records=[z, guess])

    resolve = operation(7, 14)
    settled = deepcopy(z)
    settled.update(revision=2, status="retracted", updated_at=moment(14), decision="review-conflict",
                   body="Reviewed both reports; withdraw this competing interpretation.")
    decision = {
        "id": "review-conflict", "target": {"id": "z", "revision": 2}, "reviewed": ["r-b", "r-z"],
        "reviewer": "synthetic-reviewer", "at": moment(14), "reason": "Reviewed the listed synthetic reports.",
    }
    resolve.update(decisions=[decision], records=[settled])

    batch = operation(8, 15)
    batch["sources"] = [source(n, f"r-{n}", moment(15)) for n in range(8, 104)]
    batch["sources"][102-8]["gap"] = {
        "reason": "decoder failed", "retry_when": "decoder repaired", "excluded_anchors": ["manual.format"],
    }
    fmt = record("format", "markdown", 15, batch, "r-103")
    fmt.update(scope="manual", anchor="manual.format", links=[{"id": "b", "revision": 1}])
    batch.update(scan_to=103, records=[fmt])

    repair = operation(9, 16)
    repair.update(resolve=[102], records=[record("d", "D", 18, repair, "r-102")])

    tail = operation(10, 19)
    tail["sources"] = [source(104, "r-104", moment(19))]
    scan = operation(11, 20)
    scan["scan_to"] = 104
    return [canonical(op, "mutation") for op in (a,c,b,stop,correction,conflict,resolve,batch,repair,tail,scan)]


def _answer(snapshot, v, d):
    return replay(snapshot, version=v).query(**OPTIONS, valid_at=day(d))


def verify(snapshot):
    # Historical queries are version-exact, not relative to the migration date.
    cases = [
        (2, 6, "ready", "A"), (3, 6, "ready", "B"),
        (3, 8, "ready", "C"), (4, 7, "absent", None),
        (5, 7, "ready", "B"), (6, 6, "disputed", None),
        (7, 6, "ready", "B"), (8, 15, "pending", None),
    ]
    for version, d, status, value in cases:
        a = _answer(snapshot, version, d)
        require((a["status"], a.get("value")) == (status, value), f"unexpected answer at v{version}, day {d}")
    v = replay(snapshot)
    require(v.progress() == {"head": 103, "scanned": 103, "gaps": [102]}, "lost unresolved gap")
    manual = v.query(scope="manual", anchor="manual.format", valid_at=day(15))
    require(manual.get("value") == "markdown", "unrelated query was blocked")
    known = replay(snapshot, known_at=moment(6)).query(**OPTIONS, valid_at=day(6))
    require(known["version"] == 1 and known.get("value") == "A", "wrong recorded-time cutoff")
    stable = v.evidence("b", 1)
    require(stable["decision"]["id"] == "confirm-b" and stable["record"]["confidence"] == 0.17,
            "human review or probability altered")


def run(root, *, git=False):
    root = Path(root)
    source, target = root / "source.sqlite", root / "restored.sqlite"
    ops = fixture()
    storage.initialize(source)
    for op in ops[:8]:
        storage.commit(source, op)
    snapshot, _ = storage.load(source)
    verify(snapshot)
    expected = storage.export(source)
    require(sha(expected) == FULL_DIGEST, "cross-language vector mismatch")
    (root / "snapshot.json").write_bytes(expected + b"\n")
    storage.restore(target, expected)

    if git:
        from .git_bridge import import_git, export_git
        first = root / "first.git"
        last = root / "roundtrip.git"
        middle = root / "bridge.sqlite"
        import_git(first, expected)
        storage.restore(middle, export_git(first))
        import_git(last, storage.export(middle))
        require(expected == export_git(last), "Git roundtrip changed export")
    else:
        middle = target
    want = snapshot["history"][2]["receipt"]
    for db in (source, target, middle):
        require(storage.commit(db, ops[2]) == want, "lost idempotent receipt")
        other = deepcopy(ops[2])
        other["policy"] = "different"
        try:
            storage.commit(db, other)
        except Reuse:
            pass
        else:
            raise Invalid("accepted modified operation")
        other["operation_id"] = "new"
        try:
            storage.commit(db, other)
        except Stale:
            pass
        else:
            raise Invalid("accepted stale base")
        require(expected == storage.export(db), "a failed write changed the export")

    for op in ops[8:]:
        storage.commit(target, op)
    recovered, _ = storage.load(target)
    for version, d, expected_value, expected_status in [
        (9, 17, "C", "ready"), (9, 18, "D", "ready"),
        (10, 19, None, "pending"), (11, 19, "D", "ready"),
    ]:
        a = _answer(recovered, version, d)
        require(a.get("value") == expected_value and a["status"] == expected_status, "gap recovery or schedule boundary")
    # Stable operation inputs can be applied independently via the public CLI.
    (root / "retry-o-3.json").write_bytes(encode(ops[2]) + b"\n")
    return {
        "storage": "Markdown/Git -> SQLite -> fresh Git" if git else "SQLite -> portable JSON -> fresh SQLite",
        "snapshot_sha256": FULL_DIGEST, "versions": 8, "receipts": 103,
        "day_6_known_then": "A", "day_6_read_later": "B",
        "day_7_then_corrected": "absent -> B", "dispute_then_reviewed": "disputed -> B",
        "retry_o_3": 3, "gap": "S=H=103, Q={102}; related pending, unrelated ready",
        "recovery": "102 resolved; D only effective from day 18; late 104 pending until scanned",
    }
