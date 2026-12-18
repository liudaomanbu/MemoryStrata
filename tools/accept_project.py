"""Run the installed read/write path outside the source tree, on temporary synthetic data."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess as sp
import sys
import tomllib
from tempfile import TemporaryDirectory
from time import perf_counter


EARLY, LATE = "2020-04-01", "2020-04-02"
KEY = "release.strategy"
PRECISE = "delivery.window"
FIRST_SECOND, NEXT_SECOND = "2020-04-04T08:10:15Z", "2020-04-04T16:20:30Z"


def check(expression, hint):
    # Keep validation active even under python -O.
    if not expression:
        raise RuntimeError(hint)


def line(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")+b"\n"


def calibration():
    """Fictitious counts; never seed an installed workspace with these numbers."""
    rows = []
    for x, y in (("A", "B"), ("B", "A")):
        rows.append({"actual": x, "role": "prior"})
        for guess in [x]*4+[y]:
            rows.append({"actual": x, "role": "train", "source": "pair", "read": guess})
    for label in ("A", "B"):
        rows.append({"actual": label, "read": label, "role": "test", "source": "pair"})
    samples = [{**r, "event": f"test-{i}", "channel": "random", "basis": "synthetic fixture"}
               for i, r in enumerate(rows)]
    cfg = {"groups": {"pair": {"axis": "joint", "conditions": "text",
                               "version": "v1", "grade": "direct"}},
           "labels": ["A", "B"], "threshold": .75, "basis": "experiment only", "mode": "joint"}
    return {"action": "publish", "anchor": "transport", "config": cfg,
            "previous": None, "batch": "p-one", "samples": samples}


class Trial:
    def __init__(self, root, program):
        self.root = root
        self.program = program
        self.work = root/"client project"
        self.work.mkdir()
        self.home = root/"test vault 项目"
        self.checks = []
        self.timings = {}
        self.decisions = 0

    def args(self, verb):
        return [sys.executable, "-I", str(self.program), "project", verb,
                "--home", str(self.home)]+([] if verb == "restore" else ["--scope", "sample"])

    def command(self, verb, request=None, *extra, fails=False):
        res = sp.run(self.args(verb)+list(extra), cwd=self.work, timeout=120, capture_output=True,
                     input=b"" if request is None else line(request))
        if fails:
            check(res.returncode == 1 and b"memorystrata: " in res.stderr and not res.stdout,
                  "a refused command must report failure without output")
            return
        check(not res.returncode, f"{verb}: {res.stderr.decode('utf-8', errors='replace')}")
        return json.loads(res.stdout)

    def admin(self, action, *, fails=False, **args):
        return self.command("admin", {"action": action, **args}, fails=fails)

    def version(self):
        return self.admin("status")["version"]

    def publish(self, *events, fails=False):
        return self.admin("submit", expected=self.version(), events=list(events), fails=fails)

    def decide(self, day, choose, *, old=None):
        args = {"anchor": KEY, "when": day}
        current = old or self.admin("review", **args)
        recorded = self.admin("decide", **args, ticket=current["ticket"], choose=choose,
                              reason="compared the original fixture", fails=old is not None)
        if old is None:
            check(recorded["status"] == "recorded", "owner confirmation missing")
            self.decisions += 1

    def connect(self):
        settings = self.command("connect")
        entry = settings["mcpServers"]["memorystrata"]
        result = sp.run(self.args("connect")+["--format", "codex"], cwd=self.work,
                        capture_output=True, timeout=90)
        check(result.returncode == 0 and tomllib.loads(result.stdout.decode("utf-8"))
              == {"mcp_servers": {"memorystrata": entry}}, "invalid TOML or config disagreement")
        self.launch = [entry["command"], *entry["args"]]
        check(Path(self.launch[0]).samefile(sys.executable) and self.launch[1:] == self.args("mcp")[1:],
              "unexpected launch configuration")
        self.checks.append("portable_json_and_toml_launch")

    def intake(self):
        original = self.root/"selected notes.md"
        original.write_bytes(b"remember 2020-04-01 packaging: local")
        selected = ["--file", str(original), "--id", "notes-v1"]
        plan = self.command("intake", None, *selected)
        check(plan["status"] == "preview" and self.version() == 0, "preview had side effects")
        receipt = self.command("intake", None, *selected, "--approve", plan["approve"])
        check(receipt["status"] == "received", "file not admitted")
        check(self.command("worker", None, "--once")["results"] == {"ok": 1}, "worker missed the original")
        check(not self.command("worker", None, "--once")["results"], "reprocessed settled receipt")
        check(self.command("send", {"action": "read", "anchor": "packaging", "day": EARLY})
              == {"status": "absent"}, "parser promoted an unverified decision")
        self.checks.append("file_admission_and_worker_rescan")

    @contextmanager
    def session(self, mcp=False):
        with sp.Popen(self.launch if mcp else self.args("serve"), cwd=self.work,
                      stdin=sp.PIPE, stdout=sp.PIPE) as p:
            number = 0

            def raw(payload, reply=True):
                p.stdin.write(line(payload))
                p.stdin.flush()
                if reply:
                    return json.loads(p.stdout.readline())

            def rpc(method, **params):
                nonlocal number
                number += 1
                frame = raw({"jsonrpc": "2.0", "method": method, "id": number, "params": params})
                check(frame["id"] == number, "out-of-order RPC reply")
                return frame["result"]

            def call(action, **args):
                if mcp:
                    block = rpc("tools/call", name="memory_"+action, arguments=args)
                    return json.loads(block["content"][0]["text"])
                return raw({"action": action, **args})

            try:
                if mcp:
                    hello = rpc("initialize", protocolVersion="2025-11-25", capabilities={},
                                clientInfo={"name": "fixture", "version": "1"})
                    check(hello["protocolVersion"] == "2025-11-25", "wrong protocol")
                    raw({"jsonrpc": "2.0", "method": "notifications/initialized"}, reply=False)
                    names = {t["name"] for t in rpc("tools/list")["tools"]}
                    check({"memory_suggest", "memory_read", "memory_check"} <= names and
                          not names.intersection({"memory_decide", "memory_submit", "memory_pause"}),
                          "bad tools boundary")
                yield call
            finally:
                p.stdin.close()
                try:
                    check(p.wait(timeout=30) == 0, "session did not exit cleanly")
                except sp.TimeoutExpired:
                    p.kill()
                    raise

    def memory(self):
        candidate = dict(id="first", anchor=KEY, day=EARLY, value="blue", text="先采用 blue，后续另议。")
        now = dict(anchor=KEY, day=LATE)
        with self.session(True) as m:
            first = m("suggest", **candidate)
            check(first["status"] == "assessed" and m("suggest", **candidate) == first, "not idempotent")
            check(m("read", **now) == {"status": "absent"}, "untested candidate leaked")
            check(not m("recall", query="blue", day=LATE)["items"], "candidate in search")
            check(self.admin("receipt", id=first["receipt"])["data"]["text"] == candidate["text"],
                  "original did not round-trip")
            self.decide(EARLY, first["claim"])
        self.checks.append("mcp_capture_candidate_review")
        with self.session() as ai:
            check(ai("decide")["status"] == "denied", "client got owner access")
            before = perf_counter()
            a = ai("read", **now)
            self.timings["read_ms"] = round((perf_counter()-before)*1000, 2)
            check(a["value"] == "blue" and a["review"] and a["confidence"] is None, "wrong manual answer")
            snap = ai("start", day=LATE, required=[KEY])["snapshot"]
            check(ai("refresh", snapshot=snap, day=LATE)["status"] == "ready", "fresh context rejected")
            pin = dict(day=LATE, pin=a["pin"])
            check(ai("check", **pin)["status"] == "ready", "fresh pin rejected")
            with self.session(True) as other:
                raw = other("capture", id="second", text="Use green from the next day.")
            check(ai("refresh", snapshot=snap, day=LATE)["status"] == "pending", "stale context passed")
            check(ai("check", **pin)["status"] == "pending", "stale pin passed")
            check(ai("read", **now) == {"status": "pending"}, "old value returned during a gap")
            ref = {"level": "private", "receipt": raw["receipt"]}
            check(ai("assess", **ref, id="down", outcome="degraded", reason="unavailable",
                     retry="after recovery", claims=[])["status"] == "degraded", "wrong gap state")
        with self.session(True) as ai:
            pending = ai("pending", level="private")["items"]
            check(len(pending) == 1 and pending[0]["receipt"] == raw["receipt"] and
                  pending[0]["status"] == "degraded" and pending[0]["untrusted"], "cannot rescan")
            proposal = dict(id="next", anchor=KEY, when=LATE, fragment="Use green",
                            value="green", grade="reported")
            check(ai("assess", **ref, id="recovered", outcome="ok",
                     claims=[proposal])["status"] == "ok", "failed to resume")
            with self.session(True) as newcomer:
                last = newcomer("read", **now)
                check(last["value"] == "blue" and last.get("action_status") == "verify_change",
                      "new session failed to preserve and flag the previous decision")
                check(newcomer("check", day=LATE, pin=last["pin"]) ==
                      {"status": "pending", "reason": "verify_change"}, "new pin wrongly cleared for use")
                check(newcomer("reflect", anchors=[KEY], day=LATE)["status"] == "pending",
                      "unresolved change lost in synthesis")
            self.checks.append("fresh_reader_change_guard")
            self.decide(LATE, "next")
            check(ai("read", **now)["value"] == "green" and
                  ai("read", anchor=KEY, day=EARLY)["value"] == "blue", "timeline lost")
            version = self.version()
            old = self.admin("review", anchor=KEY, when=LATE)
            wrong = ai("suggest", id="third", **now, text="Use amber instead", value="amber")
            self.decide(LATE, wrong["claim"], old=old)
            self.decide(LATE, wrong["claim"])
            check(ai("read", **now)["value"] == "amber", "correction not applied")
            self.admin("withdraw", id="retire", claims=[wrong["claim"]], expected=self.version(),
                       reason="fixture correction was a test entry")
            check(ai("read", **now)["status"] == "disputed", "retracted human answer silently survived")
            self.decide(LATE, "next")
            prior = self.admin("history", anchor=KEY, version=version)
            check(prior["timeline"][-1]["value"] == "green", "history changed")
            check(ai("read", **now)["value"] == "green", "reconfirmation missing")
        self.checks.extend(["freshness_gap_rescan", "dated_change_correction_withdrawal", "approval_replay"])

    def search(self):
        with self.session(True) as ai:
            required = {"required": [KEY], "day": LATE}
            check(ai("start", **required)["items"][0]["value"] == "green", "lost startup context")
            check(ai("recall", **required, budget=2)["status"] == "budget_exceeded", "silent truncation")
            self.admin("index", profile="local", day=LATE)
            before = ai("recall", day=LATE, query="green")
            files = list((self.home/"cache").glob("*.sqlite"))
            check(len(files) == 1, "no disposable index")
            files[0].unlink()
            after = ai("recall", day=LATE, query="green")
            check(after == before and after["items"][0]["evidence"], "depends on cache")
            question = ai("recall", query="Which release strategy?", mode="question", day=LATE)
            check(question["items"][0]["anchor"] == KEY and question["items"][0]["match"] == "overlap",
                  "natural question missed the approved answer")
            self.checks.append("question_navigation")
            invalid = ai("suggest", id="conditional", day=LATE, anchor="hall", qualifiers=["仅周二"],
                         text="仅周二可借东厅", value="可借东厅")
            check(invalid["status"] == "denied", "omitted qualifier passed validation")
            self.checks.append("declared_condition_preserved")
            view = ai("reflect", anchors=[KEY], day=LATE)
            check(view["status"] == "compiled" and view["citations"] == after["items"], "missing citations")
        self.checks.append("startup_budget_citations_index_removal")

    def draft(self):
        # Correct an earlier boundary without replacing the later reality.
        path = self.root/"operator.md"
        target = ("--file", str(path))
        self.command("draft", None, *target, "--anchor", KEY, "--day", EARLY)
        path.write_bytes(path.read_bytes().replace(b"\nblue\n", b"\nnavy\n"))
        opts = [*target, "--reason", "transcription"]
        plan = self.command("draft", None, *opts)
        check(plan["before"] == "blue" and plan["after"] == "navy" and plan["until"] == LATE,
              "wrong draft boundary")
        opts.extend(["--approve", plan["approve"]])
        with self.session(True) as ai:
            check(ai("read", day=EARLY, anchor=KEY)["value"] == "blue", "unapproved edit escaped")
            check(self.command("draft", None, *opts)["status"] == "recorded", "draft not published")
            self.decisions += 1
            check(self.command("draft", None, *opts)["status"] == "already_recorded", "draft duplicated")
            check(ai("read", day=EARLY, anchor=KEY)["value"] == "navy", "draft not visible")
            check(ai("read", day=LATE, anchor=KEY)["value"] == "green", "future boundary lost")
        self.checks.append("owner_markdown_correction")

    def tasks(self):
        args = {"task": "switch", "level": "private"}
        note = {"goal": "verify switch", "next": "run tests", "ruled_out": "stale docs",
                "constraints": "offline", "pointers": "green was accepted"}

        def state(uid, phase, prev=None, **extra):
            return {"id": uid, "op": "task", "data": {"task": "switch", "phase": phase,
                    "reason": "synthetic", "previous": prev, **extra}}

        self.publish(state("begin", "active", goal="verify switch", requirements={KEY: "green"}))
        with self.session() as ai:
            mark = ai("handoff", **args, content=note)
            check(mark["status"] == "ready", "checkpoint was not written")
        self.publish(state("stop", "paused", "begin"))
        with self.session(True) as ai:
            check(ai("handoff", **args)["content"] == note, "lost active checkpoint")
            self.publish(state("partial", "completed", "stop"), fails=True)
            self.publish(state("done", "completed", "stop", confirm=True))
            check(ai("tasks", **args, day=LATE)["items"][0]["effective_phase"] == "completed", "task open")
        check(not list((self.home/"work").iterdir()), "checkpoint retained")
        self.checks.append("task_handoff_pause_confirm")

    def confidence(self):
        def apply_plan(plan, expected):
            path = self.root/"operator plan.json"
            path.write_bytes(line(plan))
            preview = self.command("calibrate", None, "--plan", str(path))
            check(preview["status"] == "preview", "missing operator preview")
            result = self.command("calibrate", None, "--plan", str(path), "--approve", preview["approve"])
            check(result["status"] == expected, "calibration or channel was not recorded")
            return preview

        plan = calibration()
        report = apply_plan(plan, "published")
        check(report["tests"]["test"]["random"]["n"] == 2, "testing role missing")
        apply_plan({"action": "bind", "anchor": "transport", "model": "v1",
                    "profile": "measured", "source": "pair"}, "bound")
        entry = self.command("connect", None, "--profile", "measured")["mcpServers"]["memorystrata"]
        ordinary = self.launch
        self.launch = [entry["command"], *entry["args"]]
        with self.session(True) as ai:
            now = dict(anchor="transport", day=LATE)
            ai("suggest", id="measurement", **now, text="Transport A", value="A", grade="direct")
            answer = ai("read", **now)
            check(answer["value"] == "A" and answer["confidence"] == .8 and answer["review"] is None,
                  "expected synthetic auto-publication")
            self.publish({"id": "calibrated-task-first", "op": "task", "data": {
                "task": "verify-transport", "phase": "active", "previous": None,
                "reason": "verify the calibrated result", "goal": "check fixture transport",
                "requirements": {"transport": "A"}}})
            self.publish({"id": "calibrated-task-done", "op": "task", "data": {
                "task": "verify-transport", "phase": "completed", "previous": "calibrated-task-first",
                "reason": "verified the current synthetic result", "confirm": True}})
            options = {"level": "private", "task": "verify-transport", "day": LATE}
            check(ai("tasks", **options)["items"][0]["effective_phase"] == "completed",
                  "initial task acceptance was not recorded")
            plan.update(batch="p-two", previous="p-one")
            plan["config"]["threshold"] = .95
            affected = apply_plan(plan, "published")["recalculated"]
            check(affected[0]["next"] == "candidate", "operator not warned about a demotion")
            check(ai("read", **now)["status"] == "absent", "stale computed answer")
            changed = ai("tasks", **options)["items"][0]
            check(changed["effective_phase"] == "awaiting_evidence" and changed["missing"] == ["transport"],
                  "calibration invalidation failed to reach the completed task")
            check(ai("read", anchor=KEY, day=LATE)["value"] == "green", "unrelated decision changed")
        self.launch = ordinary
        self.checks.append("calibrated_promotion_and_recompute")

    def review_backlog(self):
        """Preserve imported originals; resolve dates and values in separate reviews."""
        source = self.root/"change original.md"
        note = self.root/"independent note.txt"
        passage = "Change to cyan only after the area has been checked."
        fixtures = {source: passage.encode(), note: b"Unrelated test log with no lasting change."}
        for f, data in fixtures.items():
            f.write_bytes(data)
        manifest = self.root/"checked selection.json"
        selection = [{"id": "checked-change", "path": str(source), "targets": [KEY]},
                     {"id": "test-note", "path": str(note)}]
        manifest.write_bytes(line({"files": selection}))
        opts = ("--manifest", str(manifest))
        start = self.version()
        preview = self.command("intake-batch", None, *opts)
        check(preview["status"] == "preview" and self.version() == start, "batch preview wrote data")
        note.write_bytes(b"Content changed after preview.")
        self.command("intake-batch", None, *opts, "--approve", preview["approve"], fails=True)
        check(self.version() == start, "a stale source partly entered the batch")
        note.write_bytes(fixtures[note])
        publish = (*opts, "--approve", preview["approve"])
        first = self.command("intake-batch", None, *publish)
        check(first == self.command("intake-batch", None, *publish)
              and self.version() == start + 2, "batch did not bind both sources or duplicate on retry")
        change, ordinary = first["receipts"]
        acquired = "2020-04-03"
        query = {"anchor": KEY, "day": acquired}
        with self.session(True) as ai:
            check(ai("read", **query)["status"] == "pending", "incomplete import was not guarded")
            for rid, uid, claims in ((ordinary, "note-empty", []), (change, "change-date-unknown", [
                    {"id": "change-unknown", "anchor": KEY, "when": "unknown", "fragment": passage,
                     "value": passage, "grade": "reported", "qualifiers": ["only after the area has been checked"]},
                    ])):
                check(ai("assess", level="private", id=uid, receipt=rid, outcome="ok",
                         claims=claims)["status"] == "ok", "original could not be processed")
            old = ai("read", **query)
            check(old["value"] == "green" and old.get("action_status") == "verify_change" and
                  ai("check", pin=old["pin"], day=acquired)["reason"] == "verify_change",
                  "unknown date permitted the old value to drive new work")
        draft = self.admin("review", anchor=KEY, when="unknown")
        dated = self.admin("date-candidate", anchor=KEY, claim="change-unknown", when=acquired,
                           ticket=draft["ticket"], reason="compared a separate synthetic effective-date record")
        check(dated["status"] == "dated_candidate" and
              self.admin("receipt", id=change)["data"]["text"] == passage,
              "date review rewrote or dropped the original")
        with self.session(True) as next_client:
            check(next_client("read", **query)["value"] == "green", "date review approved the value")
            self.decide(acquired, dated["claim"])
            adopted = next_client("read", **query)
            check(adopted["value"] == passage and
                  next_client("check", pin=adopted["pin"], day=acquired)["status"] == "ready" and
                  next_client("read", anchor=KEY, day=LATE)["value"] == "green",
                  "reviewed qualified value not available or history moved")
        check(all(path.read_bytes() == data for path, data in fixtures.items()), "selected source was modified")
        self.checks.extend(["selected_batch_atomic_and_read_only", "unknown_date_value_review_cross_session"])

    def precise_history(self):
        """Verify real-time ordering and a separate observation cutoff."""
        def add(index, when, value):
            excerpt = f"Effective {when}: {value}."
            rid, cid = f"timed-source-{index}", f"timed-claim-{index}"
            self.publish(
                {"id":rid, "op":"capture", "data":{
                 "origin":"checked-fixture", "edition":"v1", "text":excerpt, "targets":[PRECISE]}},
                {"id":f"timed-assess-{index}", "op":"assess", "data":{
                 "receipt":rid, "outcome":"ok", "claims":[{"id":cid,"anchor":PRECISE,"when":when,
                   "fragment":excerpt,"value":value,"grade":"reported"}]}})
            return cid

        def confirm(when, cid):
            draft = self.admin("review", anchor=PRECISE, when=when)
            result = self.admin("decide", anchor=PRECISE, when=when, choose=cid,
                                ticket=draft["ticket"], reason="verified synthetic time and value")
            check(result["status"] == "recorded", "precise decision not recorded")
            self.decisions += 1
            return self.admin("receipt", id=result["decision"])["at"]

        previous = add(1, FIRST_SECOND, "morning window")
        known = confirm(FIRST_SECOND, previous)
        with self.session(True) as earlier:
            remembered = earlier("read", anchor=PRECISE, day=NEXT_SECOND)
            check(remembered["value"] == "morning window", "historical state was unavailable")
            check(earlier("read", anchor=PRECISE, day=NEXT_SECOND[:10])
                  == {"status": "pending", "reason": "time_precision_required"}, "coarse date guessed an hour")
            replacement = add(2, NEXT_SECOND, "evening window")
            check(earlier("check", day=NEXT_SECOND, pin=remembered["pin"])["status"] == "pending",
                  "late evidence left a usable old pin")
            check(earlier("read", anchor=PRECISE, day=NEXT_SECOND)["action_status"] == "verify_change",
                  "the unconfirmed same-day change was usable")
        confirm(NEXT_SECOND, replacement)
        with self.session(True) as later:
            before = later("read", anchor=PRECISE, day="2020-04-04T16:20:29Z")
            after = later("read", anchor=PRECISE, day=NEXT_SECOND)
            frozen = later("read", anchor=PRECISE, day=NEXT_SECOND, known_at=known)
            check(before["value"] == "morning window" and before["until"] == NEXT_SECOND
                  and after["value"] == "evening window", "same-day effective transition changed")
            check(frozen["value"] == "morning window" and "pin" not in frozen,
                  "later evidence silently rewrote previous knowledge or issued an action pin")
        self.checks.append("exact_effective_second_and_separate_knowledge")

    def recovery(self):
        kit, archive = str(self.root/"key"), str(self.root/"archive")
        self.admin("kit", path=kit)
        before = self.admin("backup", kit=kit, destination=archive)
        with self.session(True) as ai:
            pin = ai("read", anchor=KEY, day=LATE)["pin"]
            control = self.admin("pause", policy=self.admin("config")["policy"])
            check(control["paused"] and ai("check", pin=pin, day=LATE)["status"] == "denied",
                  "revoked access still valid")
        self.home = self.root/"restored"
        start = perf_counter()
        restored = self.command("restore", None, "--kit", kit, "--archive", archive)
        self.timings["restore_ms"] = round((perf_counter()-start)*1000, 2)
        check(restored["status"] == "verified_paused" and restored["counts"] == before["counts"],
              "restore not verified")
        cfg = self.admin("config")
        check(cfg["paused"], "restored workspace allowed automatic use")
        self.admin("resume", policy=cfg["policy"])
        answer = self.command("send", {"action": "read", "anchor": KEY, "day": LATE})
        check(answer["value"] == "green", "restored conclusion wrong")
        check(self.command("send", {"action": "read", "anchor": KEY, "day": EARLY})["value"] == "navy",
              "lost reviewed Markdown correction")
        first = self.command("send", {"action":"read","anchor":PRECISE,"day":FIRST_SECOND})
        next_value = self.command("send", {"action":"read","anchor":PRECISE,"day":NEXT_SECOND})
        check(first["value"] == "morning window" and next_value["value"] == "evening window",
              "the restored exact effective timeline changed")
        self.checks.append("revoke_backup_paused_restore_resume")

    def run(self):
        fixture = self.work/"README.md"
        contents = b"# Independent synthetic project\n"
        fixture.write_bytes(contents)
        start = perf_counter()
        created = self.command("init")
        check(created["authority"] == "markdown-git" and created["scopes"] == ["sample"], "wrong source")
        self.connect()
        self.intake()
        self.memory()
        self.search()
        self.draft()
        self.tasks()
        self.confidence()
        self.review_backlog()
        self.precise_history()
        self.recovery()
        check(list(self.work.iterdir()) == [fixture] and fixture.read_bytes() == contents, "project was modified")
        self.checks.append("business_project_unchanged")
        result = self.admin("status")
        check(not result["progress"]["gaps"], "unprocessed receipt")
        return {"result": "passed", "synthetic": True, "checks": self.checks, "source": result["authority"],
                "fixture_events": result["version"], "manual_decisions": self.decisions, "model_calls": 0,
                "unsettled_receipts": len(result["progress"]["gaps"]), **self.timings,
                "elapsed_ms": round((perf_counter()-start)*1000, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program", type=Path, help="trusted local memorystrata.pyz; otherwise build from checkout")
    program = parser.parse_args().program
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if program:
            program = program.resolve(strict=True)
        else:
            program = root/"memorystrata.pyz"
            sp.run([sys.executable, "-I", str(Path(__file__).with_name("build_zipapp.py")), str(program)],
                   check=True, timeout=60)
        report = Trial(root, program).run()
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
