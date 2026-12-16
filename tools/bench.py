"""Offline latency comparison with exportable, language-neutral workloads."""
import argparse
from pathlib import Path
import math
import platform
import sqlite3
import statistics
import sys
import time
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memorystrata import demo, storage
from memorystrata.ledger import package, replay, unpackage
from memorystrata.wire import encode


def workload(count):
    ops = demo.fixture()[:8]
    if count > 103:
        latest = demo.operation(9, 17)
        latest["resolve"] = [102]
        latest["sources"] = [
            demo.source(n, f"scale-{n}", demo.moment(17)) for n in range(104, count + 1)
        ]
        latest["scan_to"] = count
        latest["records"] = [demo.record("d","D",18,latest,"r-102")]
        for n in range(104, count + 1):
            r = demo.record(f"topic-{n}","X",16,latest,f"scale-{n}")
            r["anchor"] = f"scale.topic-{n}"
            latest["records"].append(r)
        ops.append(latest)
    return storage.from_operations(ops)


def measure(f, n):
    f()
    samples = []
    for _ in range(n):
        then = time.perf_counter_ns()
        f()
        samples.append((time.perf_counter_ns() - then) / 1e6)
    samples.sort()
    return {
        "p50_ms": round(statistics.median(samples),3),
        "p95_ms": round(samples[math.ceil(len(samples)*0.95)-1],3),
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--samples", type=int, default=15)
    p.add_argument("--sizes", type=int, nargs="+", default=[103,1000,10000])
    p.add_argument("--emit", type=Path, help="save exactly the measured input bundles into a new directory")
    a = p.parse_args(argv)
    if a.samples < 3 or any(not 103 <= n <= 10000 for n in a.sizes):
        p.error("need >=3 samples and 103..10000 sources")
    if a.emit:
        a.emit.mkdir()
    runs = []
    with TemporaryDirectory(prefix="strata-bench-") as temp:
        for i,n in enumerate(a.sizes):
            s = workload(n)
            payload = package(s)
            if a.emit:
                (a.emit / f"{n}.json").write_bytes(payload)
            db = Path(temp)/f"{i}.sqlite"
            storage.restore(db,payload)
            v = replay(s)
            def lookup(view):
                return view.query(**demo.OPTIONS,valid_at=demo.day(6))
            runs.append({
                "sources":n,
                "bytes":len(payload),
                "verify_wire":measure(lambda:unpackage(payload),a.samples),
                "sqlite_open_load_query":measure(lambda:lookup(storage.load(db)[1]),a.samples),
                "already_loaded_query":measure(lambda:lookup(v),max(100,a.samples)),
            })
    print(encode({
        "platform":platform.platform(),"python":platform.python_version(),
        "sqlite":sqlite3.sqlite_version,"samples":a.samples,
        "results":runs,"note":"Single process, warmed cache; no model or network.",
    }).decode())


if __name__ == "__main__":
    main()
