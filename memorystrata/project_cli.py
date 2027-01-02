"""Portable CLI for local project integration."""
import json
from pathlib import Path
import unicodedata
import sys

from .adapters import RENDERERS, codex_table as codex_table, render
from .book import name
from .client import Client
from .journal import parse
from .operator import operate
from .recovery import Kit
from .security import protected
from .transport import MAX_REQUEST, serve
from .wire import DEFAULT_EDITION, Invalid, require
from .workspace import Workspace, default_config


def register(commands):
    project = commands.add_parser("project", help="install, administer or connect to a local project workspace")
    actions = project.add_subparsers(dest="verb", required=True)
    for verb, description in (
        ("init", "create a fresh private workspace outside your source repository"),
        ("connect", "show a portable client setup; never edit your host configuration"),
        ("hook", "process one enabled project event; never reads transcript files"),
        ("health", "read scoped health diagnostics; never an action proof"),
        ("triage", "inspect scoped review suggestions without sending or deciding"),
        ("send", "one scoped JSON request on stdin; no owner actions"),
        ("handoff", "read or explicitly replace the exact task checkpoint"),
        ("revalidate", "reload current navigation in a new ordinary session; not an action proof"),
        ("serve", "scoped JSON Lines session on stdin/stdout"),
        ("mcp", "scoped MCP tools on stdin/stdout"),
        ("worker", "digest the private queue, structured-only unless a local endpoint is approved"),
        ("calibrate", "owner-only measurement preview, publication or channel binding"),
        ("draft", "owner-only stage, review, or confirm a Markdown state correction"),
        ("intake", "owner-only preview and import of one selected original"),
        ("intake-batch", "owner-only preview and atomic intake of an explicit list of text originals"),
        ("admin", "trusted owner only: one JSON action on stdin"),
        ("console", "trusted owner only: interactive review and workspace controls"),
        ("verify-backup", "trusted owner only: check an ordinary private backup without restoring"),
        ("restore", "trusted owner only: restore to a new paused workspace"),
    ):
        aliases = ["memory_"+verb] if verb in ("triage", "health") else []
        p = actions.add_parser(verb, aliases=aliases, help=description)
        p.set_defaults(verb=verb)
        if verb == "verify-backup":
            p.add_argument("--archive", type=Path, required=True)
            p.add_argument("--kit", type=Path, required=True)
            continue
        p.add_argument("--home", type=Path, required=True)
        if verb == "restore":
            p.add_argument("--archive", type=Path, required=True)
            p.add_argument("--kit", type=Path, required=True)
            p.add_argument("--admitted", action="store_true", help="restricted environment independently verified")
            continue
        p.add_argument("--scope", default="project")
        if verb == "connect":
            p.add_argument("--format", choices=(*RENDERERS, "hooks"), default="json")
            p.add_argument("--root", type=Path, help="approved project directory for optional hook config")
        if verb == "handoff":
            p.add_argument("--task", required=True)
            p.add_argument("--level", required=True)
            p.add_argument("--write", action="store_true", help="replace the five fields from JSON stdin")
            generation = p.add_mutually_exclusive_group()
            generation.add_argument("--expected-generation", metavar="GEN",
                                    help="the previously observed current task generation")
            generation.add_argument("--acquire-generation", action="store_true",
                                    help="read the named task's current generation without previous or content")
            previous = p.add_mutually_exclusive_group()
            # Preserve the unambiguous prefixes of the existing --previous
            # flag when adding a second long option with that same prefix.
            previous.add_argument("--previous", "--pre", "--prev", "--previ", "--previo", "--previou",
                                  metavar="VERSION", help="the previously read checkpoint version")
            previous.add_argument("--previous-none", action="store_true",
                                  help="explicitly no observed checkpoint, only with --expected-generation")
        if verb == "revalidate":
            p.add_argument("--day", required=True)
            selection = p.add_mutually_exclusive_group()
            selection.add_argument("--task", help="reload only the named active task")
            selection.add_argument("--snapshot", help="verify only; an old connection's handle cannot transfer")
        if verb == "hook":
            p.add_argument("--binding", required=True)
        if verb == "calibrate":
            p.add_argument("--plan", type=Path, required=True)
            p.add_argument("--approve")
        if verb == "draft":
            p.add_argument("--file", type=Path, required=True)
            p.add_argument("--anchor")
            p.add_argument("--day")
            p.add_argument("--reason")
            p.add_argument("--approve")
        if verb == "intake":
            p.add_argument("--file", type=Path, required=True)
            p.add_argument("--id", required=True)
            p.add_argument("--level")
            p.add_argument("--context")
            p.add_argument("--target", dest="targets", action="append",
                           help="one checked affected field; repeat only if the full range is known")
            p.add_argument("--edition", default=DEFAULT_EDITION)
            p.add_argument("--inspection", type=Path)
            p.add_argument("--approve")
        if verb == "intake-batch":
            p.add_argument("--manifest", type=Path, required=True)
            p.add_argument("--approve")
        if verb == "worker":
            p.add_argument("--once", action="store_true")
            p.add_argument("--focus", metavar="FIELD",
                           help="with --once, prefer fresh originals with this declared field")
            p.add_argument("--interval", type=int, default=10)
            p.add_argument("--batch", type=int, default=5)
            p.add_argument("--budget", type=int, help="maximum attempts; required for a continuous model run")
            p.add_argument("--timeout", type=int, default=60)
            p.add_argument("--sample", type=int, default=0, help="extra checks per idle round")
            p.add_argument("--local-port", type=int, help="previously approved loopback model port")
            p.add_argument("--review-undated", action="store_true",
                           help="opt-in standing decision trial with unknown dates; never auto-confirms them")
        if verb in ("triage", "health"):
            p.add_argument("--level", required=True)
        if verb == "triage":
            p.add_argument("--cap", type=int, required=True)
        if verb == "health":
            p.add_argument("--reference-day", required=True)
            p.add_argument("--candidate-age-days", type=int, required=True)
        if verb in ("send", "serve", "mcp", "worker", "connect", "triage", "health", "handoff", "revalidate"):
            p.add_argument("--profile", default="local")
        if verb in ("send", "serve", "mcp", "connect", "handoff", "revalidate"):
            p.add_argument("--harness", help="optional privacy-safe harness identifier (e.g. codex, antigravity)")
        if verb in ("admin", "send"):
            p.add_argument("--from", dest="input", type=Path, help="explicit JSON request file instead of stdin")
        if verb == "init":
            p.add_argument("--config", type=Path, help="reviewed workspace configuration")
            p.add_argument("--device-id", help="privacy-safe logical device identifier for this machine")


