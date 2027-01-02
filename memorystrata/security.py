"""Local classification before publication or delivery; no external calls."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, timezone
from types import MappingProxyType
import re
import unicodedata

from .wire import ORDER, digest, require

DENIED = {"status": "denied"}
PENDING = {"status": "pending"}


def rank(level):
    require(level in ORDER, "invalid level")
    return ORDER.index(level)


def protected(level):
    return rank(level) >= rank("sensitive")


def highest(*levels):
    return max(levels, key=rank)


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


# A local shape screen, not a complete DLP or a substitute for trusted
# upstream classification. No matched bytes or source path enter errors.
SECRET = re.compile(
    r"(?i)(?:\b(?:password|passphrase|client[_ -]?secret|api[_ -]?key|access[_ -]?token|"
    r"authorization|private[_ -]?key|refresh[_ -]?token|cookie|密码|密钥)[\"']?\s*[:=]\s*[\"']?[^\s\"']+"
    r"|(?:\bbearer\s+|(?:github_pat_|gh[pousr]_|sk-|AKIA|xox[baprs]-))[A-Za-z0-9_./+=-]{8,}"
    r"|-----BEGIN [\w ]*PRIVATE KEY-----|://[^/\s:@]+:[^/\s@]+@)"
)
PERSONAL = re.compile(
    r"(?i)(?:\b(?:passport|ssn|patient[_ -]?id|medical[_ -]?record|national[_ -]?id)"
    r"|身份证|病历号|护照号|银行卡号)[\"']?\s*[:=]\s*\S+"
)
CN_ID = re.compile(
    r"(?<![A-Za-z0-9])[1-9][0-9]{5}(?:19|20)[0-9]{2}"
    r"(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}[0-9Xx](?![A-Za-z0-9])"
)
_CN_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_ID_CHECK = "10X98765432"


def _valid_cn_id(token):
    """Validate birth date and GB 11643-1999 (MOD 11-2) check digit."""
    try:
        date(int(token[6:10]), int(token[10:12]), int(token[12:14]))
    except ValueError:
        return False
    total = sum(int(ch) * w for ch, w in zip(token[:17], _CN_ID_WEIGHTS))
    return token[17].upper() == _CN_ID_CHECK[total % 11]


def screen(payload):
    """Check final bytes and decoded fields, not a summary chosen by a caller."""
    def strings(x):
        if type(x) is str:
            yield x
        elif type(x) is list:
            for item in x:
                yield from strings(item)
        elif type(x) is dict:
            for k, v in x.items():
                yield k
                if type(v) in (str, int, float):
                    yield f"{k}={v}"
                yield from strings(v)
    upper = "public"
    for value in strings(payload):
        s = unicodedata.normalize("NFKC", value)
        s = "".join(c for c in s if unicodedata.category(c) != "Cf")
        require(not SECRET.search(s), "intake requires redaction")
        if upper != "sensitive" and (
            PERSONAL.search(s) or any(_valid_cn_id(m.group(0)) for m in CN_ID.finditer(s))
        ):
            upper = "sensitive"
    return upper


# Local security-root vocabulary. These objects describe and validate facts;
# construction is not a capability, and no method in this module executes
# actions, signs for a person, or reads another trust domain's files.
PROOF_KINDS = frozenset(("unverified", "live_session", "local_bound", "portable_verified"))
CLAIMS = frozenset(("observation", "producer", "authorization", "execution"))
SINKS = frozenset(("sink-0", "sink-1", "sink-2", "sink-3", "sink-4"))
ADMISSION_FIELDS = frozenset((
    "principal_id", "device_id", "venue", "binding_id", "binding_epoch",
    "policy_epoch", "governance_frontier", "acceptance_position", "occurrence_id",
    "roles", "p_hist", "proof", "tier_id", "after", "C", "K_c", "K_i", "W_lock",
))
ROLE_FIELDS = frozenset(("observer", "producer", "signer", "authorizer", "executor"))
_UNKNOWN = "unknown"


def _security_id(value):
    # Identities are privacy-safe logical references, never paths or credentials.
    return type(value) is str and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value))


def _ids(values):
    return (type(values) is list and all(_security_id(x) and x != _UNKNOWN for x in values)
            and len(values) == len(set(values)))


def _exact_security(value, fields):
    require(type(value) is dict and value.keys() == set(fields), "invalid security record shape")


def _known_id(value):
    return _security_id(value) and value != _UNKNOWN


@dataclass(frozen=True)
class CompleteRoute:
    """One resolved route represented by stable, configured endpoint identities.

    Each endpoint ID denotes the complete registered endpoint, audience or
    storage descriptor, not a model display name or a freely supplied URL.
    None denotes a deliberately absent hop. Unknown is not a wildcard.
    Recipients and copies are exact sets; ordering is irrelevant.
    """
    A: tuple[str, ...] | None
    B: tuple[str, ...] | None
    C: tuple[str, ...] | None
    purpose: str
    shape: str
    retention: str

    def __post_init__(self):
        require(any(x is not None for x in (self.A, self.B, self.C))
                and all(x is None or (type(x) is tuple and x
                                      and all(_known_id(i) for i in x)
                                      and len(x) == len(set(x))
                                      and x == tuple(sorted(x)))
                        for x in (self.A, self.B, self.C))
                and all(_known_id(x) for x in (self.purpose, self.shape, self.retention)),
                "unknown or incomplete security route")

    @classmethod
    def parse(cls, value):
        _exact_security(value, ("A", "B", "C", "purpose", "shape", "retention"))
        for k in ("A", "B", "C"):
            require(value[k] is None or (_ids(value[k]) and value[k]), "unknown or incomplete hop")
        return cls(*(None if value[k] is None else tuple(sorted(value[k])) for k in ("A", "B", "C")),
                   *(value[k] for k in ("purpose", "shape", "retention")))

    def record(self):
        return {**{k: None if getattr(self, k) is None else list(getattr(self, k))
                   for k in ("A", "B", "C")},
                "purpose": self.purpose, "shape": self.shape, "retention": self.retention}


# These are requirements for physical partition IDs, never asserted physical
# capabilities. The actual trusted environment must separately establish
# those capabilities before a route is eligible; a name cannot prove them.
PHYSICAL_MINIMUM = {
    "public": frozenset(),
    "private": frozenset(("controlled_readers",)),
    "sensitive": frozenset(("controlled_readers", "host_admission", "encrypted_backup",
                            "no_warm_cache", "no_disk_index", "no_default_public_egress")),
    "restricted": frozenset(("controlled_readers", "host_admission", "encrypted_backup",
                              "no_warm_cache", "no_disk_index", "no_default_public_egress",
                              "independent_key")),
}
PII_PROTECTION = frozenset(("host_admission", "encrypted_backup", "no_default_public_egress"))
PROTECTION_FIELDS = frozenset().union(*PHYSICAL_MINIMUM.values())


@dataclass(frozen=True)
class LogicalTier:
    tier_id: str
    display: str
    physical_partition_id: str
    required_protection: frozenset[str]
    routes: frozenset[CompleteRoute]
    retired: bool = False

    def __post_init__(self):
        require(_known_id(self.tier_id) and type(self.display) is str and self.display.strip()
                and len(self.display) <= 128 and screen(self.display) == "public"
                and self.physical_partition_id in PHYSICAL_MINIMUM
                and type(self.required_protection) is frozenset
                and self.required_protection >= PHYSICAL_MINIMUM[self.physical_partition_id]
                and self.required_protection <= PROTECTION_FIELDS
                and type(self.routes) is frozenset
                and all(type(r) is CompleteRoute for r in self.routes)
                and type(self.retired) is bool, "invalid logical tier or physical protection")

    @classmethod
    def parse(cls, row):
        _exact_security(row, ("tier_id", "display", "physical_partition_id",
                              "required_protection", "routes", "retired"))
        require(_ids(row["required_protection"]) and type(row["routes"]) is list,
                "invalid tier policy")
        routes = [CompleteRoute.parse(r) for r in row["routes"]]
        require(len(routes) == len(set(routes)), "duplicate complete route")
        return cls(row["tier_id"], row["display"], row["physical_partition_id"],
                   frozenset(row["required_protection"]), frozenset(routes), row["retired"])

    def effective_record(self):
        # Display-only rename/order changes neither this record nor authority.
        return {"tier_id": self.tier_id, "physical_partition_id": self.physical_partition_id,
                "required_protection": sorted(self.required_protection),
                "routes": sorted((r.record() for r in self.routes), key=digest), "retired": self.retired}


class TierPolicy:
    """Immutable logical catalogue for the currently authorized policy epoch.

    An ID cannot be reused via dropping it and adding a new same-named row.
    Callers publish effective changes only through the trusted governance
    control plane after reviewing complete route changes.
    """

    def __init__(self, rows):
        require(type(rows) is list and rows, "logical tier catalogue required")
        parsed = [LogicalTier.parse(r) for r in rows]
        self._tiers = MappingProxyType({r.tier_id: r for r in parsed})
        require(len(self._tiers) == len(parsed), "duplicate stable tier identity")

    def resolve(self, tier_id, *, new=False):
        tier = self._tiers.get(tier_id) if _known_id(tier_id) else None
        require(tier is not None and (not new or not tier.retired), "unknown or retired logical tier")
        return tier

    def effective_digest(self):
        return digest([self._tiers[k].effective_record() for k in sorted(self._tiers)])

    def changes(self, newer):
        require(type(newer) is TierPolicy and self._tiers.keys() <= newer._tiers.keys(),
                "retire tier identities, never discard them")
        for k, old in self._tiers.items():
            require(not old.retired or newer._tiers[k].retired, "retired tier cannot be reused")
            # Partition/protection changes require an approved storage transition,
            # never a simple logical-table edit.
            new = newer._tiers[k]
            require((old.physical_partition_id, old.required_protection) ==
                    (new.physical_partition_id, new.required_protection),
                    "physical protection transition requires separate controlled migration")
        before = {(k, r) for k, t in self._tiers.items() for r in t.routes}
        after = {(k, r) for k, t in newer._tiers.items() for r in t.routes}
        convert = lambda entries: sorted(
            [{"tier_id": k, "route": r.record()} for k, r in entries], key=digest)
        return {"added": convert(after-before), "removed": convert(before-after),
                "created": sorted(newer._tiers.keys()-self._tiers.keys()),
                "retired": sorted(k for k, t in newer._tiers.items()
                                  if t.retired and k in self._tiers and not self._tiers[k].retired),
                "old": self.effective_digest(), "new": newer.effective_digest()}


def local_default_tiers(routes_by_tier):
    """Five stable logical roots; the legacy physical partition IDs stay put.

    The trusted configuration layer supplies actual approved local routes,
    or no routes. It is not safe to infer remote routes from tier names.
    'mentionable' shares private storage and imports no privacy exceptions.
    """
    require(type(routes_by_tier) is dict and routes_by_tier.keys() <= {"public", "mentionable", "private", "sensitive", "restricted"},
            "invalid default route catalogue")
    tiers = []
    for ident, display, partition in (
            ("public", "公开", "public"), ("mentionable", "可公开提及", "private"),
            ("private", "私域", "private"), ("sensitive", "敏感", "sensitive"),
            ("restricted", "受限", "restricted")):
        tiers.append({"tier_id": ident, "display": display, "physical_partition_id": partition,
                      "required_protection": sorted(PHYSICAL_MINIMUM[partition]),
                      "routes": deepcopy(routes_by_tier.get(ident, [])), "retired": False})
    return tiers


def validate_admission(row):
    """Validate persisted, statement-wise local acceptance metadata.

    A valid shape is not proof that the sender was a person or the authority
    is live. Only the trusted accepting journal/engine binds those facts.
    """
    _exact_security(row, ADMISSION_FIELDS)
    require(all(_known_id(row[k]) for k in ("principal_id", "binding_id", "binding_epoch",
                                           "policy_epoch", "governance_frontier", "occurrence_id",
                                           "tier_id"))
            and all(_security_id(row[k]) for k in ("device_id", "venue"))
            and type(row["acceptance_position"]) is int and row["acceptance_position"] > 0,
            "invalid acceptance binding")
    _exact_security(row["roles"], ROLE_FIELDS)
    require(all(v is None or _security_id(v) for v in row["roles"].values()),
            "invalid role provenance")
    _exact_security(row["proof"], CLAIMS)
    require(all(type(v) is str and v in PROOF_KINDS for v in row["proof"].values())
            and "portable_verified" not in row["proof"].values(),
            "portable verification is disabled")
    if row["proof"]["observation"] == "local_bound":
        require(row["venue"] == "local-bound" and _known_id(row["device_id"])
                and row["roles"]["observer"] == row["principal_id"],
                "local observation not bound to its actual accepting subject")
    require(all(_ids(row[k]) for k in ("after", "C", "K_c", "K_i")), "invalid provenance closure")
    require(type(row["p_hist"]) is list and not row["p_hist"],
            "local acceptance cannot assert external delivery")
    if row["W_lock"] is not None:
        require(type(row["W_lock"]) is list and row["W_lock"], "invalid item route lock")
        routes = [CompleteRoute.parse(r) for r in row["W_lock"]]
        require(len(routes) == len(set(routes)), "duplicate item route lock")
    # The schema keys and proof-kind enum are protocol metadata, not human
    # payload (the key authorization is not an actual credential). Scan all
    # values, including nested route/role identities, without treating field
    # names as input text.
    def values(obj):
        if type(obj) is dict:
            return [values(v) for v in obj.values()]
        if type(obj) is list:
            return [values(v) for v in obj]
        return obj
    require(screen(values(row)) == "public", "security metadata requires controlled redaction")
    return row


def _route_physical_ok(tier, protection_by_partition):
    actual = protection_by_partition.get(tier.physical_partition_id)
    return type(actual) is frozenset and tier.required_protection <= actual <= PROTECTION_FIELDS


def _route_own_ok(policy, route, own_tier, payload, protection_by_partition, *, assigning):
    own = policy.resolve(own_tier, new=assigning)
    return (_route_physical_ok(own, protection_by_partition)
            and (screen(payload) != "sensitive" or
                 PII_PROTECTION <= protection_by_partition[own.physical_partition_id])
            and route in own.routes)


def _route_source_metadata(policy, route, sources, key, protection_by_partition):
    item = sources.get(key)
    if not item or item["status"] != "admitted":
        return None
    meta = validate_admission(item["admission"])
    tier = policy.resolve(meta["tier_id"])
    if route not in tier.routes or not _route_physical_ok(tier, protection_by_partition):
        return None
    if meta["W_lock"] is not None and route not in {CompleteRoute.parse(r) for r in meta["W_lock"]}:
        return None
    return meta


def route_allowed(policy, route, *, own_tier, payload, sources, source_closure, live,
                  evidence_ok, authority_ok, sink, protection_by_partition, assigning=True):
    """Five-way gate over an exact actual route and verified source catalogue.

    Only the trusted broker supplies live/evidence/authority results. It must
    not expose this predicate's arguments directly to a model-facing RPC.
    Returns no missing-source metadata. No permit, consumption or external
    action is performed here. In the V0 base there is no general-purpose
    exception to hard routes and no portable proof. Retirement stops new
    assignments, not resolution of existing references under current routes.
    The broker sets assigning=False only for an actual accepted item.
    """
    require(type(policy) is TierPolicy and type(route) is CompleteRoute and sink in SINKS
            and all(type(x) is bool for x in (live, evidence_ok, authority_ok, assigning)),
            "invalid gate context")
    _exact_security(source_closure, ("C", "K_c", "K_i"))
    if not all(_ids(source_closure[k]) for k in source_closure):
        return False
    try:
        if not (live and evidence_ok and authority_ok):
            return False
        if not _route_own_ok(policy, route, own_tier, payload, protection_by_partition,
                             assigning=assigning):
            return False
        pending = [(key, kind == "K_i") for kind, ids in source_closure.items() for key in ids]
        visited = set()
        while pending:
            key, control = pending.pop()
            if (key, control) in visited:
                continue
            visited.add((key, control))
            meta = _route_source_metadata(policy, route, sources, key, protection_by_partition)
            if meta is None:
                return False
            # Data supplied by an unverified producer is legal read material
            # in an approved route, never authority for high-impact control.
            if control and sink in ("sink-2", "sink-3", "sink-4"):
                if meta["proof"]["authorization"] != "local_bound":
                    return False
            pending.extend((source, control or kind == "K_i")
                           for kind in ("C", "K_c", "K_i") for source in meta[kind])
        return True
    except (KeyError, TypeError, ValueError):
        return False


def _fixed_console_observation_material_allowed(policy, book, scope, action_scope, *,
                                                protection_by_partition):
    """Data-route predicate solely for the existing native Console owner slot.

    The native Console fixes the actual observation/choice/reason outside
    model selection. Its subsequent exact, independently checked owner turn
    authorizes the action; this predicate supplies no grant or effect. Every
    historical C/K_c/K_i node is material on this specific route, not the
    controller of this new independent owner action. Retain the original
    graph and use the very same per-node secrecy/physical/route checks.
    General route_allowed retains all its recursive control requirements.
    """
    from .journal import stable
    from .wire import sha
    try:
        validate_action_scope(action_scope)
        route = CompleteRoute.parse(action_scope["route"])
        target_id = action_scope["target"]
        target = book.events.get(target_id)
        record = book.security_history.admissions.get(target_id)
        local_console = CompleteRoute.parse({
            "A": ["native-console"], "B": ["owner-local"], "C": ["private-local"],
            "purpose": "memory-governance", "shape": "raw", "retention": "authority-local",
        })
        if (type(policy) is not TierPolicy or route != local_console
                or action_scope["action"] not in GOVERNANCE_ACTIONS
                or action_scope["revocation"] != "policy-bound"
                or not target or target["op"] != "security-observe" or target["scope"] != scope
                or not record or action_scope["head"] != sha(stable(target))
                or action_scope["tier_id"] != record["admission"]["tier_id"]
                or not _route_own_ok(policy, route, action_scope["tier_id"], action_scope["effect"],
                                     protection_by_partition, assigning=False)):
            return False
        index = book.security_history.view(accepted=book.version, governance=book.version)
        pending, seen = [target_id], set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            event = book.events.get(key)
            meta = _route_source_metadata(policy, route, index, key, protection_by_partition)
            if (meta is None or not event or event["scope"] != scope
                    or event.get("admission") != meta):
                return False
            pending.extend(source for kind in ("C", "K_c", "K_i") for source in meta[kind])
        return True
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


# The single local owner-turn data contract. Issuance is restricted to the
# controlled console/engine, not this validator or a model-provided digest.
ACTION_FIELDS = frozenset(("action", "target", "head", "effect", "route", "tier_id",
                           "expires_at", "uses", "revocation"))
TURN_FIELDS = frozenset(("ingress", "principal_id", "device_id", "binding_epoch",
                         "policy_epoch", "governance_frontier", "native_id",
                         "text", "text_sha256", "proposal", "action_scope"))


def _hex_sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _head_sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) is not None


def _security_moment(value):
    require(type(value) is str and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value), "invalid security UTC")
    try:
        moment = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        require(False, "invalid security UTC")
    require(moment.tzinfo is not None, "invalid security UTC")
    return moment


def validate_action_scope(value):
    if value == "none":
        return value
    _exact_security(value, ACTION_FIELDS)
    require(all(_known_id(value[k]) for k in ("action", "target", "tier_id", "revocation"))
            and _head_sha(value["head"])
            and type(value["effect"]) is str and value["effect"].strip()
            and len(value["effect"]) <= 8192
            and type(value["uses"]) is int and value["uses"] == 1,
            "invalid local single-use action scope")
    CompleteRoute.parse(value["route"])
    _security_moment(value["expires_at"])
    screen([value["action"], value["target"], value["effect"],
            value["revocation"], value["route"]])
    return value


NATIVE_TURN_FIELDS = frozenset(("source_receipt", "native_binding_id", "native_host", "native_occurrence_id"))


def native_owner_turn_id(source_receipt, binding_id, occurrence_id):
    # Distinct occurrence identity, not a producer/authentication proof.
    from .journal import stable
    from .wire import sha
    return "native-"+sha(stable([source_receipt,binding_id,occurrence_id]))[:52]


def validate_owner_turn(value):
    native = type(value) is dict and value.get("ingress") == "native-hook"
    _exact_security(value, TURN_FIELDS | NATIVE_TURN_FIELDS if native else TURN_FIELDS)
    require(value["ingress"] in ("console", "native-hook") and value["principal_id"] == "owner"
            and all(_known_id(value[k]) for k in ("device_id", "binding_epoch",
                                                 "policy_epoch", "governance_frontier", "native_id"))
            and type(value["text"]) is str and value["text"].strip()
            and len(value["text"]) <= 65536 and _hex_sha(value["text_sha256"]),
            "unverified owner turn")
    from .wire import sha
    require(sha(value["text"].encode()) == value["text_sha256"], "changed native turn")
    proposal = value["proposal"]
    action = validate_action_scope(value["action_scope"])
    if native:
        require(action == "none" and all(_known_id(value[k]) for k in ("source_receipt",
                    "native_binding_id", "native_occurrence_id"))
                and value["native_host"] in ("agy", "codex", "claude-code")
                and value["native_id"] == native_owner_turn_id(value["source_receipt"],
                    value["native_binding_id"], value["native_occurrence_id"]),
                "native ordinary input is not an authorization or an unlinked observation")
    if action == "none":
        require(proposal is None, "ordinary turn cannot mint a proposal")
    else:
        _exact_security(proposal, ("title", "target", "head", "options", "chosen"))
        require(type(proposal["title"]) is str and proposal["title"].strip()
                and type(proposal["options"]) is list and 2 <= len(proposal["options"]) <= 32
                and all(type(opt) is str and opt.strip() and len(opt) <= 8192
                        for opt in proposal["options"])
                and type(proposal["chosen"]) is int and 0 <= proposal["chosen"] < len(proposal["options"])
                and proposal["target"] == action["target"] and proposal["head"] == action["head"]
                and proposal["options"][proposal["chosen"]] == action["effect"],
                "owner proposal binding changed")
        screen([proposal["title"], *proposal["options"]])
    screen(value["text"])
    return value


def owner_turn_matches(stored, *, proposal, action_scope, policy_epoch, binding_epoch,
                       governance_frontier, now, used=False):
    """Read-only comparison against the *persisted* controlled turn.

    Never treats a caller's replica, equality of hashes, or a mere role label
    as issuance. The caller must resolve the receipt on the real authority;
    the consuming write must verify the same conditions atomically.
    """
    try:
        validate_owner_turn(stored)
        if used or stored["action_scope"] == "none":
            return False
        return (stored["proposal"] == proposal and stored["action_scope"] == action_scope
                and stored["policy_epoch"] == policy_epoch
                and stored["binding_epoch"] == binding_epoch
                and stored["governance_frontier"] == governance_frontier
                and _security_moment(now) < _security_moment(stored["action_scope"]["expires_at"]))
    except (KeyError, TypeError, ValueError):
        return False


SECURITY_OPS = frozenset(("security-observe", "security-owner-turn", "security-consume", "security-proof",
                          "security-governance", "security-quarantine"))
GOVERNANCE_ACTIONS = frozenset(("invalidate", "tombstone"))


def has_security_originals(events):
    """Presence is not a live frontier or a portable trust assertion."""
    return any(type(event) is dict and
               (event.get("op") in SECURITY_OPS or "admission" in event)
               for event in events)


class SecurityHistory:
    """Deterministic projection of additional, append-only security originals.

    The enclosing journal, not this object, owns the authoritative Git head.
    Historical validity and current authorization remain distinct. No replay
    method emits side effects. A security projection does not by itself make
    existing, non-security-aware data readers safe.
    """

    def __init__(self):
        self.admissions = {}
        self.turns = {}
        self.consume = {}
        self.proofs = {}
        self.quarantine = {}
        self.governance = {}
        self.native_ids = {}
        self.native_owner_sources = {}

    def accept(self, event, position):
        uid, op, scope, data = (event[k] for k in ("id", "op", "scope", "data"))

        def current_frontier(row):
            return next(reversed(self.governance), row["policy_epoch"])

        def event_head():
            # Same canonical bytes that the trusted publication/Console use;
            # this is a target-content binding, not a new identity proof.
            from .journal import stable
            from .wire import sha
            return sha(stable(event))

        if "admission" in event:
            meta = validate_admission(event["admission"])
            require(meta["acceptance_position"] == position, "changed authority acceptance position")
            require(meta["governance_frontier"] == current_frontier(meta),
                    "admission does not name its actual acceptance frontier")
            require(meta["proof"]["observation"] != "live_session",
                    "live session is not a durable authority proof")
            require(op in ("capture", "security-observe")
                    and all(meta["proof"][claim] == "unverified" for claim in
                            ("producer", "authorization", "execution")),
                    "local observation is not evidence of author, authorization or execution")
            for kind in ("after", "C", "K_c", "K_i"):
                require(all(key in self.admissions for key in meta[kind]),
                        "missing earlier security provenance")
            occurrence = (meta["principal_id"], meta["occurrence_id"])
            require(occurrence not in self.native_ids and uid not in self.quarantine,
                    "duplicate or quarantined admitted occurrence")
            self.native_ids[occurrence] = uid
            row = {"position": position, "scope": scope, "op": op,
                   "event_head": event_head(), "admission": deepcopy(meta)}
            if op == "capture":
                from .wire import sha
                require(type(data.get("text")) is str, "invalid native source")
                # Replay integrity links the separately observed owner
                # receipt to its exact original; the digest is not a proof
                # of subject identity or authorization.
                row["source_text_sha256"] = sha(data["text"].encode())
                row["native_host"] = data.get("harness")
            self.admissions[uid] = row
        if op == "security-observe":
            require("admission" in event, "security observation requires acceptance metadata")
            _exact_security(data, ("payload",))
            require(type(data["payload"]) is str and data["payload"].strip()
                    and len(data["payload"]) <= 65536, "invalid observation payload")
            screen(data["payload"])
        elif op == "security-owner-turn":
            require("admission" not in event, "owner turn has a separate protected receipt")
            turn = validate_owner_turn(data)
            require(turn["governance_frontier"] == current_frontier(turn),
                    "owner turn does not name its actual acceptance frontier")
            if turn["ingress"] == "native-hook":
                rid = turn["source_receipt"]
                source = self.admissions.get(rid)
                require(source and source["position"] == position-1 and source["scope"] == scope
                        and source["op"] == "capture" and rid not in self.native_owner_sources
                        and source["source_text_sha256"] == turn["text_sha256"]
                        and source["native_host"] == turn["native_host"], "native owner source is unlinked")
                meta = source["admission"]
                require(meta["principal_id"] == "owner" and meta["proof"]["observation"] == "local_bound"
                        and meta["binding_id"] == turn["native_binding_id"]
                        and meta["occurrence_id"] == turn["native_occurrence_id"]
                        and all(meta[key] == turn[key] for key in ("device_id", "binding_epoch",
                                                   "policy_epoch", "governance_frontier")),
                        "native owner source binding changed")
            occurrence = ("owner", turn["native_id"])
            require(occurrence not in self.native_ids, "duplicate owner native occurrence")
            self.native_ids[occurrence] = uid
            self.turns[uid] = {"position": position, "scope": scope,
                               "event_head": event_head(), "turn": deepcopy(turn)}
            if turn["ingress"] == "native-hook":
                self.native_owner_sources[turn["source_receipt"]] = uid
        elif op == "security-consume":
            _exact_security(data, ("receipt", "proposal", "action_scope", "policy_epoch",
                                  "binding_epoch", "governance_frontier", "operation_id"))
            require(_known_id(data["operation_id"]) and data["receipt"] in self.turns
                    and data["receipt"] not in self.consume, "unknown or consumed owner turn")
            prior = self.turns[data["receipt"]]
            require(data["governance_frontier"] == current_frontier(data),
                    "owner consumption uses an outdated governance frontier")
            require(prior["scope"] == scope and owner_turn_matches(
                    prior["turn"], proposal=data["proposal"], action_scope=data["action_scope"],
                    policy_epoch=data["policy_epoch"], binding_epoch=data["binding_epoch"],
                    governance_frontier=data["governance_frontier"], now=event["at"]),
                    "owner turn does not authorize this exact consumption")
            require(not self._invalidated(data["receipt"], position),
                    "owner turn is invalidated")
            require(all(row["data"]["operation_id"] != data["operation_id"]
                        for row in self.consume.values()), "duplicate operation identity")
            self.consume[data["receipt"]] = {"position": position, "scope": scope, "data": deepcopy(data)}
        elif op == "security-proof":
            _exact_security(data, ("target_event_id", "purpose", "claim", "requested_kind",
                                  "status", "material_sha256"))
            require(data["target_event_id"] in self.admissions
                    and self.admissions[data["target_event_id"]]["scope"] == scope
                    and _known_id(data["purpose"]) and data["claim"] in CLAIMS
                    and data["requested_kind"] == "portable_verified"
                    and data["status"] == "verification_failed"
                    and _hex_sha(data["material_sha256"]), "portable proof is not enabled")
            # Only an explicitly failed proof may be recorded. The target
            # event's existing independent local observation is not changed.
            self.proofs[uid] = {"position": position, "scope": scope,
                                "event_head": event_head(), "data": deepcopy(data)}
        elif op == "security-quarantine":
            _exact_security(data, ("candidate_id", "payload", "requested_kind", "status", "material_sha256"))
            require(_known_id(data["candidate_id"]) and data["candidate_id"] not in self.admissions
                    and data["candidate_id"] not in self.quarantine
                    and type(data["payload"]) is str and data["payload"].strip()
                    and len(data["payload"]) <= 65536 and data["requested_kind"] == "portable_verified"
                    and data["status"] == "verification_failed" and _hex_sha(data["material_sha256"]),
                    "unverified or duplicate quarantine candidate")
            screen(data["payload"])
            self.quarantine[data["candidate_id"]] = {"position": position, "scope": scope,
                                                       "data": deepcopy(data)}
        elif op == "security-governance":
            _exact_security(data, ("target", "action", "reason", "previous", "receipt", "operation_id"))
            require(data["action"] in GOVERNANCE_ACTIONS and type(data["reason"]) is str
                    and data["reason"].strip() and len(data["reason"]) <= 1024
                    and _known_id(data["target"])
                    and data["previous"] == next(reversed(self.governance), None),
                    "invalid governance append")
            use = self.consume.get(data["receipt"])
            require(use is not None and use["position"] == position-1 and use["scope"] == scope
                    and use["data"]["operation_id"] == data["operation_id"]
                    and use["data"]["action_scope"]["action"] == data["action"]
                    and use["data"]["action_scope"]["target"] == data["target"]
                    and use["data"]["action_scope"]["effect"] == data["reason"],
                    "governance effect lacks the exact consumed owner turn")
            target = next((table[data["target"]] for table in
                           (self.admissions, self.turns, self.proofs) if data["target"] in table), None)
            require(target is not None and target["scope"] == scope, "unknown governance target")
            require(use["data"]["action_scope"]["head"] == target["event_head"],
                    "governance target differs from the confirmed source")
            # Ordinary legacy Book readers must not be given a tombstone
            # control path that they do not enforce. Their integration with
            # the security projection is a separate identified boundary.
            require(target.get("op") != "capture", "ordinary source governance not yet integrated")
            screen(data["reason"])
            self.governance[uid] = {"position": position, "scope": scope, "data": deepcopy(data)}

    def _invalidated(self, uid, governance_position):
        return any(row["data"]["target"] == uid
                   and (row["data"]["action"] == "tombstone" or row["position"] <= governance_position)
                   for row in self.governance.values())

    def view(self, *, accepted, governance):
        require(type(accepted) is int and accepted >= 0
                and type(governance) is int and governance >= 0, "invalid security cutoffs")
        projection = {}
        for uid, row in self.admissions.items():
            if row["position"] > accepted:
                continue
            meta = row["admission"]
            unavailable = self._invalidated(uid, governance) or any(
                source not in projection or projection[source]["status"] != "admitted"
                for kind in ("C", "K_c", "K_i") for source in meta[kind])
            projection[uid] = ({"status": "isolated"} if unavailable else
                               {"status": "admitted", "admission": deepcopy(meta)})
        # Do not return owner turn body, raw receipts or failed proof material in
        # this projection: this is strictly a security index, not a data view.
        return projection

    def turn_current(self, receipt, *, proposal, action_scope, policy_epoch, binding_epoch,
                     governance_frontier, now, scope):
        row = self.turns.get(receipt)
        return bool(row and row["scope"] == scope
                    and not self._invalidated(receipt, float("inf"))
                    and owner_turn_matches(row["turn"], proposal=proposal, action_scope=action_scope,
                                           policy_epoch=policy_epoch, binding_epoch=binding_epoch,
                                           governance_frontier=governance_frontier, now=now,
                                           used=receipt in self.consume))
