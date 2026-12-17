"""Portable CLI for local project integration."""
from pathlib import Path
import sys

from .client import Client
from .journal import parse
from .operator import operate
from .recovery import Kit
from .security import protected
from .transport import MAX_REQUEST, serve
from .wire import Invalid, require
from .workspace import Workspace, default_config


def register(commands):
    project = commands.add_parser("project", help="install, administer or connect to a local project workspace")
    actions = project.add_subparsers(dest="verb", required=True)
    for verb, description in (
        ("init", "create a fresh private workspace outside your source repository"),
        ("send", "one scoped JSON request on stdin; no owner actions"),
        ("serve", "scoped JSON Lines session on stdin/stdout"),
        ("mcp", "scoped MCP tools on stdin/stdout"),
        ("worker", "digest the private queue, structured-only unless a local endpoint is approved"),
        ("intake", "owner-only preview and import of one selected original"),
        ("admin", "trusted owner only: one JSON action on stdin"),
        ("console", "trusted owner only: interactive review and workspace controls"),
        ("restore", "trusted owner only: restore to a new paused workspace"),
    ):
        p = actions.add_parser(verb, help=description)
        p.add_argument("--home", type=Path, required=True)
        if verb == "restore":
            p.add_argument("--archive", type=Path, required=True)
            p.add_argument("--kit", type=Path, required=True)
            p.add_argument("--admitted", action="store_true", help="restricted environment independently verified")
            continue
        p.add_argument("--scope", default="project")
        if verb == "intake":
            p.add_argument("--file", type=Path, required=True)
            p.add_argument("--id", required=True)
            p.add_argument("--level")
            p.add_argument("--context")
            p.add_argument("--edition", default="v1")
            p.add_argument("--inspection", type=Path)
            p.add_argument("--approve")
        if verb == "worker":
            p.add_argument("--once", action="store_true")
            p.add_argument("--interval", type=int, default=10)
            p.add_argument("--batch", type=int, default=5)
            p.add_argument("--budget", type=int, help="maximum attempts; required for a continuous model run")
            p.add_argument("--timeout", type=int, default=60)
            p.add_argument("--sample", type=int, default=0, help="extra checks per idle round")
            p.add_argument("--local-port", type=int, help="previously approved loopback model port")
        if verb in ("send", "serve", "mcp", "worker"):
            p.add_argument("--profile", default="local")
        if verb in ("admin", "send"):
            p.add_argument("--from", dest="input", type=Path, help="explicit JSON request file instead of stdin")
        if verb == "init":
            p.add_argument("--config", type=Path, help="reviewed workspace configuration")


def request(path, limit):
    if path:
        with path.open("rb") as f:
            data = f.read(limit+1)
    else:
        data = sys.stdin.buffer.read(limit+1)
    require(len(data) <= limit, "request too large")
    return parse(data)


def run(args):
    try:
        if args.verb == "restore":
            return Kit(args.kit).restore(args.archive, args.home, admitted=args.admitted)
        if args.verb == "init":
            cfg = request(args.config, MAX_REQUEST) if args.config else default_config(args.scope)
            w = Workspace.create(args.home, cfg)
            return {"status": "initialized", "policy": w.policy,
                    "authority": "markdown-git", "scopes": sorted(w.config["scopes"])}
        w = Workspace(args.home)
        if args.verb == "intake":
            from .intake import intake
            return intake(w, args.scope, path=args.file, external=args.id, level=args.level,
                          edition=args.edition, inspection=args.inspection,
                          context=args.context, approve=args.approve)
        if args.verb == "console":
            from .console import run_console
            return run_console(w, args.scope)
        if args.verb == "admin":
            return operate(w, args.scope, request(args.input, 48*1024*1024))
        c = Client(w, args.scope, args.profile)
        if args.verb == "worker":
            from .worker import run as run_worker
            return run_worker(c, args)
        if args.verb == "send":
            try:
                require(not protected(c.session.profile.limit), "sensitive requests need a stateful broker")
                return c.call(request(args.input, MAX_REQUEST))
            finally:
                c.close()
        serve(c, sys.stdin.buffer, sys.stdout.buffer, mcp=args.verb == "mcp")
        return None
    except Invalid:
        raise
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError) as exc:
        raise Invalid("malformed project request") from exc
