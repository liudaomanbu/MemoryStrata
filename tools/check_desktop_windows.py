"""Check the real local lifecycle in a temporary Windows-only lab, with -O."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-I", "-O", "-B"]
PROBE = """
import importlib.util
import json
from pathlib import Path
import sys

root, home = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("fixture_desktop", root / "setup.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
request = desktop.owner_commands(root, home)
saved = request("owner-intake-capture", id="synthetic-draft", anchor="building.access",
                source="The test room remains closed during a drill.",
                value="Close access during a drill.", rationale="Check the training notice")
listing = request("owner-intake-list")
if (saved.get("status") != "owner_review_pending"
        or listing.get("receipts") != [{"receipt": "synthetic-draft", "field": "building.access"}]):
    raise RuntimeError("expected a pending owner draft")
draft = request("owner-intake-view", receipt="synthetic-draft")
if draft.get("source") != "The test room remains closed during a drill.":
    raise RuntimeError("source changed")
print(json.dumps({"fixture": "owner-draft-pending"}), flush=True)
input()
try:
    request("owner-intake-review", receipt="synthetic-draft", ticket=draft["ticket"],
            choice="nominate", reason="The confirmed synthetic evacuation rule")
except ValueError:
    print(json.dumps({"fixture": "stale-session-refused"}))
else:
    raise RuntimeError("stale console unexpectedly accepted a review")
"""


FIELD_LOOKUP_PROBE = """
import importlib.util
import json
import sys
from pathlib import Path

root, home, other = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("lookup_desktop", root / "setup.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)

def require(condition):
    if not condition:
        raise RuntimeError("local field lookup acceptance failed")

def refused(call):
    try:
        call()
    except ValueError:
        return
    raise RuntimeError("bound or paused workspace unexpectedly opened")

refused(lambda: desktop.owner_commands(root, home))
desktop.manage(root, home, "enable-local")
request = desktop.owner_commands(root, home)
refused(lambda: desktop.owner_commands(other, home))
from memorystrata.git_bridge import pinned_snapshot
from memorystrata.workspace import Workspace

ledger = home / "private"
at = "2040-06-02T05:30:02Z"
before = "2040-06-02T05:30:01Z"
later = "2040-06-10T05:30:02Z"
chosen = "仅虚构房间用绿灯，储物间例外。"

def seed(ident, field, when, value, source):
    request("owner-intake-capture", id=ident, anchor=field, source=source,
            value=value, rationale="Propose the verified fictional scope.")
    view = request("owner-intake-view", receipt=ident)
    request("owner-intake-review", receipt=ident, choice="nominate",
            reason="Reviewed the complete original and scope.", ticket=view["ticket"])
    view = request("review", anchor=field, when="unknown")
    claim = next(row["id"] for row in view["claims"] if row["receipt"] == ident)
    dated = request("date-candidate", anchor=field, claim=claim, when=when, ticket=view["ticket"],
                    reason="Checked the fictional effective instant separately.")
    view = request("review", anchor=field, when=when)
    request("decide", anchor=field, when=when, choose=dated["claim"], ticket=view["ticket"],
            reason="Confirmed the exact source wording and limited scope.")
    return dated["claim"]

seed("current", "trial.channel",at,chosen,"PRIVATE_ORIGINAL_MARKER never echoed.")
seed("future", "trial.channel",later,"FUTURE_VALUE_MARKER","Separate later fictional state.")
seed("other", "trial.independent",at,"INDEPENDENT_VALUE_MARKER","Separate fictional field.")
contested = seed("conflicted", "trial.conflict",at,"CONFLICT_OLD_VALUE","Fictional disputed decision.")
request("withdraw", id="withdrawn", claims=[contested], reason="The support was withdrawn in the fixture.",
        expected=request("status")["version"])

def snapshot():
    return (pinned_snapshot(ledger / "private.git"), (ledger / "current.json").read_bytes(),
            request("owner-intake-list"))

def menu(field, when=None, *, use=None):
    use = request if use is None else use
    out, operations = [], []
    answers = iter((field,) if when is None else (field, when))
    def guarded(action, **data):
        operations.append((action,data))
        return use(action, **data)
    desktop.lookup_local_field(guarded, ask=lambda _: next(answers), show=out.append)
    row = json.loads(out[0]) if out and out[0].startswith("{") else None
    return row, out, operations

unchanged = snapshot()
row, out, operations = menu("trial.channel",at)
require(row == {"field":"trial.channel","query_time":at,"status":"ready","value":chosen,
                "valid_from":at,"valid_until":later,"timezone":"UTC"})
require(operations == [("lookup-local-field", {"anchor":"trial.channel","when":at})])
filtered = request("lookup-local-field", anchor="trial.channel", when=at)
require(not {"pin", "evidence", "review", "basis", "proof"} & filtered.keys())
require(chosen in out[0] and "not authorization to act" in out[1])
require(not any(marker in out[0] for marker in ("basis","proof","sources","review","version",
               "PRIVATE_ORIGINAL_MARKER","FUTURE_VALUE_MARKER","INDEPENDENT_VALUE_MARKER")))
require(menu("trial.channel",before)[0]["status"] == "absent")
require(menu("unknown.field",at)[0]["status"] == "absent")
require(menu("trial.independent",at)[0]["value"] == "INDEPENDENT_VALUE_MARKER")
require(menu("trial.conflict",at)[0]["status"] == "disputed")
require("value" not in menu("trial.conflict",at)[0])
precision = menu("trial.channel","2040-06-02")[0]
require(precision["status"] == "pending" and precision["reason"]=="time_precision_required"
        and "value" not in precision)
for field, when in [("",None),("trial.channel",""),("bad field",None),
                    ("trial.channel","2040-02-30"),("trial.channel","2040-06-02T05:30:02.001Z")]:
    require(not menu(field,when)[2])
require(snapshot()==unchanged)

request("owner-intake-capture", id="unresolved", anchor="trial.channel",
        source="Do not disclose this fictional pending original.", value="PENDING_VALUE_MARKER",
        rationale="The following change is not yet decided.")
pending_state = snapshot()
pending = menu("trial.channel",at)
require(pending[0]=={"field":"trial.channel","query_time":at,"status":"pending"})
require("PENDING_VALUE_MARKER" not in " ".join(pending[1]))
require(menu("trial.independent",at)[0]["value"]=="INDEPENDENT_VALUE_MARKER")
require(snapshot()==pending_state)

# Only exercise the corrected menu. Capture, nominate, date and accept are
# legitimate setup actions on this fictional fixture, not part of the lookup.
reviewed = request("owner-intake-view", receipt="unresolved")
request("owner-intake-review", receipt="unresolved", choice="nominate",
        reason="Checked the original fictional wording.", ticket=reviewed["ticket"])
undated = request("review", anchor="trial.channel", when="unknown")
nomination = next(row["id"] for row in undated["claims"] if row["receipt"]=="unresolved")

def require_guarded():
    before_lookup = snapshot()
    blocked, lines, observed = menu("trial.channel", at)
    require(blocked == {"field":"trial.channel","query_time":at,"status":"pending",
                        "reason":"verify_change"})
    require(len(observed)==1 and "PENDING_VALUE_MARKER" not in " ".join(lines)
            and chosen not in " ".join(lines))
    require(menu("trial.independent",at)[0]["value"]=="INDEPENDENT_VALUE_MARKER")
    require(snapshot()==before_lookup)

require_guarded()
dated = request("date-candidate", anchor="trial.channel", claim=nomination, when=at,
                ticket=undated["ticket"], reason="Compared the time to the fictional schedule.")
require_guarded()
decision = request("review", anchor="trial.channel", when=at)
request("decide", anchor="trial.channel", when=at, choose=dated["claim"], ticket=decision["ticket"],
        reason="Confirmed the changed fictional decision after separate review.")
approved_state = snapshot()
require(menu("trial.channel",at)[0]["value"]=="PENDING_VALUE_MARKER")
require(snapshot()==approved_state)

def old_core(action, **kw):
    raise ValueError("unsupported owner action")
require(menu("trial.channel",at,use=old_core)[0] is None)
def unusable(action, **kw):
    return {"status":"ready","value":"NEVER_SHOW","pin":"NEVER_SHOW",
            "kind":"state","timezone":"UTC","from":later,"until":None}
row, out, calls = menu("trial.channel",at,use=unusable)
require(row is None and len(calls)==1 and "NEVER_SHOW" not in " ".join(out))
def no_authority(action, **kw):
    return {"status":"denied","value":"NEVER_SHOW"}
require(menu("trial.channel",at,use=no_authority)[0] is None)
require(snapshot()==approved_state)

invis = [chr(27),chr(0x85),chr(0x202e),chr(0x2028),chr(0x2067)]
visible = desktop.field_lookup_text({"value":"安全中文"+"".join(invis)})
require("安全中文" in visible and not any(ch in visible for ch in invis))
require(all((chr(92)+f"u{ord(ch):04x}") in visible for ch in invis))

# An ordinary authorized test-fixture context change does not alter the
# policy ID or publication. The old corrected menu still refuses the query.
old = Workspace(ledger)
require(old.rotate_context(desktop.SCOPE))
now = Workspace(ledger)
require(old.policy == now.policy and old.owner_authority(desktop.SCOPE) != now.owner_authority(desktop.SCOPE))
rotated_state = snapshot()
require(rotated_state[0] == approved_state[0] and rotated_state[2] == approved_state[2])
require(menu("trial.independent",at)[0] is None and snapshot()==rotated_state)
if "INDEPENDENT_VALUE_MARKER" in " ".join(menu("trial.independent",at)[1]):
    raise RuntimeError("old lookup returned a value")
request = desktop.owner_commands(root, home)
require(menu("trial.independent",at)[0]["value"]=="INDEPENDENT_VALUE_MARKER")
require(snapshot()==rotated_state)

desktop.manage(root, home, "pause-local")
paused_tip = pinned_snapshot(ledger / "private.git")
require(menu("trial.independent",at)[0] is None)
require(pinned_snapshot(ledger / "private.git") == paused_tip)
desktop.manage(root, home,"enable-local")
require(menu("trial.independent",at)[0] is None)
require(pinned_snapshot(ledger / "private.git") == paused_tip)
print(json.dumps({"fixture":"field-lookup-read-only"}))
"""


def execute(*args, refused=False):
    result = subprocess.run([*PYTHON, *map(str, args)], capture_output=True, text=True, timeout=75)
    if (result.returncode != 0) != refused:
        raise RuntimeError(f"unexpected command result: {result.returncode} {result.stderr}")
    return result.stdout


def require(condition):
    if not condition:
        raise RuntimeError("Desktop acceptance condition failed")


def main():
    if os.name != "nt":
        raise SystemExit("Windows required")
    with TemporaryDirectory(prefix="msd-") as directory:
        lab = Path(directory).resolve()
        one, two = lab / "one.zip", lab / "two.zip"
        tool = ROOT / "tools" / "build_desktop_windows.py"
        # Run the build script with normal script imports; all installed checks use -I -O.
        for path in (one, two):
            subprocess.run([sys.executable, "-O", "-B", str(tool), str(path)], check=True, timeout=60)
        require(one.read_bytes() == two.read_bytes())
        with ZipFile(one) as archive:
            names = set(archive.namelist())
            require(names == {"MemoryStrataDesktop/" + n for n in
                              ("run.py", "setup.py", "LICENSE", "README.zh-CN.md",
                               "memorystrata.pyz", "manifest.json")})
            archive.extractall(lab / "src")
        setup = lab / "src" / "MemoryStrataDesktop" / "setup.py"
        program, other, ledger = (lab / name for name in ("app", "other", "data"))
        run = program / "run.py"
        execute(setup, "install", "--program", program)
        execute(setup, "install", "--program", program, refused=True)
        execute(setup, "install", "--program", other)
        second = lab / "other-data"
        contenders = [subprocess.Popen(
            [*PYTHON, str(setup), "init-local", "--program", str(program), "--home", str(home)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE) for home in (ledger, second)]
        for contest in contenders:
            contest.communicate(timeout=75)
        require(sum(contest.returncode == 0 for contest in contenders) == 1)
        if contenders[1].returncode == 0:
            ledger, second = second, ledger
        require(ledger.is_dir() and not second.exists())
        execute(setup, "init-local", "--program", program, "--home", second, refused=True)
        require(not second.exists())
        parked = lab / "interrupted-install"
        later = lab / "missing-parent" / "reserved-home"
        execute(setup, "install", "--program", parked)
        execute(setup, "init-local", "--program", parked, "--home", later, refused=True)
        reservation = (parked / "desktop-ledger.json").read_bytes()
        execute(setup, "init-local", "--program", parked, "--home", second, refused=True)
        require(not later.exists() and not second.exists())
        later.parent.mkdir()
        execute(setup, "init-local", "--program", parked, "--home", later)
        require((parked / "desktop-ledger.json").read_bytes() == reservation)
        require(json.loads(execute(setup, "status", "--program", parked, "--home", later))
                ["local_active"] is False)
        execute(setup, "init-local", "--program", other, "--home", second)
        # Bound program B is unaffected by uninstalling separately bound A.
        other_base = ("--program", other, "--home", second)
        require(json.loads(execute(setup, "status", *other_base))["local_active"] is False)
        base = ("--program", program, "--home", ledger)
        require(json.loads(execute(setup, "status", *base)) == {
            "local_active": False, "outbound_enabled": False})
        execute(setup, "status", "--program", other, "--home", ledger, refused=True)
        execute(setup, "status", *base, "--home", ledger, refused=True)
        execute(setup, "enable-local", *base, refused=True)
        execute(run, "console", "--home", ledger, "--home", ledger, refused=True)
        execute(run, "mcp", "--home", ledger, refused=True)
        execute(run, "console", "--home", ledger, refused=True)
        require(json.loads(execute(setup, "enable-local", *base, "--confirm-new-generation")) == {
            "local_active": True, "outbound_enabled": False})
        fixture = subprocess.Popen([*PYTHON, "-c", PROBE, str(program), str(ledger)],
                                   text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        try:
            require(json.loads(fixture.stdout.readline()) == {"fixture": "owner-draft-pending"})
            require(json.loads(execute(setup, "pause-local", *base)) == {
                "local_active": False, "outbound_enabled": False})
            execute(setup, "enable-local", *base, "--confirm-new-generation")
            stdout, stderr = fixture.communicate("\n", timeout=75)
            if fixture.returncode:
                raise RuntimeError(stderr)
            require(json.loads(stdout) == {"fixture": "stale-session-refused"})
        finally:
            if fixture.poll() is None:
                fixture.kill()
                fixture.communicate()
        def snapshot(root):
            return {p.relative_to(root).as_posix(): p.read_bytes()
                    for p in root.rglob("*") if p.is_file()}

        keep = snapshot(ledger)
        require("owner-binding.json" in keep)
        require(any(name.startswith("private/private.git/objects/") for name in keep))
        installed = snapshot(program)
        other_installed = snapshot(other)
        other_ledger = snapshot(second)
        execute(setup, "uninstall", "--program", other, "--home", ledger, refused=True)
        require(snapshot(other) == other_installed and snapshot(ledger) == keep)
        extra = program / "personal-note.txt"
        extra.write_bytes(b"Unmanaged fictional note.")
        execute(setup, "uninstall", *base, refused=True)
        require(snapshot(program) == {**installed, "personal-note.txt": b"Unmanaged fictional note."})
        require(snapshot(ledger) == keep)
        extra.unlink()
        broken = program / "README.zh-CN.md"
        broken.write_text("Altered fixture member.", encoding="ascii")
        execute(run, "console", "--home", ledger, refused=True)
        execute(setup, "uninstall", *base, refused=True)
        require(broken.read_bytes() == b"Altered fixture member." and snapshot(ledger) == keep)
        broken.write_bytes(installed[broken.name])
        execute(setup, "uninstall", *base)
        require(not program.exists() and snapshot(ledger) == keep)
        require(snapshot(other) == other_installed and snapshot(second) == other_ledger)
        require(json.loads(execute(setup, "status", *other_base))["local_active"] is False)
        require(not list(lab.glob(".memorystrata-retired-*")))
        execute(setup, "install", "--program", program)
        execute(setup, "init-local", *base, refused=True)
        execute(setup, "status", *base, refused=True)
        require(snapshot(ledger) == keep)
        lookup_program, lookup_home = lab / "lookup-program", lab / "lookup-data"
        execute(setup,"install","--program",lookup_program)
        execute(setup,"init-local","--program",lookup_program,"--home",lookup_home)
        probe = json.loads(execute("-c",FIELD_LOOKUP_PROBE,lookup_program,lookup_home,other))
        require(probe == {"fixture":"field-lookup-read-only"})
        print("Windows Desktop field lookup: read-only, guarded statuses and exact time passed")
        print("Windows Desktop: build, install, owner draft, stale session, and data-preserving uninstall passed")


if __name__ == "__main__":
    main()
