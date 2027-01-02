"""Build from explicit reviewed files, never by recursively copying a checkout."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
MODULES = """
__init__ __main__ access authority book calibration client compaction console context demo
draft extraction_evidence git_bridge hook intake isolation isolation_demo journal ledger lifecycle manual
measurement operator project_cli recall recovery security skills_open storage tasks
transport wire worker workspace
adapters
redact
synthesis
triage
attention
loops
health
persona
local_ipc
semantic_sqlite
worktree_bind
guidance_sync
layer1_cache
harness_plugins
anchor_extract
local_engine
engine_cli
engine_service
history_intake
vault_native
""".split()
DOCS = """
access authority calibration intake journal manual-markdown persona project-api
project-hooks project-trial recall recovery worker workspace
health synthesis triage redaction
semantic-sqlite local-ipc worktree-bind guidance-sync layer1-cache native-plugins
harness-adapters rules-and-skills local-engine
""".split()
APP_FILES = ["LICENSE", "memorystrata/data/late-v3.json"] + [
    f"memorystrata/{module}.py" for module in MODULES]
SUPPORT = ["tools/accept_codex_host.py", "LICENSE", "tools/accept_project.py", "tools/measure_project.py", "tools/evaluate_extraction.py",
           "tools/plan_extraction_audit.py", "tools/seal_model_audit_run.py"] + [
    f"docs/{name}.md" for name in DOCS]
START = b"from memorystrata.__main__ import main\nraise SystemExit(main())\n"


def inputs(root, allowed):
    """Use a trusted, quiescent checkout. A file list is not code verification."""
    items = {}
    for name in allowed:
        source = root
        for part in name.split("/"):
            source = source / part
            if source.is_symlink():
                raise ValueError(f"refusing linked build input: {name}")
        if not source.is_file():
            raise ValueError(f"missing regular build input: {name}")
        items[name] = source.read_bytes()
    return items


def archive(files):
    # Fixed metadata and stored bytes avoid machine paths, permissions,
    # timestamps and compressor-version differences in both archives.
    output = BytesIO()
    with ZipFile(output, "w") as package:
        for name, payload in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, payload)
    return output.getvalue()


def build(target, *, bundle=False, root=ROOT):
    program = archive({**inputs(root, APP_FILES), "__main__.py": START})
    data = program
    if bundle:
        contents = inputs(root, SUPPORT)
        contents["memorystrata.pyz"] = program
        contents["README.md"] = contents["docs/project-trial.md"].replace(b"](", b"](docs/")
        checksums = "".join(f"{sha256(b).hexdigest()}  {n}\n" for n, b in sorted(contents.items()))
        contents["SHA256SUMS"] = checksums.encode("ascii")
        data = archive({"MemoryStrata/"+key: value for key, value in contents.items()})
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as f:
        f.write(data)
    return sha256(data).hexdigest()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target")
    p.add_argument("--bundle", action="store_true", help="wrap the program with the guide and acceptance tools")
    args = p.parse_args()
    digest = build(args.target, bundle=args.bundle)
    if args.bundle:
        print(digest)
