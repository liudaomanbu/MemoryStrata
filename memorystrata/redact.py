"""Pure emergency-redaction contract for a supplied logical snapshot.

No filesystem, Git, network, CLI, or MCP entry point. Only a separately
trusted owner controller can supply and authenticate a human confirmation.
"""
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import hmac
import json
import re

from .wire import Invalid, require

_KINDS = ("original", "projection", "snapshot", "workspace", "index", "temporary")
_ROLES = ("API_KEY", "CUSTOM_SECRET", "ID_NUMBER", "PASSWORD", "PRIVATE_KEY", "SESSION_TOKEN")
_REASONS = ("misfiled-credential", "misfiled-sensitive-value")
_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
_DIGEST = re.compile(r"[a-f0-9]{64}")
_REFUSED = "emergency redaction refused"
_MAX_TEXT = 1024 * 1024
_MAX_NODES = 100_000
_MAX_RECORDS = 10_000


@dataclass(frozen=True, slots=True)
class Record:
    id: str
    kind: str
    evidence: tuple[str, ...]
    content: object = field(repr=False)  # UTF-8 text or a bounded JSON-like value.


@dataclass(frozen=True, slots=True)
class Snapshot:
    scope: str
    revision: str
    records: tuple[Record, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Rule:
    role: str
    literal: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class HumanDecision:
    operator: str
    approval: str
    reason: str
    when: str
    origin: str


@dataclass(frozen=True, slots=True)
class RestoreCheckpoint:
    """Independently trusted current control record, never an archive member."""

    digest: str
    rules_mac: str = field(repr=False)


def _need(value):
    require(value, _REFUSED)


def _id(value):
    return type(value) is str and 0 < len(value) <= 64 and _ID.fullmatch(value) is not None


def _digest(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _utf8(value):
    try:
        data = value.encode("utf-8")
    except UnicodeError:
        raise Invalid(_REFUSED) from None
    return data


def _marker(role):
    return f"<REDACTED_{role}>"


def _decision(value):
    _need(type(value) is HumanDecision and type(value.origin) is str and value.origin == "human"
          and _id(value.operator) and _id(value.approval)
          and type(value.reason) is str and value.reason in _REASONS
          and type(value.when) is str and _UTC.fullmatch(value.when) is not None)
    try:
        datetime.fromisoformat(value.when)
    except ValueError:
        raise Invalid(_REFUSED) from None


def _rules(value):
    _need(type(value) is tuple and 1 <= len(value) <= 16)
    for r in value:
        _need(type(r) is Rule and type(r.role) is str and r.role in _ROLES and type(r.literal) is str
              and 4 <= len(r.literal) <= 512 and r.literal.strip()
              and not any(ord(c) < 32 or ord(c) == 127 for c in r.literal)
              and "<REDACTED_" not in r.literal
              and all(r.literal not in _marker(role) for role in _ROLES))
        _utf8(r.literal)
    _need(len({r.literal for r in value}) == len(value))
    return tuple(sorted(value, key=lambda r: (r.role, r.literal)))


def _control_key(key):
    _need(type(key) is bytes and len(key) == 32)


def _binding(key, digest, rules):
    # Kept by the trusted controller, never in the portable audit manifest.
    return hmac.digest(key, _canonical(["memorystrata-redaction-rules", digest,
                       [[r.role, r.literal] for r in rules]]), "sha256").hex()


def _inventory(s):
    _need(type(s) is Snapshot and _id(s.scope) and _id(s.revision)
          and type(s.records) is tuple and len(s.records) <= _MAX_RECORDS)
    ids, edges = {}, 0
    for r in s.records:
        _need(type(r) is Record and _id(r.id) and type(r.kind) is str and r.kind in _KINDS and r.id not in ids
              and type(r.evidence) is tuple and len(r.evidence) <= _MAX_RECORDS
              and all(map(_id, r.evidence)))
        _need(len(set(r.evidence)) == len(r.evidence) and r.id not in r.evidence)
        edges += len(r.evidence)
        _need(edges <= _MAX_NODES)
        ids[r.id] = r
    # Verify references resolve in this input scope and represent an acyclic
    # evidence graph; we never erase nodes, rewrite links or cross partitions.
    children = {key: [] for key in ids}
    remaining = {key: len(r.evidence) for key, r in ids.items()}
    for key, r in ids.items():
        for ref in r.evidence:
            _need(ref in ids)
            children[ref].append(key)
    ready = [key for key, count in remaining.items() if not count]
    seen = 0
    while ready:
        key = ready.pop()
        seen += 1
        for child in children[key]:
            remaining[child] -= 1
            if not remaining[child]:
                ready.append(child)
    _need(seen == len(ids))


def _no_literal(text, rules):
    _need(all(r.literal not in text for r in rules))


def _rewrite(snapshot, rules):
    nodes = chars = replacements = 0
    output, stats = [], {}
    for value in (snapshot.scope, snapshot.revision):
        _no_literal(value, rules)

    def size(text):
        nonlocal chars
        _need(len(text) <= _MAX_TEXT)
        chars += len(_utf8(text))
        _need(chars <= 16 * _MAX_TEXT)

    def replace(text, kind):
        nonlocal replacements
        size(text)
        spans = []
        for rule in rules:
            start = text.find(rule.literal)
            while start != -1:
                spans.append((start, start + len(rule.literal), rule.role))
                replacements += 1
                _need(replacements <= _MAX_NODES)
                start = text.find(rule.literal, start + 1)
        prior, parts = 0, []
        for start, stop, role in sorted(spans):
            # A partially overlapping match has no unique safe replacement.
            _need(start >= prior)
            parts.extend((text[prior:start], _marker(role)))
            prior = stop
            stats[kind, role] = stats.get((kind, role), 0) + 1
        parts.append(text[prior:])
        result = "".join(parts)
        _no_literal(result, rules)
        return result

    def visit(value, kind, depth=0):
        nonlocal nodes
        nodes += 1
        _need(depth <= 20 and nodes <= _MAX_NODES)
        if type(value) is str:
            return replace(value, kind)
        if value is None or type(value) is bool:
            _no_literal(json.dumps(value), rules)
            return value
        if type(value) is int:
            _need(value.bit_length() <= 64)
            _no_literal(str(value), rules)
            return value
        if type(value) is list:
            return [visit(v, kind, depth+1) for v in value]
        if type(value) is dict:
            result = {}
            for key, item in value.items():
                _need(type(key) is str)
                size(key)
                _no_literal(key, rules)  # Never rewrite keys/IDs or silently drop data.
                result[key] = visit(item, kind, depth+1)
            return result
        raise Invalid(_REFUSED)

    for r in snapshot.records:
        for item in (r.id, r.kind, *r.evidence):
            _no_literal(item, rules)
        output.append(Record(r.id, r.kind, r.evidence, visit(r.content, r.kind)))
    return Snapshot(snapshot.scope, snapshot.revision, tuple(output)), [
        {"kind": kind, "role": role, "replacements": stats[kind, role]}
        for kind, role in sorted(stats)
    ]


def emergency_redact(snapshot, rules, decision, *, confirm_owner, control_key):
    """Return (clean snapshot, metadata manifest, private recovery checkpoint).

    confirm_owner is trusted local code, not request data. It must authenticate
    and consume exact one-time human approval for the decision, scope, immutable
    revision and rules. It must not disclose private inputs.
    """
    _decision(decision)
    rules = _rules(rules)
    _control_key(control_key)
    _need(type(snapshot) is Snapshot and _id(snapshot.scope) and _id(snapshot.revision)
          and callable(confirm_owner))
    try:
        confirmed = confirm_owner(decision, snapshot.scope, snapshot.revision, rules)
    except Exception:
        confirmed = False
    _need(confirmed is True)
    _inventory(snapshot)
    clean, counts = _rewrite(snapshot, rules)
    _need(counts)
    manifest = {"format": "memorystrata-redaction-manifest", "scope": snapshot.scope, "revision": snapshot.revision,
                "operator": decision.operator, "approval": decision.approval,
                "reason": decision.reason, "when": decision.when, "status": "verified",
                "roles": sorted({r.role for r in rules}), "counts": counts}
    # Audit material cannot contain the literal, including in metadata.
    _no_literal(_canonical(manifest).decode("utf-8"), rules)
    digest = sha256(_canonical(manifest)).hexdigest()
    return clean, manifest, RestoreCheckpoint(digest, _binding(control_key, digest, rules))


def verify_manifest(manifest, *, expected_digest):
    """Check the metadata against an independently trusted current digest."""
    _need(_digest(expected_digest) and type(manifest) is dict and
          set(manifest) == {"format", "scope", "revision", "operator", "approval",
                            "reason", "when", "status", "roles", "counts"})
    _need(manifest["format"] == "memorystrata-redaction-manifest"
          and type(manifest["status"]) is str and manifest["status"] == "verified" and _id(manifest["scope"])
          and _id(manifest["revision"]))
    _decision(HumanDecision(manifest["operator"], manifest["approval"],
                            manifest["reason"], manifest["when"], "human"))
    roles = manifest["roles"]
    _need(type(roles) is list and len(roles) <= len(_ROLES)
          and all(type(role) is str and role in _ROLES for role in roles)
          and roles == sorted(set(roles)))
    counts = manifest["counts"]
    _need(type(counts) is list and 0 < len(counts) <= len(_KINDS) * len(_ROLES))
    keys = []
    for row in counts:
        _need(type(row) is dict and set(row) == {"kind", "role", "replacements"}
              and type(row["kind"]) is str and row["kind"] in _KINDS
              and type(row["role"]) is str and row["role"] in roles
              and type(row["replacements"]) is int and row["replacements"] > 0)
        keys.append((row["kind"], row["role"]))
    _need(keys == sorted(set(keys)))
    encoded = _canonical(manifest)
    _need(hmac.compare_digest(sha256(encoded).hexdigest(), expected_digest))
    return json.loads(encoded)["scope"]


def apply_before_restore(snapshot, manifest, rules, *, checkpoint, control_key):
    """Verify current independent control data, then transform before replay.

    Snapshot may be older than the incident revision but must have the same
    scope. Nothing is published or written by this function.
    """
    _control_key(control_key)
    _need(type(checkpoint) is RestoreCheckpoint and _digest(checkpoint.rules_mac))
    scope = verify_manifest(manifest, expected_digest=checkpoint.digest)
    rules = _rules(rules)
    _need(hmac.compare_digest(_binding(control_key, checkpoint.digest, rules), checkpoint.rules_mac))
    _need(type(snapshot) is Snapshot and snapshot.scope == scope)
    _inventory(snapshot)
    clean, _ = _rewrite(snapshot, rules)
    return clean
