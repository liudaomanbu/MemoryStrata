"""Long-lived work items, initial acceptance criteria and review matching."""
from __future__ import annotations

from .book import date_ok, exact, name, text
from .ledger import effective_time
from .wire import require

PHASES = ("exploring", "planned", "active", "awaiting_evidence", "paused", "completed", "dropped")
TERMINAL = ("completed", "dropped")
EXACT_ACCEPTANCE = "utc-second-v1"


def validate_report(data):
    exact(data, "subject batch category sampled units locator", "pages checked_pages rows")
    require(all(name(data[k]) for k in ("subject", "batch", "category"))
            and date_ok(data["sampled"]) and text(data["locator"]) and type(data["units"]) is dict
            and data["units"] and all(name(k) and text(v) for k, v in data["units"].items()),
            "incomplete source metadata")
    if {"pages", "checked_pages", "rows"} & data.keys():
        total, pages, rows = data.get("pages"), data.get("checked_pages"), data.get("rows")
        require(type(total) is int and 1 <= total <= 10000 and type(pages) is list and
                all(type(i) is int and 1 <= i <= total for i in pages)
                and len(set(pages)) == len(pages) and type(rows) is dict and rows.keys() == data["units"].keys(),
                "incomplete or inconsistent page metadata")
        for key, row in rows.items():
            exact(row, "page location label value fragment checked")
            require(type(row["page"]) is int and row["page"] in pages and row["checked"] is True
                    and all(text(row[field]) and len(row[field].splitlines()) == 1
                            for field in ("location", "label", "value", "fragment"))
                    and row["fragment"] == " ".join([row["label"], row["value"], data["units"][key]]),
                    "ambiguous or mismatched row")
        require(len({(row["page"], row["location"]) for row in rows.values()}) == len(rows),
                "more than one field at the same location")


def uses_exact_acceptance(book, scope, data):
    if (not name(scope) or type(data) is not dict or data.get("phase") != "completed"
            or not name(data.get("task"))):
        return False
    prior = book.tasks.get((scope, data["task"]))
    requirements = prior["requirements"] if prior else data.get("requirements", {})
    return type(requirements) is dict and any(
        (scope, anchor) in book._precise_slots for anchor in requirements)


def update(book, uid, scope, data, *, publish=False):
    exact(data, "task phase previous reason", "goal requirements match confirm reopen acceptance_clock")
    tid, phase = data["task"], data["phase"]
    require(name(tid) and phase in PHASES and text(data["reason"]), "invalid task")
    task = book.tasks.get((scope, tid))
    require((task["event"] if task else None) == data["previous"], "task revision changed")
    if not task:
        require(text(data.get("goal")), "new task requires an explicit goal")
        criteria = data.get("requirements", {})
        require(type(criteria) is dict and all(name(k) and (v is None or text(v))
                                               for k, v in criteria.items()), "invalid criteria")
        match = data.get("match")
        if match is not None:
            exact(match, "subject batch category start end")
            require(all(name(match[k]) for k in ("subject", "batch", "category"))
                    and date_ok(match["start"]) and date_ok(match["end"]) and match["start"] <= match["end"]
                    and criteria and all(criteria.values()), "invalid follow-up window")
        task = {"task": tid, "scope": scope, "goal": data["goal"], "requirements": criteria,
                "match": match, "generation": uid, "history": []}
    else:
        require(not data.keys() & {"goal", "requirements", "match"}, "do not replace the agreed goal")
        if task["phase"] in TERMINAL:
            require(data.get("reopen") is True and phase not in TERMINAL, "explicit reopen required")
            task["generation"] = uid
    if phase == "awaiting_evidence":
        require(task["requirements"], "name the expected evidence")
    modern_clock = "acceptance_clock" in data
    if modern_clock or (publish and uses_exact_acceptance(book, scope, data)):
        require(data.get("acceptance_clock") == EXACT_ACCEPTANCE and uses_exact_acceptance(book, scope, data),
                "invalid task acceptance clock")
    if phase == "completed":
        require(data.get("confirm") is True, "a milestone does not complete the task")
        at = book.events[uid]["at"]
        # Older events keep their original date-only replay. New precise
        # acceptances are pinned to the actual publication second, not to a
        # date supplied by the tool caller. Date-only dependencies stay coarse.
        require(not missing(book, task, at[:10], for_use=publish or modern_clock,
                            observed_at=at[:19]+"Z" if modern_clock else None),
                "acceptance criteria not met")
    task.update(event=uid, phase=phase, reason=data["reason"])
    task["history"].append(uid)
    book.tasks[scope, tid] = task


def _matches(rec, match):
    return (rec and match and all(rec.get(k) == match[k] for k in ("subject", "batch", "category"))
            and match["start"] <= rec["sampled"] <= match["end"])


