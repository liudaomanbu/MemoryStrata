"""Synthetic, transport-level contracts for the two read-only review tools."""
import json
from dataclasses import replace
from pathlib import Path
from io import BytesIO
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import triage
from memorystrata.client import Client
from memorystrata.transport import RPC, serve
from memorystrata.workspace import Workspace, default_config
from test_health import files
from test_journal import DAY, receipt

HEALTH = dict(level="private", reference_day=DAY, candidate_age_days=4)
TRIAGE = dict(level="private", cap=0)


def rpc_message(i, method, **params):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}


def open_rpc(client):
    rpc = RPC(client)
    rpc.call(rpc_message(1, "initialize", protocolVersion="2025-11-25"))
    rpc.call({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return rpc


def invoke(rpc, name, **args):
    raw = rpc.call(rpc_message(3, "tools/call", name="memory_"+name, arguments=args))
    reply = raw["result"]
    return json.loads(reply["content"][0]["text"]), reply["isError"]


@unittest.skipUnless(which("git"), "Git required")
class Reports(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(self.tmp)/"vault"
        cfg = default_config("unit")
        cfg["scopes"]["neighbor"] = "private"
        cfg["profiles"]["observer"] = {**cfg["profiles"]["local"], "process": False}
        self.w = Workspace.create(self.root, cfg)
        self.c = Client(self.w, "unit")
        self.addCleanup(self.c.close)
        self.rpc = open_rpc(self.c)

    def dispute(self):
        self.w.broker.stores["private"].commit(receipt("first", "Alpha", checked=True)
                                              + receipt("second", "Beta", checked=True))

    def test_transport_discovery_and_content_match_jsonl(self):
        listed = self.rpc.call(rpc_message(2, "tools/list"))["result"]["tools"]
        tools = {t["name"]: t["inputSchema"] for t in listed}
        for name, args in (("health", HEALTH), ("triage", TRIAGE)):
            schema = tools["memory_"+name]
            self.assertEqual(set(schema["required"]), set(args))
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(schema["properties"]["level"]["type"], "string")
        self.assertEqual(tools["memory_triage"]["properties"]["cap"]["minimum"], 0)
        before = files(self.root)
        report, failed = invoke(self.rpc, "health", **HEALTH)
        self.assertFalse(failed)
        self.assertEqual((report["status"], report["summary"]), ("verified", "clear"))
        buf = BytesIO()
        serve(Client(self.w, "unit"),
              BytesIO(json.dumps(dict(action="health", **HEALTH)).encode()+b"\n"), buf)
        self.assertEqual(json.loads(buf.getvalue()), report)
        self.assertEqual(files(self.root), before)
        self.assertEqual(self.c.session.pins, {})

    def test_unknown_history_still_shows_fresh_urgent_without_subject_or_counts(self):
        self.dispute()
        remote = receipt("other-a", "Delta", checked=True)+receipt("other-b", "Gamma", checked=True)
        for event in remote:
            event["scope"] = "neighbor"
        self.w.broker.stores["private"].commit(remote)
        before = files(self.root)
        got, failed = invoke(self.rpc, "triage", **TRIAGE)
        self.assertFalse(failed)
        self.assertEqual(set(got), {"status", "ordinary_status", "urgent"})
        self.assertEqual((got["status"], got["ordinary_status"]), ("review_only", "unverified"))
        self.assertEqual([x["reason"] for x in got["urgent"]], ["disputed"])
        self.assertRegex(got["urgent"][0]["key"], r"^[0-9a-f]{32}$")
        for text in ("Alpha", "channel", "neighbor", "first", "Beta", "Delta"):
            self.assertNotIn(text, str(got))
        self.assertEqual(invoke(self.rpc, "triage", level="private", cap=5)[0], got)
        self.assertEqual(self.c.session.pins, {})
        self.assertEqual(files(self.root), before)

    def test_verified_policy_and_actual_history_cap_and_urgent(self):
        policy = triage.Policy(60, 2, 600, 2, 1, 1)
        card = triage.Card("unit", "private", "a"*32, "pending", 120, None,
                           False, False, True, False, False, True)
        cards = [card, replace(card, key="b"*32), replace(card, key="c"*32, state="disputed")]
        delivered = [triage.Delivery("unit", "private", card.key, 121, False)]
        def provider(scope, level, oid):
            self.assertEqual((scope, level), ("unit", "private"))
            return oid, policy, cards, delivered
        c = Client(self.w, "unit", triage_source=provider)
        self.addCleanup(c.close)
        rpc, before = open_rpc(c), files(self.root)
        with patch("memorystrata.client.time", return_value=130):
            out, failed = invoke(rpc, "triage", level="private", cap=9)
            zero, _ = invoke(rpc, "triage", **TRIAGE)
        self.assertFalse(failed)
        self.assertEqual((out["effective_cap"], out["ordinary"]), (2, ["b"*32]))
        self.assertEqual((zero["effective_cap"], zero["ordinary"]), (0, []))
        self.assertEqual(out["urgent"], [{"key": "c"*32, "reason": "disputed"}])
        self.assertEqual(zero["urgent"], out["urgent"])
        self.assertEqual(files(self.root), before)
        self.assertEqual(c.session.pins, {})

    def test_missing_source_and_stale_snapshot_are_not_zero(self):
        self.dispute()
        for source, expected in ((lambda s, l, oid: (oid, None, None, None), "review_only"),
                                 (lambda s, l, oid: ("unverified", None, None, None), "unverified")):
            c = Client(self.w, "unit", triage_source=source)
            self.addCleanup(c.close)
            got, failed = invoke(open_rpc(c), "triage", **TRIAGE)
            self.assertEqual(got["status"], expected)
            if failed:
                self.assertEqual(got, {"status": "unverified"})
            else:
                self.assertEqual(got["urgent"][0]["reason"], "disputed")
                self.assertNotIn("ordinary", got)
        self.w.broker.floors["private"] = 999
        for name, args in (("triage", TRIAGE), ("health", HEALTH)):
            self.assertEqual(invoke(self.rpc, name, **args), ({"status": "unverified"}, True))

    def test_role_scope_taint_and_revoke(self):
        observer = Client(self.w, "unit", "observer")
        self.addCleanup(observer.close)
        found = open_rpc(observer).call(rpc_message(2, "tools/list"))["result"]["tools"]
        self.assertTrue({"memory_health", "memory_triage"}.isdisjoint(t["name"] for t in found))
        for name, args in (("triage", TRIAGE), ("health", HEALTH)):
            self.assertEqual(observer.call(dict(action=name, **args)), {"status": "denied"})
            self.assertEqual(invoke(self.rpc, name, scope="neighbor", **args), ({"status": "denied"}, True))
        self.c.session.taint = "sensitive"
        for name, args in (("triage", TRIAGE), ("health", HEALTH)):
            self.assertEqual(invoke(self.rpc, name, **args), ({"status": "denied"}, True))
        fresh = Client(self.w, "unit")
        rpc = open_rpc(fresh)
        self.assertEqual(invoke(rpc, "health", **HEALTH)[0]["status"], "verified")
        fresh.close()
        for name, args in (("triage", TRIAGE), ("health", HEALTH)):
            self.assertEqual(invoke(rpc, name, **args), ({"status": "denied"}, True))

    def test_report_parameters_are_not_authority(self):
        before = files(self.root)
        for cap in (-1, True, "2"):
            self.assertEqual(invoke(self.rpc, "triage", level="private", cap=cap),
                             ({"status": "invalid_request"}, True))
        for field in ("policy", "deliveries", "cards", "snapshot", "path"):
            self.assertEqual(invoke(self.rpc, "triage", **TRIAGE, **{field: None}),
                             ({"status": "denied"}, True))
        self.assertEqual(invoke(self.rpc, "health", **{**HEALTH, "reference_day": "unknown"}),
                         ({"status": "invalid_request"}, True))
        self.assertEqual(files(self.root), before)

    def test_cli_matches_protocol_on_same_synthetic_vault(self):
        before = files(self.root)
        common = ["--home", str(self.root), "--scope", "unit", "--level", "private"]
        for verb, flags, expected in (("health", ["--reference-day", DAY, "--candidate-age-days", "4"],
                                       invoke(self.rpc, "health", **HEALTH)[0]),
                                      ("memory_triage", ["--cap", "0"],
                                       invoke(self.rpc, "triage", **TRIAGE)[0])):
            run = subprocess.run([sys.executable, "-m", "memorystrata", "project", verb, *common, *flags],
                                 cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True)
            self.assertEqual(json.loads(run.stdout), expected)
        self.assertEqual(files(self.root), before)
