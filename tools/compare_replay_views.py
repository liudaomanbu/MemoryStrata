"""Compare a live reader with complete replay in a disposable synthetic Git ledger."""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SCOPE, KEY = "synthetic", "channel"
EARLY, CHANGE, USE = "2020-01-02", "2020-01-05", "2020-01-10"
SIDES = ("side-red", "side-blue", "side-green")
REQUIRED = ("initial", "late-intake", "late-assessed", "late-confirmed",
            "correction-proposed", "corrected")
READY_VALUES = {"initial": "blue", "late-confirmed": "green", "corrected": "amber"}


class Divergence(RuntimeError):
    """Non-data-bearing location and difference category."""

    def __init__(self, seed, step, category):
        super().__init__(category)
        self.report = {"status": "mismatch", "seed": seed, "step": step, "difference": category}


def need(test, seed, step, category):
    if not test:
        raise Divergence(seed, step, category)


@dataclass
class Phase:
    name: str
    events: list


def plan(rng):
    """Assign distinct event publication times in the verified synthetic history."""
    tick = 0

    def event(uid, op, **data):
        nonlocal tick
        tick += 1
        stamp = datetime(2032, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=tick)
        return {"id": uid, "scope": SCOPE, "at": stamp.isoformat().replace("+00:00", "Z"),
                "op": op, "data": data}

    def capture(prefix, anchor, value):
        return event(prefix + "-source", "capture", origin="fixture", edition="v1",
                     text="Synthetic selection: " + value, targets=[anchor])

    def assess(prefix, anchor, when, value):
        return event(prefix + "-assessment", "assess", receipt=prefix + "-source", outcome="ok",
                     claims=[{"id": prefix + "-claim", "anchor": anchor, "when": when,
                              "value": value, "grade": "reported", "fragment": value}])

    def review(prefix, anchor, when, *others):
        claim = prefix + "-claim"
        return event(prefix + "-review", "review", actor="owner", anchor=anchor,
                     when=when, reviewed=[*others, claim], choose=claim,
                     reason="Checked the independent synthetic record.")

    def complete(prefix, anchor, when, value):
        return [capture(prefix, anchor, value), assess(prefix, anchor, when, value),
                review(prefix, anchor, when)]

    result = [Phase("initial", complete("initial", KEY, EARLY, "blue")),
              Phase("late-intake", [capture("late", KEY, "green")]),
              Phase("late-assessed", [assess("late", KEY, CHANGE, "green")]),
              Phase("late-confirmed", [review("late", KEY, CHANGE)]),
              Phase("correction-proposed", [capture("correction", KEY, "amber"),
                                             assess("correction", KEY, CHANGE, "amber")]),
              Phase("corrected", [review("correction", KEY, CHANGE, "late-claim")])]
    sides = list(SIDES)
    rng.shuffle(sides)
    for anchor in sides:
        result.append(Phase(anchor, complete(anchor, anchor, EARLY, anchor[5:])))
    return result


def read_warm(reader, anchor, day, known_at):
    request = {"action": "read", "anchor": anchor, "day": day}
    if known_at is not None:
        request["known_at"] = known_at
    return reader.call(request)


def cold_view(snapshot, anchor, day, known_at):
    # Always reconstruct from the verified Git inputs. This path does not
    # create a Broker or a second session and cannot issue any use credential.
    from memorystrata.journal import read_snapshot

    book = read_snapshot(snapshot, known_at=known_at)[2]
    out = book.query(SCOPE, anchor, day)
    out.pop("version")
    if out["status"] == "pending":
        # The ordinary public view drops all pending fields except the
        # explicitly actionable time-precision warning.
        return {k: out[k] for k in ("status", "reason") if k in out}
    if out["status"] != "ready":
        return out
    out["evidence"] = [{"level": "private", "receipt": rid} for rid in out.pop("sources")]
    if known_at is not None:
        out.update(status="historical", action_status="historical_only")
        return out
    selected = book.effective((SCOPE, anchor, out["from"]))
    if book.requires_verification(SCOPE, anchor, day, selected):
        return {"status": "pending", "reason": "verify_change", "action_status": "verify_change"}
    return out


