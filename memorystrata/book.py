"""Project event protocol and deterministic, whole-key settlement.

The trusted operator chooses provenance, policy, review and scope. Proposals
only cite spans. This module neither executes free text nor authorizes clients.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256

from .calibration import Calibration, name
from .ledger import (EFFECTIVE_UTC_ZONES, ZONE, cites_effective, day, effective_tick,
                     effective_time, exact_effective, instant, synthesis_inputs)
from .wire import DEFAULT_EDITION, PROJECT_POLICY as POLICY, REJECTION_FORMAT, Invalid, encode, require
from .security import PHYSICAL_MINIMUM, SECURITY_OPS, SecurityHistory, route_allowed

BASE_GRADES = ("direct", "reported", "inferred")


class _ReviewPrefixes(dict):
    """Rolling hashes also have to survive verified-view isolation."""

    def __deepcopy__(self, memo):
        # hashlib objects are intentionally not picklable. Copy their
        # state, rather than sharing mutation between verified views.
        return type(self)((scope, prefix.copy()) for scope, prefix in self.items())


def exact(obj, required, optional=""):
    required = set(required.split())
    require(type(obj) is dict and required <= obj.keys() <= required | set(optional.split()),
            "unexpected or missing fields")


def text(s):
    return type(s) is str and bool(s.strip())


def names(items):
    return (type(items) is list and all(map(name, items))
            and len(items) == len(set(items)))


def date_ok(s):
    return type(s) is str and day(s)


def covers_targets(raw, claims):
    """An unattended receipt cannot skip explicitly covered fields."""
    return not raw["targets"] or set(raw["targets"]) == {row.get("anchor") for row in claims}


def ids_for(items):
    return sorted(c["id"] for c in items)


def option(c):
    return c["kind"], c.get("value"), c.get("until")


def challenges(claim, choice):
    """A denial may cover a narrower interval than the positive assertion."""
    if claim["direction"] == "against":
        return option(claim)[:2] == option(choice)[:2]
    expected = option(choice)
    if choice["kind"] == "event":
        expected = (*expected[:2], None)  # projected end, not an explicit field
    return option(claim) != expected


def qualified(claim):
    """Check declared applicability, then keep the existing event format.

    The source-span check is independent: a client cannot quote a condition
    from outside the actual receipt. This cannot detect undeclared omissions.
    """
    require(type(claim) is dict, "invalid proposal")
    parts = claim.get("qualifiers", [])
    require(type(parts) is list and len(parts) <= 8, "invalid qualification list")
    for phrase in parts:
        require(text(phrase) and len(phrase) <= 512 and text(claim.get("fragment"))
                and text(claim.get("value")) and phrase in claim["fragment"] and phrase in claim["value"],
                "keep each qualification in both the cited passage and the value")
    return {k: v for k, v in claim.items() if k != "qualifiers"}


def date_review_material(pending, when, reason):
    # Owner-checked date is separate from the original verbatim citation.
    return (f"Operator-verified effective date: {when}\n"
            f"Source receipt: {pending['receipt']}\n"
            f"Date evidence: {reason}\n\n{pending['fragment']}")


def owner_date_claim_id(receipt):
    return "owner-date-" + sha256(encode(receipt)).hexdigest()[:44]


def _uses_channel(model, raw):
    """Either known axis requires the complete channel, even for a standard grade."""
    return model is not None and (raw.get("source") in model.groups or raw.get("reader") in model.groups)


def _matches_channel(model, raw, grade):
    """Check the original receipt against the operator's binding for this field."""
    source = model.groups.get(raw.get("source"))
    if not source or source["grade"] != grade:
        return False
    if model.mode == "joint":
        return (source["axis"] == "joint" and "reader" not in raw
                and source["version"] == raw.get("edition"))
    reader = model.groups.get(raw.get("reader"))
    return (source["axis"] == "source" and reader is not None and reader["axis"] == "reader"
            and reader["grade"] == grade and reader["version"] == raw.get("edition"))


def check_claim(c, raw, *, models=None, scope=None):
    exact(c, "id anchor when fragment grade", "value kind until direction replaces")
    require(all(name(c[k]) for k in ("id", "anchor", "grade")), "claim identity")
    model = models.get((scope, c["anchor"])) if models else None
    if _uses_channel(model, raw):
        require(_matches_channel(model, raw, c["grade"]), "evidence channel mismatch")
    else:
        require(c["grade"] in BASE_GRADES, "unknown evidence grade")
    require(not raw["targets"] or c["anchor"] in raw["targets"], "outside receipt coverage")
    require(text(c["fragment"]) and c["fragment"] in raw["text"], "missing source span")
    when = c["when"]
    if "rows" in raw.get("report", {}):
        report = raw["report"]
        row = report["rows"].get(c["anchor"])
        require(row and row["fragment"] == c["fragment"] and c.get("value") == row["value"]
                and when == report["sampled"] and c.get("direction", "for") == "for",
                "claim did not match the inspected field")
    require(when == "unknown" or effective_time(when), "effective date or UTC timestamp required")
    require(not exact_effective(when) or (raw.get("timezone", "UTC") in EFFECTIVE_UTC_ZONES
                                          and cites_effective(when, c["fragment"])),
            "exact effective time requires an explicit UTC timestamp in the source")
    kind = c.get("kind", "state")
    require(kind in ("state", "stop", "event", "pattern")
            and (("value" not in c) if kind == "stop" else text(c.get("value"))), "claim value or kind")
    require("until" not in c or (effective_time(when) and effective_time(c["until"])
                                and exact_effective(when) == exact_effective(c["until"])
                                and when < c["until"] and kind not in ("event", "stop")
                                and (not exact_effective(c["until"]) or cites_effective(c["until"], c["fragment"]))),
            "invalid interval or unsupported exact end")
    require(c.get("direction", "for") in ("for", "against"), "direction")
    require(names(c.get("replaces", [])) and c["id"] not in c.get("replaces", []), "correction identity")
    require(not c.get("replaces") or raw.get("authority"), "only checked corrections may retire evidence")
    if kind == "event":
        require(when not in ("9999-12-31", "9999-12-31T23:59:59Z"), "point exceeds time range")


