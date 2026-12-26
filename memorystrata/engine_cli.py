"""Local operator CLI wiring; not a host identity or permission entry point."""
from __future__ import annotations

from pathlib import Path
import sys

from . import guidance_sync, harness_plugins
from .wire import Invalid, decode, encode, require

COMMANDS = frozenset(("skill", "rule", "plugin", "hook-emit"))
MAX_GUIDANCE_INPUT = 1024 * 1024


class Unavailable(Invalid):
    """An intentionally unwired operation, with a fixed public reason."""


def _home(parser, *, scoped=True):
    parser.add_argument("--home", type=Path, required=True,
                        help="explicit existing local vault")
    if scoped:
        parser.add_argument("--scope", help="explicit guidance scope; omit for global")


def _verb(actions, name, help_text):
    return actions.add_parser(name, help=help_text, allow_abbrev=False)


def register_cli(subparsers):
    skills = subparsers.add_parser("skill", help="manage the authoritative local guidance tree",
                                   allow_abbrev=False)
    actions = skills.add_subparsers(dest="engine_verb", required=True)
    init = _verb(actions, "init", "initialize guidance in an explicit existing vault")
    _home(init, scoped=False)
    init.add_argument("--scope", action="append", default=[])
    add = _verb(actions, "add", "add public skill text from bounded stdin")
    _home(add)
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=("procedure", "capability"), default="procedure")
    add.add_argument("--satisfied-by", action="append", default=[])
    add.add_argument("--input-format", choices=("text", "json"), default="text")
    remove = _verb(actions, "remove", "remove one managed skill")
    _home(remove)
    remove.add_argument("--name", required=True)
    listing = _verb(actions, "list", "list the selected scope's skill descriptors")
    _home(listing)
    mapping = _verb(actions, "map", "plan a local guidance entry; native mapping is staged")
    _home(mapping)
    mapping.add_argument("--mode", choices=("plan", "directory", "antigravity"), default="plan")
    mapping.add_argument("--target", type=Path)
    mapping.add_argument("--kind", choices=("skills", "rules"), default="skills")
    unlink = _verb(actions, "unlink", "retire a mapping (not yet wired)")
    _home(unlink, scoped=False)
    unlink.add_argument("--target", type=Path, required=True)

    rules = subparsers.add_parser("rule", help="manage selected local rules",
                                  allow_abbrev=False)
    actions = rules.add_subparsers(dest="engine_verb", required=True)
    for name, help_text in (("read", "read one rule"), ("set", "set public rule text from stdin"),
                            ("ref", "render an explicit host rule reference")):
        action = _verb(actions, name, help_text)
        _home(action)
        if name == "ref":
            action.add_argument("--host", choices=("antigravity", "claude"), required=True)

    plugins = subparsers.add_parser("plugin", help="preview isolated native packages",
                                    allow_abbrev=False)
    actions = plugins.add_subparsers(dest="engine_verb", required=True)
    for name in ("plan", "install"):
        action = _verb(actions, name, "plan an isolated package" if name == "plan"
                       else "unavailable in this phase; no package materialization")
        if name == "install":
            action.description = "Unavailable in this phase. No package is materialized or registered."
        action.add_argument("--home", type=Path, required=True)
        action.add_argument("--root", type=Path, required=True, help="separate existing isolated output root")
        action.add_argument("--program", type=Path, required=True, help="explicit portable pyz")
        action.add_argument("--host", choices=harness_plugins.TARGETS, required=True)
        action.add_argument("--host-version", required=True)
        action.add_argument("--scope", required=True)
        action.add_argument("--binding-id", required=True)
        action.add_argument("--worktree", choices=("selected", "same_verified_common_dir"), default="selected")
        action.add_argument("--profile", choices=("web", "desktop", "headless"))
        action.add_argument("--no-read", action="store_true")
        action.add_argument("--legacy-prefix", action="store_true")
        action.add_argument("--auto-capture", action="store_true")
        if name == "install":
            action.add_argument("--confirm", required=True)
            action.add_argument("--confirm-auto-capture")
    for name in ("upgrade", "uninstall"):
        action = _verb(actions, name, "unavailable without a trusted persistent receipt")
        # A receipt path is not interpreted by this staged CLI, even if
        # provided. Never reconstruct a process-local issued receipt from JSON.
        action.add_argument("--receipt", type=Path)
        action.add_argument("--confirm")

    hook = subparsers.add_parser("hook-emit", help="bounded inactive native callback entry",
                                 allow_abbrev=False)
    hook.add_argument("--host", choices=harness_plugins.HOOKS, required=True)


def _input(stream):
    raw = stream.read(MAX_GUIDANCE_INPUT + 1)
    require(type(raw) is bytes and len(raw) <= MAX_GUIDANCE_INPUT, "guidance input size")
    return raw


def _text(stream):
    return _input(stream).decode("utf-8")


