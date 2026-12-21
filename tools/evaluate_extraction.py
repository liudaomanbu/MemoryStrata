"""Owner-only offline trial: compare original proposals to independent labels."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

CHANNELS = ("random", "targeted", "correction")
COUNTS = ("sampled verified_receipts not_received not_judged received_but_pending settled "
          "positive_receipts negative_receipts settled_empty_positives settled_empty_negatives negative_with_proposals "
          "expected_slots proposed_claims formal_proposed_claims partial_proposed_claims matching_slots "
          "missing_slots extra_claims wrong_value missing_qualifier complete_slots "
          "received_positives_without_proposals unattributed_receipts").split()


def evaluate(workspace, scope, plan, *, model_run=None):
    from memorystrata.book import exact, name, text
    from memorystrata.extraction_evidence import model_proposals, proposals_by_original, review_projections
    from memorystrata.ledger import cites_effective, effective_time, exact_effective
    from memorystrata.wire import require
    from memorystrata.workspace import locked

    require(workspace.config["levels"] == ["private"] and workspace.config["scopes"] == {scope: "private"}
            and workspace.active(), "use one active, ordinary isolated trial scope")
    exact(plan, "format cases", "snapshot")
    cases = plan["cases"]
    require(plan["format"] == "extraction-audit-v1" and type(cases) is list and 0 < len(cases) <= 1000,
            "invalid audit plan")
    groups = {ch: dict.fromkeys(COUNTS, 0) for ch in CHANNELS}
    receipts, digests, traces = set(), set(), set()
    with locked(workspace.lockfile):
        books, stamp = workspace.broker._snapshot()
        require("snapshot" not in plan or plan["snapshot"] == stamp["private"],
                "audit population changed since selection")
        b = books["private"]
        projections = review_projections(b)
        if model_run is None:
            formal, staged = proposals_by_original(b, projections)
            attributable = None
        else:
            require(plan.get("snapshot") == stamp["private"], "model scoring requires frozen labels")
            formal, staged, attributable = model_proposals(workspace, scope, b, stamp, model_run)
        for case in cases:
            exact(case, "receipt sha256 channel expect")
            rid, digest, channel, expected = (case[k] for k in ("receipt", "sha256", "channel", "expect"))
            require(name(rid) and rid not in receipts and type(digest) is str and len(digest) == 64
                    and digest not in digests and all(ch in "0123456789abcdef" for ch in digest)
                    and channel in CHANNELS,
                    "invalid or duplicate sample")
            # Known operator-only intake is not an extraction sample, even when a
            # frozen model run has no assessment for it. Absent ordinary IDs retain
            # the existing not-received / unattributed semantics.
            require(not b.owner_only_source(rid), "ordinary extraction samples required")
            receipts.add(rid)
            digests.add(digest)
            totals = groups[channel]
            totals["sampled"] += 1
            slots = {}
            if expected is not None:
                require(type(expected) is list and len(expected) <= 32, "invalid expected slots")
                for ref in expected:
                    exact(ref, "anchor when kind direction values qualifiers", "until")
                    k = slot(ref)
                    require(name(k[0]) and (effective_time(k[1]) or k[1] == "unknown")
                            and k[2] in ("state", "stop", "event", "pattern") and k[3] in ("for", "against")
                            and (k[4] is None or (effective_time(k[4]) and effective_time(k[1])
                                                  and exact_effective(k[1]) == exact_effective(k[4])
                                                  and k[1] < k[4] and k[2] not in ("event", "stop")))
                            and k not in slots, "invalid or ambiguous reference slot")
                    vs, qs = ref["values"], ref["qualifiers"]
                    require(type(vs) is list and 1 <= len(vs) <= 16 and
                            ([None] == vs if k[2] == "stop" else all(text(v) for v in vs))
                            and len(set(vs)) == len(vs) and type(qs) is list and len(qs) <= 16
                            and all(text(q) for q in qs) and len(set(qs)) == len(qs)
                            and all(all(q in (v or "") for q in qs) for v in vs),
                            "invalid accepted values or required passages")
                    slots[k] = ref
            else:
                totals["not_judged"] += 1
            if attributable is not None and rid not in attributable:
                totals["unattributed_receipts"] += 1
                continue
            if expected is not None:
                totals["positive_receipts" if expected else "negative_receipts"] += 1
                totals["expected_slots"] += len(slots)
            if rid not in b.raw:
                totals["not_received"] += 1
                totals["missing_slots"] += len(slots)
                continue
            require(rid not in projections, "audit the original extraction receipt, not a field-review copy")
            raw = b.raw[rid]
            require(b.events[rid]["scope"] == scope and not raw.get("authority") and not raw.get("attachment")
                    and sha256(raw["text"].encode("utf-8")).hexdigest() == digest,
                    "original does not match the ordinary text reference")
            trace = raw.get("trace",rid)
            require(trace not in traces, "select one representative from a known source chain")
            traces.add(trace)
            require(all(q in raw["text"] for ref in slots.values() for q in ref["qualifiers"]),
                    "reference passage is not in the original")
            require(all(cites_effective(when, raw["text"]) for ref in slots.values()
                        for when in (ref["when"], ref.get("until")) if exact_effective(when)),
                    "exact reference time is not stated in the original")
            totals["verified_receipts"] += 1
            pending = rid in b.queue
            totals["received_but_pending" if pending else "settled"] += 1
            if expected is None:
                continue
            rows = formal[rid] + staged[rid]
            totals["proposed_claims"] += len(rows)
            totals["formal_proposed_claims"] += len(formal[rid])
            totals["partial_proposed_claims"] += len(staged[rid])
            totals["received_positives_without_proposals"] += int(bool(slots) and not rows)
            if not slots:
                if rows:
                    totals["negative_with_proposals"] += 1
                elif not pending:
                    totals["settled_empty_negatives"] += 1
            elif not pending and not rows:
                totals["settled_empty_positives"] += 1
            seen = defaultdict(list)
            for row in rows:
                seen[slot(row)].append(row)
            for k, ref in slots.items():
                choices = seen.pop(k, [])
                if not choices:
                    totals["missing_slots"] += 1
                    continue
                totals["matching_slots"] += 1
                def outcome(row):
                    val = row.get("value")
                    ok = val in ref["values"]
                    quals = all(q in (val or "") and q in row["fragment"] for q in ref["qualifiers"])
                    return (ok and quals, ok, quals)
                complete, val, qualified = max(map(outcome, choices))
                totals["complete_slots"] += int(complete)
                totals["wrong_value"] += int(not val)
                totals["missing_qualifier"] += int(not qualified)
                totals["extra_claims"] += len(choices)-1
            totals["extra_claims"] += sum(map(len,seen.values()))
        require(workspace.broker._current(stamp) and workspace.active(), "workspace changed during audit")
    return {"format": "extraction-audit-v1",
            "assessment_scope": "frozen_local_model" if model_run is not None else "workflow_not_model",
            "groups": {k:v for k,v in groups.items() if v["sampled"]}}


def bind_selection(worksheet, selection):
    """Reattach channels only after independent labeling; never infer from order."""
    from memorystrata.book import exact, name
    from memorystrata.wire import require
    exact(worksheet,"format snapshot cases")
    require(type(selection) is dict and selection.get("format")=="selection-receipt-v1"
            and worksheet["format"]=="blind-extraction-v1" and worksheet["snapshot"]==selection.get("snapshot"),
            "worksheet and private selection must match")
    chosen=selection.get("selected")
    require(type(chosen) is list and type(worksheet["cases"]) is list
            and 0<len(chosen)==len(worksheet["cases"])<=1000,"incomplete selection")
    channels={}
    for row in chosen:
        rid=row["receipt"]
        require(name(rid) and rid not in channels and row["channel"] in ("random","targeted"),
                "invalid selection row")
        channels[rid]=(row["sha256"],row["channel"])
    cases=[]
    for row in worksheet["cases"]:
        exact(row,"receipt sha256 expect")
        rid=row["receipt"]
        require(name(rid) and rid in channels,"unexpected or repeated worksheet row")
        digest,channel=channels.pop(rid)
        require(row["sha256"]==digest,"worksheet source changed")
        cases.append({**row,"channel":channel})
    return {"format":"extraction-audit-v1","snapshot":worksheet["snapshot"],"cases":cases}


def slot(row):
    return (row["anchor"], row["when"], row["kind"], row["direction"], row.get("until"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--program", type=Path, help="trusted installed memorystrata.pyz")
    p.add_argument("--home", type=Path, required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--labels", type=Path, required=True, help="local independent JSON labels, never published")
    p.add_argument("--selection", type=Path, help="private selection receipt for a channel-blind worksheet")
    p.add_argument("--model-run", type=Path, help="private proof from the frozen local-model-only audit pass")
    args = p.parse_args()
    try:
        package = args.program.resolve(strict=True) if args.program else Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(package))
        from memorystrata.intake import _selected
        from memorystrata.journal import parse
        from memorystrata.workspace import Workspace
        w = Workspace(args.home)
        reference = parse(_selected(args.labels,w,4*1024*1024))
        if args.selection:
            reference=bind_selection(reference,parse(_selected(args.selection,w,4*1024*1024)))
        proof=parse(_selected(args.model_run,w,1024*1024)) if args.model_run else None
        print(json.dumps(evaluate(w,args.scope,reference,model_run=proof),indent=2,sort_keys=True))
    except (ImportError, OSError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
        # User data, paths, excerpts and IDs are not diagnostics.
        p.exit(1,"Audit refused: check the installation, active isolated scope, sample IDs, hashes and label schema.\n")


if __name__ == "__main__":
    main()
