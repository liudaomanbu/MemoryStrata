"""Offline binary odds counterexamples with only synthetic calibrated cells."""
from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations
import json
from math import exp, fsum, log
import sys

REPORTS = ("yes", "no", "unmentioned")


@dataclass(frozen=True)
class Cells:
    if_true: tuple[int, int, int]
    if_false: tuple[int, int, int]

    def __post_init__(self):
        if any(type(r) is not tuple or len(r) != len(REPORTS) or any(type(n) is not int or n < 0 for n in r)
               for r in (self.if_true, self.if_false)):
            raise ValueError("expected nonnegative counts for yes, no, and unmentioned")

    def likelihood(self, report):
        i = REPORTS.index(report)
        a, b = self.if_true, self.if_false
        # A finite-sample zero or an absent truth class is not a known
        # impossibility. This fixture deliberately does not choose smoothing.
        return (Fraction(a[i], sum(a)), Fraction(b[i], sum(b))) if a[i] and b[i] else None

    def audit(self):
        n = sum(self.if_true[:2]) + sum(self.if_false[:2])
        a, b = self.if_true, self.if_false
        return {
            "if_true": dict(zip(REPORTS, a)),
            "if_false": dict(zip(REPORTS, b)),
            "definite_accuracy": str(Fraction(a[0] + b[1], n)) if n else None,
            "true_positive_rate": str(Fraction(a[0], sum(a))) if sum(a) else None,
            "false_positive_rate": str(Fraction(b[0], sum(b))) if sum(b) else None,
        }


@dataclass(frozen=True)
class Report:
    id: str
    group: str | None
    profile: str
    reported: str


def _log_fraction(x):
    return log(x.numerator) - log(x.denominator)


def _sigmoid(x):
    if x >= 0:
        return 1 / (1 + exp(-x))
    y = exp(x)
    return y / (1 + y)


def estimate(prior, evidence, tables, *, independent=()):
    """Use only explicitly certified within-fixture independence pairs."""
    if prior is not None and (not isinstance(prior, Fraction) or not 0 < prior < 1):
        raise ValueError("expected an explicit, nondegenerate rational prior or no prior")

    certified = set()
    for pair in independent:
        if type(pair) not in (tuple, list) or len(pair) != 2 or pair[0] == pair[1] or any(type(g) is not str or not g for g in pair):
            raise ValueError("invalid synthetic independence pair")
        certified.add(tuple(sorted(pair)))

    by_id, groups = {}, defaultdict(list)
    silent, unknown_origin = [], []
    for e in evidence:
        if (type(e.id) is not str or not e.id or type(e.profile) is not str or not e.profile
                or e.reported not in REPORTS
                or (e.group is not None and (type(e.group) is not str or not e.group))):
            raise ValueError("invalid synthetic report")
        old = by_id.get(e.id)
        if old is not None:
            if old != e:
                raise ValueError("report identity reused with different evidence")
            continue
        by_id[e.id] = e
        if e.reported == "unmentioned":
            silent.append(e.id)
        elif e.group is None:
            unknown_origin.append(e.id)
        else:
            groups[e.group].append(e)

    result = {
        "prior": str(prior) if prior is not None else None,
        "status": "unknown",
        "reason": None,
        "combined_likelihood_ratio": None,
        "posterior_exact": None,
        "posterior": None,
        "log_odds": None,
        "unsupported_groups": [],
        "unproven_independence": [],
        "unmentioned_ignored": sorted(silent),
        "unknown_origin": sorted(unknown_origin),
        "terms": [],
    }
    if prior is None:
        return result | {"reason": "no-justified-prior"}
    if unknown_origin:
        return result | {"reason": "unknown-source-relationship"}

    names = sorted(groups)
    for g in names:
        # The fixture may collapse known copies, not choose a winner if
        # dependent content disagrees or came through distinct error profiles.
        if len({(e.profile, e.reported) for e in groups[g]}) != 1:
            return result | {"reason": "conflicting-common-origin", "unsupported_groups": [g]}

    # Pairwise conditional independence is not joint conditional independence.
    # With three or more groups this fixture has no joint error model.
    if len(names) > 2:
        return result | {"reason": "joint-independence-not-modeled", "unsupported_groups": names}

    unproven = [list(pair) for pair in combinations(names, 2) if pair not in certified]
    if unproven:
        return result | {"reason": "unproven-conditional-independence",
                         "unproven_independence": unproven}

    terms = []
    odds = prior / (1 - prior)
    combined = Fraction(1)
    log_terms = [_log_fraction(odds)]
    for g in names:
        first = groups[g][0]
        table = tables.get(first.profile)
        counts = table.likelihood(first.reported) if table is not None else None
        if counts is None:
            result["unsupported_groups"].append(g)
            continue
        true_rate, false_rate = counts
        ratio = true_rate / false_rate
        combined *= ratio
        log_terms.append(_log_fraction(ratio))
        terms.append({"group": g, "reports": sorted(e.id for e in groups[g]),
                      "profile": first.profile, "reported": first.reported,
                      "p_report_if_true": str(true_rate), "p_report_if_false": str(false_rate),
                      "likelihood_ratio": str(ratio)})

    if result["unsupported_groups"]:
        # Do not return a partially updated probability when an explicit
        # eligible observation cannot be interpreted here.
        return result | {"reason": "missing-or-zero-calibration-cell"}

    updated_odds = odds * combined
    exact = updated_odds / (1 + updated_odds)
    log_odds = fsum(log_terms)
    return result | {
        "status": "updated" if terms else "unchanged",
        "combined_likelihood_ratio": str(combined),
        "posterior_exact": str(exact),
        "posterior": round(_sigmoid(log_odds), 12),
        "log_odds": round(log_odds, 12),
        "terms": terms,
    }


