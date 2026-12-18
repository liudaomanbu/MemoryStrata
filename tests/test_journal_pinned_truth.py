from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import git_bridge
from memorystrata.journal import Journal
from memorystrata.ledger import unpackage
from memorystrata.wire import Invalid, sha


class VerifiedJournalSnapshotTest(unittest.TestCase):
    def test_pinned_snapshot_and_portable_export_verify_same_exact_tree(self):
        with TemporaryDirectory() as tmp:
            j = Journal.create(Path(tmp) / "journal.git")
            first = {"id": "original", "at": "2032-01-01T08:00:00Z", "scope": "test", "op": "capture",
                     "data": {"origin": "fixture", "edition": "v1", "text": "only synthetic text",
                              "targets": ["site.access"]}}
            j.commit([first])
            oid, portable = git_bridge.pinned_git(j.path)
            self.assertEqual((oid, unpackage(portable)), git_bridge.pinned_snapshot(j.path))
            self.assertIn("original", j.read().events)
            self.assertNotIn("original", j.read(known_at="2032-01-01T07:59:59Z").events)
            exact_tree = git_bridge.archive_bytes(j.path, oid)
            digest = sha(portable).encode("ascii")
            header_digest = b'"package_sha256":"' + digest + b'"'
            self.assertEqual(exact_tree.count(header_digest), 1)
            damaged = exact_tree.replace(header_digest, b'"package_sha256":"' + b"0" * 64 + b'"')
            late = {**first, "id": "later", "at": "2032-01-01T09:00:00Z"}
            with patch.object(git_bridge, "archive_bytes", return_value=damaged):
                for action in (lambda: git_bridge.pinned_git(j.path), j.read, j.inputs, lambda: j.commit([late])):
                    with self.assertRaisesRegex(Invalid, "Git manifest digest mismatch"):
                        action()
            self.assertEqual((oid, portable), git_bridge.pinned_git(j.path))
            self.assertNotIn("later", j.read().events)
