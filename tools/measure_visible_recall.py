"""Measure ordinary authorized lookup using only newly generated Git fixtures."""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from math import ceil
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
SCOPE, DAY = "synthetic", "2020-01-05"
MODES = ("literal", "question")
ZH, ZH_ALIAS, ZH_NEAR = "a-venue", "b-venue-alias", "c-venue-near"
EN, EN_NEAR = "d-dance", "e-dance-near"
VALUES = {
    ZH: "会场在西厅；仅预约后入场。",
    ZH_ALIAS: "北门集散；只在雨后开放。",
    ZH_NEAR: "西厅通道连接会场东口；仅下午接待。",
    EN: "Weekly dance class meets in Green Hall; members only.",
    EN_NEAR: "Weekly dance workshop meets in Amber Hall; guests only.",
}


class Mismatch(RuntimeError):
    def __init__(self, case, category):
        self.case, self.category = case, category


def need(checked, case, category):
    if not checked:
        raise Mismatch(case, category)


@dataclass(frozen=True)
class Case:
    name: str
    mode: str
    query: str
    expected: tuple = ()
    terms: tuple = ()
    limit: int = 10
    truncated: bool = False
    required: tuple = ()
    budget: int = 8192
    denied_budget: bool = False

    def request(self):
        result = {"action": "recall", "day": DAY, "mode": self.mode, "query": self.query,
                  "lines": self.limit, "budget": self.budget}
        if self.terms:
            result["terms"] = list(self.terms)
        if self.required:
            result["required"] = list(self.required)
        return result


# Independent expectations: full phrase, explicit alias and overlap have
# predetermined ordering. Even the smallest fixture has low-rank distractors
# in both languages; a bounded selection must indicate omitted optional rows.
CASES = (
    Case("zh_phrase", "literal", "会场在西厅；仅预约后入场", ((ZH, None),)),
    Case("en_phrase", "literal", "weekly dance class", ((EN, None),)),
    Case("zh_visible_limit", "literal", "会场", ((ZH, None),), limit=1, truncated=True),
    Case("literal_miss", "literal", "quartz-harbor-raven"),
    Case("literal_required_budget", "literal", "quartz-harbor-raven",
         required=(ZH,), budget=2, denied_budget=True),
    Case("zh_question_ranks", "question", "会场在西厅",
         ((ZH, "literal"), (ZH_ALIAS, "term"), (ZH_NEAR, "overlap")),
         terms=("北门集散",), limit=3, truncated=True),
    Case("en_question_ranks", "question", "Where does the weekly dance class meet?",
         ((EN, "term"), (EN_NEAR, "overlap")), terms=("Green Hall",), limit=2, truncated=True),
    Case("en_question_phrase", "question", "weekly dance class",
         ((EN, "literal"),), limit=1, truncated=True),
    Case("question_miss", "question", "Where is the sapphire glacier?"),
    Case("question_required_budget", "question", "Where is the sapphire glacier?",
         required=(EN,), budget=2, denied_budget=True),
)


def fixture(size, seed):
    from tools.measure_project import event
    values = dict(VALUES)
    for j in range(size - len(values)):
        if j % 2:
            value = f"Weekly archive meeting at annex {j}; visitors must check in."
        else:
            value = f"会场备勤登记第{j}组；仅雨后办理。"
        values[f"noise-{j:04d}"] = value
    items = list(values.items())
    random.Random(seed).shuffle(items)
    events = []
    for index, (anchor, value) in enumerate(items):
        rid, cid = f"fixture-source-{index}", f"fixture-claim-{index}"
        line = "Synthetic record: " + value
        events += [
            event(rid, "capture", origin="fixture", edition="v1", text=line, targets=[anchor]),
            event(f"fixture-assess-{index}", "assess", receipt=rid, outcome="ok",
                  claims=[{"id": cid, "anchor": anchor, "when": DAY, "value": value,
                           "grade": "reported", "fragment": line}]),
            event(f"fixture-review-{index}", "review", actor="owner", anchor=anchor, when=DAY,
                  reviewed=[cid], choose=cid, reason="Verified the ordinary synthetic fixture."),
        ]
    return values, events


