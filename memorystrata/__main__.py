"""Local operator CLI. Markdown/Git by default; --db explicitly selects legacy SQLite."""
import argparse
from pathlib import Path
import platform
import shutil
import sys
from tempfile import TemporaryDirectory

from . import __version__, authority
from .ledger import Invalid, replay
from .wire import project_policy, ORDER, decode, encode, require, sha

MAX_INPUT = 64 * 1024 * 1024


def _destination(p):
    targets = p.add_mutually_exclusive_group()
    targets.add_argument("--repo", type=Path, help="Markdown/Git authority (default: ~/.memorystrata.git)")
    targets.add_argument("--db", type=Path, help="explicit legacy SQLite ledger, not an index")


def parser():
    p = argparse.ArgumentParser(prog="memorystrata", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    cmds = p.add_subparsers(dest="command", required=True)
    from . import engine_cli, persona, project_cli
    project_cli.register(cmds)
    persona.register_cli(cmds)
    engine_cli.register_cli(cmds)
    cmds.add_parser("doctor", help="show runtime prerequisites and SQLite version")
    d = cmds.add_parser("demo", help="run the synthetic acceptance scenario")
    d.add_argument("--out", type=Path, help="keep databases in a new directory")
    d.add_argument("--git", action="store_true", help="also exercise real Markdown/Git")
    isolation = cmds.add_parser("isolation-demo", help="run synthetic application-boundary tests; no OS isolation")
    isolation.add_argument("--out", type=Path, help="keep only synthetic artifacts in a new directory")
    migrate = cmds.add_parser("migrate", help="copy and verify one legacy ledger without editing it")
    migrate.add_argument("--from-db", type=Path, required=True)
    migrate.add_argument("--repo", type=Path, required=True, help="new Markdown/Git target")
    new = cmds.add_parser("init", help="create a new ledger")
    _destination(new)
    new.add_argument("--level", choices=ORDER, default="private")
    for name in ("apply", "query", "evidence", "status", "scan", "export", "restore"):
        sub = cmds.add_parser(name)
        _destination(sub)
        if name in ("query", "evidence"):
            cutoff = sub.add_mutually_exclusive_group()
            cutoff.add_argument("--version", type=int)
            cutoff.add_argument("--known-at", help="UTC publication time, e.g. 2031-03-06T10:00:00Z")
        if name == "query":
            for key in ("scope", "anchor", "valid-at"):
                sub.add_argument("--" + key, required=True)
        if name == "evidence":
            sub.add_argument("--id", required=True)
            sub.add_argument("--revision", type=int, required=True)
        if name == "scan":
            sub.add_argument("--after", type=int, required=True)
            sub.add_argument("--through", type=int)
        if name == "apply":
            sub.add_argument("--from", type=Path, dest="input", required=True)
        if name == "restore":
            sub.add_argument("--from", type=Path, dest="input", required=True)
        if name == "export":
            sub.add_argument("--out", type=Path, required=True)
    manual = cmds.add_parser("manual", help="review and publish a synthetic Markdown correction")
    commands = manual.add_subparsers(dest="manual_command", required=True)
    for action in ("init", "demo"):
        lab = commands.add_parser(action)
        lab.add_argument("--out", type=Path, required=action=="init")
    for action in ("stage", "review", "apply", "query"):
        sub = commands.add_parser(action)
        sub.add_argument("--repo", type=Path, required=True)
        sub.add_argument("--scope", required=True)
        if action!="query":
            sub.add_argument("--work", type=Path, required=True)
        if action=="stage":
            sub.add_argument("--record", required=True)
            sub.add_argument("--at", required=True, help="synthetic UTC publication time")
        if action=="apply":
            sub.add_argument("--approve", required=True, help="exact approval digest from review")
        if action=="query":
            sub.add_argument("--anchor", required=True)
            sub.add_argument("--valid-at", required=True)
            cutoff = sub.add_mutually_exclusive_group()
            cutoff.add_argument("--version", type=int)
            cutoff.add_argument("--known-at")
    for name in ("git-restore", "git-export"):
        sub = cmds.add_parser(name, help="Markdown/Git migration alias")
        sub.add_argument("--repo", type=Path, required=True)
        if name == "git-export":
            sub.add_argument("--out", type=Path, required=True)
        else:
            sub.add_argument("--from", type=Path, dest="input", required=True)
    return p


def read_file(path):
    with path.open("rb") as f:
        data = f.read(MAX_INPUT + 1)
    require(len(data) <= MAX_INPUT, "input exceeds 64 MiB preview limit")
    return data


def write_file(path, data):
    # Create-only and private by default, subject to the host's actual ACLs.
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data + b"\n")
    return {"sha256": sha(data), "bytes": len(data)}


