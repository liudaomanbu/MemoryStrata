"""Replay already assessed evidence. The ledger itself never scores a claim."""
from __future__ import annotations

import base64
import binascii
from copy import deepcopy
from datetime import date, datetime, timedelta
from io import BytesIO
import re

from .wire import (
    FORMAT, OWNER_REVIEW_FORMAT, REJECTION_FORMAT, project_policy, LEVELS, Invalid, Reuse, Stale, canonical, decode, digest, encode,
    receipt, require, sha,
)

ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
INSTANT = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,9}))?Z\Z")
EFFECTIVE_UTC_ZONES = ("UTC", "Etc/UTC")
ZONE = re.compile(r"(?:UTC|[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+)\Z")


def ids(*values):
    return all(ID.fullmatch(s) for s in values)


def day(s):
    try:
        return bool(DAY.fullmatch(s) and date.fromisoformat(s))
    except ValueError:
        return False


def instant(s):
    m = INSTANT.fullmatch(s)
    require(m is not None, "expected a UTC timestamp")
    sec, frac = m.groups()
    try:
        datetime.fromisoformat(sec)
    except ValueError as exc:
        raise Invalid("invalid UTC timestamp") from exc
    # Nanoseconds are significant for equal-second publication comparisons.
    return sec, (frac or "").ljust(9, "0")


def exact_effective(s):
    """UTC seconds, canonical and distinct from legacy date-only evidence."""
    m = INSTANT.fullmatch(s) if type(s) is str else None
    if m is None or m.group(2) is not None:
        return False
    try:
        instant(s)
        return True
    except Invalid:
        return False


def effective_time(s):
    return type(s) is str and (day(s) or exact_effective(s))


def cites_effective(s, fragment):
    # A timestamp embedded inside a longer identifier is not a citation.
    return re.search(r"(?<![0-9A-Za-z_])"+re.escape(s)+r"(?![0-9A-Za-z_])", fragment) is not None


def effective_tick(s):
    """Discrete prior day semantics stay unchanged; precise points last one second."""
    if exact_effective(s):
        return (datetime.fromisoformat(s[:-1])+timedelta(seconds=1)).isoformat(timespec="seconds")+"Z"
    return (date.fromisoformat(s)+timedelta(days=1)).isoformat()


