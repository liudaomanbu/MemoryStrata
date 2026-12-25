"""Installed local workspace. Run this code only as the trusted owner/broker."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import os
from pathlib import Path
from secrets import token_hex
from tempfile import NamedTemporaryFile

from .access import Broker, Profile
from .book import exact, name, names, text
from .journal import Journal, parse, stable
from .security import DENIED, ORDER, highest, protected, rank, screen
from .skills_open import OpenGuidance, validate as validate_open_guidance, visible
from .tasks import TERMINAL
from .wire import Invalid, Stale, require, sha

HANDOFF = "goal next ruled_out constraints pointers"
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


@contextmanager
def locked(path):
    # OS advisory file locks release on process exit. Keep a nonempty lock
    # file on Windows, and never replace that inode while it may be locked.
    with path.open("r+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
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


def validate_config(cfg):
    exact(cfg, "levels scopes profiles admitted rules skills destinations", "navigation open_guidance")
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
    require(screen(cfg) == "public", "do not store secrets or restricted identifiers in configuration")


def _context_state(state):
    exact(state, "config policy paused floors", "context_epochs")
    base = {k: v for k, v in state.items() if k != "context_epochs"}
    epochs = state.get("context_epochs", {})
    if "context_epochs" in state:
        scope_map = base["config"].get("scopes") if type(base["config"]) is dict else None
        require(type(scope_map) is dict and type(epochs) is dict and epochs and all(
            k in scope_map and type(v) is str and len(v) == 32
            and all(c in "0123456789abcdef" for c in v) for k, v in epochs.items()),
            "invalid context epochs")
    return base, epochs


class Workspace:
    """Config and handoffs are kept outside all ledger repositories."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.lockfile = self.root / "broker.lock"
        self.identity = parse((self.root/"identity").read_bytes())["vault"]
        require(name(self.identity), "workspace identity")
        self.state = parse((self.root / "current.json").read_bytes())
        self.policy_state, self.context_epochs = _context_state(self.state)
        self.policy = self.state["policy"]
        self.config = self.state["config"]
        validate_config(self.config)
        require(name(self.policy) and self.policy_state == parse((self.root/"policies"/self.policy).read_bytes())
                and type(self.state["paused"]) is bool, "invalid workspace state")
        self.paths = {l: self.root / (l+".git") for l in self.config["levels"]}
        self.broker = Broker(self.paths, self.config["scopes"], policy=self.policy,
                             admitted=self.config["admitted"], valid=self.active, floors=self.state["floors"],
                             destinations=self.config["destinations"], scope_valid=self.scope_active)

    @classmethod
    def create(cls, root, cfg, *, restoring=False):
        validate_config(cfg)
        path = Path(root)
        path.mkdir(mode=0o700)
        if restoring:
            (path/"incomplete").write_bytes(b"1")
        atomic(path/"identity", {"vault": token_hex(16)})
        for sub in ("work", "policies", "cache"):
            (path/sub).mkdir(mode=0o700)
        (path/"broker.lock").write_bytes(b"1")
        for level in cfg["levels"]:
            Journal.create(path/(level+".git"), level)
        cls._publish(path, cfg, restoring, {k: 0 for k in cfg["levels"]})
        return cls(path)

    @staticmethod
    def _publish(root, cfg, paused, floors):
        state = {"config": cfg, "policy": token_hex(16), "paused": paused, "floors": floors}
        atomic(root/"policies"/state["policy"], state)
        atomic(root/"current.json", state)

    def _active_state(self):
        if (self.state["paused"] or (self.root/"incomplete").exists()
                or (self.root/"quarantined").exists()):
            return None
        try:
            state, epochs = _context_state(parse((self.root/"current.json").read_bytes()))
            return epochs if state == self.policy_state else None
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
            if (fresh.identity != self.identity or fresh.policy_state != self.policy_state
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
            self._publish(self.root, cfg, paused, self.state["floors"])
            return Workspace(self.root)

    def issue(self, profile="local"):
        require(self.active(), "workspace paused or policy changed")
        return self.broker.issue(profile_for(self.config, profile))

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
            if content is not None:
                exact(content, HANDOFF)
                require(all(type(v) is str and len(v) <= 8192 for v in content.values())
                        and text(content["goal"]), "invalid working memory")
                require(session.profile.collect and rank(highest(screen(content), session.taint)) <= rank(level),
                        "unsafe handoff")
                if (None if previous is _UNSELECTED else previous) != prior.get("version"):
                    raise Stale("handoff changed; reload before editing")
                require(gate._current(stamp), "newer task state")
                prior = {"task": task, "generation": t["generation"], "version": token_hex(16),
                         "content": content}
                atomic(path, prior)
            if not prior and not guarded:
                return {"status": "absent"}
            require(gate._current(stamp), "newer task state")
            session.taint = highest(session.taint, level)
            if not prior:
                # This authorized, named read discloses generation metadata,
                # so apply the same existing taint rule as a present checkpoint.
                return {"status": "absent", "generation": t["generation"], "version": None}
            return {"status": "ready", **prior}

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