def _skill(args, stream):
    verb = args.engine_verb
    if verb == "init":
        guidance_sync.init_guidance(args.home, args.scope)
        return {"status": "ready"}
    if verb == "unlink":
        raise Unavailable("native_mapping_not_wired")
    if verb == "map":
        if args.mode != "plan":
            raise Unavailable("native_mapping_not_wired")
        require(args.target is None and args.kind == "skills", "plan only")
        # Model claims are not model verification. No --verified-model
        # switch, metadata identity, or host discovery in this boundary.
        entry = guidance_sync.plan_skill_entry(args.home, scope=args.scope)
        return {"status": "preview", "entry": entry}
    if verb == "list":
        return {"status": "ready", "skills": guidance_sync.list_skills(args.home, scope=args.scope)}
    if verb == "remove":
        return guidance_sync.remove_skill(args.home, args.name, scope=args.scope)
    require(verb == "add", "unknown skill verb")
    resources = None
    if args.input_format == "json":
        obj = decode(_input(stream))
        require(type(obj) is dict and set(obj) == {"text", "resources"}
                and type(obj["text"]) is str and type(obj["resources"]) is dict
                and all(type(v) is str for v in obj["resources"].values()), "invalid skill document")
        text, resources = obj["text"], obj["resources"]
    else:
        text = _text(stream)
    return guidance_sync.add_skill(args.home, args.name, text, scope=args.scope,
                                   kind=args.kind, satisfied_by=args.satisfied_by, resources=resources)


def _rule(args, stream):
    if args.engine_verb == "read":
        return {"status": "ready", "text": guidance_sync.read_rule(args.home, scope=args.scope)}
    if args.engine_verb == "set":
        return guidance_sync.set_rule(args.home, _text(stream), scope=args.scope)
    require(args.engine_verb == "ref", "unknown rule verb")
    return {"status": "ready", "reference": guidance_sync.rule_reference(
        args.home, scope=args.scope, host=args.host)}


def _plugin_plan(args):
    if args.host in harness_plugins.CHAT:
        # Desktop chat needs an independently checked stdio launch. CLI
        # switches cannot establish that trusted project connection.
        raise Unavailable("trusted_stdio_launch_required")
    return harness_plugins.plan_install(args.root, host=args.host, host_version=args.host_version,
                                        scope=args.scope, binding_id=args.binding_id,
                                        program=args.program, vault=args.home, worktree=args.worktree,
                                        read_enabled=not args.no_read, auto_capture=args.auto_capture,
                                        legacy_prefix=args.legacy_prefix, profile=args.profile)


def _plugin(args):
    if args.engine_verb in ("upgrade", "uninstall"):
        raise Unavailable("trusted_persistent_receipt_required")
    if args.engine_verb == "install":
        # An unwired operation never even resolves the requested paths.
        raise Unavailable("isolated_materialization_not_wired")
    require(args.engine_verb == "plan", "unknown plugin verb")
    return {"status": "preview", "preview": _plugin_plan(args).preview()}


def _hook(args, stream):
    # Only reuse the existing pure frame/screen and dialect-shape parsers.
    # They establish no source or authority; in particular no constructor
    # for NativeAdapter, Client, Binding, or EventProof is called here.
    obj = harness_plugins._frame(harness_plugins.read_event(stream))
    kind, _, original = harness_plugins._parse_event(args.host, obj)
    if kind == "ignored":
        raise Unavailable("native_event_ignored")
    require(kind in ("startup", "compact_start", "input"), "unrecognized callback shape")
    if kind == "input":
        require(type(original) is str and bool(original.strip())
                and len(original.encode("utf-8")) <= harness_plugins.MAX_ORIGINAL, "invalid input shape")
    # Never print a native injection or report successful capture. A raw
    # callback cannot prove source, binding, current authority or delivery.
    # No cache reads, connection attempts, queue or durable state.
    raise Unavailable("trusted_native_binding_required")


def run_cli(args, *, stream=None, output=None):
    """Write one JSON result and return its process exit status."""
    stream = sys.stdin.buffer if stream is None else stream
    output = sys.stdout.buffer if output is None else output
    try:
        if args.command == "skill":
            result = _skill(args, stream)
        elif args.command == "rule":
            result = _rule(args, stream)
        elif args.command == "plugin":
            result = _plugin(args)
        else:
            require(args.command == "hook-emit", "unknown engine command")
            result = _hook(args, stream)
        status = 0
    except guidance_sync.Conflict:
        result, status = {"status": "conflict"}, 1
    except Unavailable as exc:
        result, status = {"status": "unavailable", "reason": str(exc)}, 1
    except ValueError:
        result, status = {"status": "invalid"}, 1
    except Exception:
        # Unexpected implementation/platform failures also fail closed;
        # never write a traceback containing a local input or path.
        result, status = {"status": "error"}, 1
    # The original APIs' success shapes are JSON values. Failure messages
    # do not contain exception strings, raw input or filesystem paths.
    output.write(encode(result) + b"\n")
    return status
