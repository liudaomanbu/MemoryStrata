"""Small redaction and guard tests; run the installed scenario separately."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import unittest
from unittest.mock import Mock, patch

from tools import accept_calibration_handoff as acceptance


class CalibrationHandoffGuard(unittest.TestCase):
    def invoke(self, args=()):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            result = acceptance.main(args)
        return result, output.getvalue(), errors.getvalue()

    def test_missing_or_reordered_stage_fails_without_report(self):
        stages = acceptance.STEPS
        for incomplete in (stages[:-1], stages[::-1], stages + stages[:1]):
            with self.subTest(incomplete=incomplete):
                with patch.object(acceptance, "run_fresh", return_value=incomplete):
                    rc, stdout, stderr = self.invoke()
                self.assertEqual(rc, 1)
                self.assertFalse(stdout)
                self.assertEqual(stderr, "Synthetic calibration handoff check failed.\n")

    def test_unexpected_old_pin_and_unexpected_value_fail(self):
        for reply in ({"status": "ready"}, {"status": "pending", "pin": "synthetic marker"}):
            with self.subTest(reply=reply):
                with self.assertRaises(RuntimeError):
                    acceptance.need_unusable(Mock(return_value=reply), "synthetic old", "test failure")
        with self.assertRaises(RuntimeError):
            acceptance.need_unavailable({"status": "pending", "value": "unchanged"}, "test failure")

    def test_unexpected_completion_or_published_ref_change_fails(self):
        trial = Mock()
        trial.version.return_value = 4
        changes = (b"before", b"after")
        with patch.object(acceptance, "published_ref", side_effect=changes):
            with self.assertRaises(RuntimeError):
                acceptance.no_completion_write(trial, {"id": "fixture"})
        trial.publish.assert_called_once_with({"id": "fixture"}, fails=True)

    def test_failure_payload_and_external_arguments_never_echoed(self):
        with patch.object(acceptance, "run_fresh", side_effect=ValueError("fake path/pin/subprocess data")) as run:
            rc, stdout, stderr = self.invoke()
            self.assertEqual((rc, stdout), (1, ""))
            self.assertNotIn("fake", stderr)
            rc, stdout, stderr = self.invoke(["fake path/pin/subprocess data"])
            self.assertEqual((rc, stdout), (2, ""))
            self.assertNotIn("fake", stderr)
            run.assert_called_once_with()

    def test_success_reports_only_fixed_stage_metadata(self):
        stages = acceptance.STEPS
        with patch.object(acceptance, "run_fresh", return_value=stages):
            rc, stdout, stderr = self.invoke()
        self.assertEqual((rc, stderr), (0, ""))
        self.assertEqual(json.loads(stdout), {"result": "passed", "checks": list(stages),
                                              "synthetic": True, "offline": True, "model_calls": 0})


if __name__ == "__main__":
    unittest.main()
