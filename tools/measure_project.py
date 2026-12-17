"""Synthetic Git backlog, late rescan and warm session latency. No live input."""
import argparse
import json
from math import ceil
from pathlib import Path
from statistics import median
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


def run(root, count, samples):
    from memorystrata.client import Client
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
        return {"synthetic": True, "originals": count, "events": book.version,
                "batch_import_ms": round(1000*ingest, 2), "rescan_write_ms": round(1000*recover, 2),
                "unrelated_read": warm, "samples": samples, "missed_receipts": len(missing),
                "duplicate_effects": book.version-len(input_events)-len(next_events),
                "pending_during_outage": report, "pending_after": book.progress()["pending"]}
    finally:
        c.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--originals", type=int, default=500)
    parser.add_argument("--program", type=Path, help="trusted local portable bundle")
    args = parser.parse_args()
    if not 3 <= args.samples <= 100 or not 103 <= args.originals <= 1000:
        parser.error("use 103..1000 originals; 3..100 samples")
    path = args.program.resolve(strict=True) if args.program else Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(path))
    with TemporaryDirectory() as temp:
        print(json.dumps(run(Path(temp), args.originals, args.samples), indent=2))