def _run(args):
    cmd = args.command
    if cmd == "project":
        from . import project_cli
        return project_cli.run(args)
    if cmd == "persona":
        from . import persona
        return persona.run_cli(args)
    if cmd == "doctor":
        try:
            import sqlite3
            version = sqlite3.sqlite_version
        except ImportError:
            version = None
        return {
            "python": platform.python_version(), "sqlite": version, "git": bool(shutil.which("git")),
            "os": platform.system(), "machine": platform.machine(),
            "runtime": "Python 3.11+ and Git 2.28+; SQLite optional for legacy data and experiments",
        }
    if cmd == "demo":
        from . import demo
        if args.out:
            args.out.mkdir(mode=0o700)
            return demo.run(args.out, git=args.git)
        with TemporaryDirectory(prefix="memorystrata-demo-") as tmp:
            return demo.run(tmp, git=args.git)
    if cmd == "manual":
        from . import manual
        action = args.manual_command
        if action in {"init", "demo"}:
            if args.out:
                args.out.mkdir(mode=0o700)
                if action=="init":
                    manual.init_lab(args.out)
                    return {"authoritative": "published.git", "scope": "synthetic-only"}
                return manual.run(args.out)
            with TemporaryDirectory(prefix="strata-manual-") as tmp:
                return manual.run(tmp)
        if action=="stage":
            return manual.stage(args.repo, args.work, record_id=args.record, scope=args.scope, published_at=args.at)
        if action=="review":
            return manual.review(args.repo, args.work, scope=args.scope)
        if action=="apply":
            return manual.apply(args.repo, args.work, scope=args.scope, approve=args.approve)
        return manual.query(args.repo, scope=args.scope, anchor=args.anchor, valid_at=args.valid_at,
                            version=args.version, known_at=args.known_at)
    if cmd == "isolation-demo":
        from . import isolation_demo
        if args.out:
            args.out.mkdir(mode=0o700)
            return isolation_demo.run(args.out)
        with TemporaryDirectory(prefix="strata-isolation-") as tmp:
            return isolation_demo.run(tmp)
    if cmd in {"git-restore", "git-export"}:
        from . import git_bridge
        if cmd == "git-restore":
            return {"published_git_commit": git_bridge.import_git(args.repo, read_file(args.input))}
        return write_file(args.out, git_bridge.export_git(args.repo))
    if cmd == "migrate":
        return authority.migrate(args.from_db, args.repo)
    if args.db is None:
        store, path, name = authority, args.repo or authority.default_path(), "markdown-git"
    else:
        from . import storage
        store, path, name = storage, args.db, "legacy-sqlite"
    if cmd == "init":
        store.initialize(path, args.level)
        return {"authority": name, "published": 0, "level": args.level}
    if cmd == "restore":
        return store.restore(path, read_file(args.input))
    if cmd == "apply":
        mutation = decode(read_file(args.input))
        require(type(mutation) is dict and not project_policy(mutation.get("policy")),
                "use the project intake boundary")
        return store.commit(path, mutation)
    if cmd == "export":
        return write_file(args.out, store.export(path))
    snapshot, head = store.load(path)
    if cmd == "status":
        return {"authority": name, "level": head.level, "published": head.version, **head.progress()}
    if cmd == "scan":
        end = head.version if args.through is None else args.through
        require(0 <= args.after <= end <= head.version, "cursor outside snapshot; enumerate again")
        return {"receipts": [c["receipt"] for c in snapshot.get("history", [])[args.after:end]]}
    view = head if args.version is None and args.known_at is None else replay(
        snapshot, version=args.version, known_at=args.known_at,
    )
    if cmd == "query":
        return view.query(scope=args.scope, anchor=args.anchor, valid_at=args.valid_at)
    if cmd == "evidence":
        return view.evidence(args.id, args.revision)
    raise Invalid("unknown command")


def main(argv=None):
    if sys.version_info < (3, 11):
        print("MemoryStrata requires Python 3.11 or later", file=sys.stderr)
        return 2
    args = parser().parse_args(argv)
    from . import engine_cli
    if args.command in engine_cli.COMMANDS:
        return engine_cli.run_cli(args)
    try:
        try:
            result = _run(args)
        except Exception as error:
            # SQLite is not required or imported for the normal Git path.
            sqlite = sys.modules.get("sqlite3")
            if sqlite is not None and isinstance(error, sqlite.Error):
                raise Invalid("invalid or inaccessible legacy SQLite ledger") from error
            raise
        if result is None:
            return 0
        sys.stdout.buffer.write(encode(result) + b"\n")
        return 0
    except (Invalid, OSError, ImportError) as exc:
        print(f"memorystrata: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
