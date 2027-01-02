"""Owner-only, two-step calibration and explicit measurement-channel binding."""
from copy import deepcopy

from .book import exact, name
from .calibration import Calibration
from .journal import read_snapshot, stable, validate_lineage
from .git_bridge import pinned_snapshot, still_published
from .operator import _stamp
from .security import rank, screen
from .wire import require, sha
from .workspace import default_config, locked


def _ordinary(workspace, scope):
    require(workspace.scope_active(scope) and not workspace.security_enabled
            and workspace.config["levels"] == ["private"]
            and workspace.config["scopes"] == {scope: "private"},
            "controlled calibration route unavailable or complex scope")
    store = workspace.broker.stores["private"]
    oid, snapshot = pinned_snapshot(store.path)
    book = read_snapshot(snapshot)[2]
    require(book.owner_sources_visible(book.owner_scope_sources(scope)),
            "calibration source is no longer available")
    return book, oid


def _ticket(workspace, scope, version, plan, report):
    return sha(stable({"workspace": workspace.identity, "scope": scope, "version": version,
                       "policy": workspace.policy, "plan": plan, "report": report}))


def _assess(book, scope, plan):
    exact(plan, "action anchor previous batch samples config")
    anchor, batch = plan["anchor"], plan["batch"]
    require(name(anchor) and name(batch) and type(plan["samples"]) is list and plan["samples"],
            "closed measurement plan required")
    cfg = plan["config"]
    model = Calibration(cfg, plan["samples"])
    require(len(model.audits) == len(plan["samples"]), "duplicate measurement in plan")
    audit_ids, new = [], []
    for r in plan["samples"]:
        uid = "a-"+sha(stable([scope, anchor, r["event"]]))[:52]
        audit_ids.append(uid)
        entry = _stamp(book, scope, uid, "audit", {"anchor": anchor, "sample": r})
        if uid not in book.events:
            new.append(entry)
    batch_data = {"anchor": anchor, "previous": plan["previous"], "audits": audit_ids, "config": cfg}
    event = _stamp(book, scope, batch, "parameters", batch_data)
    if batch in book.events:
        return {"status": "already_recorded", "batch": batch}, []
    check = model.report()
    random = check["test"]["random"]
    if model.threshold is not None:
        require(random["n"] > random["unknown"],
                "independent scored random holdout required before enablement")
    preview = deepcopy(book)
    for e in [*new, event]:
        validate_lineage(preview, e)
        preview.accept(e)
    changes = []
    for key in sorted(k for k in book.cards if k[:2] == (scope, anchor)):
        old, current = book.effective(key), preview.effective(key)
        before, after = old["status"], current["status"]
        changes.append({"day": key[2], "prior": before, "next": after,
                        "value_changed": old.get("value") != current.get("value"),
                        "human_review": current.get("review"), "causes": current["causes"]})
    response = {"action": "publish", "batch": batch, "anchor": anchor, "new_samples": len(new),
                "scope": scope, "threshold": model.threshold, "basis": cfg["basis"],
                "tests": check, "recalculated": changes, "prior_batch": plan["previous"]}
    return response, [*new, event]


def _binding(w, scope, b, plan):
    exact(plan, "action anchor profile model source", "reader")
    key, profile = (scope, plan["anchor"]), plan["profile"]
    require(name(key[1]) and name(profile) and profile not in ("local", "digest")
            and name(plan["model"]) and plan["model"] != "unspecified" and name(plan["source"])
            and key in b.models, "new profile and measured model required")
    model = b.models[key]
    source = model.groups.get(plan["source"], {})
    if model.mode == "joint":
        require(source.get("axis") == "joint" and "reader" not in plan, "joint pairing required")
        version = source["version"]
    else:
        require(source.get("axis") == "source" and name(plan.get("reader")), "source plus reader required")
        reader = model.groups.get(plan["reader"], {})
        require(reader.get("axis") == "reader" and reader["grade"] == source["grade"],
                "incompatible extraction group")
        version = reader["version"]
    require(plan["model"] == version, "bind the measured reader version, not a newer model")
    config = deepcopy(w.config)
    entry = default_config(scope)["profiles"]["local"]
    entry.update(actor=profile, model=version, source=plan["source"], reader=plan.get("reader"), edition=version)
    if profile in config["profiles"]:
        require(config["profiles"][profile] == entry, "do not reuse a profile for a different channel")
        return {"status": "already_bound", "profile": profile}, None
    require(all(p["actor"] != profile for p in config["profiles"].values()), "actor already in use")
    config["profiles"][profile] = entry
    return {"action": "bind", "profile": profile, "scope": scope, "model": version,
            "source": plan["source"], "reader": plan.get("reader"),
            "grade": source["grade"], "invalidate_sessions": True}, config


def calibrate(workspace, scope, plan, *, approve=None):
    # One currently published ordinary source snapshot. The controlled
    # calibration/owner-route is not implemented; a legacy ticket is not a
    # native owner receipt and cannot enable it.
    with locked(workspace.lockfile):
        b, oid = _ordinary(workspace, scope)
        require(type(plan) is dict and plan.get("action") in ("publish", "bind")
                and rank(screen(plan)) <= rank("private"), "invalid measurement action")
        if plan["action"] == "publish":
            report, payload = _assess(b, scope, plan)
        else:
            report, payload = _binding(workspace, scope, b, plan)
        require(workspace.scope_active(scope)
                and still_published(workspace.broker.stores["private"].path, oid),
                "calibration source publication changed")
        if not payload:
            return report
        ticket = _ticket(workspace, scope, b.version, plan, report)
        if approve is None:
            return {"status": "preview", **report, "version": b.version, "approve": ticket}
        require(ticket == approve, "recheck the plan, ledger and policy before confirming")
    # Existing version/current-policy fences apply inside the only owner
    # write/configuration lock; no nested lock or alternate writer.
    if plan["action"] == "publish":
        workspace.owner("private", payload, expected=b.version)
        return {"status": "published", "batch": plan["batch"], "measurements_added": len(payload)-1}
    workspace.change(cfg=payload, expected_heads={"private": b.version})
    return {"status": "bound", "profile": plan["profile"], "reconnect": True}
