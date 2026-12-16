"""Offline multiclass fusion with a finite synthetic universe and audit-only output."""
from argparse import ArgumentParser
from dataclasses import dataclass
from fractions import Fraction
import json
import sys

SILENT = "unmentioned"


@dataclass(frozen=True)
class Frame:
    universe: tuple[str, ...]
    buckets: tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class Calibration:
    frame: Frame
    rows: dict[str, dict[str, int]]


@dataclass(frozen=True)
class Independence:
    frame: Frame
    groups: tuple[str, str]


@dataclass(frozen=True)
class Report:
    id: str
    known: int
    group: str | None
    profile: str
    reading: str
    copy_of: str | None = None
    corrects: str | None = None


def name(x):
    return type(x) is str and bool(x)


def partition(frame):
    universe = set(frame.universe)
    if not universe or len(universe) != len(frame.universe) or not all(map(name, universe)):
        return "invalid-universe", None
    covered = set()
    buckets = {}
    for label, members in frame.buckets:
        atoms = set(members)
        if not name(label) or label == SILENT or label in buckets or not atoms or len(atoms) != len(members):
            return "invalid-category", None
        if not atoms <= universe:
            return "category-outside-universe", None
        if atoms & covered:
            return "overlapping-categories", None
        buckets[label] = tuple(sorted(atoms))
        covered.update(atoms)
    if covered != universe:
        return "uncovered-categories", None
    return None, (tuple(sorted(universe)), tuple(sorted(buckets.items())))


def replay_reports(reports, known_at):
    visible = []
    for r in reports:
        if type(r.known) is not int or r.known < 1:
            return "invalid-report-time", None
        if r.known <= known_at:
            if (not all(map(name, (r.id, r.profile, r.reading))) or (r.group is not None and not name(r.group))
                    or (r.copy_of and r.corrects) or (r.copy_of is not None and not name(r.copy_of))
                    or (r.corrects is not None and not name(r.corrects))):
                return "invalid-report", None
            visible.append(r)
    observed, active, copies, corrections = {}, {}, [], []
    for r in sorted(visible, key=lambda r: (r.known, r.id)):
        if r.id in observed:
            if observed[r.id] != r:
                return "report-id-conflict", None
            continue
        if r.group is None:
            # The lab models at most two known groups and cannot decide
            # whether an additional explicit report repeats an existing one.
            if r.reading != SILENT or r.copy_of or r.corrects:
                return "unknown-source-relationship", None
            observed[r.id] = r
            continue
        target_id = r.copy_of or r.corrects
        if target_id:
            target = observed.get(target_id)
            if (target is None or target.known >= r.known or target.group != r.group
                    or target.profile != r.profile):
                return "unknown-or-incompatible-lineage", None
            if r.copy_of:
                if target.reading != r.reading:
                    return "copy-does-not-match-original", None
                copies.append(r.id)
            else:
                if active.get(r.group) != target:
                    return "correction-does-not-target-active-report", None
                corrections.append({"previous": target.id, "replacement": r.id})
                active[r.group] = r
        elif r.group in active:
            return "unresolved-common-origin", None
        else:
            active[r.group] = r
        observed[r.id] = r
    return None, {
        "visible_reports": sorted(observed),
        "copies_ignored": sorted(copies),
        "corrections": corrections,
        "active": [active[g] for g in sorted(active)],
    }


def likelihoods(table, signature, labels, reading):
    if table is None or partition(table.frame)[1] != signature or set(table.rows) != set(labels):
        return None
    output = {}
    vocabulary = {*labels, SILENT}
    for label in labels:
        row = table.rows[label]
        if (row.keys() != vocabulary or reading not in row or any(type(n) is not int or n < 0 for n in row.values())
                or row[reading] == 0):
            # Do not treat a finite sample zero as a physical impossibility.
            return None
        output[label] = Fraction(row[reading], sum(row.values()))
    return output


def infer(frame, prior, reports, tables, *, known_at, independent=()):
    """Compute an experimental distribution only for the given audit cutoff."""
    if type(known_at) is not int or known_at < 0:
        raise ValueError("invalid synthetic knowledge cutoff")
    base = {
        "known_at": known_at, "status": "unknown", "reason": None,
        "posterior": None, "normalizer": None, "terms": [],
        "visible_reports": [], "active_reports": [], "copies_ignored": [], "corrections": [],
    }
    bad, signature = partition(frame)
    if bad:
        return base | {"reason": bad}
    labels = [label for label, _ in signature[1]]
    if (prior is None or set(prior) != set(labels) or
            any(type(p) is not Fraction or p <= 0 for p in prior.values()) or sum(prior.values()) != 1):
        return base | {"reason": "missing-or-incomplete-prior"}

    bad, trace = replay_reports(reports, known_at)
    if bad:
        return base | {"reason": bad}
    active = trace.pop("active")
    base.update(trace, active_reports=[r.id for r in active])
    readings = [r for r in active if r.reading != SILENT]
    if len(readings) > 2:
        return base | {"reason": "joint-independence-not-modeled"}

    if len(readings) == 2:
        groups = {r.group for r in readings}
        # Independence under finer atomic states may fail after grouping
        # them. A declaration must bind this exact coarse partition.
        if not any(len(p.groups) == 2 and set(p.groups) == groups and partition(p.frame)[1] == signature
                   for p in independent):
            return base | {"reason": "unproven-conditional-independence"}

    weights = dict(prior)
    terms = []
    for r in readings:
        table = likelihoods(tables.get(r.profile), signature, labels, r.reading)
        if table is None:
            return base | {"reason": "missing-or-inapplicable-calibration"}
        for label, weight in table.items():
            weights[label] *= weight
        terms.append({"report": r.id, "reading": r.reading, "profile": r.profile,
                      "likelihood_if": {label: str(weight) for label, weight in table.items()}})
    total = sum(weights.values())
    return base | {
        "status": "updated" if terms else "unchanged",
        "posterior": {label: str(weights[label] / total) for label in labels},
        "normalizer": str(total),
        "terms": terms,
    }


