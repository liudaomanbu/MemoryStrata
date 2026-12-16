"""Build a single-file, dependency-free source archive (still needs Python)."""
import argparse
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import zipapp

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as work:
        root = Path(work)
        shutil.copytree(ROOT / "memorystrata", root / "memorystrata", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copyfile(ROOT / "LICENSE", root / "LICENSE")
        (root / "__main__.py").write_text(
            "from memorystrata.__main__ import main\nraise SystemExit(main())\n", encoding="utf-8",
        )
        # Keep an existing previously tested build intact.
        with target.open("xb") as f:
            zipapp.create_archive(root, f, compressed=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("target")
    build(p.parse_args().target)
