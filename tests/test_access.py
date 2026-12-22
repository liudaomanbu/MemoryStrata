"""Read and write grants, live freshness, cross-partition behavior."""
from dataclasses import replace
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.access import Broker, Profile, screen
from memorystrata.journal import Journal
from memorystrata.wire import Invalid
from test_journal import receipt, review

ASK = {"status": "permission_required", "required_level": "sensitive"}
DAY = "2032-01-05"


def record(uid, value, when, *, anchor="channel"):
    return receipt(uid, value, when=when, anchor=anchor)+[
        review(uid, [uid], uid="rv-"+uid, when=when, anchor=anchor)]


@unittest.skipUnless(which("git"), "requires Git")
class Access(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch("memorystrata.access.utc", return_value="2032-01-10T00:00:00Z"))
        self.paths = {k: Path(tmp.name)/(k+".git") for k in ("private", "sensitive")}
        self.low, self.high = [Journal.create(path, level) for level, path in self.paths.items()]
        self.low.commit(record("a", "first", "2032-01-01")+record("b", "docs", "2032-01-01", anchor="help"))
        self.profile = Profile("agent", "small", "sandbox", ("unit",), collect=True, process=True)
        self.capable = replace(self.profile, model_limit="sensitive", environment_limit="sensitive",
                               clearance="sensitive", raw_access=True)
        self.gate = Broker(self.paths, {"unit": "private"}, policy="r1", admitted=True,
                           destinations={"public-notes": "public", "private-notes": "private"})
        self.client = self.gate.issue(self.profile)

    def show(self, client=None, **kw):
        return self.gate.read(client or self.client, "unit", "channel", DAY, **kw)

    def test_cross_level_no_fallback_or_metadata(self):
        old = self.show()["pin"]
        self.assertEqual(self.gate.recheck(self.client, old, DAY), {"status": "ready"})
        self.high.commit(record("x", "restricted", "2032-01-02"))
        self.assertEqual(self.gate.recheck(self.client, old, DAY), {"status": "pending"})
        self.assertEqual(self.show(), ASK)
        self.assertEqual(self.client.taint, "private")
        self.assertEqual(self.gate.read(self.client, "unit", "help", DAY)["value"], "docs")
        self.assertEqual(self.gate.read(self.client, "other", "channel", DAY), {"status": "denied"})
        for blocked in (self.profile, replace(self.capable, environment_limit="private"),
                        replace(self.capable, model_limit="private")):
            p = self.gate.issue(blocked)
            with self.assertRaises(Invalid):
                self.gate.authorize(p, "unit", "sensitive", allow=True)
            self.assertEqual(self.show(p), ASK)
            self.assertEqual(p.taint, "public")
        fresh = self.gate.issue(self.capable)
        self.assertEqual(self.show(fresh), ASK)
        self.gate.authorize(fresh, "unit", "sensitive", allow=True)
        self.assertEqual(self.show(fresh)["value"], "restricted")
        self.assertEqual(fresh.taint, "sensitive")
        self.gate.authorize(fresh, "unit", "sensitive", allow=False)
        self.assertEqual(self.show(fresh), {"status": "denied"})
        self.assertEqual(self.gate.read(fresh, "unit", "help", DAY)["value"], "docs")
        self.assertEqual(fresh.taint, "sensitive")
        automatic = self.gate.issue(replace(self.capable, automatic="sensitive"))
        self.assertEqual(self.show(automatic)["value"], "restricted")
        self.gate.revoke(automatic)
        self.assertEqual(self.show(automatic), {"status": "denied"})

    def test_later_low_fact_same_boundary_dispute_and_partial_recovery(self):
        self.high.commit(record("x", "different", "2032-01-01"))
        trusted = self.gate.issue(replace(self.capable, automatic="sensitive"))
        self.assertEqual(self.show(trusted)["status"], "disputed")
        self.low.commit(record("next", "verified", "2032-01-03"))
        self.assertEqual(self.show(trusted)["value"], "verified")
        partial = Broker({"private": self.low.path}, {"unit": "private"}, floors={"sensitive": 1},
                         policy="p1", admitted=False)
        self.assertEqual(partial.read(partial.issue(self.profile), "unit", "channel", DAY), {"status": "pending"})

    def test_outbound_permits_and_revocation(self):
        self.high.commit(record("x", "restricted", "2032-01-02"))
        s = self.gate.issue(replace(self.capable, automatic="sensitive"))
        self.show(s)
        args = [s, "unit", "post", "public-notes", "public", "ok"]
        nonce = self.gate.approve(*args, ttl=5)
        for i, changed in ((1, "other"), (2, "copy"), (3, "private-notes"),
                           (4, "sensitive"), (5, "ok!")):
            wrong = args.copy()
            wrong[i] = changed
            self.assertEqual(self.gate.release(*wrong, approval=nonce)["status"], "denied")
        self.assertEqual(self.gate.release(*args)["status"], "denied")
        self.assertEqual(self.gate.release(*args, approval=nonce)["status"], "permitted")
        self.assertEqual(self.gate.release(*args, approval=nonce)["status"], "denied")
        with patch("memorystrata.access.monotonic", return_value=1):
            late = self.gate.approve(*args, ttl=2)
        with patch("memorystrata.access.monotonic", return_value=4):
            self.assertEqual(self.gate.release(*args, approval=late)["status"], "denied")
        self.assertEqual(self.gate.collect(s, "unit", "id", "sensitive via context")["status"], "received")
        self.assertNotIn("sensitive via context", str(self.low.read().raw))
        self.gate.revoke(s)
        self.assertEqual(self.gate.release(*args, approval=late)["status"], "denied")

    def test_capture_guard_replay_and_owner_only(self):
        before = self.low.read().version
        secret = "password: " + "simulated"
        self.assertEqual(self.gate.collect(self.client, "unit", "cred", secret)["status"], "denied")
        self.assertEqual(self.gate.collect(self.client, "unit", "restricted", "patient_id: demo"), ASK)
        self.assertEqual(self.low.read().version, before)
        args = (self.client, "unit", "event", "Rollout next.")
        ack = self.gate.collect(*args)
        self.assertEqual(self.gate.collect(*args), ack)
        self.assertEqual(self.show(), {"status": "pending"})
        key = ack["receipt"]
        self.assertEqual(self.gate.raw(self.client, "unit", "private", key)["status"], "denied")
        data = {"receipt": key, "outcome": "ok", "claims": []}
        self.assertEqual(self.gate.assess(self.client, "unit", "private", "r",
                                         {**data, "authority": True})["status"], "denied")
        self.assertEqual(self.gate.assess(self.client, "unit", "private", "r", data)["status"], "ok")
        self.assertEqual(self.show()["value"], "first")
        self.assertEqual(self.gate.raw(self.gate.issue(self.capable), "unit", "private", key)["text"], args[-1])

    def test_screen(self):
        with self.assertRaises(Invalid):
            screen({"api_key": "synthetic"})
        with self.assertRaises(Invalid):
            screen("pass\u200bword："+"dummy")
        self.assertEqual(screen("身份证: 示例"), "sensitive")
        # Algorithmically constructed synthetic GB 11643 CN IDs (not real personal data).
        valid_id = "110101200001010010"
        self.assertEqual(screen(valid_id), "sensitive")
        self.assertEqual(screen(f"证件{valid_id}已登记"), "sensitive")
        # Hex digests and alphanumeric tokens containing the same 18 digits must not false-positive.
        self.assertEqual(screen(f"a{valid_id}f" + "0" * 44), "public")
        self.assertEqual(screen(f"d-{valid_id}" + "b" * 34), "public")
        # Invalid check digit or impossible calendar date must not match bare CN ID rule.
        self.assertEqual(screen("110101200001010011"), "public")
        self.assertEqual(screen("110101199902290016"), "public")

    def test_no_silent_collection_to_less_restricted_level(self):
        s = self.gate.issue(self.capable)
        self.gate.authorize(s, "unit", "sensitive", allow=True)
        received = self.gate.collect(s, "unit", "first", "patient_id: synthetic")
        self.assertEqual(received["status"], "received")
        self.assertNotIn(received["receipt"], self.low.read().raw)
        self.assertIn(received["receipt"], self.high.read().raw)
        self.assertEqual(self.show(), ASK)
        self.assertEqual(self.gate.collect(s, "unit", "first", "bland")["status"], "denied")
        self.assertEqual(self.gate.collect(s, "unit", "secret", "password: synthetic")["status"], "denied")

    def test_separate_public_root(self):
        path = self.low.path.parent / "public.git"
        Journal.create(path, "public").commit(record("doc", "public", DAY, anchor="api"))
        gate = Broker({**self.paths, "public": path}, {"unit": "public"}, policy="r2", admitted=False)
        client = gate.issue(replace(self.profile, clearance="public"))
        self.assertEqual(gate.read(client, "unit", "api", DAY)["value"], "public")
        self.assertEqual(gate.read(client, "unit", "channel", DAY),
                         {"status": "permission_required", "required_level": "private"})

    def test_kernel_probe_if_available(self):
        import sys
        if sys.platform != "linux":
            self.skipTest("optional Linux kernel probe")
        from tools.verify_boundary import run
        result = run()
        if result == "unavailable":
            self.skipTest("kernel restriction unavailable; not a successful isolation test")
        self.assertEqual(result, "passed")
