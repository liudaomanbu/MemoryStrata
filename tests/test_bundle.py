"""The delivery path only includes reviewed files, regardless of checkout clutter."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import os
import posixpath
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from tools.build_zipapp import APP_FILES, SUPPORT, ROOT, build


def run_bundle_doctor(cwd):
    # This is a short-lived, non-interactive child, not the engine launcher.
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.run([sys.executable, "-I", "memorystrata.pyz", "doctor"],
                          cwd=cwd, capture_output=True, timeout=45, **flags)


def markdown_prose(text):
    # Markdown examples are not documentation navigation. Match a closing
    # fence of the same kind and at least the opening length (also support
    # tilde fences used by the project trial guide).
    fence = None
    prose = []
    for line in text.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence)
                    and not marker[2].strip()):
                fence = None
        elif marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
        else:
            prose.append(line)
    # Exact matching backtick-run lengths preserve real links whose labels
    # contain inline code, while excluding links written as code examples.
    return re.sub(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)",
                  "", "\n".join(prose), flags=re.S)


def markdown_destination(text, start):
    """Read an inline or reference link destination, including balanced parentheses."""
    if start >= len(text):
        return ""
    if text[start] == "<":
        match = re.match(r"<([^<>\r\n]*)>", text[start:])
        return match[1] if match else ""
    end, depth = start, 0
    while end < len(text):
        ch = text[end]
        if ch == "\\" and end + 1 < len(text):
            end += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            if not depth:
                break
            depth -= 1
        elif ch.isspace():
            break
        end += 1
    if depth:
        return ""
    return re.sub(r"\\([()\\])", r"\1", text[start:end])


def relative_document_targets(document, text):
    prose = markdown_prose(text)
    # Reference definitions are checked as well as inline links, including
    # images; destinations do not include optional titles or #fragments.
    openings = [r"(?<!\\)\]\(\s*", r"^ {0,3}\[[^\]\n]+\]:[ \t]*"]
    for opening in openings:
        for match in re.finditer(opening, prose, flags=re.M):
            dest = markdown_destination(prose, match.end())
            url = urlsplit(dest)
            if not url.path or url.scheme or url.netloc:
                continue
            yield posixpath.normpath(posixpath.join(posixpath.dirname(document),
                                                  unquote(url.path)))


def missing_bundle_document_links(bundle, app):
    outer = {name.removeprefix("MemoryStrata/") for name in bundle.namelist()}
    inner = set(app.namelist())
    missing = []
    for document in sorted(outer):
        if not (document == "README.md" or
                document.startswith("docs/") and document.endswith(".md")):
            continue
        text = bundle.read("MemoryStrata/" + document).decode("utf-8")
        for target in relative_document_targets(document, text):
            source_member = target.startswith("memorystrata/") and target in inner
            if target not in outer and not source_member:
                missing.append((document, target))
    return missing


class BundleMarkdownLinks(unittest.TestCase):
    def test_relative_link_scanning_ignores_examples_not_real_links(self):
        text = (
            "[section](guide.md#topic) [outer](../LICENSE) [fragment](#here)\n"
            "[external](https://example.invalid/other.md) "
            "[protocol relative](//example.invalid/other.md)\n"
            "[`api`](<with%20space.md> \"title\") [nested](folder(a(b)).md) "
            "[ref][target]\n"
            "[target]: ../memorystrata/example.py#L2 \"source\"\n"
            "`@[example](inline-missing.md)` "
            "``literal ` [example](another-missing.md)``\n"
            "````md\n[example](fence-missing.md)\n```\n"
            "[example](still-fenced-missing.md)\n````\n"
            "~~~txt\n[example](tilde-missing.md)\n~~~\n"
            "[after](after.md)\n"
        )
        self.assertEqual(list(relative_document_targets("docs/sample.md", text)), [
            "docs/guide.md", "LICENSE", "docs/with space.md",
            "docs/folder(a(b)).md", "docs/after.md", "memorystrata/example.py",
        ])

    def test_closure_uses_only_the_actual_outer_and_embedded_members(self):
        # A synthetic archive (no filesystem links or path operations).
        outer_data, inner_data = BytesIO(), BytesIO()
        with ZipFile(outer_data, "w") as outer, ZipFile(inner_data, "w") as inner:
            outer.writestr("MemoryStrata/README.md", "[guide](docs/guide.md)")
            outer.writestr("MemoryStrata/docs/guide.md",
                           "[source](../memorystrata/example.py#L1) "
                           "[missing docs](missing.md) "
                           "[missing source](../memorystrata/absent.py)")
            inner.writestr("memorystrata/example.py", "# synthetic example")
        with ZipFile(outer_data) as outer, ZipFile(inner_data) as inner:
            self.assertEqual(missing_bundle_document_links(outer, inner), [
                ("docs/guide.md", "docs/missing.md"),
                ("docs/guide.md", "memorystrata/absent.py"),
            ])


class BundleDoctorArguments(unittest.TestCase):
    def test_creationflags_only_on_windows(self):
        cwd = Path("synthetic-bundle")
        no_window = 0x08000000
        for os_name, extra in (("nt", {"creationflags": no_window}), ("posix", {})):
            with self.subTest(os_name=os_name):
                with mock.patch.object(subprocess, "run") as run, mock.patch.object(
                    subprocess, "CREATE_NO_WINDOW", no_window, create=True,
                ):
                    # Only exercise argument construction; never start a process
                    # or construct platform-dependent paths under the mock.
                    with mock.patch.object(os, "name", os_name):
                        result = run_bundle_doctor(cwd)
                    run.assert_called_once_with(
                        [sys.executable, "-I", "memorystrata.pyz", "doctor"],
                        cwd=cwd, capture_output=True, timeout=45, **extra,
                    )
                    self.assertIs(result, run.return_value)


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
        run = run_bundle_doctor(self.out/"MemoryStrata")
        self.assertEqual(run.returncode, 0, run.stderr)
        with self.assertRaises(FileExistsError):
            build(trial, bundle=True, root=self.src)

    def test_all_bundle_relative_document_links_are_closed(self):
        trial = self.out/"documentation.zip"
        build(trial, bundle=True, root=self.src)
        with ZipFile(trial) as bundle, ZipFile(BytesIO(
                bundle.read("MemoryStrata/memorystrata.pyz"))) as app:
            self.assertEqual(missing_bundle_document_links(bundle, app), [])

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
