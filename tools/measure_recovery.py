"""Measure full backup and separate-path recovery with disposable synthetic data."""
import argparse
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
SCOPE = "synthetic"
EARLY = "2020-01-01"
LATE = "2020-01-05"
RESERVED = "owner-draft"
DRAFT = {
    "anchor": "review-queue",
    "source": "Fictional note for one independently reviewed field.",
    "value": "Keep the sample pending.",
    "rationale": "This fixture requires separate review.",
}
MEMBERS = ("manifest", "policy.bundle", "private.bundle")


class MeasurementError(RuntimeError):
    """Only fixed, non-input-related failure categories may be reported."""


def check(condition, reason):
    if not condition:
        raise MeasurementError(reason)


def elapsed(start):
    return (perf_counter() - start) * 1000


def summary(values):
    return {"min": round(min(values), 2), "median": round(median(values), 2),
            "max": round(max(values), 2)}


def seed(root, originals):
    from memorystrata.operator import operate
    from memorystrata.workspace import Workspace, default_config
    from tools.measure_project import event

    def item(uid, op, **data):
        return event(uid, op, **data)

    workspace = Workspace.create(root / "source", default_config(SCOPE))
    events = []
    # Two reviewed changes, then ordinary negatives. The final original is an
    # owner-reserved receipt; it counts toward the advertised total.
    for i in range(1, originals):
        rid = f"ordinary-{i}"
        value, when = {1: ("blue", EARLY), 2: ("green", LATE)}.get(i, (None, LATE))
        anchor = "channel" if value else "unrelated"
        source = f"Synthetic row {i}: {value or 'ordinary note'}."
        events.append(item(rid, "capture", origin="fixture", edition="v1", text=source,
                           targets=[anchor]))
        choice = f"choice-{i}"
        candidates = [{"id": choice, "anchor": anchor, "when": when, "value": value,
                       "grade": "reported", "fragment": source}] if value else []
        events.append(item(f"read-{i}", "assess", receipt=rid, outcome="ok", claims=candidates))
        if value:
            events.append(item(f"confirm-{i}", "review", actor="owner", anchor=anchor,
                               when=when, reason="Checked the synthetic change.",
                               reviewed=[choice], choose=choice))
    workspace.owner("private", events, expected=0)
    captured = operate(workspace, SCOPE, {"action": "owner-intake-capture", "id": RESERVED, **DRAFT})
    check(captured.get("status") == "owner_review_pending", "seed_pending")
    return workspace, len(events) + 1


def completed_json(proc, reason):
    check(proc.returncode == 0, reason)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        raise MeasurementError(reason) from None
    check(type(result) is dict, reason)
    return result


def run_program(root, program, verb, home, *flags, request=None):
    # Each invocation measures a separate interpreter; no claim about OS disk
    # caches. The program is the zipapp built from this checkout, not a user path.
    data = json.dumps(request).encode("utf-8") if request is not None else b""
    try:
        return subprocess.run([sys.executable, "-I", str(program), "project", verb,
                               "--home", str(home), *map(str, flags)], input=data,
                              capture_output=True, cwd=root, timeout=180)
    except subprocess.TimeoutExpired:
        raise MeasurementError("subprocess_timeout") from None


def admin(workspace, action, **arguments):
    from memorystrata.operator import operate
    return operate(workspace, SCOPE, {"action": action, **arguments})


def snapshot(workspace):
    from memorystrata.client import Client
    book = workspace.broker.stores["private"].read()
    client = Client(workspace, SCOPE)
    try:
        values = tuple(client.call({"action": "read", "anchor": "channel", "day": day})
                       for day in (EARLY, LATE))
    finally:
        client.close()
    check(all(x.get("status") == "ready" for x in values)
          and tuple(x.get("value") for x in values) == ("blue", "green"), "timeline")
    view = admin(workspace, "owner-intake-view", receipt=RESERVED)
    pending = admin(workspace, "owner-intake-list").get("receipts")
    basis = admin(workspace, "owner-intake-prepare", anchor=DRAFT["anchor"], when=LATE)["basis"]
    check(view.get("source") == DRAFT["source"] and view.get("status") == "owner_review_pending"
          and pending == [{"receipt": RESERVED, "field": DRAFT["anchor"]}], "pending_review")
    return book, view, basis


def stale_authority(workspace, old_view, old_basis):
    from memorystrata.wire import Invalid, Stale

    review = {"receipt": RESERVED, "choice": "nominate",
              "reason": "Compared the preserved synthetic original."}
    try:
        admin(workspace, "owner-intake-review", ticket=old_view["ticket"], **review)
    except Invalid as exc:
        check(str(exc) == "stale owner intake review", "old_review_rejected_for_wrong_reason")
    else:
        raise MeasurementError("old_review_accepted")
    try:
        admin(workspace, "owner-intake-capture", id="old-basis", basis=old_basis, **DRAFT)
    except Stale:
        pass
    else:
        raise MeasurementError("old_basis_accepted")


