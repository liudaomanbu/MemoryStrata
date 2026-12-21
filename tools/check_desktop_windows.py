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


NOMINATION_PROBE = """
import json
import sys
import importlib.util
from pathlib import Path

root, home = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("nomination_desktop", root / "setup.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
request = desktop.owner_commands(root, home)
from memorystrata.git_bridge import pinned_snapshot
from memorystrata.workspace import Workspace

field = "fictional.channel"
day = "2040-06-02"
before_day = "2040-06-01"
rejected = "Protected review unavailable"

def require(condition):
    if not condition:
        raise RuntimeError("local nomination acceptance failed")

def head():
    return pinned_snapshot(home / "private" / "private.git")

def nominate(name, color):
    value = "Use "+color+" only in the fictional room."
    request("owner-intake-capture", id=name, anchor=field, source=value,
            value=value, rationale="Keep the stated scope.")
    draft = request("owner-intake-view", receipt=name)
    request("owner-intake-review", receipt=name, choice="nominate",
            reason="Compared the wording to the original fictional notice.", ticket=draft["ticket"])

def menu(answers, *, action=request, before_answer=None):
    lines = []
    values = iter(answers)
    def ask(prompt):
        if before_answer is not None:
            before_answer(prompt)
        return next(values)
    desktop.review_owner_nomination(action, ask=ask, show=lines.append)
    return lines

nominate("first", "cedar")
baseline = head()
require(menu([""])[0].startswith("1. verify date:"))
require(head() == baseline)
try:
    request("review", anchor=field, when="unknown", owner_nomination=True)
except ValueError as exc:
    if str(exc) != "unexpected or missing fields":
        raise
    require(any(line.startswith(rejected) for line in menu(["1"])))
    require(head() == baseline)
    print(json.dumps({"fixture":"old-core-refuses-menu-4"}))
    raise SystemExit(0)

date = ["1","1",day,"Checked the fictional date.","RECORD DATE"]
decision = ["1","1","Compared the fictional source again.","CONFIRM DECISION"]
require(head() == baseline)
menu(["1","1",""])
menu([*date[:-1], ""])
require(head() == baseline)

def reject_wrong_original(action, **data):
    if action == "receipt":
        return {"id":data["id"], "scope":desktop.SCOPE, "op":"capture",
                "data":{"text":"An unrelated fictional original.", "owner_review":{},
                        "targets":["another.field"]}}
    return request(action, **data)
require(any(line.startswith(rejected) for line in menu(["1"], action=reject_wrong_original)))
require(head() == baseline)

def rotate_before_confirmation(prompt):
    if prompt == "Type RECORD DATE: ":
        require(Workspace(home / "private").rotate_context(desktop.SCOPE))
require(any(line.startswith(rejected) for line in menu(date, before_answer=rotate_before_confirmation)))
require(head() == baseline)

def pause_before_confirmation(prompt):
    if prompt == "Type RECORD DATE: ":
        desktop.manage(root, home, "pause-local")
require(any(line.startswith(rejected) for line in menu(date, before_answer=pause_before_confirmation)))
require(head() == baseline)
desktop.manage(root, home, "enable-local")
request = desktop.owner_commands(root, home)
require(any("Date recorded as pending review" in line for line in menu(date, action=request)))
after_date = head()
require(after_date[0] != baseline[0])
w = Workspace(home / "private")
require(w.broker.stores["private"].read().query(desktop.SCOPE, field, day)["status"] != "ready")

competing = []
def different_version(prompt):
    if prompt == "Type CONFIRM DECISION: ":
        request("owner-intake-capture", id="another", anchor="another.field",
                source="Unrelated fictional draft.", value="Keep separate.",
                rationale="An independent item remains pending.")
        competing.append(head())
require(any(line.startswith(rejected) for line in menu(decision, action=request,before_answer=different_version)))
require(len(competing)==1 and head() == competing[0])
menu([*decision[:-1], ""],action=request)
require(head() == competing[0])

def submitted_response_is_unknown(action, **data):
    if action == "decide":
        result = request(action, **data)
        require(result["status"]=="recorded")
        raise RuntimeError("isolated fixture response lost")
    return request(action, **data)

require(any(line.startswith(rejected) for line in menu(decision, action=submitted_response_is_unknown)))
after_first = head()
require(after_first[1]["history"][:-1] == competing[0][1]["history"])
require(any("No review slots" in line for line in menu([], action=request)))
require(head() == after_first)

from memorystrata.client import Client
ordinary = Client(Workspace(home / "private"), desktop.SCOPE)
try:
    reply = ordinary.call({"action":"suggest", "anchor":field, "id":"ordinary",
                           "value":"Use elm in the fictional room.", "text":"Use elm in the fictional room.",
                           "day":day})
    require(reply["status"]=="assessed")
finally:
    ordinary.close()
ordinary_tip = head()
require(any(line.startswith(rejected) for line in menu(["1"], action=request)))
require(head() == ordinary_tip)

nominate("replacement", "maple")
menu(date, action=request)
before_correction = head()
cued = menu(["1",""],action=request)
require(any("Previous decision" in line and "cedar" in line for line in cued))
require(any("maple" in line and line.startswith("1.") for line in cued))
require(head()==before_correction)
menu(decision,action=request)
book = Workspace(home / "private").broker.stores["private"].read()
require(book.query(desktop.SCOPE, field, day)["value"] == "Use maple only in the fictional room.")
require(book.query(desktop.SCOPE, field, before_day)["status"] != "ready")
require(book.query(desktop.SCOPE, "another.field", day)["status"] == "pending")
# Two legitimate receipts of the same field are never interchangeable.
field = "fictional.two-sources"
def chinese_nominate(rid, text):
    request("owner-intake-capture", id=rid, anchor=field, source=text,
            value=text, rationale="保留合成场景的例外")
    view = request("owner-intake-view", receipt=rid)
    request("owner-intake-review", receipt=rid, choice="nominate",
            reason="核对合成原件与例外后提名", ticket=view["ticket"])

chinese_nominate("sample-a", "仅虚构房间允许松木，储物间例外。")
chinese_nominate("sample-b", "仅虚构房间允许枫木，休息区例外。")
undated = request("review", anchor=field, when="unknown", owner_nomination=True)
choices = [row for row in undated["claims"] if row["id"] in undated["eligible"]]
require(len(choices)==2)
pick1, pick2 = choices
def slot(when):
    return str(desktop.nomination_slots(request).index((field,when))+1)
date_two = [slot("unknown"),"2",day,"核对第二项的合成生效日期","RECORD DATE"]
before_dual = head()
def wrong_capture(action, **data):
    if action == "receipt" and data["id"] == pick2["receipt"]:
        return request("receipt",id=pick1["receipt"])
    return request(action,**data)

require(any(row.startswith(rejected) for row in menu(date_two,action=wrong_capture)))
require(head()==before_dual)
shown = menu([*date_two[:-1], ""],action=request)
require(any('Record this date only' in row and '"number": 2' in row
            and pick2["value"] in row and field in row and day in row for row in shown))
require(head()==before_dual)
menu(date_two,action=request)
owner_book = Workspace(home / "private").broker.stores["private"].read()
chosen_date = next(e for e in owner_book.events.values()
                   if e["op"]=="owner-intake-date" and e["scope"]==desktop.SCOPE
                   and e["data"]["claim"]==pick2["id"])
require(owner_book.raw[pick2["receipt"]]["text"].encode("utf-8")==pick2["fragment"].encode("utf-8"))
menu([slot("unknown"),"1",day,"核对第一项另一条日期依据","RECORD DATE"],action=request)
dated = request("review", anchor=field, when=day, owner_nomination=True)
options = [row for row in dated["claims"] if row["id"] in dated["eligible"]]
require(len(options)==2)
derived1, derived2 = options
confirmation = [slot(day),"2","逐字比较两条原件和例外","CONFIRM DECISION"]
def wrong_date(action, **data):
    if action == "receipt" and data["id"]==derived2["receipt"]:
        return request("receipt",id=derived1["receipt"])
    return request(action,**data)

before_decide = head()
for different in (wrong_date, wrong_capture):
    require(any(row.startswith(rejected) for row in menu(confirmation,action=different)))
    require(head()==before_decide)
shown = menu([*confirmation[:-1],""],action=request)
require(any('Confirm this value' in row and '"number": 2' in row
            and derived2["value"] in row and field in row and day in row for row in shown))
require(head()==before_decide)
menu(confirmation,action=request)
owner_book = Workspace(home / "private").broker.stores["private"].read()
require(owner_book.query(desktop.SCOPE,field,day)["value"]==derived2["value"])
require(owner_book.raw[pick2["receipt"]]["text"].encode("utf-8")==pick2["fragment"].encode("utf-8"))
require(owner_book.events[chosen_date["id"]]["data"]["when"]==day)

invisible = [chr(27),chr(0x85),chr(0x202e),chr(0x2028),chr(0x2067)]
visible = desktop.nomination_json({"text":"中文"+ "".join(invisible)})
require("中文" in visible and not any(ch in visible for ch in invisible))
require(all((chr(92)+f"u{ord(ch):04x}") in visible for ch in invisible))
print(json.dumps({"fixture":"guarded-nomination-round-trip"}))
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
        nomination_program, nomination_home = lab / "new-program", lab / "new-data"
        execute(setup, "install", "--program", nomination_program)
        nomination_base = ("--program", nomination_program, "--home", nomination_home)
        execute(setup, "init-local", *nomination_base)
        execute(setup, "enable-local", *nomination_base, "--confirm-new-generation")
        nomination = json.loads(execute("-c", NOMINATION_PROBE, nomination_program, nomination_home))
        accepted = {"guarded-nomination-round-trip"}
        guard_in_baseline = (ROOT / "tests" / "test_owner_review_guard.py").is_file()
        if not (guard_in_baseline or os.environ.get("MEMORYSTRATA_TEST_NOMINATION_GUARD_REQUIRED")):
            accepted.add("old-core-refuses-menu-4")
        require(nomination["fixture"] in accepted)
        print("Windows Desktop nomination:", nomination["fixture"])
        print("Windows Desktop: build, install, owner draft, stale session, and data-preserving uninstall passed")


if __name__ == "__main__":
    main()