def component_fixtures():
    frame = Frame(("a", "b", "c", "d"), (("amber", ("a",)), ("blue", ("b",)), ("other", ("c", "d"))))
    prior = {"amber": Fraction(1, 2), "blue": Fraction(1, 4), "other": Fraction(1, 4)}
    optics = {
        "amber": {"amber": 7, "blue": 2, "other": 0, SILENT: 1},
        "blue": {"amber": 2, "blue": 6, "other": 1, SILENT: 1},
        "other": {"amber": 1, "blue": 2, "other": 6, SILENT: 1},
    }
    gate = {
        "amber": {"amber": 6, "blue": 1, "other": 2, SILENT: 1},
        "blue": {"amber": 1, "blue": 8, "other": 0, SILENT: 1},
        "other": {"amber": 1, "blue": 2, "other": 6, SILENT: 1},
    }
    tables = {
        "optics-v1": Calibration(frame, optics),
        "gate-v1": Calibration(frame, gate),
        "partial": Calibration(frame, {k: v for k, v in optics.items() if k != "other"}),
        "zero": Calibration(frame, optics | {"other": optics["other"] | {"amber": 0}}),
    }
    return frame, prior, tables


def fixture():
    frame, prior, tables = component_fixtures()
    one = Report("initial", 10, "camera", "optics-v1", "amber")
    copy = Report("copy", 20, "camera", "optics-v1", "amber", copy_of="initial")
    corrected = Report("correction", 30, "camera", "optics-v1", "blue", corrects="initial")
    late = Report("late-copy", 40, "camera", "optics-v1", "amber", copy_of="initial")
    later = Report("fork", 45, "camera", "optics-v1", "other", corrects="initial")
    second = Report("second-source", 15, "gate", "gate-v1", "blue")
    overlap = Frame(frame.universe, (("amber", ("a",)), ("blue", ("a", "b")), ("other", ("c", "d"))))
    incomplete = Frame(frame.universe, frame.buckets[:2])
    history = [one, copy, corrected, late]
    return {
        "scope": "synthetic-only",
        "production_choice": None,
        "frame": dict(frame.buckets),
        "cases": {
            "single_with_other": infer(frame, prior, [one], tables, known_at=10),
            "independent_pair": infer(frame, prior, [one, second], tables, known_at=15,
                                      independent=[Independence(frame, ("camera", "gate"))]),
            "not_independent_by_name": infer(frame, prior, [one, second], tables, known_at=15),
            "before_correction": infer(frame, prior, history, tables, known_at=25),
            "at_correction": infer(frame, prior, history, tables, known_at=30),
            "late_old_copy": infer(frame, prior, history, tables, known_at=40),
            "conflicting_correction": infer(frame, prior, history + [later], tables, known_at=45),
            "overlap": infer(overlap, prior, [one], tables, known_at=10),
            "incomplete": infer(incomplete, {"amber": Fraction(1, 2), "blue": Fraction(1, 2)},
                                [one], tables, known_at=10),
            "missing_class_calibration": infer(frame, prior, [Report("partial", 10, "camera", "partial", "amber")],
                                               tables, known_at=10),
            "zero_cell": infer(frame, prior, [Report("zero", 10, "camera", "zero", "amber")],
                               tables, known_at=10),
            "silence": infer(frame, prior, [Report("quiet", 10, "camera", "optics-v1", SILENT)],
                             tables, known_at=10),
        },
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="omit event lineages and likelihood rows")
    args = parser.parse_args()  # No file paths, credentials or real-data input.
    report = fixture()
    if args.summary:
        report["cases"] = {key: {k: v[k] for k in ("status", "reason", "posterior")}
                           for key, v in report["cases"].items()}
    data = json.dumps(report, sort_keys=True, indent=2 if args.summary else None,
                      separators=None if args.summary else (",", ":"), allow_nan=False)
    sys.stdout.buffer.write((data + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
