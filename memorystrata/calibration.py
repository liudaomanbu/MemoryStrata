"""Traceable pilot calibration. No built-in scores, priors or thresholds.

A measurement has three independently checkable labels:
  actual -> reported by source -> extracted by reader.
Rows condition on the preceding label, not on 'overall accuracy'. Decisions
and authority conflicts are settled separately, never inferred by this module.
"""
from collections import Counter, defaultdict
from math import exp, fsum, isfinite, lgamma, log

from .ledger import ids
from .wire import require


def name(x):
    return type(x) is str and ids(x)


def _real(n):
    return (type(n) is float and isfinite(n)) or type(n) is int


def _normal(log_weights):
    # Subtract before exponentiating to keep very long histories stable.
    peak = max(log_weights)
    shifted = [exp(v - peak) for v in log_weights]
    total = fsum(shifted)
    return [v / total for v in shifted]


def _logbeta(a, b):
    return lgamma(a) + lgamma(b) - lgamma(a+b)


def partial(counts, hyper):
    """Integrate a discrete, explicitly supplied beta-binomial hyperprior.

    Each (a,b,mass) is a candidate, not a preset. Conditioning includes
    each group's data once. Only comparable groups enter this function.
    """
    require(bool(counts) and type(hyper) is list and 0 < len(hyper) <= 64, "missing pooling basis")
    logs = []
    for candidate in hyper:
        require(type(candidate) is list and len(candidate) == 3 and
                all(_real(v) and 0 < v <= 1e6 for v in candidate), "invalid beta candidate")
        a, b, mass = candidate
        logs.append(log(mass) + fsum(
            _logbeta(a+h, b+m) - _logbeta(a, b) for h, m in counts.values()))
    weights = _normal(logs)
    return {
        key: fsum(w * ((h+a) / (h+m+a+b)) for w, (a, b, _) in zip(weights, hyper, strict=True))
        for key, (h, m) in counts.items()
    }


def validate_audit(row, labels, groups):
    allowed = {"event", "role", "channel", "actual", "reported", "read", "source", "reader", "basis"}
    require(type(row) is dict and row.keys() <= allowed and name(row.get("event"))
            and type(row.get("basis")) is str and bool(row["basis"].strip()), "audit identity or basis")
    require(row.get("role") in ("prior", "train", "test")
            and row.get("channel") in ("random", "targeted", "correction"), "audit role/channel")
    for key in ("actual", "reported", "read"):
        require(row.get(key) is None or row[key] in labels, "out-of-frame label")
    for key in ("source", "reader"):
        if key in row:
            require(name(row[key]) and groups.get(row[key], {}).get("axis") == key, "unknown audit group")
    if row["role"] == "prior":
        require(row.get("actual") is not None and row["channel"] == "random"
                and not row.keys() & {"source", "reader", "reported", "read"}, "prior is separate")


