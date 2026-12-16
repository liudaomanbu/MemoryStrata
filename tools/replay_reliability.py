"""Replay two synthetic reliability estimates; no I/O or production integration."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from itertools import groupby
import json
import sys

PHASES = ("seed", "tune", "holdout")
SAMPLING = ("random", "targeted", "correction")
STAGES = ("source", "extraction")
TRUTH = ("yes", "no")
REPORTS = (*TRUTH, "unmentioned")
STRENGTHS = (2, 8)  # Comparison values used only by this fixed synthetic fixture.


@dataclass(frozen=True)
class Audit:
    delivery: str
    event: str
    phase: str
    known: int  # Clock slot when this independent result became available.
    sampling: str
    target: str
    acquisition: str
    source_id: str
    task: str
    material: str
    model: str
    pipeline: str
    directness: str
    span: str
    truth: str | None
    original: str | None
    readout: str | None
    checked_original: bool


def fixture():
    def row(event, phase, known, truth, original, readout, **changes):
        fields = dict(
            delivery=event, event=event, phase=phase, known=known, sampling="random",
            target="lamp-on", acquisition="panel-log", source_id="panel-a",
            task="read-switch-state", material="typed", model="reader-v1",
            pipeline="parser-v1", directness="direct", span="none",
            truth=truth, original=original, readout=readout, checked_original=True,
        )
        return Audit(**(fields | changes))

    copied = row("faithful-source-error", "seed", 11, "no", "yes", "yes")
    return [
        row("seed-match", "seed", 10, "yes", "yes", "yes"),
        copied,
        row("extraction-error", "seed", 12, "no", "no", "yes"),
        row("seed-silent", "seed", 13, "yes", "unmentioned", "unmentioned",
            directness="indirect", span="multiple"),
        replace(copied, delivery="same-audit-copy"),
        row("early-reading-error", "tune", 20, "yes", "yes", "no"),
        row("persistent-source-error-a", "tune", 21, "no", "yes", "yes"),
        row("persistent-source-error-b", "tune", 22, "yes", "no", "no",
            directness="indirect", span="one"),
        row("source-truth-unknown", "tune", 22, None, "no", "yes"),
        row("new-model-tune", "tune", 23, "yes", "yes", "no", model="reader-v2"),
        row("targeted-error", "tune", 21, "no", "yes", "no", sampling="targeted"),
        row("held-a", "holdout", 30, "no", "yes", "yes"),
        row("held-b", "holdout", 31, "yes", "yes", "no"),
        row("held-c", "holdout", 32, None, "unmentioned", "unmentioned"),
        row("held-unchecked", "holdout", 33, "yes", "no", "no", checked_original=False),
        row("held-new-model", "holdout", 34, "yes", "yes", "yes", model="reader-v2"),
        row("held-new-parser", "holdout", 35, "no", "no", "no", pipeline="parser-v2"),
        row("held-not-mentioned", "holdout", 36, "no", "unmentioned", "unmentioned",
            directness="indirect", span="one"),
        row("held-new-source-group", "holdout", 37, "no", "yes", None,
            acquisition="handwritten-note", source_id="note-b",
            directness="indirect", span="multiple"),
        row("held-correction", "holdout", 38, "yes", "no", "yes", sampling="correction"),
    ]


def deduplicate(input_audits):
    by_delivery = {}
    by_event = {}
    for a in input_audits:
        identities = (a.delivery, a.event, a.target, a.acquisition, a.source_id,
                      a.task, a.material, a.model, a.pipeline)
        if (not all(type(s) is str and s for s in identities)
                or type(a.known) is not int or a.known < 1
                or a.phase not in PHASES or a.sampling not in SAMPLING
                or a.directness not in ("direct", "indirect")
                or a.span not in ("none", "one", "multiple")
                or a.truth not in (None, *TRUTH)
                or a.original not in (None, *REPORTS) or a.readout not in (None, *REPORTS)
                or type(a.checked_original) is not bool
                or (a.checked_original and a.original is None)):
            raise ValueError("invalid synthetic audit")
        if a.delivery in by_delivery and by_delivery[a.delivery] != a:
            raise ValueError("delivery identity reused with changed audit")
        by_delivery[a.delivery] = a
        prior = by_event.get(a.event)
        if prior is not None and prior.phase != a.phase:
            raise ValueError("event group crosses a split")
        if prior is not None and replace(prior, delivery=a.delivery) != a:
            raise ValueError("event group has conflicting audits")
        # Delivery IDs are transport identifiers, never independent evidence.
        if prior is None or a.delivery < prior.delivery:
            by_event[a.event] = a
    ordered = sorted(by_event.values(), key=lambda a: (a.known, a.event))
    last_phase = 0
    for _, events in groupby(ordered, key=lambda a: a.known):
        phases = {PHASES.index(a.phase) for a in events}
        phase = min(phases)
        if len(phases) > 1 or phase < last_phase:
            raise ValueError("phases must be disjoint and chronological")
        last_phase = phase
    return ordered


def group(a, stage):
    if stage == "source":
        return a.target, a.acquisition
    return a.task, a.material, a.model, a.pipeline


def verdict(a, stage):
    if not a.checked_original:
        return None
    if stage == "source":
        # Silence may fill a separate confusion cell but is not a binary
        # source assertion, correct or wrong.
        return a.truth == a.original if a.truth is not None and a.original in TRUTH else None
    # "Read that the field is unmentioned" can itself be a verifiably faithful read.
    return a.original == a.readout if a.readout is not None else None


def audit_counts(events):
    def counts(items):
        n = Counter(items)
        return {"audits": n.total(), "correct": n[True], "incorrect": n[False], "unknown": n[None]}

    return {
        phase: {
            kind: {stage: counts(verdict(a, stage) for a in events if a.phase == phase and a.sampling == kind)
                   for stage in STAGES}
            for kind in SAMPLING
        }
        for phase in PHASES
    }


def source_matrices(events):
    keys = sorted({(a.phase, group(a, "source")) for a in events if a.sampling == "random"})
    result = []
    for phase, key in keys:
        observed = Counter((a.truth, a.original) for a in events
                           if a.phase == phase and a.sampling == "random" and group(a, "source") == key
                           and a.checked_original and a.truth is not None)
        result.append({"phase": phase, "group": key,
                       "truth_then_report": {t: {r: observed[t, r] for r in REPORTS} for t in TRUTH}})
    return result


def seed_counts(events, stage):
    by_group = defaultdict(Counter)
    for a in events:
        if a.phase == "seed" and a.sampling == "random":
            by_group[group(a, stage)][verdict(a, stage)] += 1
    return by_group


def predicted_outcomes(events, stage, strength):
    seed = seed_counts(events, stage)
    feedback = defaultdict(Counter)
    output = {phase: [] for phase in PHASES[1:]}
    for _, at_slot in groupby(events, key=lambda a: a.known):
        later = [a for a in at_slot if a.phase != "seed" and a.sampling == "random"]
        for a in later:
            key = group(a, stage)
            stats = seed.get(key, {})
            ok = stats.get(True, 0)
            bad = stats.get(False, 0)
            learned = feedback[key]
            n = learned[True] + learned[False]
            # No fallback to a default probability or other groups. A
            # two-sided earlier sample keeps this toy beta prior proper.
            p = ((Fraction(strength * ok, ok + bad) + learned[True]) / (strength + n)
                 if ok and bad else None)
            output[a.phase].append({"event": a.event, "known": a.known, "group": key,
                                    "estimate": p, "observed": verdict(a, stage), "prior_updates": n})
        # Tied verification times cannot feed each other. Holdout never trains,
        # and an unsupported seed is not replaced by tuning or unrelated data.
        for a in later:
            key = group(a, stage)
            stats = seed.get(key, {})
            observed = verdict(a, stage)
            if a.phase == "tune" and stats.get(True) and stats.get(False) and observed is not None:
                feedback[key][observed] += 1
    return output


def summarize(points):
    scores = [(point["estimate"] - int(point["observed"])) ** 2 for point in points
              if point["estimate"] is not None and point["observed"] is not None]
    return {"events": len(points),
            "unknown_estimate": sum(point["estimate"] is None for point in points),
            "unknown_outcome": sum(point["observed"] is None for point in points),
            "scored": len(scores),
            "brier": round(float(sum(scores) / len(scores)), 9) if scores else None}


def reports(events, strength):
    result = {}
    for stage in STAGES:
        result[stage] = {}
        for phase, points in predicted_outcomes(events, stage, strength).items():
            groups = sorted({point["group"] for point in points})
            result[stage][phase] = {
                "summary": summarize(points),
                "groups": [{"group": key, **summarize([p for p in points if p["group"] == key])}
                           for key in groups],
                "predictions": [p | {"estimate": round(float(p["estimate"]), 9)
                                     if p["estimate"] is not None else None}
                                for p in points],
            }
    return result


def replay(input_audits):
    audits = list(input_audits)
    events = deduplicate(audits)
    strata = Counter((a.phase, a.sampling, a.directness, a.span) for a in events)
    return {
        "scope": "synthetic-only",
        "events": len(events),
        "received_deliveries": len(audits),
        "duplicate_deliveries": len(audits) - len(events),
        "audit_counts": audit_counts(events),
        "audits": [asdict(a) | {"source_correct": verdict(a, "source"),
                               "extraction_correct": verdict(a, "extraction")} for a in events],
        "evidence_strata": [
            {"phase": phase, "sampling": sample, "directness": direction, "span": span, "events": n}
            for (phase, sample, direction, span), n in sorted(strata.items())
        ],
        "source_confusion_random": source_matrices(events),
        "seed_random": {
            stage: [{"group": key, "correct": c[True], "incorrect": c[False], "unknown": c[None]}
                    for key, c in sorted(seed_counts(events, stage).items())]
            for stage in STAGES
        },
        "candidates": [{"experimental_strength": strength, **reports(events, strength)}
                       for strength in STRENGTHS],
        "production_choice": None,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="omit event-by-event audit details")
    args = parser.parse_args()  # No fixture paths, ledger, or real-data ingress.
    report = replay(fixture())
    if args.summary:
        report = {k: report[k] for k in ("scope", "events", "received_deliveries", "duplicate_deliveries",
                                         "candidates", "production_choice")}
        report["candidates"] = [
            {"experimental_strength": c["experimental_strength"],
             **{stage: {phase: section["summary"] for phase, section in c[stage].items()}
                for stage in STAGES}}
            for c in report["candidates"]
        ]
    data = json.dumps(report, sort_keys=True, indent=2 if args.summary else None,
                      separators=None if args.summary else (",", ":"), allow_nan=False)
    sys.stdout.buffer.write((data + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
