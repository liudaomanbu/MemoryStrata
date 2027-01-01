"""Freeze a local-model-only audit pass in an isolated, pre-review ledger."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import sys


def freeze(workspace, scope, *, profile, port, limit, timeout, review_undated=False):
    from memorystrata.client import Client
    from memorystrata.extraction_evidence import MODEL_RUN_FORMAT
    from memorystrata.journal import stable
    from memorystrata.wire import require, sha
    from memorystrata.worker import LocalModel, Worker
    from memorystrata.workspace import locked

    require(workspace.config["levels"] == ["private"] and
            workspace.config["scopes"] == {scope: "private"},
            "choose an independent single-scope ledger")
    trace = {}
    client = Client(workspace, scope, profile)
    try:
        model = LocalModel(client, port, timeout, review_undated=review_undated)
        worker = Worker(client, model, assessment_trace=trace)
        before, allowed = worker._snapshot()
        fresh = {rid for rid in allowed if before.queue.get(rid, {}).get("status") == "received"}
        require(fresh, "choose freshly received originals before manual processing")
        require(type(limit) is int and 1 <= limit <= 50, "invalid audit attempt budget")
        result = worker.step(min(limit, len(fresh)))
        with locked(workspace.lockfile):
            require(workspace.active(), "audit workspace changed")
            books, stamp = workspace.broker._snapshot()
            after = books["private"]
            added = after.events.keys() - before.events.keys()
            require(all(after.events.get(e) == row for e, row in before.events.items()) and
                    added == (trace.keys() - before.events.keys()) and
                    workspace.broker._current(stamp), "concurrent or unrecorded change during model run")
            model_rows = []
            for eid in sorted(added):
                ev = after.events[eid]
                if trace[eid] and ev["scope"] == scope and ev["op"] == "assess" and ev["data"]["receipt"] in fresh:
                    model_rows.append({"event": eid, "sha256": sha(stable(ev))})
            require(model_rows, "no validated results attributable to the local model")
            proof = {"format": MODEL_RUN_FORMAT, "workspace": workspace.identity, "scope": scope,
                     "snapshot": stamp["private"], "assessments": model_rows,
                     "model": client.session.profile.model, "review_undated": review_undated}
            return proof, result
    finally:
        client.close()


def main():
    p = ArgumentParser(description=__doc__)
    for key in ("program", "home", "out"):
        p.add_argument("--"+key, required=True, type=Path)
    p.add_argument("--scope", required=True)
    p.add_argument("--profile", required=True, help="existing explicitly approved local-model profile")
    p.add_argument("--port", type=int, required=True, help="the already approved loopback model port")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--review-undated", action="store_true", help="use the existing optional local review route")
    a = p.parse_args()
    try:
        sys.path.insert(0, str(a.program.resolve(strict=True)))
        from memorystrata.workspace import Workspace
        workspace = Workspace(a.home)
        output = a.out.resolve()
        if (a.out.exists() or a.out.is_symlink() or not output.parent.is_dir()
                or output == workspace.root or workspace.root in output.parents):
            raise ValueError("use a new private proof file outside the ledger")
        proof, result = freeze(workspace, a.scope, profile=a.profile, port=a.port,
                               limit=a.limit, timeout=a.timeout, review_undated=a.review_undated)
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd,"w",encoding="utf8") as dest:
            json.dump(proof,dest,indent=2)
            dest.write("\n")
        print(json.dumps({"sealed":len(proof["assessments"]), "worker_outcomes":result}))
    except (OSError, ValueError, TypeError, RuntimeError, ImportError, RecursionError):
        p.exit(1,"Model audit not sealed: verify the new private proof path, fresh isolated originals, "
                 "approved loopback profile and absence of concurrent edits. Some receipts may already have run.\n")


if __name__ == "__main__":
    main()
