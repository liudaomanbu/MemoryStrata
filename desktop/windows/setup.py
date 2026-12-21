"""Explicit standalone Windows Desktop creation and local lifecycle."""
from argparse import ArgumentParser
import importlib.util
import json
import os
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from unicodedata import category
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


def read_local_field(workspace, authority, *, anchor, when):
    """Read through the configured local client, with no persistent session."""
    if (authority is None or workspace.owner_authority(SCOPE) != authority
            or not workspace.scope_active(SCOPE)):
        raise ValueError("field lookup session is stale or unsupported")
    from memorystrata.client import Client

    client = Client(workspace, SCOPE, profile="local")
    try:
        result = client.call({"action": "read", "anchor": anchor, "day": when})
    finally:
        client.close()
    if not workspace.scope_active(SCOPE):
        raise ValueError("field lookup session changed during read")
    # Do not pass pins, evidence, sources or other authority to the terminal.
    return {k: result[k] for k in (
        "status", "reason", "action_status", "value", "kind", "from", "until", "timezone",
    ) if k in result}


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
        lineage = getattr(first, "owner_authority", None)
        lookup_authority = lineage(SCOPE) if lineage is not None else None

    def request(action, **kwargs):
        with locked(control):
            check_installation()
            current = workspace_at(Workspace, home)
            check_binding(program, home, current, configuration, installation)
            if current.identity != identity or current.policy != policy or not current.active():
                raise ValueError("desktop session is stale; reopen the console")
            if action == "lookup-local-field":
                return read_local_field(current, lookup_authority, **kwargs)
            return operate(current, SCOPE, {"action": action, **kwargs})

    return request


def field_lookup_text(row):
    """Keep terminal display readable without emitting invisible controls."""
    visible = json.dumps(row, ensure_ascii=False)
    return "".join(json.dumps(ch)[1:-1] if category(ch) in {
        "Cc", "Cf", "Cs", "Zl", "Zp",
    } else ch for ch in visible)


def lookup_local_field(request, *, ask=input, show=print):
    """Inspect one local point in the formal restricted read view."""
    try:
        from memorystrata.book import name
        from memorystrata.ledger import ZONE, effective_time

        anchor = ask("Field ID (blank to leave): ").strip()
        if not anchor:
            return
        if not name(anchor):
            show("Invalid field ID. Nothing was looked up.")
            return
        when = ask("Lookup date or UTC second (blank to leave): ").strip()
        if not when:
            return
        if not effective_time(when):
            show("Invalid time. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ.")
            return

        field = request("lookup-local-field", anchor=anchor, when=when)
        if type(field) is not dict:
            raise ValueError("no current authorized field view")
        status = field["status"]
        if status not in ("ready", "absent", "pending", "disputed", "withdrawn"):
            raise ValueError("unavailable field status")
        if status == "ready" and field.get("action_status"):
            raise ValueError("unavailable field with unresolved action status")
        shown = {"field": anchor, "query_time": when, "status": status}
        if status == "ready":
            start, end, zone, value = (field[k] for k in ("from", "until", "timezone", "value"))
            if (not effective_time(start) or start > when
                    or (end is not None and (not effective_time(end) or end <= when))
                    or type(zone) is not str or not ZONE.fullmatch(zone)
                    or type(value) is not str or not value.strip()
                    or field["kind"] not in ("state", "event", "pattern")):
                raise ValueError("incomplete or inapplicable ready field")
            shown.update(value=value, valid_from=start, valid_until=end, timezone=zone)
        elif status == "pending" and field.get("reason") in ("time_precision_required", "verify_change"):
            shown["reason"] = field["reason"]
        show(field_lookup_text(shown))
        show("Local view using current knowledge at the requested time; not authorization to act.")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ImportError):
        show("Field lookup unavailable. No value shown; reopen and check the local session.")


def console(program, home):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("an interactive local terminal is required")
    request = owner_commands(program, home)
    while True:
        command = input("1 Save owner draft | 2 List pending | 3 Review | 5 Look up field | Enter Exit: ").strip()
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

        elif command == "5":
            lookup_local_field(request)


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
