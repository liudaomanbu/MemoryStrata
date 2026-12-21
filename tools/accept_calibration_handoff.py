"""Exercise calibration and task continuity through installed, offline stdio."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from threading import Timer

SOURCE = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(SOURCE))

try:
    from tools.accept_project import KEY, LATE, Trial, calibration, check, line
except ImportError:
    print("Synthetic calibration handoff check failed.", file=sys.stderr)
    raise SystemExit(1) from None


ANCHOR = "transport"
TASK = {"level": "private", "task": "trial-delivery"}
NOTE = {
    "goal": "Finish the fictional delivery check", "next": "Revalidate option A before any action",
    "ruled_out": "Assuming the previous decision is still current",
    "constraints": "Only this synthetic fixture", "pointers": "Option A was previously usable",
}
STEPS = (
    "a_verified_and_checkpointed", "owner_previewed_and_demoted", "a_previous_pin_not_ready",
    "b_checkpoint_without_old_authority", "live_control_pin_is_session_bound",
    "unrelated_manual_control_ready",
    "completion_refused_without_writes", "confirmed_evidence_allows_completion",
    "unbound_channel_stays_unconfirmed",
)


@contextmanager
def session(trial, profile):
    """Open a fresh installed process and never forward its output to callers."""
    entry = trial.command("connect", None, "--profile", profile)["mcpServers"]["memorystrata"]
    args = trial.args("mcp") + ([] if profile == "local" else ["--profile", profile])
    check(Path(entry["command"]).samefile(sys.executable) and entry["args"] == args[1:],
          "unexpected installed launch configuration")
    with sp.Popen(args, cwd=trial.work, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL) as process:
        next_id = 0

        def write(frame):
            process.stdin.write(line({"jsonrpc": "2.0", **frame}))
            process.stdin.flush()

        def rpc(method, **params):
            nonlocal next_id
            next_id += 1
            write({"id": next_id, "method": method, "params": params})
            watchdog = Timer(15, process.kill)
            watchdog.start()
            try:
                reply = json.loads(process.stdout.readline(1048577))
            finally:
                watchdog.cancel()
                watchdog.join()
            check(reply.get("id") == next_id and "result" in reply, "invalid fixture RPC response")
            return reply["result"]

        def call(action, **arguments):
            reply = rpc("tools/call", name="memory_" + action, arguments=arguments)
            return json.loads(reply["content"][0]["text"])

        try:
            hello = rpc("initialize", protocolVersion="2025-11-25", capabilities={},
                        clientInfo={"name": "synthetic-handoff", "version": "1"})
            check(hello["protocolVersion"] == "2025-11-25", "unexpected MCP protocol")
            write({"method": "notifications/initialized"})
            declared = {t["name"] for t in rpc("tools/list")["tools"]}
            check({"memory_handoff", "memory_read", "memory_check", "memory_tasks"} <= declared,
                  "missing fixture MCP tool")
            yield call
        finally:
            process.stdin.close()
            try:
                check(process.wait(timeout=15) == 0, "fixture process did not exit normally")
            except sp.TimeoutExpired:
                process.kill()
                process.wait()
                raise


def apply_calibration(trial, plan, expected):
    path = trial.root / "synthetic-calibration.json"
    path.write_bytes(line(plan))
    preview = trial.command("calibrate", None, "--plan", str(path))
    check(preview["status"] == "preview", "operator preview not returned")
    applied = trial.command("calibrate", None, "--plan", str(path), "--approve", preview["approve"])
    check(applied["status"] == expected, "operator action not confirmed")
    return preview


def ordinary_fixture(root, program):
    root.mkdir()
    trial = Trial(root, program)
    trial.command("init")
    plan = calibration()
    apply_calibration(trial, plan, "published")
    apply_calibration(trial, {"action": "bind", "anchor": ANCHOR, "model": "v1",
                             "profile": "measured", "source": "pair"}, "bound")
    return trial, plan


def published_ref(trial):
    repo = trial.home / "private.git"
    return sp.run(["git", "--git-dir", str(repo), "rev-parse", "--verify", "refs/heads/published"],
                  cwd=trial.root, capture_output=True, timeout=15, check=True).stdout.strip()


def need_pin_status(call, pin, status, marker):
    check(call("check", day=LATE, pin=pin) == {"status": status}, marker)


def need_ready(call, answer, value, marker):
    check(answer["status"] == "ready" and answer["value"] == value and answer.get("pin"), marker)
    need_pin_status(call, answer["pin"], "ready", marker)


def need_unavailable(answer, marker):
    check(answer["status"] in ("absent", "pending") and
          not {"value", "pin", "action_pin"}.intersection(answer), marker)


def no_completion_write(trial, event):
    before = published_ref(trial), trial.version()
    request = {"action": "submit", "expected": before[1], "events": [event]}
    result = sp.run(trial.args("admin"), cwd=trial.work, timeout=60, input=line(request),
                    capture_output=True)
    check(result.returncode == 1 and not result.stdout and
          result.stderr.splitlines() == [b"memorystrata: acceptance criteria not met"],
          "fixture did not report the expected evidence rejection")
    check(before == (published_ref(trial), trial.version()), "refused completion changed publication")


def run_trial(root, program):
    trial, plan = ordinary_fixture(root / "calibrated", program)
    raw = {"anchor": ANCHOR, "day": LATE, "text": "Synthetic transport option A",
           "value": "A", "grade": "direct"}
    boundary = {"anchor": ANCHOR, "day": LATE}
    options = {**TASK, "day": LATE}
    begin = {"id": "start-delivery", "op": "task", "data": {
        "task": TASK["task"], "phase": "active", "previous": None, "goal": NOTE["goal"],
        "requirements": {ANCHOR: "A"}, "reason": "Start the synthetic delivery check"}}
    finish = {"id": "finish-delivery", "op": "task", "data": {
        "task": TASK["task"], "phase": "completed", "previous": begin["id"],
        "reason": "Verify all synthetic acceptance conditions", "confirm": True}}

    done = []
    with session(trial, "measured") as a:
        manual = a("suggest", id="unrelated-control", anchor=KEY, day=LATE,
                   text="Synthetic marker green", value="green")
        trial.decide(LATE, manual["claim"])
        need_ready(a, a("read", anchor=KEY, day=LATE), "green", "initial manual control absent")
        suggestion = a("suggest", id="measured-input", **raw)
        trial.publish(begin)
        answer = a("read", **boundary)
        need_ready(a, answer, "A", "A could not verify the initial decision")
        check(answer.get("confidence") == .8 and answer.get("review") is None,
              "the starting value was not produced by calibration")

        first = a("tasks", **options)["items"]
        check(len(first) == 1 and first[0]["effective_phase"] == "active" and not first[0]["missing"],
              "active task not tied to its initial evidence")
        checkpoint = a("handoff", **TASK, content=NOTE)
        check(checkpoint.get("status") == "ready" and checkpoint.get("content") == NOTE,
              "A did not create the checkpoint")
        need_ready(a, answer, "A", "A no longer held a usable pin before recalibration")
        done.append(STEPS[0])

        plan.update(batch="p-two", previous="p-one")
        plan["config"]["threshold"] = .95
        old_ref = published_ref(trial)
        preview = apply_calibration(trial, plan, "published")
        check(len(preview["recalculated"]) == 1 and preview["recalculated"][0]["next"] == "candidate",
              "the owner did not preview the expected demotion")
        check(old_ref != published_ref(trial), "approved calibration did not publish")
        done.append(STEPS[1])
        need_pin_status(a, answer["pin"], "pending", "A's previous-version pin was not pending")
        need_unavailable(a("read", **boundary), "A still received an actionable calibrated value")
        done.append(STEPS[2])

        current_control = a("read", anchor=KEY, day=LATE)
        need_ready(a, current_control, "green", "A could not verify the unaffected manual field")

        # A remains live; B does not exist until after the confirmed change.
        with session(trial, "measured") as b:
            resumed = b("handoff", **TASK)
            check(resumed == checkpoint and resumed["content"] == NOTE,
                  "B did not reopen the same named checkpoint")
            check(not {"pin", "approval", "confirmation", "action_pin"}.intersection(resumed)
                  and answer["pin"] not in json.dumps(resumed), "checkpoint carried a use credential")
            need_pin_status(b, answer["pin"], "denied", "B did not reject A's previous pin")
            need_unavailable(b("read", **boundary), "B obtained an actionable former value")
            task = b("tasks", **options)["items"]
            check(len(task) == 1 and task[0]["effective_phase"] not in ("completed", "dropped")
                  and task[0]["missing"] == [ANCHOR], "task did not expose missing current evidence")
            done.append(STEPS[3])
            need_pin_status(b, current_control["pin"], "denied", "B did not reject A's current control pin")
            need_pin_status(a, current_control["pin"], "ready", "A's current control pin stopped working")
            done.append(STEPS[4])
            b_control = b("read", anchor=KEY, day=LATE)
            need_ready(b, b_control, "green", "B could not check its own manual control")
            check(b_control["pin"] != current_control["pin"], "independent control pins were not distinct")
            done.append(STEPS[5])

            no_completion_write(trial, finish)
            check(b("handoff", **TASK) == checkpoint, "refused completion changed the checkpoint")
            done.append(STEPS[6])

            # Comparator: confirm the candidate via the normal owner workflow.
            review = trial.admin("review", anchor=ANCHOR, when=LATE)
            approval = trial.admin("decide", anchor=ANCHOR, when=LATE, choose=suggestion["claim"],
                                   ticket=review["ticket"], reason="Confirmed the fictional original")
            check(approval["status"] == "recorded", "positive comparator was not confirmed")
            fresh = b("read", **boundary)
            need_ready(b, fresh, "A", "new owner-confirmed evidence was not usable")
            check(fresh["pin"] != answer["pin"], "new evidence reused an old pin")
            before_positive = published_ref(trial)
            trial.publish(finish)
            finished = b("tasks", **options)["items"]
            check(published_ref(trial) != before_positive and len(finished) == 1 and
                  finished[0]["effective_phase"] == "completed", "satisfied task did not complete")
            done.append(STEPS[7])

    # Same input and initial calibration; a separately initialized ordinary
    # profile is not the bound channel. Do not infer this after the demotion.
    ordinary, _ = ordinary_fixture(root / "unbound", program)
    with session(ordinary, "local") as witness:
        claim = witness("suggest", id="ordinary-input", **raw)
        check(claim.get("status") == "assessed", "unbound positive control did not submit")
        need_unavailable(witness("read", **boundary), "unbound channel auto-published a value")
    done.append(STEPS[8])
    return tuple(done)


def run_fresh():
    with TemporaryDirectory(prefix="synthetic-calibration-handoff-") as folder:
        root = Path(folder).resolve()
        program = root / "memorystrata.pyz"
        sp.run([sys.executable, "-I", str(SOURCE / "tools" / "build_zipapp.py"), str(program)],
               cwd=root, timeout=60, capture_output=True, check=True)
        return run_trial(root, program)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        print("Only the built-in synthetic scenario is supported; no arguments accepted.", file=sys.stderr)
        return 2
    try:
        check(run_fresh() == STEPS, "incomplete synthetic verification")
    except Exception:
        # Child errors and malformed records may contain paths or other details.
        # Report only a fixed diagnosis, never their payloads or tracebacks.
        print("Synthetic calibration handoff check failed.", file=sys.stderr)
        return 1
    print(json.dumps({"result": "passed", "synthetic": True, "offline": True,
                      "checks": list(STEPS), "model_calls": 0}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
