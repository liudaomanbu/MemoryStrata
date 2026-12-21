"""Small redaction and guard tests; run the installed scenario separately."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from subprocess import CompletedProcess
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

    def test_stale_and_cross_session_denials_are_distinct(self):
        for expected, actual in (("denied", "ready"), ("denied", "pending"),
                                 ("pending", "ready"), ("pending", "denied")):
            with self.subTest(expected=expected, actual=actual):
                with self.assertRaises(RuntimeError):
                    acceptance.need_pin_status(Mock(return_value={"status": actual}), "synthetic marker",
                                               expected, "test failure")
        with self.assertRaises(RuntimeError):
            acceptance.need_pin_status(Mock(return_value={"status": "denied", "pin": "synthetic marker"}),
                                       "synthetic marker", "denied", "test failure")
        with self.assertRaises(RuntimeError):
            acceptance.need_unavailable({"status": "pending", "value": "unchanged"}, "test failure")

    def test_only_expected_evidence_rejection_with_unchanged_ref_passes(self):
        trial = Mock()
        trial.version.return_value = 4
        event = {"id": "fixture"}
        evidence_rejection = CompletedProcess([], 1, b"", b"memorystrata: acceptance criteria not met\r\n")
        unrelated_rejection = CompletedProcess([], 1, b"", b"memorystrata: unexpected or missing fields\n")
        success = CompletedProcess([], 0, b"{}", b"")
        for result, refs, must_fail in (
            (evidence_rejection, [b"same", b"same"], False),
            (evidence_rejection, [b"before", b"after"], True),
            (unrelated_rejection, [b"same", b"same"], True),
            (success, [b"same", b"same"], True),
        ):
            with self.subTest(result=result, refs=refs):
                with patch.object(acceptance, "published_ref", side_effect=refs), \
                        patch.object(acceptance.sp, "run", return_value=result) as execute:
                    if must_fail:
                        with self.assertRaises(RuntimeError):
                            acceptance.no_completion_write(trial, event)
                    else:
                        acceptance.no_completion_write(trial, event)
                self.assertEqual(json.loads(execute.call_args.kwargs["input"]),
                                 {"action": "submit", "expected": 4, "events": [event]})
                self.assertTrue(execute.call_args.kwargs["capture_output"])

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
