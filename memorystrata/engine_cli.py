"""Local operator CLI wiring; not a host identity or permission entry point."""
from __future__ import annotations

from datetime import date
from pathlib import Path
import re
import sys

from . import guidance_sync, harness_plugins
from .wire import Invalid, decode, encode, require

COMMANDS = frozenset(("skill", "rule", "plugin", "hook-emit", "engine"))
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
    mapping = _verb(actions, "map", "preview guidance or check an explicit static mapping")
    _home(mapping)
    mapping.add_argument("--mode", choices=("plan", "directory", "antigravity"), default="plan")
    mapping.add_argument("--target", type=Path)
    mapping.add_argument("--kind", choices=("skills", "rules"), default="skills")
    mapping.add_argument("--preview", action="store_true", help="read-only static closure")
    mapping.add_argument("--expected-closure", help="candidate identity, not an owner receipt")
    unlink = _verb(actions, "unlink", "retire only an exact registered mapping")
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

    plugins = subparsers.add_parser("plugin", help="preview and explicitly confirm isolated native packages",
                                    allow_abbrev=False)
    actions = plugins.add_subparsers(dest="engine_verb", required=True)
    for name in ("plan", "install"):
        action = _verb(actions, name, "plan an isolated package" if name == "plan"
                       else "materialize a confirmed isolated package and register its bound hook")
        if name == "install":
            action.description = "A receipt is valid only in its issuing process. This does not install into a real host."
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
        action = _verb(actions, name, "unavailable across independent CLI processes under receipt scheme A")
        # A path is never interpreted as a process-local issued receipt.
        action.add_argument("--receipt", type=Path)
        action.add_argument("--confirm")

    engine = subparsers.add_parser("engine", help="manage the explicitly selected local memory engine",
                                   allow_abbrev=False)
    actions = engine.add_subparsers(dest="engine_verb", required=True)
    for name, help_text in (("start", "start or connect to the selected engine"),
                            ("status", "inspect the running engine without starting it"),
                            ("stop", "request orderly shutdown of a running engine"),
                            ("mute", "mute new automatic capture"),
                            ("unmute", "resume new automatic capture")):
        action = _verb(actions, name, help_text)
        action.add_argument("--home", type=Path, required=True, help="explicit existing local vault")
        action.add_argument("--scope", help="optional capture-control scope")
    digest = _verb(actions, "digest", "authorize finite attempts on newly captured originals of one binding")
    digest.add_argument("--home", type=Path, required=True)
    digest.add_argument("--binding-id", required=True)
    digest.add_argument("--attempts", type=int, required=True, help="0 disables; at most 64 original assessments")
    hook = subparsers.add_parser("hook-emit", help="bounded explicitly bound native callback entry",
                                 allow_abbrev=False)
    hook.add_argument("--host", choices=harness_plugins.HOOKS, required=True)
    hook.add_argument("--home", type=Path, help="explicit existing local vault in an installed hook command")
    hook.add_argument("--binding-id", help="fixed registered binding in the hook command, not in stdin")
    hook.add_argument("--scope", help="optional expected scope of the registered binding")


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
        # Delegate target/record/ownership checks and precise removal to the
        # existing guidance implementation. No generic filesystem deletion.
        return guidance_sync.unlink_target(args.home, args.target)
    if verb == "map":
        # No host discovery or trusted model identity from CLI switches.
        if args.mode == "plan":
            require(args.target is None and args.kind == "skills" and not args.preview
                    and args.expected_closure is None, "plan only")
            entry = guidance_sync.plan_skill_entry(args.home, scope=args.scope)
            return {"status": "preview", "entry": entry}
        require(args.target is not None and args.target.is_absolute(), "absolute target required")
        require(args.mode == "directory" or (args.mode == "antigravity" and args.kind == "skills"),
                "invalid static mapping mode or kind")
        if args.preview:
            require(args.expected_closure is None, "preview only")
            return guidance_sync.plan_static_mapping(args.home, args.target, scope=args.scope,
                                                     mode=args.mode, kind=args.kind)
        if args.mode == "directory":
            return guidance_sync.map_directory(args.home, args.target, scope=args.scope,
                                               kind=args.kind, expected_closure=args.expected_closure)
        return guidance_sync.map_antigravity(args.home, args.target, scope=args.scope,
                                             verified_model=None, expected_closure=args.expected_closure)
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