def request(path, limit):
    if path:
        with path.open("rb") as f:
            data = f.read(limit+1)
    else:
        data = sys.stdin.buffer.read(limit+1)
    require(len(data) <= limit, "request too large")
    return parse(data)


def connection(c, program, interpreter):
    """Only for the ordinary, low-risk client. Never generate owner commands."""
    require(program is not None and interpreter, "first build and run the portable .pyz")
    p = c.session.profile
    require(c.w.config["levels"] == ["private"] and p.limit == "private"
            and p.automatic == "private" and p.collect and p.process
            and not p.raw_access and p.loopback_port is None,
            "automatic configuration requires a private trial profile")
    # Preserve the selected virtual environment rather than resolving
    # interpreter symlinks. Resolve the zipapp itself once, at setup time.
    py, app = Path(interpreter).absolute(), Path(program).resolve(strict=True)
    require(py.is_file() and app.is_file() and app.suffix == ".pyz", "check the installation")
    args = ["-I", str(app), "project", "mcp", "--home", str(c.w.root), "--scope", c.scope]
    if c.profile != "local":
        args += ["--profile", c.profile]
    if c.harness is not None:
        args += ["--harness", c.harness]
    require(all(unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Zl", "Zp")
                for value in [str(py), *args] for ch in value), "unsupported path characters")
    require(all("${" not in value for value in [str(py), *args]),
            "host setup requires literal paths and arguments")
    return {"command": str(py), "args": args}


def _one_shot_handoff(c, args):
    req = {"action": "handoff", "task": args.task, "level": args.level}
    if args.acquire_generation:
        require(not args.write and args.expected_generation is None and
                args.previous is None and not args.previous_none,
                "--acquire-generation is read only and excludes previous")
        req["expected_generation"] = None
    elif args.expected_generation is not None:
        require(name(args.expected_generation), "invalid expected generation")
        require((args.previous is not None) != args.previous_none,
                "--expected-generation requires --previous or --previous-none")
        req.update(expected_generation=args.expected_generation,
                   previous=None if args.previous_none else args.previous)
    else:
        require(not args.previous_none, "--previous-none requires --expected-generation")
        if not args.write:
            require(args.previous is None, "--previous requires --write")
    if args.write:
        content = request(None, MAX_REQUEST)
        require(type(content) is dict, "handoff write requires a JSON object")
        req["content"] = content
        if args.expected_generation is None:
            req["previous"] = args.previous
    return c.call(req)


