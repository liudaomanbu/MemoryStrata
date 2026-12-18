"""Repeated reads must see current bytes and never approve an old generation."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.access import Broker, Profile
from memorystrata.git_bridge import REF, _git, archive_bytes, parse_archive, snapshot_archive
from memorystrata.journal import Journal, read_snapshot
from memorystrata.ledger import replay, unpackage
from memorystrata.wire import Invalid, encode
from test_access import record, DAY


@unittest.skipUnless(which("git"), "Git required")
class VerifiedSession(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))/"private.git"
        self.journal = Journal.create(self.path)
        self.journal.commit(record("initial", "old", "2032-01-01"))
        self.gate = Broker({"private": self.path}, {"unit": "private"}, policy="p1", admitted=False)
        self.client = self.gate.issue(Profile("client", "test", "local", ("unit",)))

    def answer(self, **options):
        return self.gate.read(self.client, "unit", "channel", DAY, **options)

    def test_cache_hit_is_detached_but_not_historical(self):
        with patch("memorystrata.access.read_snapshot", wraps=read_snapshot) as reads:
            before, _ = self.gate._snapshot()
            before["private"].cards.clear()
            self.assertEqual(self.answer()["value"], "old")
            self.assertEqual(reads.call_count, 1)
            old = self.answer(known_at="2031-12-31T00:00:00Z")
            self.assertEqual(old, {"status": "absent"})
            self.assertEqual(reads.call_count, 2)
            self.assertEqual(self.answer()["value"], "old")
            self.gate.revoke(self.client)
            self.assertFalse(self.gate._verified)
            self.assertEqual(self.answer()["status"], "denied")

    def test_same_reference_different_archive_does_not_hide_failure(self):
        pin = self.answer()["pin"]
        with patch("memorystrata.access.archive_bytes", return_value=b"damaged"):
            self.assertEqual(self.answer(), {"status": "pending"})
            self.assertEqual(self.gate.recheck(self.client, pin, DAY), {"status": "pending"})
        self.assertEqual(self.answer()["value"], "old")
        self.gate.floors["private"] = 9999
        self.assertEqual(self.answer()["status"], "pending")

    def test_direct_archive_snapshot_matches_reparsed_portable_envelope(self):
        oid = _git(self.path, "rev-parse", "--verify", REF).strip().decode("ascii")
        frozen = archive_bytes(self.path, oid)
        with patch("memorystrata.ledger.replay", wraps=replay) as validations:
            direct = snapshot_archive(frozen)
            self.assertEqual(validations.call_count, 1)
        self.assertEqual(encode(direct), encode(unpackage(parse_archive(frozen))))
        with self.assertRaises(Invalid):
            snapshot_archive(b"not a Git archive")

    def test_changed_generation_and_revocation(self):
        prior = self.answer()["pin"]
        self.journal.commit(record("new", "current", DAY))
        self.assertEqual(self.gate.recheck(self.client, prior, DAY), {"status": "pending"})
        self.assertEqual(self.answer()["value"], "current")
        self.gate.valid = lambda: False
        self.assertEqual(self.answer(), {"status": "denied"})
        self.assertFalse(self.gate._verified)

    def test_no_cache_in_protected_workspace(self):
        high = self.path.parent/"other.git"
        Journal.create(high, "sensitive")
        self.gate = Broker({"private": self.path, "sensitive": high}, {"unit": "private"},
                           policy="p2", admitted=True)
        self.client = self.gate.issue(Profile("client", "test", "local", ("unit",)))
        self.assertEqual(self.answer()["value"], "old")
        self.assertFalse(self.gate._verified)