class Calibration:
    """An immutable calculation per scope/field/policy revision.

    Provide inputs already validated by the host, never by a model. Channels
    other than representative random checks stay in their own reports.
    """

    def __init__(self, config, audits):
        keys = {"labels", "threshold", "basis", "groups", "families", "mode"}
        require(type(config) is dict and config.keys() <= keys and type(config.get("basis")) is str
                and config["basis"].strip(), "missing policy basis")
        labels = config.get("labels")
        require(type(labels) is list and 2 <= len(labels) <= 128 and all(
            type(x) is str and 0 < len(x) <= 512 for x in labels
        ) and len(set(labels)) == len(labels), "distinct closed labels required")
        self.labels = tuple(labels)
        self.threshold = config.get("threshold")
        require(self.threshold is None or (_real(self.threshold) and 0 < self.threshold <= 1),
                "threshold must be explicit or disabled")
        self.mode = config.get("mode", "staged")
        require(self.mode in ("staged", "joint"), "unknown estimation mode")
        groups = config.get("groups")
        families = config.get("families", {})
        require(type(groups) is dict and groups and type(families) is dict, "missing group definitions")
        self.groups = groups
        for key, g in groups.items():
            require(name(key) and type(g) is dict and g.keys() <= {
                "axis", "version", "conditions", "family", "grade"
            } and name(g.get("version")) and name(g.get("conditions")) and name(g.get("grade"))
                and g.get("axis") in ("source", "reader", "joint"), "invalid calibration group")
            if "family" in g:
                require(name(g["family"]) and g["family"] in families, "unknown family")
        for k, family in families.items():
            require(name(k) and type(family) is dict and set(family) == {"basis", "hyper"}
                    and type(family["basis"]) is str and family["basis"].strip(), "pooling justification")
            related = [g for g in groups.values() if g.get("family") == k]
            # Never implicitly transfer to a different reader version or grade.
            require(len({(g["axis"], g["version"], g["conditions"], g["grade"])
                         for g in related}) == 1, "incomparable family")
        self.audits = {}
        self.counts = defaultdict(Counter)
        self.prior = Counter()
        self.channels = Counter()
        self.families = families
        for row in audits:
            self._observe(row)
        self.rates = self._rates()

    def _observe(self, row):
        # In joint mode source denotes the *pair* whose end-to-end judgement
        # was checked. Never factor it into source and reader again.
        require(type(row) is dict, "audit object required")
        if self.mode == "joint" and row.get("role") != "prior":
            require("reader" not in row and "reported" not in row, "joint and staged cannot mix")
            require(name(row.get("source")) and self.groups.get(row["source"], {}).get("axis") == "joint",
                    "unknown joint pairing")
            validate_audit({k: v for k, v in row.items() if k != "source"}, self.labels, self.groups)
        else:
            validate_audit(row, self.labels, self.groups)
        key = row["event"]
        if key in self.audits:
            require(row == self.audits[key], "event crosses roles or changes measurement")
            return
        self.audits[key] = row
        self.channels[(row["role"], row["channel"])] += 1
        if row["role"] == "prior":
            self.prior[row["actual"]] += 1
        if row["role"] != "train" or row["channel"] != "random":
            return
        steps = (("source", "actual", "read"),) if self.mode == "joint" else (
            ("source", "actual", "reported"), ("reader", "reported", "read"))
        for group, a, b in steps:
            if group in row and row.get(a) is not None and row.get(b) is not None:
                self.counts[row[group], row[a]][row[b]] += 1

    def _rates(self):
        rates = {}
        for label in self.labels:
            for family, cfg in self.families.items():
                groups = {}
                for name, g in self.groups.items():
                    if g.get("family") == family:
                        counts = self.counts[name, label]
                        groups[name] = (counts[label], counts.total()-counts[label])
                predicted = partial(groups, cfg["hyper"])
                for name, val in predicted.items():
                    rates[name, label] = val if sum(groups[name]) else None
            for name in self.groups:
                counts = self.counts[name, label]
                # Without a declared exchangeability family use empirical
                # confusion rows. Do not invent error rates for unseen cells.
                rates.setdefault((name, label), counts[label]/counts.total() if counts else None)
        return rates

    def _cell(self, group, truth, seen):
        rate = self.rates.get((group, truth))
        if rate is None:
            return None
        if seen == truth:
            return rate
        if len(self.labels) == 2:
            return 1-rate
        c = self.counts[group, truth]
        errors = c.total() - c[truth]
        if not errors:
            return None
        return (1-rate) * c[seen] / errors

    def _likelihood(self, item, truth):
        source, reader, value = item["source"], item.get("reader"), item["value"]
        if self.mode == "joint":
            return self._cell(source, truth, value)
        cells = [(self._cell(source, truth, z), self._cell(reader, z, value)) for z in self.labels]
        if any(x is None or y is None for x, y in cells):
            return None
        return fsum(x*y for x, y in cells)

    def infer(self, observations):
        """Estimate a complete exclusive frame, never choose a truth.

        'trace' is a trusted origin chain, 'independent' a host assessment.
        Missing independence collapses transmissions to one conservative unit.
        Inconsistent copies do not get a lexical or first-arrival tiebreaker.
        """
        result = {
            "formula": "log-odds" if len(self.labels) == 2 else "categorical",
            "mode": self.mode, "probabilities": None, "qualified": [], "groups": [],
        }

        def unknown(reason):
            return {**result, "reason": reason}

        if any(not self.prior[x] for x in self.labels):
            return unknown("no_reliable_prior")
        traces = defaultdict(set)
        origins = {}
        collapsed = set()
        positive = set()
        for obs in observations:
            require(type(obs) is dict and name(obs.get("event")), "evidence identity")
            direction = obs.get("direction", "for")
            if direction == "silent":
                continue
            require(direction in ("for", "against"), "evidence direction")
            trace = obs.get("trace") or obs["event"]
            require(name(trace), "invalid provenance")
            if obs["event"] in self.audits or trace in self.audits:
                return unknown("evidence_used_for_calibration")
            require(type(obs.get("independent", False)) is bool, "invalid independence")
            if origins.setdefault(obs["event"], trace) != trace:
                return unknown("ambiguous_lineage")
            if not obs.get("independent", False):
                collapsed.add(trace)
            value = obs.get("value")
            if value not in self.labels:
                return unknown("unmapped_value")
            source, reader = obs.get("source"), obs.get("reader")
            axes = ((source, "joint"),) if self.mode == "joint" else ((source, "source"), (reader, "reader"))
            for key, axis in axes:
                if not name(key) or key not in self.groups:
                    return unknown("unverified_group")
                g = self.groups[key]
                if g["axis"] != axis or g["grade"] != obs.get("grade"):
                    return unknown("incomparable_group")
            if direction == "against":
                if len(self.labels) != 2:
                    return unknown("uncalibrated_denial")
                value = next(x for x in self.labels if x != value)
            else:
                positive.add(value)
            traces[trace].add((source, reader if self.mode == "staged" else None, value))
        if collapsed:
            merged = set()
            for trace in sorted(collapsed):
                merged.update(traces.pop(trace))
            traces["?"] = merged
        terms = {x: [log(self.prior[x] / self.prior.total())] for x in self.labels}
        result["groups"] = sorted(traces)
        for trace in sorted(traces):
            if len(traces[trace]) != 1:
                return unknown("dependent_reports_disagree")
            source, reader, value = next(iter(traces[trace]))
            item = {"source": source, "reader": reader, "value": value}
            for x in self.labels:
                likelihood = self._likelihood(item, x)
                if likelihood is None or not 0 < likelihood < 1:
                    return unknown("insufficient_conditionals")
                terms[x].append(log(likelihood))
        if len(self.labels) == 2:
            a, b = self.labels
            odds = fsum(x-y for x, y in zip(terms[a], terms[b], strict=True))
            weights = _normal([odds, 0.0])
        else:
            weights = _normal([fsum(v) for v in terms.values()])
        proba = dict(zip(self.labels, weights, strict=True))
        result["probabilities"] = proba
        if self.threshold is not None:
            result["qualified"] = sorted(
                x for x in positive if proba[x] >= self.threshold and self.threshold < 1)
        return result

    def report(self):
        """Keep channels distinct. Only frozen, independent hold-outs score."""
        rows = []
        for (group, label), cells in sorted(self.counts.items()):
            rows.append({"group": group, "given": label, "n": cells.total(),
                         "correct": cells[label], "rate": self.rates[group, label]})
        channels = [{"role": role, "channel": ch, "n": n}
                    for (role, ch), n in sorted(self.channels.items())]
        holdouts = {}
        for channel in ("random", "targeted", "correction"):
            rows_test = [r for r in self.audits.values() if r["role"] == "test" and r["channel"] == channel]
            errors, pairs, bins, borderline = [], [], defaultdict(list), []
            for row in rows_test:
                if not row.get("actual") or not row.get("read") or "source" not in row:
                    continue
                grade = self.groups[row["source"]]["grade"]
                # A virtual label avoids passing a real-world test event as
                # fresh input. Held-out rows have never entered any counts.
                token = next(f"test-{i}" for i in range(len(self.audits)+1) if f"test-{i}" not in self.audits)
                obs = {"event": token, "value": row["read"], "source": row["source"],
                       "reader": row.get("reader"), "grade": grade}
                attempt = self.infer([obs])
                p = attempt["probabilities"]
                if p is None:
                    continue
                errors.append(fsum((v-int(k == row["actual"]))**2 for k, v in p.items()))
                best = max(p, key=p.get)
                bins[min(9, int(10*p[best]))].append((p[best], best == row["actual"]))
                if self.threshold is not None:
                    borderline.append((abs(p[best]-self.threshold), row["event"]))
                qualified = attempt["qualified"]
                pairs.append((bool(qualified and row["actual"] not in qualified),
                              row["actual"] not in qualified))
            holdouts[channel] = {
                "n": len(rows_test), "unknown": len(rows_test)-len(errors),
                "wrong_promotions": sum(x for x, _ in pairs), "misses": sum(y for _, y in pairs),
                "brier": fsum(errors)/len(errors) if errors else None,
                "nearest_threshold": [k for _, k in sorted(borderline)[:5]],
                "calibration": [{"decile": k, "n": len(items),
                                 "predicted": fsum(x for x, _ in items)/len(items),
                                 "observed": sum(y for _, y in items)/len(items)}
                                for k, items in sorted(bins.items())],
            }
        return {"channels": channels, "rates": rows, "test": holdouts}