def missing(book, task, day, *, for_use=False, observed_at=None):
    todo = []
    scope = task["scope"]
    for key, wanted in task["requirements"].items():
        at = observed_at if observed_at is not None and (scope, key) in book._precise_slots else day
        result = book.query(scope, key, at)
        if result["status"] != "ready":
            todo.append(key)
            continue
        if for_use and book.requires_verification(scope, key, at,
                                                 book.effective((scope, key, result["from"]))):
            todo.append(key)
            continue
        if task["match"] is None:
            if wanted is not None and result["value"] != wanted:
                todo.append(key)
            continue
        verified = False
        for sid in result["sources"]:
            raw = book.raw[sid]
            rec = raw.get("report")
            if not _matches(rec, task["match"]) or rec["units"].get(key) != wanted:
                continue
            if "attachment" in raw and "rows" not in rec:
                continue
            if "rows" in rec:
                row = rec["rows"].get(key)
                if (not row or len(rec["checked_pages"]) != rec["pages"] or
                        row["value"] != result["value"] or rec["sampled"] != result["from"]):
                    continue
            # Ambiguity never closes two waiting tasks from one report.
            candidates = [t for t in book.tasks.values() if t["scope"] == scope
                          and t["phase"] in ("awaiting_evidence", "completed")
                          and key in t["requirements"] and _matches(rec, t["match"])]
            if not any(t["task"] != task["task"] for t in candidates):
                verified = True
                break
        if not verified:
            todo.append(key)
    return sorted(todo)


def status(book, scope, task_id, day):
    require(effective_time(day) and (scope, task_id) in book.tasks, "unknown task")
    task = book.tasks[scope, task_id]
    todo = missing(book, task, day, for_use=True)
    phase = task["phase"]
    if phase == "completed" and todo:
        phase = "awaiting_evidence"
    return {**task, "effective_phase": phase, "missing": todo,
            "can_confirm": phase not in TERMINAL and not todo}


def _round_view(workspace, parent, task):
    # loops imports the task replay functions. Keep this owner-side adapter
    # out of the import path of legacy journals and ordinary session clients.
    from .loops import LoopRef
    from .wire import ORDER, digest

    require(type(parent) is LoopRef and name(task) and task != parent.task
            and workspace.scope_active(parent.scope) and parent.level in workspace.paths
            and ORDER.index(parent.level) >= ORDER.index(workspace.config["scopes"][parent.scope]),
            "round and loop require distinct tasks in one authorized owner partition")
    book = workspace.broker.stores[parent.level].read()
    loop = book.tasks.get((parent.scope, parent.task))
    require(loop is not None and workspace.scope_active(parent.scope), "loop unavailable")
    # The public event ID identifies the original, not a grant, side table or
    # newly parsed payload. Same-named tasks reopened in a later generation
    # cannot receive conclusions from an earlier generation.
    identity = ["work-round-v1", parent.scope, parent.level, parent.task, loop["generation"], task]
    opening = "round-" + digest(identity)[:56]
    return book.version, loop, book.tasks.get((parent.scope, task)), opening


def prepare_round_start(workspace, parent, task, *, goal, requirements=None):
    """Owner-only preview. Create a new work task under one exact loop generation."""
    from .loops import LoopRef, prepare_transition

    version, loop, current, opening = _round_view(workspace, parent, task)
    require(current is None and loop["phase"] not in TERMINAL, "new round requires an open parent and a fresh task")
    return prepare_transition(LoopRef(parent.scope, parent.level, task), version=version,
                              event=opening, phase="active", goal=goal, requirements=requirements,
                              reason=f"施工轮次关联长期事务 {parent.task}，事务代次 {loop['generation']}。")


def prepare_round_finish(workspace, parent, task, *, event, phase, reason, confirm=False, conclusion=None):
    """Preview an ordinary owner batch: close the round, optionally record a milestone.

    The conclusion must be supplied explicitly by the owner. No checkpoint is
    read or promoted. Existing owner submission handles evidence, retries,
    the version fence, atomic publication and cleanup of the round only.
    """
    from .loops import LoopRef, OwnerProjection, prepare_transition
    from .wire import digest

    version, loop, current, opening = _round_view(workspace, parent, task)
    require(current is not None and current["generation"] == opening and phase in TERMINAL,
            "unlinked round, changed generation or nonterminal result")
    ref = LoopRef(parent.scope, parent.level, task)
    plan = prepare_transition(ref, version=version, event=event, phase=phase, reason=reason,
                              confirm=confirm, current=OwnerProjection(ref, current))
    if conclusion is not None:
        require(text(conclusion) and loop["phase"] not in TERMINAL,
                "explicit milestone and nonterminal parent required")
        uid = "stage-" + digest(["round-stage-v1", opening, event])[:56]
        require(uid != event, "milestone and round must have distinct event IDs")
        # Same-phase task receipts are already supported by the ledger and
        # loops.phase_intervals. Do not transition, reopen, confirm or attach evidence.
        plan["request"]["events"].append({"id": uid, "op": "task", "data": {
            "task": parent.task, "previous": loop["event"], "phase": loop["phase"],
            "reason": f"施工轮次 {task}（结案回执 {event}）阶段结论：{conclusion}"}})
    return plan
