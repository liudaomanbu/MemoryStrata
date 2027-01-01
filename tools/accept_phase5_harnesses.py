"""Phase 5 普通合成子集：规范指导、方言输出、层 1 与离线召回。

不是外部宿主或完整安全矩阵。本工具没有访问已有总库的入口。
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from hashlib import sha256
from importlib import import_module
from importlib.util import find_spec
from io import BytesIO
import json
from math import ceil
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


ROOT = Path(__file__).resolve().parents[1]
SCOPE = "synthetic"
DAY = "2032-01-10"
PARENT = ("tiles",)
TARGETS = ("agy", "codex", "claude-code", "dsh", "pi")
FACTS = {
    "fruit": "orange trees",
    "building": "brick wall",
    "schedule": "仅周末，检修除外。\n蓝色方块。",
}


class AcceptanceFailure(RuntimeError):
    """Diagnostic identifiers, never the input content."""


def check(condition, name):
    if not condition:
        raise AcceptanceFailure(name)


def _belongs(filename, location):
    # Works for zipimport origins too; no alternate checkout on sys.path.
    if not filename:
        return False
    actual = os.path.normcase(os.path.abspath(filename))
    expected = os.path.normcase(os.path.abspath(location))
    return actual.startswith(expected + os.sep)


def _verify_imports(location):
    for name, module in tuple(sys.modules.items()):
        if name == "memorystrata" or name.startswith("memorystrata."):
            check(_belongs(getattr(module, "__file__", None), location),
                  "different memorystrata import root")


@contextmanager
def _selected_program(program=None):
    location = ROOT if program is None else Path(program).resolve()
    if program is not None:
        check(location.suffix == ".pyz" and location.is_file(), "expected a portable pyz")
    previous = list(sys.path)
    try:
        sys.path.insert(0, str(location))
        _verify_imports(location)
        import_module("memorystrata")
        _verify_imports(location)
        yield location
        _verify_imports(location)
    finally:
        sys.path[:] = previous


def _event(uid, op, **data):
    return {"id": uid, "op": op, "scope": SCOPE, "at": "2032-01-01T00:00:00Z",
            "data": data}


def _owner_facts():
    events = []
    for key, value in FACTS.items():
        # Ordinary, explicitly fictional owner input; no host receipt or source proof.
        sentence = "Fictional owner example: " + value
        raw = _event("raw-"+key, "capture", origin="synthetic-owner",
                     edition="v1", text=sentence, targets=[key], authority=False)
        events.extend([raw, _event("read-"+key, "assess", receipt=raw["id"], outcome="ok",
                                 claims=[{"id": key, "when": "2032-01-01", "anchor": key,
                                          "grade": "direct", "direction": "for", "kind": "state",
                                          "fragment": sentence, "value": value, "replaces": []}]),
                       _event("review-"+key, "review", actor="owner", anchor=key, when="2032-01-01",
                              choose=key, reviewed=[key], reason="checked fictional example")])
    events.append(_event("task-tiles", "task", task=PARENT[0], phase="active",
                         previous=None, reason="fictional acceptance", goal="Arrange tiles"))
    return events


def _guidance(workspace):
    from memorystrata import guidance_sync as sync
    from memorystrata.skills_open import OpenGuidance

    root = sync.init_guidance(workspace.root, [SCOPE])
    for scope, folder, title in ((None, root/"global", "Global"), (SCOPE, root/"scopes"/SCOPE, "Scoped")):
        rule = "# " + title + " synthetic rule\n"
        note = title + " fictional note."
        manual = "---\nname: manual\ndescription: Fictional manual.\n---\nRead [note](references/note.md).\n"
        color = "---\nname: colors\ndescription: Fictional colors.\n---\nArrange blue tiles.\n"
        check(sync.set_rule(workspace.root, rule, scope=scope)["status"] == "updated",
              "F1 ordinary rule write")
        check(sync.add_skill(workspace.root, "manual", manual, scope=scope,
                             resources={"references/note.md": note})["status"] == "added",
              "F1 ordinary procedure skill")
        check(sync.add_skill(workspace.root, "colors", color, scope=scope,
                             kind="capability", satisfied_by=["fictional-capability"])["status"] == "added",
              "F1 ordinary capability skill")
        canonical = sync.CanonicalGuidance(workspace.root, scope)
        opened = OpenGuidance({"root": str(folder), "layout": "canonical"})
        # No fabricated model identity; ordinary disclosure with unknown concrete model.
        check(canonical.rules() == sync.read_rule(workspace.root, scope) == opened.rules() == rule,
              "F1 current rule")
        check([s["name"] for s in canonical.summaries(verified_model=None)] ==
              [s["name"] for s in opened.summaries([], None)] == ["colors", "manual"],
              "F1 ordinary catalog")
        body = canonical.load("manual")
        check(type(body) is str and "[note](references/note.md)" in body and
              body == opened.load("manual", None, None), "F1 actual ordinary skill body")
        check(canonical.load("manual", resource="references/note.md") ==
              opened.load("manual", None, "references/note.md") == note,
              "F1 actual ordinary resource")
        entry = sync.plan_skill_entry(workspace.root, scope=scope, verified_model=None)
        check(Path(entry["path"]) == folder/"skills" and entry["exclude"] == [],
              "F1 declarative unfiltered entry")
    check(sync.read_rule(workspace.root) != sync.read_rule(workspace.root, SCOPE),
          "F1 separate ordinary authored texts")
    return {"status": "passed", "scopes": 2, "physical_mappings": "not_run"}


def _budget():
    from memorystrata.layer1_cache import Budget
    # Leave room for the formatter's fixed outer notice.
    return Budget(max_lines=115, max_bytes=7800)


def _render(client):
    from memorystrata.layer1_cache import render_layer1
    return render_layer1(client, DAY, budget=_budget(), parent_tasks=PARENT)


def _rows(view):
    return [(line.split(" ", 1)[0], json.loads(line.split(" ", 1)[1]))
            for line in view["text"].splitlines()[1:]]


def _navigation(client):
    from memorystrata.layer1_cache import Budget, materialize_layer1, read_layer1_cache, render_layer1

    result = _render(client)
    check(result["status"] == "selected" and result.get("navigation_only") is True,
          "F4 render selection")
    check(result["lines"] == len(result["text"].splitlines()) <= 115 and
          result["bytes"] == len(result["text"].encode("utf-8")) <= 7800,
          "F4 exact UTF-8 and line budgets")
    rows = _rows(result)
    check([(label, row.get("anchor", row.get("task"))) for label, row in rows[:2]] ==
          [("常驻", "schedule"), ("事务路标", "tiles")],
          "F4 ordinary pinned and parent precedence")
    check(rows[0][1]["value"] == FACTS["schedule"] and
          {row["anchor"]: row["value"] for label, row in rows[2:] if label == "状态"} ==
          {key: FACTS[key] for key in ("fruit", "building")},
          "F4 complete ordinary retained values")
    narrow = render_layer1(client, DAY, parent_tasks=PARENT, budget=Budget(max_lines=3))
    check(narrow["status"] == "selected" and narrow["truncated"] is True and
          _rows(narrow) == rows[:2], "F4 ordinary whole-row budget")
    exact = render_layer1(client, DAY, parent_tasks=PARENT, budget=Budget(max_bytes=narrow["bytes"]))
    check(exact["status"] == "selected" and _rows(exact) == rows[:2], "F4 exact retained byte budget")
    check(materialize_layer1(client, DAY, budget=_budget(), parent_tasks=PARENT) ==
          {"status": "stored", "navigation_only": True}, "F4 ordinary materialization")
    check(read_layer1_cache(client, DAY, budget=_budget(), parent_tasks=PARENT) ==
          result, "F4 cache checked against current equal projection")
    return result


def _dialects(view):
    from memorystrata.harness_plugins import NOTICE, encode_startup, read_event

    result = {}
    for target in TARGETS:
        for compact in (False, True):
            payload = encode_startup(target, view["text"], compact=compact)
            expect = NOTICE + ("\nAfter compaction, revalidate the context independently." if compact else "")
            expect += "\n" + view["text"]
            if target == "agy":
                check(payload == {"injectSteps": [{"systemMessage": {"systemMessage": expect,
                                  "metadata": {"user_markdown": "MemoryStrata: navigation only"}}}]},
                      "F4 AGY output shape")
            elif target in ("codex", "claude-code"):
                check(payload == {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                  "additionalContext": expect}}, "F4 CLI hook output shape")
            else:
                check(payload == {"navigation_only": True, "context": expect},
                      "F4 internal bridge output shape")
            check(len(expect.splitlines()) <= 120 and len(expect.encode("utf-8")) <= 8192,
                  "F4 outer dialect bounds")
        result[target] = {"startup_and_compact_formatter": "passed",
                          "contract": "internal_bridge" if target in ("dsh", "pi") else "hook_output",
                          "trusted_receiver": "not_run"}
    # Actual ordinary byte reader, no event proof or original-text capture.
    raw = b'{"hookEventName":"SessionStart"}'
    check(json.loads(read_event(BytesIO(raw))) == {"hookEventName": "SessionStart"},
          "F4 bounded ordinary frame")
    return result


def _retrieval(client):
    from memorystrata.recall import Navigator, fold
    from memorystrata.semantic_sqlite import LocalEncoder, SemanticSqliteBackend

    calls = []

    def vector(text):
        calls.append(text)
        return [1.0, 0.0] if any(word in text for word in ("citrus", "orange")) else [0.0, 1.0]

    encoder = LocalEncoder("fictional-two-vector", 2, "mean", vector)
    backend = SemanticSqliteBackend(client.w, client.session, DAY, encoder)
    lexical = Navigator(client.gate)
    check(lexical.recall(client.session, SCOPE, DAY, query="orange", mode="question")["items"][0]["anchor"]
          == "fruit", "P5-5 lexical query")
    check(lexical.recall(client.session, SCOPE, DAY, query="citrus", mode="question")["items"] == [],
          "P5-5 ordinary lexical no-match")
    check(not calls, "P5-5 no encoder for lexical lookup")
    check(backend.build((SCOPE, "private")), "P5-5 local index build")
    check(set(calls) == {fold(f"{key}\n{value}") for key, value in FACTS.items()} and len(calls) == len(FACTS),
          "P5-5 current ordinary index rows")
    fused = Navigator(client.gate, semantic=backend.index())
    semantic = fused.recall(client.session, SCOPE, DAY, query="citrus", mode="question")["items"]
    check([(x["anchor"], x["value"], x["match"]) for x in semantic] ==
          [("fruit", FACTS["fruit"], "semantic")], "P5-5 deterministic synonym")
    hybrid = fused.recall(client.session, SCOPE, DAY, query="orange", mode="question")["items"]
    check(hybrid and (hybrid[0]["anchor"], hybrid[0]["value"], hybrid[0]["match"]) ==
          ("fruit", FACTS["fruit"], "hybrid"), "P5-5 lexical and vector fusion")
    return {"status": "passed", "indexed_rows": len(FACTS), "local_encoder_calls": len(calls)}


def _distribution(samples_ns):
    ordered = sorted(samples_ns)
    check(bool(ordered) and all(type(v) is int and v >= 0 for v in ordered),
          "invalid measured duration")
    return {"samples": len(ordered), "p50_ms": ordered[ceil(.50*len(ordered))-1]/1e6,
            "p95_ms": ordered[ceil(.95*len(ordered))-1]/1e6,
            "max_ms": ordered[-1]/1e6}


# Only parent-generated fictional roots are used here. No existing vault passed
# to the public runner; this is a fresh interpreter, not an IPC server/bridge.
_COLD = """
import json, os, sys
from contextlib import closing
sys.path.insert(0, sys.argv[1])
from memorystrata.workspace import Workspace
from memorystrata.client import Client
from memorystrata.layer1_cache import Budget, render_layer1
with closing(Client(Workspace(sys.argv[2]), 'synthetic')) as c:
    out = render_layer1(c, '2032-01-10', budget=Budget(max_lines=115, max_bytes=7800),
                        parent_tasks=('tiles',))
