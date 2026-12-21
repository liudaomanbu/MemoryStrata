"""Explicit standalone Windows Desktop creation and local lifecycle."""
from argparse import ArgumentParser
from datetime import datetime, timezone
import importlib.util
import json
import os
import re
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

SOURCE = Path(__file__).resolve().parent
SCOPE = "desktop-local"
BINDING = "owner-binding.json"
INSTALL = "desktop-install.json"
ASSIGNMENT = "desktop-ledger.json"

spec = importlib.util.spec_from_file_location("_memorystrata_desktop_launcher", SOURCE / "run.py")
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


def absolute(path):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("expected canonical absolute path")
    return path


def separate(program, home):
    absolute(home)
    if home.is_relative_to(program) or program.is_relative_to(home):
        raise ValueError("program and ledger must be separate")


def write_json(path, document):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(document, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def owner_key(root, manifest):
    expected = launch.read_json(root / INSTALL)
    if (type(expected) is not dict or set(expected) != {"format", "manifest", "installation"}
            or expected["format"] != "memorystrata-desktop-install-1"
            or expected["manifest"] != manifest
            or type(expected["installation"]) is not str or len(expected["installation"]) != 32):
        raise ValueError("missing or mismatched Desktop installation marker")
    return expected["installation"]


def install(program):
    if (program.exists() or program.is_symlink()
            or program.is_relative_to(SOURCE) or SOURCE.is_relative_to(program)):
        raise ValueError("install requires a new independent program root")
    manifest = launch.verify(SOURCE)
    with TemporaryDirectory(prefix=".desktop-build-", dir=program.parent) as directory:
        work = Path(directory) / "program"
        work.mkdir()
        for name in sorted(launch.FILES | {"manifest.json"}):
            copyfile(SOURCE / name, work / name)
        if launch.verify(work) != manifest:
            raise ValueError("staged installation hash mismatch")
        write_json(work / INSTALL, {"format": "memorystrata-desktop-install-1",
                                  "manifest": manifest, "installation": uuid4().hex})
        work.rename(program)


def load_core(program):
    manifest = launch.verify(program)
    installation = owner_key(program, manifest)
    sys.path.insert(0, str(program / "memorystrata.pyz"))
    from memorystrata.workspace import Workspace, default_config, locked
    from memorystrata.operator import operate
    return Workspace, default_config, locked, operate, installation


def uninstall(program, home):
    separate(program, home)
    if SOURCE.is_relative_to(program) or program.is_relative_to(SOURCE):
        raise ValueError("uninstall requires an independent copy of the installer")
    Workspace, configuration, locked, _, installation = load_core(program)
    members = launch.FILES | {"manifest.json", INSTALL, ASSIGNMENT}
    with locked(check_control(home)):
        workspace = workspace_at(Workspace, home)
        check_binding(program, home, workspace, configuration, installation)
        if owner_key(program, launch.verify(program)) != installation:
            raise ValueError("installation changed")
        if {entry.name for entry in program.iterdir()} != members:
            raise ValueError("unexpected installation contents")
        # Retire in one same-directory rename before removing individual files.
        retired = program.with_name(".memorystrata-retired-" + uuid4().hex)
        program.rename(retired)
        for name in sorted(members):
            (retired / name).unlink()
        retired.rmdir()


def initialize(program, home):
    separate(program, home)
    Workspace, configuration, _, _, installation = load_core(program)
    if home.exists() or home.is_symlink():
        raise ValueError("ledger root already exists")
    # Reserve before creating any ledger. An incomplete/corrupt reservation is
    # never guessed, repaired or rebound by this initial baseline.
    expected = assignment(home, installation)
    try:
        write_json(program / ASSIGNMENT, expected)
    except FileExistsError:
        if launch.read_json(program / ASSIGNMENT) != expected:
            raise ValueError("program already reserved for a different ledger")
    with TemporaryDirectory(prefix=".desktop-ledger-", dir=home.parent) as directory:
        work = Path(directory) / "ledger"
        work.mkdir()
        workspace = Workspace.create(work / "private", configuration(SCOPE)).change(paused=True)
        (work / "desktop.lock").write_bytes(b"1")
        write_json(work / BINDING, {
            "format": "memorystrata-desktop-local-ledger-1",
            "program": str(program), "home": str(home),
            "installation": installation, "ledger": workspace.identity,
        })
        work.rename(home)


def assignment(home, installation):
    return {"format": "memorystrata-desktop-assignment-1",
            "home": str(home), "installation": installation}


def check_binding(program, home, workspace, configuration, installation):
    if launch.read_json(program / ASSIGNMENT) != assignment(home, installation):
        raise ValueError("program is not reserved for this ledger")
    if launch.read_json(home / BINDING) != {
        "format": "memorystrata-desktop-local-ledger-1",
        "program": str(program), "home": str(home),
        "installation": installation, "ledger": workspace.identity,
    } or workspace.config != configuration(SCOPE):
        raise ValueError("ledger not bound to this local Desktop installation")


def check_control(home):
    control = home / "desktop.lock"
    if control.is_symlink() or not control.is_file():
        raise ValueError("missing ordinary Desktop lock")
    return control


def workspace_at(Workspace, home):
    path = home / "private"
    if path.resolve(strict=True) != path:
        raise ValueError("linked local workspace refused")
    return Workspace(path)


def manage(program, home, command):
    separate(program, home)
    Workspace, configuration, locked, _, installation = load_core(program)
    with locked(check_control(home)):
        if owner_key(program, launch.verify(program)) != installation:
            raise ValueError("installation changed")
        workspace = workspace_at(Workspace, home)
        check_binding(program, home, workspace, configuration, installation)
        if command != "status":
            workspace = workspace.change(paused=(command == "pause-local"))
        return {"local_active": workspace.active(), "outbound_enabled": False}


class DraftStale(ValueError):
    """Prepared owner intake no longer represents the reviewed state."""


class ReceiptUnconfirmed(ValueError):
    """A save was attempted, but its outcome could not be determined."""


def owner_commands(program, home):
    """Return a closure pinned to this installation, vault and native policy."""
    separate(program, home)
    Workspace, configuration, locked, operate, installation = load_core(program)
    control = check_control(home)
    def check_installation():
        if owner_key(program, launch.verify(program)) != installation:
            raise ValueError("installation changed")

    with locked(control):
        check_installation()
        first = workspace_at(Workspace, home)
        check_binding(program, home, first, configuration, installation)
        if not first.active():
            raise ValueError("local workspace is paused")
        policy, identity = first.policy, first.identity
        owner_authority = getattr(first, "owner_authority", None)
        authority = owner_authority(SCOPE) if owner_authority is not None else None

    from memorystrata.wire import Stale

    def request(action, **kwargs):
        with locked(control):
            check_installation()
            current = workspace_at(Workspace, home)
            check_binding(program, home, current, configuration, installation)
            if current.identity != identity or current.policy != policy or not current.active():
                raise ValueError("desktop session is stale; reopen the console")
            guarded = action == "owner-intake-prepare" or (
                action == "owner-intake-capture" and "basis" in kwargs)
            if guarded:
                if authority is None:
                    raise ValueError("this Core does not support guarded original drafts; nothing was saved")
                if current.owner_authority(SCOPE) != authority or not current.scope_active(SCOPE):
                    raise ValueError("owner authorization changed; reopen the console")
            try:
                return operate(current, SCOPE, {"action": action, **kwargs})
            except Stale:
                if action in ("owner-intake-prepare", "owner-intake-capture"):
                    raise DraftStale("owner intake state changed") from None
                raise
            except ValueError as exc:
                if action == "owner-intake-prepare" and str(exc) == "unsupported owner action":
                    raise ValueError("this Core does not support guarded original drafts; nothing was saved") from None
                raise

    return request


def original_draft(source, field):
    """Accept a complete pasted plain-text block; never trim its evidence."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", field):
        raise ValueError("enter one explicit field ID")
    if not source.strip() or len(source) > 4096:
        raise ValueError("source must contain 1–4096 characters")
    # First release accepts plain text only. In particular, refusing every
    # backtick/tilde fence also refuses same-line code with trailing prose.
    if re.search(r'\x60|~~~|(?m:^[ \t]*(?:>|(?:[-+*]|\d+[.)])[ \t]+)|^(?:    |\t))', source):
        raise ValueError("paste a standalone plain-text decision, not a code or list fragment")
    # Normalize only for recognition. Store and display the original source.
    recognized = source.replace("\u3000", " ")
    first = next((line for line in recognized.splitlines() if line.strip()), "")
    if re.match(r"(?i)^[ \t]*(?:condition\b|exception\b|unless\b|provided that\b|条件|例外|除非)", first):
        raise ValueError("paste the decision together with its conditions")
    references = list(re.finditer(r"(?i)\bfield(?:[ \t]+|(?=[：:]))|字段", recognized))
    for mention in references:
        tail = recognized[mention.end():]
        bound = re.match(r"[ \t\u3000]*[:：]?[ \t\u3000]*([A-Za-z0-9][A-Za-z0-9._-]*)[ \t\u3000]*(?=[:：]|的条件|的例外)", tail)
        if not bound or bound[1] != field:
            raise ValueError("ambiguous or different field; manually select one complete standalone decision")
    return source


def compose_original(request):
    field = input("Explicit field ID (one field only): ").strip()
    print("Paste the complete decision with all conditions and exceptions. End with END SOURCE on its own line.")
    lines = []
    remaining = 4097
    while True:
        line = input()
        if line == "END SOURCE":
            break
        remaining -= len(line) + 1
        if remaining < 0:
            raise ValueError("source exceeds 4096 characters")
        lines.append(line)
    source = original_draft("\n".join(lines), field)
    value = input("Proposed value (not accepted as fact): ")
    rationale = input("Why draft this?: ")
    receipt = "desktop-"+uuid4().hex
    refreshed = False
    while True:
        when = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        try:
            prepared = request("owner-intake-prepare", anchor=field, when=when)
        except DraftStale:
            raise ValueError("the ledger changed before preview; reopen this draft") from None
        if (prepared.get("status") != "owner_capture_prepared"
                or type(prepared.get("field")) is not dict
                or type(prepared.get("basis")) is not dict
                or set(prepared["basis"]) != {"when", "version", "proof"}
                or prepared["basis"]["when"] != when
                or prepared["field"].get("version") != prepared["basis"]["version"]):
            raise ValueError("guarded preview unavailable; nothing was saved")
        if refreshed:
            print("The publication changed. Compare the new preview; no draft has been saved.")
        view = prepared["field"]
        print("Field:", field, "| Status at", when+":", view.get("status", "unknown"))
        if view.get("status") == "ready":
            print("Current field value (local preview only):", json.dumps(view.get("value"), ensure_ascii=False))
        print("Proposed draft (not accepted as fact):", json.dumps(value, ensure_ascii=False))
        print("Complete local evidence:\n" + source)
        if input("Type SAVE COMPLETE DRAFT only if no condition or exception was omitted: ") != "SAVE COMPLETE DRAFT":
            return None
        original_draft(source, field)
        frozen = {"id": receipt, "anchor": field, "source": source, "value": value,
                  "rationale": rationale, "basis": prepared["basis"]}
        try:
            return request("owner-intake-capture", **frozen)
        except DraftStale:
            refreshed = True
        except OSError:
            print(f"Receipt {receipt} was not confirmed and may already exist.")
            if input("Type RETRY SAME DRAFT to check the same receipt once: ") != "RETRY SAME DRAFT":
                raise ReceiptUnconfirmed(receipt) from None
            try:
                return request("owner-intake-capture", **frozen)
            except (OSError, ValueError):
                raise ReceiptUnconfirmed(receipt) from None


def console(program, home):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("an interactive local terminal is required")
    request = owner_commands(program, home)
    while True:
        command = input("1 Legacy draft (no snapshot review) | 2 List pending | 3 Review | 7 Draft from complete original | Enter Exit: ").strip()
        if not command:
            break
        if command == "1":
            field = input("Field ID: ").strip()
            source = input("Local source (one line): ")
            value = input("Draft value: ")
            rationale = input("Why draft this?: ")
            if input("Type SAVE DRAFT: ") == "SAVE DRAFT":
                print(json.dumps(request("owner-intake-capture", id="desktop-"+uuid4().hex,
                                         anchor=field, source=source, value=value, rationale=rationale)))
        elif command == "7":
            try:
                result = compose_original(request)
            except ReceiptUnconfirmed as exc:
                print(f"Receipt {exc} remains unconfirmed; use menu 2 to check first. Do not resubmit blindly.")
            except ValueError as exc:
                print("Owner draft not saved:", exc)
            else:
                if result is not None:
                    print(json.dumps(result))
        elif command == "2":
            print(json.dumps(request("owner-intake-list")))
        elif command == "3":
            receipt = input("Pending receipt ID: ").strip()
            review = request("owner-intake-view", receipt=receipt)
            print(json.dumps({k: v for k, v in review.items() if k not in {"basis", "ticket"}}))
            choice = input("nominate (unknown date), dismiss, or Enter: ").strip()
            if choice in ("nominate", "dismiss"):
                reason = input("Independent review reason: ")
                if input("Type RECORD REVIEW: ") == "RECORD REVIEW":
                    result = request("owner-intake-review", receipt=receipt, choice=choice,
                                     reason=reason, ticket=review["ticket"])
                    print(json.dumps(result))


def main():
    parser = ArgumentParser(allow_abbrev=False)
    allowed = {"--program", "--home", "--confirm-new-generation"}
    options = [word for word in sys.argv[2:] if word.startswith("--")]
    if len(set(options)) != len(options) or not set(options) <= allowed:
        parser.error("duplicate or abbreviated option")
    parser.add_argument("action", choices=("install", "init-local", "enable-local", "pause-local", "status", "uninstall"))
    parser.add_argument("--program", type=Path, required=True)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--confirm-new-generation", action="store_true")
    args = parser.parse_args()
    program = absolute(args.program)
    if os.name != "nt":
        parser.error("this Desktop baseline is Windows-only")
    if args.action == "install":
        if args.home is not None or args.confirm_new_generation:
            parser.error("install accepts only --program")
        install(program)
        return
    if args.home is None or args.confirm_new_generation != (args.action == "enable-local"):
        parser.error("--home required; only enable-local requires --confirm-new-generation")
    if args.action == "init-local":
        initialize(program, args.home)
    elif args.action == "uninstall":
        uninstall(program, args.home)
    else:
        print(json.dumps(manage(program, args.home, args.action), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit("Desktop operation refused") from exc
