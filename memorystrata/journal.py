"""A project journal built on the same portable Git authority.

Every input/control event retains its original logical identity as a source.
The Git commit contains both the input and changed Markdown cards, never a
second authoritative projection. SQLite remains an optional transfer test.
"""
from __future__ import annotations

from base64 import b64encode
from copy import deepcopy
import json
from pathlib import Path

from . import authority, git_bridge
from .book import Book, POLICY, exact, name
from .ledger import Ledger, attachment, empty, instant, package
from .security import SECURITY_OPS, protected, rank, screen
from .wire import DECISION_FORMAT, REJECTION_FORMAT, LEVELS, FORMAT, OWNER_REVIEW_FORMAT, Invalid, Reuse, Stale, canonical, decode, digest, encode, require, sha


def parse(raw):
    """Reject duplicate keys before parsing application-level JSON numbers."""
    try:
        obj = json.loads(encode(decode(raw)))
        encode(obj)
        return obj
    except (ValueError, OverflowError, RecursionError) as exc:
        raise Invalid("invalid project JSON") from exc


def stable(item):
    return encode(json.loads(json.dumps(item, sort_keys=True, allow_nan=False)))


def _project(book, event, changed, head):
    at, uid = event["at"], event["id"]
    raw = stable(event)
    receipt = {"receipt_id": uid, "seq": head.version+1, "origin": event["op"],
               "edition": POLICY, "issued": event["data"].get("issued", "unknown")
               if event["op"] == "capture" else "unknown",
               "received": at, "sha256": sha(raw), "bytes": b64encode(raw).decode()}
    records, decisions = [], []
    for key, card in sorted(changed.items()):
        scope, anchor, when = key
        identity = "k-" + digest(list(key))[:56]
        last = head.latest.get(identity)
        revision = last["revision"]+1 if last else 1
        slot = card["status"]
        status = {"ready": "accepted", "pending": "candidate"}.get(slot, slot)
        if when == "unknown":
            status = "candidate"
        if not last and status == "retracted":
            continue
        evidence = sorted(book.by_key[key], key=lambda c: c["id"])
        review = card["review"]
        if review:
            # A prior reviewer never implicitly reviews subsequent arrivals.
            # Other active and challenging IDs remain in the card and stream.
            d = book.events[review]
            evidence = [c for c in evidence if c["id"] in d["data"]["reviewed"]]
            decisions.append({
                "id": "d-" + digest([identity, revision, review])[:56],
                "target": {"id": identity, "revision": revision},
                "reviewed": sorted({c["receipt"] for c in evidence}),
                "reviewer": d["data"]["actor"], "at": d["at"], "reason": d["data"]["reason"],
            })
        value = card.get("value") or ("[stop]" if card.get("kind") == "stop" else "[" + slot + "]")
        refs = [{"source": c["receipt"], "fragment": c["fragment"],
                 "event_group": book.raw[c["receipt"]].get("trace", c["receipt"]),
                 "direction": c["direction"], "grade": c["grade"]} for c in evidence]
        body = f"# {scope} / {anchor} · {when}\n\n{slot}\n\n{value}\n"
        rec = {
            "id": identity, "revision": revision, "kind": "state",
            "level": head.level, "scope": scope, "anchor": anchor,
            "valid_from": when, "timezone": book.zones[scope, anchor], "value": value, "status": status,
            "confidence": (card["estimate"]["probabilities"] or {}).get(card.get("value")),
            "created_at": last["created_at"] if last else at, "updated_at": at,
            "author": POLICY, "evidence": refs, "body": body,
            "extensions": {"project": card},
        }
        if review:
            rec["decision"] = decisions[-1]["id"]
        records.append(rec)
    return canonical({"operation_id": uid, "base": head.version, "level": head.level,
                      "policy": POLICY, "published_at": at, "sources": [receipt],
                      "scan_to": head.version+1, "records": records, "decisions": decisions}, "mutation")