def fixture():
    tables = {
        "narrow": Cells((7, 3, 0), (1, 9, 0)),
        "broad": Cells((9, 1, 0), (3, 7, 0)),
        "with-silence": Cells((6, 1, 3), (2, 5, 3)),
        "no-false-class": Cells((5, 5, 0), (0, 0, 0)),
        "zero-false-positive-cell": Cells((8, 2, 0), (0, 10, 0)),
    }
    a = Report("original-a", "panel-a", "narrow", "yes")
    copy = Report("copy-a", "panel-a", "narrow", "yes")
    b = Report("original-b", "panel-b", "broad", "yes")
    deny = Report("original-denial", "panel-c", "with-silence", "no")
    silence = Report("unmentioned-a", "panel-c", "with-silence", "unmentioned")
    half = Fraction(1, 2)  # Known starting value constructed for these examples only.
    return {
        "scope": "synthetic-only",
        "production_choice": None,
        "calibration": {name: t.audit() for name, t in tables.items()},
        "cases": {
            "equal_accuracy_narrow": estimate(half, [a], tables),
            "equal_accuracy_broad": estimate(half, [b], tables),
            "explicit_denial": estimate(half, [deny], tables),
            "silence": estimate(half, [silence], tables),
            "same_origin_copy_once": estimate(half, [a, copy, copy], tables),
            "two_labels_are_not_independence": estimate(half, [a, b], tables),
            "certified_independent_pair": estimate(half, [a, b], tables, independent=[("panel-a", "panel-b")]),
            "pairwise_is_not_joint": estimate(half, [a, b, deny], tables,
                                               independent=[("panel-a", "panel-b"), ("panel-a", "panel-c"),
                                                            ("panel-b", "panel-c")]),
            "certified_independent_rebuttal": estimate(half, [a, deny], tables,
                                                       independent=[("panel-a", "panel-c")]),
            "unknown_relationship": estimate(half, [a, Report("unclear", None, "broad", "yes")], tables),
            "conflicting_common_origin": estimate(half, [a, Report("conflict", "panel-a", "narrow", "no")], tables),
            "no_prior": estimate(None, [a], tables),
            "missing_truth_class": estimate(half, [Report("thin", "panel-d", "no-false-class", "yes")], tables),
            "zero_cell": estimate(half, [Report("zero", "panel-e", "zero-false-positive-cell", "yes")], tables),
        },
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true", help="omit audit terms and calibration cells")
    args = parser.parse_args()  # No real-data input or ledger integration.
    data = fixture()
    if args.summary:
        data.pop("calibration")
        data["cases"] = {name: {k: r[k] for k in ("status", "reason", "combined_likelihood_ratio",
                                                  "posterior_exact")}
                         for name, r in data["cases"].items()}
    result = json.dumps(data, sort_keys=True, indent=2 if args.summary else None,
                        separators=None if args.summary else (",", ":"), allow_nan=False)
    sys.stdout.buffer.write((result + "\n").encode("ascii"))


if __name__ == "__main__":
    main()
