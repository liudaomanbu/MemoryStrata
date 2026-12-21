"""Exercise the real public GitHub PowerShell entry on isolated Windows paths."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

INSTALLER = Path(__file__).resolve().with_name("install_desktop_windows.ps1")
PYTHON = [sys.executable, "-I", "-O", "-B"]


def invoke(args, *, env=None, cwd=None, refused=False):
    result = subprocess.run(args, env=env, cwd=cwd, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=100)
    if (result.returncode != 0) != refused:
        raise RuntimeError(f"Unexpected installer check result: {result.stderr}")
    return result.stdout, result.stderr


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            if path.is_file() else None for path in root.rglob("*")}


def main(commit, tree):
    require(os.name == "nt" and all(re.fullmatch("[0-9a-f]{40}", pin)
                                  for pin in (commit, tree)), "Expected Windows and two full pins")
    wrong_tree = ("0" if tree[0] != "0" else "1") + tree[1:]
    with TemporaryDirectory(prefix="msd-pin-") as directory:
        lab = Path(directory).resolve()
        ambient = lab / "ambient-git"
        ambient.mkdir()
        invoke(["git", "init", "--quiet", str(ambient)])
        (ambient / "fixture.txt").write_bytes(b"Fictional unrelated worktree.")
        invoke(["git", "-C", str(ambient), "add", "fixture.txt"])
        untouched = snapshot(ambient)
        template = lab / "ambient-template"
        template.mkdir()
        marker = "memorystrata-template-check.txt"
        (template / marker).write_bytes(b"Fictional plain-text Git template marker.")
        untouched_template = snapshot(template)
        environment = {**os.environ, "GIT_DIR": str(ambient / ".git"),
                       "GIT_WORK_TREE": str(ambient),
                       "GIT_INDEX_FILE": str(ambient / ".git" / "index"),
                       "GIT_TEMPLATE_DIR": str(template)}
        command = ["pwsh", "-NoProfile", "-NonInteractive", "-File",
                   str(INSTALLER), "-Commit", commit]
        bad = lab / "bad-pin"
        _, error = invoke([*command, "-Tree", wrong_tree, "-WorkDir", str(bad)],
                          cwd=ambient, env=environment, refused=True)
        require("not the pinned commit/tree" in error, "Failed for a reason other than pin validation")
        require(not any(bad.with_name(f"{bad.name}-{suffix}").exists()
                        for suffix in ("program", "ledger")),
                "Wrong pin produced an installed program or ledger")
        require(snapshot(ambient) == untouched, "Wrong pin changed unrelated Git worktree")
        require(snapshot(template) == untouched_template, "Wrong pin changed the ambient template")

        stage = lab / "fresh"
        stdout, _ = invoke([*command, "-Tree", tree, "-WorkDir", str(stage) + chr(92)],
                           cwd=ambient, env=environment)
        receipt = json.loads(stdout.strip().splitlines()[-1])
        program, ledger = [stage.with_name(f"{stage.name}-{suffix}")
                           for suffix in ("program", "ledger")]
        setup = stage / "verified-source" / "setup.py"
        require(receipt["commit"] == commit and receipt["tree"] == tree
                and Path(receipt["program"]) == program and Path(receipt["ledger"]) == ledger
                and Path(receipt["setup"]) == setup and receipt["local_active"] is False
                and receipt["outbound_enabled"] is False,
                "Unexpected installer receipt, paths or default state")
        require(snapshot(ambient) == untouched, "Installer changed unrelated Git worktree")
        require(snapshot(template) == untouched_template, "Installer changed the ambient template")
        checkout_git, ledger_git = stage / "checkout" / ".git", ledger / "private" / "private.git"
        require(checkout_git.is_dir() and ledger_git.is_dir(), "Expected two new Git repositories")
        require(not (checkout_git / marker).exists(), "Source checkout inherited caller Git template")
        require(not (ledger_git / marker).exists(), "Private ledger inherited caller Git template")
        target = ["--program", str(program), "--home", str(ledger)]
        stdout, _ = invoke([*PYTHON, str(setup), "status", *target])
        require(json.loads(stdout) == {"local_active": False, "outbound_enabled": False},
                "Native status was not paused and outbound-disabled")
        before = snapshot(ledger)
        require("owner-binding.json" in before
                and any(name.startswith("private/private.git/") for name in before),
                "No bound Git ledger was installed")
        invoke([*PYTHON, str(setup), "uninstall", *target])
        require(not program.exists() and snapshot(ledger) == before,
                "Uninstall did not preserve the full ledger and binding")
        require(snapshot(ambient) == untouched, "Lifecycle changed unrelated Git worktree")
        require(snapshot(template) == untouched_template, "Lifecycle changed the ambient template")
    print("Pinned GitHub PowerShell installer: bad tree refused, paused install and safe uninstall passed")


if __name__ == "__main__":
    main(*sys.argv[1:])
