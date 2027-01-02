"""Layer-1 navigation for a trusted, already-issued ordinary Client.

This module is a local host component, not a model operation, new grant or
authoritative source. No old pin, open work note or guidance is transferred.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import timedelta
import os
import stat
from pathlib import Path
from secrets import token_hex

from .attention import Candidate, ScopeDecay
from .book import date_ok, names
from .client import Client
from .context import _evidence, _moment
from .journal import parse, stable
from .ledger import instant
from .recall import _candidate_hints
from .security import DENIED, PENDING, highest, protected, rank, screen
from .skills_open import _directory, _windows_check_handle
from .tasks import status
from .wire import Invalid, require, sha
from .workspace import locked


_NOTICE = "记忆导航（不是采信许可或操作指令；使用前必须重新读取并核验，待核/争议不得以旧值代答）。"
_HINT = "仅在用户对话自然触及本主题时顺手核实；不是已生效事实，不主动推送。"
_PHASE_ORDER = {"awaiting_evidence": 0, "active": 1, "planned": 2}


@dataclass(frozen=True)
class Budget:
    max_lines: int = 120
    max_bytes: int = 8192
    max_tasks: int = 3
    hint_lines: int = 2
    fatigued: bool = False

    def __post_init__(self):
        require(type(self.max_lines) is int and 1 <= self.max_lines <= 1000
                and type(self.max_bytes) is int and 1 <= self.max_bytes <= 1048576
                and type(self.max_tasks) is int and 1 <= self.max_tasks <= 3
                and type(self.hint_lines) is int and 0 <= self.hint_lines <= 2
                and type(self.fatigued) is bool, "invalid layer1 budget")


def _line(entry):
    # JSON quotes/escapes keep complete user-authored strings as data, not
    # injected instructions or a delimiter. Budget the actual rendered UTF-8.
    label, row = entry
    return label + " " + stable(row).decode("utf-8")


def _text(rows):
    return "\n".join([_NOTICE, *map(_line, rows)])


def _size(text):
    return len(text.splitlines()), len(text.encode("utf-8"))


def _fits(rows, budget):
    lines, size = _size(_text(rows))
    return lines <= budget.max_lines and size <= budget.max_bytes


def _fill(output, entries, budget):
    incomplete = False
    used_lines, used_bytes = _size(_text(output))
    for entry in entries:
        lines, size = _size(_line(entry))
        if used_lines+lines <= budget.max_lines and used_bytes+1+size <= budget.max_bytes:
            output.append(entry)
            used_lines += lines
            used_bytes += 1+size  # separator newline
        else:
            incomplete = True
    return incomplete


def _compose(mandatory, tasks, ordinary, hints, budget, order):
    # No partial record, qualification, warning or prefix is returned. All
    # mandatory alerts and pinned records must fit together with the notice.
    rows = list(mandatory)
    if not _fits(rows, budget):
        return {"status": "budget_exceeded"}
    truncated = len(tasks) > budget.max_tasks
    truncated |= _fill(rows, tasks[:budget.max_tasks], budget)
    trial = list(rows)
    _fill(trial, ordinary, budget)
    room = len(trial) - len(rows)
    truncated |= _fill(rows, order(ordinary, room), budget)
    left = 0 if budget.fatigued else budget.hint_lines
    for entry in hints:
        units = _size(_text([entry]))[0] - _size(_NOTICE)[0]
        if units <= left and _fits([*rows, entry], budget):
            rows.append(entry)
            left -= units
    content = _text(rows)
    lines, size = _size(content)
    require(lines <= budget.max_lines and size <= budget.max_bytes, "navigation exceeds budget")
    return {"status": "selected", "navigation_only": True, "text": content,
            "lines": lines, "bytes": size, "truncated": bool(truncated)}


def _arguments(client, day, budget, parents, hints):
    require(type(client) is Client and date_ok(day) and type(budget) is Budget,
            "trusted layer1 request required")
    for keys in (parents, hints):
        require(type(keys) is tuple and len(keys) <= 1000 and names(list(keys)),
                "invalid trusted navigation selection")
    require(client.gate is client.w.broker, "invalid client binding")


def _identity(w):
    return parse((w.root / "identity").read_bytes()) == {"vault": w.identity}


def _ordinary(client):
    w, g, s, scope = client.w, client.gate, client.session, client.scope
    # Do not construct a fresh Session or downgrade an existing high-taint
    # context. Only the already-authorized plain single-partition path.
    if (len(g.stores) != 1 or protected(s.profile.limit) or not _identity(w)
            or any(os.path.lexists(w.root/marker) for marker in ("incomplete", "quarantined"))
            or g.policy != w.policy or g.floors != w.state["floors"]
            or parse((w.root/"policies"/w.policy).read_bytes()) != w.policy_state
            or not w.scope_active(scope) or not g._live(s, scope)):
        return None
    level = next(iter(g.stores))
    if (protected(level) or w.config["levels"] != [level]
            or g.defaults.get(scope) != level or rank(s.taint) > rank(level)
            or g._access(s, scope, level)):
        return None
    return level


def _order(rows, room, book, scope, day, navigation, *, projection=None):
    # Signals have no per-source declaration yet in the controlled format;
    # they must not move the order of a new security-aware view.
    if projection is not None and projection.gate._security_policy is not None:
        return rows
    days = navigation.get("half_life")
    if not days or days > timedelta.max.days or room <= 0 or not rows:
        return rows
    # Reuse the existing scoped, confirmed-use/mention evidence and policy;
    # no retrieval count or unknown value is turned into an adoption score.
    clock = day + "T23:59:59.999999999Z"
    through, cutoff = _moment(clock), instant(clock)
    keys = {r["anchor"] for _, r in rows}
    first = {}
    for (domain, anchor, _), claims in book.by_key.items():
        if domain != scope or anchor not in keys:
            continue
        for claim in claims:
            stamp = book.events[claim["receipt"]]["at"]
            if instant(stamp) <= cutoff:
                seen = _moment(stamp)
                if anchor not in first or seen < first[anchor]:
                    first[anchor] = seen
    audit = _evidence(book, scope, keys, cutoff)
    policy = ScopeDecay(scope, timedelta(days=days), timedelta(days=1))
    scored = []
    for label, row in rows:
        anchor = row["anchor"]
        candidate = Candidate(scope, anchor, first.get(anchor),
                              protected=anchor in navigation.get("protected", ()))
        heat = audit.heat(candidate, now=through, policy=policy,
                          recent=len(rows), display=room)
        scored.append((heat, (label, row)))
    known = [x for x in scored if x[0] is not None]
    known.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in known] + [row for heat, row in scored if heat is None]


def _tasks(book, scope, day, parents, level, *, projection=None, consulted=None):
    rows = []
    for uid in parents:
        task = book.tasks.get((scope, uid))
        if not task or task["phase"] not in _PHASE_ORDER:
            continue
        if projection is not None and not projection.task_allowed(level, task):
            continue
        # A known generated round cannot be selected as a parent even by
        # a mistaken trusted caller. No parsing of free-form task reasons.
        if any(event.startswith("round-") for event in task["history"]):
            continue
        phase = status(book, scope, uid, day)["effective_phase"]
        if phase in _PHASE_ORDER:
            row = {"task": uid, "phase": phase, "goal": task["goal"]}
            require(rank(screen(row)) <= rank(level), "task visibility")
            rows.append(("事务路标", row))
            if projection is not None and consulted is not None:
                for anchor in task["requirements"]:
                    consulted.update(projection.anchor_sources(level, anchor))
    rows.sort(key=lambda item: (_PHASE_ORDER[item[1]["phase"]], item[1]["task"]))
    return rows


def _known_dispute(book, scope, anchor, day):
    # A newly pending original can mask a previously known live dispute.
    # Preserve a non-content warning, never the previous disputed options.
    points = []
    for slot in book.slots(scope, anchor):
        card = book.effective(slot)
        when, state = slot[2], card["status"]
        if when == "unknown" and state == "disputed":
            return True
        if when != "unknown" and when <= day and state in ("ready", "disputed", "pending"):
            points.append((when, state))
    return bool(points) and max(points)[1] == "disputed"


def _project(client, book, books, day, level, budget, parents, hint_anchors, *, projection, consulted):
    g, s, scope = client.gate, client.session, client.scope
    nav = client.w.config.get("navigation", {}).get(scope, {})
    pinned = set(nav.get("pinned", ()))
    keys = {key[1] for key in book.by_key if key[0] == scope} | pinned
    alerts, fixed, rows, routes = [], [], [], {}
    pending = {rid for rid in book.queue if book.events[rid]["scope"] == scope
               and projection.permits(level, {rid})}
    consulted.update(pending)
    if pending:
        alerts.append(("警示", {"status": "pending", "notice": "本作用域有未消化原件；相关项必须核验。"}))
    for key in sorted(keys):
        answer, needed = g._resolve(s, books, scope, key, day, projection=projection)
        decision = answer["status"]
        roots = projection.anchor_sources(level, key)
        if decision != "denied" and projection.permits(level, roots):
            consulted.update(roots)
        if needed is not None:
            require(needed == level, "unexpected partition")
        if decision in ("ready", "absent"):
            routes[key] = (level, answer.get("from", ""))
        if decision == "disputed":
            row = {"anchor": key, "status": "disputed", "notice": "争议未决，不可采信。"}
            if "from" in answer:
                row["from"] = answer["from"]
            target, label = alerts, "警示"
        elif decision == "pending" or (decision == "ready" and answer.get("action_status")):
            # Pending-only candidate names are not ordinary startup discoveries.
            # Withhold an old formal value; an explicitly pinned key can still
            # be identified. Never print the unresolved proposition.
            known = key in pinned or any(
                book.effective(slot)["status"] in ("ready", "disputed")
                for slot in book.slots(scope, key))
            if not known:
                continue
            if _known_dispute(book, scope, key, day):
                row = {"anchor": key, "status": "disputed", "pending": True,
                       "notice": "已知争议及待核资料，不可采信。"}
            else:
                row = {"anchor": key, "status": "pending", "notice": "待核，不可沿用旧值。"}
            reason = answer.get("action_status") or answer.get("reason")
            if reason in ("verify_change", "time_precision_required"):
                row["reason"] = reason
            target, label = alerts, "警示"
        elif decision == "ready" and (key in pinned or answer.get("kind") == "state"):
            # Declared qualifiers were checked in both original span and value
            # by the existing book contract. Keep the entire value and bounds;
            # do not infer or trim qualifications.
            row = {"anchor": key, "status": "navigation_only", "kind": answer["kind"],
                   "value": answer["value"], "from": answer["from"],
                   "until": answer["until"], "timezone": answer["timezone"]}
            target, label = (fixed, "常驻") if key in pinned else (rows, "状态")
        else:
            continue
        require(rank(screen(row)) <= rank(level), "navigation visibility")
        target.append((label, row))

    tasks = _tasks(book, scope, day, parents, level,
                   projection=projection, consulted=consulted)
    hints = []
    if budget.hint_lines and not budget.fatigued:
        for anchor in sorted(hint_anchors):
            route = routes.get(anchor)
            if route is None:
                continue
            # Existing per-source origin/owner-only, effective interval and
            # topic checks run on the same authorized book. Neither the
            # proposed value nor intake ID enters the navigation.
            choices = _candidate_hints({level: book}, scope, day, anchor, (), {anchor: route},
                                       s.profile, projection=projection)
            if choices:
                consulted.update(item["intake_id"] for item, _ in choices)
                row = {"anchor": anchor, "status": "candidate_hint", "notice": _HINT}
                require(rank(screen(row)) <= rank(level), "hint visibility")
                hints.append(("候选待核", row))
    result = _compose(alerts+fixed, tasks, rows, hints, budget,
                      lambda items, room: _order(items, room, book, scope, day, nav,
                                                 projection=projection))
    require(rank(screen(result)) <= rank(level), "rendered navigation visibility")
    return result


def _verified(client, day, budget, parents, hints, level):
    g = client.gate
    proof = {}
    books, stamp = g._snapshot(proof=proof)
    require(set(books) == {level}, "partition changed")
    view = g._source_projection(client.session, books, client.scope)
    require(view.permits(level, set()), "navigation route unavailable")
    consulted = set()
    result = _project(client, books[level], books, day, level, budget, parents, hints,
                      projection=view, consulted=consulted)
    # Controlled cache storage is not yet bound, so a controlled request
    # here is only the live in-memory rendering. The existing legacy
    # store-only path remains free of new provenance/taint effects.
    require(g._current(stamp) and view.remember({level: consulted}),
            "navigation sources changed")
    return result, stamp, proof


def _current(client, level, stamp, proof):
    return (_ordinary(client) == level and client.gate._revalidate_request(stamp, proof)
            and _ordinary(client) == level)


def render_layer1(client, effective_day, *, budget=Budget(), parent_tasks=(), hint_anchors=()):
    """Build an atomic navigation slice for one existing ordinary session.

    Only trusted host-selected parent IDs and candidate topics are accepted.
    This routine issues no session, grants, pins or startup-snapshot handles.
    """
    try:
        _arguments(client, effective_day, budget, parent_tasks, hint_anchors)
        with locked(client.w.lockfile), client.gate.lock:
            level = _ordinary(client)
            if level is None:
                return DENIED.copy()
            result, stamp, proof = _verified(client, effective_day, budget, parent_tasks, hint_anchors, level)
            if not _current(client, level, stamp, proof):
                return PENDING.copy()
            # Any verified projection result conveys information about its
            # ordinary partition, even a budget-exceeded mandatory view.
            client.session.taint = highest(client.session.taint, level)
            return result
    except (Invalid, OSError, TypeError, KeyError, ValueError, AttributeError, UnicodeError, RecursionError, OverflowError):
        return PENDING.copy()


def _cache_status(status):
    return {"status": status, "navigation_only": True}


def _profile_id(client):
    return sha(stable(asdict(client.session.profile)))


def _packet(client, day, budget, parents, hints, level, result, stamp, proof):
    w = client.w
    return {"header": {"format": "layer1-navigation",
                       "vault_identity": w.identity, "scope": client.scope,
                       "allowed_levels": [level], "published_oids": stamp,
                       "policy_id": w.policy, "context_epoch": w.context_epochs.get(client.scope),
                       "recovery_floors": dict(client.gate.floors),
                       "effective_day": day, "budget_spec": asdict(budget),
                       "selection_sha256": sha(stable([sorted(parents), sorted(hints)])),
                       "profile_id": _profile_id(client), "archive_sha256": proof,
                       "content_sha256": sha(result["text"].encode("utf-8"))},
            "navigation": result}


def _plain(st, *, directory=False):
    return ((stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
            and not (getattr(st, "st_file_attributes", 0) &
                     getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)))


def _same_directory(previous, current):
    require(_plain(previous, directory=True) and _plain(current, directory=True)
            and previous.st_ino != 0 and os.path.samestat(previous, current),
            "cache directory changed")


@contextmanager
def _child_directory(binding, folder):
    if os.name == "nt":
        # The existing guidance primitive holds the entire directory chain
        # without FILE_SHARE_DELETE and verifies every opened final path.
        with _directory(folder):
            yield None
    else:
        fd = os.open(folder.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=binding)
        try:
            yield fd
        finally:
            os.close(fd)


@dataclass(frozen=True)
class _CacheLocation:
    path: Path
    root_identity: os.stat_result
    directory_identity: os.stat_result
    root_fd: int | None
    directory_fd: int | None

    def check(self):
        root = self.path.parent.parent
        folder = self.path.parent
        try:
            _same_directory(self.root_identity, root.lstat())
            _same_directory(self.directory_identity, folder.lstat())
            if self.directory_fd is not None:
                _same_directory(self.root_identity, os.fstat(self.root_fd))
                _same_directory(self.directory_identity, os.fstat(self.directory_fd))
                _same_directory(self.directory_identity, os.stat(
                    folder.name, dir_fd=self.root_fd, follow_symlinks=False))
        except FileNotFoundError as exc:
            raise Invalid("cache directory changed") from exc

    def stat(self, name):
        if self.directory_fd is None:
            return (self.path.parent/name).lstat()
        return os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False)

    def open(self, name, flags, mode=0o600):
        if self.directory_fd is None:
            return os.open(self.path.parent/name, flags, mode)
        return os.open(name, flags, mode, dir_fd=self.directory_fd)

    def replace(self, source, dest):
        if self.directory_fd is None:
            os.replace(self.path.parent/source, self.path.parent/dest)
        else:
            os.replace(source, dest, src_dir_fd=self.directory_fd, dst_dir_fd=self.directory_fd)

    def unlink(self, name):
        if self.directory_fd is None:
            (self.path.parent/name).unlink()
        else:
            os.unlink(name, dir_fd=self.directory_fd)

    def check_file(self, name, before, fd):
        opened = os.fstat(fd)
        current = self.stat(name)
        require(_plain(opened) and _plain(current) and opened.st_ino != 0
                and os.path.samestat(before, opened)
                and os.path.samestat(opened, current), "cache file changed")
        if os.name == "nt":
            from msvcrt import get_osfhandle
            _windows_check_handle(get_osfhandle(fd), self.path.parent/name)
        self.check()
        return opened


@contextmanager
def _cache_location(client, level, root_identity, *, create=False):
    # No caller-specified paths. Rebuild only in the existing bound ordinary
    # workspace. Pin the cache directory for the complete IO sequence;
    # checking a pathname before and after a separate open is not a binding.
    root = client.w.root
    folder = root/"cache"
    key = sha(stable([client.w.identity, client.scope, level, _profile_id(client)]))
    with _directory(root) as binding:
        root_fd = None if os.name == "nt" else binding
        _same_directory(root_identity, root.lstat())
        if root_fd is not None:
            _same_directory(root_identity, os.fstat(root_fd))

        def entry():
            if root_fd is None:
                return folder.lstat()
            return os.stat(folder.name, dir_fd=root_fd, follow_symlinks=False)

        try:
            directory = entry()
        except FileNotFoundError:
            if not create:
                raise
            _same_directory(root_identity, root.lstat())
            if root_fd is None:
                folder.mkdir(mode=0o700)
            else:
                os.mkdir(folder.name, mode=0o700, dir_fd=root_fd)
            directory = entry()

        require(_plain(directory, directory=True), "cache directory unavailable")
        with _child_directory(binding, folder) as fd:
            target = _CacheLocation(folder/("layer1-" + key + ".json"),
                                    root_identity, directory, root_fd, fd)
            target.check()
            yield target
            target.check()


def _read_cache_bytes(target, limit):
    name = target.path.name
    target.check()
    before = target.stat(name)
    require(_plain(before) and before.st_size <= limit, "cache not a bounded ordinary file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    fd = target.open(name, flags)
    try:
        opened = target.check_file(name, before, fd)
        require(opened.st_size <= limit, "cache too large")
        with os.fdopen(fd, "rb", closefd=False) as f:
            raw = f.read(limit+1)
        require(len(raw) <= limit, "cache too large")
        target.check_file(name, opened, fd)
    finally:
        os.close(fd)
    target.check()
    return raw


def _check_target(target, name):
    try:
        entry = target.stat(name)
    except FileNotFoundError:
        pass
    else:
        require(_plain(entry), "cache target is not an ordinary file")


def _write_cache(target, raw):
    name = target.path.name
    target.check()
    _check_target(target, name)
    # Use the same temp + fsync + atomic replace protocol as workspace.atomic,
    # but the POSIX stage, replace and cleanup must all be directory-relative.
    # Windows retains the existing non-delete-shared directory chain.
    stage = ".layer1-" + token_hex(16) + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    target.check()
    fd = target.open(stage, flags)
    opened = None
    try:
        try:
            opened = os.fstat(fd)
            target.check_file(stage, opened, fd)
            with os.fdopen(fd, "wb", closefd=False) as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            target.check_file(stage, opened, fd)
        finally:
            os.close(fd)
        # The stage exists only in the bound directory. Refuse rather than
        # publish if either the directory or stage identity changed.
        target.check()
        require(_plain(opened) and os.path.samestat(opened, target.stat(stage)),
                "cache stage changed")
        _check_target(target, name)
        target.replace(stage, name)
        target.check()
        require(os.path.samestat(opened, target.stat(name)), "cache file changed")
    finally:
        # Only remove our own staged inode, never a substituted file.
        if opened is not None:
            try:
                if target.directory_fd is None:
                    target.check()
                current = target.stat(stage)
                if _plain(current) and os.path.samestat(opened, current):
                    target.unlink(stage)
            except FileNotFoundError:
                pass


def _cache_request(client, effective_day, budget, parents, hints, *, write):
    try:
        _arguments(client, effective_day, budget, parents, hints)
        with locked(client.w.lockfile), client.gate.lock:
            if client.gate._security_policy is not None:
                # The local memory route is not permission to persist or
                # open a derived cache in another storage route.
                return _cache_status("stale")
            root_identity = client.w.root.lstat()
            if not _plain(root_identity, directory=True) or root_identity.st_ino == 0:
                return _cache_status("stale")
            level = _ordinary(client)
            if level is None:
                return _cache_status("stale")
            result, stamp, proof = _verified(client, effective_day, budget, parents, hints, level)
            if not _current(client, level, stamp, proof):
                return _cache_status("stale")
            if result["status"] != "selected":
                if write:
                    # A projection-dependent status (e.g. budget_exceeded)
                    # is not the fixed successful store-only acknowledgment.
                    client.session.taint = highest(client.session.taint, level)
                    return _cache_status(result["status"])
                return _cache_status("stale")

            packet = _packet(client, effective_day, budget, parents, hints, level, result, stamp, proof)
            expected = stable(packet)
            try:
                with _cache_location(client, level, root_identity, create=write) as target:
                    if write:
                        _write_cache(target, expected)
                    current = _read_cache_bytes(target, len(expected))
                    # Keep the binding until the physical source and live
                    # authorization have been rechecked. The final path check
                    # must still describe this very directory.
                    if current != expected or not _current(client, level, stamp, proof):
                        return _cache_status("stale")
            except FileNotFoundError:
                return _cache_status("stale" if write else "miss")
            # A cached file supplies no authority, metadata or returned text.
            # Require byte-for-byte equality with the freshly verified
            # projection even if its own header and self hash look valid.
            if write:
                # This exact fixed acknowledgment contains no projection
                # data or metadata. Nothing entered the session context.
                # Retain its existing taint; never lower it.
                return _cache_status("stored")
            client.session.taint = highest(client.session.taint, level)
            return result
    except (Invalid, OSError, TypeError, KeyError, ValueError, AttributeError,
            UnicodeError, RecursionError, OverflowError, NotImplementedError):
        return _cache_status("stale")


def materialize_layer1(client, effective_day, *, budget=Budget(), parent_tasks=(), hint_anchors=()):
    """Store a verified navigation packet; fixed successful ack delivers no view."""
    return _cache_request(client, effective_day, budget, parent_tasks, hint_anchors, write=True)


def read_layer1_cache(client, effective_day, *, budget=Budget(), parent_tasks=(), hint_anchors=()):
    """Verify a packet against a fresh complete authoritative projection.

    This is not an OID-only fast path. Return exactly the independently
    rendered navigation, never trust or replay bytes read from the cache.
    """
    return _cache_request(client, effective_day, budget, parent_tasks, hint_anchors, write=False)
