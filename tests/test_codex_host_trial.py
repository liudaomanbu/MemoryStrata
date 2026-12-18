from errno import EACCES, ENOTEMPTY
import unittest
from unittest.mock import Mock, patch

from tools.accept_codex_host import cleanup_host_trial


class TrialCleanup(unittest.TestCase):
    @patch("tools.accept_codex_host.sleep")
    def test_retries_only_racy_directory_cleanup(self, sleep):
        folder = Mock()
        folder.cleanup.side_effect = [OSError(ENOTEMPTY, "fixture race"), None]
        cleanup_host_trial(folder)
        self.assertEqual(folder.cleanup.call_count, 2)
        sleep.assert_called_once_with(.1)

    @patch("tools.accept_codex_host.sleep")
    def test_never_reports_success_for_permanent_failure(self, sleep):
        folder = Mock()
        folder.cleanup.side_effect = OSError(EACCES, "fixture permission")
        with self.assertRaises(OSError):
            cleanup_host_trial(folder)
        folder.cleanup.assert_called_once_with()
        sleep.assert_not_called()

        folder.reset_mock()
        folder.cleanup.side_effect = OSError(ENOTEMPTY, "persistent fixture")
        with self.assertRaises(OSError):
            cleanup_host_trial(folder)
        self.assertEqual(folder.cleanup.call_count, 5)
        self.assertEqual(sleep.call_count, 4)