def compare(warm, cold, known_at, seed, step, counts):
    expected_ready = cold.get("status") == "ready" and known_at is None
    if expected_ready:
        need(type(warm.get("pin")) is str and bool(warm["pin"]), seed, step, "current_pin_missing")
    else:
        need("pin" not in warm, seed, step, "nonactionable_pin")
    if cold.get("status") == "pending":
        need("value" not in warm and "evidence" not in warm, seed, step, "pending_redaction")
    normalized = {k: v for k, v in warm.items() if k != "pin"}
    for key, category in (("status", "status"), ("value", "value"), ("evidence", "evidence"),
                          ("reason", "warning"), ("action_status", "warning"),
                          ("review", "review"), ("from", "interval"), ("until", "interval"),
                          ("timezone", "interval")):
        need((key in normalized, normalized.get(key)) == (key in cold, cold.get(key)),
             seed, step, category)
    need(normalized == cold, seed, step, "public_shape")
    counts["historical" if known_at is not None else "current"] += 1


def expected_main(phase):
    if phase == "late-intake":
        return ("pending", None, None)
    if phase in ("late-assessed", "correction-proposed"):
        return ("pending", None, "verify_change")
    value = READY_VALUES.get(phase, "amber")
    return ("ready", value, None)


def assert_state(view, expected, seed, step, category):
    need((view.get("status"), view.get("value"), view.get("reason")) == expected,
         seed, step, category)


def read_and_compare(workspace, reader, revision, snapshot, probes, seed, step, counts):
    from memorystrata.git_bridge import still_published
    from memorystrata.journal import read_snapshot

    path = workspace.paths["private"]
    # Also verify that each unique cutoff maps to a different published
    # prefix; which receipt times agree is checked independently of the view.
    measured_prefixes = {}
    original_policy = workspace.state
    views = {}
    for anchor, day, cutoff in probes:
        cold = cold_view(snapshot, anchor, day, cutoff)
        if cutoff is not None and cutoff not in measured_prefixes:
            limit = read_snapshot(snapshot, known_at=cutoff)[2].version
            need(limit > 0 and limit not in measured_prefixes.values(), seed, step, "cutoff_alias")
            measured_prefixes[cutoff] = limit
        warm = read_warm(reader, anchor, day, cutoff)
        compare(warm, cold, cutoff, seed, step, counts)
        views[anchor, day, cutoff] = warm
    need(still_published(path, revision) and workspace.active() and workspace.state == original_policy,
         seed, step, "comparison_was_not_read_only")
    return views


