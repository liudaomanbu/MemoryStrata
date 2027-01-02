"""Installed local workspace. Run this code only as the trusted owner/broker."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import os
import sys
from pathlib import Path
from secrets import token_hex
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from time import time

from .access import Broker, LocalBinding, Profile, _trusted_current
from .book import exact, name, names, text
from .journal import Journal, parse, stable
from .ledger import effective_time
from .security import (DENIED, ORDER, PENDING, CompleteRoute, GOVERNANCE_ACTIONS, PHYSICAL_MINIMUM,
                       TierPolicy, highest, protected, rank, screen, utc,
                       _fixed_console_observation_material_allowed, validate_action_scope, validate_owner_turn)
from .skills_open import OpenGuidance, validate as validate_open_guidance, visible
from .tasks import PHASES, TERMINAL, status
from .wire import Invalid, Stale, require, sha

HANDOFF = "goal next ruled_out constraints pointers"
THREAD_TTL_SECONDS = 1800
_UNSELECTED = object()


def atomic(path, obj):
    raw = stable(obj)
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        stage = Path(f.name)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _lock_identity(info):
    require(S_ISREG(info.st_mode) and info.st_size > 0, "invalid workspace lock file")
    require(info.st_ino != 0, "workspace lock identity unavailable")
    return info.st_dev, info.st_ino


def _lock_path_identity(path):
    try:
        return _lock_identity(path.lstat())
    except OSError:
        raise Invalid("workspace lock unavailable") from None


@contextmanager
def locked(path):
    # Keep the nonempty OS lock object for the lifetime of this workspace
    # or recovery kit. Check its identity before opening and while holding
    # the lock, before yielding to any operation. This guards against
    # accidental damage in a trusted directory, not arbitrary edits by
    # code with the same OS user's file permissions.
    identity = _lock_path_identity(path)
    try:
        lock = path.open("r+b")
    except OSError:
        raise Invalid("workspace lock unavailable") from None
    with lock:
        require(_lock_identity(os.fstat(lock.fileno())) == identity,
                "workspace lock identity changed")
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        require(_lock_identity(os.fstat(lock.fileno())) == identity
                and _lock_path_identity(path) == identity, "workspace lock identity changed")
        yield


def default_config(scope):
    require(name(scope), "scope ID required")
    profile = Profile("local", "unspecified", "local", (scope,), collect=True, process=True)
    return {"levels": ["private"], "scopes": {scope: "private"}, "admitted": False,
            "profiles": {"local": {**asdict(profile), "scopes": [scope]}},
            "rules": {}, "skills": [], "destinations": {}}


def profile_for(cfg, key):
    require(name(key) and key in cfg["profiles"], "unknown profile")
    item = cfg["profiles"][key]
    require(type(item) is dict and names(item.get("scopes"))
            and set(item["scopes"]) <= set(cfg["scopes"]), "profile scope mismatch")
    try:
        return Profile(**{**item, "scopes": tuple(item["scopes"])})
    except TypeError as exc:
        raise Invalid("invalid profile") from exc


def _local_route(binding_id, *, console=False):
    # First activation is only the actual, same-account private local route.
    # A model name or arbitrary configured endpoint text is not a channel.
    return CompleteRoute.parse({
        "A": ["native-console" if console else "local-bound-"+binding_id],
        "B": ["owner-local"], "C": ["private-local"],
        "purpose": "memory-governance" if console else "memory-local",
        "shape": "raw", "retention": "authority-local",
    })


def _security_config(cfg):
    if "local_security" not in cfg:
        return None, []
    raw = cfg["local_security"]
    exact(raw, "tiers bindings")
    require(cfg["levels"] == ["private"] and type(raw["bindings"]) is list,
            "local security first activation requires an ordinary private workspace")
    policy = TierPolicy(raw["tiers"])
    owner_route = _local_route("", console=True)
    root_tier = policy.resolve("private", new=True)
    require(root_tier.physical_partition_id == "private" and owner_route in root_tier.routes,
            "native owner route must be explicitly configured")
    seen, pairs = set(), set()
    for b in raw["bindings"]:
        exact(b, "id profile scope device_id principal_id tier_id route", "host owner_turns")
        host, owner_turns = b.get("host"), b.get("owner_turns", False)
        require(all(name(b[k]) and b[k] != "unknown" for k in ("id", "profile", "scope",
                    "device_id", "principal_id", "tier_id")) and b["id"] not in seen
                and (host is None or (host in ("agy", "codex", "claude-code") and b["profile"] == "local"))
                and type(owner_turns) is bool
                and (not owner_turns or host is not None and b["principal_id"] == "owner")
                and (host is not None or (b["profile"], b["scope"]) not in pairs)
                and b["scope"] in cfg["scopes"]
                and cfg["scopes"][b["scope"]] == "private", "invalid local security binding")
        profile = profile_for(cfg, b["profile"])
        require(b["scope"] in profile.scopes and profile.environment == "local"
                and profile.device_id in (None, b["device_id"]),
                "binding differs from its trusted local profile")
        tier = policy.resolve(b["tier_id"])
        require(tier.physical_partition_id == "private" and
                CompleteRoute.parse(b["route"]) == _local_route(b["id"])
                and _local_route(b["id"]) in tier.routes,
                "binding must name its complete private local route")
        seen.add(b["id"])
        if host is None:
            pairs.add((b["profile"], b["scope"]))
    return policy, deepcopy(raw["bindings"])


def _security_effective(cfg):
    policy, bindings = _security_config(cfg)
    if policy is None:
        return None
    return {**{k: v for k, v in cfg.items() if k != "local_security"},
            "local_security": {"tiers": policy.effective_digest(),
                               "bindings": sorted(bindings, key=lambda row: row["id"])}}


def _same_security_authority(current, prior):
    """Only a verified pure display revision may leave authority live."""
    epoch = current.get("security_epoch")
    return (epoch is not None and epoch == prior.get("security_epoch")
            and current["paused"] == prior["paused"] and current["floors"] == prior["floors"]
            and _security_effective(current["config"]) == _security_effective(prior["config"]))


def validate_config(cfg):
    exact(cfg, "levels scopes profiles admitted rules skills destinations",
          "navigation open_guidance local_security")
    require(names(cfg["levels"]) and cfg["levels"] and set(cfg["levels"]) <= set(ORDER),
            "invalid level inventory")
    require(type(cfg["scopes"]) is dict and cfg["scopes"] and all(
        name(k) and v in cfg["levels"] for k, v in cfg["scopes"].items()), "invalid scope routing")
    require(type(cfg["admitted"]) is bool and type(cfg["profiles"]) is dict, "invalid admission policy")
    require(cfg["admitted"] or not any(map(protected, cfg["levels"])), "sensitive host not verified")
    for key in cfg["profiles"]:
        profile_for(cfg, key)
    require(type(cfg["rules"]) is dict and all(
        k in cfg["scopes"] and type(v) is dict and all(name(x) and text(s) for x, s in v.items())
        for k, v in cfg["rules"].items()), "invalid rules")
    navigation = cfg.get("navigation", {})
    require(type(navigation) is dict and navigation.keys() <= cfg["scopes"].keys(), "navigation scope")
    for profile in navigation.values():
        exact(profile, "", "pinned protected half_life")
        require(all(names(profile.get(k, [])) for k in ("pinned", "protected")), "navigation keys")
        if "half_life" in profile:
            require(type(profile["half_life"]) is int and profile["half_life"] > 0, "invalid decay")
    require(type(cfg["skills"]) is list, "invalid skill declarations")
    for skill in cfg["skills"]:
        exact(skill, "name scope trigger body kind satisfied_by", "level")
        require(name(skill["name"]) and skill["scope"] in cfg["scopes"]
                and ("level" not in skill or skill["level"] in cfg["levels"])
                and text(skill["trigger"]) and text(skill["body"])
                and skill["kind"] in ("procedure", "capability") and names(skill["satisfied_by"]),
                "invalid skill declaration")
    require(names([s["name"] for s in cfg["skills"]]), "duplicate skill")
    validate_open_guidance(cfg.get("open_guidance", {}), cfg["scopes"])
    require(type(cfg["destinations"]) is dict and all(
        text(k) and v in ORDER for k, v in cfg["destinations"].items()), "invalid release targets")
    _security_config(cfg)
    require(screen(cfg) == "public", "do not store secrets or restricted identifiers in configuration")


def _context_state(state):
    exact(state, "config policy paused floors", "context_epochs security_epoch")
    enabled = type(state["config"]) is dict and "local_security" in state["config"]
    epoch = state.get("security_epoch")
    require((enabled and type(epoch) is str and len(epoch) == 32 and
             all(c in "0123456789abcdef" for c in epoch)) or
            (not enabled and "security_epoch" not in state), "invalid security policy epoch")
    base = {k: v for k, v in state.items() if k != "context_epochs"}
    epochs = state.get("context_epochs", {})
    if "context_epochs" in state:
        scope_map = base["config"].get("scopes") if type(base["config"]) is dict else None
        require(type(scope_map) is dict and type(epochs) is dict and epochs and all(
            k in scope_map and type(v) is str and len(v) == 32
            and all(c in "0123456789abcdef" for c in v) for k, v in epochs.items()),
            "invalid context epochs")
    return base, epochs


def _valid_device_id(value) -> bool:
    return type(value) is str and name(value) and screen(value) == "public"


def parse_device_anchor(anchor: str) -> tuple[str, str | None] | None:
    """Parse canonical objective device anchors ``device.<device_id>[.<attr>]``."""
    if type(anchor) is not str or not anchor.startswith("device."):
        return None
    rest = anchor[len("device."):]
    if not rest:
        return None
    if "." not in rest:
        return (rest, None) if name(rest) else None
    dev_id, attr = rest.split(".", 1)
    return (dev_id, attr) if (name(dev_id) and name(attr)) else None


def _load_device_id(root: Path, vault_id: str | None = None) -> str:
    """Read the node identity; only explicit legacy inspection may tolerate absence."""
    node_path = root / "node.json"
    try:
        mode = node_path.lstat().st_mode
    except FileNotFoundError:
        if vault_id is None:
            raise Invalid("node identity unavailable") from None
        # Compatibility only: the existing, deterministic logical-vault ID
        # is not a new physical node. An owner may explicitly persist it or
        # select another node ID using set_device_id. No machine data is read.
        return "node-" + sha(vault_id.encode())[:16]
    require(S_ISREG(mode), "invalid node identity file")
    node = parse(node_path.read_bytes())
    exact(node, "device_id")
    require(_valid_device_id(node["device_id"]), "invalid logical device_id")
    return node["device_id"]


def _select_thread_note(prior, session, scope, level, note, *, clear_focus=False):
    """Inherit note metadata only from a valid, non-downgraded focus."""
    if note is not _UNSELECTED:
        # The caller has already validated explicitly supplied note metadata.
        return note
    if clear_focus:
        return None
    same_disk_scope = prior.get("scope") == scope
    same_mem_scope = session.active_scope == scope
    # A stale copy is not an alternative source when either same-scope focus
    # carried a higher classification or lacks known provenance.
    for matches, source_level in ((same_disk_scope, prior.get("level")),
                                  (same_mem_scope, session.active_level)):
        if matches and (source_level not in ORDER or rank(source_level) > rank(level)):
            return None
    if same_disk_scope and "note" in prior:
        return prior["note"]
    return session.active_note if same_mem_scope else None


def _threads_by_focus(scope, threads):
    """Group only complete focus identities from the already scoped view."""
    result = {}
    for th in threads:
        task, generation = th.get("task"), th.get("generation")
        if name(task) and name(generation):
            key = (scope, th["level"], task, generation)
            result.setdefault(key, []).append(th["thread_id"])
    return result


class Workspace:
    """Config and handoffs are kept outside all ledger repositories."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.lockfile = self.root / "broker.lock"
        self.identity = parse((self.root/"identity").read_bytes())["vault"]
        require(name(self.identity), "workspace identity")
        self.device_id = _load_device_id(self.root, self.identity)
        self.state = parse((self.root / "current.json").read_bytes())
        self.policy_state, self.context_epochs = _context_state(self.state)
        self.policy = self.state["policy"]
        self.config = self.state["config"]
        validate_config(self.config)
        require(name(self.policy) and self.policy_state == parse((self.root/"policies"/self.policy).read_bytes())
                and type(self.state["paused"]) is bool, "invalid workspace state")
        self.paths = {l: self.root / (l+".git") for l in self.config["levels"]}
        self.security_policy, self._security_bindings = _security_config(self.config)
        self.security_enabled = self.security_policy is not None
        self.security_epoch = self.state.get("security_epoch")
        self.broker = Broker(self.paths, self.config["scopes"], policy=self.policy,
                             admitted=self.config["admitted"], valid=self.active, floors=self.state["floors"],
                             destinations=self.config["destinations"], scope_valid=self.scope_active,
                             security_policy=self.security_policy, security_epoch=self.security_epoch,
                             security_valid=self._security_binding_live if self.security_enabled else None,
                             security_locker=self._security_locked if self.security_enabled else None,
                             # The local logical boundary is this private, same-account trusted
                             # Broker. No OS isolation, protected partition or portable claim.
                             protection_by_partition={"private": PHYSICAL_MINIMUM["private"]}
                             if self.security_enabled else None)

    @classmethod
    def create(cls, root, cfg, *, restoring=False, device_id=None):
        validate_config(cfg)
        if device_id is not None:
            require(_valid_device_id(device_id), "invalid logical device_id")
        path = Path(root)
        path.mkdir(mode=0o700)
        if restoring:
            (path/"incomplete").write_bytes(b"1")
        vault_id = token_hex(16)
        atomic(path/"identity", {"vault": vault_id})
        for sub in ("work", "policies", "cache", "runtime"):
            (path/sub).mkdir(mode=0o700)
        (path/"broker.lock").write_bytes(b"1")
        with locked(path/"broker.lock"):
            atomic(path/"node.json", {"device_id": device_id or ("node-" + token_hex(8))})
        for level in cfg["levels"]:
            Journal.create(path/(level+".git"), level)
        cls._publish(path, cfg, restoring, {k: 0 for k in cfg["levels"]})
        return cls(path)

    def set_device_id(self, device_id: str):
        """Trusted owner control: set this machine's privacy-safe logical device_id."""
        require(_valid_device_id(device_id), "invalid logical device_id")
        with locked(self.lockfile):
            require(not (self.root/"incomplete").exists() and not (self.root/"quarantined").exists(),
                    "incomplete or quarantined workspace")
            # Reload under the authoritative lock; never silently replace
            # an invalid existing identity file with the legacy fallback.
            current_device = _load_device_id(self.root, self.identity)
            require(not self.security_enabled or device_id == current_device,
                    "security binding identity needs the controlled owner entry")
            atomic(self.root/"node.json", {"device_id": device_id})
            self.device_id = device_id
            return Workspace(self.root)

    @staticmethod
    def _publish(root, cfg, paused, floors, *, previous=None):
        state = {"config": cfg, "policy": token_hex(16), "paused": paused, "floors": floors}
        effective = _security_effective(cfg)
        epochs = {}
        if effective is not None:
            same = (previous is not None and previous["paused"] == paused
                    and previous["floors"] == floors
                    and _security_effective(previous["config"]) == effective)
            state["security_epoch"] = previous["security_epoch"] if same else token_hex(16)
            if same:
                # The actual current context generation came from the
                # lock-held fresh state, not an earlier caller's snapshot.
                _, epochs = _context_state(previous)
        atomic(root/"policies"/state["policy"], state)
        atomic(root/"current.json", {**state, "context_epochs": epochs} if epochs else state)

    def _active_state(self):
        if (self.state["paused"] or (self.root/"incomplete").exists()
                or (self.root/"quarantined").exists()):
            return None
        try:
            state, epochs = _context_state(parse((self.root/"current.json").read_bytes()))
            if state == self.policy_state:
                return epochs
            # A controlled display-only revision has a new administrative
            # CAS identity but the same effective authorization. Verify the
            # actual revision record before treating it as such.
            if (self.security_enabled and _same_security_authority(state, self.policy_state)
                    and name(state["policy"])
                    and state == parse((self.root/"policies"/state["policy"]).read_bytes())):
                return epochs
            return None
        except (Invalid, OSError, TypeError, KeyError):
            return None

    def active(self):
        return self._active_state() is not None

    def scope_active(self, scope):
        epochs = self._active_state()
        return (scope in self.config["scopes"] and epochs is not None
                and epochs.get(scope) == self.context_epochs.get(scope))

    def rotate_context(self, scope):
        """Trusted local host control only; never a model-facing MCP action."""
        require(name(scope) and scope in self.config["scopes"], "unknown context scope")
        with locked(self.lockfile):
            fresh = Workspace(self.root)
            if (fresh.identity != self.identity
                    or (fresh.policy_state != self.policy_state and
                        not _same_security_authority(fresh.policy_state, self.policy_state))
                    or not self.scope_active(scope)):
                return False
            # Compare with the authorization instance valid when this transition
            # started, not the latest generation at delivery of its completion.
            # A late or replayed event can never revoke a newer authorization.
            epochs = {**fresh.context_epochs, scope: token_hex(16)}
            atomic(self.root/"current.json", {**fresh.policy_state, "context_epochs": epochs})
            return True

    def change(self, *, cfg=None, paused=None, expected_heads=None):
        with locked(self.lockfile):
            require(not (self.root/"incomplete").exists() and not (self.root/"quarantined").exists(),
                    "incomplete or quarantined workspace")
            fresh = Workspace(self.root)
            require(fresh.policy == self.policy, "refresh policy before editing")
            if expected_heads is not None:
                books, stamp = fresh.broker._snapshot()
                require(expected_heads == {level: book.version for level, book in books.items()}
                        and fresh.broker._current(stamp), "ledger changed before configuration")
            cfg = self.config if cfg is None else cfg
            validate_config(cfg)
            require(cfg["levels"] == self.config["levels"] and cfg["scopes"] == self.config["scopes"],
                    "migrate rather than hiding partitions or changing scope routing")
            paused = self.state["paused"] if paused is None else paused
            require(type(paused) is bool, "invalid pause state")
            # The existing generic configuration command is not an owner
            # Sink-4 receipt issuer. Until precise controlled config changes
            # are connected, it cannot introduce, remove or widen security.
            if self.security_enabled or "local_security" in cfg:
                require(self.security_enabled and "local_security" in cfg
                        and _security_effective(cfg) == _security_effective(fresh.config),
                        "effective security change needs the controlled owner entry")
            self._publish(self.root, cfg, paused, self.state["floors"], previous=fresh.state)
            return Workspace(self.root)

    def issue(self, profile="local", *, harness=None):
        with locked(self.lockfile):
            require(self.active(), "workspace paused or policy changed")
            require(harness is None or (name(harness) and screen(harness) == "public"), "invalid harness")
            p = profile_for(self.config, profile)
            device_id = p.device_id
            if device_id is None:
                # The long-lived workspace may predate a trusted owner rename.
                # Never sign with a cached or derived identity when node.json
                # is missing/unreadable. Read and issue under the same lock.
                try:
                    self.device_id = _load_device_id(self.root)
                except OSError:
                    raise Invalid("node identity unavailable") from None
                device_id = self.device_id
            bound = replace(p, device_id=device_id,
                            harness=harness if harness is not None else p.harness)
            return self.broker.issue(bound)

    @contextmanager
    def _security_locked(self, scope):
        # Same authority lock as configuration, pause and ordinary owner writes.
        # The protected root is not instead serialized by a new side lock.
        with locked(self.lockfile):
            require(self.security_enabled and self.scope_active(scope)
                    and self.config["scopes"].get(scope) == "private",
                    "controlled local security unavailable")
            yield

    def _security_device(self):
        # Reread the actual logical node identity; no profile or CLI parameter
        # can replace it. A damaged/missing identity fails closed.
        try:
            return _load_device_id(self.root)
        except OSError:
            raise Invalid("node identity unavailable") from None

    def _security_binding_epoch(self, scope, device, binding_id, *, host=None, generation=None):
        return sha(stable([self.identity, self.security_epoch, scope,
                          self.context_epochs.get(scope), device, binding_id, host, generation]))

    def _security_binding_live(self, binding, scope):
        # Called within the workspace lock by the trusted Broker. No new
        # authorization is inferred from a caller-supplied binding object.
        try:
            if not self.security_enabled or not self.scope_active(scope):
                return False
            configured = next((x for x in self._security_bindings if x["id"] == binding.binding_id), None)
            device = self._security_device()
            return bool(configured and configured["scope"] == scope == binding.scope
                        and device == configured["device_id"] == binding.device_id
                        and self.identity == binding.vault and configured["principal_id"] == binding.principal_id
                        and configured["tier_id"] == binding.tier_id and binding.venue == "local-bound"
                        and binding.route == _local_route(configured["id"])
                        and binding.policy_epoch == self.security_epoch
                        and configured.get("host") == binding.native_host
                        and configured.get("owner_turns", False) == binding.owner_turns
                        and (binding.owner_verifier is None or binding.owner_turns and callable(binding.owner_verifier))
                        and (binding.native_host is None or _trusted_current(binding.registration_current))
                        and binding.binding_epoch == self._security_binding_epoch(scope, device, configured["id"],
                            host=binding.native_host, generation=binding.native_generation))
        except Exception:  # verifier failures must be closed, never disclose an exception
            return False

    def _security_frontier(self, book):
        return next(reversed(book.security_history.governance), self.security_epoch)

    def _issue_local_bound(self, profile, scope, *, binding_id=None, host=None,
                           generation=None, current=None, native_session=None, owner_verifier=None):
        """Trusted selection of the exact declared local or live native binding.

        Generic Client/CLI profile selection never calls this method. Native
        identity is an actual dispatcher registration, not a proof of a human.
        """
        with self._security_locked(scope):
            native = binding_id is not None
            if native:
                from .harness_plugins import _opaque
                require(name(binding_id) and host in ("agy", "codex", "claude-code")
                        and type(generation) is str and len(generation) == 32
                        and all(c in "0123456789abcdef" for c in generation)
                        and _trusted_current(current) and _opaque(native_session),
                        "native registration unavailable")
            else:
                require(host is generation is current is native_session is owner_verifier is None,
                        "incomplete native registration")
            configured = next((x for x in self._security_bindings
                               if (x["profile"], x["scope"]) == (profile, scope)
                               and (x["id"] == binding_id and x.get("host") == host if native
                                    else x.get("host") is None)), None)
            device = self._security_device()
            require(configured is not None and configured["device_id"] == device
                    and (owner_verifier is None or native and configured.get("owner_turns", False)
                         and configured["principal_id"] == "owner" and callable(owner_verifier)),
                    "local binding unavailable")
            p = profile_for(self.config, profile)
            bound = replace(p, scopes=(scope,), device_id=device,
                            harness=host if native else p.harness)
            books, stamp = self.broker._snapshot()
            binding = LocalBinding(
                vault=self.identity, scope=scope, principal_id=configured["principal_id"], device_id=device,
                venue="local-bound", binding_id=configured["id"],
                binding_epoch=self._security_binding_epoch(scope, device, configured["id"],
                                                           host=host, generation=generation),
                policy_epoch=self.security_epoch, governance_frontier=self._security_frontier(books["private"]),
                tier_id=configured["tier_id"], route=_local_route(configured["id"]),
                native_host=host, native_generation=generation, native_session=native_session,
                owner_turns=configured.get("owner_turns", False), registration_current=current,
                owner_verifier=owner_verifier,
            )
            require(self.broker._current(stamp) and self._security_binding_live(binding, scope),
                    "controlled local generation changed")
            return self.broker.issue(bound, local_binding=binding)

    def _security_owner_context(self, scope, book):
        device = self._security_device()
        return {"device_id": device, "policy_epoch": self.security_epoch,
                "binding_epoch": self._security_binding_epoch(scope, device, "native-console"),
                "governance_frontier": self._security_frontier(book)}

    @staticmethod
    def _native_console_only():
        # This is the native control-plane path, not an OS identity proof.
        # The Console renders, reads the native input itself, and calls these
        # private methods. The CLI/RPC accepts no owner-turn JSON argument.
        require(sys.stdin.isatty() and sys.stdout.isatty(),
                "native owner control plane not available")

    def _security_governance_target(self, book, scope, action_scope):
        validate_action_scope(action_scope)
        target = book.events.get(action_scope["target"])
        admitted = book.security_history.admissions.get(action_scope["target"])
        require(action_scope["action"] in GOVERNANCE_ACTIONS
                and target and target["scope"] == scope and target["op"] == "security-observe"
                and admitted and action_scope["head"] == sha(stable(target))
                and action_scope["tier_id"] == admitted["admission"]["tier_id"]
                and CompleteRoute.parse(action_scope["route"]) == _local_route("", console=True)
                and action_scope["revocation"] == "policy-bound",
                "controlled governance target unavailable")
        # Independent native selection supplies the control intent. The
        # observed target is an input/source, not authority for the action.
        require(_fixed_console_observation_material_allowed(self.security_policy, book, scope, action_scope,
                              protection_by_partition={"private": PHYSICAL_MINIMUM["private"]}),
                "controlled governance route unavailable")
        return target

    def _prepare_security_governance(self, scope, target, action, reason):
        """Prepare only an exact local observation governance proposal, no effect."""
        self._native_console_only()
        require(action in GOVERNANCE_ACTIONS and name(target) and text(reason)
                and len(reason) <= 1024 and reason != "取消本次治理"
                and screen(reason) == "public", "invalid governance proposal")
        with self._security_locked(scope):
            books, stamp = self.broker._snapshot()
            book = books["private"]
            row = book.events.get(target)
            meta = book.security_history.admissions.get(target)
            require(row is not None and meta is not None, "controlled governance target unavailable")
            action_scope = {"action": action, "target": target, "head": sha(stable(row)),
                            "effect": reason, "route": _local_route("", console=True).record(),
                            "tier_id": meta["admission"]["tier_id"],
                            "expires_at": (datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(
                                timespec="microseconds").replace("+00:00", "Z"), "uses": 1,
                            "revocation": "policy-bound"}
            self._security_governance_target(book, scope, action_scope)
            proposal = {"title": "治理当前已接纳观察（不改原件）",
                        "target": target, "head": action_scope["head"], "options": [reason, "取消本次治理"]}
            require(self.broker._current(stamp) and self.scope_active(scope), "controlled generation changed")
            return proposal, action_scope, self._security_owner_context(scope, book)

    def _record_console_turn(self, scope, *, native_id, text, proposal, action_scope, expected_context=None):
        """Append only the actual private Console's native turn; never accept it via RPC."""
        self._native_console_only()
        with self._security_locked(scope):
            books, stamp = self.broker._snapshot()
            book = books["private"]
            current = self._security_owner_context(scope, book)
            if action_scope != "none":
                require(expected_context == current, "displayed governance frontier changed")
                self._security_governance_target(book, scope, action_scope)
                # This check uses the trusted selected proposal, not a hash
                # supplied on the command line. A changed/expired selection
                # cannot create a valid single-use action even before replay.
                from .security import _security_moment
                require(_security_moment(utc()) < _security_moment(action_scope["expires_at"]),
                        "displayed governance proposal expired")
            turn = {"ingress": "console", "principal_id": "owner", **current,
                    "native_id": native_id, "text": text, "text_sha256": sha(text.encode()),
                    "proposal": deepcopy(proposal), "action_scope": deepcopy(action_scope)}
            validate_owner_turn(turn)
            require(screen(text) == "public", "owner turn requires controlled redaction")
            receipt = "turn-"+sha(stable([self.identity, native_id]))[:52]
            require(receipt not in book.events and self.broker._current(stamp)
                    and self.scope_active(scope), "controlled owner frontier changed")
            self.broker.stores["private"]._commit_security([
                {"id": receipt, "op": "security-owner-turn", "scope": scope,
                 "at": utc(), "data": turn}], expected=book.version)
            return {"status": "recorded", "receipt": receipt}

    def _consume_console_governance(self, scope, receipt):
        """Consume one persisted turn and append its exact local effect atomically.

        No caller-selected effect, new route or external operation can be
        obtained by submitting a receipt ID here. A retry is not a new action.
        """
        self._native_console_only()
        with self._security_locked(scope):
            books, stamp = self.broker._snapshot()
            book = books["private"]
            history = book.security_history
            row = history.turns.get(receipt)
            require(row and row["scope"] == scope, "unknown owner receipt")
            if receipt in history.consume:
                return {"status": "already_recorded"}
            turn = row["turn"]
            current = self._security_owner_context(scope, book)
            action_scope = turn["action_scope"]
            require(action_scope != "none" and history.turn_current(
                receipt, proposal=turn["proposal"], action_scope=action_scope,
                policy_epoch=current["policy_epoch"], binding_epoch=current["binding_epoch"],
                governance_frontier=current["governance_frontier"], now=utc(), scope=scope),
                "owner receipt is no longer authorized")
            self._security_governance_target(book, scope, action_scope)
            operation = "operation-"+sha(stable([self.identity, receipt]))[:48]
            at = utc()
            batch = [
                {"id": "consume-"+operation[10:], "op": "security-consume", "scope": scope, "at": at,
                 "data": {"receipt": receipt, "proposal": turn["proposal"], "action_scope": action_scope,
                          "policy_epoch": current["policy_epoch"], "binding_epoch": current["binding_epoch"],
                          "governance_frontier": current["governance_frontier"], "operation_id": operation}},
                {"id": "governance-"+operation[10:], "op": "security-governance", "scope": scope, "at": at,
                 "data": {"target": action_scope["target"], "action": action_scope["action"],
                          "reason": action_scope["effect"], "previous": next(reversed(history.governance), None),
                          "receipt": receipt, "operation_id": operation}},
            ]
            require(self.broker._current(stamp) and self.scope_active(scope), "controlled owner frontier changed")
            self.broker.stores["private"]._commit_security(batch, expected=book.version)
            return {"status": "recorded"}

    def owner(self, level, events, *, expected, expected_authority=None):
        """Versioned ordinary control-plane mutation. Never expose to a model."""
        if expected_authority is not None:
            require(level == "private" and len(events) == 1 and events[0]["op"] == "review",
                    "guarded nomination requires one private review")
        return self._owner_commit(level, events, expected=expected,
                                  expected_authority=expected_authority)

    def owner_authority(self, scope):
        """Trusted owner view lineage, not a credential for client sessions."""
        return self.identity, self.policy, self.context_epochs.get(scope)

    def owner_reserved(self, level, event, *, expected, expected_authority=None):
        """Separate one-event operator commit for the human-only intake path."""
        return self._owner_commit(level, [event], expected=expected, reserved=True,
                                  expected_authority=expected_authority)

    def _owner_commit(self, level, events, *, expected, reserved=False, expected_authority=None):
        with locked(self.lockfile):
            if expected_authority is not None:
                fresh = Workspace(self.root)
                scope = events[0]["scope"]
                if (not fresh.scope_active(scope)
                        or fresh.owner_authority(scope) != expected_authority):
                    raise Stale("owner intake authority changed; review again")
            require(self.active() and level in self.paths and type(expected) is int, "inactive or missing level")
            books, stamp = self.broker._snapshot()
            for event in events:
                scope, data = event["scope"], event["data"]
                require(not (event["op"] == "capture" and type(data) is dict and "owner_source" in data),
                        "owner-only dated sources require the atomic date review")
                distinct = (event["op"] in ("owner-intake-review", "owner-intake-date")
                            or event["op"] == "capture" and type(data) is dict and "owner_review" in data)
                require(distinct == reserved and (not reserved or level == "private"),
                        "owner-reserved intake needs the dedicated private operator entry")
                require(scope in self.config["scopes"] and rank(level) >= rank(self.config["scopes"][scope]),
                        "unsafe partition")
                require(not any(event["id"] in b.events for l, b in books.items() if l != level),
                        "event crossed partitions")
                if event["op"] == "task" and data.get("phase") == "completed":
                    old = books[level].tasks.get((scope, data["task"]))
                    for key in old["requirements"] if old else data.get("requirements", {}):
                        require(self.broker._route(books, scope, key) == [level],
                                "cross-partition acceptance needs protected consolidation")
            require(self.broker._current(stamp), "concurrent generation change")
            replies = self.broker.stores[level].commit(events, expected=expected)
            for event in events:
                if event["op"] == "task" and event["data"]["phase"] in TERMINAL:
                    path = self._work_path(level, event["scope"], event["data"]["task"])
                    if path.exists():
                        # An old receipt retry must not erase a reopened generation.
                        current = self.broker.stores[level].read().tasks[event["scope"], event["data"]["task"]]
                        if current["phase"] in TERMINAL:
                            path.unlink(missing_ok=True)
            return replies

    def _work_path(self, level, scope, task):
        return self.root / "work" / (sha(stable([level, scope, task]))+".json")

    def _threads_dir(self, *, create=False) -> Path | None:
        runtime_dir = self.root / "runtime"
        require(not runtime_dir.is_symlink(), "refusing symlinked runtime directory")
        tdir = runtime_dir / "threads"
        if tdir.exists():
            require(not tdir.is_symlink() and tdir.is_dir(), "invalid runtime threads directory")
            return tdir
        if not create:
            return None
        runtime_dir.mkdir(mode=0o700, exist_ok=True)
        tdir.mkdir(mode=0o700, exist_ok=True)
        return tdir

    def _checkpoint_meta_unlocked(self, session, level, scope, task_id, task_generation):
        path = self._work_path(level, scope, task_id)
        if not path.is_file() or path.is_symlink():
            return None
        try:
            prior = parse(path.read_bytes())
        except (Invalid, OSError, TypeError, ValueError):
            return None
        if prior.get("generation") != task_generation or not name(prior.get("version", "")):
            return None
        caller_dev = session.profile.device_id or self.device_id
        rec_dev = prior.get("device_id")
        meta = {
            "version": prior["version"],
            "device_id": rec_dev,
            "environment": prior.get("environment"),
            "same_device": rec_dev in (None, caller_dev),
        }
        if "harness" in prior and prior["harness"] is not None:
            meta["harness"] = prior["harness"]
        if "updated_at" in prior and prior["updated_at"] is not None:
            meta["updated_at"] = prior["updated_at"]
        return meta

    def _touch_thread_unlocked(self, session, scope, *, level, task=_UNSELECTED,
                               clear_focus=False, note=_UNSELECTED, ttl=THREAD_TTL_SECONDS,
                               persist=True, books=None, stamp=None):
        require(type(ttl) is int and 5 <= ttl <= 86400, "invalid thread lease ttl")
        if clear_focus:
            require(task is _UNSELECTED, "do not combine task and clear_focus")
        if task is not _UNSELECTED and task is not None:
            require(name(task), "invalid thread focus task")
        # Startup's private read-only call passes the scope default even
        # when no task was requested. Unlike an explicit board level, this
        # is not a focus switch. Keep the existing authorized partition;
        # the ordinary inheritance below retains its original generation.
        if (books is None and not persist and task is _UNSELECTED
                and not clear_focus and note is _UNSELECTED
                and session.active_scope == scope
                and session.active_level in self.paths
                and not self.broker._access(session, scope, session.active_level)):
            level = session.active_level
        if note is not _UNSELECTED and note is not None:
            require(text(note) and len(note) <= 120 and "\n" not in note and "\r" not in note
                    and rank(screen(note)) <= rank(level), "invalid thread note")
        now_iso = utc()
        now_ep = int(time())
        tdir = self._threads_dir(create=False)
        tpath = (tdir / (session.thread_id + ".json")) if tdir is not None else None
        if tpath is not None:
            require(not tpath.is_symlink(), "refusing symlinked thread lease")
        prior = {}
        if tpath is not None and tpath.is_file():
            try:
                loaded = parse(tpath.read_bytes())
                if loaded.get("thread_id") == session.thread_id and loaded.get("expires_epoch", 0) > now_ep:
                    prior = loaded
            except (Invalid, OSError, TypeError, ValueError):
                prior = {}
        cur_task, generation = None, None
        if not clear_focus:
            if task is _UNSELECTED:
                # Keep the identity that was actually focused, never resolve
                # a previously focused name to the latest (possibly reopened)
                # generation during a heartbeat or read-only board.
                if session.active_scope is not None:
                    if session.active_scope == scope and session.active_level == level:
                        cur_task = session.active_task
                        generation = getattr(session, "_thread_generation", None)
                elif prior.get("scope") == scope and prior.get("level") == level:
                    cur_task = prior.get("task")
                    generation = prior.get("generation")
            elif task is not None:
                # All callers hold the workspace lock. Startup, board and
                # handoff supply the verified view and selected partition.
                # Explicit trusted touches without a view resolve under
                # the same lock, only in their authorized partition.
                gate = self.broker
                if books is None:
                    books, stamp = gate._snapshot()
                bound = books[level].tasks.get((scope, task))
                if (bound is not None and bound["phase"] not in TERMINAL
                        and not gate._access(session, scope, level)
                        and all(gate._route(books, scope, k) == [level]
                                for k in bound["requirements"])):
                    require(gate._current(stamp), "newer task state")
                    cur_task, generation = task, bound["generation"]
        if not name(cur_task):
            cur_task, generation = None, None
        elif not name(generation):
            # Missing/unusable identity conveys no generation evidence.
            generation = None
        cur_note = _select_thread_note(prior, session, scope, level, note,
                                       clear_focus=clear_focus)

        started_iso = prior.get("started_at") or session.started_at or now_iso
        session.active_scope = scope
        session.active_level = level
        session.active_task = cur_task
        # This workspace-owned field lives with the trusted Session, without
        # adding a public authority field or modifying the Broker contract.
        session._thread_generation = generation
        session.active_note = cur_note
        session.started_at = started_iso
        session.updated_at = now_iso

        dev = session.profile.device_id or self.device_id
        record = {
            "thread_id": session.thread_id,
            "device_id": dev,
            "environment": session.profile.environment,
            "scope": scope,
            "level": level,
            "task": cur_task,
            "generation": generation,
            "started_at": started_iso,
            "updated_at": now_iso,
            "expires_epoch": now_ep + ttl,
        }
        if session.profile.harness is not None:
            record["harness"] = session.profile.harness
        if cur_note is not None:
            record["note"] = cur_note

        if persist:
            if clear_focus and cur_note is None:
                if tpath is not None and tpath.exists():
                    tpath.unlink(missing_ok=True)
            else:
                write_dir = self._threads_dir(create=True)
                write_path = write_dir / (session.thread_id + ".json")
                require(not write_path.is_symlink(), "refusing symlinked thread lease")
                atomic(write_path, record)
        return record

    def touch_thread(self, session, scope, *, level=None, task=_UNSELECTED,
                     clear_focus=False, note=_UNSELECTED, ttl=THREAD_TTL_SECONDS):
        gate = self.broker
        with locked(self.lockfile), gate.lock:
            if not gate._live(session, scope):
                return None
            eff_level = self.config["scopes"][scope] if level is None else level
            if eff_level not in self.paths or gate._access(session, scope, eff_level):
                return None
            return self._touch_thread_unlocked(
                session, scope, level=eff_level, task=task,
                clear_focus=clear_focus, note=note, ttl=ttl,
            )

    def release_thread(self, session):
        try:
            tdir = self._threads_dir(create=False)
            if tdir is None:
                return
            tpath = tdir / (session.thread_id + ".json")
            if not tpath.is_symlink():
                tpath.unlink(missing_ok=True)
        except OSError:
            pass

    def _visible_threads_unlocked(self, session, scope, allowed_levels, *, clean_expired=False):
        tdir = self._threads_dir(create=False)
        now_ep = int(time())
        caller_dev = session.profile.device_id or self.device_id
        by_tid = {}
        if tdir is not None:
            for entry in sorted(tdir.glob("*.json")):
                if entry.is_symlink():
                    continue
                try:
                    rec = parse(entry.read_bytes())
                    exp = rec.get("expires_epoch")
                    if type(exp) is not int or exp <= now_ep:
                        if clean_expired:
                            entry.unlink(missing_ok=True)
                        continue
                    tid = rec.get("thread_id")
                    lvl = rec.get("level")
                    sc = rec.get("scope")
                    dev = rec.get("device_id")
                    env = rec.get("environment")
                    if (not name(tid) or sc != scope or lvl not in allowed_levels
                            or not name(dev) or not name(env)):
                        continue
                    view = {
                        "thread_id": tid,
                        "is_self": tid == session.thread_id,
                        "device_id": dev,
                        "same_device": dev == caller_dev,
                        "environment": env,
                        "level": lvl,
                        "task": rec.get("task"),
                        "generation": rec.get("generation") if name(rec.get("generation")) else None,
                        "started_at": rec.get("started_at"),
                        "updated_at": rec.get("updated_at"),
                    }
                    if "harness" in rec and name(rec["harness"]):
                        view["harness"] = rec["harness"]
                    if "note" in rec and text(rec["note"]) and rank(screen(rec["note"])) <= rank(lvl):
                        view["note"] = rec["note"]
                    by_tid[tid] = view
                except (Invalid, OSError, TypeError, ValueError, KeyError):
                    continue
        # Merge in-process live Broker sessions so read-only threads never need disk writes.
        for live_sess in list(self.broker.sessions.values()):
            if live_sess.active_scope is None:
                continue
            tid = live_sess.thread_id
            # The current live focus is authoritative in this broker, even
            # after a non-persisting startup changes it. Don't resurrect the
            # same thread's older on-disk identity in its former scope/level.
            by_tid.pop(tid, None)
            if live_sess.active_scope != scope:
                continue
            lvl = live_sess.active_level
            if lvl not in allowed_levels:
                continue
            dev = live_sess.profile.device_id or self.device_id
            view = {
                "thread_id": tid,
                "is_self": tid == session.thread_id,
                "device_id": dev,
                "same_device": dev == caller_dev,
                "environment": live_sess.profile.environment,
                "level": lvl,
                "task": live_sess.active_task,
                "generation": getattr(live_sess, "_thread_generation", None),
                "started_at": live_sess.started_at,
                "updated_at": live_sess.updated_at,
            }
            if live_sess.profile.harness is not None:
                view["harness"] = live_sess.profile.harness
            if live_sess.active_note and rank(screen(live_sess.active_note)) <= rank(lvl):
                view["note"] = live_sess.active_note
            by_tid[tid] = view
        out = list(by_tid.values())
        out.sort(key=lambda r: (not r["is_self"], r.get("updated_at") or "", r["thread_id"]))
        return out

    def _resolve_device_profiles_unlocked(self, session, books, scope, day, visible_levels, *, projection=None):
        """Resolve authorized Layer-2 ``device.<device_id>[.*]`` objective device states."""
        gate = self.broker
        view = projection if projection is not None else gate._source_projection(session, books, scope)
        cur_dev = session.profile.device_id or self.device_id
        visible_set = set(visible_levels)
        candidate_anchors = {f"device.{cur_dev}"}
        for lvl in visible_levels:
            b = books[lvl]
            for (domain, anchor, _) in b.by_key:
                if domain == scope and parse_device_anchor(anchor) is not None:
                    candidate_anchors.add(anchor)
        # Also probe exact current-device sub-anchors only if the caller might hit a higher partition
        for b in books.values():
            for (domain, anchor, _) in b.by_key:
                if domain == scope:
                    parsed = parse_device_anchor(anchor)
                    if parsed is not None and parsed[0] == cur_dev:
                        candidate_anchors.add(anchor)

        devices = []
        touched_levels = []
        self_perm_required = None
        for anchor in sorted(candidate_anchors):
            parsed = parse_device_anchor(anchor)
            if parsed is None:
                continue
            dev_id, attr = parsed
            is_cur = dev_id == cur_dev
            res, res_lvl = gate._resolve(session, books, scope, anchor, day, projection=view)
            st = res.get("status")
            if st == "absent":
                continue
            if st == "permission_required":
                # Never leak protected anchor names or non-current device existence.
                if is_cur:
                    req = res["required_level"]
                    if self_perm_required is None or rank(req) > rank(self_perm_required["required_level"]):
                        self_perm_required = {"status": "permission_required", "required_level": req}
                continue
            if res_lvl is not None and res_lvl not in visible_set:
                continue
            entry = {
                "anchor": anchor,
                "device_id": dev_id,
                "is_current_device": is_cur,
                "navigation_only": True,
            }
            if attr is not None:
                entry["attribute"] = attr
            if st == "disputed":
                entry["status"] = "disputed"
                if "from" in res:
                    entry["from"] = res["from"]
            elif st == "pending" or res.get("action_status"):
                # Blueprint §9.5: never serve an unverified old value on verify_change.
                entry["status"] = "pending"
                entry["reason"] = res.get("action_status") or res.get("reason") or "pending"
            elif st == "ready" and res_lvl in visible_set:
                entry.update(
                    status="ready",
                    level=res_lvl,
                    value=res["value"],
                    until=res["until"],
                )
                entry["from"] = res["from"]
                require(rank(screen(entry)) <= rank(res_lvl), "device profile classification changed")
            else:
                continue
            if res_lvl in visible_set:
                touched_levels.append(res_lvl)
            devices.append(entry)

        devices.sort(key=lambda e: (not e["is_current_device"], e["device_id"], e["anchor"]))
        return devices, touched_levels, self_perm_required

    def board(self, session, scope, day, *, level=None, task=_UNSELECTED,
              clear_focus=False, note=_UNSELECTED, include_terminal=False):
        """Dots-style scoped task lifecycle, checkpoint device ownership and multithread board."""
        require(name(scope) and effective_time(day) and type(include_terminal) is bool
                and type(clear_focus) is bool, "invalid board query")
        if clear_focus and task is not _UNSELECTED:
            return DENIED.copy()
        gate = self.broker
        with locked(self.lockfile), gate.lock:
            if not gate._live(session, scope):
                return DENIED.copy()
            if level is not None:
                require(level in self.paths, "unavailable level")
                denied = gate._access(session, scope, level)
                if denied:
                    return denied
                visible_levels = [level]
            else:
                visible_levels = [lvl for lvl in self.paths if not gate._access(session, scope, lvl)]
                if not visible_levels:
                    default_lvl = self.config["scopes"][scope]
                    return gate._access(session, scope, default_lvl) or DENIED.copy()
            books, stamp = gate._snapshot()
            projection = gate._source_projection(session, books, scope)
            # Existing mutable focus and thread metadata do not yet carry
            # stable logical tier/source declarations. Never return that
            # aggregate with a guessed policy in a controlled workspace.
            if gate._security_policy is not None:
                return DENIED.copy()
            if any(not projection.whole_scope(lvl) for lvl in visible_levels):
                return DENIED.copy()
            focus_level = level or self.config["scopes"][scope]
            if level is None and task is _UNSELECTED and session.active_scope == scope:
                # Merely reading all visible levels is not a request to move
                # an existing focus to the scope's default partition.
                if session.active_level in visible_levels:
                    focus_level = session.active_level
            if focus_level not in visible_levels:
                focus_level = visible_levels[0]
            if task is not _UNSELECTED and task is not None:
                require(name(task), "invalid focus task")
                matched_levels = []
                for lvl in visible_levels:
                    b = books[lvl]
                    t_obj = b.tasks.get((scope, task))
                    if t_obj is None or t_obj["phase"] in TERMINAL:
                        continue
                    if not projection.task_allowed(lvl, t_obj):
                        return DENIED.copy()
                    if any(gate._route(books, scope, k) != [lvl] for k in t_obj["requirements"]):
                        return PENDING.copy()
                    matched_levels.append(lvl)
                if len(matched_levels) != 1:
                    return DENIED.copy()
                focus_level = matched_levels[0]
            mutating_focus = (task is not _UNSELECTED or clear_focus or note is not _UNSELECTED)
            self_rec = self._touch_thread_unlocked(
                session, scope, level=focus_level, task=task,
                clear_focus=clear_focus, note=note, persist=mutating_focus,
                books=books, stamp=stamp,
            )
            threads = self._visible_threads_unlocked(
                session, scope, set(visible_levels), clean_expired=mutating_focus,
            )
            by_task = _threads_by_focus(scope, threads)
            phase_rank = {
                "awaiting_evidence": 0,
                "active": 1,
                "planned": 2,
                "paused": 3,
                "exploring": 4,
                "completed": 5,
                "dropped": 6,
            }
            cards, touched_levels = [], [focus_level]
            for lvl in visible_levels:
                b = books[lvl]
                for (domain, tid), t_obj in b.tasks.items():
                    if domain != scope:
                        continue
                    if not projection.task_allowed(lvl, t_obj):
                        continue
                    if any(gate._route(books, scope, k) != [lvl] for k in t_obj["requirements"]):
                        continue
                    val = status(b, scope, tid, day)
                    eff_phase = val["effective_phase"]
                    if not include_terminal and eff_phase in TERMINAL:
                        continue
                    ckpt = self._checkpoint_meta_unlocked(session, lvl, scope, tid, t_obj["generation"])
                    card = {
                        "task": tid,
                        "level": lvl,
                        "phase": t_obj["phase"],
                        "effective_phase": eff_phase,
                        "goal": t_obj["goal"],
                        "missing": val["missing"],
                        "generation": t_obj["generation"],
                        "checkpoint": ckpt,
                        "active_threads": by_task.get((scope, lvl, tid, t_obj["generation"]), []),
                    }
                    require(rank(screen(card)) <= rank(lvl), "task board classification changed")
                    cards.append(card)
                    touched_levels.append(lvl)
            for th in threads:
                touched_levels.append(th["level"])
            devices, dev_levels, self_dev_perm = self._resolve_device_profiles_unlocked(
                session, books, scope, day, visible_levels, projection=projection,
            )
            touched_levels.extend(dev_levels)
            focus = (self_rec["level"], self_rec["task"], self_rec["generation"])
            cards.sort(key=lambda c: ((c["level"], c["task"], c["generation"]) != focus,
                                      phase_rank[c["effective_phase"]], c["task"]))
            if not gate._current(stamp) or not gate._live(session, scope):
                return PENDING.copy()
            if not projection.remember({lvl: projection.sources(lvl) for lvl in visible_levels}):
                return DENIED.copy()
            session.taint = highest(session.taint, *touched_levels)
            self_view = dict(next((th for th in threads if th["is_self"]), {
                "thread_id": session.thread_id,
                "is_self": True,
                "device_id": self_rec["device_id"],
                "same_device": True,
                "environment": self_rec["environment"],
                "level": self_rec["level"],
                "task": self_rec["task"],
                "generation": self_rec["generation"],
            }))
            cur_profiles = [d for d in devices if d["is_current_device"]]
            if cur_profiles:
                self_view["device_profile"] = cur_profiles
            if self_dev_perm is not None:
                self_view["device_profile_status"] = self_dev_perm
            return {
                "status": "ready",
                "self": self_view,
                "devices": devices,
                "threads": threads,
                "tasks": cards,
            }

    def handoff(self, session, level, scope, task, *, content=None, previous=_UNSELECTED,
                expected_generation=_UNSELECTED):
        require(name(scope) and name(task) and level in self.paths, "invalid handoff")
        gate = self.broker
        with locked(self.lockfile), gate.lock:
            if gate._access(session, scope, level):
                return DENIED.copy()
            books, stamp = gate._snapshot()
            b = books[level]
            t = b.tasks.get((scope, task))
            if not t or t["phase"] in TERMINAL:
                return DENIED.copy()
            guarded = expected_generation is not _UNSELECTED
            if guarded:
                if expected_generation is None:
                    # An explicit initial read, never a checkpoint update.
                    require(content is None and previous is _UNSELECTED,
                            "generation acquisition is read only")
                else:
                    require(name(expected_generation) and previous is not _UNSELECTED,
                            "explicit generation and version required")
                    if expected_generation != t["generation"]:
                        raise Stale("handoff changed; reload before editing")
            path = self._work_path(level, scope, task)
            prior = parse(path.read_bytes()) if path.is_file() else {}
            if prior.get("generation") != t["generation"]:
                prior = {}
            if guarded and expected_generation is not None and previous != prior.get("version"):
                raise Stale("handoff changed; reload before editing")
            caller_dev = session.profile.device_id or self.device_id
            if content is not None:
                exact(content, HANDOFF)
                require(all(type(v) is str and len(v) <= 8192 for v in content.values())
                        and text(content["goal"]), "invalid working memory")
                require(session.profile.collect and rank(highest(screen(content), session.taint)) <= rank(level),
                        "unsafe handoff")
                if (None if previous is _UNSELECTED else previous) != prior.get("version"):
                    raise Stale("handoff changed; reload before editing")
                require(gate._current(stamp), "newer task state")
                meta = {
                    "device_id": caller_dev,
                    "environment": session.profile.environment,
                    "updated_at": utc(),
                }
                if session.profile.harness is not None:
                    meta["harness"] = session.profile.harness
                prior = {"task": task, "generation": t["generation"], "version": token_hex(16),
                         **meta, "content": content}
                atomic(path, prior)
                self._touch_thread_unlocked(session, scope, level=level, task=task,
                                            books=books, stamp=stamp)
            if not prior and not guarded:
                return {"status": "absent"}
            require(gate._current(stamp), "newer task state")
            session.taint = highest(session.taint, level)
            if not prior:
                # This authorized, named read discloses generation metadata,
                # so apply the same existing taint rule as a present checkpoint.
                return {"status": "absent", "generation": t["generation"], "version": None}
            same_dev = prior.get("device_id") in (None, caller_dev)
            return {"status": "ready", **prior, "same_device": same_dev}

    def guidance(self, session, scope, *, skill=_UNSELECTED, verified_model=None, resource=None):
        """Trusted local broker only: an asserted profile name is not a verified model ID."""
        g = self.broker
        with g.lock:
            if not g._live(session, scope):
                return DENIED.copy()
            level = self.config["scopes"][scope]
            denied = g._access(session, scope, level)
            if denied:
                return denied
            selected = skill is not _UNSELECTED
            if ((verified_model is not None and not name(verified_model))
                    or (selected and not name(skill)) or (not selected and resource is not None)):
                return DENIED.copy()
            mapping = self.config.get("open_guidance", {}).get(scope)
            opened = OpenGuidance(mapping) if mapping is not None else None
            choices, reserved = [], set()
            for s in self.config["skills"]:
                if s["scope"] != scope:
                    continue
                reserved.add(s["name"])
                if not visible(s, verified_model) or ("level" in s and g._access(session, scope, s["level"])):
                    continue
                ceiling = s.get("level", level)
                if selected and skill == s["name"] and resource is None:
                    session.taint = highest(session.taint, level, ceiling)
                    return {"status": "ready", "body": s["body"]}
                if not selected:
                    choices.append({"name": s["name"], "trigger": s["trigger"]})
                    level = highest(level, ceiling)
            if selected:
                if opened is None or skill in reserved:
                    return DENIED.copy()
                result = opened.load(skill, verified_model, resource)
                if result is None or not g._live(session, scope):
                    return DENIED.copy()
                session.taint = highest(session.taint, level)
                return {"status": "ready", "body": result}
            rules = self.config["rules"].get(scope, {})
            if opened is not None:
                choices.extend(opened.summaries(reserved, verified_model))
                if "AGENTS.md" not in rules and (guidance := opened.rules()) is not None:
                    rules = {"AGENTS.md": guidance, **rules}
                if not g._live(session, scope):
                    return DENIED.copy()
            session.taint = highest(session.taint, level)
            return {"status": "ready", "policy": self.policy, "skills": choices, "rules": rules}