def one_sample(root, program, originals, *, missing_member=False):
    from memorystrata.workspace import Workspace

    start = perf_counter()
    source, events = seed(root, originals)
    seed_ms = elapsed(start)

    verify_start = perf_counter()
    old_book, old_view, old_basis = snapshot(source)
    check(len(old_book.raw) == originals and old_book.version == events, "source_counts")
    identity, original_policy = source.identity, source.policy
    verify_ms = elapsed(verify_start)

    kit, archive, destination = (root / f for f in ("kit", "archive", "restored"))
    setup_start = perf_counter()
    opened = run_program(root, program, "admin", source.root,
                         request={"action": "kit", "path": str(kit)})
    check(completed_json(opened, "kit")["status"] == "created", "kit")
    kit_ms = elapsed(setup_start)

    start = perf_counter()
    saved = run_program(root, program, "admin", source.root, request={
        "action": "backup", "kit": str(kit), "destination": str(archive)})
    backup_ms = elapsed(start)
    result = completed_json(saved, "backup")
    check(result.get("counts") == {"private": events} and result.get("sealed") is False, "archive_counts")

    verify_start = perf_counter()
    archive_bytes = sum((archive / member).stat().st_size for member in MEMBERS)
    paused = source.change(paused=True)
    check(paused.state["paused"] and not paused.active() and not destination.exists(), "source_freeze")
    if missing_member:
        (archive / "private.bundle").rename(root / "withheld")
    verify_ms += elapsed(verify_start)

    start = perf_counter()
    restored = run_program(root, program, "restore", destination, "--kit", kit, "--archive", archive)
    restore_ms = elapsed(start)

    if missing_member:
        check(restored.returncode == 1 and not restored.stdout
              and restored.stderr.startswith(b"memorystrata: ") and not destination.exists(),
              "missing_member_not_refused")
        return {"status": "missing_member_refused", "restore_exit_code": restored.returncode}

    verify_start = perf_counter()
    report = completed_json(restored, "restore")
    check(report.get("status") == "verified_paused" and report.get("counts") == result["counts"],
          "restore_not_verified")
    copy = Workspace(destination)
    check(copy.state["paused"] and not copy.active() and copy.identity == identity
          and copy.policy != original_policy and copy.config == paused.config,
          "restore_identity_policy_or_pause")
    copy = copy.change(paused=False)
    check(copy.active() and not Workspace(source.root).active(), "single_active_copy")
    new_book, new_view, new_basis = snapshot(copy)
    check(new_book.version == events and old_book.raw == new_book.raw
          and old_book.events == new_book.events and new_view["draft"] == old_view["draft"]
          and new_view["ticket"] != old_view["ticket"] and new_basis != old_basis,
          "restored_originals_or_history")
    stale_authority(copy, old_view, old_basis)
    check(admin(copy, "owner-intake-review", receipt=RESERVED, ticket=new_view["ticket"],
                choice="nominate", reason="Compared the preserved synthetic original.").get("status")
          == "reviewed", "fresh_review")
    verify_ms += elapsed(verify_start)
    return {"archive_bytes": archive_bytes, "originals": len(new_book.raw), "events": new_book.version,
            "seed_ms": seed_ms, "kit_ms": kit_ms, "backup_ms": backup_ms,
            "restore_ms": restore_ms, "verify_ms": verify_ms}


def measure(sizes, samples):
    from tools.build_zipapp import build

    check(1 <= samples <= 10 and 1 <= len(sizes) <= 6 and len(set(sizes)) == len(sizes)
          and all(3 <= n <= 10_000 for n in sizes), "measurement_limits")
    with TemporaryDirectory(prefix="memorystrata-recovery-scale-") as name:
        root = Path(name).resolve()
        program = root / "memorystrata.pyz"
        start = perf_counter()
        build(program)
        build_ms = elapsed(start)
        groups = []
        for size in sizes:
            runs = []
            for _ in range(samples):
                with TemporaryDirectory(prefix="sample-", dir=root) as location:
                    runs.append(one_sample(Path(location), program, size))
            check({x["originals"] for x in runs} == {size} and
                  {x["events"] for x in runs} == {2 * size + 1}, "repeated_counts")
            groups.append({"originals": size, "events": runs[0]["events"], "successes": len(runs),
                           "archive_bytes": summary([x["archive_bytes"] for x in runs]),
                           "timings_ms": {k: summary([x[k] for x in runs])
                                          for k in ("seed_ms", "kit_ms", "backup_ms", "restore_ms", "verify_ms")}})
        with TemporaryDirectory(prefix="missing-member-", dir=root) as location:
            negative = one_sample(Path(location), program, 3, missing_member=True)
    return {"status": "verified", "synthetic": True, "reserved_originals_per_sample": 1,
            "includes_fresh_process_startup": True, "os_caches_cleared": False,
            "build_ms": round(build_ms, 2), "groups": groups, "negative_control": negative}


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "measurement refused: invalid_arguments\n")


def main(argv=None):
    parser = Arguments(description=__doc__)
    parser.add_argument("--originals", type=int, nargs="+", default=[103, 1000])
    parser.add_argument("--samples", type=int, default=3)
    args = parser.parse_args(argv)
    if __package__ in (None, ""):
        sys.path.insert(0, str(ROOT))
    try:
        result = measure(args.originals, args.samples)
    except MeasurementError as exc:
        print(f"measurement refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, ImportError, ValueError, TypeError, KeyError, RuntimeError, RecursionError):
        # No absolute paths, payloads, credentials, child output or tracebacks.
        print("measurement refused: unusable_synthetic_fixture", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
