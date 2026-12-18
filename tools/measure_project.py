"""Synthetic Git backlog, late rescan and warm session latency. No live input."""
import argparse
import json
from math import ceil
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


DAY = "2020-01-05"
DOMAIN = "synthetic"


def check(test, reason):
    if not test:
        raise RuntimeError(reason)


def event(uid, op, **data):
    return {"id": uid, "scope": DOMAIN, "at": "2020-02-01T00:00:00Z", "op": op, "data": data}


def verify(n, key, value, day):
    return event(f"confirm-{n}", "review", actor="owner", anchor=key, when=day,
                 reason="checked synthetic input", reviewed=[f"choice-{n}"], choose=f"choice-{n}")


def batch(count):
    events = []
    recovery = []
    for n in range(1, count+1):
        key, value, day = {1: ("channel", "A", "2020-01-01"), 102: ("channel", "B", DAY),
                           103: ("color", "blue", DAY)}.get(n, ("notes", None, DAY))
        sentence = f"row {n}: {value or 'no lasting change'}"
        receipt = f"raw-{n}"
        events.append(event(receipt, "capture", origin="fixture", edition="v1",
                            text=sentence, targets=[key]))
        claims = [{"id": f"choice-{n}", "anchor": key, "when": day, "value": value,
                   "grade": "reported", "fragment": sentence}] if value else []
        target = events
        if n == 102:
            target = recovery
            events.append(event("outage", "assess", receipt=receipt, outcome="degraded",
                                reason="test outage", retry="once available", claims=[]))
        target.append(event(f"read-{n}", "assess", receipt=receipt, outcome="ok", claims=claims))
        if value:
            target.append(verify(n, key, value, day))
    return events, recovery


def measure(fn, samples):
    times = []
    for _ in range(samples):
        start = perf_counter()
        fn()
        times.append(1000*(perf_counter()-start))
    times.sort()
    return {"median_ms": round(median(times), 2), "p95_ms": round(times[ceil(len(times)*.95)-1], 2)}


def cold_measure(root, program, samples):
    cases = (("read", {"anchor": "color"}), ("recall", {"query": "blue"}),
             ("start", {"required": ["color"]}))
    result = {}
    for op, fields in cases:
        def query():
            request = json.dumps({"action": op, "day": DAY, **fields}).encode()
            response = subprocess.run([sys.executable, "-I", program, "project", "send",
                                       "--home", root, "--scope", DOMAIN],
                                      input=request, capture_output=True, check=True, timeout=180)
            out = json.loads(response.stdout)
            if op == "read":
                check(out.get("status") == "ready" and out.get("value") == "blue", "cold read failed")
            else:
                check(out.get("status") == "selected" and
                      any(row.get("anchor") == "color" and row.get("value") == "blue" for row in out["items"]),
                      "cold navigation lost evidence")
        result[op] = measure(query, samples)
    return result


def peak_python_kib():
    try:
        import resource
    except ImportError:
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value // 1024 if sys.platform == "darwin" else value


def run(root, count, samples, *, program=None, cold_samples=0):
    from memorystrata.client import Client
    from memorystrata.git_bridge import REF, _git, archive_bytes
    from memorystrata.workspace import Workspace, default_config

    workspace = Workspace.create(root/"ledger", default_config(DOMAIN))
    journal = workspace.broker.stores["private"]
    input_events, next_events = batch(count)
    before = perf_counter()
    journal.commit(input_events, expected=0)
    ingest = perf_counter()-before
    report = journal.read().progress()
    check(report == {"head": count, "scanned": count, "pending": 1, "gaps": [102]}, "gap silently skipped")
    c = Client(Workspace(workspace.root), DOMAIN)
    try:
        def read(key):
            return c.call({"action": "read", "day": DAY, "anchor": key})
        def color():
            result = read("color")
            check(result["status"] == "ready" and result["value"] == "blue", "unrelated result blocked")
            return result

        check(read("channel") == {"status": "pending"}, "previous channel survived unprocessed input")
        pin = color()["pin"]
        warm = measure(color, samples)
        before = perf_counter()
        answers = journal.commit(next_events, expected=len(input_events))
        recover = perf_counter()-before
        check(c.call({"action": "check", "pin": pin, "day": DAY}) == {"status": "pending"},
              "old proof remained valid")
        check(read("channel")["value"] == "B", "late input failed to update")
        check(journal.commit(next_events, expected=len(input_events)) == answers, "retry changed receipt")
        book = journal.read()
        check(not book.progress()["pending"] and book.version == len(input_events+next_events)
              and not book.progress()["gaps"], "recovery duplicated events or failed")
        check(book.query(DOMAIN, "channel", "2020-01-04")["value"] == "A", "prior valid time lost")
        missing = set(range(1, count+1)) - {int(k.split("-")[1]) for k in book.raw}
        check(not missing, "original silently lost")
        oid = _git(journal.path, "rev-parse", "--verify", REF).strip().decode("ascii")
        archive_size = len(archive_bytes(journal.path, oid))
        result = {"synthetic": True, "originals": count, "events": book.version,
                  "batch_import_ms": round(1000*ingest, 2), "rescan_write_ms": round(1000*recover, 2),
                  "unrelated_read": warm, "samples": samples, "missed_receipts": len(missing),
                  "duplicate_effects": book.version-len(input_events)-len(next_events),
                  "pending_during_outage": report, "pending_after": book.progress()["pending"],
                  "git_archive_bytes": archive_size, "python_peak_kib": peak_python_kib()}
        if cold_samples:
            check(program is not None, "cold comparison requires a trusted portable program")
            result["cold_process"] = cold_measure(workspace.root, program, cold_samples)
            result["cold_samples"] = cold_samples
        return result
    finally:
        c.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--originals", type=int, default=500)
    parser.add_argument("--program", type=Path, help="trusted local portable bundle")
    parser.add_argument("--cold-samples", type=int, default=0,
                        help="independent processes per cold operation (0 or 3..10; requires --program)")
    args = parser.parse_args()
    if not 3 <= args.samples <= 100 or not 103 <= args.originals <= 10000:
        parser.error("use 103..10000 originals; 3..100 warm samples")
    if args.cold_samples and (not 3 <= args.cold_samples <= 10 or not args.program):
        parser.error("cold samples require --program and 3..10 processes per operation")
    path = args.program.resolve(strict=True) if args.program else Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(path))
    with TemporaryDirectory() as temp:
        print(json.dumps(run(Path(temp), args.originals, args.samples, program=args.program and path,
                             cold_samples=args.cold_samples), indent=2))
