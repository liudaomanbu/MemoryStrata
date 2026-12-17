"""Long-lived work items, initial acceptance criteria and review matching."""
from __future__ import annotations

from .book import date_ok, exact, name, text
from .wire import require

PHASES = ("exploring", "planned", "active", "awaiting_evidence", "paused", "completed", "dropped")
TERMINAL = ("completed", "dropped")


def validate_report(data):
    exact(data, "subject batch category sampled units locator")
    require(all(name(data[k]) for k in ("subject", "batch", "category"))
            and date_ok(data["sampled"]) and text(data["locator"]) and type(data["units"]) is dict
            and data["units"] and all(name(k) and text(v) for k, v in data["units"].items()),
            "incomplete source metadata")


def update(book, uid, scope, data):
    exact(data, "task phase previous reason", "goal requirements match confirm reopen")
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
    if phase == "completed":
        require(data.get("confirm") is True, "a milestone does not complete the task")
        require(not missing(book, task, book.events[uid]["at"][:10]), "acceptance criteria not met")
    task.update(event=uid, phase=phase, reason=data["reason"])
    task["history"].append(uid)
    book.tasks[scope, tid] = task


def _matches(rec, match):
    return (rec and match and all(rec.get(k) == match[k] for k in ("subject", "batch", "category"))
            and match["start"] <= rec["sampled"] <= match["end"])


def missing(book, task, day):
    todo = []
    scope = task["scope"]
    for key, wanted in task["requirements"].items():
        result = book.query(scope, key, day)
        if result["status"] != "ready":
            todo.append(key)
            continue
        if task["match"] is None:
            if wanted is not None and result["value"] != wanted:
                todo.append(key)
            continue
        verified = False
        for sid in result["sources"]:
            rec = book.raw[sid].get("report")
            if not _matches(rec, task["match"]) or rec["units"].get(key) != wanted:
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
    require(date_ok(day) and (scope, task_id) in book.tasks, "unknown task")
    task = book.tasks[scope, task_id]
    todo = missing(book, task, day)
    phase = task["phase"]
    if phase == "completed" and todo:
        phase = "awaiting_evidence"
    return {**task, "effective_phase": phase, "missing": todo,
            "can_confirm": phase not in TERMINAL and not todo}
