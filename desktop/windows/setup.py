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

    def request(action, **kwargs):
        with locked(control):
            check_installation()
            current = workspace_at(Workspace, home)
            check_binding(program, home, current, configuration, installation)
            if current.identity != identity or current.policy != policy or not current.active():
                raise ValueError("desktop session is stale; reopen the console")
            return operate(current, SCOPE, {"action": action, **kwargs})

    return request


def nomination_slots(request):
    """Queue entries are locators, never authorization or review choices."""
    page = request("queue")
    slots = {}
    for group in ("candidates", "urgent", "new_evidence"):
        for row in page[group]:
            key = row["anchor"], row["when"]
            slots[key] = None
    return list(slots)


def nomination_choice(options, prompt, ask):
    raw = ask(prompt).strip()
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 8 and 0 < int(raw) <= len(options)):
        return None
    return options[int(raw) - 1]


def nomination_json(fields):
    """Readable text, with no terminal-control or invisible reorder characters."""
    visible = json.dumps(fields, ensure_ascii=False)
    return "".join(json.dumps(ch)[1:-1] if category(ch) in {
        "Cc", "Cf", "Cs", "Zl", "Zp",
    } else ch for ch in visible)


def nomination_receipt(request, view, rid):
    event = request("receipt", id=rid)
    if event["id"] != rid or event["scope"] != view["scope"]:
        raise ValueError("receipt identity mismatch")
    return event


def nomination_original(request, view, claim):
    source = nomination_receipt(request, view, claim["receipt"])
    nominated = nomination_receipt(request, view, claim["assessment"])
    if (source["op"] != "capture" or source["data"]["targets"] != [view["anchor"]]
            or nominated["op"] != "owner-intake-review"
            or nominated["data"]["receipt"] != source["id"]
            or nominated["data"]["choice"] != "nominate"
            or claim["anchor"] != view["anchor"] or claim["when"] != "unknown"
            or source["data"]["owner_review"]["value"] != claim["value"]
            or source["data"]["text"] != claim["fragment"]):
        raise ValueError("owner nomination does not match its original")
    return source


def nomination_evidence(request, view, show):
    """Show all evidence locally; use only the guarded view's eligible choices."""
    from memorystrata.book import date_review_material, owner_date_claim_id
    from memorystrata.ledger import exact_effective

    unknown = None
    choices = []
    eligible = set(view["eligible"])
    for row in view["claims"]:
        event = nomination_receipt(request, view, row["receipt"])
        details = {k: row[k] for k in ("kind", "direction", "value", "until", "fragment") if k in row}
        source = event
        if event["op"] == "owner-intake-date":
            # The historical unknown view is provenance only. Its ticket
            # is never used; the reply must match the guarded snapshot.
            if unknown is None:
                unknown = request("review", anchor=view["anchor"], when="unknown")
                if ((unknown["scope"], unknown["anchor"], unknown["when"], unknown["version"])
                        != (view["scope"], view["anchor"], "unknown", view["version"])):
                    raise ValueError("review changed during source lookup")
            parent = next((claim for claim in unknown["claims"] if claim["id"] == event["data"]["claim"]), None)
            if parent is None or (row["assessment"], row["id"], row["anchor"], row["when"]) != (
                    event["id"], owner_date_claim_id(event["id"]), view["anchor"], view["when"]):
                raise ValueError("dated source cannot be verified")
            when, reason = event["data"]["when"], event["data"]["reason"]
            if when != view["when"] or row["value"] != parent["value"]:
                raise ValueError("dated source differs from reviewed choice")
            fragment = date_review_material(parent, when, reason) if exact_effective(when) else parent["fragment"]
            if row["fragment"] != fragment:
                raise ValueError("dated quotation differs from the original")
            source = nomination_original(request, view, parent)
            details["date_evidence"] = reason
        elif row["id"] in eligible:
            if view["stage"] != "date":
                raise ValueError("no verifiable dated evidence")
            source = nomination_original(request, view, row)
        details["original"] = source["data"].get("text")
        if "timezone" in source["data"]:
            details["original_timezone"] = source["data"]["timezone"]
        if row["id"] in eligible:
            if not isinstance(details["original"], str):
                raise ValueError("no verifiable owner original")
            details["original_receipt"] = source["id"]
            choices.append(row)
            label = str(len(choices))
        else:
            label = "Evidence only"
        show(label + ". " + nomination_json(details))
    return choices


def review_owner_nomination(request, *, ask=input, show=print):
    """Handle at most one reviewed step; never refresh/retry a requested write."""
    try:
        slots = nomination_slots(request)
        if not slots:
            show("No review slots found.")
            return
        for i, (anchor, when) in enumerate(slots, 1):
            mode = "verify date" if when == "unknown" else "review decision"
            show(f"{i}. {mode}: " + nomination_json([anchor, when]))
        slot = nomination_choice(slots, "Choose review slot by number, or Enter to leave: ", ask)
        if slot is None:
            return
        anchor, when = slot
        stage = "date" if when == "unknown" else "decide"
        view = request("review", anchor=anchor, when=when, owner_nomination=True)
        if (view.get("stage"), view.get("anchor"), view.get("when"), view.get("scope")) != (
                stage, anchor, when, SCOPE):
            raise ValueError("guarded review unavailable")
        show("Review slot: " + nomination_json([anchor, when]))
        if prior := view.get("prior_decision"):
            chosen = next((row for row in view["claims"] if row["id"] == prior["choose"]), {})
            show("Previous decision: " + nomination_json({"value": chosen.get("value"),
                                                      "reason": prior["reason"]}))
        choices = nomination_evidence(request, view, show)
        pick = nomination_choice(list(enumerate(choices, 1)),
                                 "Choose eligible evidence by number, or Enter to leave: ", ask)
        if pick is None:
            return
        number, selected = pick
        review_choice = {"number": number, "anchor": anchor, "value": selected["value"]}
        if stage == "date":
            date = ask("Verified effective date (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ; blank if unknown): ").strip()
            if not date or not (reason := ask("Date evidence (blank to leave): ").strip()):
                return
            show("Record this date only, without confirming a fact: "
                 + nomination_json({**review_choice, "when": date}))
            if ask("Type RECORD DATE: ") != "RECORD DATE":
                return
            result = request("date-candidate", anchor=anchor, claim=selected["id"], when=date,
                             reason=reason, ticket=view["ticket"], guard_version=view["version"])
            if result.get("status") not in {"dated_candidate", "already_dated"}:
                raise ValueError("date result not confirmed")
            show("Date recorded as pending review. Open menu 4 again to review the candidate.")
            return
        if not (reason := ask("Independent decision reason (blank to leave): ").strip()):
            return
        show("Confirm this value at the reviewed time: "
             + nomination_json({**review_choice, "when": when}))
        if ask("Type CONFIRM DECISION: ") != "CONFIRM DECISION":
            return
        result = request("decide", anchor=anchor, when=when, choose=selected["id"],
                         reason=reason, ticket=view["ticket"], guard_version=view["version"])
        if result.get("status") not in {"recorded", "already_recorded"}:
            raise ValueError("decision result not confirmed")
        show("Decision recorded. Read again at the intended time before use.")
    except (OSError, RuntimeError, ValueError, KeyError, StopIteration):
        show("Protected review unavailable or result unconfirmed. Reopen and check the current state; do not resubmit automatically.")


def console(program, home):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("an interactive local terminal is required")
    request = owner_commands(program, home)
    while True:
        command = input("1 Save owner draft | 2 List pending | 3 Review | 4 Follow up nomination | Enter Exit: ").strip()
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

        elif command == "4":
            review_owner_nomination(request)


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
