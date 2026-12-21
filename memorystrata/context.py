"""Bounded, ephemeral startup slices and cheap revalidation."""
from __future__ import annotations

from copy import deepcopy
from secrets import token_hex

from .book import name, names
from .ledger import effective_time
from .journal import stable
from .security import DENIED, PENDING, highest, protected as protected_level, rank, screen
from .tasks import status
from .wire import require, sha


_DEFAULT_TASK_MODE = object()


def _extra_lines(obj):
    if type(obj) is str:
        return max(0, len((obj+"x").splitlines())-1)
    if type(obj) is list:
        return sum(_extra_lines(x) for x in obj)
    if type(obj) is dict:
        return sum(_extra_lines(x) for x in obj.values())
    return 0


def size(result):
    g = result["guidance"]
    units = (len(g["skills"])+len(g["rules"])+len(result["items"])+len(result["tasks"])
             +1+int(result["pending"])+_extra_lines(result))
    result.update(lines=units, bytes=0)
    while result["bytes"] != (size := len(stable(result))):
        result["bytes"] = size
    return units, size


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
    stored_scope, valid_at, heads, shown, last = s.snapshots[snapshot]
    if scope != stored_scope or day != valid_at or not g._current(heads):
        return PENDING.copy()
    if last != _work(client.w, scope, shown):
        return PENDING.copy()
    return {"status": "ready"} if g._live(s, scope) else DENIED.copy()


def startup(client, day, *, required=(), lines=8, budget=4096, task=None, task_mode=_DEFAULT_TASK_MODE):
    exact_task = task_mode is not _DEFAULT_TASK_MODE
    require(effective_time(day) and type(required) in (list, tuple) and names(list(required)) and
            type(lines) is int and 1 <= lines <= 1000 and type(budget) is int and 1 <= budget <= 1048576
            and (task is None or name(task)), "invalid startup budget")
    require(not exact_task or (task_mode == "exact" and name(task)), "invalid startup task selection")
    s, scope, g, w = client.session, client.scope, client.gate, client.w
    # Protected workspaces do not keep verified books across requests. Hold
    # this fully verified view only until this startup response is assembled.
    proof = {} if any(map(protected_level, g.stores)) else None
    books, heads = g._snapshot(proof=proof)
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
    visible_books = [(level, b) for level, b in books.items() if not g._access(s, scope, level)]
    # A task that cannot currently resume is still part of a visible name
    # collision. Check uniqueness before inspecting routes or phases.
    unique = not exact_task or sum((scope, task) in b.tasks for _, b in visible_books) == 1
    for level, b in visible_books:
        if any(b.events[rid]["scope"] == scope for rid in b.queue):
            open_levels.append(level)
        if not unique:
            continue
        for (domain, uid), t in b.tasks.items():
            if domain != scope or (exact_task and uid != task):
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
            require(rank(screen(row)) <= rank(level), "task visibility changed")
            task_rows.append(row)
    order = {"awaiting_evidence": 0, "active": 1, "planned": 2}
    task_rows.sort(key=lambda x: (x["task"] != task, order[x["phase"]], x["task"]))
    try:
        found = client.nav.recall(s, scope, day, required=required, lines=1000, budget=1048576,
                                  _startup_view=(books, heads, proof) if proof is not None else None,
                                  **w.config.get("navigation", {}).get(scope, {}))
    finally:
        s.taint = baseline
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
        if any(g._resolve(s, books, scope, key, day)[0]["status"] == "disputed" for key in visible-loaded):
            return {"status": "budget_exceeded"}
    key = token_hex(20)
    result = {"status": "selected", "snapshot": key, "guidance": guidance,
              "items": required_rows, "tasks": task_rows if exact_task else [],
              "pending": bool(open_levels), "truncated": False}

    def fits():
        units, used = size(result)
        return units <= lines and used <= budget

    if not fits():
        return {"status": "budget_exceeded"}
    for field, rows in (("tasks", [] if exact_task else task_rows[:3]), ("items", optional)):
        for entry in rows:
            result[field].append(entry)
            if not fits():
                result[field].pop()
                result["truncated"] = True
    result["truncated"] |= len(task_rows) > 3 or found["truncated"]
    if not fits():
        return {"status": "budget_exceeded"}
    if not g._current(heads) or not g._live(s, scope):
        return PENDING.copy()
    item_levels = [g._route(books, scope, item["anchor"])[-1] for item in result["items"]]
    s.taint = highest(issued_level, *open_levels, *item_levels, *(item["level"] for item in result["tasks"]))
    if len(s.snapshots) >= 64:
        s.snapshots.pop(next(iter(s.snapshots)))
    s.snapshots[key] = (scope, day, heads, deepcopy(result["tasks"]), _work(w, scope, result["tasks"]))
    return result