def _materialize_plugin(args):
    require(args.host in harness_plugins.HOOKS, "only the main native hook targets can register")
    require(args.auto_capture or args.confirm_auto_capture is None,
            "capture confirmation without selection")
    plan = _plugin_plan(args)
    # The original API verifies the exact preview, program, file identities
    # and independent auto-capture confirmation. Only it can issue a receipt.
    receipt = harness_plugins.apply_install(plan, confirm=args.confirm,
                                            auto_capture_confirm=args.confirm_auto_capture)
    require(type(receipt) is harness_plugins.InstallReceipt and receipt.preview_id == args.confirm,
            "installation was not confirmed")
    return plan, receipt


def _hook_command(plan):
    # A transparent argument-array description for the explicitly selected
    # operator. No shell quoting, vendor config edit or claimed installation.
    return {"command": sys.executable,
            "args": ["-I", str(plan.program), "hook-emit", "--host", plan.host,
                     "--home", str(plan.vault), "--binding-id", plan.binding_id,
                     "--scope", plan.scope]}


def _plugin(args):
    if args.engine_verb in ("upgrade", "uninstall"):
        # By scheme A the issued object cannot be recreated across CLI
        # processes. In particular never read --receipt from disk.
        raise Unavailable("in_process_receipt_required")
    if args.engine_verb == "install":
        if args.host not in harness_plugins.HOOKS:
            raise Unavailable("native_binding_not_supported")
        from . import engine_service
        plan, receipt = _materialize_plugin(args)
        # Registration is separate from the process-local installation
        # receipt and only follows the original successful materialization.
        # If registration/verification fails, the materialized package may
        # remain and its registration is unknown. Do not delete or retry it.
        try:
            registered = engine_service.register_binding(
                plan.vault, binding_id=plan.binding_id, host=plan.host,
                scope=plan.scope, read_enabled=plan.read_enabled, auto_capture=plan.auto_capture)
            require(registered == {"status": "ready"}
                    and engine_service.binding_registered(
                        plan.vault, plan.binding_id, host=plan.host, scope=plan.scope) is True,
                    "binding registration not confirmed")
        except Exception:
            return {"status": "unavailable", "reason": "binding_registration_unconfirmed",
                    "materialized": True, "registration": "unconfirmed",
                    "native_install_verified": False, "receipt_lifetime": "current_process_only"}
        # Retain receipt within this process until the normal return; never
        # export it, synthesize an issuer, or persist it as a new authority.
        return {"status": "installed", "materialized": True, "binding_registered": True,
                "native_install_verified": False, "receipt_lifetime": "current_process_only",
                "auto_capture": plan.auto_capture, "hook_command": _hook_command(plan)}
    require(args.engine_verb == "plan", "unknown plugin verb")
    return {"status": "preview", "preview": _plugin_plan(args).preview()}


# Only the service's explicit, fixed state vocabulary can cross this CLI.
_SERVICE_STATES = frozenset(("queued", "pending", "denied", "ignored", "manual_required",
                             "permission_required", "budget_exceeded", "stale", "busy",
                             "unavailable", "conflict", "discarded", "workspace_paused", "revoked",
                             "capture_muted", "work_paused", "rejected", "unverified",
                             "unsupported", "cleanup_unconfirmed", "session_refresh_required"))
_STATUS_FIELDS = ("program_digest", "vault_scope", "published_commit_oid",
                  "active_sessions", "queue_depth", "capture_muted",
                  "workspace_paused", "revoked", "work_paused", "digest_pending",
                  "cleanup_unconfirmed", "stopping", "native_route_ready")


def _request(home, body, *, start):
    # The selected workspace and installation are operator configuration.
    # The real service, not a short-lived CLI, owns the Client and authority.
    from . import engine_service
    try:
        with engine_service.ensure_engine(home, start=start) as client:
            reply = client.request(body)
    except engine_service.EngineUnavailable:
        # Do not echo a transport exception, endpoint, path or input.
        raise Unavailable("engine_unavailable") from None
    require(type(reply) is dict and type(reply.get("status")) is str,
            "invalid engine response")
    return reply


def _state(reply):
    state = reply["status"]
    require(state in _SERVICE_STATES, "unknown engine status")
    # Only explicitly documented fixed diagnostics may accompany this state.
    # No arbitrary service error or additional response data is exposed.
    # session_refresh_required deliberately goes through the status-only
    # branch: neither the old session nor a retry is authorized by this reply.
    if state == "manual_required" and reply.get("reason") in (
            "missing_native_turn_id", "compaction_revalidation_required"):
        return {"status": state, "reason": reply["reason"]}
    if state in ("denied", "discarded") and reply.get("reason") == "capture_muted":
        return {"status": state, "reason": "capture_muted"}
    return {"status": state}


