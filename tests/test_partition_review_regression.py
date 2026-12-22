"""Regression tests for CN ID boundary/checksum screening and hex ID/digest handling."""

from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import git_bridge, journal, operator
from memorystrata.client import Client
from memorystrata.security import screen
from memorystrata.wire import Invalid, digest, sha
from memorystrata.workspace import Workspace, default_config

DAY = "2032-01-01"
VALUE = "The test room uses a blue sign."
RAW_ID = "raw-test-source"

_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CHECK = "10X98765432"


def make_synthetic_cn_id(prefix17):
    """Build an algorithmically valid synthetic 18-digit GB 11643 ID (non-real)."""
    assert len(prefix17) == 17 and prefix17.isdigit()
    total = sum(int(ch) * w for ch, w in zip(prefix17, _WEIGHTS))
    return prefix17 + _CHECK[total % 11]


def event(uid, op, **data):
    return {"id": uid, "op": op, "scope": "unit",
            "at": "2032-01-01T00:00:00Z", "data": data}


def historical_hex_fixture():
    # Historical synthetic scope digest from test_journal.VerifiedReviewPrefix.
    ids = [f"{kind}{n}" for n in range(1, 3259)
           for kind in ("raw-evidence-", "read-evidence-", "human-")]
    return digest(ids + ["raw-evidence-3259", "read-evidence-3259"])