def _validate_native_owner_new_source(book, event, previous_version):
    """A new native receipt cannot upgrade a source accepted before this batch."""
    data = event.get("data", {})
    if event.get("op") != "security-owner-turn" or type(data) is not dict or data.get("ingress") != "native-hook":
        return
    source = book.security_history.admissions.get(data.get("source_receipt"))
    require(source is not None and source["op"] == "capture"
            and source["position"] > previous_version,
            "native owner source was not newly accepted in this publication")


def same_submission(event, recorded):
    """Allow the original request to retry a server-enriched review."""
    fields = {"review": "attestation", "task": "acceptance_clock"}
    op = event.get("op")
    if type(op) is str and op == recorded.get("op") and op in fields:
        recorded = deepcopy(recorded)
        if isinstance(event.get("data"), dict) and fields[op] not in event["data"]:
            recorded["data"].pop(fields[op], None)
    # Source acceptance metadata is server-authored. An exact retry of the
    # earlier input may omit it but never replace or reinterpret it.
    if "admission" not in event and "admission" in recorded:
        recorded = {k: v for k, v in recorded.items() if k != "admission"}
    return stable(event) == stable(recorded)


def attestation(book, event, level):
    """Capture the exact review boundary; never accept a caller's summary."""
    d = event["data"]
    exact(d, "actor anchor when reviewed choose reason", "attestation partial_selection")
    scope, anchor, when = event["scope"], d["anchor"], d["when"]
    key = scope, anchor, when
    require(name(scope) and name(anchor) and type(when) is str and key in book.cards, "invalid review slot")
    previous = book.effective(key)
    sources = []
    for c in sorted(book.by_key[key], key=lambda item: item["id"]):
        raw = book.raw[c["receipt"]]
        sources.append({
            "claim": {k: v for k, v in c.items() if k != "key"},
            "active": c["id"] in previous["active"],
            "origin": raw["origin"], "edition": raw["edition"],
            "issued": raw.get("issued", "unknown"),
            "received": book.events[c["receipt"]]["at"],
            "source_sha256": sha(stable(book.events[c["receipt"]])),
            "attachment_sha256": raw.get("attachment", {}).get("sha256"),
        })
    chosen = next((row["claim"] for row in sources if row["claim"]["id"] == d["choose"]), None)
    result = {"format": REJECTION_FORMAT if d["choose"] is None else DECISION_FORMAT, "level": level, "scope": scope, "anchor": anchor,
            "effective": when, "timezone": book.zones[scope, anchor], "recorded": event["at"],
            "by": d["actor"], "reason": d["reason"], "selected": chosen,
            "sources": sources, "previous": previous.get("prior_rejection") or previous["review"],
            "prior_state": previous["status"],
            "prior_value": previous.get("value"), "parameters": previous["parameters"],
            "conflicts": previous["causes"]}
    if "partial_selection" in d:
        rid = book._partial_resolution(scope, key, d)
        require(rid is not None and level == "private", "invalid partial review scope")
        queued = book.queue[rid]
        result["partial_selection"] = {
            **d["partial_selection"], "source_sha256": sha(stable(book.events[rid])),
            "options": [c for c in queued["partial_candidates"] if c["anchor"] == anchor],
            "other_source_blockers": book.other_pending_sources(scope, anchor, rid),
            "other_pending": sorted(set(book.raw[rid]["targets"])
                                     - set(queued.get("partial_approved", [])) - {anchor}),
        }
    result["basis"] = book.review_basis(scope)
    return result


