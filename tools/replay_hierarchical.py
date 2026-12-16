"""Offline exact hierarchical Beta-binomial simulation for synthetic audits."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
import json
from math import prod
import sys

# Equal hyperprior masses at these illustrative grid points. They are not
# learned production priors, default parameters, or promotion thresholds.
GRID = ((1, 4), (2, 2), (4, 1), (6, 2))
ARMS = ("no_pool", "partial_pool")


@dataclass(frozen=True)
class Group:
    id: str
    scope: str
    source: str
    version: str
    conditions: str
    exchangeable: str | None

    def key(self):
        if self.exchangeable is None:
            return None
        return self.scope, self.source, self.version, self.conditions, self.exchangeable


@dataclass(frozen=True)
class Audit:
    event: str
    delivery: str
    known: int
    phase: str
    group: str
    correct: bool | None


def fixture():
    groups = [
        Group("dense-a", "lab-a", "sensor", "v1", "clear", "clear-cohort"),
        Group("dense-b", "lab-a", "sensor", "v1", "clear", "clear-cohort"),
        Group("sparse", "lab-a", "sensor", "v1", "clear", "clear-cohort"),
        Group("peer-only", "lab-a", "sensor", "v1", "clear", "clear-cohort"),
        Group("rough-a", "lab-a", "sensor", "v1", "rough", "clear-cohort"),
        Group("rough-b", "lab-a", "sensor", "v1", "rough", "clear-cohort"),
        Group("foreign-scope", "lab-b", "sensor", "v1", "clear", "clear-cohort"),
        Group("new-version", "lab-a", "sensor", "v2", "clear", "clear-cohort"),
        Group("missing-attestation", "lab-a", "sensor", "v1", "clear", None),
    ]
    counts = {
        "dense-a": (17, 3), "dense-b": (19, 4), "sparse": (1, 0), "peer-only": (0, 0),
        "rough-a": (3, 12), "rough-b": (1, 1), "foreign-scope": (1, 13),
        "new-version": (0, 0), "missing-attestation": (1, 0),
    }
    out = []
    for name, (s, f) in counts.items():
        for i, value in enumerate([True] * s + [False] * f):
            label = f"train-{name}-{i:02}"
            out.append(Audit(label, label, 10 + i, "train", name, value))
    out.append(Audit("train-unverified", "train-unverified", 25, "train", "sparse", None))
    out.append(replace(out[0], delivery="same-audit-copy"))
    holdout = {
        "dense-a": (True, False, True), "dense-b": (True, True, True),
        "sparse": (True, True, False, None), "peer-only": (False, True),
        "rough-a": (False, False, True), "rough-b": (False, False, False),
        "foreign-scope": (False, True), "new-version": (True, False),
        "missing-attestation": (True, False),
    }
    for name, items in holdout.items():
        for i, value in enumerate(items):
            label = f"holdout-{name}-{i:02}"
            out.append(Audit(label, label, 100 + i, "holdout", name, value))
    return groups, out


def _name(s):
    return type(s) is str and bool(s)


def validate(definitions, deliveries):
    groups = {}
    for g in definitions:
        if (not all(map(_name, (g.id, g.scope, g.source, g.version, g.conditions)))
                or (g.exchangeable is not None and not _name(g.exchangeable)) or g.id in groups):
            raise ValueError("invalid or duplicated synthetic group")
        groups[g.id] = g
    events, by_delivery = {}, {}
    for a in deliveries:
        if (not all(map(_name, (a.event, a.delivery, a.group))) or a.group not in groups
                or type(a.known) is not int or a.known < 1 or a.phase not in ("train", "holdout")
                or (a.correct is not None and type(a.correct) is not bool)):
            raise ValueError("invalid synthetic audit")
        if a.delivery in by_delivery and by_delivery[a.delivery] != a:
            raise ValueError("delivery ID reused with different evidence")
        by_delivery[a.delivery] = a
        old = events.get(a.event)
        if old is not None:
            if old.phase != a.phase:
                raise ValueError("event crosses training and holdout")
            if replace(old, delivery=a.delivery) != a:
                raise ValueError("event has conflicting audit")
        if old is None or a.delivery < old.delivery:
            events[a.event] = a
    ordered = sorted(events.values(), key=lambda a: (a.known, a.event))
    if (max((a.known for a in ordered if a.phase == "train"), default=0)
            >= min((a.known for a in ordered if a.phase == "holdout"), default=float("inf"))):
        raise ValueError("holdout must start after the frozen training window")
    return groups, ordered


def _rising(start, n):
    return prod(range(start, start + n))


def beta_likelihood(alpha, beta, success, failure):
    """Marginal likelihood for an ordered Bernoulli group, exact on our grid."""
    return Fraction(_rising(alpha, success) * _rising(beta, failure),
                    _rising(alpha + beta, success + failure))


def hyperposterior(group_counts):
    group_counts = tuple(group_counts)
    scores = {(a, b): prod((beta_likelihood(a, b, s, f) for s, f in group_counts),
                            start=Fraction(1, len(GRID)))
              for a, b in GRID}
    mass = sum(scores.values())
    return {ab: weight / mass for ab, weight in scores.items()}


def estimates(groups, counts):
    out = {}
    for target in sorted(groups):
        g = groups[target]
        local = counts[target]
        s, f = local[True], local[False]
        raw = Fraction(s + 1, s + f + 2) if s + f else None  # No-pooling toy comparator.
        peers = [pid for pid, peer in sorted(groups.items())
                 if pid != target and g.key() is not None and peer.key() == g.key()
                 and counts[pid][True] + counts[pid][False]]
        posterior = {}
        shared = raw
        basis = "no-compatible-peers" if raw is not None else "unknown"
        if peers:
            trained = ([target] if s + f else []) + peers
            posterior = hyperposterior([(counts[pid][True], counts[pid][False]) for pid in trained])
            shared = sum(w * Fraction(a + s, a + b + s + f) for (a, b), w in posterior.items())
            basis = "local-plus-compatible-peers" if s + f else "compatible-peers-only"
        out[target] = {
            "group": asdict(g),
            "local_training": {"correct": s, "incorrect": f, "unknown": local[None]},
            "peer_training": {pid: {"correct": counts[pid][True], "incorrect": counts[pid][False]} for pid in peers},
            "no_pool": raw,
            "partial_pool": shared,
            "partial_basis": basis,
            "hyperposterior": [{"alpha": a, "beta": b, "mass": str(w)} for (a, b), w in posterior.items()],
        }
    return out


def score(evaluations, arm):
    losses = [(row[arm] - int(row["correct"])) ** 2 for row in evaluations
              if row[arm] is not None and row["correct"] is not None]
    return {
        "events": len(evaluations), "scored": len(losses),
        "unknown_prediction": sum(row[arm] is None for row in evaluations),
        "unknown_outcome": sum(row["correct"] is None for row in evaluations),
        "brier": round(float(sum(losses) / len(losses)), 9) if losses else None,
    }


def _show(p):
    return round(float(p), 9) if p is not None else None


def evaluate(definitions, input_audits):
    incoming = list(input_audits)
    groups, events = validate(definitions, incoming)
    counts = defaultdict(Counter)
    for a in events:
        if a.phase == "train":
            counts[a.group][a.correct] += 1
    learned = estimates(groups, counts)
    holdout = [
        {"event": a.event, "group": a.group, "correct": a.correct,
         **{arm: learned[a.group][arm] for arm in ARMS}}
        for a in events if a.phase == "holdout"
    ]
    common = [r for r in holdout if r["correct"] is not None and all(r[arm] is not None for arm in ARMS)]
    return {
        "scope": "synthetic-only",
        "production_choice": None,
        "deliveries": len(incoming), "distinct_events": len(events),
        "models": {
            key: result | {arm: _show(result[arm]) for arm in ARMS} |
            {"holdout": {arm: score([r for r in holdout if r["group"] == key], arm) for arm in ARMS}}
            for key, result in learned.items()
        },
        "holdout": {arm: score(holdout, arm) for arm in ARMS},
        "common_support": {arm: score(common, arm) for arm in ARMS},
        "holdout_events": [r | {arm: _show(r[arm]) for arm in ARMS} for r in holdout],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="show model means and freeze-split scores")
    args = parser.parse_args()  # No input paths, ledger writes, or data integration.
    result = evaluate(*fixture())
    if args.summary:
        result.pop("holdout_events")
        result["models"] = {k: {f: r[f] for f in ("no_pool", "partial_pool", "partial_basis")}
                            for k, r in result["models"].items()}
    data = json.dumps(result, sort_keys=True, indent=2 if args.summary else None,
                      separators=None if args.summary else (",", ":"), allow_nan=False)
    sys.stdout.buffer.write((data + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
