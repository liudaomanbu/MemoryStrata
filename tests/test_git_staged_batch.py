"""Bound Git writes without publishing partial snapshots."""
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import which
from unittest.mock import patch
import unittest

from memorystrata import git_bridge as git
from memorystrata.journal import Journal
from memorystrata.wire import Invalid
from tools.measure_project import batch


@unittest.skipUnless(which("git"), "requires Git")
class ObjectBatches(unittest.TestCase):
    def test_failed_second_batch_preserves_ref_and_retry_matches_single_write(self):
        events, next_events = batch(110)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = Journal.create(root/"bounded.git", "private")
            original = Journal.create(root/"single.git", "private")
            ledger.commit(events[:24], expected=0)
            original.commit(events[:24], expected=0)
            start_head = git._pinned_commit(ledger.path)
            start_payload = ledger.inputs()
            calls = []
            base_git = git._git

            def fault(path, *args, **kw):
                if args[0] != "hash-object":
                    return base_git(path, *args, **kw)
                calls.append(len(kw["data"].splitlines()))
                self.assertEqual(git._pinned_commit(ledger.path), start_head)
                self.assertEqual(ledger.inputs(), start_payload)
                if len(calls) == 2:
                    raise Invalid("synthetic second object batch failed")
                return base_git(path, *args, **kw)

            with patch.object(git, "OBJECT_WRITE_BATCH", 64):
                with patch.object(git, "_git", side_effect=fault):
                    with self.assertRaisesRegex(Invalid, "second object batch"):
                        ledger.commit(events[24:], expected=24)
                self.assertEqual(calls, [64, 64])
                self.assertEqual(git._pinned_commit(ledger.path), start_head)
                self.assertEqual(ledger.inputs(), start_payload)
                result = ledger.commit(events[24:], expected=24)
                self.assertEqual(ledger.commit(events[24:], expected=24), result)
                self.assertEqual(ledger.read().progress(), {"head":110,"scanned":110,"pending":1,"gaps":[102]})
                ledger.commit(next_events, expected=len(events))

            with patch.object(git, "OBJECT_WRITE_BATCH", 100000):
                original.commit(events[24:], expected=24)
                original.commit(next_events, expected=len(events))
            self.assertEqual(ledger.read().version, len(events+next_events))
            self.assertEqual(ledger.inputs(), original.inputs())
            self.assertEqual(ledger.read().progress(), {"head":110,"scanned":110,"pending":0,"gaps":[]})


if __name__ == "__main__":
    unittest.main()
