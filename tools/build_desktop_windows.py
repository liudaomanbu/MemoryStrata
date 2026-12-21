"""Build the local-only Desktop preview from the public checkout."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from build_zipapp import archive, build as build_core, inputs

ROOT = Path(__file__).resolve().parents[1]
FILES = ("desktop/windows/run.py", "desktop/windows/setup.py",
         "desktop/windows/README.zh-CN.md", "LICENSE")


def build(target):
    source = {Path(name).name: data for name, data in inputs(ROOT, FILES).items()}
    with TemporaryDirectory() as tmp:
        core = Path(tmp) / "memorystrata.pyz"
        build_core(core, root=ROOT)
        source[core.name] = core.read_bytes()
    source["manifest.json"] = (json.dumps({
        "format": "memorystrata-desktop-local-baseline-1",
        "files": {name: sha256(data).hexdigest() for name, data in source.items()},
    }, sort_keys=True) + "\n").encode("utf-8")
    payload = archive({"MemoryStrataDesktop/" + name: data for name, data in source.items()})
    with Path(target).open("xb") as output:
        output.write(payload)
    return sha256(payload).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    print(build(parser.parse_args().target))
