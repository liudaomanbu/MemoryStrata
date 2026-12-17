"""The delivery path only includes reviewed files, regardless of checkout clutter."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from tools.build_zipapp import APP_FILES, SUPPORT, ROOT, build


class Bundle(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.src = root/"src"
        self.out = root/"path with 空格"
        self.out.mkdir()
        for item in set([*APP_FILES, *SUPPORT]):
            dest = self.src/item
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT/item, dest)

    def test_reproducible_contents_checksums_and_launch(self):
        trial = self.out/"package.zip"
        registered = build(trial, bundle=True, root=self.src)
        self.assertEqual(registered, sha256(trial.read_bytes()).hexdigest())
        for extra in ("memorystrata/additional.py", "memorystrata/data/notes.txt", "docs/local.md", "config"):
            (self.src/extra).write_text("THIS-IS-NOT-PUBLIC", encoding="utf-8")
        self.assertEqual(build(self.out/"second.zip", bundle=True, root=self.src), registered)
        self.assertNotIn(b"THIS-IS-NOT-PUBLIC", trial.read_bytes())
        with ZipFile(trial) as bundle:
            paths = {n.removeprefix("MemoryStrata/") for n in bundle.namelist()}
            self.assertEqual(paths, {*SUPPORT, "README.md", "SHA256SUMS", "memorystrata.pyz"})
            data = bundle.read("MemoryStrata/memorystrata.pyz")
            with ZipFile(BytesIO(data)) as app:
                self.assertEqual(set(app.namelist()), {*APP_FILES, "__main__.py"})
            lines = bundle.read("MemoryStrata/SHA256SUMS").decode("ascii").splitlines()
            self.assertEqual(len(lines), len(paths)-1)
            for line in lines:
                digest, path = line.split("  ")
                self.assertEqual(sha256(bundle.read("MemoryStrata/"+path)).hexdigest(), digest)
            for link in re.findall(r"\]\(([^)]+)\)", bundle.read("MemoryStrata/README.md").decode()):
                self.assertIn(link, paths)
            bundle.extractall(self.out)
        run = subprocess.run([sys.executable, "-I", "memorystrata.pyz", "doctor"],
                             cwd=self.out/"MemoryStrata", capture_output=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stderr)
        with self.assertRaises(FileExistsError):
            build(trial, bundle=True, root=self.src)

    def test_missing_and_linked_inputs(self):
        dest = self.out/"bad.pyz"
        critical = self.src/"memorystrata/access.py"
        critical.unlink()
        with self.assertRaises(ValueError):
            build(dest, root=self.src)
        self.assertFalse(dest.exists())
        try:
            critical.symlink_to(self.src/"LICENSE")
        except (OSError, NotImplementedError):
            return  # Not all Windows accounts may create links.
        with self.assertRaises(ValueError):
            build(dest, root=self.src)
        self.assertFalse(dest.exists())
