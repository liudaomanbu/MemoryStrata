"""Tests for logical device_id metadata, cross-device embodiments, and the dots-style multithread task board."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.journal import parse, stable
from memorystrata.recovery import Kit
from memorystrata.transport import RPC
from memorystrata.wire import Invalid, sha
from memorystrata.workspace import Workspace, _UNSELECTED, _select_thread_note, default_config
try:
    from test_access import record
    from test_journal import DAY, event
except ImportError:
    from tests.test_access import record
    from tests.test_journal import DAY, event


def make_task(uid: str, tid: str, phase: str = "active", *, previous=None, goal: str = "Synthetic task goal", **kw):
    extra = {} if previous else {"goal": goal}
    return event(uid, "task", task=tid, phase=phase, previous=previous, reason="synthetic transition", **extra, **kw)


def make_note(step: str, ptr: str = "tmp://run/check.log (summary: line 12 assertion mismatch)"):
    return {
        "goal": "complete the verification slice",
        "next": step,
        "ruled_out": "not a configuration syntax error",
        "constraints": "stay within scoped parser module",
        "pointers": ptr,
    }


class ThreadNoteSelectionTests(unittest.TestCase):
    def test_implicit_note_requires_same_scope_known_non_downgraded_source(self):
        # Pure metadata selection: no broker admission, real access or shared
        # thread state is exercised here. Both labels are ordinary synthetic.
        def select(prior, *, active_scope="unit", active_level="public",
                   level="public", note=_UNSELECTED, clear_focus=False):
            session = SimpleNamespace(active_scope=active_scope, active_level=active_level,
                                      active_note="in-memory label")
            return _select_thread_note(prior, session, "unit", level, note,
                                       clear_focus=clear_focus)

        public = {"scope": "unit", "level": "public", "note": "stored label"}
        private = {**public, "level": "private"}
        self.assertEqual(select(public), "stored label")
        self.assertEqual(select({}, active_level="public"), "in-memory label")
        self.assertEqual(select(private, active_level="private", level="private"),
                         "stored label")
        # Keep the existing safe upward inheritance.
        self.assertEqual(select(public, level="private"), "stored label")
        for prior, mem_level in ((private, "public"), (public, "private"),
                                 ({"scope": "unit", "level": "private"}, "public"),
                                 ({}, "private"), ({**public, "level": None}, "public"),
                                 (public, None)):
            with self.subTest(prior=prior, mem_level=mem_level):
                self.assertIsNone(select(prior, active_level=mem_level))
        self.assertIsNone(select(private, active_scope="other"))
        self.assertIsNone(select({"scope": "other", "note": "other label"},
                                 active_scope="other"))
        self.assertEqual(select(private, active_level="private", note="new label"),
                         "new label")
        self.assertIsNone(select(private, note=None))
        self.assertIsNone(select(public, clear_focus=True))


@unittest.skipUnless(which("git"), "requires Git")
class MultithreadDeviceAndBoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))

    def test_logical_device_id_vault_separation_and_restore_distinct_embodiment(self):
        w1 = Workspace.create(self.tmp / "desk-vault", default_config("unit"), device_id="node-workstation")
        self.assertEqual(w1.device_id, "node-workstation")
        # identity file keeps exact single-key {"vault": ...} contract for worktree_bind & semantic_sqlite.
        self.assertEqual(parse((w1.root / "identity").read_bytes()), {"vault": w1.identity})
        self.assertEqual(parse((w1.root / "node.json").read_bytes()), {"device_id": "node-workstation"})

        # Reject unsafe or secret-bearing device_id values.
        for bad in ("", "BAD UPPER", "../escape", "sk-syntheticSecretKey1234567890"):
            with self.subTest(bad=bad):
                with self.assertRaises(Invalid):
                    w1.set_device_id(bad)

        # Restoring a backup onto another machine keeps the same logical vault identity
        # while giving the restored machine its own independent physical node device_id.
        kit = Kit.create(self.tmp / "kit", w1)
        backup_dir = self.tmp / "backup"
        kit.backup(w1, backup_dir)
        restored_path = self.tmp / "laptop-vault"
        res = kit.restore(backup_dir, restored_path)
        self.assertEqual(res["status"], "verified_paused")
        w2 = Workspace(restored_path)
        self.assertEqual(w2.identity, w1.identity)
        self.assertNotEqual(w2.device_id, w1.device_id)
        self.assertTrue(w2.device_id.startswith("node-"))

    def test_legacy_device_id_readonly_until_explicit_owner_initialization(self):
        w = Workspace.create(self.tmp / "legacy-vault", default_config("unit"),
                             device_id="node-original")
        node = w.root / "node.json"
        node.unlink()  # Model an older synthetic workspace without this file.
        before = {p.relative_to(w.root): p.read_bytes()
                  for p in w.root.rglob("*") if p.is_file()}
        expected = "node-" + sha(w.identity.encode())[:16]
        # The constructor also runs in existing owner transactions that
        # already hold the lock. It must not call atomic or write node.json.
        with patch("memorystrata.workspace.atomic", side_effect=AssertionError("read-only")):
            first = Workspace(w.root)
            second = Workspace(w.root)
        self.assertEqual(first.device_id, expected)
        self.assertEqual(second.device_id, expected)
        self.assertFalse(node.exists())
        self.assertEqual({p.relative_to(w.root): p.read_bytes()
                          for p in w.root.rglob("*") if p.is_file()}, before)
        initialized = first.set_device_id(first.device_id)
        self.assertEqual(parse(node.read_bytes()), {"device_id": expected})
        self.assertEqual(initialized.device_id, expected)
        self.assertEqual(Workspace(w.root).device_id, expected)
        self.assertEqual(parse((w.root / "identity").read_bytes()), {"vault": w.identity})

    def test_invalid_node_identity_is_not_silently_replaced(self):
        w = Workspace.create(self.tmp / "vault", default_config("unit"))
        node = w.root / "node.json"
        original = parse(node.read_bytes())
        self.assertEqual(original, {"device_id": w.device_id})
        node.write_bytes(stable({"device_id": ""}))
        invalid = node.read_bytes()
        with self.assertRaises(Invalid):
            Workspace(w.root)
        with self.assertRaises(Invalid):
            w.set_device_id("node-new")
        self.assertEqual(node.read_bytes(), invalid)

    def test_board_explicit_note_and_same_level_inheritance(self):
        w = Workspace.create(self.tmp / "board-vault", default_config("unit"))
        c = Client(w, "unit", harness="codex")
        self.addCleanup(c.close)
        first = c.call({"action": "board", "day": DAY, "level": "private",
                        "note": "drafting"})
        self.assertEqual(first["status"], "ready")
        self.assertEqual(first["self"]["note"], "drafting")
        retained = c.call({"action": "board", "day": DAY, "level": "private"})
        self.assertEqual(retained["self"]["note"], "drafting")
        cleared = c.call({"action": "board", "day": DAY, "level": "private",
                          "clear_focus": True})
        self.assertEqual(cleared["status"], "ready")
        self.assertNotIn("note", cleared["self"])
        fresh = c.call({"action": "board", "day": DAY, "level": "private",
                        "note": "new label"})
        self.assertEqual(fresh["self"]["note"], "new label")

    def test_layer3_capture_stamps_device_id_and_harness_provenance(self):
        w = Workspace.create(self.tmp / "vault", default_config("unit"), device_id="node-desk-01")
        c_agy = Client(w, "unit", harness="antigravity")
        c_codex = Client(w, "unit", harness="codex")
        self.addCleanup(c_agy.close)
        self.addCleanup(c_codex.close)

        r1 = c_agy.call({"action": "capture", "id": "msg-agy-1", "text": "Synthetic note from Antigravity thread"})
        r2 = c_codex.call({"action": "capture", "id": "msg-codex-1", "text": "Synthetic note from Codex thread"})
        self.assertEqual(r1["status"], "received")
        self.assertEqual(r2["status"], "received")

        book = w.broker.stores["private"].read()
        raw1 = book.raw[r1["receipt"]]
        raw2 = book.raw[r2["receipt"]]
        self.assertEqual(raw1["device_id"], "node-desk-01")
        self.assertEqual(raw1["harness"], "antigravity")
        self.assertEqual(raw2["device_id"], "node-desk-01")
        self.assertEqual(raw2["harness"], "codex")

    def test_handoff_device_namespace_same_device_and_cross_device_embodiment(self):
        w = Workspace.create(self.tmp / "vault", default_config("unit"), device_id="node-office")
        w.owner("private", [make_task("t1", "auth-fix", "active")], expected=0)

        thread_a = Client(w, "unit", harness="codex")
        thread_b = Client(w, "unit", harness="antigravity")
        self.addCleanup(thread_a.close)
        self.addCleanup(thread_b.close)

        written = thread_a.call({
            "action": "handoff",
            "task": "auth-fix",
            "level": "private",
            "content": make_note("re-run timezone boundary case"),
        })
        self.assertEqual(written["status"], "ready")
        self.assertEqual(written["device_id"], "node-office")
        self.assertEqual(written["harness"], "codex")
        self.assertEqual(written["environment"], "local")
        self.assertTrue(written["same_device"])

        # Another concurrent thread on the same machine sees same_device=True.
        read_same = thread_b.call({"action": "handoff", "task": "auth-fix", "level": "private"})
        self.assertEqual(read_same, written)
        self.assertTrue(read_same["same_device"])

        # Simulate opening the synced workspace on a second device embodiment (node-home-laptop).
        w_home = w.set_device_id("node-home-laptop")
        avatar_home = Client(w_home, "unit", harness="claude-code")
        self.addCleanup(avatar_home.close)
        read_remote = avatar_home.call({"action": "handoff", "task": "auth-fix", "level": "private"})
        self.assertEqual(read_remote["status"], "ready")
        self.assertEqual(read_remote["device_id"], "node-office")
        self.assertEqual(read_remote["harness"], "codex")
        self.assertFalse(read_remote["same_device"])

        # Completing the task still leaves work/ completely empty (while runtime/ lives separately).
        w_home.owner(
            "private",
            [make_task("t2", "auth-fix", "completed", previous="t1", confirm=True)],
            expected=1,
        )
        self.assertEqual(list((w_home.root / "work").iterdir()), [])

    def test_dots_style_board_multithread_awareness_lifecycle_and_mcp_transport(self):
        w = Workspace.create(self.tmp / "vault", default_config("unit"), device_id="node-main")
        w.owner(
            "private",
            [
                make_task("e1", "task-active", "active", goal="Implement IPC framing"),
                make_task("e2", "task-paused", "paused", goal="Refactor legacy adapter"),
                make_task("e3", "task-idea", "exploring", goal="Evaluate local reranker"),
                make_task("e4", "task-plan", "planned", goal="Write migration guide"),
                make_task("e5", "task-done", "completed", goal="Initial bootstrap", confirm=True),
            ],
            expected=0,
        )

        # Thread 1 (Antigravity) starts and writes a checkpoint on task-active.
        c1 = Client(Workspace(w.root), "unit", harness="antigravity")
        # Thread 2 (Codex, simulating a separate process opening the same workspace) focuses on task-plan.
        c2 = Client(Workspace(w.root), "unit", harness="codex")

        c1.call({
            "action": "handoff",
            "task": "task-active",
            "level": "private",
            "content": make_note("verify EOF drain on Windows pipe"),
        })
        b2 = c2.call({
            "action": "board",
            "day": DAY,
            "task": "task-plan",
            "note": "drafting outline",
        })
        self.assertEqual(b2["status"], "ready")
        self.assertEqual(b2["self"]["device_id"], "node-main")
        self.assertEqual(b2["self"]["harness"], "codex")
        self.assertEqual(b2["self"]["task"], "task-plan")
        # Session auth nonces must never leak into thread descriptors.
        raw_board_bytes = stable(b2)
        self.assertNotIn(c1.session.nonce.encode(), raw_board_bytes)
        self.assertNotIn(c2.session.nonce.encode(), raw_board_bytes)

        # Both live threads appear on the board with accurate task focus and harness tags.
        self.assertEqual(len(b2["threads"]), 2)
        by_harness = {th["harness"]: th for th in b2["threads"]}
        self.assertEqual(by_harness["antigravity"]["task"], "task-active")
        self.assertFalse(by_harness["antigravity"]["is_self"])
        self.assertEqual(by_harness["codex"]["task"], "task-plan")
        self.assertTrue(by_harness["codex"]["is_self"])

        # All 4 non-terminal phases (active, planned, paused, exploring) appear on the board by default;
        # terminal 'completed' is omitted unless include_terminal=True.
        tasks_by_id = {row["task"]: row for row in b2["tasks"]}
        self.assertEqual(set(tasks_by_id), {"task-plan", "task-active", "task-paused", "task-idea"})
        # Focused task-plan is sorted to the top for c2.
        self.assertEqual(b2["tasks"][0]["task"], "task-plan")
        # task-active carries checkpoint device metadata (without dumping 5-field content) and c1's thread_id.
        active_card = tasks_by_id["task-active"]
        self.assertIsNotNone(active_card["checkpoint"])
        self.assertEqual(active_card["checkpoint"]["device_id"], "node-main")
        self.assertEqual(active_card["checkpoint"]["harness"], "antigravity")
        self.assertTrue(active_card["checkpoint"]["same_device"])
        self.assertNotIn("content", active_card["checkpoint"])
        self.assertEqual(active_card["active_threads"], [c1.session.thread_id])

        # With include_terminal=True, completed task-done is also visible.
        full_board = c2.call({"action": "board", "day": DAY, "include_terminal": True})
        self.assertIn("task-done", {row["task"] for row in full_board["tasks"]})

        # Layer-1 startup with ample budget surfaces checkpoint summary and peer_threads automatically!
        c3 = Client(Workspace(w.root), "unit", harness="claude-code")
        started = c3.call({"action": "start", "day": DAY, "lines": 40, "budget": 8192})
        self.assertEqual(started["status"], "selected")
        self.assertEqual(len(started.get("peer_threads", [])), 2)
        started_active = next(r for r in started["tasks"] if r["task"] == "task-active")
        self.assertEqual(started_active["checkpoint"]["harness"], "antigravity")
        c3.close()

        # Verify MCP tools/list & tools/call expose memory_board with proper boolean JSON schema types.
        rpc = RPC(c1)
        rpc.call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        rpc.call({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = rpc.call({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        board_schema = next(t["inputSchema"] for t in listed if t["name"] == "memory_board")
        self.assertEqual(board_schema["properties"]["clear_focus"]["type"], "boolean")
        self.assertEqual(board_schema["properties"]["include_terminal"]["type"], "boolean")
        mcp_call = rpc.call({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_board", "arguments": {"day": DAY, "clear_focus": True}},
        })
        self.assertFalse(mcp_call["result"]["isError"])
        parsed_mcp = json.loads(mcp_call["result"]["content"][0]["text"])
        self.assertIsNone(parsed_mcp["self"]["task"])

        # Closing c2 immediately removes its thread lease from c1's board.
        c2.close()
        after_close = c1.call({"action": "board", "day": DAY})
        self.assertEqual([th["thread_id"] for th in after_close["threads"]], [c1.session.thread_id])

        # Re-bind c1 on disk, then verify stale/crashed cross-process leases expire past expires_epoch.
        c1.call({"action": "board", "day": DAY, "task": "task-active"})
        observer = Client(Workspace(w.root), "unit", harness="orca")
        self.addCleanup(observer.close)
        with patch("memorystrata.workspace.time", return_value=9999999999):
            tasks_rt = observer.call({
                "action": "tasks",
                "day": DAY,
                "level": "private",
                "include_all": True,
                "include_runtime": True,
            })
            self.assertEqual(tasks_rt["status"], "ready")
            self.assertEqual(set(r["task"] for r in tasks_rt["items"]),
                             {"task-active", "task-plan", "task-paused", "task-idea", "task-done"})
            for row in tasks_rt["items"]:
                self.assertEqual(row["active_threads"], [])
        c1.close()

    def test_board_strictly_isolates_higher_confidentiality_tasks_and_threads(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {
            **cfg["profiles"]["local"],
            "clearance": "sensitive",
            "model_limit": "sensitive",
            "environment_limit": "sensitive",
            "automatic": "sensitive",
        }
        w = Workspace.create(self.tmp / "isolated-vault", cfg, device_id="node-sec")
        w.owner("private", [make_task("p1", "public-refactor", "active")], expected=0)
        w.owner("sensitive", [make_task("s1", "confidential-audit", "active", goal="Secret medical review")], expected=0)

        high_client = Client(w, "unit", "high", harness="antigravity")
        low_client = Client(w, "unit", "local", harness="codex")
        self.addCleanup(high_client.close)
        self.addCleanup(low_client.close)

        # High-clearance thread binds to the sensitive task.
        hb = high_client.call({"action": "board", "day": DAY, "level": "sensitive", "task": "confidential-audit"})
        self.assertEqual(hb["status"], "ready")
        self.assertEqual([t["task"] for t in hb["tasks"]], ["confidential-audit"])

        # Low-clearance thread viewing the board sees ONLY private tasks and private threads (zero leak of sensitive thread/task).
        lb = low_client.call({"action": "board", "day": DAY})
        self.assertEqual(lb["status"], "ready")
        self.assertEqual([t["task"] for t in lb["tasks"]], ["public-refactor"])
        self.assertEqual([th["thread_id"] for th in lb["threads"]], [low_client.session.thread_id])
        self.assertNotIn(b"confidential-audit", stable(lb))
        self.assertNotIn(b"Secret medical", stable(lb))
        self.assertEqual(low_client.session.taint, "private")

        # Explicitly asking for sensitive board from low-clearance thread returns permission_required without content leak.
        denied = low_client.call({"action": "board", "day": DAY, "level": "sensitive"})
        self.assertEqual(denied, {"status": "permission_required", "required_level": "sensitive"})

    def test_cli_init_device_id_and_harness_flags(self):
        vault = self.tmp / "cli-vault"
        repo_root = Path(__file__).resolve().parents[1]
        init_proc = subprocess.run(
            [sys.executable, "-m", "memorystrata", "project", "init",
             "--home", str(vault), "--scope", "demo", "--device-id", "node-cli-test"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        init_out = json.loads(init_proc.stdout)
        self.assertEqual(init_out["status"], "initialized")
        self.assertEqual(init_out["device_id"], "node-cli-test")

        send_proc = subprocess.run(
            [sys.executable, "-m", "memorystrata", "project", "send",
             "--home", str(vault), "--scope", "demo", "--harness", "codex"],
            cwd=repo_root,
            input=json.dumps({"action": "board", "day": DAY}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        board_out = json.loads(send_proc.stdout)
        self.assertEqual(board_out["status"], "ready")
        self.assertEqual(board_out["self"]["device_id"], "node-cli-test")
        self.assertEqual(board_out["self"]["harness"], "codex")

    def test_objective_device_profile_linkage_bitemporal_and_confidentiality(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {
            **cfg["profiles"]["local"],
            "clearance": "sensitive",
            "model_limit": "sensitive",
            "environment_limit": "sensitive",
            "automatic": "sensitive",
        }
        w = Workspace.create(self.tmp / "device-ledger-vault", cfg, device_id="node-laptop")
        # Populate ordinary facts + two objective Layer-2 device profiles (with bitemporal upgrade on laptop).
        events = (
            record("n1", "alpha note", "2032-01-01", anchor="alpha.note")
            + record("n2", "beta note", "2032-01-01", anchor="beta.note")
            + record("d-ws", "home workstation 64GB GPU", "2032-01-01", anchor="device.node-workstation")
            + record("d-lap-v1", "travel laptop 16GB no-dGPU", "2032-01-01", anchor="device.node-laptop")
            + record("d-lap-v2", "travel laptop upgraded 32GB no-dGPU", "2032-01-05", anchor="device.node-laptop")
        )
        w.owner("private", events, expected=0)
        # Also add a sensitive-tier server device profile and a sensitive sub-attribute on current laptop.
        w.owner(
            "sensitive",
            record("d-sec-srv", "intranet isolated build server", "2032-01-01", anchor="device.node-intranet")
            + record("d-lap-net", "corp-vpn-cert-slot-bound", "2032-01-01", anchor="device.node-laptop.network"),
            expected=0,
        )

        low = Client(w, "unit", "local", harness="codex")
        self.addCleanup(low.close)

        # 1. Under tight Layer-1 line budget (lines=2: 1 header + 1 item), current machine's
        #    device.node-laptop profile is automatically prioritized ahead of alpha.note / beta.note!
        s_tight = low.call({"action": "start", "day": "2032-01-06", "lines": 2, "budget": 4096})
        self.assertEqual(s_tight["status"], "selected")
        self.assertEqual([it["anchor"] for it in s_tight["items"]], ["device.node-laptop"])
        self.assertEqual(s_tight["items"][0]["value"], "travel laptop upgraded 32GB no-dGPU")
        self.assertEqual(s_tight.get("device_id"), "node-laptop")

        # 2. On the board: current device is pinned first, bitemporal history resolves accurately,
        #    peer device (node-workstation) is visible for global cross-avatar planning,
        #    while sensitive node-intranet is completely hidden and current device reports permission_required hint!
        b_hist = low.call({"action": "board", "day": "2032-01-03"})
        self.assertEqual(b_hist["self"]["device_profile"][0]["value"], "travel laptop 16GB no-dGPU")

        b_cur = low.call({"action": "board", "day": "2032-01-06"})
        self.assertEqual([d["anchor"] for d in b_cur["devices"]],
                         ["device.node-laptop", "device.node-workstation"])
        self.assertTrue(b_cur["devices"][0]["is_current_device"])
        self.assertEqual(b_cur["devices"][0]["value"], "travel laptop upgraded 32GB no-dGPU")
        self.assertFalse(b_cur["devices"][1]["is_current_device"])
        self.assertEqual(b_cur["devices"][1]["value"], "home workstation 64GB GPU")
        self.assertEqual(
            b_cur["self"]["device_profile_status"],
            {"status": "permission_required", "required_level": "sensitive"},
        )
        self.assertNotIn(b"node-intranet", stable(b_cur))
        self.assertNotIn(b"corp-vpn-cert", stable(b_cur))

        # 3. High-clearance session sees both private and sensitive device profiles seamlessly.
        high = Client(w, "unit", "high", harness="antigravity")
        self.addCleanup(high.close)
        b_high = high.call({"action": "board", "day": "2032-01-06"})
        self.assertEqual(
            [d["anchor"] for d in b_high["devices"]],
            ["device.node-laptop", "device.node-laptop.network", "device.node-intranet", "device.node-workstation"],
        )
        self.assertNotIn("device_profile_status", b_high["self"])

        # 4. Blueprint §9.5 non-lagging consistency:
        #    (a) unassessed capture targeting device.node-laptop -> status='pending', reason='pending', no stale value!
        cap_ev = event("raw-pending-lap", "capture", origin="local", edition="v1",
                       text="Switched travel laptop to Linux workstation image",
                       targets=["device.node-laptop"])
        w.owner("private", [cap_ev], expected=len(events))
        b_pending = low.call({"action": "board", "day": "2032-01-06"})
        lap_entry = next(d for d in b_pending["devices"] if d["anchor"] == "device.node-laptop")
        self.assertEqual(lap_entry["status"], "pending")
        self.assertEqual(lap_entry["reason"], "pending")
        self.assertNotIn("value", lap_entry)

        #    (b) assessed but unconfirmed candidate proposal -> status='pending', reason='verify_change', no stale value!
        assess_ev = event(
            "assess-pending-lap",
            "assess",
            receipt="raw-pending-lap",
            outcome="ok",
            claims=[{
                "id": "claim-lap-linux",
                "anchor": "device.node-laptop",
                "when": "2032-01-06",
                "fragment": "Linux workstation image",
                "grade": "reported",
                "value": "Linux workstation image",
            }],
        )
        w.owner("private", [assess_ev], expected=len(events) + 1)
        b_verify = low.call({"action": "board", "day": "2032-01-06"})
        lap_verify = next(d for d in b_verify["devices"] if d["anchor"] == "device.node-laptop")
        self.assertEqual(lap_verify["status"], "pending")
        self.assertEqual(lap_verify["reason"], "verify_change")
        self.assertNotIn("value", lap_verify)



@unittest.skipUnless(which("git"), "requires Git")
class ControlledBoardProjectionTests(unittest.TestCase):
    def test_unbound_runtime_metadata_does_not_deliver_or_change_focus(self):
        from test_security_local_bound import WorkspaceLocalBinding
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", WorkspaceLocalBinding().config(), device_id="node-fixture")
        c = Client(w, "unit")
        self.addCleanup(c.close)
        self.assertEqual(c.call({"action": "board", "day": DAY}), {"status": "denied"})
        self.assertIsNone(c.session.active_task)
        self.assertEqual(list((w.root/"runtime").iterdir()), [])
        self.assertEqual(w.broker.stores["private"].read().version, 0)


if __name__ == "__main__":
    unittest.main()