def _append(snapshot, head, book, event, *, publish=False, expected_entry=None):
    if (event.get("op") == "assess" and isinstance(event.get("data"), dict)
            and event["data"].get("outcome") == "partial"):
        require(head.level == "private", "partial assessment is only supported in the private partition")
    inspected = event
    data = event.get("data")
    if type(data) is dict and ((event.get("op") == "capture" and {"owner_review", "owner_source"} & data.keys())
                               or event.get("op") in ("owner-intake-review", "owner-intake-date")):
        require(head.level == "private", "owner-reserved intake is private-only")
        if event["op"] == "owner-intake-review":
            # The replay layer verifies the digest from the exact raw record.
            # Do not mistake random digits in this protocol field for PII.
            inspected = {**event, "data": {k: v for k, v in data.items() if k != "basis"}}
    if event.get("op") == "review" and isinstance(event.get("data"), dict):
        require("attestation" in event["data"], "missing review receipt")
        expected = attestation(book, event, head.level)
        require(stable(event["data"]["attestation"]) == stable(expected),
                "review receipt does not match the reviewed version")
        if "basis" in expected:
            # Only the recomputed scope-prefix digest is protocol material.
            # Coincidental digit runs in it do not describe a person. The
            # authenticated event bytes, all source/reason text and every
            # other field still retain their original validation.
            inspected = {**event, "data": {**event["data"], "attestation": {
                k: v for k, v in expected.items() if k != "basis"}}}
    if event.get("op") in SECURITY_OPS:
        require(head.level == "private", "security control originals require the private partition")
    # The protocol metadata has its own strict shape/value validation in
    # SecurityHistory. Do not interpret the key authorization as a password.
    # All business payload bytes remain screened by the existing boundary.
    if "admission" in inspected:
        inspected = {k: v for k, v in inspected.items() if k != "admission"}
    require(rank(screen(inspected)) <= rank(head.level), "requires a higher partition")
    if event.get("op") == "capture" and isinstance(event.get("data"), dict) and "attachment" in event["data"]:
        require(protected(head.level) and event["data"].get("authority") is True,
                "opaque media requires operator inspection in a restricted partition")
    changed = book.accept(event, publish=publish)
    if event.get("op") == "owner-intake-date":
        require(rank(screen(book.raw[event["id"]])) <= rank(head.level),
                "verified date source requires a higher partition")
    if event.get("op") == "capture" and type(data) is dict and "owner_review" in data:
        # Changed in the same Git ref publication as the first reserved event.
        # Keep it even after a review settles; history still has the new rule.
        snapshot["format"] = OWNER_REVIEW_FORMAT
    req = _project(book, event, changed, head)
    ack, request_bytes, receipt_bytes = head._append(req)
    if expected_entry is not None:
        # Compare exact bytes of both independently reconstructed objects.
        # The Ledger just produced their canonical wire bytes for the chain;
        # walking a second whole copy of the history is unnecessary.
        require(request_bytes == encode(expected_entry["request"])
                and receipt_bytes == encode(expected_entry["receipt"]), "unverified project projection")
    snapshot.setdefault("history", []).append({"request": req, "receipt": ack})
    return ack


def _reconstruct(level, entries):
    head, book, snapshot = Ledger(level), Book(), empty(level)
    for event, expected_entry in entries:
        _append(snapshot, head, book, event, expected_entry=expected_entry)
    require(book.cards == book.rerun(), "incremental projection differs from whole-key replay")
    return snapshot, head, book


def reconstruct(level, events):
    """Rebuild all Markdown and decision links using immutable inputs only."""
    return _reconstruct(level, ((deepcopy(event), None) for event in events))


def read_snapshot(s, *, version=None, known_at=None):
    require(version is None or known_at is None, "one cutoff only")
    require(s.get("format") in (FORMAT, OWNER_REVIEW_FORMAT), "unsupported project format")
    history = s.get("history", [])
    require(type(history) is list, "invalid publication history")
    require(version is None or type(version) is int and 0 <= version <= len(history), "invalid version")
    if known_at is not None:
        require(type(known_at) is str, "timestamp required")
        cutoff = instant(known_at)
        history = [item for item in history if instant(item["request"]["published_at"]) <= cutoff]
    elif version is not None:
        history = history[:version]
    def entries():
        for entry in history:
            # The whole-array wire comparison also checked the entry keys
            # and their order; preserve that check before using the pair.
            require(type(entry) is dict and tuple(entry) == ("request", "receipt"),
                    "unverified project projection")
            op = entry["request"]
            require(op["policy"] == POLICY and len(op.get("sources", [])) == 1, "not a project stream")
            yield parse(attachment(op["sources"][0])), entry

    result = _reconstruct(s["level"], entries())
    if version is None and known_at is None:
        require(s["format"] == result[0]["format"], "owner-review capability does not match project history")
    return result


