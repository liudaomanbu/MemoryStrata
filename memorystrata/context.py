"""Bounded, ephemeral startup slices and cheap revalidation."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from secrets import token_hex

from .attention import (AdoptionEvidence, Candidate, ScopeDecay, Stage, UserMention, View,
                        WakeAudit, WakeSignal)
from .book import name, names
from .ledger import effective_time, instant
from .journal import stable
from .security import DENIED, PENDING, highest, protected as protected_level, rank, screen
from .tasks import status
from .wire import Invalid, require, sha
from .workspace import locked, parse_device_anchor


_DEFAULT_TASK_MODE = object()


def _extra_lines(obj):
    if type(obj) is str:
        return max(0, len((obj+"x").splitlines())-1)
    if type(obj) is list:
        return sum(_extra_lines(x) for x in obj)
    if type(obj) is dict:
        return sum(_extra_lines(x) for x in obj.values())
    return 0


def _including_byte_count(base):
    # The response includes its own decimal byte count. Start with one
    # digit to keep the smallest fixed point at powers of ten.
    used = base + 1
    while used != (actual := base + len(str(used))):
        used = actual
    return used


def size(result):
    units = 1 + len(result["items"]) + _extra_lines(result)
    if "guidance" in result:
        g = result["guidance"]
        units += len(g["skills"]) + len(g["rules"]) + len(result["tasks"]) + int(result["pending"])
    result.update(lines=units, bytes=0)
    result["bytes"] = _including_byte_count(len(stable(result)) - 1)
    return units, result["bytes"]


def _fill(result, field, rows, lines, budget, *, mounted=False):
    """Try whole rows in order. A later, shorter row may still fit."""
    if not rows:
        return
    units, used = size(result)
    # Only the array contents and three metadata values can change. Count
    # the fixed envelope once, then each UTF-8 row and its separating comma.
    fixed = used - len(str(units)) - len(str(used)) - len(stable(result["truncated"]))
    selected = result[field]
    for i, row in enumerate(rows):
        if units >= lines:
            result["truncated"] = True
            break
        count = units + 1 + _extra_lines(row)
        if count <= lines:
            extra = len(stable(row)) + bool(selected)
            # A mount announces any remaining candidates until its last row.
            truncated = result["truncated"] or (mounted and i < len(rows) - 1)
            total = fixed + extra + len(str(count)) + len(stable(truncated))
            if _including_byte_count(total) <= budget:
                selected.append(row)
                fixed += extra
                units = count
                continue
        result["truncated"] = True


def _work(workspace, scope, shown):
    notes = []
    for item in shown:
        path = workspace._work_path(item["level"], scope, item["task"])
        notes.append(sha(path.read_bytes()) if path.is_file() else None)
    return notes


def refresh(client, snapshot, day):
    s, scope, g = client.session, client.scope, client.gate
    if not effective_time(day) or type(snapshot) is not str or snapshot not in s.snapshots:
        return PENDING.copy()
    stored_scope, valid_at, heads, shown, last, _ = s.snapshots[snapshot]
    if scope != stored_scope or day != valid_at or not g._current(heads):
        return PENDING.copy()
    if last != _work(client.w, scope, shown):
        return PENDING.copy()
    return {"status": "ready"} if g._live(s, scope) else DENIED.copy()


def _moment(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def _evidence(book, scope, anchors, cutoff):
    """Replay only the verified scope/partition and already-authorized keys."""
    audit, seen = WakeAudit(scope), set()
    stages = {"hit": Stage.RETRIEVED, "injected": Stage.INJECTED, "adopted": Stage.ADOPTED}
    observed_stages = stages.keys() | {"mentioned"}
    for event in book.signals:
        data = event["data"]
        key, interaction, tag = data["anchor"], data["interaction"], data["stage"]
        if event["scope"] != scope or key not in anchors or tag not in observed_stages:
            continue
        identity = (key, interaction, tag)
        # Older ledgers may repeat a stage. Keep its first actual observation;
        # do not invent earlier stages or conflate "shown" with injection.
        if instant(event["at"]) > cutoff or identity in seen:
            continue
        seen.add(identity)
        when = _moment(event["at"])
        if tag == "mentioned":
            audit.append(UserMention(scope, key, interaction, when))
        else:
            proof = AdoptionEvidence.CONFIRMED_USE if tag == "adopted" else None
            audit.append(WakeSignal(scope, key, interaction, stages[tag], when, proof))
    return audit


def _startup_order(rows, scope, books, levels, navigation, day, display):
    """Sort only existing positions within an authorized source partition."""
    days = navigation.get("half_life")
    if not days or not 0 < len(display) < len(rows):
        return rows
    # Never approximate an unrepresentable advisory policy or reject a read.
    if days > timedelta.max.days:
        return rows
    policy = ScopeDecay(scope, timedelta(days=days), timedelta(days=1))
    stamp = day if "T" in day else day + "T23:59:59.999999999Z"
    through, cutoff = _moment(stamp), instant(stamp)
    out = list(rows)
    partitions = {}
    for i, row in enumerate(rows):
        partitions.setdefault(levels[row["anchor"]], []).append(i)
    for level, positions in partitions.items():
        book = books[level]
        by_id = {rows[i]["anchor"]: rows[i] for i in positions}
        room = sum(key in display for key in by_id)
        if not 0 < room < len(by_id):
            continue
        first = {}
        for (domain, anchor, _), claims in book.by_key.items():
            if domain == scope and anchor in by_id:
                for claim in claims:
                    stamp = book.events[claim["receipt"]]["at"]
                    if instant(stamp) <= cutoff:
                        recorded = _moment(stamp)
                        if anchor not in first or recorded < first[anchor]:
                            first[anchor] = recorded
        candidates = [Candidate(scope, key, first.get(key), key in navigation.get("pinned", ()),
                                key in navigation.get("protected", ())) for key in by_id]
        audit = _evidence(book, scope, by_id, cutoff)
        ordered = audit.order(candidates, view=View.STARTUP, now=through, policy=policy,
                              recent=len(by_id), display=room)
        for i, candidate in zip(positions, ordered):
            out[i] = by_id[candidate.memory_id]
    return out


def startup(client, day, *, required=(), lines=8, budget=4096, task=None, task_mode=_DEFAULT_TASK_MODE):
    exact_task = task_mode is not _DEFAULT_TASK_MODE
    require(effective_time(day) and type(required) in (list, tuple) and names(list(required)) and
            type(lines) is int and 1 <= lines <= 1000 and type(budget) is int and 1 <= budget <= 1048576
            and (task is None or name(task)), "invalid startup budget")
    require(not exact_task or (task_mode == "exact" and name(task)), "invalid startup task selection")
    s, scope, g, w = client.session, client.scope, client.gate, client.w
    # Large ordinary partitions, like protected ones, have no cached Book.
    # Recall must re-read the physical archives before using this request's
    # view. Never mix its tasks with facts from another publication.
    proof = {}
    policy, floors = g.policy, g.floors.copy()
    books, heads = g._snapshot(proof=proof)
    projection = g._source_projection(s, books, scope)
    if g._security_policy is not None and not projection.permits(g.defaults[scope], set()):
        return DENIED.copy()
    consulted = {}
    # Pin visibility before reading any guidance or task metadata. A
    # withdrawal during either lookup must invalidate the whole response.
    visible_books = [(level, b) for level, b in books.items()
                     if not g._access(s, scope, level) and projection.permits(level, set())]
    baseline = s.taint
    try:
        guidance = w.guidance(s, scope)
        issued_level = s.taint
    finally:
        s.taint = baseline
    if guidance["status"] != "ready":
        return guidance
    # Consider only visible partitions. Never disclose their names or an
    # inaccessible task count as part of a general startup scan.
    runnable = ("planned", "active", "awaiting_evidence")
    task_rows, open_levels = [], []
    # A task that cannot currently resume is still part of a visible name
    # collision. Check uniqueness before inspecting routes or phases.
    named_levels = [level for level, b in visible_books if (scope, task) in b.tasks]
    unique = not exact_task or len(named_levels) == 1
    for level, b in visible_books:
        open_ids = {rid for rid in b.queue if b.events[rid]["scope"] == scope
                    and projection.permits(level, {rid})}
        if open_ids:
            open_levels.append(level)
            consulted.setdefault(level, set()).update(open_ids)
        if not unique:
            continue
        for (domain, uid), t in b.tasks.items():
            if domain != scope or (exact_task and uid != task):
                continue
            if not projection.task_allowed(level, t):
                continue
            if any(g._route(books, scope, key) != [level] for key in t["requirements"]):
                continue
            if exact_task and t["phase"] not in runnable:
                continue
            current = status(b, scope, uid, day)
            phase = current["effective_phase"]
            if phase not in runnable:
                continue
            row = {"task": uid, "level": level, "goal": t["goal"], "phase": phase,
                   "missing": current["missing"]}
            ckpt = w._checkpoint_meta_unlocked(s, level, scope, uid, t["generation"])
            if ckpt is not None:
                row["checkpoint"] = ckpt
            require(rank(screen(row)) <= rank(level), "task visibility changed")
            task_rows.append(row)
            for anchor in t["requirements"]:
                consulted.setdefault(level, set()).update(projection.anchor_sources(level, anchor))
    order = {"awaiting_evidence": 0, "active": 1, "planned": 2}
    task_rows.sort(key=lambda x: (x["task"] != task, order[x["phase"]], x["task"]))
    navigation = w.config.get("navigation", {}).get(scope, {})
    try:
        found = client.nav.recall(s, scope, day, required=required, lines=1000, budget=1048576,
                                  _startup_view=(books, heads, proof),
                                  **{**navigation, "half_life": None})
        recall_level = s.taint
    finally:
        s.taint = baseline
    visible_level_set = {lvl for lvl, _ in visible_books}

    def view_current():
        return (g._current(heads) and g._live(s, scope) and g.policy == policy and g.floors == floors
                and visible_level_set == {lvl for lvl in books if not g._access(s, scope, lvl)
                                          and projection.permits(lvl, set())})

    def over_budget():
        # Even a size warning depends on which tasks and rules are visible.
        return {"status": "budget_exceeded"} if view_current() and projection.remember(consulted) else PENDING.copy()

    if g.policy != policy or g.floors != floors:
        return PENDING.copy()
    if found["status"] == "budget_exceeded":
        return over_budget()
    if found["status"] == "pending" and found.get("reason"):
        # Recall marks verify_change as delivered. A precision notice
        # has no value level or key, so locate its first dependency in
        # recall order using the pinned books, without another replay.
        if found["reason"] == "time_precision_required":
            for anchor in sorted(required):
                if g._resolve(s, books, scope, anchor, day, projection=projection)[0] == found:
                    recall_level = highest(baseline, g._route(books, scope, anchor)[-1])
                    break
            else:
                return PENDING.copy()
        if not view_current():
            return PENDING.copy()
        s.taint = recall_level
    if found["status"] != "selected":
        return found
    if exact_task and not task_rows:
        return PENDING.copy()
    required_rows = [r for r in found["items"] if r["anchor"] in required or r["status"] == "disputed"]
    optional = [r for r in found["items"] if r["anchor"] not in required and r["status"] != "disputed"]
    # A keyword miss or a capacity cut is not proof a warning is absent.
    if found["truncated"]:
        visible = {k[1] for level, b in books.items() if not g._access(s, scope, level)
                   for k in b.by_key if k[0] == scope}
        loaded = {r["anchor"] for r in found["items"]}
        if any(g._resolve(s, books, scope, key, day, projection=projection)[0]["status"] == "disputed"
               for key in visible-loaded):
            return over_budget()
    key = token_hex(20)
    result = {"status": "selected", "snapshot": key, "guidance": guidance,
              "items": required_rows, "tasks": task_rows if exact_task else [],
              "pending": bool(open_levels), "truncated": False}

    def fits(candidate):
        units, used = size(candidate)
        return units <= lines and used <= budget

    if not fits(result):
        return over_budget()

    if not exact_task:
        _fill(result, "tasks", task_rows[:3], lines, budget)
    levels = {r["anchor"]: g._route(books, scope, r["anchor"])[-1] for r in found["items"]}
    # Apply the ordinary wire budget first to measure *actual* room left
    # after warnings, tasks and required rows, including UTF-8 and newlines.
    cur_dev = s.profile.device_id or w.device_id

    def _is_cur_dev_item(row):
        parsed = parse_device_anchor(row["anchor"])
        return parsed is not None and parsed[0] == cur_dev

    if optional and navigation.get("half_life") and g._security_policy is None:
        before, truncated = len(result["items"]), result["truncated"]
        _fill(result, "items", optional, lines, budget)
        displayed = {r["anchor"] for r in result["items"][before:]}
        del result["items"][before:]
        result["truncated"] = truncated
        optional = _startup_order(optional, scope, books, levels, navigation, day, displayed)
    if optional and any(_is_cur_dev_item(r) for r in optional):
        optional = ([r for r in optional if _is_cur_dev_item(r)]
                    + [r for r in optional if not _is_cur_dev_item(r)])
    _fill(result, "items", optional, lines, budget)
    if any(_is_cur_dev_item(r) for r in result["items"]):
        with_device = {**result, "device_id": cur_dev}
        if fits(with_device):
            result = with_device
    result["truncated"] |= len(task_rows) > 3 or found["truncated"]
    if not fits(result):
        return over_budget()
    item_levels = [levels[item["anchor"]] for item in result["items"]]
    focus_level = w.config["scopes"][scope]
    if focus_level in visible_level_set and g._security_policy is None:
        try:
            peers = [th for th in w._visible_threads_unlocked(s, scope, visible_level_set)
                     if not th["is_self"]]
        except OSError:
            peers = []
        if peers:
            with_peers = {**result, "peer_threads": peers}
            if fits(with_peers):
                result = with_peers
                item_levels.extend(th["level"] for th in peers)
    # A retrieved candidate is not proof the host injected it or that it
    # was used. These bounded request observations expire with the snapshot.
    hits = WakeAudit(scope)
    observed = datetime.now(timezone.utc)
    for item in found["items"]:
        hits.append(WakeSignal(scope, item["anchor"], key, Stage.RETRIEVED, observed))
    work = _work(w, scope, result["tasks"])
    # Thread lookup and checkpoint reads can take time. Recheck the whole
    # task scan before changing focus, taint or the session's snapshot set.
    if not view_current() or not projection.remember(consulted):
        return PENDING.copy()
    if focus_level in visible_level_set and g._security_policy is None:
        try:
            if any(r["task"] == task for r in result["tasks"]):
                # Bind only a uniquely visible task in its actual partition,
                # using the same verified publication as this startup. A
                # priority-only overview may list a non-unique name: it
                # cannot choose a generation or partition for that name.
                focus_task = task if len(named_levels) == 1 else None
                level = named_levels[0] if focus_task is not None else focus_level
                w._touch_thread_unlocked(s, scope, level=level, task=focus_task,
                                         persist=False, books=books, stamp=heads)
            else:
                w._touch_thread_unlocked(s, scope, level=focus_level, persist=False)
        except OSError:
            pass
    s.taint = highest(issued_level, *open_levels, *item_levels, *(item["level"] for item in result["tasks"]))
    if len(s.snapshots) >= 64:
        s.snapshots.pop(next(iter(s.snapshots)))
    s.snapshots[key] = (scope, day, heads, deepcopy(result["tasks"]), work, hits.records)
    return result


# Host-side read-only API. There is no scope parameter on the ordinary
# transport's write operations and none of these calls issues a new session.
@dataclass
class _Mount:
    scopes: tuple
    level: str
    day: str
    heads: dict
    work: tuple
    pins: dict = field(default_factory=dict)
    stale: bool = False


def _mounted_rows(g, s, books, scopes, level, day, navigation):
    book = books[level]
    mandatory, tasks, landmarks = [], [], []
    for i, scope in enumerate(scopes):
        view = g._source_projection(s, books, scope)
        if not view.permits(level, set()):
            continue
        consulted = {r for r in book.queue if book.events[r]["scope"] == scope
                     and view.permits(level, {r})}
        pending = bool(consulted)
        for anchor in sorted({k[1] for k in book.by_key if k[0] == scope}):
            if g._route(books, scope, anchor) != [level]:
                continue  # never show a lower copy of a mixed-level fact
            result, _ = g._resolve(s, books, scope, anchor, day, projection=view)
            if result["status"] != "denied":
                consulted.update(view.anchor_sources(level, anchor))
            if result["status"] == "pending" or result.get("action_status"):
                pending = True  # a scope-level notice, never a candidate value or name
            elif result["status"] == "disputed":
                mandatory.append({"scope": scope, "kind": "disputed", "anchor": anchor})
            elif result["status"] == "ready" and not result.get("action_status"):
                row = {"scope": scope, "kind": "landmark", "anchor": anchor}
                landmarks.append((anchor not in navigation.get(scope, {}).get("pinned", []), i, anchor, row))
        if pending:
            mandatory.append({"scope": scope, "kind": "pending"})
        phases = {"awaiting_evidence": 0, "active": 1, "planned": 2}
        for (domain, uid), task in book.tasks.items():
            if domain != scope or any(g._route(books, scope, k) != [level] for k in task["requirements"]):
                continue
            if not view.task_allowed(level, task):
                continue
            for key in task["requirements"]:
                consulted.update(view.anchor_sources(level, key))
            phase = status(book, scope, uid, day)["effective_phase"]
            if phase in phases:
                row = {"scope": scope, "kind": "task", "task": uid, "phase": phase, "goal": task["goal"]}
                tasks.append((phases[phase], i, uid, row))
        require(view.remember({level: consulted}), "mounted source projection changed")
    tasks.sort()
    landmarks.sort()
    return mandatory, [t[-1] for t in tasks[:3]] + [item[-1] for item in landmarks], len(tasks) > 3


def mount_start(client, scopes, day, *, lines=8, budget=4096):
    """Build an ephemeral same-level navigation slice; never install a grant."""
    g, s, primary, w = client.gate, client.session, client.scope, client.w
    if not (effective_time(day) and type(scopes) in (tuple, list) and 1 <= len(scopes) <= 32
            and type(lines) is int and 1 <= lines <= 1000
            and type(budget) is int and 1 <= budget <= 1048576):
        return DENIED.copy()
    scopes = tuple(scopes)
    level = g.defaults.get(primary)
    try:
        with locked(w.lockfile), g.lock:
            if not g._mount_allowed(s, primary, scopes, level):
                return DENIED.copy()
            policy, floors = g.policy, g.floors.copy()
            proof = {} if any(map(protected_level, g.stores)) else None
            books, heads = g._snapshot(proof=proof)
            mandatory, optional, truncated = _mounted_rows(g, s, books, scopes, level, day,
                                                          w.config.get("navigation", {}))
            if not g._mount_allowed(s, primary, scopes, level):
                return DENIED.copy()
            if not g._current(heads):
                return PENDING.copy()
            # Size the actual wire shape without issuing a handle before verification.
            out = {"status": "selected", "snapshot": "0" * 40, "items": mandatory,
                   "truncated": truncated or bool(optional)}

            def fits():
                n, b = size(out)
                return n <= lines and b <= budget
            within_budget = fits()
            if within_budget:
                out["truncated"] = truncated
                _fill(out, "items", optional, lines, budget, mounted=True)
                within_budget = fits()
            if rank(screen(out["items"])) > rank(level) or not g._mount_allowed(s, primary, scopes, level):
                return DENIED.copy()
            work = tuple((r["scope"], r["task"], _work(w, r["scope"], [{"level": level, "task": r["task"]}])[0])
                         for r in out["items"] if within_budget and r["kind"] == "task")
            if proof is None:
                verified = g._current(heads)
            else:
                verify = getattr(g, "_revalidate_request", None)
                verified = callable(verify) and verify(heads, proof)
            if not verified or g.policy != policy or g.floors != floors:
                return PENDING.copy()
            # The archive check can outlive a member's grant. Recheck the
            # entire selection before disclosing even a budget warning.
            if not g._mount_allowed(s, primary, scopes, level):
                return DENIED.copy()
            if not within_budget:
                s.taint = highest(s.taint, level)
                return {"status": "budget_exceeded"}
            token = out["snapshot"] = token_hex(20)
            if len(s.mounts) >= 64:
                s.mounts.pop(next(iter(s.mounts)))
            s.mounts[token] = _Mount(scopes, level, day, heads, work)
            s.taint = highest(s.taint, level)
            return out
    except (Invalid, OSError):
        return PENDING.copy()


def _mount_status(client, m, day):
    g, s = client.gate, client.session
    if not m or not g._mount_allowed(s, client.scope, m.scopes, m.level):
        return DENIED.copy()
    if m.day != day or m.stale:
        return PENDING.copy()
    if not g._current(m.heads) or any(
            _work(client.w, scope, [{"level": m.level, "task": task}]) != [stamp]
            for scope, task, stamp in m.work):
        m.stale = True
        m.pins.clear()
        return PENDING.copy()
    return None


def _mount_use(client, snapshot, day, op, *, scope=None, anchor=None, pin=None):
    g, s = client.gate, client.session
    if type(snapshot) is not str or not effective_time(day):
        return DENIED.copy()
    try:
        with locked(client.w.lockfile), g.lock:
            m = s.mounts.get(snapshot)
            # No lookup or indication of existence for a scope not selected.
            if not m or (op == "read" and (not name(scope) or scope not in m.scopes or not name(anchor))):
                return DENIED.copy()
            blocked = _mount_status(client, m, day)
            if blocked:
                return blocked
            if op == "refresh":
                return {"status": "ready"}
            if op == "check":
                if type(pin) is not str or pin not in m.pins:
                    return DENIED.copy()
                scope, anchor, digest = m.pins[pin]
            books, heads = g._snapshot()
            if m.heads != heads:
                return PENDING.copy()
            if g._route(books, scope, anchor) != [m.level]:
                return DENIED.copy()
            view = g._source_projection(s, books, scope)
            answer, _ = g._resolve(s, books, scope, anchor, day, projection=view)
            blocked = _mount_status(client, m, day)
            if blocked:
                return blocked
            state = answer["status"]
            if state in ("ready", "disputed") and not view.remember({m.level: view.anchor_sources(m.level, anchor)}):
                return DENIED.copy()
            if state == "absent":
                # A miss and an unreadable routed dependency have the same
                # shape. This optional API does not serve as a key directory.
                return DENIED.copy()
            if state == "ready" and answer.get("action_status"):
                return PENDING.copy()
            if state != "ready":
                # No old value, evidence, field name or prior scope is returned.
                if state == "disputed":
                    s.taint = highest(s.taint, m.level)
                return {"status": state}
            if rank(screen(answer)) > rank(m.level):
                return DENIED.copy()
            current = sha(stable(answer))
            if op == "check":
                return {"status": "ready"} if current == digest else PENDING.copy()
            if len(m.pins) >= 64:
                m.pins.pop(next(iter(m.pins)))
            receipt = token_hex(20)
            m.pins[receipt] = (scope, anchor, current)
            s.taint = highest(s.taint, m.level)
            return {**answer, "scope": scope, "anchor": anchor, "pin": receipt}
    except (Invalid, OSError):
        return PENDING.copy()


def mount_refresh(client, snapshot, day):
    """Recheck the entire explicit selection, not only the primary scope."""
    return _mount_use(client, snapshot, day, "refresh")


def mount_read(client, snapshot, scope, anchor, day):
    """Read one exact authorized scope/anchor; an accepted value gets a scoped pin."""
    return _mount_use(client, snapshot, day, "read", scope=scope, anchor=anchor)


def mount_check(client, snapshot, pin, day):
    """Use only if this same session, grant set, day, publication and answer still match."""
    return _mount_use(client, snapshot, day, "check", pin=pin)
