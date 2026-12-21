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
        print("Windows Desktop: build, install, owner draft, stale session, and data-preserving uninstall passed")


if __name__ == "__main__":
    main()
