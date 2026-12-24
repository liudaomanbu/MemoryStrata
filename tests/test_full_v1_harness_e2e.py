"""Accept actual installed CLI/MCP/JSONL with a wholly synthetic project."""
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.accept_project import HarnessTrial

EXPECTED = [
    "seven_configurations_and_default_transports",
    "open_rules_and_three_level_skills",
    "loop_and_versioned_cross_profile_handoff",
    "trusted_same_level_mount_only",
    "candidate_hint_triage_and_acceptance_guards",
    "owned_lifecycle_retires_and_rechecks",
    "health_backup_restore_and_unavailable_boundaries",
]


@unittest.skipUnless(which("git"), "synthetic portable trial requires Git")
class FullV1HarnessAcceptance(unittest.TestCase):
    def test_installed_real_transport_and_trusted_local_fixture(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            program = root/"memorystrata.pyz"
            builder = Path(__file__).resolve().parents[1]/"tools"/"build_zipapp.py"
            subprocess.run([sys.executable,"-I",str(builder),str(program)],check=True,timeout=60)
            result = HarnessTrial(root,program).run()
        self.assertEqual(result["checks"], EXPECTED)
        self.assertEqual(result["result"],"passed")
        self.assertTrue(result["synthetic"])
        self.assertEqual(result["model_calls"],0)
        self.assertEqual(result["real_harnesses"],[])
        self.assertIn("phase5_guidance_ipc_cache_plugins",result["not_verified"])
        self.assertIn("model_synthesis",result["not_verified"])


if __name__ == "__main__":
    unittest.main()
