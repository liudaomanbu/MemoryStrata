"""Exact startup through fresh synthetic ledgers and installed MCP stdio."""
from json import loads
from pathlib import Path
from shutil import which
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.journal import stable
from memorystrata.workspace import Workspace, default_config
from test_access import record
from test_journal import DAY, event, receipt
from test_workspace import handoff
from tools.accept_project import Trial, line

HERE = Path(__file__).resolve().parents[1]
EXACT = {"day": DAY, "task": "alpha", "task_mode": "exact"}
LONG = "Review this fictional proposal in the selected project only. " * 24


def task(uid, name, phase="active", *, goal=LONG, scope="unit"):
    return event(uid, "task", scope=scope, task=name, phase=phase, previous=None,
                 reason="Synthetic lifecycle", goal=goal, **({"confirm": True} if phase == "completed" else {}))


@unittest.skipUnless(which("git"), "requires Git")
class ExactStartup(unittest.TestCase):
    def init(self, cfg=None):
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root / "workspace", cfg or default_config("unit"))
        c = Client(w, "unit")
        self.addCleanup(c.close)
        return w, c

    def test_default_order_exact_envelope_and_required_items(self):
        w, c = self.init()
        w.owner("private", [task("a", "alpha"), task("b", "beta", goal="Only the beta goal")]
                + record("ordinary", "a synthetic confirmed decision", DAY, anchor="must")
                + receipt("left", "left", checked=True) + receipt("right", "right", checked=True), expected=0)

        def ask(**kw):
            return c.call({"action":"start", "day":DAY, "task":"alpha", **kw})

        overview = ask()
        self.assertEqual([t["task"] for t in overview["tasks"]], ["alpha", "beta"])
        self.assertEqual([t["task"] for t in ask(budget=700)["tasks"]], ["beta"])
        required = {"task_mode":"exact", "required":["must"]}
        exact = ask(**required)
        self.assertEqual(exact["status"], "selected")
        self.assertEqual([t["task"] for t in exact["tasks"]], ["alpha"])
        self.assertNotIn(b"beta", stable(exact))
        self.assertNotIn("content", exact)
        self.assertFalse(exact["truncated"])
        self.assertEqual([i["status"] for i in exact["items"]], ["disputed", "ready"])
        self.assertEqual({i["anchor"] for i in exact["items"]}, {"must", "channel"})
        self.assertEqual(len(stable(exact)), exact["bytes"])
        self.assertEqual(ask(**required, budget=exact["bytes"])["status"], "selected")
        self.assertEqual(ask(**required, lines=exact["lines"])["status"], "selected")
        self.assertEqual(ask(**required, budget=exact["bytes"] - 1), {"status":"budget_exceeded"})
        self.assertEqual(ask(**required, lines=exact["lines"] - 1), {"status":"budget_exceeded"})
        self.assertEqual(ask(task_mode="exact", budget=700), {"status":"budget_exceeded"})
        for wrong in (None, "", False, "priority", [], {}):
            self.assertEqual(ask(task_mode=wrong), {"status":"denied"})
        self.assertEqual(c.call({"action":"start", "day":DAY, "task_mode":"exact"}), {"status":"denied"})

    def test_unavailable_scope_phase_and_partition_collision(self):
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {**cfg["profiles"]["local"], "clearance":"sensitive",
                                   "model_limit":"sensitive", "environment_limit":"sensitive",
                                   "automatic":"sensitive"}
        w, c = self.init(cfg)
        high = Client(w, "unit", "high")
        self.addCleanup(high.close)
        w.owner("private", [
            task("one", "alpha", goal="Visible unique task"),
            task("paused", "paused-task", "paused", goal="Paused goal"),
            task("closed", "closed-task", "completed", goal="Closed goal"),
            task("remote", "remote-task", goal="Other scope", scope="other"),
        ], expected=0)
        w.owner("sensitive", [
            task("sensitive-only", "hidden-task", goal="Confidential: only other partition"),
            task("sensitive-collision", "alpha", "paused", goal="Confidential: same name"),
        ], expected=0)

        def ask(client, name):
            return client.call({"action":"start", "day":DAY, "task":name, "task_mode":"exact"})

        low = ask(c, "alpha")
        self.assertEqual([r["goal"] for r in low["tasks"]], ["Visible unique task"])
        self.assertNotIn(b"Confidential", stable(low))
        for name in ("absent", "remote-task", "hidden-task", "paused-task", "closed-task"):
            with self.subTest(task=name):
                self.assertEqual(ask(c, name), {"status":"pending"})
        self.assertEqual(ask(high, "alpha"), {"status":"pending"})
        self.assertEqual(high.session.snapshots, {})
        self.assertEqual(list(c.session.snapshots), [low["snapshot"]])

    def test_exact_collision_is_not_resolved_by_dependency_routing(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {**cfg["profiles"]["local"], "clearance":"sensitive",
                                   "model_limit":"sensitive", "environment_limit":"sensitive",
                                   "automatic":"sensitive"}
        w, low = self.init(cfg)
        high = Client(w, "unit", "high")
        self.addCleanup(high.close)
        w.owner("private", [task("ordinary-alpha", "alpha", goal="First independent task")], expected=0)

        def exact(client, name="alpha"):
            return client.call({"action":"start", **EXACT, "task":name})

        before = exact(low)
        self.assertEqual([r["goal"] for r in before["tasks"]], ["First independent task"])
        for name in ("alpha", "standalone"):
            new = task("upper-" + name, name, goal="Second independent task " + name)
            new["data"]["requirements"] = {"ordinary-dependency": None}
            level_version = w.broker.stores["sensitive"].read().version
            w.owner("sensitive", [new], expected=level_version)
        self.assertIsNone(w.broker._access(high.session, "unit", "private"))
        self.assertIsNone(w.broker._access(high.session, "unit", "sensitive"))
        books, _ = w.broker._snapshot()
        self.assertEqual([books[x].tasks["unit", "alpha"]["phase"] for x in ("private", "sensitive")],
                         ["active", "active"])
        self.assertEqual(books["private"].tasks["unit", "alpha"]["requirements"], {})
        self.assertEqual(w.broker._route(books, "unit", "ordinary-dependency"), ["private"])
        after = exact(low)
        self.assertEqual({k:v for k,v in after.items() if k != "snapshot"},
                         {k:v for k,v in before.items() if k != "snapshot"})
        self.assertEqual(exact(high), {"status":"pending"})
        self.assertEqual(exact(high, "standalone"), {"status":"pending"})
        self.assertEqual(high.session.snapshots, {})

        default = high.call({"action":"start", "day":DAY, "task":"alpha"})
        self.assertEqual([r["goal"] for r in default["tasks"]], ["First independent task"])

    def test_refresh_invalidated_by_handoff_update_new_arrival_and_revocation(self):
        w, c = self.init()
        w.owner("private", [task("one", "alpha", goal="Verify the fixture only")], expected=0)

        def start():
            return c.call({"action":"start", **EXACT})

        def check(state):
            return c.call({"action":"refresh", "day":DAY, "snapshot":state["snapshot"]})

        s = start()
        self.assertEqual(check(s), {"status":"ready"})
        args = w.issue(), "private", "unit", "alpha"
        first = w.handoff(*args, content=handoff("first synthetic checkpoint"))
        self.assertEqual(check(s), {"status":"pending"})
        s = start()
        self.assertNotIn(b"first synthetic checkpoint", stable(s))
        w.handoff(*args, content=handoff("second synthetic checkpoint"), previous=first["version"])
        self.assertEqual(check(s), {"status":"pending"})
        s = start()
        with patch("memorystrata.access.utc", return_value=DAY + "T01:00:00Z"):
            received = c.call({"action":"capture","id":"fresh","text":"Unreviewed synthetic item."})
        self.assertEqual(received["status"], "received")
        self.assertEqual(check(s), {"status":"pending"})
        s = start()
        self.assertTrue(s["pending"])
        w.broker.authorize(c.session, "unit", "private", allow=False)
        self.assertEqual(check(s), {"status":"pending"})
        self.assertEqual(start(), {"status":"denied"})

    def test_installed_mcp_schema_selection_failure_and_session_switch(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        program = root / "installed.pyz"
        run([sys.executable, "-I", str(HERE / "tools" / "build_zipapp.py"), str(program)],
            capture_output=True, check=True, timeout=45)
        trial = Trial(root, program)
        trial.command("init")
        events = (task("first", "alpha", scope="sample"),
                  task("second", "beta", goal="Only the beta evidence", scope="sample"))
        trial.publish(*({k: e[k] for k in ("id", "op", "data")} for e in events))

        def rpc(*messages):
            init = {"id":1, "method":"initialize",
                    "params":{"protocolVersion":"2025-11-25","capabilities":{},
                              "clientInfo":{"name":"synthetic","version":"1"}}}
            requests = [init, {"method":"notifications/initialized"}]
            requests.extend(dict(msg, id=i) for i, msg in enumerate(messages, 2))
            res = run(trial.args("mcp"), cwd=trial.work,
                      input=b"".join(line({"jsonrpc":"2.0",**f}) for f in requests),
                      capture_output=True, check=True, timeout=60)
            replies = [loads(s) for s in res.stdout.splitlines()]
            self.assertEqual([r["id"] for r in replies], list(range(1, len(messages) + 2)))
            return [r["result"] for r in replies[1:]]

        def frame(tool, **args):
            return {"method":"tools/call", "params":{"name":"memory_"+tool,"arguments":args}}

        def data(reply):
            return loads(reply["content"][0]["text"])

        start = frame("start", **EXACT)
        before = trial.version()
        listed, ok, fallback, absent, short, invalid = rpc(
            {"method":"tools/list"}, start, frame("start", day=DAY, task="alpha", budget=600),
            frame("start", **{**EXACT,"task":"no-such"}),
            frame("start", **EXACT, budget=600), frame("start", day=DAY, task_mode="exact"))
        schema = next(s["inputSchema"] for s in listed["tools"] if s["name"] == "memory_start")
        self.assertEqual(schema["required"], ["day"])
        self.assertEqual(schema["properties"]["task_mode"]["enum"], ["exact"])
        self.assertEqual([r["task"] for r in data(ok)["tasks"]], ["alpha"])
        self.assertEqual([r["task"] for r in data(fallback)["tasks"]], ["beta"])
        self.assertEqual(data(absent), {"status":"pending"})
        self.assertEqual(data(short), {"status":"budget_exceeded"})
        self.assertTrue(short["isError"])
        self.assertEqual(data(invalid), {"status":"denied"})
        stale, renewed = map(data, rpc(frame("refresh", day=DAY, snapshot=data(ok)["snapshot"]), start))
        self.assertEqual(stale, {"status":"pending"})
        self.assertEqual([r["task"] for r in renewed["tasks"]], ["alpha"])
        self.assertEqual(trial.version(), before)