prefix = os.path.normcase(os.path.abspath(sys.argv[1])) + os.sep
for name, module in tuple(sys.modules.items()):
    if name == "memorystrata" or name.startswith("memorystrata."):
        filename = getattr(module, "__file__", None)
        if not filename or not os.path.normcase(os.path.abspath(filename)).startswith(prefix):
            sys.exit(1)
print(json.dumps(out, ensure_ascii=True))
"""


def _timings(client, expected, location, samples):
    from memorystrata.layer1_cache import read_layer1_cache

    cold, render, cache = [], [], []
    for _ in range(samples):
        start = perf_counter_ns()
        done = subprocess.run([sys.executable, "-I", "-c", _COLD, str(location), str(client.w.root)],
                              cwd=client.w.root.parent, capture_output=True, timeout=60, check=False)
        cold.append(perf_counter_ns()-start)
        check(done.returncode == 0 and json.loads(done.stdout) == expected,
              "fresh interpreter current projection")
        start = perf_counter_ns()
        value = _render(client)
        render.append(perf_counter_ns()-start)
        check(value == expected, "in-process current projection")
        start = perf_counter_ns()
        value = read_layer1_cache(client, DAY, budget=_budget(), parent_tasks=PARENT)
        cache.append(perf_counter_ns()-start)
        check(value == expected, "in-process cache current projection")
    return {
        "fresh_interpreter_render": _distribution(cold),
        "existing_client_render": _distribution(render),
        "existing_client_cache_revalidation": _distribution(cache),
        "ipc_roundtrip": None, "archive_free_fast_path": None,
        "equivalent_output_verified": True,
        "scope": "same synthetic vault/day/budget/parent, whole current view; "
                 "fresh interpreter includes imports/open/close/process overhead; OS disk cache uncontrolled; "
                 "cache includes current authoritative verification",
        "percentiles": "nearest-rank, perf_counter_ns",
    }


def _deferred():
    return {
        "F1_physical_mapping_and_unlink": "not_run: symlinks, reparse points, hardlinks, junctions and path replacement remain outside stage",
        "F1_verified_model_exclusion_and_host_config": "not_run: no asserted trusted host model or configuration write",
        "F4_trusted_event_source_and_capture": "not_run: no actual verified receiver, input extraction, invocation dedup or collection",
        "F4_full_priority_disputed_hint_and_snapshot_invalidation": "not_run: ordinary priority and whole-row budget only",
        "worktree_generation_board_device_persona": "not_run: real git worktree, guarded_handoff, late old-generation writes and joint matrix deferred",
        "P5-5_identity_mismatch": "not_run: cache identity and authorization failure probes not repeated",
        "four_stop_states_credentials_authorization": "not_run: capture_muted, workspace_paused, revoked, work_paused and credential probes deferred",
        "old_authority_and_domain_negative_matrix": "not_run: forged provenance, cross-domain, old pins/approvals and protected mounts deferred",
        "P5-2_native_ipc": "not_run: no endpoint, transport handshake, short/long connection or concurrency",
        "real_host_and_models": "not_run: no external GUI, real hook, model or business material",
        "wave2_integration": "not_run: module presence only; no additional authority or component execution",
        "F3_archive_free_complexity": "not_run: no proof of O(1)/O(delta), cache path revalidates current projection",
    }


def run_acceptance(*, program=None, samples=3):
    check(type(samples) is int and 1 <= samples <= 20, "sample count must be 1 through 20")
    with _selected_program(program) as location:
        from memorystrata.workspace import Workspace, default_config
        from memorystrata.client import Client

        with TemporaryDirectory(prefix="memorystrata-p5-synthetic-") as folder:
            cfg = default_config(SCOPE)
            cfg["navigation"] = {SCOPE: {"pinned": ["schedule"], "half_life": 4}}
            workspace = Workspace.create(Path(folder).resolve()/"vault", cfg)
            workspace.owner("private", _owner_facts(), expected=0)
            with closing(Client(workspace, SCOPE)) as client:
                guidance = _guidance(workspace)
                view = _navigation(client)
                dialects = _dialects(view)
                retrieval = _retrieval(client)
                timings = _timings(client, view, location, samples)
        # Detection is not an implicit permission to invoke the other components.
        detected = [key for key in ("anchor_extract", "local_engine", "engine_cli")
                    if find_spec("memorystrata."+key) is not None]
        return {
            "status": "ordinary_stage_passed", "complete_matrix": False, "synthetic": True,
            "real_external_harnesses": [], "model_network_calls": 0,
            "mode": "source" if program is None else "portable",
            "program_sha256": None if program is None else sha256(location.read_bytes()).hexdigest(),
            "platform": sys.platform, "python": platform.python_version(),
            "checks": {"ordinary_guidance": guidance,
                       "current_layer1": {"status": "passed", "lines": view["lines"], "bytes": view["bytes"]},
                       "dialect_formatters": dialects, "ordinary_retrieval": retrieval},
            "timings": timings, "not_run": _deferred(),
            "wave2_components_detected": detected, "wave2_components_tested": [],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program", type=Path, help="实际构建的便携 pyz；无此参数使用当前源码")
    parser.add_argument("--samples", type=int, default=3)
    args = parser.parse_args()
    try:
        report = run_acceptance(program=args.program, samples=args.samples)
    except (AcceptanceFailure, ValueError, OSError, KeyError, TypeError, IndexError,
            subprocess.SubprocessError) as exc:
        # Fixed diagnostics; no arbitrary file paths, data or subprocess output.
        failure = str(exc) if isinstance(exc, AcceptanceFailure) else type(exc).__name__
        print(json.dumps({"status": "failed", "failure": failure, "complete_matrix": False},
                         ensure_ascii=True))
        return 1
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
