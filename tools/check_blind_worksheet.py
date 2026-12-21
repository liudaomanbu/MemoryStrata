"""Check an independent blind worksheet against its blank template, offline."""
import argparse
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys


MAX_BYTES = 4 * 1024 * 1024  # Same input limit as evaluate_extraction.py.
TABLE_KEYS = {"format", "snapshot", "cases"}
ROW_KEYS = {"receipt", "sha256", "expect"}
SLOT_KEYS = {"anchor", "when", "kind", "direction", "values", "qualifiers"}
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
UTC_SECOND = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
SNAPSHOT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DIGEST = re.compile(r"[0-9a-f]{64}")


class Refused(ValueError):
    def __init__(self, code, *, table=None, row=None, slot=None):
        super().__init__(code)
        self.report = {"status": "refused", "error": code}
        self.report.update({k: v for k, v in (("table", table), ("row", row), ("slot", slot))
                            if v is not None})


class DuplicateKey(ValueError):
    pass


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("invalid_arguments")  # argv may contain sensitive paths.


def unique_object(pairs):
    obj, keys = {}, set()
    for key, value in pairs:
        # The current wire parser also rejects case-insensitive collisions.
        lower = key.lower()
        if lower in keys:
            raise DuplicateKey
        keys.add(lower)
        obj[key] = value
    return obj


def invalid_constant(_token):
    raise ValueError


def read_table(path, table):
    try:
        if not path.is_file():
            raise OSError
        with path.open("rb") as stream:
            data = stream.read(MAX_BYTES + 1)
    except OSError:
        raise Refused("unreadable_input", table=table) from None
    if len(data) > MAX_BYTES:
        raise Refused("input_too_large", table=table)
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                         parse_constant=invalid_constant)
        # Reject escaped non-scalar strings and non-finite decoded numbers.
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return obj
    except DuplicateKey:
        raise Refused("duplicate_json_key", table=table) from None
    except (ValueError, RecursionError, OverflowError):
        raise Refused("invalid_json", table=table) from None


def matches(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def time_grain(value):
    try:
        if matches(DAY, value):
            date.fromisoformat(value)
            return "day"
        if matches(UTC_SECOND, value):
            datetime.fromisoformat(value[:-1])
            return "utc_second"
    except ValueError:
        pass
    return None


def nonblank(value):
    return type(value) is str and bool(value.strip())


def check_slots(slots, row):
    # Mirror the scorer's structural rules. Source citations and other
    # ledger-dependent checks intentionally remain with evaluate_extraction.
    if type(slots) is not list or len(slots) > 32:
        raise Refused("invalid_slots", table="completed", row=row)
    seen = set()
    for index, entry in enumerate(slots, 1):
        def fail(code):
            raise Refused(code, table="completed", row=row, slot=index)

        if type(entry) is not dict or not SLOT_KEYS <= entry.keys() <= SLOT_KEYS | {"until"}:
            fail("slot_fields")
        anchor, when, kind, direction = (entry[k] for k in ("anchor", "when", "kind", "direction"))
        until = entry.get("until")
        grain = time_grain(when)
        if not matches(NAME, anchor):
            fail("invalid_anchor")
        if grain is None and when != "unknown":
            fail("invalid_effective_time")
        if kind not in ("state", "stop", "event", "pattern"):
            fail("invalid_kind")
        if direction not in ("for", "against"):
            fail("invalid_direction")
        if until is not None and (grain is None or grain != time_grain(until)
                                  or when >= until or kind in ("event", "stop")):
            fail("invalid_until")
        key = (anchor, when, kind, direction, until)
        if key in seen:
            fail("duplicate_slot")
        seen.add(key)
        values, qualifiers = entry["values"], entry["qualifiers"]
        if (type(values) is not list or not 1 <= len(values) <= 16
                or not (values == [None] if kind == "stop" else all(map(nonblank, values)))
                or len(set(values)) != len(values)):
            fail("invalid_values")
        if (type(qualifiers) is not list or len(qualifiers) > 16
                or not all(map(nonblank, qualifiers)) or len(set(qualifiers)) != len(qualifiers)
                or not all(q in (v or "") for v in values for q in qualifiers)):
            fail("invalid_qualifiers")


def table_rows(obj, table):
    if type(obj) is not dict or obj.keys() != TABLE_KEYS:
        raise Refused("table_fields", table=table)
    if obj["format"] != "blind-extraction-v1":
        raise Refused("invalid_format", table=table)
    if not matches(SNAPSHOT, obj["snapshot"]):
        raise Refused("invalid_snapshot", table=table)
    cases = obj["cases"]
    if type(cases) is not list or not 1 <= len(cases) <= 1000:
        raise Refused("invalid_row_count", table=table)
    return cases


def identify(row, table, index):
    if type(row) is not dict or row.keys() != ROW_KEYS:
        raise Refused("row_fields", table=table, row=index)
    if not matches(NAME, row["receipt"]):
        raise Refused("invalid_receipt", table=table, row=index)
    if not matches(DIGEST, row["sha256"]):
        raise Refused("invalid_digest", table=table, row=index)
    return row["receipt"], row["sha256"]


def check(template, completed):
    expected = {}
    digests = set()
    for index, row in enumerate(table_rows(template, "template"), 1):
        receipt, digest = identify(row, "template", index)
        if row["expect"] is not None:
            raise Refused("template_not_blank", table="template", row=index)
        if receipt in expected or digest in digests:
            raise Refused("duplicate_row", table="template", row=index)
        expected[receipt] = (digest, index)
        digests.add(digest)

    rows = table_rows(completed, "completed")
    if completed["snapshot"] != template["snapshot"]:
        raise Refused("snapshot_mismatch", table="completed")
    seen = set()
    counts = {"rows": len(rows), "unjudged": 0, "negative": 0, "positive": 0, "slots": 0}
    for index, row in enumerate(rows, 1):
        receipt, digest = identify(row, "completed", index)
        if receipt in seen:
            raise Refused("duplicate_row", table="completed", row=index)
        if receipt not in expected:
            raise Refused("unexpected_row", table="completed", row=index)
        if digest != expected[receipt][0]:
            raise Refused("digest_mismatch", table="completed", row=index)
        seen.add(receipt)
        labels = row["expect"]
        if labels is None:
            counts["unjudged"] += 1
        else:
            check_slots(labels, index)
            counts["positive" if labels else "negative"] += 1
            counts["slots"] += len(labels)
    for receipt, (_, position) in expected.items():
        if receipt not in seen:
            raise Refused("missing_row", table="template", row=position)
    return {"status": "incomplete" if counts["unjudged"] else "structure_ok", "counts": counts}


def main():
    parser = Arguments(description=__doc__)
    parser.add_argument("--template", required=True, type=Path)
    parser.add_argument("--completed", required=True, type=Path)
    try:
        args = parser.parse_args()
        result = check(read_table(args.template, "template"),
                       read_table(args.completed, "completed"))
    except Refused as exc:
        print(json.dumps(exc.report, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