def attachment(src):
    try:
        b = base64.b64decode(src.get("bytes", ""), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise Invalid("invalid attachment bytes") from exc
    require(b and base64.b64encode(b).decode("ascii") == src.get("bytes"), "empty or noncanonical attachment")
    require(sha(b) == src["sha256"], "attachment sha256 mismatch")
    return b


def synthesis_inputs(book, scope, upstream):
    """Closed, typed lineage for compiled views; navigation never enters here.

    Resolve each pointer against the actual primitive in the pinned project
    book. Project control-event receipts are not layer-three capture evidence.
    """
    require(type(upstream) is list and upstream, "synthesis needs direct evidence")
    seen = set()
    for ref in upstream:
        require(type(ref) is dict, "invalid upstream evidence")
        kind, uid = ref.get("kind"), ref.get("id")
        require(type(kind) is str and kind in ("source", "state", "event", "pattern")
                and type(uid) is str and ids(uid), "unsupported upstream evidence kind")
        expected = {"kind", "id", "revision"} if kind == "pattern" else {"kind", "id"}
        require(ref.keys() == expected and (kind, uid) not in seen, "invalid upstream evidence pointer")
        seen.add((kind, uid))
        if kind == "source":
            book._original(scope, uid)
        elif kind == "pattern":
            pattern = book.pattern_view(scope, uid)
            require(pattern.get("revision") == ref["revision"] and pattern["status"] == "accepted", "pattern no longer confirmed at this revision")
        else:
            claim = book.claims.get(uid)
            require(claim and claim["kind"] == kind and claim["key"][0] == scope,
                    "missing base primitive")
            key = claim["key"]
            card = book.effective(key)
            require(card["status"] == "ready" and uid in card.get("support", ())
                    and not book.pending(scope, key[1])
                    and not book.requires_verification(scope, key[1], key[2], card),
                    "base primitive is not ready")
            book._original(scope, claim["receipt"])


class Ledger:
    """An in-memory, version-pinned projection built from immutable operations."""

    def __init__(self, level):
        require(level in LEVELS, "unsupported partition level")
        self.level = level
        self.project = None
        self.version = 0
        self.previous = ""
        self.last = None
        self.sources = {}
        self.records = {}
        self.latest = {}
        self.decisions = {}
        self.receipts = {}
        self.gaps = {}
        self.scanned = 0
        self.zones = {}

    def matches(self, m):
        key = m["operation_id"]
        prior = self.receipts.get(key)
        if prior is None:
            return None
        if prior["payload_sha256"] != digest(m):
            raise Reuse("operation ID reused with different content")
        return prior

    def _source(self, raw, t):
        sid = raw["receipt_id"]
        seq = raw["seq"]
        require(ids(sid, raw["origin"], raw["edition"]) and seq == len(self.sources) + 1 and sid not in self.sources, "receipt identity or sequence")
        when = instant(raw["received"])
        require(when <= t, "receipt arrives after its publication")
        require(raw["issued"] == "unknown" or instant(raw["issued"]) <= when, "source issued after its receipt")
        attachment(raw)
        if "gap" in raw:
            gap = raw["gap"]
            require(gap["reason"] and gap["retry_when"] and ids(*gap.get("excluded_anchors", [])), "gap metadata")
            self.gaps[seq] = gap
        self.sources[sid] = raw

    def _usable(self, sid):
        src = self.sources.get(sid)
        return src and src["seq"] <= self.scanned and src["seq"] not in self.gaps

    def _decision(self, d, t):
        who, key = d["reviewer"], d["id"]
        when = instant(d["at"])
        require(ids(key, who) and d["reason"] and d["reviewed"] and key not in self.decisions and when <= t, "decision metadata")
        require(
            all(self._usable(sid) and instant(self.sources[sid]["received"]) <= when for sid in d["reviewed"]),
            "unavailable or unreviewed source for decision",
        )
        self.decisions[key] = d

    def _follows_rejection(self, old, new):
        """A scoped rejection is not an approval of a different option.

        Keep the strict decision lineage for all other records, even if
        someone supplies a plausible-looking opaque extension. Check the
        actual prior refusal and field, not just its projected status.
        Full project replay separately recalculates eligibility and coverage.
        """
        if not self.project or old["status"] == "accepted" or new["status"] != "accepted":
            return False
        prior = old.get("extensions", {}).get("project")
        current = new.get("extensions", {}).get("project")
        if not isinstance(prior, dict) or not isinstance(current, dict):
            return False
        rid = current.get("prior_rejection")
        if not isinstance(rid, str) or prior.get("review") != rid or current.get("review") is not None:
            return False
        source = self.sources.get(rid)
        if not source or source["origin"] != "review":
            return False
        event = decode(attachment(source))
        detail = event.get("data") if isinstance(event, dict) else None
        proof = detail.get("attestation") if isinstance(detail, dict) else None
        if not isinstance(proof, dict) or proof.get("format") != REJECTION_FORMAT:
            return False
        if (current.get("status") != "ready" or current.get("value") != new.get("value")
                or "selected" not in proof or not isinstance(proof.get("sources"), list)):
            return False
        for row in proof["sources"]:
            claim = row.get("claim") if isinstance(row, dict) else None
            if not isinstance(claim, dict):
                return False
            if (claim.get("direction") == "for" and claim.get("kind") == current.get("kind")
                    and claim.get("value") == current.get("value")
                    and (claim.get("kind") == "event" or claim.get("until") == current.get("until"))):
                return False
        return (event.get("id") == rid and event.get("op") == "review"
                and event.get("scope") == old["scope"]
                and detail.get("anchor") == old["anchor"]
                and detail.get("when") == old["valid_from"] == new["valid_from"]
                and "choose" in detail and detail["choose"] is None and proof.get("selected") is None)

    def _record(self, r, published_at):
        rid, rev, anchor = r["id"], r["revision"], r["anchor"]
        kind, value, status, when, prob = r["kind"], r.get("value"), r["status"], r["valid_from"], r["confidence"]
        require(
            ids(rid, r["scope"], anchor, r["author"]) and r["level"] == self.level
            and bool(r.get("body")) and r["updated_at"] == published_at and r["evidence"],
            "record identity, author, body, level or publication",
        )
        require(day(when) or (self.project and exact_effective(when) and r["timezone"] in EFFECTIVE_UTC_ZONES)
                or (status == "candidate" and when == "unknown"), "invalid or missing effective date or UTC time")
        zone = r["timezone"]
        require(ZONE.fullmatch(zone) and self.zones.get((r["scope"], anchor), zone) == zone, "invalid or inconsistent timezone label")
        self.zones[r["scope"], anchor] = zone
        require((kind == "state" and value) or (kind == "stop" and not value), "invalid state/stop value")
        require(status in {"accepted", "candidate", "disputed", "retracted"}, "invalid record status")
        require(prob is None or 0 <= prob <= 1, "invalid confidence")
        old = self.latest.get(rid)
        if old is None:
            require(rev == 1 and r["created_at"] == published_at and status != "retracted", "invalid first revision")
        else:
            require(
                rev == old["revision"] + 1 and all(r[k] == old[k] for k in ("created_at", "scope", "anchor", "kind")),
                "invalid revision lineage",
            )
            require(not old.get("decision") or r.get("decision") or self._follows_rejection(old, r),
                    "cannot replace human review without a new review")
        reviewed = set()
        if "decision" in r:
            d = self.decisions.get(r["decision"])
            require(d and (d["target"]["id"], d["target"]["revision"]) == (rid, rev), "decision target mismatch")
            reviewed = set(d["reviewed"])
        for e in r["evidence"]:
            require(
                self._usable(e["source"]) and e["fragment"] and ids(e["event_group"], e["grade"])
                and e["direction"] in {"for", "against"}
                and (not reviewed or e["source"] in reviewed),
                "invalid or unavailable evidence",
            )
        if status == "accepted" and not reviewed:
            require(prob is not None and any(e["direction"] == "for" for e in r["evidence"]), "unsupported acceptance")
        require(all(k != "" for k in r.get("extensions", {})), "empty extension key")
        self.records[rid, rev] = r
        self.latest[rid] = r

    def append(self, m):
        """Internal replay. Discard this projection if validation fails."""
        ack, _, _ = self._append(m)
        return ack

    def _append(self, m):
        # Return the exact canonical bytes whose hashes enter the chain. The
        # snapshot writers reuse them for the enclosing manifest, not raw blobs.
        if m["base"] != self.version:
            raise Stale("base version is stale")
        project = project_policy(m["policy"])
        require(self.project is None or self.project == project, "cannot mix project and legacy streams")
        self.project = project
        t = instant(m["published_at"])
        require(ids(m["operation_id"], m["policy"]) and m["level"] == self.level, "operation identity or partition")
        require(m["operation_id"] not in self.receipts and (self.last is None or t >= self.last), "duplicate or out-of-order publication")
        affected = set()
        for item in m.get("sources", []):
            self._source(item, t)
            affected.add("source:" + item["receipt_id"])
        scan = m.get("scan_to", 0)
        if scan:
            require(self.scanned <= scan <= len(self.sources), "scan frontier")
            if self.scanned < scan:
                affected.add("scan")
                self.scanned = scan
        for n in m.get("resolve", []):
            require(n <= self.scanned and n in self.gaps, "resolution without scanned gap")
            del self.gaps[n]
            affected.add(f"gap:{n}")
        for d in m.get("decisions", []):
            self._decision(d, t)
            affected.add("decision:" + d["id"])
        seen = set()
        for r in m.get("records", []):
            require(r["id"] not in seen, "duplicate record in one publication")
            self._record(r, m["published_at"])
            seen.add(r["id"])
            affected.add(f"record:{r['id']}@{r['revision']}")
        covered = set()
        for r in m.get("records", []):
            for e in r["evidence"]:
                covered.add(self.sources[e["source"]]["seq"])
            for link in r.get("links", []):
                require((link["id"], link["revision"]) in self.records, "missing pinned record")
        require(set(m.get("resolve", [])) <= covered, "resolved gap without a linked assessment")
        for d in m.get("decisions", []):
            target = d["target"]["id"], d["target"]["revision"]
            require(target[0] in seen and self.records.get(target, {}).get("decision") == d["id"], "orphan decision")
        require(affected, "empty operation")
        request_bytes = encode(m)
        ack = receipt(m["operation_id"], self.version + 1, self.previous, affected, sha(request_bytes))
        receipt_bytes = encode(ack)
        self.version, self.previous, self.last = ack["version"], sha(receipt_bytes), t
        self.receipts[m["operation_id"]] = ack
        return ack, request_bytes, receipt_bytes

    def progress(self):
        return {
            "head": len(self.sources),
            "scanned": self.scanned,
            "gaps": sorted(n for n in self.gaps if n <= self.scanned),
        }

    def query(self, *, scope, anchor, valid_at):
        require(not self.project, "use project query for journal freshness and access checks")
        require(ids(scope, anchor) and day(valid_at), "invalid query scope, anchor or effective date")
        progress = self.progress()
        result = {"status": "pending", "version": self.version, "progress": progress}
        if progress["head"] > self.scanned or any(anchor not in g.get("excluded_anchors", []) for g in self.gaps.values()):
            return result
        choices, future = [], []
        start = ""
        for r in self.latest.values():
            when = r["valid_from"]
            if r["scope"] != scope or r["anchor"] != anchor or r["status"] in {"candidate", "retracted"}:
                continue
            if when > valid_at:
                future.append(when)
            elif when >= start:
                if when > start:
                    choices.clear()
                    start = when
                choices.append(r)
        result["status"] = "absent"
        if future:
            result["until"] = min(future)
        if not choices:
            return result
        result["from"] = start
        result["timezone"] = self.zones[scope, anchor]
        result["records"] = [
            {"id": r["id"], "revision": r["revision"]} for r in sorted(choices, key=lambda r: r["id"])
        ]
        result["sources"] = sorted({e["source"] for r in choices for e in r["evidence"]})
        result["decisions"] = sorted(d for r in choices if (d := r.get("decision")))
        kinds = {(r["kind"], r.get("value")) for r in choices}
        if len(kinds) != 1 or any(r["status"] == "disputed" for r in choices):
            result["status"] = "disputed"
        elif choices[0]["kind"] == "state":
            result.update(status="ready", value=choices[0]["value"])
        return result

    def evidence(self, rid, revision):
        r = self.records.get((rid, revision))
        require(r is not None, "record or revision not in this snapshot")
        ids = {e["source"] for e in r["evidence"]}
        d = self.decisions.get(r.get("decision"))
        if d:
            ids.update(d["reviewed"])
        return deepcopy({
            "record": r,
            "decision": d,
            "receipts": [
                {k: v for k, v in self.sources[sid].items() if k != "bytes"}
                for sid in sorted(ids)
            ],
        })


def empty(level):
    require(level in LEVELS, "unsupported partition level")
    return {"format": FORMAT, "level": level}


class _SnapshotWriter:
    """Stream the canonical snapshot to a package buffer or manifest hash."""

    def __init__(self, write, fmt, level):
        self.write = write
        self.started = False
        write(b'{"format":' + encode(fmt) + b',"level":' + encode(level))

    def entry(self, request, receipt):
        self.write(b',' if self.started else b',"history":[')
        self.started = True
        self.write(b'{"request":')
        self.write(request)
        self.write(b',"receipt":')
        self.write(receipt)
        self.write(b'}')

    def finish(self):
        self.write(b']}' if self.started else b'}')


def replay(s, *, version=None, known_at=None, _transport=False, _write=None):
    require(s["format"] == FORMAT
            or (_transport and s["format"] == OWNER_REVIEW_FORMAT and s["level"] == "private"),
            "unsupported protocol; owner-review history requires the project reader")
    require(version is None or known_at is None, "choose one publication cutoff")
    history = s.get("history", [])
    require(version is None or 0 <= version <= len(history), "version outside of snapshot")
    deadline = instant(known_at) if known_at is not None else None
    p = Ledger(s["level"])
    writer = _SnapshotWriter(_write, s["format"], s["level"]) if _write is not None else None
    for c in history if version is None else history[:version]:
        req = c["request"]
        if deadline is not None and instant(req["published_at"]) > deadline:
            break
        ack, request_bytes, receipt_bytes = p._append(req)
        require(ack == c["receipt"], "missing or changed operation receipt")
        if writer is not None:
            writer.entry(request_bytes, receipt_bytes)
    if writer is not None:
        writer.finish()
    return p


def _checked_package(s):
    """Stamp one canonical snapshot after independently replaying every portable receipt."""
    s = canonical(s, "snapshot")
    # Only freshly encoded, replay-verified pairs enter this private buffer.
    # Do not re-encode the full history or expose any partially verified data.
    buffer = BytesIO()
    replay(s, _transport=True, _write=buffer.write)
    raw = buffer.getvalue()
    fingerprint = sha(raw).encode("ascii")
    return s, b''.join((b'{"snapshot":', raw, b',"sha256":"', fingerprint, b'"}'))


def package(s):
    return _checked_package(s)[1]


def unpackage(data):
    env = canonical(decode(data), "envelope")
    require(digest(env["snapshot"]) == env["sha256"], "snapshot digest mismatch")
    replay(env["snapshot"], _transport=True)
    return env["snapshot"]