def _one_shot_revalidate(c, args):
    # A fresh Client owns no snapshots from earlier processes. Never
    # replace a failed verification with a successful unrelated reload.
    if args.snapshot is not None:
        result = c.call({"action": "refresh", "snapshot": args.snapshot, "day": args.day})
        return {"status": result["status"]}
    req = {"action": "start", "day": args.day}
    if args.task is not None:
        req.update(task=args.task, task_mode="exact")
    loaded = c.call(req)
    if loaded["status"] != "selected":
        return {"status": loaded["status"]}
    result = c.call({"action": "refresh", "snapshot": loaded["snapshot"], "day": args.day})
    if result["status"] != "ready":
        return {"status": result["status"]}
    # The process will now close the Client. No reusable snapshot, pin or
    # inherited authorization leaves this command. This is navigation only.
    return {"status": "reloaded", **{k: loaded[k] for k in
            ("tasks", "items", "guidance", "pending", "truncated")}}


def run(args):
    try:
        if args.verb == "verify-backup":
            try:
                return Kit(args.kit).verify_backup(args.archive)
            except (Invalid, OSError, ValueError, KeyError, TypeError, AttributeError,
                    RecursionError, OverflowError, RuntimeError) as exc:
                # Unlike admin diagnostics this answer may be copied into a
                # readiness report: do not echo file paths, fields or data.
                raise Invalid("backup preflight failed") from exc
        if args.verb == "restore":
            return Kit(args.kit).restore(args.archive, args.home, admitted=args.admitted)
        if args.verb == "init":
            cfg = request(args.config, MAX_REQUEST) if args.config else default_config(args.scope)
            w = Workspace.create(args.home, cfg, device_id=args.device_id)
            return {"status": "initialized", "policy": w.policy, "device_id": w.device_id,
                    "authority": "markdown-git", "scopes": sorted(w.config["scopes"])}
        if args.verb == "hook":
            from .hook import dispatch
            return dispatch(args.home, args.scope, args.binding, sys.stdin.buffer)
        w = Workspace(args.home)
        if args.verb == "calibrate":
            from .measurement import calibrate
            return calibrate(w, args.scope, request(args.plan, 4*1024*1024), approve=args.approve)
        if args.verb == "draft":
            from .draft import edit
            return edit(w, args.scope, args.file, anchor=args.anchor, day=args.day,
                        reason=args.reason, approve=args.approve)
        if args.verb == "intake":
            from .intake import intake
            return intake(w, args.scope, path=args.file, external=args.id, level=args.level,
                          edition=args.edition, inspection=args.inspection,
                          context=args.context, targets=args.targets, approve=args.approve)
        if args.verb == "intake-batch":
            from .intake import batch_intake
            return batch_intake(w, args.scope, manifest=args.manifest, approve=args.approve)
        if args.verb == "console":
            from .console import run_console
            return run_console(w, args.scope)
        if args.verb == "admin":
            return operate(w, args.scope, request(args.input, 48*1024*1024))
        if args.verb == "connect":
            c = Client(w, args.scope, args.profile, harness=args.harness)
            try:
                entry = connection(c, getattr(__loader__, "archive", None), sys.executable)
                if args.root is not None:
                    require("${" not in str(args.root), "host setup requires literal paths")
                if args.format == "hooks":
                    require(c.profile == "local", "hooks accept only the ordinary profile")
                    from .hook import template
                    return template(c, entry, args.root)
                require(args.root is None, "--root only applies to hook setup")
                setup = render(args.format, entry)
                if isinstance(setup, str):
                    sys.stdout.buffer.write(setup.encode("utf-8"))
                    return None
                return setup
            finally:
                c.close()
        c = Client(w, args.scope, args.profile, harness=getattr(args, "harness", None))
        if args.verb == "worker":
            from .worker import run as run_worker
            return run_worker(c, args)
        if args.verb in ("handoff", "revalidate"):
            try:
                # A fresh process cannot carry earlier session taint,
                # including public/private mixtures below protected.
                require(len(w.config["levels"]) == 1
                        and not protected(w.config["levels"][0])
                        and not protected(c.session.profile.limit),
                        "mixed or sensitive requests need a stateful broker")
                if args.verb == "handoff":
                    return _one_shot_handoff(c, args)
                return _one_shot_revalidate(c, args)
            finally:
                c.close()
        if args.verb in ("send", "health", "triage"):
            try:
                require(not protected(c.session.profile.limit), "sensitive requests need a stateful broker")
                if args.verb == "health":
                    return c.call({"action": "health", "level": args.level, "reference_day": args.reference_day,
                                   "candidate_age_days": args.candidate_age_days})
                if args.verb == "triage":
                    return c.call({"action": "triage", "level": args.level, "cap": args.cap})
                return c.call(request(args.input, MAX_REQUEST))
            finally:
                c.close()
        serve(c, sys.stdin.buffer, sys.stdout.buffer, mcp=args.verb == "mcp")
        return None
    except Invalid:
        raise
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError) as exc:
        raise Invalid("malformed project request") from exc
