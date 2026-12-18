"""Unit-check the optional synthetic benchmark without running a large fixture."""
import json
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from tools.measure_project import cold_measure


class ScaleHarness(unittest.TestCase):
    @patch("tools.measure_project.subprocess.run")
    def test_each_cold_operation_starts_an_independent_command(self, execute):
        requests = []

        def launch(args, *, input, capture_output, check, timeout):
            self.assertEqual(args[1:5], ["-I", Path("fixture.pyz"), "project", "send"])
            self.assertTrue(capture_output and check and timeout > 0)
            request = json.loads(input)
            requests.append(request["action"])
            result = ({"status": "ready", "value": "blue"} if request["action"] == "read" else
                      {"status": "selected", "items": [{"anchor": "color", "value": "blue"}]})
            return CompletedProcess(args, 0, json.dumps(result).encode(), b"")

        execute.side_effect = launch
        measured = cold_measure(Path("synthetic-vault"), Path("fixture.pyz"), 3)
        self.assertEqual(requests, ["read"]*3+["recall"]*3+["start"]*3)
        for row in measured.values():
            self.assertLessEqual(row["median_ms"], row["p95_ms"])

    @patch("tools.measure_project.subprocess.run")
    def test_rejects_false_successful_navigation(self, execute):
        execute.return_value = CompletedProcess([], 0, b'{"status":"absent"}', b"")
        with self.assertRaisesRegex(RuntimeError, "cold read failed"):
            cold_measure(Path("synthetic-vault"), Path("fixture.pyz"), 3)
