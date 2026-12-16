"""Build independent, synthetic databases and exercise the guarded read path."""
from pathlib import Path

from . import demo, storage
from .isolation import Gate
from .wire import require, sha

ROUTE = ("launch", "launch.channel")
FORM = ("launch", "launch.format")
HIDDEN = ("console", "console.note")
CATALOGUE = {ROUTE: "sensitive", FORM: "private", HIDDEN: "private"}
# Independently known synthetic heads, not constructed from a restored DB.
FLOORS = {"private": 1, "sensitive": 1}

LOW_OLD = "SYNTHETIC-LOW-OLD"
HIGH_VALUE = "SYNTHETIC-HIGH-CANARY"
HIGH_ID = "r-high-proof"
OTHER_SCOPE_VALUE = "SYNTHETIC-OTHER-SCOPE"


def _record(rid, key, val, op, sid, day):
    r = demo.record(rid, val, day, op, sid)
    r.update(scope=key[0], anchor=key[1])
    return r


def populate(root):
    """Trusted writer creates the synthetic fixture, never a session operation."""
    root = Path(root)
    low, high = root / "private.sqlite", root / "sensitive.sqlite"
    public_op = demo.operation(1, 1)
    public_op["sources"] = [
        demo.source(1, "r-low-route", demo.moment(1)),
        demo.source(2, "r-low-form", demo.moment(1)),
        demo.source(3, "r-other-scope", demo.moment(1)),
    ]
    public_op["scan_to"] = 3
    public_op["records"] = [
        _record("prior", ROUTE, LOW_OLD, public_op, "r-low-route", 1),
        _record("format", FORM, "markdown", public_op, "r-low-form", 1),
        _record("separate", HIDDEN, OTHER_SCOPE_VALUE, public_op, "r-other-scope", 1),
    ]

    restricted_op = demo.operation(1, 3)
    restricted_op.update(level="sensitive", scan_to=1)
    restricted_op["sources"] = [demo.source(1, HIGH_ID, demo.moment(3))]
    restricted_op["records"] = [_record("replacement", ROUTE, HIGH_VALUE, restricted_op, HIGH_ID, 3)]
    storage.initialize(low, snapshot=storage.from_operations([public_op]))
    storage.initialize(high, snapshot=storage.from_operations([restricted_op], level="sensitive"))
    return {"private": low, "sensitive": high}


def query(handle, key, **kwargs):
    return handle.query(scope=key[0], anchor=key[1], valid_at=demo.day(6), **kwargs)


def run(root):
    root = Path(root)
    paths = populate(root)
    gate = Gate(routes=CATALOGUE, stores=paths, minimum_versions=FLOORS)
    no_grant = gate.issue()
    low = gate.issue(scopes=["launch"], levels=["private"])
    high = gate.issue(scopes=["launch"], levels=["private", "sensitive"])

    check = {
        "without_grant": query(no_grant, ROUTE),
        "other_scope": query(low, HIDDEN),
        "private_request_needing_sensitive": query(low, ROUTE),
        "unrelated_permitted_anchor": query(low, FORM),
        "session_write": low.submit(scope="console", operation={"kind": "synthetic-write-intent"}),
    }
    require(check["without_grant"] == {"status": "denied"}, "missing grant allowed")
    require(check["other_scope"] == {"status": "denied"}, "other scope was allowed")
    require(check["private_request_needing_sensitive"] == {
        "status": "permission_required", "required_level": "sensitive",
    }, "lower partition fallback or disclosure")
    require(check["unrelated_permitted_anchor"] == {"status": "ready", "value": "markdown"},
            "unrelated allowed query blocked")
    require(check["session_write"] == {"status": "denied"}, "session write allowed")
    visible = query(high, ROUTE)
    require(visible == {"status": "ready", "value": HIGH_VALUE}, "authorized sensitive query did not work")
    # Even this synthetic result is not printed in the low projection.
    check["authorized_sensitive"] = {"status": visible["status"]}

    gate.revoke(high)
    check["revoked_session_historical_query"] = query(high, ROUTE, version=1)
    require(check["revoked_session_historical_query"] == {"status": "denied"}, "revocation resurrected by old cutoff")

    low_only = root / "restored-private.sqlite"
    bundle = storage.export(paths["private"])
    require(HIGH_VALUE.encode() not in bundle and HIGH_ID.encode() not in bundle, "partition export copied high canary")
    storage.restore(low_only, bundle)
    isolated_restore = Gate(routes=CATALOGUE, stores={"private": low_only}, minimum_versions=FLOORS)
    restored_low = isolated_restore.issue(scopes=["launch"], levels=["private"])
    restored_high = isolated_restore.issue(scopes=["launch"], levels=["private", "sensitive"])
    check["restored_private_only"] = query(restored_low, ROUTE)
    check["restored_private_only_with_high_grant"] = query(restored_high, ROUTE)
    require(check["restored_private_only"] == check["private_request_needing_sensitive"], "restored old lower fallback")
    require(check["restored_private_only_with_high_grant"] == {"status": "pending"}, "missing restored partition treated as ready")
    require(storage.export(low_only) == bundle, "private restore changed its source")
    older = root / "older-sensitive.sqlite"
    storage.initialize(older, level="sensitive")  # valid version 0, not the expected head
    old_restore = Gate(
        routes=CATALOGUE, stores={"private": low_only, "sensitive": older}, minimum_versions=FLOORS,
    )
    reader = old_restore.issue(scopes=["launch"], levels=["private", "sensitive"])
    check["verified_but_older_restore"] = query(reader, ROUTE)
    require(check["verified_but_older_restore"] == {"status": "pending"}, "old partition mistaken as complete")
    return {
        "scope": "synthetic-only",
        "application_checks": check,
        "private_snapshot_sha256": sha(bundle),
        "physical_files": "separate SQLite files",
        "os_isolation": "not enforced; same-user direct file access remains possible",
    }