def validate_lineage(book, event):
    """New writes cannot relabel a measured group or repurpose an audit."""
    op = event.get("op")
    if op not in ("audit", "parameters"):
        return
    data = event.get("data")
    require(type(data) is dict and name(data.get("anchor")), "measurement anchor required")
    for old in book.events.values():
        prior = old["data"]
        if old["op"] != op or old["scope"] != event.get("scope"):
            continue
        if op == "audit":
            sample, origin = data.get("sample"), prior["sample"]
            require(type(sample) is dict, "sample object required")
            if origin["event"] == sample.get("event"):
                require(all(origin[k] == sample.get(k) for k in ("role", "channel")),
                        "measurement cannot switch split or channel")
                if prior["anchor"] == data["anchor"]:
                    require(origin == sample, "measurement changed; use a new checked event")
        else:
            # A collection profile may be used on more than one field in
            # this scope. A group ID must keep its measurement identity.
            cfg = data.get("config")
            require(type(cfg) is dict and type(cfg.get("groups")) is dict, "measurement groups required")
            for key, group in cfg["groups"].items():
                previous = prior["config"]["groups"].get(key)
                if previous:
                    require(type(group) is dict and all(group.get(k) == previous[k]
                            for k in ("axis", "version", "conditions", "grade")),
                            "use a new group for a different axis, version, condition or grade")


def recovery_packet(level, events):
    """Serialize already verified owner-side inputs in the original format."""
    obj = {"protocol": POLICY, "level": level, "events": list(events)}
    return stable({"journal": obj, "sha256": sha(stable(obj))})


def verified_journal(data):
    """Check the complete journal envelope before replay or creating any target."""
    exact(data, "journal sha256")
    body = data["journal"]
    exact(body, "protocol level events")
    require(body["protocol"] == POLICY and type(body["level"]) is str and body["level"] in LEVELS
            and type(body["events"]) is list and sha(stable(body)) == data["sha256"], "damaged journal")
    return body


class _CommitOutcomeUnknown(Invalid):
    """Controlled publication was attempted but its result cannot be proved."""