def _engine_status(reply):
    if reply["status"] != "ready":
        return _state(reply)
    require(all(k in reply for k in _STATUS_FIELDS), "incomplete engine status")
    digest, oid = reply["program_digest"], reply["published_commit_oid"]
    require(type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest)
            and reply["vault_scope"] == "private"
            and (oid is None or type(oid) is str and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid))
            and all(type(reply[k]) is int and reply[k] >= 0 for k in ("active_sessions", "queue_depth"))
            and all(type(reply[k]) is bool for k in ("capture_muted", "workspace_paused", "revoked",
                                                    "work_paused", "digest_pending", "cleanup_unconfirmed", "stopping",
                                                    "native_route_ready")),
            "invalid engine status")
    return {"status": "ready", **{k: reply[k] for k in _STATUS_FIELDS}}


def _engine(args):
    verb = args.engine_verb
    require(args.home.is_absolute(), "select an explicit local vault")
    if verb == "digest":
        from .engine_service import configure_native_digest
        return configure_native_digest(args.home, args.binding_id, args.attempts)
    if verb in ("start", "status", "stop"):
        # This engine is one per vault; never silently turn a scoped stop
        # into a whole-vault stop.
        require(args.scope is None, "vault-wide operation")
    if verb in ("start", "status"):
        return _engine_status(_request(args.home, {"op": "status"}, start=verb == "start"))
    if verb == "stop":
        reply = _request(args.home, {"op": "control", "action": "shutdown"}, start=False)
        if reply["status"] == "stopping":
            # Acknowledged shutdown is not evidence that the process exited.
            return {"status": "stopping"}
        return _state(reply)
    require(verb in ("mute", "unmute") and
            (args.scope is None or harness_plugins._identity(args.scope)), "invalid capture-control scope")
    reply = _request(args.home, {"op": "control", "action": "mute_capture",
                                 "scope": args.scope, "muted": verb == "mute"}, start=False)
    return {"status": "ready"} if reply["status"] == "ready" else _state(reply)


def _validate_persona_metadata(kind, reply):
    # Only current, verified startup can carry this body-free resolution
    # metadata. Check its fixed schema without using it as authorization
    # or adding either data or fields to a native callback.
    if "persona" not in reply:
        return
    meta = reply["persona"]
    require(kind == "startup" and type(meta) is dict, "invalid persona metadata")
    status = meta.get("status")
    if status == "unverified":
        require(set(meta) == {"status", "mounted"} and meta["mounted"] is False,
                "invalid persona metadata")
        return
    require(status in ("ready", "unmounted", "tampered", "dormant",
                       "handover_required", "permission_required")
            and type(meta.get("mounted")) is bool
            and meta["mounted"] == (status == "ready")
            and meta.get("mode") in ("off", "scoped", "global"),
            "invalid persona metadata")
    fields = {"status", "mounted", "mode"}
    if status == "permission_required":
        fields.add("required_level")
        require(meta.get("required_level") in ("sensitive", "restricted"),
                "invalid persona metadata")
    require(set(meta) == fields, "invalid persona metadata")


def _navigation_reply(host, kind, reply):
    if reply["status"] == "ready":
        # An explicitly capture-only registration may initialize its scope
        # without granting a navigation read. Do not inject a body.
        return {"status": "ready"}
    if reply["status"] != "selected":
        return _state(reply)
    text = reply.get("text")
    require(reply.get("navigation_only") is True and type(text) is str and bool(text.strip())
            and type(reply.get("lines")) is int and reply["lines"] == len(text.splitlines())
            and type(reply.get("bytes")) is int and reply["bytes"] == len(text.encode("utf-8"))
            and type(reply.get("truncated")) is bool, "invalid navigation response")
    _validate_persona_metadata(kind, reply)
    # The original formatter adds the actual navigation/compaction notice
    # and retains every complete qualified value. Count its final envelope
    # as well; do not truncate to squeeze in an oversized result.
    formatted = harness_plugins.encode_startup(host, text, compact=kind == "compact_start")
    if len(encode(formatted)) + 1 > harness_plugins.MAX_NAV_BYTES:
        return {"status": "budget_exceeded"}
    return formatted


