"""Synthetic owner reviews distinguish verified protocol checksums from content."""

from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import git_bridge, journal
from memorystrata.security import screen
from memorystrata.wire import Invalid, digest, sha

DAY = "2032-01-01"
VALUE = "The test room uses a blue sign."
RAW_ID = "raw-test-source"


def event(uid, op, **data):
    return {"id": uid, "op": op, "scope": "unit",
            "at": "2032-01-01T00:00:00Z", "data": data}


def known_screen_fixture():
    # Reuse the fixed synthetic fingerprint from test_journal.VerifiedReviewPrefix.
    # No input is varied and no real identifier, credential or source is used.
    ids = [f"{kind}{n}" for n in range(1, 3259)
           for kind in ("raw-evidence-", "read-evidence-", "human-")]
    return digest(ids + ["raw-evidence-3259", "read-evidence-3259"])


@unittest.skipUnless(which("git"), "Git required")
class ReviewPartitionRegression(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = journal.Journal.create(self.root / "fixture.git")
        self.store.commit([
            event(RAW_ID, "capture", origin="verified", edition="v1", text=VALUE,
                  targets=["channel"], authority=True, independent=True, source="test"),
            event("assess-test-source", "assess", receipt=RAW_ID, outcome="ok",
                  claims=[{"id": "blue-sign", "when": DAY, "anchor": "channel", "grade": "direct",
                           "direction": "for", "kind": "state", "fragment": VALUE,
                           "replaces": [], "value": VALUE}]),
        ])
        self.decision = event("owner-review", "review", actor="owner", anchor="channel",
                              when=DAY, reviewed=["blue-sign"], choose="blue-sign",
                              reason="Owner compared the original fixture.")
        self.fixed = known_screen_fixture()
        self.assertEqual(screen(self.fixed), "sensitive")
        self.assertEqual(screen(self.decision), "public")
        self.verify_attestation = journal.attestation

    def generated(self, book, review, level, **options):
        receipt = self.verify_attestation(book, review, level, **options)
        for row in receipt["sources"]:
            if row["claim"]["receipt"] == RAW_ID:
                self.assertEqual(row["source_sha256"], sha(journal.stable(book.events[RAW_ID])))
                row["source_sha256"] = self.fixed
        return receipt

    def assert_unchanged(self, before, version):
        self.assertEqual(git_bridge.pinned_snapshot(self.store.path), before)
        self.assertEqual(self.store.read().version, version)

    def test_validated_generated_source_checksum_keeps_an_ordinary_review_usable(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        with patch.object(journal, "attestation", side_effect=self.generated):
            reply = self.store.commit([self.decision], expected=2)
            self.assertNotEqual(git_bridge.pinned_snapshot(self.store.path)[0], before[0])
            published = git_bridge.pinned_snapshot(self.store.path)
            self.assertEqual(reply[0]["version"], 3)
            self.assertEqual(self.store.commit([self.decision], expected=2), reply)
            self.assertEqual(git_bridge.pinned_snapshot(self.store.path), published)
            fresh = journal.Journal(self.store.path).read()
            self.assertEqual(fresh.query("unit", "channel", DAY)["value"], VALUE)
            attestation = fresh.events[self.decision["id"]]["data"]["attestation"]
            self.assertEqual(attestation["sources"][0]["source_sha256"], self.fixed)

    def test_higher_partition_and_credential_shaped_reasons_leave_no_write(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        with patch.object(journal, "attestation", side_effect=self.generated):
            for reason, error in ((self.fixed, "requires a higher partition"),
                                  ("patient_id: synthetic-placeholder", "requires a higher partition"),
                                  ("password: fabricated-test-label", "intake requires redaction")):
                with self.subTest(error=error):
                    changed = deepcopy(self.decision)
                    changed["data"]["reason"] = reason
                    with self.assertRaisesRegex(Invalid, error):
                        self.store.commit([changed], expected=2)
                    self.assert_unchanged(before, 2)

    def test_caller_supplied_checksum_mismatch_does_not_publish(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        forged = deepcopy(self.decision)
        forged["data"]["attestation"] = self.verify_attestation(self.store.read(), self.decision, "private")
        forged["data"]["attestation"]["sources"][0]["source_sha256"] = "0" * 64
        with self.assertRaisesRegex(Invalid, "review receipt does not match"):
            self.store.commit([forged], expected=2)
        self.assert_unchanged(before, 2)