def run_seed(seed):
    from memorystrata.client import Client
    from memorystrata.git_bridge import pinned_snapshot
    from memorystrata.workspace import Workspace, default_config

    rng = random.Random(seed)
    phases = plan(rng)
    names = [phase.name for phase in phases]
    need(tuple(names[:len(REQUIRED)]) == REQUIRED and tuple(sorted(names[len(REQUIRED):])) == tuple(sorted(SIDES)),
         seed, "plan", "missing_required_phase")
    counts = Counter()
    cutoffs, revisions, query_order = {}, set(), []
    prior = None
    with TemporaryDirectory(prefix="memorystrata-replay-diff-") as place:
        workspace = Workspace.create(Path(place) / "trial", default_config(SCOPE))
        reader = Client(workspace, SCOPE)
        total = 0
        try:
            for phase in phases:
                step = phase.name
                workspace.owner("private", phase.events, expected=total)
                total += len(phase.events)
                oid, snapshot = pinned_snapshot(workspace.paths["private"])
                history = snapshot["history"]
                stamp = history[-1]["request"]["published_at"]
                need(oid not in revisions and len(history) == total
                     and stamp == phase.events[-1]["at"] and stamp not in cutoffs.values()
                     and (not cutoffs or stamp > max(cutoffs.values())),
                     seed, step, "publication_identity")
                cutoffs[step] = stamp
                revisions.add(oid)

                if prior is not None:
                    seen = reader.call({"action": "check", "pin": prior, "day": USE})
                    need(seen == {"status": "pending"}, seed, step, "prior_pin_still_usable")
                    counts["stale_pin"] += 1

                # Actual warming on every revision, before historical reads
                # which deliberately avoid the live projection cache.
                prime = read_warm(reader, KEY, USE, None)
                cached = reader.gate._verified.get("private")
                reheated = read_warm(reader, KEY, USE, None)
                need(cached is not None and reader.gate._verified.get("private") is cached
                     and cached[0][0] == oid, seed, step, "no_verified_warm_reuse")
                comparison = cold_view(snapshot, KEY, USE, None)
                compare(prime, comparison, None, seed, step, counts)
                compare(reheated, comparison, None, seed, step, counts)
                counts["warm_reuse"] += 1

                probes = [(KEY, EARLY, None), (KEY, USE, None)]
                probes.extend((a, USE, None) for a in SIDES)
                selected = {cutoffs["initial"], stamp}
                if "late-confirmed" in cutoffs:
                    selected.add(cutoffs["late-confirmed"])
                for cutoff in sorted(selected):
                    probes.extend((KEY, day, cutoff) for day in (EARLY, USE))
                rng.shuffle(probes)
                query_order.append(tuple(probes))
                views = read_and_compare(workspace, reader, oid, snapshot, probes, seed, step, counts)

                now = views[KEY, USE, None]
                assert_state(now, expected_main(step), seed, step, "current_expected_state")
                assert_state(views[KEY, USE, cutoffs["initial"]],
                             ("historical", "blue", None), seed, step, "older_knowledge")
                assert_state(views[KEY, EARLY, cutoffs["initial"]],
                             ("historical", "blue", None), seed, step, "earlier_effective_day")
                if "late-confirmed" in cutoffs:
                    assert_state(views[KEY, USE, cutoffs["late-confirmed"]],
                                 ("historical", "green", None), seed, step, "pre_correction_knowledge")
                    assert_state(views[KEY, EARLY, stamp],
                                 ("historical", "blue", None), seed, step, "earlier_effective_day")
                if step == "corrected":
                    assert_state(views[KEY, USE, stamp],
                                 ("historical", "amber", None), seed, step, "corrected_knowledge")
                for anchor in SIDES:
                    assert_state(views[anchor, USE, None],
                                 ("ready", anchor[5:], None) if anchor in cutoffs else ("absent", None, None),
                                 seed, step, "unrelated_field")
                    counts["unrelated"] += 1
                if now["status"] == "ready":
                    prior = now["pin"]
                    need(reader.call({"action": "check", "pin": prior, "day": USE}) == {"status": "ready"},
                         seed, step, "current_pin_rejected")
                    counts["live_pin"] += 1

            need(prior is not None and len(revisions) == len(phases) and counts["warm_reuse"] == len(phases)
                 and counts["current"] and counts["historical"] and counts["stale_pin"],
                 seed, "coverage", "missing_comparison")
            # Authorization remains a separate live test; owner-side replay is
            # never used to infer what a revoked session is permitted to see.
            reader.gate.revoke(reader.session)
            need(read_warm(reader, KEY, USE, None) == {"status": "denied"}
                 and read_warm(reader, KEY, USE, cutoffs["initial"]) == {"status": "denied"}
                 and reader.call({"action": "check", "pin": prior, "day": USE}) == {"status": "denied"},
                 seed, "revoked", "authorization")
            counts["revoked"] = 3
        finally:
            reader.close()
    return {"seed": seed, "publications": len(phases), "events": total,
            "comparisons": dict(counts), "differences": 0}, tuple(names[len(REQUIRED):]), tuple(query_order)


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "comparison refused: invalid_arguments\n")


def main(argv=None):
    parser = Arguments(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=[7, 13, 21])
    args = parser.parse_args(argv)
    if __package__ in (None, ""):
        sys.path.insert(0, str(ROOT))
    if (not 1 <= len(args.seeds) <= 8 or len(set(args.seeds)) != len(args.seeds)
            or not all(0 <= age <= 2**32 - 1 for age in args.seeds)):
        parser.error("seed limits")
    seed = None
    try:
        runs, orders, queries = [], set(), set()
        for seed in args.seeds:
            result, order, probe_order = run_seed(seed)
            runs.append(result)
            orders.add(order)
            queries.add(probe_order)
    except Divergence as exc:
        print(json.dumps(exc.report, sort_keys=True), file=sys.stderr)
        return 1
    except (OSError, ImportError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
        print(json.dumps({"status": "refused", "seed": seed, "difference": "synthetic_fixture"}),
              file=sys.stderr)
        return 1
    print(json.dumps({"status": "matched", "synthetic": True, "runs": runs,
                      "unrelated_orders": len(orders), "query_orders": len(queries)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