def size_of(value):
    from memorystrata.journal import stable
    return len(stable(value))


def validate(case, result, values):
    need(type(result) is dict, case.name, "response_type")
    if case.denied_budget:
        need(result == {"status": "budget_exceeded"}, case.name, "partial_required_result")
        return size_of(result), 0
    need(result.get("status") == "selected", case.name, "status")
    items = result.get("items")
    need(type(items) is list and all(type(row) is dict for row in items), case.name, "item_shape")
    observed = tuple((row.get("anchor"), row.get("match")) for row in items)
    need(observed == case.expected, case.name, "ordered_hits")
    for (anchor, _), row in zip(case.expected, items, strict=True):
        need(row.get("value") == values[anchor], case.name, "complete_condition")
        need(row.get("status") == "ready" and type(row.get("evidence")) is list
             and bool(row["evidence"]) and "pin" not in row and not row.get("action_status"),
             case.name, "navigation_not_authority")
    item_bytes = size_of(items)
    need(result.get("bytes") == item_bytes and item_bytes <= case.budget,
         case.name, "item_bytes")
    need(result.get("truncated") is case.truncated, case.name, "truncation")
    return size_of(result), len(items)


def spectrum(values):
    ordered = sorted(values)
    result = {"min": round(ordered[0], 2), "median": round(median(ordered), 2),
              "max": round(ordered[-1], 2)}
    if len(ordered) >= 20:
        result["p95"] = round(ordered[ceil(.95 * len(ordered)) - 1], 2)
    return result


class Counts:
    def __init__(self):
        self.items, self.times, self.sizes = Counter(), [], []
        self.tallies = Counter({"hits": 0, "misses": 0, "truncated": 0, "budget_refused": 0,
                                "result_rows": 0, "mismatches": 0})

    def record(self, case, sample_ms, row_count, response_bytes):
        self.items[case.name] += 1
        self.times.append(sample_ms)
        self.sizes.append(response_bytes)
        self.tallies["budget_refused" if case.denied_budget else "hits" if row_count else "misses"] += 1
        self.tallies["truncated"] += int(case.truncated)
        self.tallies["result_rows"] += row_count

    def report(self, mode, repeats):
        probes = [c for c in CASES if c.mode == mode]
        samples = len(probes) * repeats
        need(set(self.items) == {c.name for c in probes} and all(n == repeats for n in self.items.values())
             and len(self.times) == len(self.sizes) == samples,
             mode, "missing_metrics")
        # Compare every metric with the prespecified workload independently
        # of record(), not just a single overall sample counter.
        want = {"hits": sum(bool(c.expected) for c in probes) * repeats,
                "misses": sum(not c.expected and not c.denied_budget for c in probes) * repeats,
                "truncated": sum(c.truncated for c in probes) * repeats,
                "budget_refused": sum(c.denied_budget for c in probes) * repeats,
                "result_rows": sum(len(c.expected) for c in probes) * repeats, "mismatches": 0}
        need(self.tallies == want, mode, "incorrect_metrics")
        return {"samples": samples, **self.tallies, "latency_ms": spectrum(self.times),
                "response_bytes": {"total": sum(self.sizes), **spectrum(self.sizes)}}


def cold(program, workspace, request):
    res = subprocess.run([sys.executable, "-I", str(program), "project", "send", "--home",
                          str(workspace.root), "--scope", SCOPE], cwd=workspace.root.parent,
                         input=json.dumps(request).encode("utf-8"), capture_output=True, timeout=120)
    need(res.returncode == 0, "cold_client", "client_exit")
    return json.loads(res.stdout)


def series(run, repeats, values, seed):
    collectors = {mode: Counts() for mode in MODES}
    rng = random.Random(seed)
    for _ in range(repeats):
        order = list(CASES)
        rng.shuffle(order)
        for case in order:
            request = case.request()
            start = perf_counter()
            reply = run(request)
            elapsed = (perf_counter() - start) * 1000
            response_bytes, rows = validate(case, reply, values)
            collectors[case.mode].record(case, elapsed, rows, response_bytes)
    return {mode: collectors[mode].report(mode, repeats) for mode in MODES}