def _capture_reply(reply):
    if reply["status"] in ("received", "already_recorded"):
        # Both are actual authority receipts; only the engine can know
        # whether a write was new or an exact earlier publication. Never pass
        # that internal ID, the original, or an arbitrary dict to the hook.
        receipt = reply.get("receipt")
        require(type(receipt) is str and re.fullmatch(r"r-[0-9a-f]{52}", receipt),
                "publication was not confirmed")
        return {"status": reply["status"]}
    return _state(reply)


def _hook(args, stream):
    # A bounded original host frame; no payload path is opened. The registry
    # held by the same-account trusted service chooses the actual authority.
    obj = harness_plugins._frame(harness_plugins.read_event(stream))
    kind, _, original = harness_plugins._parse_event(args.host, obj)
    bound = args.home is not None or args.binding_id is not None or args.scope is not None
    if bound:
        require(args.home is not None and args.home.is_absolute()
                and harness_plugins._identity(args.binding_id)
                and (args.scope is None or harness_plugins._identity(args.scope)),
                "explicit registered hook configuration required")
    if kind == "ignored":
        if not bound:
            raise Unavailable("native_event_ignored")
        # No service, authorization or IO for an event with no work.
        return {}
    if kind == "manual_required" and bound:
        return {"status": "manual_required"}
    require(kind in ("startup", "compact_start", "input"), "unrecognized callback shape")
    if kind == "input":
        require(type(original) is str and bool(original.strip())
                and len(original.encode("utf-8")) <= harness_plugins.MAX_ORIGINAL, "invalid input shape")
    if not bound:
        raise Unavailable("trusted_native_binding_required")
    # A caller's named binding is not evidence it has been registered. Do not
    # wake an engine for an absent or mismatched binding. The real dispatcher
    # checks it again after connection under the shared registration authority.
    from . import engine_service
    try:
        registered = engine_service.binding_registered(
            args.home, args.binding_id, host=args.host, scope=args.scope)
    except engine_service.EngineUnavailable as exc:
        # This is the preflight only: no business RPC has been sent.
        # Use fixed public states, not a false "not registered" or raw error.
        if exc.code in ("busy", "timeout"):
            return {"status": "busy"}
        raise Unavailable("engine_unavailable") from None
    if registered is not True:
        raise Unavailable("trusted_native_binding_required")
    op = {"startup": "session_start", "compact_start": "compact_start", "input": "capture"}[kind]
    body = {"op": op, "binding": args.binding_id, "host": args.host,
            "event": obj, "day": date.today().isoformat()}
    if args.scope is not None:
        body["scope"] = args.scope
    # On absence/timeout fail closed; do not create a Client in this short
    # process, read an old cache, guess a turn or replay a possible write.
    # Only the service may renew a clean natural TTL on an authorized read;
    # a session_refresh_required response is returned without retry.
    reply = _request(args.home, body, start=True)
    if kind == "input":
        checked = _capture_reply(reply)
        if checked["status"] in ("received", "already_recorded"):
            return harness_plugins.encode_capture_success(args.host)
        return checked
    return _navigation_reply(args.host, kind, reply)


def run_cli(args, *, stream=None, output=None, errors=None):
    """Write the selected host dialect or an ordinary command JSON result."""
    stream = sys.stdin.buffer if stream is None else stream
    output = sys.stdout.buffer if output is None else output
    try:
        if args.command == "skill":
            result = _skill(args, stream)
        elif args.command == "rule":
            result = _rule(args, stream)
        elif args.command == "plugin":
            result = _plugin(args)
        elif args.command == "engine":
            result = _engine(args)
        else:
            require(args.command == "hook-emit", "unknown engine command")
            result = _hook(args, stream)
        status = 0
        if args.command in ("engine", "hook-emit", "plugin") and result is not None and result.get("status") in _SERVICE_STATES:
            # A queued item is not a committed receipt; it is a successful
            # admission only. Ignores and actual publications are distinct.
            if result["status"] not in ("queued", "ignored"):
                status = 1
    except guidance_sync.OwnerReceiptNotWired:
        result, status = {"status": "unavailable", "reason": "owner_receipt_not_wired",
                          "owner_receipt_verified": False, "host_load_verified": False}, 1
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
    if args.command == "hook-emit" and args.host == "codex":
        if result is None or result == {} or result.get("status") in ("ready", "ignored"):
            return 0
        if "status" in result:
            # Failure diagnostics are not injected; code 2 would block the turn.
            (sys.stderr.buffer if errors is None else errors).write(encode(result) + b"\n")
            return 1
    output.write(encode(result) + b"\n")
    return status