class Journal:
    """Owner-only interface. Broker sessions must use narrower operations."""

    def __init__(self, path):
        self.path = Path(path)

    @classmethod
    def create(cls, path, level="private"):
        authority.initialize(path, level)
        return cls(path)

    def read(self, *, version=None, known_at=None):
        _, snapshot = git_bridge.pinned_snapshot(self.path)
        return read_snapshot(snapshot, version=version, known_at=known_at)[2]

    def security_view(self, *, accepted, governance):
        """Project historical security visibility from the verified *full* head.

        Do not first truncate the journal: a later tombstone must still mask
        an earlier view. This returns metadata/status only, never raw turns
        or payloads and never an action capability.
        """
        book = self.read()
        require(type(accepted) is int and type(governance) is int
                and 0 <= accepted <= book.version and 0 <= governance <= book.version,
                "invalid security cutoffs")
        return book.security_history.view(accepted=accepted, governance=governance)

    def commit(self, events, *, expected=None):
        """Ordinary trusted operator entry; never an owner-turn issuance API."""
        require(type(events) is list and events and all(type(event) is dict
                and event.get("op") not in SECURITY_OPS and "admission" not in event
                for event in events), "security originals require a controlled entry")
        return self._commit(events, expected=expected)

    def _commit_security(self, events, *, expected):
        """Internal controlled-engine publication; not a CLI or model tool."""
        require(type(expected) is int and type(events) is list and events
                and all(type(item) is dict and (item.get("op") in SECURITY_OPS
                    or (item.get("op") == "capture" and "admission" in item))
                        for item in events), "invalid controlled security batch")
        # Native ordinary OwnerTurnReceipt is a distinct protected receipt,
        # but its exact original is accepted in the SAME atomic publication.
        for index, item in enumerate(events):
            data = item.get("data", {})
            if item["op"] == "security-owner-turn" and type(data) is dict and data.get("ingress") == "native-hook":
                require(index > 0 and events[index-1].get("op") == "capture"
                        and events[index-1].get("id") == data.get("source_receipt"),
                        "native owner source not in the same controlled batch")
        return self._commit(events, expected=expected, controlled=True)

    def _commit(self, events, *, expected=None, controlled=False):
        require(type(events) is list and events, "batch required")
        oid, raw_snapshot = git_bridge.pinned_snapshot(self.path)
        snapshot, head, book = read_snapshot(raw_snapshot)
        old = head.version
        replies = []
        for event in events:
            require(type(event) is dict and name(event.get("id")), "event identity")
            uid = event["id"]
            if uid in book.events:
                if not same_submission(event, book.events[uid]):
                    raise Reuse("event changed on retry")
                replies.append(head.receipts[uid])
                continue
            if expected is not None and (type(expected) is not int or expected != old):
                raise Stale("refresh the project base before committing")
            event = parse(stable(event))
            _validate_native_owner_new_source(book, event, old)
            validate_lineage(book, event)
            if event.get("op") == "review" and isinstance(event.get("data"), dict):
                if "attestation" not in event["data"]:
                    event["data"]["attestation"] = attestation(book, event, head.level)
            if event.get("op") == "task":
                from .tasks import EXACT_ACCEPTANCE, uses_exact_acceptance
                if uses_exact_acceptance(book, event.get("scope"), event.get("data")):
                    require(not ("acceptance_clock" in event["data"])
                            or event["data"]["acceptance_clock"] == EXACT_ACCEPTANCE, "invalid task acceptance clock")
                    event["data"]["acceptance_clock"] = EXACT_ACCEPTANCE
            replies.append(_append(snapshot, head, book, event, publish=True))
        if old == head.version:
            return replies
        require(book.cards == book.rerun(), "affected-key mismatch")
        if controlled:
            # After entering the actual publisher, an exception alone can
            # no longer prove absence of the write. Re-read the exact
            # authoritative head; never issue a second publication here.
            publish_attempted = False
            try:
                publish_attempted = True
                git_bridge._publish_git(self.path, snapshot, oid, after=old)
            except Exception:
                try:
                    current, verified = git_bridge.pinned_snapshot(self.path)
                    _, new, winner = read_snapshot(verified)
                    if current != oid:
                        if all(item["id"] in winner.events and
                               same_submission(item, winner.events[item["id"]]) for item in events):
                            return [new.receipts[item["id"]] for item in events]
                        raise _CommitOutcomeUnknown("controlled publication outcome unknown")
                except Exception:
                    if publish_attempted:
                        raise _CommitOutcomeUnknown("controlled publication outcome unknown") from None
                    raise
                # A clean re-read of the unchanged authoritative base can
                # establish a failed attempt. Preserve the original error.
                raise
            return replies
        try:
            git_bridge._publish_git(self.path, snapshot, oid, after=old)
        except Invalid:
            current, verified = git_bridge.pinned_snapshot(self.path)
            if current == oid:
                raise
            _, new, winner = read_snapshot(verified)
            for item in events:
                if item["id"] not in winner.events:
                    raise Stale("published project base changed") from None
                if not same_submission(item, winner.events[item["id"]]):
                    raise Reuse("event identity used concurrently") from None
            return [new.receipts[item["id"]] for item in events]
        return replies

    def _recover_empty(self, events):
        """Import validated original events only into a new quarantined workspace."""
        require((self.path.parent/"incomplete").is_file(), "recovery target already enabled")
        oid, base = git_bridge.pinned_snapshot(self.path)
        require(not base.get("history"), "recovery target must be empty")
        if not events:
            return
        snapshot, head, book = reconstruct(base["level"], [])
        for record in events:
            event = deepcopy(record)
            _append(snapshot, head, book, event)
        require(book.cards == book.rerun(), "recovery replay mismatch")
        git_bridge._publish_git(self.path, snapshot, oid)

    def inputs(self):
        """A control-plane recovery package, not a recall/search response."""
        _, snapshot = git_bridge.pinned_snapshot(self.path)
        _, head, book = read_snapshot(snapshot)
        return recovery_packet(head.level, book.events.values())

    @classmethod
    def rebuild(cls, path, payload):
        body = verified_journal(parse(payload))
        snapshot, _, _ = reconstruct(body["level"], body["events"])
        authority.restore(path, package(snapshot))
        return cls(path)
