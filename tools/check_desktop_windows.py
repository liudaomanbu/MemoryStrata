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


def execute(*args, refused=False):
    result = subprocess.run([*PYTHON, *map(str, args)], capture_output=True, text=True, timeout=75)
    if (result.returncode != 0) != refused:
        raise RuntimeError(f"unexpected command result: {result.returncode} {result.stderr}")
    return result.stdout


def require(condition):
    if not condition:
        raise RuntimeError("Desktop acceptance condition failed")



MENU7_PROBE = """
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
from pathlib import Path
import sys
from unittest.mock import patch

program, ledger = map(Path, sys.argv[1:])
spec = importlib.util.spec_from_file_location("fixture_desktop", program / "setup.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)
request = desktop.owner_commands(program, ledger)
Workspace, _, _, _, _ = desktop.load_core(program)
workspace = desktop.workspace_at(Workspace, ledger)
from memorystrata.client import Client
from memorystrata.git_bridge import pinned_snapshot

def published():
    return pinned_snapshot(workspace.paths["private"])

def require(value):
    if not value:
        raise RuntimeError("guarded Menu 7 acceptance failed")

field = "building.access"
decision = "Field: building.access: The test room closes during drills.  "
exception = "Exception: the assigned staff may remain."
form = [field, decision, exception, "END SOURCE", "Close access.", "Synthetic fixture."]
wide = chr(0x3000)
for invalid in (
    decision + chr(10) + "Field" + wide + "building.rollout: a different decision.",
    chr(10)*2 + "Condition: exception only.",
    chr(10) + wide + "\u4f8b\u5916\uff1a\u4ec5\u6f14\u7ec3\u3002",
    decision + chr(10) + "\u5b57\u6bb5" + wide + "building.rollout\uff1a\u4ec5\u6f14\u7ec3\u3002",
):
    try:
        desktop.original_draft(invalid, field)
    except ValueError:
        pass
    else:
        raise RuntimeError("mixed field or leading qualifier accepted")
literal = chr(10)*2 + "Field" + wide + field + ": original decision." + wide + "  "
require(desktop.original_draft(literal, field) == literal)
client = Client(workspace, desktop.SCOPE)
try:
    future = "2099-05-01"
    client.call({"action":"suggest", "id":"future-seed", "anchor":field,
                 "day":future, "text":"Synthetic future state.", "value":"FUTURE-FIXTURE"})
    review = request("review", anchor=field, when=future)
    request("decide", anchor=field, when=future, ticket=review["ticket"],
            choose=review["claims"][0]["id"], reason="Future training decision.")
finally:
    client.close()
require(request("owner-intake-prepare", anchor=field, when=future)["field"]["status"] == "ready")

def compose(inputs, callback=request):
    out = StringIO()
    with redirect_stdout(out), patch("builtins.input", side_effect=inputs):
        result = desktop.compose_original(callback)
    return result, out.getvalue()

before = published()
result, screen = compose([*form, ""])
require(result is None and before == published())
require("absent" in screen and "FUTURE-FIXTURE" not in screen)

def rerun(confirm_again):
    feed = iter(form)
    calls, views, confirmations = [], [], []
    def tracing(action, **values):
        if action == "owner-intake-capture":
            calls.append(values.copy())
        result = request(action, **values)
        if action == "owner-intake-prepare":
            views.append(result)
        return result
    def ask(prompt=""):
        if not prompt.startswith("Type SAVE"):
            return next(feed)
        confirmations.append(prompt)
        if len(confirmations) == 1:
            request("owner-intake-capture", id="peer-draft-"+str(confirm_again).lower(), anchor=field,
                    source="Synthetic concurrent evidence.", value="Peer draft.",
                    rationale="Independent test publication.")
            return "SAVE COMPLETE DRAFT"
        require(len(calls) == 1)
        return "SAVE COMPLETE DRAFT" if confirm_again else ""
    out = StringIO()
    with redirect_stdout(out), patch("builtins.input", side_effect=ask):
        result = desktop.compose_original(tracing)
    require(len(confirmations) == len(views) == 2)
    require(len(calls) == (2 if confirm_again else 1))
    require(calls[0]["basis"] == views[0]["basis"] and views[0]["basis"] != views[1]["basis"])
    require("Compare the new preview" in out.getvalue() and "pending" in out.getvalue())
    require("FUTURE-FIXTURE" not in out.getvalue() and "Peer draft." not in out.getvalue())
    receipts = {item["receipt"] for item in request("owner-intake-list")["receipts"]}
    if confirm_again:
        require(calls[1]["basis"] == views[1]["basis"] and calls[0]["id"] == calls[1]["id"])
        require(result["status"] == "owner_review_pending" and result["receipt"] in receipts)
        source = request("owner-intake-view", receipt=result["receipt"])["source"]
        require(source == decision + chr(10) + exception)
    else:
        require(result is None and calls[0]["id"] not in receipts)
    return receipts

require(rerun(False) == {"peer-draft-false"})
require(len(rerun(True)) == 3)

attempts, committed = [], []
def lost_receipt(action, **values):
    result = request(action, **values)
    if action == "owner-intake-capture":
        attempts.append(values.copy())
        if len(attempts) == 1:
            committed.append(published())
            raise OSError("synthetic lost response after real publication")
    return result

result, screen = compose([*form, "SAVE COMPLETE DRAFT", "RETRY SAME DRAFT"], lost_receipt)
require(result["status"] == "owner_review_pending" and len(attempts) == 2 and attempts[0] == attempts[1])
require(committed == [published()])
require(len(request("owner-intake-list")["receipts"]) == 4)

# Hide both receipts after handing each request to the real operator. Send
# the same frozen ID and basis twice, then inspect the actual console text.
attempts.clear()
committed.clear()
def lose_both(action, **values):
    result = request(action, **values)
    if action == "owner-intake-capture":
        attempts.append(values.copy())
        committed.append(published())
        raise OSError("synthetic response lost")
    return result

screen = StringIO()
with (redirect_stdout(screen), patch.object(desktop, "owner_commands", return_value=lose_both),
      patch.object(sys.stdin, "isatty", return_value=True), patch.object(screen, "isatty", return_value=True),
      patch("builtins.input", side_effect=["7", *form, "SAVE COMPLETE DRAFT", "RETRY SAME DRAFT", ""])):
    desktop.console(program, ledger)
require(len(attempts) == 2 and attempts[0] == attempts[1])
require(len(committed) == 2 and committed[0] == committed[1] == published())
seen = screen.getvalue()
require(attempts[0]["id"] in seen and "menu 2" in seen and "not saved" not in seen)
listed = [row["receipt"] for row in request("owner-intake-list")["receipts"]]
require(len(listed) == 5 and listed.count(attempts[0]["id"]) == 1)

feed = iter(form)
actions = []
snapshot = published()
policy = workspace.policy

def rotate_at_confirmation(prompt=""):
    if not prompt.startswith("Type SAVE"):
        return next(feed)
    require(Workspace(workspace.root).rotate_context(desktop.SCOPE))
    require(Workspace(workspace.root).policy == policy)
    return "SAVE COMPLETE DRAFT"

def trace_rotation(action, **values):
    actions.append(action)
    return request(action, **values)

try:
    compose(rotate_at_confirmation, trace_rotation)
except ValueError as exc:
    require("owner authorization changed" in str(exc))
else:
    raise RuntimeError("old authority accepted a draft")
require(actions == ["owner-intake-prepare", "owner-intake-capture"] and snapshot == published())
request = desktop.owner_commands(program, ledger)

feed = iter(form)
snapshot = published()
def pause_at_confirmation(prompt=""):
    if not prompt.startswith("Type SAVE"):
        return next(feed)
    desktop.manage(program, ledger, "pause-local")
    return "SAVE COMPLETE DRAFT"

try:
    compose(pause_at_confirmation, request)
except ValueError as exc:
    require("session is stale" in str(exc))
else:
    raise RuntimeError("paused console accepted a draft")
require(snapshot == published())
print("Menu 7: cancellation, future/pending preview, re-confirmation and pause passed")
"""


def check_menu7(setup, lab):
    program, ledger = lab / "menu-program", lab / "menu-ledger"
    execute(setup, "install", "--program", program)
    args = ("--program", program, "--home", ledger)
    execute(setup, "init-local", *args)
    execute(setup, "enable-local", *args, "--confirm-new-generation")
    print(execute("-c", MENU7_PROBE, program, ledger).strip())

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
        check_menu7(setup, lab)
        if sys.argv[1:] == ["--menu7-only"]:
            return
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
        print("Windows Desktop: build, install, owner draft, stale session, and data-preserving uninstall passed")


if __name__ == "__main__":
    main()
