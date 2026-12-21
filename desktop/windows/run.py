"""Verified launcher for the Windows local-only Desktop baseline."""
import importlib.util
import json
from hashlib import sha256
from pathlib import Path
import sys

FORMAT = "memorystrata-desktop-local-baseline-1"
FILES = frozenset(("run.py", "setup.py", "memorystrata.pyz", "LICENSE", "README.zh-CN.md"))


def digest(data):
    return sha256(data).hexdigest()


def read_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing ordinary metadata file")

    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate metadata key")
        return result

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def verify(program):
    if not program.is_absolute() or program.resolve(strict=True) != program:
        raise ValueError("program root must be an existing canonical absolute path")
    document = read_json(program / "manifest.json")
    if (type(document) is not dict or set(document) != {"format", "files"}
            or document["format"] != FORMAT or type(document["files"]) is not dict
            or set(document["files"]) != FILES):
        raise ValueError("unexpected Desktop manifest")
    for name in sorted(FILES):
        file = program / name
        if (file.is_symlink() or not file.is_file()
                or digest(file.read_bytes()) != document["files"][name]):
            raise ValueError("Desktop program file failed verification")
    return digest((program / "manifest.json").read_bytes())


def load_setup(program):
    spec = importlib.util.spec_from_file_location("_memorystrata_desktop_setup", program / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv):
    if len(argv) != 3 or argv[:2] != ["console", "--home"]:
        raise SystemExit("usage: run.py console --home ABSOLUTE_PATH")
    root = Path(__file__).resolve().parent
    try:
        verify(root)
        setup = load_setup(root)
        setup.console(root, Path(argv[2]))
    except (OSError, RuntimeError, ValueError):
        raise SystemExit("Desktop operation refused") from None


if __name__ == "__main__":
    main(sys.argv[1:])
