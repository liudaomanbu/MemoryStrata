"""Portable P1-2 protocol, independent of either storage adapter."""
from __future__ import annotations

import hashlib
import json
from json.encoder import encode_basestring
import math
import re
from decimal import Decimal

PROJECT_POLICY = "project"
DEFAULT_EDITION = "default"
DECISION_FORMAT = "decision"
REJECTION_FORMAT = "rejection"
FORMAT = "memorystrata.p12"
# An opt-in transport fence. Older parsers must reject both this snapshot
# and any generic same-path writer that doesn't enforce its pending state.
OWNER_REVIEW_FORMAT = "memorystrata.p12/owner-review"
ORDER = ("public", "private", "sensitive", "restricted")
LEVELS = frozenset(ORDER)


class Invalid(ValueError):
    """Input or snapshot cannot be verified."""


def project_policy(policy):
    """Recognize only the current project policy; obsolete reserved names are not generic."""
    if not isinstance(policy, str) or policy.startswith("project-"):
        raise Invalid("unknown project policy")
    return policy == PROJECT_POLICY


class Reuse(Invalid):
    """An operation identity was used for a different request."""


class Stale(Invalid):
    """An operation named an outdated logical version."""


def require(condition, reason):
    if not condition:
        raise Invalid(reason)


class Number(str):
    """Opaque JSON numbers retain lexemes, including large integers."""


def _pairs(pairs):
    seen = set()
    for key, _ in pairs:
        low = key.lower()
        require(low not in seen, "duplicate JSON key")
        seen.add(low)
    return dict(pairs)


