"""Check the current architecture inventory against the source checkout."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "architecture.md"


class ArchitectureInventoryTests(unittest.TestCase):
    def setUp(self):
        self.inventory = DOC.read_text(encoding="utf-8").split("## 5. ", 1)[1]

    def test_repository_links_resolve(self):
        links = re.findall(r"\[[^\]]+\]\(([^)]+)\)", self.inventory)
        local = [link.split("#", 1)[0] for link in links
                 if "://" not in link and not link.startswith("#")]
        self.assertTrue(local)
        for link in local:
            with self.subTest(link=link):
                target = (DOC.parent / link).resolve()
                self.assertTrue(target.is_relative_to(ROOT))
                self.assertTrue(target.is_file())

    def test_evidence_entries_remain_distinct(self):
        for script in ("accept_project.py", "accept_cross_harness.py",
                       "accept_codex_host.py"):
            with self.subTest(script=script):
                self.assertIn(f"(../tools/{script})", self.inventory)
                self.assertTrue((ROOT / "tools" / script).is_file())

    def test_inventory_identifies_current_test_entrypoint(self):
        self.assertIn("(../.github/workflows/ci.yml)", self.inventory)
        self.assertIn("(../tools/run_tests_parallel.py)", self.inventory)
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8")
        self.assertIn("python -m tools.run_tests_parallel", workflow)


if __name__ == "__main__":
    unittest.main()