class SecurityCnIdBoundaryTests(unittest.TestCase):
    def setUp(self):
        # Strictly synthetic placeholders derived by formula (never real IDs).
        self.valid_digit = make_synthetic_cn_id("11010120000101001")  # check digit '0'
        self.valid_leap = make_synthetic_cn_id("11010120000229001")   # valid leap day
        # Find a synthetic sequence whose GB 11643 check code is 'X'.
        self.valid_x = next(
            make_synthetic_cn_id(f"110101200001010{i:02d}")
            for i in range(100)
            if make_synthetic_cn_id(f"110101200001010{i:02d}").endswith("X")
        )

    def test_valid_synthetic_cn_ids_are_classified_sensitive(self):
        fullwidth = self.valid_x.translate(str.maketrans("0123456789X", "０１２３４５６７８９Ｘ"))
        zero_width = self.valid_digit[:6] + "\u200b" + self.valid_digit[6:]
        cases = (
            self.valid_digit,
            self.valid_leap,
            self.valid_x,
            self.valid_x.lower(),
            f"用户证件{self.valid_digit}已核验",
            f"record ({self.valid_x})",
            f"note: {self.valid_digit}",
            fullwidth,
            zero_width,
            {"memo": self.valid_digit},
            "身份证: 合成占位值",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(screen(sample), "sensitive")

    def test_hex_digests_and_alphanumeric_tokens_do_not_false_positive(self):
        cases = (
            historical_hex_fixture(),
            f"ab{self.valid_digit}" + "c" * 44,          # 64-hex SHA-256 shape
            f"{self.valid_digit}a" + "0" * 45,           # valid ID at start of 64-hex
            "f" * 46 + self.valid_digit,                 # valid ID at end of 64-hex
            f"9f{self.valid_x.lower()}" + "e" * 20,      # 40-hex Git commit SHA shape
            f"d-{self.valid_digit}" + "a" * 34,          # operator decide d-<52hex>
            f"d-" + "f" * 10 + self.valid_digit + "0" * 24,
            f"r-{self.valid_x.lower()}" + "1" * 34,      # receipt r-<52hex>
            f"ORDER{self.valid_digit}END",               # alphanumeric serial
            f"0{self.valid_digit}0",                     # 20-digit number
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(screen(sample), "public")

    def test_invalid_dates_and_bad_checksums_do_not_false_positive(self):
        wrong_check = self.valid_digit[:-1] + ("2" if self.valid_digit[-1] != "2" else "3")
        invalid_feb29 = make_synthetic_cn_id("11010119990229001")
        invalid_apr31 = make_synthetic_cn_id("11010120000431001")
        invalid_month = "110101200013010010"
        for sample in (wrong_check, invalid_feb29, invalid_apr31, invalid_month):
            with self.subTest(sample=sample):
                self.assertEqual(screen(sample), "public")

    def test_secret_still_raises_even_after_personal_match(self):
        with self.assertRaisesRegex(Invalid, "intake requires redaction"):
            screen([self.valid_digit, "password: synthetic-secret-value"])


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
        self.valid_cn_id = make_synthetic_cn_id("11010120000101001")
        # Construct deterministic 52-hex decision ID and 64-hex checksum embedding valid_cn_id.
        self.hex_decision_id = "d-" + "ab" + self.valid_cn_id + "cd" * 16
        self.hex_checksum = "ef" + self.valid_cn_id + "01" * 22
        self.assertEqual(len(self.hex_decision_id), 54)
        self.assertEqual(len(self.hex_checksum), 64)
        self.decision = event(self.hex_decision_id, "review", actor="owner", anchor="channel",
                              when=DAY, reviewed=["blue-sign"], choose="blue-sign",
                              reason="Owner compared the original fixture.")
        self.assertEqual(screen(self.decision), "public")
        self.verify_attestation = journal.attestation

    def with_embedded_source_checksum(self, book, review, level, **options):
        receipt = self.verify_attestation(book, review, level, **options)
        for row in receipt["sources"]:
            if row["claim"]["receipt"] == RAW_ID:
                self.assertEqual(row["source_sha256"], sha(journal.stable(book.events[RAW_ID])))
                row["source_sha256"] = self.hex_checksum
        return receipt

    def assert_unchanged(self, before, version):
        self.assertEqual(git_bridge.pinned_snapshot(self.store.path), before)
        self.assertEqual(self.store.read().version, version)

    def test_hex_decision_id_and_source_checksum_keep_ordinary_review_usable(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        with patch.object(journal, "attestation", side_effect=self.with_embedded_source_checksum):
            reply = self.store.commit([self.decision], expected=2)
            self.assertNotEqual(git_bridge.pinned_snapshot(self.store.path)[0], before[0])
            published = git_bridge.pinned_snapshot(self.store.path)
            self.assertEqual(reply[0]["version"], 3)
            self.assertEqual(self.store.commit([self.decision], expected=2), reply)
            self.assertEqual(git_bridge.pinned_snapshot(self.store.path), published)
            fresh = journal.Journal(self.store.path).read()
            self.assertEqual(fresh.query("unit", "channel", DAY)["value"], VALUE)
            self.assertIn(self.hex_decision_id, fresh.events)
            attestation = fresh.events[self.hex_decision_id]["data"]["attestation"]
            self.assertEqual(attestation["sources"][0]["source_sha256"], self.hex_checksum)

    def test_higher_partition_and_credential_shaped_reasons_leave_no_write(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        with patch.object(journal, "attestation", side_effect=self.with_embedded_source_checksum):
            for reason, error in ((self.valid_cn_id, "requires a higher partition"),
                                  (f"人工复核：{self.valid_cn_id}", "requires a higher partition"),
                                  ("patient_id: synthetic-placeholder", "requires a higher partition"),
                                  ("password: fabricated-test-label", "intake requires redaction")):
                with self.subTest(reason=reason, error=error):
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

    def test_operator_decide_with_cn_id_shaped_hex_uid_commits_and_retries(self):
        ws = Workspace.create(self.root / "ws", default_config("unit"))
        client = Client(ws, "unit")
        suggested = client.call({
            "action": "suggest", "id": "sig-1", "anchor": "channel",
            "day": DAY, "value": VALUE, "text": VALUE,
        })
        draft = operator.operate(ws, "unit", {"action": "review", "anchor": "channel", "when": DAY})
        embedded_hex = "ef" + self.valid_cn_id + "01" * 22
        expected_uid = "d-" + embedded_hex[:52]
        real_sha = operator.sha

        ticket_bytes = draft["ticket"].encode("utf-8")

        def fake_sha(payload):
            if ticket_bytes in payload:
                return embedded_hex
            return real_sha(payload)

        with patch.object(operator, "sha", side_effect=fake_sha):
            first = operator.operate(ws, "unit", {
                "action": "decide", "anchor": "channel", "when": DAY,
                "ticket": draft["ticket"], "choose": suggested["claim"],
                "reason": "Independent synthetic operator review",
            })
            self.assertEqual(first, {"status": "recorded", "decision": expected_uid})
            again = operator.operate(ws, "unit", {
                "action": "decide", "anchor": "channel", "when": DAY,
                "ticket": draft["ticket"], "choose": suggested["claim"],
                "reason": "Independent synthetic operator review",
            })
            self.assertEqual(again, {"status": "already_recorded", "decision": expected_uid})
        reopened = Workspace(ws.root)
        self.assertEqual(Client(reopened, "unit").call({
            "action": "read", "anchor": "channel", "day": DAY,
        })["value"], VALUE)