def trial(root, program, size, seed, warm_repeats, cold_repeats):
    from memorystrata.client import Client
    from memorystrata.git_bridge import pinned_snapshot, still_published
    from memorystrata.workspace import Workspace, default_config

    start = perf_counter()
    values, events = fixture(size, seed)
    workspace = Workspace.create(root / "workspace", default_config(SCOPE))
    workspace.owner("private", events, expected=0)
    setup_ms = round((perf_counter() - start) * 1000, 2)
    revision, snapshot = pinned_snapshot(workspace.paths["private"])
    need(len(snapshot["history"]) == size * 3, "fixture", "event_count")
    reader = Client(workspace, SCOPE)
    try:
        all_visible = reader.call({"action": "recall", "day": DAY, "lines": 1000, "budget": 1048576})
        rows = all_visible.get("items", [])
        need(all_visible.get("status") == "selected" and all_visible.get("truncated") is False
             and len(rows) == size and len({row["anchor"] for row in rows}) == size
             and {row["anchor"]: row["value"] for row in rows if row["status"] == "ready"} == values,
             "inventory", "visible_confirmed_count")
        # An untimed pass through every probe also warms the actual session.
        for case in CASES:
            validate(case, reader.call(case.request()), values)
        warm = series(reader.call, warm_repeats, values, seed)
        cold_result = series(lambda request: cold(program, workspace, request),
                             cold_repeats, values, seed + 1)
        for anchor in (ZH, EN):
            current = reader.call({"action": "read", "anchor": anchor, "day": DAY})
            need(current.get("status") == "ready" and current.get("value") == values[anchor]
                 and type(current.get("pin")) is str, "read", "representative_value")
            checked = reader.call({"action": "check", "pin": current["pin"], "day": DAY})
            need(checked == {"status": "ready"}, "check", "representative_use_check")
        need(still_published(workspace.paths["private"], revision), "fixture", "read_only")
    finally:
        reader.close()
    return {"visible_confirmed_fields": len(rows), "events": len(events), "fixture_ms": setup_ms,
            "warm_same_session": warm, "cold_first_request": cold_result, "read_check_count": 2}


def measure(sizes, seed, warm, cold_count):
    from tools.build_zipapp import build
    with TemporaryDirectory(prefix="memorystrata-visible-recall-") as loc:
        root = Path(loc)
        program = root / "memorystrata.pyz"
        start = perf_counter()
        build(program)
        build_ms = round((perf_counter() - start) * 1000, 2)
        groups = []
        for size in sizes:
            with TemporaryDirectory(prefix="trial-", dir=root) as fixture_root:
                groups.append(trial(Path(fixture_root), program, size, seed, warm, cold_count))
    return {"status": "verified", "synthetic": True, "seed": seed, "build_ms": build_ms,
            "cold_includes_process_start": True, "os_caches_cleared": False, "groups": groups}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "measurement refused: invalid_arguments\n")


def main(argv=None):
    p = Parser(description=__doc__)
    p.add_argument("--fields", nargs="+", type=int, default=[32, 256])
    p.add_argument("--seed", type=int, default=13)
    p.add_argument("--warm-samples", type=int, default=5, help="per probe")
    p.add_argument("--cold-samples", type=int, default=4, help="per probe")
    args = p.parse_args(argv)
    if (not 1 <= len(args.fields) <= 3 or len(set(args.fields)) != len(args.fields)
            or not all(8 <= n <= 512 for n in args.fields) or not 0 <= args.seed <= 2**32 - 1
            or not 1 <= args.warm_samples <= 20 or not 1 <= args.cold_samples <= 10):
        p.error("measurement limits")
    if __package__ in (None, ""):
        sys.path.insert(0, str(ROOT))
    try:
        result = measure(args.fields, args.seed, args.warm_samples, args.cold_samples)
    except Mismatch as exc:
        print(json.dumps({"status": "mismatch", "case": exc.case, "category": exc.category},
                         sort_keys=True), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ImportError, subprocess.TimeoutExpired):
        print('{"status":"refused","category":"synthetic_fixture"}', file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
