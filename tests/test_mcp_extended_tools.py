"""Offline protocol tests; only temporary fictional workspaces, never a model."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import memorystrata
from memorystrata.client import Client
from memorystrata.context import mount_start
from memorystrata.transport import RPC, tools
from memorystrata.workspace import Workspace, default_config

DAY = "2032-01-01"
DENIED = {"status": "denied"}
PENDING = {"status": "pending"}
NAV = {"status": "navigation_only", "navigation_only": True, "phase": "active"}
M = ("mount_start", "mount_read", "mount_refresh", "mount_check")
INSTALL = str(Path(memorystrata.__file__).parents[1])


def cfg():
    c = default_config("unit")
    c["scopes"].update(reference="private", other="private")
    c["profiles"]["local"]["scopes"].append("reference")
    c["profiles"]["viewer"] = {**c["profiles"]["local"], "process": False}
    return c


def e(uid, op, scope="unit", **data):
    return dict(id=uid, op=op, scope=scope, at=DAY+"T00:00:00Z", data=data)


def fact(uid, value, scope="unit", checked=False):
    claim = dict(id=uid, when=DAY, anchor="channel", grade="direct", fragment=value, value=value)
    raw = e("raw-"+uid, "capture", scope, origin="verified", edition="v1", text=value,
            targets=["channel"], authority=checked, independent=True, source="pair")
    assessment = e("read-"+uid, "assess", scope, receipt=raw["id"], outcome="ok", claims=[claim])
    review = e("rv-"+uid, "review", scope, actor="owner", anchor="channel", when=DAY, choose=uid,
               reviewed=[uid], reason="checked synthetic original")
    return [raw, assessment] if checked else [raw, assessment, review]


def task(uid, scope="unit", requires=None):
    return e(uid, "task", scope, task=uid, phase="active", previous=None, reason="fixture",
             goal="fixture goal, never return in the phase projection", requirements=requires or {})


def inventory(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def rpc(method, **params):
    return {"jsonrpc": "2.0", "id": 3, "method": method, "params": params}


def callmsg(action, **args):
    return rpc("tools/call", name="memory_"+action, arguments=args)


def init(send):
    send(rpc("initialize", protocolVersion="2025-11-25"))
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})


def decode(reply):
    result = reply["result"]
    return json.loads(result["content"][0]["text"]), result["isError"]


@contextmanager
def wire(root, mcp, bound):
    prefix = "import sys;sys.path.insert(0,sys.argv.pop(1));"
    if bound:
        src = ("from memorystrata.workspace import Workspace;from memorystrata.client import Client;"
               "from memorystrata.transport import serve;"
               "c=Client(Workspace(sys.argv[1]),'unit',mount_scopes=('unit','reference'));"
               "serve(c,sys.stdin.buffer,sys.stdout.buffer,mcp=sys.argv[2]=='1')")
        args = [str(root), str(int(mcp))]
    else:
        src = "import runpy;runpy.run_module('memorystrata',run_name='__main__')"
        args = ["project", "mcp" if mcp else "serve", "--home", str(root), "--scope", "unit"]
    with subprocess.Popen([sys.executable, "-I", "-c", prefix+src, INSTALL, *args],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        def send(obj):
            child.stdin.write(json.dumps(obj).encode()+b"\n")
            child.stdin.flush()
            if not (mcp and "id" not in obj):
                return json.loads(child.stdout.readline())
        try:
            if mcp:
                init(send)
            yield send
        finally:
            child.stdin.close()
            if child.wait(timeout=15):
                raise AssertionError(child.stderr.read().decode(errors="replace"))


@unittest.skipUnless(which("git"), "requires Git")
class ExtendedProtocol(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.tmp/"vault", cfg())
        self.w.owner("private", [task("open"), task("neighbor", "reference")]+
                     fact("blue", "blue")+fact("amber", "amber", "reference"), expected=0)
        self.c = self.client()

    def client(self, members=("unit", "reference"), profile="local", workspace=None):
        c = Client(workspace or self.w, "unit", profile, mount_scopes=members)
        self.addCleanup(c.close)
        return c

    def test_owner_and_grants_unavailable_on_default_real_protocols(self):
        before = inventory(self.w.root)
        for mcp in (False, True):
            with wire(self.w.root, mcp, False) as send:
                unknown = ["synthesis", "synthesis_read", "prepare_transition", "mount_start"]
                if mcp:
                    names = {t["name"] for t in send(rpc("tools/list"))["result"]["tools"]}
                    self.assertTrue(names.isdisjoint("memory_"+k for k in unknown))
                    for k in unknown:
                        self.assertEqual(send(callmsg(k))["error"]["code"], -32602)
                    self.assertEqual(decode(send(callmsg("loop_phase", day=DAY, task="open"))), (NAV, False))
                else:
                    for k in unknown:
                        self.assertEqual(send(dict(action=k, day=DAY)), DENIED)
                    self.assertEqual(send(dict(action="loop_phase", day=DAY, task="open")), NAV)
        self.assertEqual(inventory(self.w.root), before)

    def test_two_stateful_pipes_read_then_check_on_bound_connection(self):
        before = inventory(self.w.root)
        for mcp in (False, True):
            with wire(self.w.root, mcp, True) as send:
                def go(k, **a):
                    if mcp:
                        obj, failed = decode(send(callmsg(k, day=DAY, **a)))
                        self.assertFalse(failed)
                        return obj
                    return send(dict(action=k, day=DAY, **a))
                token = go("mount_start")["snapshot"]
                self.assertEqual(go("mount_refresh", snapshot=token), {"status": "ready"})
                for i, expected in enumerate(("blue", "amber")):
                    r = go("mount_read", snapshot=token, member=i, anchor="channel")
                    self.assertEqual((r["status"], r["value"]), ("ready", expected))
                    self.assertEqual(go("mount_check", snapshot=token, pin=r["pin"]), {"status": "ready"})
        self.assertEqual(inventory(self.w.root), before)

    def test_schemas_deny_extra_authority_and_member_types(self):
        schema = {t["name"]: t["inputSchema"] for t in tools(self.c)}
        for k in (*M, "loop_phase"):
            self.assertFalse(schema["memory_"+k]["additionalProperties"])
        self.assertEqual(schema["memory_mount_read"]["properties"]["member"], {"type": "integer", "minimum": 0})
        r = RPC(self.c)
        init(r.call)
        token = self.c.call(dict(action="mount_start", day=DAY))["snapshot"]
        for f in ("scope", "scopes", "profile", "mount_scopes", "grant", "level"):
            self.assertEqual(decode(r.call(callmsg("mount_start", day=DAY, **{f: "other"}))), (DENIED, True))
        for i in (-1, 2, True, "1"):
            self.assertEqual(decode(r.call(callmsg("mount_read", day=DAY, snapshot=token, member=i,
                                                   anchor="channel"))), (DENIED, True))

    def test_binding_is_all_or_nothing_and_viewer_cannot_opt_in(self):
        for members, prof in (((), "local"), (("unit", "other"), "local"), (("unit", "unit"), "local"),
                              (("reference", "unit"), "local"), (("unit",), "viewer")):
            c = self.client(members, prof)
            self.assertTrue({k["name"] for k in tools(c)}.isdisjoint("memory_"+op for op in M))
            self.assertEqual(c.call(dict(action="mount_start", day=DAY)), DENIED)
            if prof == "viewer":
                self.assertEqual(c.call(dict(action="loop_phase", task="open", day=DAY)), DENIED)

    def test_mixed_workspace_never_exposes_extensions(self):
        c = cfg()
        c.update(admitted=True, levels=["private", "sensitive"])
        mixed = self.client(workspace=Workspace.create(self.tmp/"mixed", c))
        self.assertTrue({k["name"] for k in tools(mixed)}.isdisjoint("memory_"+op for op in (*M, "loop_phase")))
        self.assertEqual(mixed.call(dict(action="loop_phase", task="open", day=DAY)), DENIED)

    def test_missing_other_scope_and_waiting_are_same_non_fact(self):
        self.w.owner("private", [task("waiting", requires={"missing-key": None})], expected=8)
        before = inventory(self.w.root)
        r = RPC(self.c)
        init(r.call)
        for tid in ("missing", "waiting", "neighbor"):
            self.assertEqual(decode(r.call(callmsg("loop_phase", task=tid, day=DAY))), (PENDING, True))
        self.assertEqual(decode(r.call(callmsg("loop_phase", task="open", day=DAY))), (NAV, False))
        self.assertEqual(self.c.session.pins, {})
        self.assertEqual(inventory(self.w.root), before)

    def test_loop_and_read_withhold_disputed_dependencies(self):
        # Two competing high-authority synthetic statements, no completed review.
        records = fact("one", "one", checked=True) + fact("two", "two", checked=True)
        for entry in records:
            a = entry["data"]
            if entry["op"] == "capture":
                a["targets"] = ["unclear"]
            else:
                a["claims"][0]["anchor"] = "unclear"
        self.w.owner("private", [*records, task("blocked", requires={"unclear": None})], expected=8)
        r = RPC(self.c)
        init(r.call)
        self.assertEqual(decode(r.call(callmsg("loop_phase", day=DAY, task="blocked"))), (PENDING, True))
        t = self.c.call(dict(action="mount_start", day=DAY))["snapshot"]
        self.assertEqual(decode(r.call(callmsg("mount_read", day=DAY, member=0, snapshot=t, anchor="unclear"))),
                         ({"status": "disputed"}, True))

    def test_only_receipts_from_bound_connection_are_usable(self):
        a = self.c.call(dict(action="mount_start", day=DAY))["snapshot"]
        b = self.c.call(dict(action="mount_start", day=DAY))["snapshot"]
        pin = self.c.call(dict(action="mount_read", day=DAY, snapshot=a, member=1, anchor="channel"))["pin"]
        self.assertEqual(self.c.call(dict(action="mount_check", day=DAY, snapshot=b, pin=pin)), DENIED)
        self.assertEqual(self.c.call(dict(action="check", day=DAY, pin=pin)), DENIED)
        other = self.client()
        self.assertEqual(other.call(dict(action="mount_refresh", day=DAY, snapshot=a)), DENIED)
        native = mount_start(self.c, ("unit", "reference"), DAY)["snapshot"]
        self.assertEqual(self.c.call(dict(action="mount_refresh", day=DAY, snapshot=native)), DENIED)

    def test_revocation_or_taint_withholds_old_phase_and_pin(self):
        for revoked in (False, True):
            c = self.client()
            r = RPC(c)
            init(r.call)
            t = c.call(dict(action="mount_start", day=DAY))["snapshot"]
            if revoked:
                c.close()
            else:
                c.session.taint = "sensitive"
            self.assertEqual(decode(r.call(callmsg("mount_refresh", day=DAY, snapshot=t))), (DENIED, True))
            self.assertEqual(decode(r.call(callmsg("loop_phase", day=DAY, task="open"))), (DENIED, True))

    def test_partial_member_revoke_or_new_publication_stops_snapshot(self):
        c = self.c
        t = c.call(dict(action="mount_start", day=DAY))["snapshot"]
        self.w.owner("private", [task("next")], expected=8)
        self.assertEqual(c.call(dict(action="mount_read", day=DAY, snapshot=t, member=0, anchor="channel")), PENDING)
        c.gate.authorize(c.session, "reference", "private", allow=False)
        self.assertEqual(c.call(dict(action="mount_start", day=DAY)), DENIED)

    def test_failed_final_publication_check_emits_no_value_or_lifecycle_state(self):
        r = RPC(self.c)
        init(r.call)
        t = self.c.call(dict(action="mount_start", day=DAY))["snapshot"]
        with patch("memorystrata.client.still_published", return_value=False):
            self.assertEqual(decode(r.call(callmsg("loop_phase", task="open", day=DAY))), (PENDING, True))
            self.assertEqual(decode(r.call(callmsg("mount_read", day=DAY, snapshot=t, member=0, anchor="channel"))),
                             (PENDING, True))