class Book:
    """Rebuilt from the pinned source stream; no other write path is needed."""

    def __init__(self):
        self.events = {}
        self.security_history = SecurityHistory()
        self._review_prefixes = _ReviewPrefixes()
        self.raw = {}
        # Only new, explicit events use these views. Never feed them to state slots.
        self.patterns = {}
        self.syntheses = {}
        self.queue = {}
        self._pending_counts = defaultdict(int)
        self.claims = {}
        self.by_key = defaultdict(list)
        self._slots = defaultdict(list)
        self._precise_slots = set()
        self._corrections_by_target = defaultdict(set)
        self.zones = {}
        self.removed = set()
        self.reviews = {}
        self.review_support = {}
        self.audits = {}
        self.roles = {}
        self.parameters = {}
        self.models = {}
        self.cards = {}
        self.transitions = []
        self.signals = []
        self.spotchecks = {}
        self.tasks = {}
        self.last = None
        self.scanned = 0

    @property
    def version(self):
        return len(self.events)

    def review_basis(self, scope):
        """Hash the canonical JSON array of earlier non-signal IDs in this scope."""
        prefix = self._review_prefixes.get(scope)
        h = sha256(b"[") if prefix is None else prefix.copy()
        h.update(b"]")
        return h.hexdigest()

    def accept(self, event, *, publish=False):
        """Mutates a private candidate only. On exception discard the book."""
        exact(event, "id at op scope data", "admission")
        uid, scope, at, arg = (event[k] for k in ("id", "scope", "at", "data"))
        require(name(uid) and uid not in self.events and name(scope), "event identity or scope")
        require(type(at) is str and (self.last is None or instant(at) >= self.last), "publication order")
        self.last = instant(at)
        self.events[uid] = event
        handlers = {"capture": self._capture, "assess": self._assess, "withdraw": self._withdraw,
                    "review": self._review, "audit": self._audit, "parameters": self._parameters,
                    "signal": self._signal, "task": self._task, "spotcheck": self._spotcheck,
                    "pattern-revision": self._pattern_revision, "synthesis-revision": self._synthesis_revision,
                    "owner-intake-review": self._owner_intake_review,
                    "owner-intake-date": self._owner_intake_date}
        op = event["op"]
        require(name(op) and (op in handlers or op in SECURITY_OPS), "unsupported project event")
        self.security_history.accept(event, self.version)
        # Security originals are journaled but do not become a factual claim,
        # a normal raw-receipt queue item or an executable instruction.
        touched = (set() if op in SECURITY_OPS else
                   self._task(uid, scope, arg, publish=publish) if op == "task"
                   else handlers[op](uid, scope, arg))
        if op != "signal":
            prefix = self._review_prefixes.get(scope)
            if prefix is None:
                prefix = self._review_prefixes[scope] = sha256(b"[")
            else:
                prefix.update(b",")
            prefix.update(encode(uid))
        changed = {}
        for key in sorted(touched):
            previous = self.cards.get(key)
            current = self.settle(key)
            if current != previous:
                self.cards[key] = current
                if previous is None:
                    self._slots[key[:2]].append(key)
                    if exact_effective(key[2]):
                        self._precise_slots.add(key[:2])
                changed[key] = current
                if previous is None or current["status"] != previous["status"]:
                    self.transitions.append({"key": list(key), "at": at, "version": self.version,
                                             "status": current["status"], "causes": current["causes"]})
        return changed

    def owner_sources_visible(self, receipts, *, current=None, governance=None):
        """Pure latest-frontier predicate, not an owner authorization grant.

        Trusted review can read the ordinary full slot, but neither a prior
        receipt/cutoff nor a derivation may resurrect a cleared original.
        The authoritative Book is never filtered or rewritten here.
        """
        full = self if current is None else current
        cutoff = full.version if governance is None else governance
        require(type(cutoff) is int and 0 <= cutoff <= full.version,
                "invalid governance view")
        history = full.security_history
        view = history.view(accepted=self.version, governance=cutoff)
        pending, seen = list(receipts), set()
        while pending:
            rid = pending.pop()
            if rid in seen:
                continue
            seen.add(rid)
            event = self.events.get(rid)
            if not event or full.events.get(rid) != event:
                return False
            if rid in history.admissions and view.get(rid, {}).get("status") != "admitted":
                return False
            if event["op"] in ("security-proof", "security-quarantine") or history._invalidated(rid, cutoff):
                return False
            parent = self.raw.get(rid, {}).get("owner_source")
            if parent:
                pending.append(parent)
            if event["op"] == "security-owner-turn":
                if type(event["data"]["action_scope"]) is dict:
                    pending.append(event["data"]["action_scope"]["target"])
                elif event["data"].get("source_receipt"):
                    pending.append(event["data"]["source_receipt"])
            elif event["op"] == "security-consume":
                pending.append(event["data"]["receipt"])
            elif event["op"] == "security-governance":
                pending.extend((event["data"]["receipt"], event["data"]["target"]))
        return True

    def owner_console_visible(self, policy, route, scope, receipts, *, current=None, payload=""):
        """Actual owner display route, independently of the owner role.

        Read one pinned Book and its full current authority. A legacy
        event without its own admitted tier or an explicit protected
        security linkage cannot manufacture classification from its scope.
        """
        full = self if current is None else current
        try:
            roots = set(receipts)
            if not self.owner_sources_visible(roots, current=full, governance=full.version):
                return False
            index = full.security_history.view(accepted=self.version, governance=full.version)
            def allowed(tier, content, closure):
                return route_allowed(policy, route, own_tier=tier, payload=content, sources=index,
                                     source_closure=closure, live=True, evidence_ok=True,
                                     authority_ok=True, sink="sink-0",
                                     protection_by_partition={"private": PHYSICAL_MINIMUM["private"]},
                                     assigning=False)
            empty = {"C": [], "K_c": [], "K_i": []}
            if not allowed("private", payload, empty):
                return False
            pending, seen = list(roots), set()
            while pending:
                rid = pending.pop()
                if rid in seen:
                    continue
                seen.add(rid)
                row = self.events.get(rid)
                if not row or row["scope"] != scope or row != full.events.get(rid):
                    return False
                data, op = row["data"], row["op"]
                if rid in index:
                    meta = index[rid].get("admission")
                    if not meta:
                        return False
                    closure = {kind: meta[kind] for kind in empty}
                    if not allowed(meta["tier_id"], data, closure):
                        return False
                    pending.extend(source for ids in closure.values() for source in ids)
                elif op == "security-owner-turn":
                    # Native ordinary turns inherit the exact source tier;
                    # actual Console turns were accepted on its private
                    # control plane. Neither provides a fresh action grant.
                    action = data["action_scope"]
                    if data["ingress"] == "native-hook":
                        source = data["source_receipt"]
                        meta = index.get(source, {}).get("admission")
                        if not meta or not allowed(meta["tier_id"], data,
                                                  {kind: [source] for kind in empty}):
                            return False
                        pending.append(source)
                    elif data["ingress"] == "console" and allowed("private", data, empty):
                        if action != "none":
                            pending.append(action["target"])
                    else:
                        return False
                elif op in ("security-consume", "security-governance"):
                    if not allowed("private", data, empty):
                        return False
                    pending.append(data["receipt"])
                    if op == "security-governance":
                        pending.append(data["target"])
                else:
                    return False
                parent = self.raw.get(rid, {}).get("owner_source")
                if parent:
                    pending.append(parent)
            return True
        except (Invalid, KeyError, TypeError, ValueError, AttributeError):
            return False

    def owner_anchor_sources(self, scope, anchor):
        roots = {c["receipt"] for key, claims in self.by_key.items()
                 if key[:2] == (scope, anchor) for c in claims}
        roots.update(rid for rid in self.queue if self.events[rid]["scope"] == scope
                     and (not self.raw[rid]["targets"] or anchor in self.raw[rid]["targets"]))
        return roots

    def owner_scope_sources(self, scope):
        return {rid for rid in self.raw if self.events[rid]["scope"] == scope}

    def _original(self, scope, receipt):
        # A project control event (including a synthesis) is not an original,
        # even though the transport preserves every event in its source stream.
        raw = self.raw.get(receipt)
        require(raw is not None and self.events[receipt]["scope"] == scope
                and receipt not in self.queue and not self.owner_only_source(receipt),
                "unavailable source in this scope")
        return raw

    def _citation(self, scope, ref):
        exact(ref, "receipt fragment")
        require(name(ref["receipt"]) and text(ref["fragment"]), "invalid passage citation")
        raw = self._original(scope, ref["receipt"])
        require(ref["fragment"] in raw["text"], "citation is not in the original")

    def _pattern_revision(self, uid, scope, data):
        """Full deterministic view from a partial, evidence-bearing patch."""
        exact(data, "pattern previous patch status basis", "decision rule_claim")
        ident, parent, patch, status = (data[k] for k in ("pattern", "previous", "patch", "status"))
        require(name(ident) and (parent is None or name(parent)), "invalid pattern identity")
        history = self.patterns.get((scope, ident), [])
        old = history[-1] if history else None
        require(parent == (old["revision"] if old else None), "stale pattern revision")
        self._citation(scope, data["basis"])
        exact(patch, "", "statement conditions exceptions")
        require(type(status) is str and status in ("candidate", "accepted", "retracted")
                and (old is not None or status != "retracted"), "invalid pattern status")
        fields = deepcopy(old["fields"]) if old else {"conditions": [], "exceptions": []}
        if "statement" in patch:
            self._citation(scope, patch["statement"])
        for key in ("conditions", "exceptions"):
            if key in patch:
                refs = patch[key]
                require(type(refs) is list, "expected a list of cited passages")
                for ref in refs:
                    self._citation(scope, ref)
                require(len({(r["receipt"], r["fragment"]) for r in refs}) == len(refs),
                        "duplicate cited passage")
        fields.update(deepcopy(patch))
        require("statement" in fields, "missing pattern statement")
        require(not old or fields != old["fields"] or status != old["status"],
                "empty pattern revision")
        # No unchecked score makes a proposition formal. Do not present an
        # edited statement or a downgraded state as the earlier human decision.
        decision = data.get("decision")
        if decision is not None:
            exact(decision, "actor reason snapshot")
            require(name(decision["actor"]) and text(decision["reason"])
                    and decision["snapshot"] == {"pattern": ident, "previous": parent,
                        "status": status, "fields": fields, "basis": data["basis"]},
                    "decision must cover the complete new meaning and evidence")
        rule = data.get("rule_claim")
        if "rule_claim" in data:
            # Reuse a measured, settled assessment of THIS same literal
            # proposition. It cannot authorize newly inferred qualifiers.
            require(name(rule) and decision is None and status == "accepted"
                    and not fields["conditions"] and not fields["exceptions"]
                    and self._rule_status(scope, rule, fields["statement"]) == "accepted",
                    "rule does not establish this exact proposition")
        require(decision is not None or (not (old and old["decision"])
                and (status != "accepted" or rule is not None)),
                "formal or previously reviewed pattern requires explicit review")
        at = self.events[uid]["at"]
        row = {"id": ident, "revision": uid, "status": status, "fields": fields,
               "basis": deepcopy(data["basis"]), "decision": deepcopy(decision), "rule_claim": rule,
               "created_at": old["created_at"] if old else at, "updated_at": at}
        self.patterns.setdefault((scope, ident), []).append(row)
        return set()

    def _rule_status(self, scope, uid, statement):
        c = self.claims.get(uid)
        if (not c or c["key"][0] != scope or c["kind"] != "pattern" or c["direction"] != "for"
                or c.get("value") != statement["fragment"] or c["receipt"] != statement["receipt"]):
            return "candidate"
        key = c["key"]
        card = self.effective(key)
        if card["status"] == "disputed":
            return "disputed"
        if (card["status"] == "pending" or self.pending(scope, key[1])
                or self.requires_verification(scope, key[1], key[2], c)):
            return "pending"
        if (card["status"] == "ready" and card["review"] is None and uid in card.get("support", ())
                and c["value"] in card["estimate"]["qualified"]):
            return "accepted"
        return "candidate"

    def pattern_view(self, scope, ident):
        history = self.patterns.get((scope, ident))
        if not history:
            return {"status": "absent"}
        row = deepcopy(history[-1])
        if row["rule_claim"] is not None:
            row["status"] = self._rule_status(scope, row["rule_claim"], row["fields"]["statement"])
        return row

    def _synthesis_revision(self, uid, scope, data):
        exact(data, "page previous body upstream navigation")
        ident = data["page"]
        require(name(ident) and text(data["body"]), "invalid synthesis")
        old = self.syntheses.get((scope, ident))
        require(data["previous"] == (old["revision"] if old else None), "stale synthesis revision")
        require(names(data["navigation"]) and all((scope, page) in self.syntheses
                for page in data["navigation"]), "unavailable navigation target")
        synthesis_inputs(self, scope, data["upstream"])
        watermark = self._coverage(scope)
        require(watermark is not None, "scope has unassessed originals")
        self.syntheses[scope, ident] = {**deepcopy(data), "revision": uid, "covered_through": watermark}
        return set()

    def _coverage(self, scope):
        if any(self.events[r]["scope"] == scope for r in self.queue):
            return None
        # Insertion order is the arrival axis, including equal publication times.
        return next((r for r in reversed(self.raw) if self.events[r]["scope"] == scope), None)

    def synthesis_view(self, scope, page):
        """Revalidate dependencies before serving the current compiled body."""
        row = self.syntheses.get((scope, page))
        if row is None:
            return {"status": "absent"}
        if self._coverage(scope) != row["covered_through"]:
            return {"status": "pending"}
        try:
            synthesis_inputs(self, scope, row["upstream"])
        except Invalid:
            return {"status": "pending"}
        return {"status": "ready", "page": deepcopy(row)}

    def _capture(self, uid, scope, raw, *, owner_date=False):
        exact(raw, "origin edition text targets",
              "issued authority independent trace source reader device_id harness context attachment media timezone report owner_review owner_source")
        require(name(raw["origin"]) and name(raw["edition"]) and text(raw["text"])
                and names(raw["targets"]), "receipt metadata")
        for k in ("authority", "independent"):
            require(type(raw.get(k, False)) is bool, "receipt attestation")
        for k in ("trace", "source", "reader", "device_id", "harness", "context"):
            require(k not in raw or name(raw[k]), "provenance")
        zone = raw.get("timezone", "UTC")
        require(type(zone) is str and ZONE.fullmatch(zone), "invalid local timezone")
        if "issued" in raw and raw["issued"] != "unknown":
            require(type(raw["issued"]) is str and instant(raw["issued"]) <= self.last, "future receipt")
        if "report" in raw:
            from .tasks import validate_report
            validate_report(raw["report"])
            if "rows" in raw["report"]:
                require(all(row["fragment"] in raw["text"].splitlines() for row in raw["report"]["rows"].values()),
                        "field does not match a checked transcript line")
        if "attachment" in raw or "media" in raw:
            from .ledger import attachment
            require(raw.get("media") in ("application/pdf", "image/png", "image/jpeg")
                    and "attachment" in raw, "attachment type")
            exact(raw["attachment"], "sha256 bytes")
            require(type(raw["attachment"]["bytes"]) is str, "attachment encoding")
            attachment(raw["attachment"])
        reserved = "owner_review" in raw
        require(("owner_source" in raw) == owner_date,
                "owner-only dated sources require the atomic date review")
        if owner_date:
            origin = raw["owner_source"]
            require(name(origin) and origin in self.raw and self.events[origin]["scope"] == scope
                    and self.owner_only_source(origin) and raw["origin"] == "owner-date-review"
                    and raw["targets"] == self.raw[origin]["targets"] and not reserved,
                    "owner-only derived source needs verified local lineage")
        if reserved:
            draft = raw["owner_review"]
            exact(draft, "value rationale")
            require(raw["origin"] == "owner-reserved" and len(raw["targets"]) == 1
                    and not set(raw) & {"authority", "independent", "issued", "reader", "source",
                                        "device_id", "harness", "attachment", "media", "report", "context"}
                    and text(draft["value"]) and len(draft["value"]) <= 1024
                    and text(draft["rationale"]) and len(draft["rationale"]) <= 1024,
                    "owner-reserved intake requires one explicit field and an immutable draft")
            established = self.zones.get((scope, raw["targets"][0]))
            require("timezone" not in raw or established is None or zone == established,
                    "reserved source must preserve the established field timezone")
        self.raw[uid] = raw
        self.queue[uid] = {"status": "owner_review_pending" if reserved else "received",
                           "seq": len(self.raw)}
        for anchor in raw["targets"] or [None]:
            self._pending_counts[scope, anchor] += 1
        return set()

    def owner_only_source(self, receipt):
        raw = self.raw.get(receipt, {})
        return "owner_review" in raw or "owner_source" in raw

    def _owner_intake_review(self, uid, scope, data):
        exact(data, "receipt choice basis reason")
        rid = data["receipt"]
        require(name(rid) and rid in self.queue and self.events[rid]["scope"] == scope
                and self.queue[rid]["status"] == "owner_review_pending",
                "no pending owner-reserved receipt")
        raw = self.raw[rid]
        require("owner_review" in raw and text(data["reason"]) and len(data["reason"]) <= 1024
                and data["reason"].strip() != raw["owner_review"]["rationale"].strip(),
                "separate owner review rationale required")
        require(data["basis"] == sha256(encode(raw)).hexdigest(), "reserved review basis changed")
        choice = data["choice"]
        require(choice in ("nominate", "dismiss"), "explicit reserved review decision required")
        claims = []
        if choice == "nominate":
            cid = "owner-draft-" + sha256(encode([scope, rid])).hexdigest()[:42]
            claims.append({"id": cid, "anchor": raw["targets"][0], "when": "unknown",
                           "fragment": raw["text"], "grade": "reported",
                           "value": raw["owner_review"]["value"]})
        return self._assess(uid, scope, {"receipt": rid, "outcome": "ok", "claims": claims},
                            owner_review=True)

    def _owner_intake_date(self, uid, scope, data):
        """One replay event: date the active nomination and retire its undated claim."""
        exact(data, "claim when reason")
        cid, when, reason = data["claim"], data["when"], data["reason"]
        require(name(cid) and effective_time(when) and text(reason) and len(reason) <= 4096,
                "owner date review requires verified date and reason")
        pending = self.claims.get(cid)
        require(pending and pending["key"][0] == scope and pending["key"][2] == "unknown"
                and pending["kind"] == "state" and pending["direction"] == "for",
                "owner date review needs an active undated nomination")
        key = pending["key"]
        rid = pending["receipt"]
        nomination = self.events[pending["assessment"]]
        require(cid in self.effective(key)["active"] and nomination["op"] == "owner-intake-review"
                and nomination["data"]["receipt"] == rid and nomination["data"]["choice"] == "nominate"
                and "owner_review" in self.raw[rid] and rid not in self.queue,
                "owner date review needs an active undated nomination")
        material = date_review_material(pending, when, reason)
        require(len(material) <= 65536, "select a smaller complete quoted passage")
        raw = {"origin": "owner-date-review", "edition": DEFAULT_EDITION, "text": material, "targets": [key[1]],
               "trace": self.raw[rid].get("trace", rid), "timezone": self.zones[key[:2]],
               "owner_source": rid}
        proposal = {"id": owner_date_claim_id(uid), "anchor": key[1], "when": when,
                    "grade": "reported", "kind": pending["kind"], "value": pending["value"],
                    "fragment": material if exact_effective(when) else pending["fragment"]}
        self._capture(uid, scope, raw, owner_date=True)
        touched = self._assess(uid, scope, {"receipt": uid, "outcome": "ok", "claims": [proposal]},
                               owner_date=True)
        return touched | self._withdraw(uid, scope, {
            "actor": "owner", "claims": [cid], "reason": f"Effective date reviewed in {uid}."})

    def _assess(self, uid, scope, data, *, owner_review=False, owner_date=False):
        exact(data, "receipt outcome claims", "reason retry")
        rid, outcome, claims = data["receipt"], data["outcome"], data["claims"]
        require(name(rid) and rid in self.queue and self.events[rid]["scope"] == scope,
                "missing or settled receipt")
        require(type(claims) is list and outcome in ("ok", "partial", "degraded", "rejected"), "assessment outcome")
        queued = self.queue[rid]
        require(("owner_review" in self.raw[rid]) == owner_review
                and ("owner_source" in self.raw[rid]) == owner_date,
                "owner-reserved intake cannot be processed by ordinary assessment")
        if outcome != "ok":
            if outcome == "partial":
                self._stage_partial(rid, claims, data)
            else:
                require(not claims and text(data.get("reason")) and text(data.get("retry")), "gap details")
                queued.update(status=outcome, reason=data["reason"], retry=data["retry"])
            self.scanned = max(self.scanned, queued["seq"])
            return set()
        require("partial_candidates" not in queued,
                "a partially reviewed original needs separate field decisions")
        raw = self.raw[rid]
        # Validate the whole batch before clearing the gap or indexing any claim.
        prepared = {}
        models = None if owner_review or owner_date else self.models
        for proposal in claims:
            check_claim(proposal, raw, models=models, scope=scope)
            cid = proposal["id"]
            require(cid not in self.claims and cid not in prepared, "duplicate claim identity")
            key = scope, proposal["anchor"], proposal["when"]
            # An undated reserved edit does not invent timezone information
            # if the field's zone was not established when it was received.
            zone = raw.get("timezone", self.zones.get(key[:2], "UTC") if owner_review else "UTC")
            require(self.zones.get(key[:2], zone) == zone, "anchor timezone changed")
            c = {"kind": "state", "direction": "for", **proposal, "key": key,
                 "receipt": rid, "assessment": uid, "authority": raw.get("authority", False)}
            prepared[cid] = c, zone

        self.scanned = max(self.scanned, queued["seq"])
        del self.queue[rid]
        for anchor in raw["targets"] or [None]:
            idx = scope, anchor
            self._pending_counts[idx] -= 1
            if not self._pending_counts[idx]:
                del self._pending_counts[idx]
        touched = set()
        for cid, (c, zone) in prepared.items():
            key = c["key"]
            self.zones[key[:2]] = zone
            self.claims[cid] = c
            self.by_key[key].append(c)
            touched.add(key)
            # A later arrival can resolve a previously missing correction target.
            touched.update(self._corrections_by_target.get(cid, ()))
            for target in c.get("replaces", ()):
                self._corrections_by_target[target].add(key)
        return touched

    def other_pending_sources(self, scope, anchor, receipt):
        return sorted(rid for rid, queued in self.queue.items()
                      if rid != receipt and self.events[rid]["scope"] == scope
                      and (not self.raw[rid]["targets"] or anchor in self.raw[rid]["targets"]
                           and anchor not in queued.get("partial_approved", [])))

    def _stage_partial(self, rid, claims, data):
        raw, queued = self.raw[rid], self.queue[rid]
        require(len(raw["targets"]) > 1 and not raw.get("authority")
                and not any(k in raw for k in ("source", "reader", "attachment", "report")),
                "partial review requires ordinary uncalibrated declared targets")
        require(not ({"reason", "retry"} & data.keys()), "partial review uses fixed status")
        previous = queued.get("partial_candidates", [])
        occupied = {item["id"] for item in previous}
        require(0 < len(claims) and len(previous)+len(claims) <= 32, "partial review candidate budget")
        remaining = set(raw["targets"]) - set(queued.get("partial_approved", []))
        fields = set()
        for candidate in claims:
            check_claim(candidate, raw)
            cid = candidate["id"]
            require(candidate["anchor"] in remaining and cid not in occupied and cid not in self.claims
                    and not candidate.get("replaces") and candidate.get("grade") == "reported"
                    and candidate.get("kind", "state") == "state"
                    and candidate.get("direction", "for") == "for"
                    and candidate["value"] == candidate["fragment"],
                    "partial evidence must be a new reported standing option for a remaining target")
            occupied.add(cid)
            fields.add(candidate["anchor"])
        require(previous or fields < remaining, "use the existing full-coverage assessment")
        queued.update(status="partial", reason="partial_target_review",
                      retry="review each grounded field; keep other targets pending",
                      partial_candidates=sorted(previous+claims, key=lambda c: c["id"]))

    def _partial_resolution(self, scope, key, decision):
        pick = decision.get("partial_selection")
        if pick is None:
            require(not self.pending(scope, key[1]), "review cannot skip pending evidence")
            return None
        exact(pick, "receipt candidate")
        rid, cid = pick["receipt"], pick["candidate"]
        require(name(rid) and name(cid), "partial review identity")
        queued = self.queue.get(rid, {})
        raw = self.raw.get(rid, {})
        stage = next((c for c in queued.get("partial_candidates", []) if c["id"] == cid), None)
        chosen = self.claims.get(decision["choose"])
        require(decision["actor"] == "owner" and stage and chosen and self.events[rid]["scope"] == scope
                and stage["anchor"] == key[1] and key[1] not in queued.get("partial_approved", [])
                and chosen["key"] == key and self._pending_counts.get(key[:2], 0) > 0,
                "partial review must refer to this receipt and a pending field")
        copy = self.raw[chosen["receipt"]]
        require(copy["origin"] == "owner-partial-review" and copy["targets"] == [key[1]]
                and copy["text"] == raw["text"] and copy.get("trace") == raw.get("trace", rid)
                and copy.get("timezone", "UTC") == raw.get("timezone", "UTC")
                and (stage["when"] == key[2] or (stage["when"] == "unknown" and date_ok(key[2])))
                and all(chosen.get(k, default) == stage.get(k, default)
                        for k, default in (("value", None), ("fragment", None), ("grade", None),
                                           ("kind", "state"), ("direction", "for"), ("until", None)))
                and not chosen["authority"], "partial review must bind the exact source option")
        return rid

    def _withdraw(self, uid, scope, data):
        exact(data, "claims reason actor")
        require(names(data["claims"]) and data["claims"] and text(data["reason"])
                and name(data["actor"]), "withdrawal metadata")
        keys = set()
        for cid in data["claims"]:
            c = self.claims.get(cid)
            require(c and c["key"][0] == scope and cid not in self.removed, "withdrawal target")
            self.removed.add(cid)
            keys.add(c["key"])
        return keys

    def _review(self, uid, scope, data):
        exact(data, "anchor when reviewed choose actor reason", "attestation partial_selection")
        require(name(data["anchor"]) and effective_time(data["when"]) and name(data["actor"])
                and text(data["reason"]) and names(data["reviewed"]), "review fields")
        key = (scope, data["anchor"], data["when"])
        require(key in self.by_key and set(data["reviewed"]) == set(ids_for(self.by_key[key])),
                "review must cover the current evidence")
        partial = self._partial_resolution(scope, key, data)
        active, errors = self.active(key)
        chosen = data["choose"]
        require(not errors and (chosen is None or any(
            c["id"] == chosen and c["direction"] == "for" for c in active)), "ineligible review target")
        self.review_support[uid] = {c["id"] for c in active if chosen and c["direction"] == "for"
                                    and option(c) == option(self.claims[chosen])}
        self.reviews[key] = uid
        if partial is not None:
            queued = self.queue[partial]
            approved = sorted({*queued.get("partial_approved", []), key[1]})
            queued["partial_approved"] = approved
            self._pending_counts[key[:2]] -= 1  # only this source, not other originals for the field
            if not self._pending_counts[key[:2]]:
                del self._pending_counts[key[:2]]
            if set(approved) == set(self.raw[partial]["targets"]):
                del self.queue[partial]
        return {key}

    def _task(self, uid, scope, data, *, publish=False):
        from .tasks import update
        update(self, uid, scope, data, publish=publish)
        return set()

    def _spotcheck(self, uid, scope, data):
        exact(data, "receipt outcome model")
        rid = data["receipt"]
        require(name(rid) and rid in self.raw and rid not in self.queue and rid not in self.spotchecks
                and self.events[rid]["scope"] == scope and name(data["model"])
                and data["outcome"] in ("check", "consistent", "uncertain"), "invalid spot check")
        self.spotchecks[rid] = data
        return set()

    def _signal(self, uid, scope, data):
        exact(data, "anchor interaction stage reference")
        require(name(data["anchor"]) and name(data["interaction"])
                and data["stage"] in ("hit", "injected", "adopted", "mentioned", "unknown",
                                     "shown", "ignored", "resolved")
                and type(data["reference"]) is int and 0 < data["reference"] < self.version
                and any(k[:2] == (scope, data["anchor"]) for k in self.by_key), "invalid signal")
        self.signals.append(self.events[uid])
        return set()

    def _audit(self, uid, scope, data):
        exact(data, "anchor sample")
        row = data["sample"]
        require(name(data["anchor"]) and type(row) is dict and name(row.get("event"))
                and row.get("role") in ("prior", "train", "test")
                and row.get("channel") in ("random", "targeted", "correction")
                and text(row.get("basis")), "audit origin")
        require(not row.keys() - {"event", "role", "channel", "basis", "actual", "reported",
                                  "read", "source", "reader"}, "unexpected audit fields")
        # Preserve a role across fields/versions, including after a rollback.
        role = self.roles.setdefault(row["event"], row["role"])
        require(role == row["role"], "audit role reuse")
        self.audits[uid] = data
        return set()

    def _parameters(self, uid, scope, data):
        exact(data, "anchor previous config audits")
        key = scope, data["anchor"]
        require(name(key[1]) and self.parameters.get(key) == data["previous"]
                and names(data["audits"]), "stale parameter batch")
        rows = []
        for item in data["audits"]:
            require(item in self.audits and self.events[item]["scope"] == scope
                    and self.audits[item]["anchor"] == key[1], "unrelated calibration")
            rows.append(self.audits[item]["sample"])
        self.models[key] = Calibration(data["config"], rows)
        self.parameters[key] = uid
        return {k for k in self.by_key if k[:2] == key}

    def pending(self, scope, anchor):
        return bool(self._pending_counts.get((scope, None)) or self._pending_counts.get((scope, anchor)))

    def slots(self, scope, anchor):
        """Only cards replayed from this specific scope and anchor."""
        return tuple(self._slots.get((scope, anchor), ()))

    def progress(self):
        return {"head": len(self.raw), "scanned": self.scanned, "gaps": sorted(
            q["seq"] for q in self.queue.values() if q["seq"] <= self.scanned),
            "pending": len(self.queue)}

    def active(self, key):
        nodes = {c["id"]: c for c in self.by_key[key] if c["id"] not in self.removed}
        errors = set()
        incoming = defaultdict(set)
        for cid, c in nodes.items():
            for old in c.get("replaces", []):
                if old not in self.claims or self.claims[old]["key"] != key:
                    errors.add("unresolved_correction")
                elif old in nodes:
                    incoming[old].add(cid)
        # Source nodes come first. A retracted correction cannot silently
        # continue suppressing its own target. Cycles have no tie breaker.
        remaining = set(nodes)
        active = set()
        while remaining:
            ready = {n for n in remaining if not (incoming[n] & remaining)}
            if not ready:
                errors.add("cyclic_correction")
                break
            active.update(n for n in ready if not incoming[n] & active)
            remaining.difference_update(ready)
        if any(len({option(nodes[x]) for x in peers & active}) > 1 for peers in incoming.values()):
            errors.add("incompatible_corrections")
        return [nodes[n] for n in sorted(active)], sorted(errors)

    def observation(self, claim):
        raw = self.raw[claim["receipt"]]
        return {"event": claim["receipt"], "value": claim.get("value"),
                "direction": claim["direction"], "grade": claim["grade"],
                "source": raw.get("source"), "reader": raw.get("reader"),
                "trace": raw.get("trace", claim["receipt"]),
                "independent": raw.get("independent", False)}

    def _channel_mismatch(self, model, claim):
        raw = self.raw[claim["receipt"]]
        return _uses_channel(model, raw) and not _matches_channel(model, raw, claim["grade"])

    def _estimate(self, model, claims):
        if model is None:
            return {"probabilities": None, "qualified": [], "reason": "unmeasured"}
        # A later policy can remeasure earlier evidence. The kernel cannot
        # see the receipt edition and ignores the reader in joint mode.
        observations = []
        for claim in claims:
            if self._channel_mismatch(model, claim):
                return {"probabilities": None, "qualified": [], "reason": "incomparable_channel"}
            observations.append(self.observation(claim))
        return model.infer(observations)

    def settle(self, key):
        scope, anchor, when = key
        live, errors = self.active(key)
        review = self.reviews.get(key)
        decision = self.events[review]["data"] if review else {}
        reviewed = set(decision.get("reviewed", []))
        manual = self.claims.get(decision.get("choose"))
        model = self.models.get(key[:2])
        estimate = self._estimate(model, live)
        if estimate["probabilities"] is not None:
            # Avoid serialising platform-specific final bits from libm.
            estimate["probabilities"] = {k: round(v, 12) for k, v in estimate["probabilities"].items()}
        positives = [c for c in live if c["direction"] == "for"]
        negatives = [c for c in live if c["direction"] == "against"]
        qualifies = set(estimate["qualified"])
        # Previously rejected structured options (not arbitrary synonyms)
        # are excluded at this exact time boundary.
        rejected = {option(self.claims[x]) for x in reviewed
                    if self.claims[x]["direction"] == "for"} if review and not manual else set()
        scoped = decision.get("attestation", {}).get("format") == REJECTION_FORMAT
        eligible = [c for c in positives if option(c) not in rejected and c.get("value") in qualifies]
        reasons = set(errors)
        if manual:
            for c in live:
                if c["id"] not in reviewed and c["authority"]:
                    if (option(c) == option(manual)) == (c["direction"] == "against"):
                        reasons.add("review_challenged")
            if not any(option(c) == option(manual) and c["id"] in self.review_support[review]
                       for c in positives):
                reasons.add("review_support_withdrawn")
        else:
            if scoped and any(c["authority"] and c["id"] not in reviewed
                              and option(c) in rejected for c in positives):
                reasons.add("rejection_challenged")
            strong = [c for c in positives if c["authority"] and option(c) not in rejected]
            vetoes = [c for c in negatives if c["authority"]]
            if len({option(c) for c in strong}) > 1:
                reasons.add("authorities_disagree")
            for neg in vetoes:
                same = [c for c in positives if option(c) == option(neg) and option(c) not in rejected]
                if not same:
                    continue
                supported = neg.get("value") in self._estimate(model, same)["qualified"]
                if supported or any(c["authority"] for c in same):
                    reasons.add("authority_denial")
            if len({option(c) for c in eligible}) > 1:
                reasons.add("competing_inferences")
            if any(option(a) != option(b) for a in strong for b in eligible):
                reasons.add("authority_challenges_inference")
        pick = manual or (eligible[0] if eligible else None)
        status = "candidate"
        if not live and not reasons:
            status = "retracted"
        elif "unresolved_correction" in reasons or "cyclic_correction" in reasons:
            status = "pending"
        elif reasons:
            status = "disputed"
        elif pick and when != "unknown":
            status = "ready"
        card = {"status": status, "scope": scope, "anchor": anchor, "when": when,
                "active": ids_for(live), "causes": sorted(reasons),
                "review": review, "parameters": self.parameters.get(key[:2]), "estimate": estimate}
        if status == "ready":
            # An explicit rejection covers its reviewed options, not a
            # different, later independently qualified choice. Preserve the
            # receipt without presenting it as human approval of this value.
            if scoped:
                card["prior_rejection"], card["review"] = review, None
            support = [c for c in positives if option(c) == option(pick)]
            card.update(kind=pick["kind"], value=pick.get("value"), support=ids_for(support))
            if pick.get("until"):
                card["until"] = pick["until"]
            if pick["kind"] == "event":
                card["until"] = effective_tick(when)
        return card

    def unreviewed(self, key):
        """New signals at one boundary, without already adjudicated copies."""
        decision = self.reviews.get(key)
        covered = set(self.events[decision]["data"]["reviewed"]) if decision else set()
        seen = {(self.claims[x]["direction"], option(self.claims[x])) for x in covered}
        for uid in self.cards[key]["active"]:
            if uid in covered:
                continue
            claim = self.claims[uid]
            if claim["authority"] or (claim["direction"], option(claim)) not in seen:
                yield claim

    def requires_verification(self, scope, anchor, day, confirmed):
        """Guard use of a known value without changing the historical ledger.

        Compare against the actual proposition, not a query's inferred next
        boundary. An event is a point even though its projection has an end.
        """
        for key in self.slots(scope, anchor):
            undated = key[2] == "unknown"
            if not (undated or confirmed["when"] <= key[2] <= day):
                continue
            card = self.cards[key]
            estimate = card["estimate"]
            for c in self.unreviewed(key):
                if ((c.get("until") and day >= c["until"]) or
                        (c["kind"] == "event" and (undated or day != key[2]))):
                    continue
                if not challenges(c, confirmed):
                    continue
                # A later policy may contradict this particular grade.
                # The slot estimate alone cannot identify which claim.
                if c["grade"] == "inferred" and not c["authority"]:
                    if self._channel_mismatch(self.models.get(key[:2]), c):
                        return True
                    continue
                if undated or c["authority"]:
                    return True
                # A calibrated weak proposal is still just a proposal. An
                # explicit change without comparable observations is unknown,
                # not a low probability or a permission to silently proceed.
                probabilities = estimate["probabilities"]
                if probabilities is None or self.models[key[:2]].threshold is None:
                    return True
                if c["direction"] == "for" and c.get("value") in estimate["qualified"]:
                    return True
                # A measured binary denial need not qualify another value.
                # Apply the same use threshold, never invent positive support.
                if c["direction"] == "against" and len(probabilities) == 2:
                    threshold = self.models[key[:2]].threshold
                    if any(v != c["value"] and p >= threshold for v, p in probabilities.items()):
                        return True
        return False

    def needs_review(self, key):
        card = self.effective(key)
        if card["status"] != "candidate" or card["review"] is None:
            return card["status"] in ("candidate", "disputed", "pending")
        # The same explicitly rejected statement is not a fresh request.
        return any(self.unreviewed(key))

    def effective(self, key):
        card = self.cards[key]
        decision = card.get("review")
        if decision and card["status"] == "ready" and not self.review_support[decision].intersection(card["active"]):
            current = {k: v for k, v in card.items() if k not in ("kind", "support", "value", "until")}
            return {**current, "status": "disputed", "causes": ["review_support_withdrawn"]}
        return card

    def precision_needed(self, scope, anchor, valid_at):
        """Do not silently upgrade a civil day to a known instant, or vice versa."""
        exact_query = exact_effective(valid_at)
        if not exact_query and (scope, anchor) not in self._precise_slots:
            return False
        if exact_query and self.zones.get((scope, anchor), "UTC") not in EFFECTIVE_UTC_ZONES:
            return True
        day_query = valid_at[:10]
        for key in self.slots(scope, anchor):
            card = self.effective(key)
            if card["status"] == "retracted" or (card["status"] == "candidate" and not self.needs_review(key)):
                continue
            for boundary in (key[2], card.get("until", "")):
                if boundary[:10] == day_query and exact_effective(boundary) != exact_query:
                    return True
        return False

    def query(self, scope, anchor, valid_at):
        require(name(scope) and name(anchor) and effective_time(valid_at), "invalid query")
        answer = {"status": "absent", "version": self.version}
        if self.pending(scope, anchor):
            return {**answer, "status": "pending"}
        if self.precision_needed(scope, anchor, valid_at):
            return {**answer, "status": "pending", "reason": "time_precision_required"}
        points = []
        for key in self.slots(scope, anchor):
            card = self.effective(key)
            if key[2] == "unknown" and card["status"] in ("disputed", "pending"):
                return {**answer, "status": card["status"]}
            if card["status"] in ("ready", "disputed", "pending") and key[2] != "unknown":
                points.append(card)
        points.sort(key=lambda c: c["when"])
        applicable = [c for c in points if c["when"] <= valid_at]
        if not applicable:
            return answer
        point = applicable[-1]
        if point["status"] != "ready":
            return {**answer, "status": point["status"], "from": point["when"]}
        end = [c["when"] for c in points if c["when"] > valid_at]
        if point.get("until"):
            end.append(point["until"])
        if point["kind"] == "stop" or (end and valid_at >= min(end)):
            return answer
        sources = sorted({self.claims[cid]["receipt"] for cid in point["support"]})
        return {**answer, "status": "ready", "value": point["value"], "kind": point["kind"],
                "timezone": self.zones[scope, anchor], "from": point["when"], "until": min(end) if end else None, "sources": sources,
                "review": point["review"], "parameters": point["parameters"],
                "confidence": (point["estimate"]["probabilities"] or {}).get(point["value"])}

    def rerun(self):
        """Independent all-key recomputation, not a reuse of cached cards."""
        return {k: self.settle(k) for k in self.by_key}
