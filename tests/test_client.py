from pathlib import Path
from io import BytesIO
import json
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client, process_once
from memorystrata.operator import operate
from memorystrata.transport import MAX_REQUEST, serve
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_journal import DAY, policy


def ask(**changes):
    return {"action": "read", "anchor": "channel", "day": DAY, **changes}


def suggest(uid="note", value="A"):
    return {"action": "suggest", "id": uid, "anchor": "channel", "value": value,
            "day": DAY, "text": f"Use {value}", "grade": "direct"}


def request(i, method, **params):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}


@unittest.skipUnless(which("git"), "Git required")
class ClientTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["profiles"]["local"]["source"] = "pair"
        self.w = Workspace.create(self.root/"vault", cfg)
        self.c = Client(self.w, "unit")

    def admin(self, action, **args):
        return operate(self.w, "unit", {"action": action, **args})

    def test_actual_auto_publication_via_published_policy(self):
        events = [{k: v for k, v in e.items() if k in ("id", "op", "data")} for e in policy()]
        self.admin("submit", expected=0, events=events)
        first = self.c.call(suggest())
        self.assertEqual(first["status"], "assessed")
        self.assertEqual(first, self.c.call(suggest()))
        result = Client(Workspace(self.w.root), "unit").call(ask())
        self.assertEqual((result["status"], result["value"], result["confidence"]), ("ready", "A", .8))
        self.assertIsNone(result["review"])
        self.assertEqual(self.admin("status")["version"], len(events)+2)
        self.assertEqual(self.c.call({"action": "submit", "events": events}), {"status": "denied"})
        self.assertEqual(self.c.call({**suggest(), "authority": True}), {"status": "denied"})
        self.assertEqual(self.c.call({"action": "pause", "policy": self.w.policy}), {"status": "denied"})

    def test_approve_then_correct_and_withdraw(self):
        first = self.c.call(suggest())
        self.assertEqual(self.c.call(ask())["status"], "absent")
        review = self.admin("review", anchor="channel", when=DAY)
        req = dict(anchor="channel", when=DAY, ticket=review["ticket"], choose=first["claim"], reason="verified")
        self.assertEqual(self.admin("decide", **req)["status"], "recorded")
        self.assertEqual(self.admin("decide", **req)["status"], "already_recorded")
        pin = self.c.call(ask())["pin"]
        self.assertEqual(self.c.call({"action": "check", "pin": pin, "day": DAY})["status"], "ready")
        second = self.c.call(suggest("other", "B"))
        self.assertEqual(self.c.call({"action": "check", "pin": pin, "day": DAY})["status"], "pending")
        with self.assertRaises(Invalid):
            self.admin("decide", **{**req, "choose": second["claim"]})
        new = self.admin("review", anchor="channel", when=DAY)
        self.admin("decide", **{**req, "choose": second["claim"], "ticket": new["ticket"]})
        self.assertEqual(self.c.call(ask())["value"], "B")
        self.admin("withdraw", claims=[second["claim"]], reason="wrong", id="retire",
                   expected=self.admin("status")["version"])
        self.assertEqual(self.c.call(ask())["status"], "disputed")
        new = self.admin("review", anchor="channel", when=DAY)
        self.admin("decide", **{**req, "choose": None, "ticket": new["ticket"]})
        self.assertEqual(self.c.call(ask())["status"], "absent")
        self.assertNotIn("value", self.c.call(ask()))

    def test_lost_notification_rescan_and_extractor_failure(self):
        raw = self.c.call({"action": "capture", "id": "raw", "text": "not a long-term decision"})
        self.assertEqual(raw["status"], "received")
        self.assertEqual(self.c.call(ask())["status"], "pending")

        def broken(item):
            raise ValueError("hidden processor details")

        res = process_once(self.c, "private", broken)
        self.assertEqual(res["items"][0]["status"], "degraded")
        self.assertNotIn(b"hidden processor details", self.w.broker.stores["private"].inputs())
        next_client = Client(Workspace(self.w.root), "unit")
        self.assertEqual(next_client.call(ask())["status"], "pending")
        process_once(next_client, "private", lambda item: {"claims": [], "outcome": "ok"})
        self.assertFalse(next_client.call({"action": "pending", "level": "private"})["items"])
        self.assertEqual(next_client.call(ask())["status"], "absent")

    def test_mcp_tools_are_not_owner_commands(self):
        inputs = [request(1, "initialize", protocolVersion="2025-11-25"),
                  {"jsonrpc": "2.0", "method": "notifications/initialized"},
                  request(2, "tools/list"), request(3, "tools/call", name="memory_suggest",
                          arguments={k: v for k, v in suggest().items() if k != "action"}),
                  request(4, "tools/call", name="memory_approve", arguments={}),
                  request(5, "tools/call", name="memory_read", arguments={"action": "decide"})]
        incoming = BytesIO(b"".join(json.dumps(x).encode()+b"\n" for x in inputs))
        outgoing = BytesIO()
        serve(self.c, incoming, outgoing, mcp=True)
        output = [json.loads(t) for t in outgoing.getvalue().splitlines()]
        self.assertEqual(len(output), 5)
        self.assertEqual(output[0]["result"]["protocolVersion"], "2025-11-25")
        schemas = {t["name"]: t["inputSchema"]["properties"] for t in output[1]["result"]["tools"]}
        self.assertIn("memory_suggest", schemas)
        self.assertNotIn("memory_decide", schemas)
        for tool in ("memory_read", "memory_check", "memory_suggest", "memory_recall"):
            field = schemas[tool]["day"]
            self.assertEqual(field["type"], "string")
            self.assertIn("YYYY-MM-DD or", field["description"])
            self.assertIn("YYYY-MM-DDTHH:MM:SSZ", field["description"])
        claim = schemas["memory_assess"]["claims"]["items"]["properties"]
        self.assertEqual(claim["when"], schemas["memory_suggest"]["day"])
        self.assertEqual(claim["until"], schemas["memory_suggest"]["day"])
        self.assertNotEqual(schemas["memory_read"]["known_at"], schemas["memory_read"]["day"])
        reply = json.loads(output[2]["result"]["content"][0]["text"])
        self.assertEqual(reply["status"], "assessed")
        self.assertEqual([r["error"]["code"] for r in output[3:]], [-32602, -32602])
        self.assertEqual(self.c.call(ask())["status"], "denied")

    def test_process_jsonl_and_oversize_tail(self):
        packet = b"x"*(MAX_REQUEST+1)+json.dumps(suggest()).encode()+b"\n"
        packet += json.dumps(ask()).encode()+b"\n"
        reply = subprocess.run([sys.executable, "-B", "-m", "memorystrata", "project", "serve",
                                "--home", self.w.root, "--scope", "unit"],
                               input=packet, capture_output=True, check=True, timeout=60)
        self.assertEqual([json.loads(line)["status"] for line in reply.stdout.splitlines()], ["denied", "absent"])
        self.assertEqual(self.admin("status")["version"], 0)
