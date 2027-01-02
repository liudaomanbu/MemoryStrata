"""Only the operator can preview and version a measured policy."""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.measurement import calibrate
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_calibration import fixture
from test_journal import policy


DAY = "2020-02-01"


def measured():
    events = policy()
    samples = [row["data"]["sample"] for row in events[:-1]]
    samples.extend({"event": "held-"+x.lower(), "basis": "separate synthetic check", "source": "pair",
                    "channel": "random", "role": "test", "actual": x, "read": y}
                   for x, y in (("A", "A"), ("B", "A")))
    return {"action": "publish", "anchor": "channel", "batch": "first", "previous": None,
            "config": events[-1]["data"]["config"], "samples": samples}


@unittest.skipUnless(which("git"), "requires Git")
class Measurement(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(root/"vault", default_config("unit"))
        self.store = self.w.broker.stores["private"]
        self.bind = {"action": "bind", "anchor": "channel", "profile": "pair-v1",
                     "source": "pair", "model": "v1"}

    def plan(self, p, *, ticket=None):
        return calibrate(self.w, "unit", p, approve=ticket)

    def confirm(self, p):
        return self.plan(p, ticket=self.plan(p)["approve"])

    def test_operator_deployment_and_rollback(self):
        p = measured()
        proposed = self.plan(p)
        self.assertEqual(self.store.read().version, 0)
        self.assertEqual(proposed["tests"]["test"]["random"]["wrong_promotions"], 1)
        self.assertEqual(self.plan(p, ticket=proposed["approve"])["status"], "published")
        self.assertEqual(self.plan(p)["status"], "already_recorded")
        old = Client(self.w, "unit")
        self.assertEqual(self.confirm(self.bind)["status"], "bound")
        self.assertEqual(old.call({"action": "start", "day": DAY})["status"], "denied")
        self.w = Workspace(self.w.root)
        current = Client(self.w, "unit", "pair-v1")
        ask = {"action": "read", "anchor": "channel", "day": DAY}
        reply = current.call({**ask, "action": "suggest", "text": "choose A", "value": "A",
                              "id": "evidence", "grade": "direct"})
        self.assertEqual(reply["status"], "assessed")
        self.assertEqual(current.call(ask)["confidence"], .8)
        before = self.store.read().version
        revoked = deepcopy(p)
        revoked.update(previous="first", batch="second")
        revoked["config"]["threshold"] = .95
        changes = self.plan(revoked)["recalculated"]
        self.assertEqual((changes[0]["prior"], changes[0]["next"]), ("ready", "candidate"))
        self.assertEqual(self.confirm(revoked)["measurements_added"], 0)
        self.assertEqual(current.call(ask), {"status": "absent"})
        self.assertEqual(self.store.read(version=before).query("unit", "channel", DAY)["value"], "A")
        self.confirm({**p, "batch": "third", "previous": "second"})
        self.assertEqual(current.call(ask)["value"], "A")

    def test_stale_ticket_or_relabeling(self):
        p = measured()
        ticket = self.plan(p)["approve"]
        Client(self.w, "unit").call({"action": "capture", "id": "new", "text": "hello"})
        with self.assertRaises(Invalid):
            self.plan(p, ticket=ticket)
        self.confirm(p)
        for changed in ("version", "axis", "conditions", "grade"):
            modified = deepcopy(p)
            modified.update(batch="second", previous="first")
            modified["config"]["groups"]["pair"][changed] = "changed"
            with self.assertRaises(Invalid):
                self.plan(modified)
        with self.assertRaises(Invalid):
            self.plan({**self.bind, "model": "v2"})
        s = p["samples"][-1]
        with self.assertRaises(Invalid):
            operate(self.w, "unit", {"action": "submit", "expected": self.store.read().version,
                "events": [{"id": "changed", "op": "audit", "data": {"anchor": "channel",
                           "sample": {**s, "channel": "targeted"}}}]})

    def test_no_automatic_enablement_without_holdout(self):
        p = measured()
        p["samples"] = p["samples"][:-2]
        with self.assertRaises(Invalid):
            self.plan(p)
        p["config"]["threshold"] = None
        self.assertIsNone(self.plan(p)["threshold"])

    def test_controlled_calibration_rejects_before_any_source_preview(self):
        from unittest.mock import patch
        from test_security_local_bound import WorkspaceLocalBinding
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"controlled-calibration",WorkspaceLocalBinding.config(None),
                             device_id="node-fixture")
        store = w.broker.stores["private"]
        before = store.read().version
        with patch("memorystrata.measurement.pinned_snapshot",side_effect=AssertionError("unexpected source read")):
            with self.assertRaises(Invalid):
                calibrate(w,"unit",measured())
        self.assertEqual(store.read().version,before)

    def test_distinct_sources_and_reader(self):
        cfg, rows = fixture()
        rows.append({"event": "evaluation", "role": "test", "basis": "verified", "source": "source",
                     "actual": "A", "read": "A", "reader": "reader", "channel": "random"})
        p = {**measured(), "config": cfg, "samples": rows}
        self.confirm(p)
        binding = {**self.bind, "source": "source", "reader": "reader"}
        self.confirm(binding)
        self.w = Workspace(self.w.root)
        current = Client(self.w, "unit", self.bind["profile"])
        rid = current.call({"action": "capture", "id": "case", "text": "choose A"})["receipt"]
        review = {"action": "assess", "id": "review", "receipt": rid, "level": "private",
                  "outcome": "ok", "claims": [{"id": "first-claim", "anchor": "channel",
                  "value": "A", "fragment": "choose A", "grade": "direct", "when": DAY}]}
        cfg = deepcopy(self.w.config)
        cfg["profiles"]["replacement"] = {**cfg["profiles"]["pair-v1"], "reader": "other"}
        new = self.w.change(cfg=cfg)
        self.assertEqual(Client(new, "unit", "replacement").call(review)["status"], "denied")
        same = Client(new, "unit", "pair-v1")
        self.assertEqual(same.call(review)["status"], "ok")
        self.assertAlmostEqual(same.call({"action": "read", "anchor": "channel", "day": DAY})["confidence"], .74)
