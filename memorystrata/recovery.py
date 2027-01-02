"""Operator recovery. The kit, workspace and backup must remain separate."""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from secrets import token_bytes, token_hex
from time import perf_counter

from . import authority
from .book import exact, names
from .git_bridge import REF, _git, _verified_archive, archive_bytes
from .journal import parse, read_snapshot, recovery_packet, stable, verified_journal
from .security import ORDER, has_security_originals, protected, utc
from .wire import Invalid, require, sha
from .workspace import Workspace, atomic, locked, validate_config


def _separate(*paths):
    roots = [Path(p).resolve() for p in paths]
    require(len(set(roots)) == len(paths) and all(p not in q.parents for p in roots for q in roots),
            "workspace, recovery kit and backup require separate locations")


def _write(path, data):
    with os.fdopen(os.open(path, os.O_EXCL | os.O_WRONLY | os.O_CREAT, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _sign(key, obj):
    return hmac.digest(key[:32], stable(obj), "sha256").hex()


def _authenticated(key, obj):
    return {"body": obj, "mac": _sign(key, obj)}


def _read(key, path):
    envelope = parse(path.read_bytes())
    exact(envelope, "body mac")
    require(hmac.compare_digest(_sign(key, envelope["body"]), envelope["mac"]), "unverified recovery data")
    return envelope["body"]


def _seal(key, data, aad, *, open_sealed=False):
    # No plaintext fallback for restricted backups. The application does
    # not implement a cipher, derive keys from a password, or log key bytes.
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag
    except ImportError as exc:
        raise Invalid("restricted backup needs the optional cryptography package") from exc
    box = AESGCM(key[32:])
    if not open_sealed:
        iv = token_bytes(12)
        return iv + box.encrypt(iv, data, aad)
    require(len(data) >= 28, "truncated sealed backup")
    try:
        return box.decrypt(data[:12], data[12:], aad)
    except InvalidTag as exc:
        raise Invalid("invalid sealed backup") from exc


class Kit:
    """Offline, separately protected restore authority + monotone catalog."""

    @classmethod
    def create(cls, path, workspace):
        origin, path = workspace.root, Path(path)
        _separate(path, origin)
        require(workspace.active(), "initialize from an active workspace")
        require(not (origin/"kit-binding").exists(), "a recovery kit is already bound")
        path.mkdir(mode=0o700)
        key = token_bytes(64)
        _write(path/"material", key)
        _write(path/"lock", b"1")
        atomic(path/"catalog", _authenticated(key, {
            "generation": 0, "vault": workspace.identity, "latest": None,
            "floor": {}, "revoked": False,
        }))
        _write(origin/"kit-binding", sha(key).encode())
        return cls(path)

    def __init__(self, path):
        self.path = Path(path).resolve()

    def _read(self):
        key = (self.path/"material").read_bytes()
        require(len(key) == 64, "invalid recovery material")
        catalog = _read(key, self.path/"catalog")
        require(not catalog["revoked"], "restore kit retired")
        return key, catalog

    def backup(self, workspace, destination):
        # The V0 controlled configuration resolves its local admission
        # and Console routes, not a separate destination/reader/retention
        # contract for a whole authority copy and its outer metadata.
        # Never infer that C permission from a directory or a kit.
        require(not workspace.security_enabled, "controlled backup destination route not bound")
        dest = Path(destination)
        _separate(self.path, workspace.root, dest)
        with locked(workspace.lockfile), locked(self.path/"lock"):
            key, catalog = self._read()
            require(workspace.identity == catalog["vault"] and
                    (workspace.root/"kit-binding").read_bytes() == sha(key).encode(), "different workspace")
            broker = workspace.broker
            require(workspace.active(), "pause or generation change")
            require(broker.floors.keys() <= broker.stores.keys(), "incomplete workspace")
            stamp = {}
            version = catalog["generation"]+1
            plan = {"format": "workspace", "vault": workspace.identity, "generation": version,
                    "date": utc(), "identity": token_hex(16), "files": {}, "levels": {}}
            data = {}
            for level, store in broker.stores.items():
                oid = _git(store.path, "rev-parse", "--verify", REF).strip().decode("ascii")
                tree = archive_bytes(store.path, oid)
                stamp[level] = oid
                # Both recovery representations come from one fully verified
                # pinned tree, never a session's memo or two separate reads.
                snapshot, portable = _verified_archive(tree)
                require(snapshot["level"] == level
                        and len(snapshot.get("history", [])) >= broker.floors.get(level, 0),
                        "partition missing or behind")
                _, head, book = read_snapshot(snapshot)
                events = list(book.events.values())
                old = catalog["floor"].get(level, {})
                if old:
                    require(len(events) >= old["count"] and
                            _sign(key, events[:old["count"]]) == old["prefix"], "diverged backup line")
                plan["levels"][level] = {
                    "count": len(events), "prefix": _sign(key, events),
                    "portable": sha(portable),
                }
                data[level] = recovery_packet(head.level, events)
            require(broker._current(stamp), "backup raced publication")
            data["policy"] = stable({
                "state": workspace.state,
                "history": [parse(p.read_bytes()) for p in sorted((workspace.root/"policies").iterdir())
                            if len(p.name) == 32 and p.is_file()],
            })
            for name, content in tuple(data.items()):
                sealed = any(map(protected, plan["levels"])) if name == "policy" else protected(name)
                if sealed:
                    content = _seal(key, content, stable([plan["identity"], name]))
                plan["files"][name] = {"sha256": sha(content), "sealed": sealed}
                data[name] = content
            dest.mkdir(mode=0o700)
            for name, content in data.items():
                _write(dest/(name+".bundle"), content)
            atomic(dest/"manifest", _authenticated(key, plan))
            # Advancing the external watermark is the last operation.
            catalog.update(latest=sha(stable(plan)), generation=version, floor=plan["levels"])
            atomic(self.path/"catalog", _authenticated(key, catalog))
            return {"generation": version, "counts": {k: v["count"] for k, v in plan["levels"].items()},
                    "sealed": any(map(protected, plan["levels"])), "manifest": catalog["latest"]}

    def _verified_inputs(self, src, *, admitted=False, ordinary_only=False):
        """Read under the kit lock, without creating/restoring a destination."""
        key, catalog = self._read()
        plan = _read(key, src/"manifest")
        require(catalog["latest"] == sha(stable(plan)) and plan["vault"] == catalog["vault"]
                and plan["format"] == "workspace", "old, revoked or unrelated backup")
        if ordinary_only:
            require(set(plan["levels"]) == {"private"} and set(plan["files"]) == {"policy", "private"},
                    "preflight requires an ordinary private backup")
        require(admitted is True or not any(map(protected, plan["levels"])), "independent admission required")
        parts = {}
        for name, info in plan["files"].items():
            require(name == "policy" or name in ORDER, "unknown archive member")
            needed = any(map(protected, plan["levels"])) if name == "policy" else protected(name)
            require(info["sealed"] is needed, "unexpected backup protection level")
            content = (src/(name+".bundle")).read_bytes()
            require(sha(content) == info["sha256"], "damaged partition")
            if info["sealed"]:
                content = _seal(key, content, stable([plan["identity"], name]), open_sealed=True)
            parts[name] = parse(content)
        policy = parts.pop("policy")
        cfg = policy["state"]["config"]
        validate_config(cfg)
        require(set(parts) == set(plan["levels"]) == set(cfg["levels"]), "incomplete partition set")
        for level, packet in parts.items():
            obj = verified_journal(packet)
            require(obj["level"] == level
                    and len(obj["events"]) == plan["levels"][level]["count"]
                    and _sign(key, obj["events"]) == plan["levels"][level]["prefix"],
                    "event package mismatch")
        return key, plan, policy, parts

    def verify_backup(self, archive):
        """Preflight only: a full replay into a fresh target still has to succeed."""
        src = Path(archive)
        _separate(src, self.path)
        with locked(self.path/"lock"):
            _, _, _, parts = self._verified_inputs(src, ordinary_only=True)
            events = parts["private"]["journal"]["events"]
            # Authentic old backup bytes do not establish the current
            # governance/consumption/clearance frontier. Report that limit
            # without exposing or enabling a restored copy.
            return {"status": ("preflight_security_frontier_unverified" if has_security_originals(events)
                               else "preflight_ok"), "counts": {"private": len(events)}}

    def restore(self, archive, target, *, admitted=False):
        start = perf_counter()
        src, dest = Path(archive), Path(target)
        _separate(src, dest, self.path)
        with locked(self.path/"lock"):
            key, plan, policy, parts = self._verified_inputs(src, admitted=admitted)
            cfg = policy["state"]["config"]
            # Until the same authority can confirm the latest frontier,
            # do not create a usable target from a backup containing these
            # new security originals. The original archive stays untouched.
            require(not any(has_security_originals(packet["journal"]["events"])
                            for packet in parts.values()),
                    "security frontier unverified; preserve backup in isolation")
            # The new path is unavailable until every partition verifies.
            workspace = Workspace.create(dest, cfg, restoring=True)
            for history in policy["history"]:
                require(len(history["policy"]) == 32 and all(
                    ch in "0123456789abcdef" for ch in history["policy"]), "invalid historical policy")
                atomic(dest/"policies"/history["policy"], history)
            floors = {}
            for level, packet in parts.items():
                journal = workspace.broker.stores[level]
                events = packet["journal"]["events"]
                journal._recover_empty(events)
                floors[level] = journal.read().version
                require(floors[level] == plan["levels"][level]["count"]
                        and sha(authority.export(journal.path)) == plan["levels"][level]["portable"],
                        "logical restore mismatch")
            _write(dest/"kit-binding", sha(key).encode())
            atomic(dest/"identity", {"vault": plan["vault"]})
            Workspace._publish(dest, cfg, True, floors)
            (dest/"incomplete").unlink()
            return {"status": "verified_paused", "counts": floors, "through": plan["date"],
                    "generation": plan["generation"], "elapsed_ms": round((perf_counter()-start)*1000)}

    def _plan(self, workspace, scopes, target, catalog):
        require(workspace.identity == catalog["vault"] and workspace.state["paused"]
                and Workspace(workspace.root).state == workspace.state, "freeze the matching workspace first")
        require(names(scopes) and scopes and set(scopes) <= workspace.config["scopes"].keys(),
                "explicit scopes required")
        _separate(workspace.root, self.path, target)
        require(not Path(target).exists(), "target must be fresh")
        books, stamp = workspace.broker._snapshot()
        # Filtering changes acceptance positions and may omit governance or
        # source dependencies. Do not re-sign or rebuild them by guessing.
        require(not any(has_security_originals(b.events.values()) for b in books.values()),
                "security originals require a verified recovery frontier")
        plan = {"action": "exclude-entire-scopes", "scopes": sorted(scopes),
                "heads": stamp, "policy": workspace.policy, "kit_generation": catalog["generation"],
                "target_sha256": sha(str(Path(target).resolve()).encode()),
                "discard_all_handoffs_and_signals": True, "retire_this_kit": True,
                "excluded_events": {level: sum(event["scope"] in scopes for event in b.events.values())
                                    for level, b in books.items()}}
        return books, {**plan, "approve": sha(stable(plan))}

    def plan(self, workspace, scopes, target):
        with locked(workspace.lockfile), locked(self.path/"lock"):
            _, catalog = self._read()
            return self._plan(workspace, scopes, target, catalog)[1]

    def isolate(self, workspace, scopes, target, approve):
        """Make a new, paused copy without named scopes; never delete originals."""
        with locked(workspace.lockfile), locked(self.path/"lock"):
            key, catalog = self._read()
            books, plan = self._plan(workspace, scopes, target, catalog)
            require(plan["approve"] == approve, "preview changed or missing explicit approval")
            cfg = parse(stable(workspace.config))
            cfg["skills"] = [s for s in cfg["skills"] if s["scope"] not in scopes]
            cfg["rules"] = {k: v for k, v in cfg["rules"].items() if k not in scopes}
            fresh = Workspace.create(target, cfg, restoring=True)
            floors = {}
            for level, b in books.items():
                kept = []
                for event in b.events.values():
                    # Signal version numbers refer to the old global order;
                    # leave all attention telemetry out of the clean copy.
                    if event["scope"] not in scopes and event["op"] != "signal":
                        kept.append(event)
                store = fresh.broker.stores[level]
                store._recover_empty(kept)
                floors[level] = store.read().version
            # Retire all admitted backups in this kit before allowing use
            # of the clean copy. Uncontrolled copies remain a human concern.
            catalog.update(revoked=True, latest=None, retired_at=utc(), plan_digest=approve)
            atomic(self.path/"catalog", _authenticated(key, catalog))
            atomic(workspace.root/"quarantined", {"at": utc(), "plan": approve})
            Workspace._publish(fresh.root, cfg, True, floors)
            (fresh.root/"incomplete").unlink()
            return {"status": "new_copy_paused", "retained": floors, "old_kit": "retired",
                    "excluded": sorted(scopes), "other_copies_verified": False,
                    "physical_erasure_verified": False}