def decode(data):
    try:
        return json.loads(
            data.decode("utf-8") if isinstance(data, bytes) else data,
            object_pairs_hook=_pairs,
            parse_int=Number,
            parse_float=Number,
            parse_constant=lambda _: require(False, "non-finite number"),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Invalid("invalid UTF-8 JSON") from exc


def _float(n):
    require(math.isfinite(n), "non-finite number")
    if n == 0:
        return "-0" if math.copysign(1, n) < 0 else "0"
    candidate = repr(n)
    if 1e-6 <= abs(n) < 1e21:
        out = format(Decimal(candidate), "f")
        return out.removesuffix(".0")
    mantissa, power = f"{Decimal(candidate):e}".split("e")
    # Go's compact JSON exponent has an explicit sign and no leading zeroes.
    return mantissa.removesuffix(".0") + "e" + f"{int(power):+d}"


def _string(s):
    quoted = encode_basestring(s)
    # Most protocol fields and base64 attachments need none of Go's extra
    # escapes. Keep replacements local to the affected key or value.
    if "&" in quoted or "<" in quoted or ">" in quoted:
        quoted = quoted.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
    if not quoted.isascii():
        quoted = quoted.replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")
    return quoted


def _json(x):
    if type(x) is Number:
        require(re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", x), "bad opaque number")
        return str(x)
    if type(x) is str:
        return _string(x)
    if x is None:
        return "null"
    if x is True:
        return "true"
    if x is False:
        return "false"
    if type(x) is int:
        return str(x)
    if type(x) is float:
        return _float(x)
    if type(x) is list:
        return "[" + ",".join(_json(v) for v in x) + "]"
    if type(x) is dict:
        return "{" + ",".join(_string(k) + ":" + _json(v) for k, v in x.items()) + "}"
    raise Invalid("not a JSON value")


def encode(x):
    try:
        return _json(x).encode("utf-8")
    except (UnicodeError, RecursionError, TypeError, ValueError) as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("cannot encode JSON") from exc


def sha(b):
    return hashlib.sha256(b).hexdigest()


def digest(item):
    return sha(encode(item))


# The protocol field order and omitempty behavior are intentionally stated
# here rather than inherited from SQLite columns, Markdown or alphabetical order.
GAP = (("reason", "s"), ("retry_when", "s"), ("excluded_anchors", "?*s"))
SOURCE = (
    ("receipt_id", "s"), ("seq", "i"), ("origin", "s"), ("edition", "s"),
    ("issued", "s"), ("received", "s"), ("sha256", "s"), ("bytes", "?s"), ("gap", "?gap"),
)
EVIDENCE = (("source", "s"), ("fragment", "s"), ("event_group", "s"), ("direction", "s"), ("grade", "s"))
LINK = (("id", "s"), ("revision", "i"))
DECISION = (
    ("id", "s"), ("target", "link"), ("reviewed", "*s"), ("reviewer", "s"),
    ("at", "s"), ("reason", "s"),
)
RECORD = (
    ("id", "s"), ("revision", "i"), ("kind", "s"), ("level", "s"), ("scope", "s"),
    ("anchor", "s"), ("valid_from", "s"), ("timezone", "s"), ("value", "?s"), ("status", "s"),
    ("confidence", "f"), ("created_at", "s"), ("updated_at", "s"), ("author", "s"),
    ("decision", "?s"), ("evidence", "*evidence"), ("links", "?*link"),
    ("body", "?s"), ("extensions", "?raw"),
)
MUTATION = (
    ("operation_id", "s"), ("base", "i"), ("level", "s"), ("published_at", "s"), ("policy", "s"),
    ("sources", "?*source"), ("records", "?*record"), ("decisions", "?*decision"),
    ("scan_to", "?i"), ("resolve", "?*i"),
)
RECEIPT = (
    ("operation_id", "s"), ("version", "i"), ("previous_receipt_sha256", "s"),
    ("payload_sha256", "s"), ("affected", "*s"),
)
COMMIT = (("request", "mutation"), ("receipt", "receipt"))
SNAPSHOT = (("format", "s"), ("level", "s"), ("history", "?*commit"))
ENVELOPE = (("snapshot", "snapshot"), ("sha256", "s"))
SCHEMA = {
    "gap": GAP, "source": SOURCE, "evidence": EVIDENCE, "link": LINK,
    "decision": DECISION, "record": RECORD, "mutation": MUTATION,
    "receipt": RECEIPT, "commit": COMMIT, "snapshot": SNAPSHOT, "envelope": ENVELOPE,
}
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")


def _field(x, kind):
    if kind.startswith("*"):
        require(type(x) is list, "expected an array")
        return [_field(v, kind[1:]) for v in x]
    if kind == "s":
        require(type(x) is str, "expected a string")
        return x
    if kind == "i":
        require(type(x) is int or (type(x) is Number and INTEGER.fullmatch(x)), "expected an integer")
        try:
            i = int(x)
        except ValueError as exc:
            raise Invalid("integer bounds") from exc
        require(-(1 << 63) <= i < (1 << 63), "integer bounds")
        return i
    if kind == "f":
        if x is None:
            return None
        require(type(x) in {Number, int, float}, "expected a number or null")
        try:
            y = float(x)
        except (OverflowError, ValueError) as exc:
            raise Invalid("invalid confidence") from exc
        require(math.isfinite(y), "non-finite confidence")
        return y
    if kind == "raw":
        require(type(x) is dict, "expected an object for extensions")
        return dict(sorted(x.items()))  # nested key order and numbers are retained
    return canonical(x, kind)


def canonical(x, shape):
    order = SCHEMA[shape]
    require(type(x) is dict, f"expected {shape} object")
    require(not (x.keys() - {n for n, _ in order}), f"unrecognized {shape} field")
    out = {}
    for name, spec in order:
        optional = spec.startswith("?")
        if optional and (name not in x or x[name] is None):
            continue
        require(name in x, f"missing {shape}.{name}")
        value = _field(x[name], spec.removeprefix("?"))
        if optional and not value:
            continue
        out[name] = value
    # Serialization also checks UTF-8, including escaped surrogate halves.
    return out


def receipt(operation_id, version, previous, affected, payload_sha256):
    return canonical(
        {
            "operation_id": operation_id,
            "version": version,
            "previous_receipt_sha256": previous,
            "payload_sha256": payload_sha256,
            "affected": sorted(affected),
        },
        "receipt",
    )
