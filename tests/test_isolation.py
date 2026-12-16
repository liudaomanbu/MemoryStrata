"""Observable boundaries of the synthetic read gate; no OS access changes."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import json
import subprocess
import sys
import unittest

from memorystrata import demo, isolation_demo, storage
from memorystrata.demo import day, moment
from memorystrata.isolation import Gate
from memorystrata.isolation_demo import CATALOGUE, FORM, HIGH_ID, HIGH_VALUE, HIDDEN, LOW_OLD, OTHER_SCOPE_VALUE, ROUTE
from memorystrata.wire import Invalid

DENIED = {"status": "denied"}
NEEDS_HIGH = {"status": "permission_required", "required_level": "sensitive"}
PENDING = {"status": "pending"}


class ApplicationIsolation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stores = isolation_demo.populate(self.root)
        self.gate = Gate(routes=CATALOGUE, stores=self.stores)
        self.low = self.gate.issue(scopes=["launch"], levels=["private"])
        self.high = self.gate.issue(scopes=["launch"], levels=["private", "sensitive"])

    def test_missing_grant_and_other_scope_never_read_the_store(self):
        query = isolation_demo.query
        with patch("memorystrata.isolation.storage.load", side_effect=AssertionError("storage should not be opened")):
            self.assertEqual(query(self.gate.issue(), ROUTE), DENIED)
            self.assertEqual(query(self.low, HIDDEN), DENIED)
            self.assertEqual(query(self.low, ("unknown", "unknown.anchor")), DENIED)
            self.assertEqual(query(self.low, ("launch", "console.note")), DENIED)
            self.assertEqual(query(self.low, ("launch", "unclassified.anchor")), DENIED)
            self.assertEqual(query(self.low, ROUTE), NEEDS_HIGH)
            self.assertEqual(query(self.low, ROUTE, version=1), NEEDS_HIGH)
            self.assertEqual(query(self.low, ROUTE, known_at=moment(1)), NEEDS_HIGH)
        with self.assertRaises(Invalid):
            self.gate.issue(scopes=["launch"], levels=["administrator"])

    def test_minimal_authorized_results_and_old_lower_value_not_used(self):
        query = isolation_demo.query
        # This process is the owner. It can read the database directly and
        # demonstrates both that the old value exists and what is NOT isolated.
        _, owner = storage.load(self.stores["private"])
        raw = owner.query(scope=ROUTE[0], anchor=ROUTE[1], valid_at=day(6))
        self.assertEqual(raw["value"], LOW_OLD)
        self.assertEqual(query(self.low, FORM), {"status": "ready", "value": "markdown"})
        self.assertEqual(query(self.low, ROUTE), NEEDS_HIGH)
        self.assertEqual(query(self.high, HIDDEN), DENIED)
        self.assertEqual(query(self.high, ROUTE), {"status": "ready", "value": HIGH_VALUE})
        self.assertEqual(query(self.high, ROUTE, known_at=moment(1)), {"status": "absent"})
        self.assertNotIn(HIGH_ID, json.dumps(query(self.high, ROUTE)))
        other = self.gate.issue(scopes=["console"], levels=["private"])
        self.assertEqual(query(other, HIDDEN), {"status": "ready", "value": OTHER_SCOPE_VALUE})

    def test_session_write_intent_does_not_touch_any_store(self):
        before = {k: storage.export(v) for k, v in self.stores.items()}
        with patch("memorystrata.isolation.storage.commit", side_effect=AssertionError("writes forbidden")):
            self.assertEqual(self.low.submit(scope="console", operation={"scope": "console"}), DENIED)
            self.assertEqual(self.high.submit(scope="launch", operation={"level": "sensitive"}), DENIED)
        self.assertEqual(before, {k: storage.export(v) for k, v in self.stores.items()})

    def test_revoking_a_grant_after_opening_store_cannot_return_a_value(self):
        # Hold the physical load in another thread; revoke while that read is
        # in flight. The second application-boundary check drops the result.
        opened, resume = Event(), Event()
        real_load = storage.load

        def temporary_pause(path):
            opened.set()
            if not resume.wait(10):
                raise AssertionError("revocation test did not release the query")
            return real_load(path)

        with patch("memorystrata.isolation.storage.load", side_effect=temporary_pause):
            with ThreadPoolExecutor(max_workers=1) as workers:
                future = workers.submit(isolation_demo.query, self.high, ROUTE)
                try:
                    self.assertTrue(opened.wait(10))
                    self.gate.revoke(self.high)
                finally:
                    resume.set()
                self.assertEqual(future.result(timeout=10), DENIED)
        self.assertEqual(isolation_demo.query(self.high, ROUTE, version=1), DENIED)
        fresh_ungranted = self.gate.issue()
        self.assertEqual(isolation_demo.query(fresh_ungranted, ROUTE), DENIED)

    def test_partial_restore_and_misrouted_partition_fail_closed(self):
        low_bundle = storage.export(self.stores["private"])
        high_bundle = storage.export(self.stores["sensitive"])
        for marker in (HIGH_VALUE, HIGH_ID):
            self.assertNotIn(marker.encode(), low_bundle)
            self.assertNotIn(marker.encode(), self.stores["private"].read_bytes())
            self.assertIn(marker.encode(), high_bundle)
        p = self.root / "restored"
        p.mkdir()
        low_path, high_path = p / "low.sqlite", p / "high.sqlite"
        storage.restore(low_path, low_bundle)
        broken = Gate(routes=CATALOGUE, stores={"private": low_path, "sensitive": high_path})
        low = broken.issue(scopes=["launch"], levels=["private"])
        high = broken.issue(scopes=["launch"], levels=["private","sensitive"])
        self.assertEqual(isolation_demo.query(low, ROUTE), NEEDS_HIGH)
        self.assertEqual(isolation_demo.query(high, ROUTE), PENDING)
        self.assertEqual(isolation_demo.query(low, FORM), {"status":"ready","value":"markdown"})
        storage.restore(high_path, high_bundle)
        self.assertEqual(isolation_demo.query(high, ROUTE), {"status":"ready","value":HIGH_VALUE})
        self.assertEqual(isolation_demo.query(low, ROUTE), NEEDS_HIGH)
        self.assertEqual(storage.export(low_path), low_bundle)
        with self.assertRaisesRegex(Invalid, "must be distinct"):
            Gate(routes=CATALOGUE, stores={"private": low_path, "sensitive": low_path})
        wrong = Gate(routes=CATALOGUE, stores={"private": high_path, "sensitive": low_path})
        handle = wrong.issue(scopes=["launch"], levels=["private","sensitive"])
        self.assertEqual(isolation_demo.query(handle, ROUTE), PENDING)
        self.assertEqual(isolation_demo.query(handle, FORM), PENDING)

    def test_degraded_or_disputed_sensitive_read_has_no_lower_fallback(self):
        query = isolation_demo.query
        with patch("memorystrata.isolation.storage.load", side_effect=Invalid("/synthetic path " + HIGH_ID)):
            self.assertEqual(query(self.high, ROUTE), PENDING)
        with patch("memorystrata.ledger.Ledger.query", return_value={
            "status":"disputed", "candidates":[HIGH_VALUE, LOW_OLD], "sources":[HIGH_ID],
        }):
            self.assertEqual(query(self.high, ROUTE), {"status":"disputed"})
            self.assertEqual(query(self.low, ROUTE), NEEDS_HIGH)

    def test_transitive_known_cross_scope_link_blocks_a_derived_value(self):
        op = demo.operation(2, 7)
        _, private = storage.load(self.stores["private"])
        aid = demo.record("helper", "synthetic", 1, op, "r-low-form")
        aid["links"] = [{"id":"separate","revision":1}]
        changed = private.evidence("format", 1)["record"]
        changed.update(
            revision=2, updated_at=op["published_at"], value=OTHER_SCOPE_VALUE,
            links=[{"id":"helper","revision":1}],
        )
        op["records"] = [changed, aid]
        storage.commit(self.stores["private"], op)
        self.assertEqual(isolation_demo.query(self.low, FORM), PENDING)
        self.assertEqual(isolation_demo.query(self.low, FORM, version=1), {"status":"ready","value":"markdown"})

    def test_valid_older_restore_below_trusted_version_floor_is_pending(self):
        path = self.root / "older.sqlite"
        storage.initialize(path, level="sensitive")  # valid v0, no current authority
        gate = Gate(
            routes=CATALOGUE,
            stores={"private": self.stores["private"], "sensitive": path},
            minimum_versions=isolation_demo.FLOORS,
        )
        reader = gate.issue(scopes=["launch"], levels=["private","sensitive"])
        self.assertEqual(isolation_demo.query(reader, ROUTE), PENDING)
        self.assertEqual(isolation_demo.query(reader, ROUTE, version=0), PENDING)

    def test_actual_cli_does_not_print_vault_canaries(self):
        args = [sys.executable,"-B","-m","memorystrata","isolation-demo"]
        r = subprocess.run(args,check=True,capture_output=True,timeout=30)
        for marker in (HIGH_VALUE, HIGH_ID, OTHER_SCOPE_VALUE, LOW_OLD):
            self.assertNotIn(marker.encode(),r.stdout)
        state = json.loads(r.stdout)
        self.assertEqual(state["application_checks"]["private_request_needing_sensitive"],NEEDS_HIGH)
        self.assertIn("not enforced",state["os_isolation"])


if __name__ == "__main__":
    unittest.main()
