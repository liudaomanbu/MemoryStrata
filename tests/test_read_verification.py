"""The single-pass SQLite reader must not skip integrity or domain checks."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from memorystrata import demo, storage
from memorystrata.ledger import Invalid, package, replay
from memorystrata.wire import digest, encode, receipt


def _fixture(n):
    return storage.from_operations(demo.fixture()[:n])


def _rewrite(db, s):
    # Deliberately simulate a broken external writer, not a supported user
    # editing path. Recompute the outer checksum so its presence alone cannot
    # make the optimized reader pass the following negative controls.
    with closing(sqlite3.connect(db)) as conn, conn:
        for step in s.get("history", []):
            ack = step["receipt"]
            conn.execute(
                "UPDATE operations SET request=?, receipt=? WHERE version=?",
                (encode(step["request"]), encode(ack), ack["version"]),
            )
        conn.execute("UPDATE metadata SET sha256=?", (digest(s),))


class SinglePassRead(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.root = Path(location.name)

    def test_streamed_manifest_matches_independent_wire_encoder(self):
        for n in (0, 1, 3, 8, 11):
            with self.subTest(versions=n):
                s = _fixture(n)
                db = self.root / f"snapshot-{n}.sqlite"
                storage.initialize(db, snapshot=s)
                self.assertEqual(storage.export(db), package(s))
                stored, view = storage.load(db)
                self.assertEqual(stored, s)
                self.assertEqual(view.progress(), replay(s).progress())
                self.assertEqual(
                    view.query(**demo.OPTIONS, valid_at=demo.day(6)),
                    replay(s).query(**demo.OPTIONS, valid_at=demo.day(6)),
                )

    def test_sqlite_input_is_normalized_not_hashed_as_opaque_blobs(self):
        s = _fixture(1)
        db = self.root / "pretty.sqlite"
        storage.initialize(db, snapshot=s)
        # The previous reader accepted a different physical spelling of
        # precisely the same data. Do not make that read path incompatible.
        req, ack = s["history"][0]["request"], s["history"][0]["receipt"]
        data = json.dumps(req, sort_keys=True, indent=4).encode("utf-8")
        ack_data = json.dumps(ack, sort_keys=True, indent=4).encode("utf-8")
        self.assertNotEqual(data, encode(req))
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE operations SET request=?, receipt=?", (data, ack_data))
        self.assertEqual(storage.export(db), package(s))

    def test_rehashed_manifest_does_not_hide_a_later_bad_receipt(self):
        s = _fixture(3)
        db = self.root / "bad-receipt.sqlite"
        storage.initialize(db, snapshot=s)
        changed = deepcopy(s)
        changed["history"][2]["request"]["records"][0]["body"] += " changed"
        _rewrite(db, changed)
        # The requested day precedes the damaged publication. A load must
        # still verify the complete committed source before serving history.
        with self.assertRaisesRegex(Invalid, "changed operation receipt"):
            src, _ = storage.load(db)
            replay(src, version=1).query(**demo.OPTIONS, valid_at=demo.day(6))

    def test_matching_hash_chain_does_not_hide_bad_domain_references(self):
        s = _fixture(3)
        db = self.root / "bad-evidence.sqlite"
        storage.initialize(db, snapshot=s)
        changed = deepcopy(s)
        changed["history"][2]["request"]["records"][0]["evidence"][0]["source"] = "missing-source"
        previous = ""
        for entry in changed["history"]:
            req, old = entry["request"], entry["receipt"]
            ack = receipt(req["operation_id"], old["version"], previous, old["affected"], digest(req))
            self.assertEqual(ack["previous_receipt_sha256"], previous)
            previous = digest(ack)
            entry["receipt"] = ack
        _rewrite(db, changed)
        with self.assertRaisesRegex(Invalid, "unavailable evidence"):
            storage.export(db)

    def test_missing_snapshot_manifest_is_not_a_successful_fast_read(self):
        db = self.root / "bad-manifest.sqlite"
        storage.initialize(db, snapshot=_fixture(3))
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE metadata SET sha256=?", ("0" * 64,))
        with self.assertRaisesRegex(Invalid, "manifest mismatch"):
            storage.load(db)


if __name__ == "__main__":
    unittest.main()
