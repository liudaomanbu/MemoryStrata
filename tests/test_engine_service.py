"""Ordinary fictional engine contracts. No real transport or source proof."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import memorystrata.engine_service as engine_service

from memorystrata.client import Client
from memorystrata.engine_service import (EngineRuntime, _lock, _deadline, _program,
                                         binding_registered, register_binding, unregister_binding)
from memorystrata.local_engine import LocalEngineCore
from memorystrata.workspace import Workspace, default_config

DAY = "2020-01-10"


def _event(uid, op, **data):
    return {"id": uid, "op": op, "scope": "unit", "at": "2020-01-01T00:00:00Z", "data": data}


def owner_fact(workspace):
    text = "Fictional confirmed orange tiles."
    workspace.owner("private", [
        _event("raw-tiles", "capture", origin="synthetic-owner", edition="v1",
               text=text, targets=["tiles"], authority=False),
        _event("read-tiles", "assess", receipt="raw-tiles", outcome="ok",
               claims=[{"id": "tiles", "anchor": "tiles", "when": "2020-01-01",
                        "grade": "direct", "direction": "for", "kind": "state",
                        "fragment": text, "value": "orange tiles", "replaces": []}]),
        _event("review-tiles", "review", actor="owner", anchor="tiles", when="2020-01-01",
               choose="tiles", reviewed=["tiles"], reason="fictional example")],
        expected=0)


class EngineMetadataFormatTests(unittest.TestCase):
    """Ordinary synthetic file bytes; never start an engine or touch a real vault."""
    def test_unknown_registry_marker_or_plan_keeps_metadata_unchanged(self):
        from memorystrata.journal import stable
        from memorystrata.wire import Invalid
        original = engine_service._empty_registry()
        self.assertEqual(original["format"], "memorystrata.engine-bindings")
        original["bindings"]["sample"] = dict(host="codex", scope="unit", read_enabled=True,
                                              auto_capture=False, generation="a"*32)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"engine-bindings.json"
            for change in ({"format": "memorystrata.engine-bindings/2"},
                           {"format": "other"}, {"compact_pending": {"sample": "unknown"}},
                           {"digests": {"sample": {}}}, {"digests": {"sample": None}}):
                record = {**original, **change}
                engine_service.atomic(path, record)
                data = stable(record)
                with self.subTest(change=change), self.assertRaises(Invalid):
                    engine_service._registry(root)
                self.assertEqual(path.read_bytes(), data)
            # Null here is the documented exhausted marker set: never auto-reopen.
            engine_service.atomic(path, {**original, "compact_pending": {"sample": None}})
            self.assertIsNone(engine_service._registry(root)["compact_pending"]["sample"])

    def test_unknown_active_descriptor_is_not_interpreted_or_overwritten(self):
        from memorystrata.journal import stable
        from memorystrata.wire import Invalid
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"engine-active.json"
            current = dict(format="memorystrata.engine", vault="example", instance="fiction",
                           program_digest="a"*64, pairing="b"*64, phase="active")
            for fmt in ("memorystrata.engine/1", "unknown", current["format"]):
                record = {**current, "format": fmt}
                engine_service.atomic(path, record)
                data = stable(record)
                if fmt == current["format"]:
                    self.assertEqual(engine_service._active(root), current)
                else:
                    with self.subTest(fmt=fmt), self.assertRaises(Invalid):
                        engine_service._active(root)
                self.assertEqual(path.read_bytes(), data)


    def test_upgrade_request_refuses_unknown_file_and_updates_current_record(self):
        # Exercise the ordinary launcher's write branch once, with pure
        # return values for the controller/instance lock and wait. No actual
        # child, endpoint, or concurrent process is created.
        from contextlib import nullcontext
        from memorystrata.journal import stable
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root/"engine-upgrade.json"
            current = dict(format="memorystrata.engine", instance="fiction",
                           program_digest="a"*64)
            active = {**current, "vault": "example", "pairing": "b"*64, "phase": "active"}
            engine_service.atomic(root/"engine-active.json", active)

            def request():
                with (
                    patch.object(engine_service, "_private_home",
                                 return_value=(root, root, "example", None)),
                    patch.object(engine_service, "_program", return_value=(root, "c"*64)),
                    patch.object(engine_service, "_lock", return_value=nullcontext(False)),
                    patch.object(engine_service, "sleep",
                                 side_effect=engine_service.EngineUnavailable("timeout")) as wait,
                    patch.object(engine_service, "_launch") as launch,
                    patch.object(engine_service.local_ipc, "connect") as connect,
                ):
                    with self.assertRaises(engine_service.EngineUnavailable) as err:
                        engine_service.ensure_engine(root)
                    launch.assert_not_called()
                    connect.assert_not_called()
                    self.assertEqual(wait.call_count, int(err.exception.code == "timeout"))
                return err.exception.code

            server = object.__new__(engine_service.EngineServer)
            server.directory, server.digest = root, current["program_digest"]
            # Unknown/old formats, wrong types and extra fields are refused;
            # the server ignores rather than consuming invalid requests.
            for prior in ({**current, "format": "memorystrata.engine/1"},
                          {**current, "format": "unknown"},
                          {**current, "program_digest": 1},
                          {**current, "extra": "unexpected"}):
                with self.subTest(prior=prior):
                    engine_service.atomic(path, prior)
                    self.assertFalse(server._upgrade_requested(current["instance"]))
                    self.assertEqual(request(), "unavailable")
                    self.assertEqual(path.read_bytes(), stable(prior))

            # A valid but stale request may be replaced with the one for the
            # actual current instance; absent metadata may be created.
            engine_service.atomic(path, {**current, "instance": "previous"})
            self.assertFalse(server._upgrade_requested(current["instance"]))
            self.assertEqual(request(), "timeout")
            self.assertEqual(path.read_bytes(), stable(current))
            self.assertTrue(server._upgrade_requested(current["instance"]))
            path.unlink()  # simulate completion by the owning instance
            self.assertFalse(server._upgrade_requested(current["instance"]))
            self.assertEqual(request(), "timeout")
            self.assertEqual(path.read_bytes(), stable(current))


class NativeDigestTests(unittest.TestCase):
    """Ordinary synthetic vault; substitute the model response, not the ledger."""
    A = "自 2025-04-01 起，演示包离线时用青色标签，联网时除外，橙色仅为备选。"
    B = "演示包的标签规则是什么？"
    C = "自 2025-04-02 起，演示包离线时改用紫色标签，联网时除外。"
    KEY = "demo.label"

    def setUp(self):
        from memorystrata.worker import LocalModel, target
        self.home = Path(self.enterContext(TemporaryDirectory())) / "vault"
        cfg = default_config("unit")
        cfg["profiles"]["digest"] = {**cfg["profiles"]["local"], "model": "fixture",
            "process": True, "collect": False, "raw_access": False, "loopback_port": 17700}
        cfg["destinations"][target(17700)] = "private"
        Workspace.create(self.home, cfg)
        register_binding(self.home, binding_id="native-a", host="codex", scope="unit", auto_capture=True)
        self.calls, self.answers, self.barrier = [], {}, None
        def exchange(model, instruction, payload, shape, **opts):
            raw = payload["current"]
            self.calls.append(raw)
            if self.barrier:
                entering, release = self.barrier
                entering.set()
                if not release.wait(5):
                    raise AssertionError("synthetic processor timed out")
            if opts.get("max_tokens") == 48:
                return {"verdict": "non_decision" if raw == self.B else "unresolved"}
            if raw in self.answers:
                return self.answers[raw]
            if raw not in (self.A, self.C):
                return {"outcome": "ok", "claims": []}
            return {"outcome": "ok", "claims": [{"anchor": self.KEY, "kind": "state",
                "fragment": raw, "value": raw, "qualifiers": ["离线时", "联网时除外"],
                "effective_basis": "explicit_date", "when": raw[2:12]}]}
        self.real_exchange = LocalModel._exchange
        self.enterContext(patch.object(LocalModel, "_exchange", exchange))
        self.restart()

    def restart(self):
        if hasattr(self, "rt"):
            self.rt.close()
        self.rt = EngineRuntime(self.home, program_digest="0"*64)
        self.addCleanup(self.rt.close)

    def event(self, sid, text=None, turn="turn-1"):
        obj = {"hook_event_name": "SessionStart", "source": "startup"} if text is None else {
            "hook_event_name": "UserPromptSubmit", "prompt": text, "turn_id": turn}
        return self.rt.dispatch({"op": "session_start" if text is None else "capture", "day": "2025-04-03",
            "binding": "native-a", "event": {**obj, "session_id": sid}})

    def op(self, sid, op, **req):
        return self.rt.dispatch({"op": op, "binding": "native-a", "session": sid, "request": req})

    def read(self, key):
        return self.op("b", "read", anchor=key, day="2025-04-03")

    def finish(self):
        self.rt.tick()
        job = self.rt._digest_attempt
        self.assertIsNotNone(job)
        job[-2].join(5)
        self.assertFalse(job[-2].is_alive())
        self.rt.tick()

    def book(self):
        return self.rt.workspace.broker.stores["private"].read()

    def grant(self, n):
        return engine_service.configure_native_digest(self.home, "native-a", n)

    def test_ordinary_end_to_end(self):
        self.grant(4)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        self.restart()
        self.finish()
        book = self.book()
        rows = [r for r in book.claims.values() if r["receipt"] == rid]
        self.assertEqual([(r["anchor"], r["when"], r["value"]) for r in rows],
                         [(self.KEY, "2025-04-01", self.A)])
        self.assertEqual(self.calls, [self.A])
        cid = rows[0]["id"]
        from memorystrata.operator import operate
        params = {"anchor": self.KEY, "when": "2025-04-01"}
        ticket = operate(self.rt.workspace, "unit", {"action": "review", **params})["ticket"]
        self.assertEqual(operate(self.rt.workspace, "unit", {"action": "decide", **params, "ticket": ticket,
             "choose": cid, "reason": "independently checked fictional original"})["status"], "recorded")
        navigation = self.event("b")
        import json
        anchors = [row["anchor"] for line in navigation["text"].splitlines() if "{" in line
                   for row in [json.loads(line[line.index("{"):])] if "anchor" in row]
        self.assertEqual(len(anchors), 1)
        observed_key = anchors[0]
        # B was not handed A's answer or a pin. Discover the key in the
        # actual new-session navigation before doing the ordinary fresh read.
        self.event("b", self.B)
        self.assertEqual(self.read(observed_key)["status"], "pending")
        self.finish()
        current = self.read(observed_key)
        self.assertEqual((current["status"], current["value"]), ("ready", self.A))
        self.assertEqual(self.op("b","check", pin=current["pin"], day="2025-04-03")["status"], "ready")
        self.event("b", self.C, "turn-2")
        self.finish()
        self.assertEqual(self.read(observed_key)["reason"], "verify_change")
        self.assertNotEqual(self.op("b","check", pin=current["pin"], day="2025-04-03")["status"], "ready")
        self.assertEqual(len(self.book().raw), 3)
        r2 = self.event("b", self.B, "turn-3")["receipt"]
        self.assertEqual(self.book().raw[r2]["text"], self.B)
        self.assertEqual(len({r for r,raw in self.book().raw.items() if raw["text"] == self.B}), 2)
        self.assertEqual(len(self.book().raw), 4)

    def test_pending_processor_does_not_block_and_mute_discards_draft(self):
        from threading import Event
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.barrier = Event(), Event()
        entered, release = self.barrier
        self.rt.tick()
        thread = self.rt._digest_attempt[-2]
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.rt.dispatch({"op": "status"})["status"], "ready")
            self.assertEqual(self.op("a","read", anchor=self.KEY, day="2025-04-03")["status"], "pending")
            mute = {"op":"control", "action":"mute_capture", "scope":"unit"}
            self.assertEqual(self.rt.dispatch({**mute, "muted": True})["status"], "ready")
            self.assertEqual(self.event("a", self.B, "muted")["reason"], "capture_muted")
            self.rt.dispatch({**mute, "muted": False})
        finally:
            release.set()
            thread.join(5)
        self.rt.tick()
        self.assertEqual(self.book().queue[rid]["status"], "received")
        self.assertEqual(len(self.book().raw), 1)
        self.assertFalse(self.book().claims)
        self.rt.dispatch({"op":"control", "action":"hold_workspace"})
        self.assertEqual(self.event("a", self.B, "paused")["status"], "denied")
        self.assertNotEqual(self.op("a","read", anchor=self.KEY, day="2025-04-03")["status"], "ready")

    def test_completed_proposal_rebind_or_changed_neighbor_cannot_write(self):
        self.grant(2)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.rt.tick()
        self.rt._digest_attempt[-2].join(5)
        self.event("a", self.B, "next")
        self.rt.tick()  # dispatcher sees new same-session neighbor
        self.assertEqual(self.book().queue[rid]["status"], "received")
        self.assertFalse(self.book().claims)
        self.rt.tick()
        self.rt._digest_attempt[-2].join(5)
        unregister_binding(self.home, "native-a")
        register_binding(self.home, binding_id="native-a", host="codex", scope="unit", auto_capture=True)
        self.rt.tick()
        self.assertFalse(self.book().claims)
        self.restart()
        self.grant(1)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.book().queue[rid]["status"], "received")

    def test_processor_exception_retains_fixed_reason_and_paused_work_drops_result(self):
        from memorystrata.worker import LocalModel
        self.grant(2)
        self.event("a")
        rid = self.event("a", self.B)["receipt"]
        with patch.object(LocalModel, "_exchange", side_effect=OSError("private fixture diagnostic")):
            self.finish()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertNotIn("private fixture diagnostic", str(self.book().queue[rid]))
        next_rid = self.event("a", self.A, "turn-2")["receipt"]
        self.rt.tick()
        self.assertEqual(self.rt._digest_attempt[2], next_rid)
        self.rt._digest_attempt[-2].join(5)
        self.rt.dispatch({"op":"control", "action":"hold_workspace"})
        self.rt.tick()
        self.assertEqual(self.book().queue[next_rid]["status"], "received")

    def test_unpublished_pending_retains_exact_receipt_and_remaining_budget(self):
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.rt.tick()
        job = self.rt._digest_attempt
        job[-2].join(5)
        # Legal Broker response without an appended event, not a real outage.
        with patch.object(job[4].client.gate, "assess", return_value={"status": "pending"}):
            self.rt.tick()
        self.assertEqual(self.book().queue[rid]["status"], "received")
        self.assertIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 2)
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        self.finish()
        self.assertEqual(self.calls, [self.A, self.A])
        self.assertNotIn(rid, self.book().queue)
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)
        self.assertEqual(list(self.book().raw), [rid])
        self.assertEqual(sum(e["op"] == "assess" and e["data"]["receipt"] == rid
                             for e in self.book().events.values()), 1)
        self.restart()
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)

    def test_unconfirmed_head_yields_across_restart_and_retries_fresh(self):
        self.grant(3)
        self.event("a")
        receipts = {self.event("a", raw, turn)["receipt"]: raw
                    for raw, turn in ((self.A, "one"), (self.C, "two"))}
        # Do not assume random receipt identities or a particular first capture.
        self.rt.tick()
        first = self.rt._digest_attempt
        head = first[2]
        other, = receipts.keys() - {head}
        first[-2].join(5)
        self.assertFalse(first[-2].is_alive())
        with patch.object(first[4].client.gate, "assess", return_value={"status": "pending"}) as submit:
            self.rt.tick()
        self.assertEqual(submit.call_args.args[-1]["outcome"], "ok")
        self.restart()
        self.assertEqual(self.rt.dispatch({"op": "status"})["status"], "ready")
        plan = self.rt._state["digests"]["native-a"]
        self.assertEqual((set(plan["todo"]), plan["remaining"]), ({head, other}, 2))
        self.finish()
        self.assertEqual(self.calls, [receipts[head], receipts[other]])
        book = self.book()
        self.assertNotIn(other, book.queue)
        self.assertEqual(book.queue[head]["status"], "received")
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)

        # The original still fails to publish. Its fresh evaluation consumes
        # the last attempt, never reusing the proposal from before the restart.
        self.answers[receipts[head]] = {"outcome": "degraded", "claims": []}
        self.rt.tick()
        again = self.rt._digest_attempt
        self.assertEqual(again[2], head)
        again[-2].join(5)
        self.assertFalse(again[-2].is_alive())
        with patch.object(again[4].client.gate, "assess", return_value={"status": "pending"}) as submit:
            self.rt.tick()
        self.assertEqual(submit.call_args.args[-1]["outcome"], "degraded")
        self.restart()
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.calls, [receipts[head], receipts[other], receipts[head]])
        plan = self.rt._state["digests"]["native-a"]
        self.assertEqual((set(plan["todo"]), plan["remaining"]), ({head}, 0))
        self.assertEqual(self.book().queue[head]["status"], "received")

    def test_semantic_recall_between_digest_attempts_keeps_cursor_and_budget(self):
        from memorystrata.journal import stable
        from memorystrata.semantic_sqlite import LocalEncoder
        owner_fact(self.rt.workspace)
        self.event("a")
        encoded = []

        def encode(value):
            encoded.append(value)
            return [1.0, 0.0]

        encoder = LocalEncoder("synthetic-local", 2, "mean", encode)
        day = "2025-04-03"
        self.assertTrue(self.rt.configure_semantic("native-a", "a", encoder))
        self.assertTrue(self.rt.build_semantic("native-a", "a", day))
        self.assertEqual(self.op("a", "recall", day=day, mode="question", query="citrus")["items"][0]["match"], "semantic")
        self.grant(3)
        receipts = {self.event("a", raw, turn)["receipt"]: raw for raw, turn in
                    ((self.A, "one"), (self.C, "two"))}
        self.rt.tick()
        first = self.rt._digest_attempt
        head = first[2]
        other, = receipts.keys() - {head}
        first[-2].join(5)
        self.assertFalse(first[-2].is_alive())
        with patch.object(first[4].client.gate, "assess", return_value={"status": "pending"}):
            self.rt.tick()
        plan = self.rt._state["digests"]["native-a"]
        self.assertEqual((plan["cursor"], plan["remaining"], set(plan["todo"])), (head, 2, set(receipts)))
        before = stable(plan)
        count = len(encoded)
        model_count = len(self.calls)
        result = self.op("a", "recall", day=day, mode="question", query="orange")
        self.assertEqual((result["status"], result["items"]), ("selected", []))
        current = self.op("a", "read", day=day, anchor="tiles")
        self.assertEqual(current["status"], "pending")
        self.assertNotIn("value", current)  # current guard forbids an old lexical or semantic value
        self.assertEqual(len(encoded), count)  # new Git publication invalidated cache
        self.assertEqual(len(self.calls), model_count)
        self.assertEqual(stable(self.rt._state["digests"]["native-a"]), before)
        self.finish()
        self.assertEqual(self.calls, [receipts[head], receipts[other]])
        self.assertNotIn(other, self.book().queue)
        self.assertEqual(self.book().queue[head]["status"], "received")
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)

    def test_one_attempt_grants_keep_turn_across_two_unconfirmed_receipts(self):
        self.grant(1)
        self.event("a")
        receipts = {self.event("a", raw, turn)["receipt"] for raw, turn in
                    ((self.A, "one"), (self.B, "two"), (self.C, "three"))}
        seen = set()
        for index in range(3):
            if index:
                self.restart()
                self.grant(1)  # replacement budget, not a new queue
            self.rt.tick()
            job = self.rt._digest_attempt
            self.assertIsNotNone(job)
            rid = job[2]
            self.assertNotIn(rid, seen)
            seen.add(rid)
            job[-2].join(5)
            self.assertFalse(job[-2].is_alive())
            if index < 2:
                with patch.object(job[4].client.gate, "assess", return_value={"status": "pending"}):
                    self.rt.tick()
            else:
                self.rt.tick()
            self.rt.tick()
            self.assertIsNone(self.rt._digest_attempt)
            self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 0)
        self.assertEqual(seen, receipts)
        self.assertEqual(set(self.book().queue), receipts - {rid})
        self.assertEqual(set(self.rt._state["digests"]["native-a"]["todo"]), receipts - {rid})

    def test_unpublished_denied_waits_for_explicit_new_budget(self):
        self.grant(1)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.rt.tick()
        job = self.rt._digest_attempt
        job[-2].join(5)
        with patch.object(job[4].client.gate, "assess", return_value={"status": "denied"}):
            self.rt.tick()
        self.assertEqual(self.book().queue[rid]["status"], "received")
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.calls, [self.A])
        self.assertIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 0)
        self.grant(1)
        self.finish()
        self.assertEqual(self.calls, [self.A, self.A])
        self.assertNotIn(rid, self.book().queue)
        self.assertEqual(list(self.book().raw), [rid])
        self.assertEqual(sum(e["op"] == "assess" and e["data"]["receipt"] == rid
                             for e in self.book().events.values()), 1)

    def test_temporary_processor_failure_resumes_only_on_new_grant(self):
        from unittest.mock import Mock
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        conn = Mock()
        conn.request.side_effect = ConnectionRefusedError("synthetic temporary failure")
        self._http_attempt(conn)
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 2)
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        for _ in range(3):
            self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 2)
        self.assertEqual(self.op("a", "read", anchor=self.KEY, day="2025-04-03")["status"], "pending")
        self.grant(2)
        self.finish()
        self.assertEqual(self.calls, [self.A])
        self.assertNotIn(rid, self.book().queue)
        self.assertEqual(list(self.book().raw), [rid])
        assessments = [e["data"]["outcome"] for e in self.book().events.values()
                       if e["op"] == "assess" and e["data"]["receipt"] == rid]
        self.assertEqual(sorted(assessments), ["degraded", "ok"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)

    def test_recorded_failure_recovery_does_not_mistake_old_event_for_new_grant(self):
        from memorystrata.worker import LocalModel, _LocalServiceUnavailable
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        with patch.object(LocalModel, "_exchange", side_effect=_LocalServiceUnavailable("unavailable")):
            self.rt.tick()
            self.rt._digest_attempt[-2].join(5)
        # Ordinary durability boundary: allow the authoritative event but
        # omit its advisory registry update, with no physical fault injection.
        with patch.object(self.rt, "_save_digest", return_value=None):
            self.rt.tick()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.restart()
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        plan = self.rt._state["digests"]["native-a"]
        self.assertEqual(plan["todo"][rid][2], plan["epoch"])
        self.assertEqual(plan["remaining"], 2)
        self.assertEqual(self.calls, [])
        self.grant(2)
        self.rt.tick()
        job = self.rt._digest_attempt
        job[-2].join(5)
        with patch.object(job[4].client.gate, "assess", return_value={"status": "pending"}):
            self.rt.tick()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.restart()
        self.finish()
        self.assertEqual(self.calls, [self.A, self.A])
        self.assertNotIn(rid, self.book().queue)
        self.assertEqual(list(self.book().raw), [rid])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 0)
        self.assertEqual(sum(e["op"] == "assess" and e["data"]["receipt"] == rid
                             for e in self.book().events.values()), 2)

    def test_transient_recovery_cannot_revive_muted_rebound_or_held_intent(self):
        from memorystrata.worker import LocalModel, _LocalServiceUnavailable
        self.event("a")
        for i, invalidate in enumerate(("mute", "rebind", "hold")):
            self.grant(3)
            self.event("a")
            turn = "failing-" + str(i)
            rid = self.event("a", self.A, turn)["receipt"]
            with patch.object(LocalModel, "_exchange", side_effect=_LocalServiceUnavailable("synthetic failure")):
                self.finish()
            self.assertEqual(self.book().queue[rid]["status"], "degraded")
            self.assertIn(rid, self.rt._state["digests"]["native-a"]["todo"])
            if invalidate == "mute":
                mute = {"op":"control", "action":"mute_capture", "scope":"unit"}
                self.rt.dispatch({**mute,"muted":True})
                self.rt.dispatch({**mute,"muted":False})
            elif invalidate == "rebind":
                unregister_binding(self.home, "native-a")
                register_binding(self.home, binding_id="native-a", host="codex", scope="unit", auto_capture=True)
            else:
                self.rt.dispatch({"op":"control", "action":"hold_workspace"})
                self.assertFalse(self.rt._state["digests"]["native-a"]["todo"])
                break
            self.restart()
            self.grant(3)
            self.event("a")
            # No old registration is reconstructed by replay, even if the
            # original canonical receipt remains independently recoverable.
            self.event("a", self.A, turn)
            self.rt.tick()
            self.assertIsNone(self.rt._digest_attempt)
            self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
            self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertEqual(self.calls, [])

    def test_positive_authority_event_recovers_false_pending_ack(self):
        self.grant(2)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.rt.tick()
        job = self.rt._digest_attempt
        job[-2].join(5)
        assess = job[4].client.gate.assess
        def lost_reply(*args, **kwargs):
            self.assertEqual(assess(*args, **kwargs)["status"], "ok")
            return {"status": "pending"}
        with patch.object(job[4].client.gate, "assess", side_effect=lost_reply):
            self.rt.tick()
        self.assertNotIn(rid, self.book().queue)
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.restart()
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.calls, [self.A])

    def _http_response(self, data):
        from http.client import HTTPResponse
        from io import BytesIO
        from unittest.mock import Mock
        sock = Mock()
        sock.makefile.return_value = BytesIO(data)
        response = HTTPResponse(sock)
        response.begin()
        return response

    def _http_attempt(self, conn):
        from memorystrata.worker import LocalModel
        # Actual release check, HTTP exchange and parser. Only the connection
        # is synthetic; never open a socket, alter ACLs or send a model call.
        with patch.object(LocalModel, "_exchange", self.real_exchange), patch(
                "memorystrata.worker.HTTPConnection", return_value=conn):
            self.finish()
        self.assertEqual(conn.request.call_count, 1)

    def _valid_model_body(self):
        import json
        result = {"outcome": "ok", "claims": [{"anchor": self.KEY, "kind": "state",
                  "fragment": self.A, "value": self.A, "qualifiers": ["离线时", "联网时除外"],
                  "effective_basis": "explicit_date", "when": "2025-04-01"}]}
        return json.dumps({"model": "fixture", "choices": [{"finish_reason": "stop",
                   "message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)}}]},
                   ensure_ascii=False).encode("utf-8")

    def _http_retry_case(self, failed_response, turn, *, chunked=False):
        from unittest.mock import Mock
        self.grant(2)
        self.event("a")
        rid = self.event("a", self.A, turn)["receipt"]
        first = Mock()
        if isinstance(failed_response, BaseException):
            first.getresponse.side_effect = failed_response
        else:
            first.getresponse.return_value = failed_response
        self._http_attempt(first)
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertEqual(self.book().queue[rid]["reason"], "native_processor_unavailable")
        self.assertIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.A, turn)["receipt"], rid)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)
        self.grant(1)
        body = self._valid_model_body()
        healthy = Mock()
        if chunked:
            data = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                    + format(len(body), "x").encode() + b"\r\n" + body + b"\r\n0\r\n\r\n")
        else:
            data = (b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                    + b"\r\n\r\n" + body)
        healthy.getresponse.return_value = self._http_response(data)
        self._http_attempt(healthy)
        self.assertNotIn(rid, self.book().queue)
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 0)
        self.assertEqual([row["value"] for row in self.book().claims.values() if row["receipt"] == rid],
                         [self.A])
        self.assertEqual(sorted(e["data"]["outcome"] for e in self.book().events.values()
                                if e["op"] == "assess" and e["data"]["receipt"] == rid),
                         ["degraded", "ok"])

    def test_truncated_chunked_body_waits_for_new_grant(self):
        response = self._http_response(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n8\r\nshort")
        self._http_retry_case(response, "chunk", chunked=True)

    def test_truncated_content_length_cannot_settle_even_with_complete_json(self):
        body = self._valid_model_body()
        response = self._http_response(b"HTTP/1.1 200 OK\r\nContent-Length: "
                + str(len(body)+10).encode() + b"\r\n\r\n" + body)
        self._http_retry_case(response, "length")

    def test_transient_http_statuses_and_network_errors_wait_for_regrant(self):
        import errno
        cases = [(str(code), self._http_response(b"HTTP/1.1 " + str(code).encode()
                    + b" Temporary\r\nContent-Length: 0\r\n\r\n"))
                 for code in (408, 429, 503)]
        cases += [("timeout", TimeoutError("fixture wait")),
                  ("network-unreachable", OSError(errno.ENETUNREACH, "fixture network"))]
        for name, failure in cases:
            with self.subTest(name=name):
                self._http_retry_case(failure, name)

    def test_http_rejection_and_complete_invalid_response_do_not_regrant(self):
        import errno
        from http.client import BadStatusLine
        from unittest.mock import Mock
        from memorystrata.worker import MAX_BODY
        cases = [
            ("403", self._http_response(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")),
            ("json", self._http_response(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\noops")),
            ("oversize", self._http_response(b"HTTP/1.1 200 OK\r\nContent-Length: "
                    + str(MAX_BODY+1).encode() + b"\r\n\r\n")),
            ("status", BadStatusLine("fixture not an HTTP response")),
            ("io", OSError(errno.EIO, "fixture unrelated I/O")),
        ]
        for name, failure in cases:
            with self.subTest(name=name):
                self.grant(2)
                self.event("a")
                rid = self.event("a", self.A, "invalid-"+name)["receipt"]
                conn = Mock()
                if isinstance(failure, BaseException):
                    conn.getresponse.side_effect = failure
                else:
                    conn.getresponse.return_value = failure
                self._http_attempt(conn)
                self.assertEqual(self.book().queue[rid]["status"], "degraded")
                self.assertNotEqual(self.book().queue[rid]["reason"], "native_processor_unavailable")
                self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
                self.assertFalse(any(row["receipt"] == rid for row in self.book().claims.values()))
                self.restart()
                self.grant(1)
                self.rt.tick()
                self.assertIsNone(self.rt._digest_attempt)
                self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)
        self.assertEqual(self.calls, [])

    def test_permission_error_is_not_a_retryable_transport_failure(self):
        import errno
        from unittest.mock import Mock
        self.grant(2)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        conn = Mock()
        conn.request.side_effect = PermissionError(errno.EACCES, "synthetic refusal")
        self._http_attempt(conn)
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.assertNotIn("synthetic refusal", str(self.book().queue[rid]))
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        self.grant(1)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 1)
        self.assertEqual(self.calls, [])

    def test_invalid_exchange_is_not_a_retryable_service_failure(self):
        from memorystrata.worker import LocalModel
        from memorystrata.wire import Invalid
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        with patch.object(LocalModel, "_exchange", side_effect=Invalid("synthetic invalid response")):
            self.finish()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.grant(2)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(self.calls, [])

    def test_recorded_degradation_does_not_consume_another_attempt(self):
        self.grant(3)
        self.event("a")
        rid = self.event("a", self.B)["receipt"]
        self.answers[self.B] = {"outcome": "degraded", "claims": []}
        self.finish()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn(rid, self.rt._state["digests"]["native-a"]["todo"])
        self.restart()
        self.event("a")
        self.assertEqual(self.event("a", self.B)["receipt"], rid)
        self.grant(2)
        self.rt.tick()
        self.assertIsNone(self.rt._digest_attempt)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.rt._state["digests"]["native-a"]["remaining"], 2)

    def test_budget_spent_before_processing_not_reissued_on_restart(self):
        self.grant(1)
        self.event("a")
        rid = self.event("a", self.A)["receipt"]
        self.rt.tick()
        self.rt._digest_attempt[-2].join(5)
        self.restart()  # result was not yet published
        self.event("a")
        self.assertEqual(self.event("a", self.A)["receipt"], rid)
        self.rt.tick()
        self.assertEqual(self.calls, [self.A])
        self.assertEqual(self.book().queue[rid]["status"], "received")
        self.grant(1)  # explicit new budget, same published original
        self.finish()
        self.assertEqual(self.calls, [self.A,self.A])
        self.assertEqual(list(self.book().raw), [rid])

    def test_failed_empty_or_uninvoked_proposals_remain_pending(self):
        self.grant(3)
        self.event("a")
        for i, original in enumerate((self.B, "普通合成输入", "`"*3+"\nexample\n"+"`"*3)):
            self.answers[original] = {"outcome":"degraded", "claims": []} if i == 0 else {"malformed": True}
            rid = self.event("a", original, "failed-"+str(i))["receipt"]
            self.finish()
            self.assertEqual(self.book().queue[rid]["status"], "degraded")
            self.assertEqual(self.op("a","read", anchor=self.KEY, day="2025-04-03")["status"], "pending")
        self.assertEqual(self.calls, [self.B, "普通合成输入"])

    def test_no_budget_no_model_and_mixed_empty_not_settled(self):
        self.event("a")
        self.event("a", self.B)
        self.rt.tick()
        self.assertEqual(self.calls, [])
        self.grant(1)
        mixed = self.B + self.C
        rid = self.event("a", mixed, "turn-2")["receipt"]
        self.finish()
        self.assertEqual(self.book().queue[rid]["status"], "degraded")
        self.restart()
        self.rt.tick()
        self.assertEqual(self.calls, [mixed, mixed])
        self.assertIn(rid, self.book().queue)

class EngineServiceTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.workspace = Workspace.create(folder/"vault", default_config("unit"))

    def _runtime(self):
        _, digest = _program()
        engine = EngineRuntime(self.workspace.root, program_digest=digest)
        self.addCleanup(engine.close)
        return engine

    def test_ordinary_registration_and_status(self):
        home = self.workspace.root
        self.assertEqual(register_binding(home, binding_id="Example.Binding:1", host="codex", scope="unit"),
                         {"status": "ready"})
        self.assertEqual(register_binding(home, binding_id="Example.Binding:1", host="codex", scope="unit"),
                         {"status": "ready"})
        self.assertTrue(binding_registered(home, "Example.Binding:1", host="codex", scope="unit"))
        engine = self._runtime()
        report = engine.dispatch({"op": "status"})
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["vault_scope"], "private")
        self.assertEqual(report["active_sessions"], 0)
        self.assertEqual(report["queue_depth"], 0)
        self.assertEqual(report["program_digest"], _program()[1])
        self.assertIsInstance(report["published_commit_oid"], str)
        self.assertIs(report["native_route_ready"], True)
        self.assertNotIn("pairing", report)
        self.assertEqual(unregister_binding(home, "Example.Binding:1"), {"status": "ready"})
        self.assertFalse(binding_registered(home, "Example.Binding:1"))

    def test_binding_lookup_distinguishes_absence_from_busy(self):
        # Real ordinary registration and normal successful table reads.
        # Substitute only the lock result, never contend a real process lock.
        home = self.workspace.root
        register_binding(home, binding_id="ordinary", host="codex", scope="unit")
        self.assertTrue(binding_registered(home, "ordinary", host="codex", scope="unit"))
        self.assertFalse(binding_registered(home, "not-listed", host="codex", scope="unit"))
        self.assertFalse(binding_registered(home, "ordinary", host="claude-code", scope="unit"))
        self.assertFalse(binding_registered(home, "ordinary", host="codex", scope="other"))
        for code in ("timeout", "busy"):
            with (
                self.subTest(code=code),
                patch.object(engine_service, "_deadline", wraps=_deadline) as deadline,
                patch.object(engine_service, "_lock",
                             side_effect=engine_service.EngineUnavailable(code)) as lock,
                patch.object(engine_service, "_registry") as read_registry,
            ):
                with self.assertRaises(engine_service.EngineUnavailable) as raised:
                    binding_registered(home, "ordinary", host="codex", scope="unit")
                self.assertEqual(raised.exception.code, code)
                deadline.assert_called_once_with(10)
                lock.assert_called_once()
                read_registry.assert_not_called()
        # A transient inability to read did not remove the registration.
        self.assertTrue(binding_registered(home, "ordinary", host="codex", scope="unit"))

    def test_binding_lookup_unreadable_is_fixed_unavailable(self):
        from memorystrata.wire import Invalid
        home = self.workspace.root
        register_binding(home, binding_id="ordinary", host="codex", scope="unit")
        # Ordinary in-memory failure observations; do not alter registry
        # bytes, filesystem permissions or a real OS lock.
        for error in (Invalid("fictional diagnostic"), OSError("fictional diagnostic"),
                      KeyError("fictional diagnostic"), TypeError("fictional diagnostic")):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(engine_service, "_registry", side_effect=error) as read_registry,
            ):
                with self.assertRaises(engine_service.EngineUnavailable) as raised:
                    binding_registered(home, "ordinary", host="codex", scope="unit")
                self.assertEqual(raised.exception.code, "unavailable")
                self.assertEqual(str(raised.exception), "unavailable")
                self.assertTrue(raised.exception.__suppress_context__)
                read_registry.assert_called_once()
        self.assertTrue(binding_registered(home, "ordinary", host="codex", scope="unit"))

    def test_owned_ordinary_navigation_read_and_current_check(self):
        # Actual trusted in-process owner chooses the fictional registration;
        # this is NOT a native event receiver or self-signed EventProof.
        owner_fact(self.workspace)
        register_binding(self.workspace.root, binding_id="ordinary", host="codex", scope="unit")
        engine = self._runtime()
        with _lock(engine.runtime/"engine-registry.lock", _deadline(5)):
            engine._refresh()
            own = engine._open("ordinary", engine._state["bindings"]["ordinary"], "fictional-conversation")
        from memorystrata.layer1_cache import Budget
        budget = Budget(max_lines=115, max_bytes=7800)
        self.assertEqual(own.client.session.taint, "private")
        first = engine.core.navigation(own.token, DAY, budget=budget)
        second = engine.core.navigation(own.token, DAY, budget=budget)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "selected")
        self.assertTrue(first["navigation_only"])
        self.assertIn("orange tiles", first["text"])
        self.assertNotIn("pin", first)
        base = {"binding": "ordinary", "session": "fictional-conversation"}
        read = engine.dispatch({**base, "op": "read", "request": {"anchor": "tiles", "day": DAY}})
        self.assertEqual((read["status"], read["value"]), ("ready", "orange tiles"))
        self.assertEqual(engine.dispatch({**base, "op": "check",
                                          "request": {"pin": read["pin"], "day": DAY}})["status"], "ready")

    def test_owned_semantic_recall_is_host_opt_in_without_session_creation(self):
        from memorystrata.semantic_sqlite import LocalEncoder
        owner_fact(self.workspace)
        register_binding(self.workspace.root, binding_id="ordinary", host="codex", scope="unit")
        engine = self._runtime()
        with _lock(engine.runtime/"engine-registry.lock", _deadline(5)):
            engine._refresh()
            rec = engine._state["bindings"]["ordinary"]
            owned = engine._open("ordinary", rec, "fictional-conversation")
            engine._open("ordinary", rec, "fictional-peer")
        base = {"binding": "ordinary", "session": "fictional-conversation"}
        request = {**base, "op": "recall", "request": {"day": DAY, "mode": "question", "query": "citrus"}}
        calls = []

        def encode(value):
            calls.append(value)
            return [1.0, 0.0]

        encoder = LocalEncoder("synthetic-local", 2, "mean", encode)
        self.assertEqual(engine.dispatch(request)["items"], [])
        self.assertFalse(engine.configure_semantic("ordinary", "absent", encoder))
        self.assertFalse(engine.build_semantic("ordinary", "absent", DAY))
        self.assertEqual(engine.dispatch({**request, "session": "absent"}), {"status": "session_refresh_required"})
        self.assertEqual(engine.dispatch({**request, "request": {**request["request"], "encoder": "synthetic-local"}}),
                         {"status": "denied"})
        self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 2)
        self.assertFalse(calls)
        self.assertTrue(engine.configure_semantic("ordinary", "fictional-conversation", encoder))
        self.assertEqual(engine.dispatch(request)["items"], [])
        self.assertTrue(engine.build_semantic("ordinary", "fictional-conversation", DAY))
        self.assertEqual(engine.dispatch(request)["items"][0]["match"], "semantic")
        read = engine.dispatch({**base, "op": "read", "request": {"anchor": "tiles", "day": DAY}})
        self.assertEqual(read["value"], "orange tiles")
        self.assertEqual(engine.dispatch({**base, "op": "check", "request": {"pin": read["pin"], "day": DAY}}),
                         {"status": "ready"})
        count = len(calls)
        self.assertEqual(engine.dispatch({**request, "session": "fictional-peer"})["items"], [])
        # Ordinary in-process retirement, not a stale native credential probe.
        engine.core.release(owned.token)
        self.assertFalse(engine.configure_semantic("ordinary", "fictional-conversation", encoder))
        self.assertEqual(engine.dispatch(request), {"status": "session_refresh_required"})
        self.assertEqual(engine.dispatch({**request, "session": "fictional-peer"})["items"], [])
        self.assertEqual(len(calls), count)

    def test_automatic_draft_mute_preserves_manual_and_received(self):
        client = Client(self.workspace, "unit")
        core = LocalEngineCore(self.workspace)
        self.addCleanup(core.close)
        token = core.bind(client)
        received, _ = core.submit_capture(token, "first", "Fictional already accepted", automatic=True)
        self.assertEqual(core.tick()["outcome"], "received")
        receipt = core.result(token, received)
        self.assertEqual(receipt["status"], "received")
        self.assertTrue(receipt["receipt"].startswith("r-"))
        draft, queued = core.submit_capture(token, "draft", "Fictional unsubmitted draft", automatic=True)
        manual, manual_state = core.submit_capture(token, "manual", "Fictional manual choice")
        self.assertEqual(queued, manual_state)
        self.assertEqual(queued["status"], "queued")
        core.mute_capture(token, True)
        self.assertEqual(core.result(token, draft), {"status": "discarded", "reason": "capture_muted"})
        self.assertEqual(core.result(token, received), receipt)
        self.assertEqual(core.result(token, manual)["status"], "queued")
        self.assertEqual(core.tick()["outcome"], "received")
        self.assertEqual(core.result(token, manual)["status"], "received")
        core.mute_capture(token, False)
        self.assertEqual(core.tick(), {"status": "idle"})
        book = self.workspace.broker.stores["private"].read()
        self.assertEqual({item["text"] for item in book.raw.values()},
                         {"Fictional already accepted", "Fictional manual choice"})

    def test_registered_codex_ordinary_route(self):
        # Fictional owner-selected route and normal host-shaped inputs only.
        # No external host, transport, asserted real provenance or old proof.
        owner_fact(self.workspace)
        register_binding(self.workspace.root, binding_id="demo-codex", host="codex",
                         scope="unit", auto_capture=True)
        engine = self._runtime()
        first = {"op": "session_start", "binding": "demo-codex", "day": DAY,
                 "event": {"hook_event_name": "SessionStart", "source": "startup",
                           "session_id": "fictional-codex"}}
        summary = engine.dispatch(first)
        self.assertEqual(summary["status"], "selected")
        self.assertTrue(summary["navigation_only"])
        self.assertIn("orange tiles", summary["text"])
        self.assertEqual(summary["persona"], {"status": "unmounted", "mounted": False, "mode": "off"})
        for turn in ("fictional-turn-a", "fictional-turn-b"):
            reply = engine.dispatch({"op": "capture", "binding": "demo-codex", "day": DAY,
                    "event": {"hook_event_name": "UserPromptSubmit", "session_id": "fictional-codex",
                              "turn_id": turn, "prompt": "Fictional repeated normal input"}})
            self.assertEqual(reply["status"], "received")
            self.assertTrue(reply["receipt"].startswith("r-"))
        book = self.workspace.broker.stores["private"].read()
        self.assertEqual(sum(item["text"] == "Fictional repeated normal input"
                             for item in book.raw.values()), 2)

    def test_ordinary_resume_and_fork_retain_existing_startup_contract(self):
        # The new source-continuity guard is confined to controlled mode.
        register_binding(self.workspace.root, binding_id="demo-codex", host="codex",
                         scope="unit", read_enabled=False, auto_capture=True)
        engine = self._runtime()
        for source in ("resume", "fork"):
            with self.subTest(source=source):
                native = "fictional-" + source
                self.assertEqual(engine.dispatch({"op": "session_start", "binding": "demo-codex", "day": DAY,
                    "event": {"hook_event_name": "SessionStart", "source": source, "session_id": native}}),
                    {"status": "ready"})
                self.assertEqual(engine.dispatch({"op": "capture", "binding": "demo-codex", "day": DAY,
                    "event": {"hook_event_name": "UserPromptSubmit", "session_id": native,
                              "turn_id": "turn-"+source, "prompt": "Fictional ordinary input."}})["status"], "received")
        self.assertEqual(len(self.workspace.broker.stores["private"].read().raw), 2)

    def test_registered_startup_resolves_only_current_ordinary_persona_metadata(self):
        from memorystrata import persona

        # A newly created fictional private cabin and an explicitly selected
        # ordinary scope. Exercise the real merged resolver with real normal
        # writes, without protected content, old permissions or transport.
        home = self.workspace.root
        owner_fact(self.workspace)
        persona.create_cabin(home, "fictional-cabin", lineage="fictional-lineage", level="private",
                             owner_wishes="Fictional owner wishes for a quiet chat.", at="2020-01-01")
        persona.configure_policy(home, mode="scoped", bind_scopes={"unit": "fictional-cabin"})
        register_binding(home, binding_id="demo-codex", host="codex", scope="unit")
        engine = self._runtime()
        request = {"op": "session_start", "binding": "demo-codex", "day": DAY,
                   "event": {"hook_event_name": "SessionStart", "source": "startup",
                             "session_id": "fictional-persona-session"}}
        result = engine.dispatch(request)
        self.assertEqual(result["status"], "selected")
        self.assertIn("orange tiles", result["text"])
        self.assertEqual(result["persona"], {"status": "ready", "mounted": True, "mode": "scoped"})
        persona.configure_policy(home, mode="off")
        refreshed = engine.dispatch(request)
        self.assertEqual(refreshed["status"], "selected")
        self.assertEqual(refreshed["persona"], {"status": "unmounted", "mounted": False, "mode": "off"})

    def test_registered_claude_current_ordinary_input(self):
        register_binding(self.workspace.root, binding_id="demo-claude", host="claude-code",
                         scope="unit", auto_capture=True)
        engine = self._runtime()
        startup = engine.dispatch({"op": "session_start", "binding": "demo-claude", "day": DAY,
                  "event": {"hook_event_name": "SessionStart", "source": "startup",
                            "session_id": "fictional-claude"}})
        self.assertEqual(startup["status"], "selected")
        reply = engine.dispatch({"op": "capture", "binding": "demo-claude", "day": DAY,
                 "event": {"hook_event_name": "UserPromptSubmit", "session_id": "fictional-claude",
                           "prompt_id": "12345678-1234-4321-8765-123456789abc",
                           "prompt": "Fictional Claude route original"}})
        self.assertEqual(reply["status"], "received")
        self.assertTrue(reply["receipt"].startswith("r-"))
        self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 1)

    def test_registered_agy_native_without_turn(self):
        register_binding(self.workspace.root, binding_id="demo-agy", host="agy", scope="unit",
                         auto_capture=True)
        engine = self._runtime()
        out = engine.dispatch({"op": "capture", "binding": "demo-agy", "day": DAY,
                "event": {"conversationId": "fictional-agy", "hookEventName": "PreInvocation",
                          "invocationNum": 0, "lastUserInput": "Fictional AGY normal input"}})
        self.assertEqual(out, {"status": "manual_required", "reason": "missing_native_turn_id"})
        self.assertEqual(engine.dispatch({"op": "status"})["queue_depth"], 0)

    def test_normal_compaction_retires_and_reminds(self):
        # Only the ordinary lifecycle transition and fixed summary; no old
        # pin, permission, forged source, or attempted reauthorization.
        register_binding(self.workspace.root, binding_id="demo-codex", host="codex", scope="unit")
        engine = self._runtime()
        head = {"hook_event_name": "SessionStart", "session_id": "fictional-codex"}
        route = {"binding": "demo-codex", "day": DAY}
        self.assertEqual(engine.dispatch({**route, "op": "session_start",
                         "event": {**head, "source": "startup"}})["status"], "selected")
        self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 1)
        reply = engine.dispatch({**route, "op": "compact_start", "event": {**head, "source": "compact"}})
        self.assertEqual(reply["status"], "selected")
        self.assertTrue(reply["navigation_only"])
        self.assertIn("independently", reply["text"])
        self.assertNotIn("persona", reply)
        self.assertNotIn("pin", reply)
        self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 0)

    def test_clean_natural_ttl_retires_then_current_read_renews(self):
        # Synthetic steady clock, one ordinary authorized fictional scope.
        # No old pin, old write, revocation probe or external transport.
        from memorystrata import local_engine
        owner_fact(self.workspace)
        register_binding(self.workspace.root, binding_id="demo-codex", host="codex", scope="unit")
        clock = [1000.0]
        with patch.object(local_engine, "monotonic", side_effect=lambda: clock[0]):
            engine = self._runtime()
            pair = ("demo-codex", "fictional-native")
            startup = {"op": "session_start", "binding": pair[0], "day": DAY,
                       "event": {"hook_event_name": "SessionStart", "source": "startup",
                                 "session_id": pair[1]}}
            read = {"op": "read", "binding": pair[0], "session": pair[1],
                    "request": {"anchor": "tiles", "day": DAY}}
            self.assertEqual(engine.dispatch(startup)["status"], "selected")
            original = engine._sessions[pair]
            self.assertEqual(engine.dispatch(read)["value"], "orange tiles")
            clock[0] += 301
            # Background pump only records clean actual expiry; it does not
            # issue a new Client. Observe retirement without using old state.
            self.assertEqual(engine.tick()["status"], "idle")
            self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 0)
            self.assertNotIn(pair, engine._sessions)
            self.assertEqual(engine._retired[pair].natural.kind, "natural_ttl_clean_retired")
            self.assertNotIn(original.client.session.nonce, engine.workspace.broker.sessions)
            out = engine.dispatch(read)
            self.assertEqual((out["status"], out["value"]), ("ready", "orange tiles"))
            new = engine._sessions[pair]
            self.assertIsNot(new.client, original.client)
            self.assertIsNot(new.token, original.token)
            self.assertEqual(new.client.session.taint, "private")
            self.assertEqual(engine.dispatch({"op": "status"})["active_sessions"], 1)
            self.assertNotIn(pair, engine._retired)

    def test_normal_board_and_navigation_renew_after_actual_ttl(self):
        # Two further positive current readonly entry points, no adverse
        # authorization or previous credential operation.
        from memorystrata import local_engine
        owner_fact(self.workspace)
        register_binding(self.workspace.root, binding_id="demo-codex", host="codex", scope="unit")
        clock = [1000.0]
        with patch.object(local_engine, "monotonic", side_effect=lambda: clock[0]):
            engine = self._runtime()
            pair = ("demo-codex", "fictional-native")
            startup = {"op": "session_start", "binding": pair[0], "day": DAY,
                       "event": {"hook_event_name": "SessionStart", "source": "startup",
                                 "session_id": pair[1]}}
            self.assertEqual(engine.dispatch(startup)["status"], "selected")
            first = engine._sessions[pair].client
            clock[0] += 301
            board = engine.dispatch({"op": "board", "binding": pair[0], "session": pair[1],
                                     "request": {"day": DAY}})
            self.assertEqual(board["status"], "ready")
            second = engine._sessions[pair].client
            self.assertIsNot(first, second)
            self.assertEqual(second.session.taint, "private")
            clock[0] += 301
            projected = engine.dispatch(startup)
            self.assertEqual(projected["status"], "selected")
            self.assertIn("orange tiles", projected["text"])
            self.assertIsNot(second, engine._sessions[pair].client)
            self.assertEqual(engine._sessions[pair].client.session.taint, "private")

    def test_startup_waits_for_instance_lock_before_transport(self):
        # Ordinary controller timeout only; no native endpoint, physical
        # contention, alternate authority, or prior credential is simulated.
        server = engine_service.EngineServer(self.workspace.root)
        with patch.object(engine_service, "_lock",
                          side_effect=engine_service.EngineUnavailable("timeout")) as acquire:
            with self.assertRaises(engine_service.EngineUnavailable) as caught:
                server.serve()
        self.assertEqual(caught.exception.code, "timeout")
        acquire.assert_called_once()
        self.assertEqual(acquire.call_args.args[0].name, "engine-instance.lock")
        self.assertFalse(acquire.call_args.kwargs.get("try_only", False))

    def test_parent_starts_once_then_observes_ordinary_child_exit(self):
        # Pure process-control return values; no process or IPC endpoint is
        # started and no concurrent/authorization probe is performed.
        with patch.object(engine_service, "_lock") as acquire, \
                patch.object(engine_service, "_launch") as launch, \
                patch.object(engine_service, "sleep"):
            acquire.return_value.__enter__.return_value = True
            launch.return_value.poll.return_value = 1
            with self.assertRaises(engine_service.EngineUnavailable) as caught:
                engine_service.ensure_engine(self.workspace.root)
        self.assertEqual(caught.exception.code, "unavailable")
        launch.assert_called_once()
        self.assertEqual([call.args[0].name for call in acquire.call_args_list],
                         ["engine-launch.lock", "engine-instance.lock"])

    def test_scope_mute_persists_through_ordinary_status(self):
        register_binding(self.workspace.root, binding_id="ordinary", host="codex", scope="unit")
        engine = self._runtime()
        self.assertEqual(engine.dispatch({"op": "control", "action": "mute_capture",
                                          "scope": "unit", "muted": True}), {"status": "ready"})
        self.assertTrue(engine.dispatch({"op": "status"})["capture_muted"])
        engine.close()
        fresh = self._runtime()
        self.assertTrue(fresh.dispatch({"op": "status"})["capture_muted"])
        self.assertEqual(fresh.dispatch({"op": "control", "action": "mute_capture",
                                         "scope": "unit", "muted": False}), {"status": "ready"})
        self.assertFalse(fresh.dispatch({"op": "status"})["capture_muted"])


def _controlled_native_config():
    """New synthetic private route; never claims an actual machine or owner."""
    from memorystrata.security import local_default_tiers
    from memorystrata.workspace import _local_route

    cfg = default_config("unit")
    rows = []
    for ident, host in (("fictional-native", "codex"), ("fictional-peer", "codex"),
                        ("fictional-reader", "codex"), ("fictional-claude", "claude-code")):
        rows.append({"id": ident, "host": host, "profile": "local", "scope": "unit",
                     "device_id": "node-fixture", "principal_id": "workstation-fixture",
                     "tier_id": "private", "route": _local_route(ident).record()})
    cfg["local_security"] = {
        "tiers": local_default_tiers({"private": [row["route"] for row in rows]
                                      + [_local_route("", console=True).record()]}),
        "bindings": rows,
    }
    return cfg


class ControlledNativeEngineTests(unittest.TestCase):
    """Only fictional route-shaped frames through the ordinary runtime entry.

    No external host, IPC, real owner proof, governed write or live permission
    switch. The actual new disposable Git ledger decides each raw receipt.
    """
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.workspace = Workspace.create(folder/"vault", _controlled_native_config(),
                                          device_id="node-fixture")
        for key in ("fictional-native", "fictional-peer", "fictional-reader"):
            self.assertEqual(register_binding(self.workspace.root, binding_id=key, host="codex",
                                              scope="unit", read_enabled=key == "fictional-reader", auto_capture=True),
                             {"status": "ready"})
        self.assertEqual(register_binding(self.workspace.root, binding_id="fictional-claude", host="claude-code",
                                          scope="unit", read_enabled=False, auto_capture=True), {"status":"ready"})
        _, digest = _program()
        self.engine = EngineRuntime(self.workspace.root, program_digest=digest)
        self.addCleanup(self.engine.close)

    def startup(self, key="fictional-native", session="fictional-session", source="startup"):
        return {"op": "session_start", "binding": key, "day": DAY,
                "event": {"hook_event_name": "SessionStart", "source": source, "session_id": session}}

    def capture(self, turn, session="fictional-session", key="fictional-native"):
        return {"op": "capture", "binding": key, "day": DAY,
                "event": {"hook_event_name": "UserPromptSubmit", "session_id": session,
                          "turn_id": turn, "prompt": "Fictional repeated plain input."}}

    def book(self):
        return self.workspace.broker.stores["private"].read()

    def test_controlled_native_exact_receipt_and_distinct_occurrences(self):
        from memorystrata.journal import stable
        from memorystrata.wire import sha

        engine = self.engine
        self.assertEqual(engine.dispatch(self.startup()), {"status": "ready"})
        owned = engine._sessions[("fictional-native", "fictional-session")]
        self.assertEqual(owned.client.session._security_binding.binding_id, "fictional-native")
        self.assertEqual(owned.client.call({"action": "capture", "id": "ordinary", "text": "fictional"}),
                         {"status": "denied"})
        self.assertEqual(engine.dispatch({**self.capture("turn-a"), "native_offer": {}}), {"status": "denied"})
        self.assertEqual(engine.dispatch(self.capture("turn-a", session="not-bound")),
                         {"status": "session_refresh_required"})
        self.assertEqual(self.book().version, 0)
        self.assertEqual(register_binding(self.workspace.root, binding_id="fictional-unconfigured", host="codex",
                                          scope="unit", read_enabled=False, auto_capture=True), {"status":"ready"})
        self.assertEqual(engine.dispatch(self.startup(key="fictional-unconfigured")), {"status":"denied"})
        self.assertNotIn(("fictional-unconfigured", "fictional-session"), engine._sessions)

        with patch.object(engine, "_admit_original", wraps=engine._admit_original) as old_prediction:
            first = engine.dispatch(self.capture("turn-a"))
            self.assertEqual(first["status"], "received")
            again = engine.dispatch(self.capture("turn-a"))
            self.assertEqual(again, {"status": "already_recorded", "receipt": first["receipt"]})
            changed = self.capture("turn-a")
            changed["event"]["prompt"] = "Fictional differing bytes."
            self.assertEqual(engine.dispatch(changed), {"status":"denied"})
            second = engine.dispatch(self.capture("turn-b"))
            self.assertEqual(second["status"], "received")
            old_prediction.assert_not_called()
        book = self.book()
        self.assertEqual(len(book.raw), 2)
        self.assertNotEqual(first["receipt"], second["receipt"])
        for response, turn in ((first,"turn-a"), (second,"turn-b")):
            receipt = response["receipt"]
            self.assertTrue(receipt.startswith("r-"))
            self.assertEqual(book.raw[receipt]["text"], "Fictional repeated plain input.")
            admission = book.events[receipt]["admission"]
            self.assertEqual(admission["proof"], {"observation":"local_bound", "producer":"unverified",
                                                 "authorization":"unverified", "execution":"unverified"})
            self.assertEqual(admission["occurrence_id"], "h-"+sha(stable([
                "native-capture", "unit", "fictional-native", "codex", "fictional-session", turn]))[:52])
        self.assertEqual(book.security_history.turns, {})
        self.assertEqual(engine._state["digests"], {})

    def test_controlled_native_navigation_and_fifo_share_actual_client(self):
        engine = self.engine
        pair = ("fictional-reader", "reader-session")
        result = engine.dispatch(self.startup(*pair))
        self.assertEqual(result.get("status"), "selected")
        self.assertTrue(result["navigation_only"])
        self.assertEqual(result["persona"], {"status":"unmounted", "mounted":False, "mode":"off"})
        owned = engine._sessions[pair]
        before = self.book().version
        reply = engine.dispatch(self.capture("turn", session=pair[1], key=pair[0]))
        self.assertEqual(reply["status"], "received")
        self.assertEqual(self.book().version, before+1)
        self.assertIs(engine._sessions[pair], owned)
        self.assertEqual(engine._sessions[pair].client.session._security_binding.binding_id, pair[0])
        self.assertFalse(engine._retired)

    def test_controlled_native_resume_preserves_same_actual_source_closure(self):
        engine = self.engine
        self.assertEqual(engine.dispatch(self.startup()), {"status":"ready"})
        key = ("fictional-native", "fictional-session")
        owned = engine._sessions[key]
        first = engine.dispatch(self.capture("first"))
        self.assertEqual(first["status"], "received")
        with patch.object(engine, "_open", wraps=engine._open) as open_session:
            self.assertEqual(engine.dispatch(self.startup(source="resume")), {"status":"ready"})
            # A continuation callback naming this same established window
            # may only use its still-live Client, never fork or reopen it.
            self.assertEqual(engine.dispatch(self.startup(source="fork")), {"status":"ready"})
            # A different native fork ID lacks a live closure. It does not
            # disturb this already complete window or become a new writer.
            self.assertEqual(engine.dispatch(self.startup(session="fictional-fork", source="fork")),
                             {"status":"session_refresh_required"})
            open_session.assert_not_called()
        self.assertIs(engine._sessions[key], owned)
        self.assertNotIn((key[0], "fictional-fork"), engine._sessions)
        self.assertEqual(engine.dispatch(self.capture("fork", session="fictional-fork")),
                         {"status":"session_refresh_required"})
        second = engine.dispatch(self.capture("second"))
        self.assertEqual(second["status"], "received")
        admission = self.book().events[second["receipt"]]["admission"]
        for group in ("C", "K_c", "K_i"):
            self.assertEqual(admission[group], [first["receipt"]])

    def test_controlled_native_restart_cannot_create_clean_resume_or_fork(self):
        engine = self.engine
        self.assertEqual(engine.dispatch(self.startup()), {"status":"ready"})
        first = engine.dispatch(self.capture("before-restart"))
        self.assertEqual(first["status"], "received")
        prior = self.book()
        engine.close()
        _, digest = _program()
        fresh = EngineRuntime(self.workspace.root, program_digest=digest)
        self.addCleanup(fresh.close)
        self.assertFalse(fresh._sessions)
        self.assertFalse(fresh._retired)
        with patch.object(fresh, "_open", wraps=fresh._open) as open_session:
            for source, native in (("resume", "fictional-session"), ("fork", "fictional-unknown-parent")):
                with self.subTest(source=source):
                    self.assertEqual(fresh.dispatch(self.startup(session=native, source=source)),
                                     {"status":"session_refresh_required"})
                    self.assertEqual(fresh.dispatch(self.capture("after-restart", session=native)),
                                     {"status":"session_refresh_required"})
            open_session.assert_not_called()
        self.assertFalse(fresh._sessions)
        self.assertEqual(self.book().version, prior.version)
        self.assertEqual(self.book().events[first["receipt"]], prior.events[first["receipt"]])
        # Established new-window callbacks still work with their own native IDs.
        for source in ("startup", "clear"):
            self.assertEqual(fresh.dispatch(self.startup(session="new-"+source, source=source)), {"status":"ready"})
        new = fresh.dispatch(self.capture("new", session="new-clear"))
        self.assertEqual(new["status"], "received")
        self.assertEqual(self.book().events[new["receipt"]]["admission"]["C"], [])
        self.assertEqual(len(self.book().raw), len(prior.raw)+1)

    def test_controlled_claude_source_continuity_at_native_entry(self):
        engine = self.engine
        pair = ("fictional-claude", "claude-fictional-session")
        for source in ("resume", "fork"):
            self.assertEqual(engine.dispatch(self.startup(*pair, source=source)),
                             {"status":"session_refresh_required"})
        self.assertEqual(engine.dispatch(self.startup(*pair, source="clear")), {"status":"ready"})
        owned = engine._sessions[pair]
        self.assertEqual(engine.dispatch(self.startup(*pair, source="resume")), {"status":"ready"})
        self.assertIs(engine._sessions[pair], owned)
        frame = {"op":"capture", "binding":pair[0], "day":DAY,
                 "event":{"hook_event_name":"UserPromptSubmit", "session_id":pair[1],
                          "prompt_id":"12345678-1234-4234-9234-123456789abc", "prompt":"Fictional input."}}
        self.assertEqual(engine.dispatch(frame)["status"], "received")
        self.assertEqual(len(self.book().raw), 1)

    def test_controlled_native_expired_resume_and_fork_do_not_renew(self):
        from memorystrata import local_engine
        engine = self.engine
        clock = [1000.0]
        with patch.object(local_engine, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(engine.dispatch(self.startup()), {"status":"ready"})
            owned = engine._sessions[("fictional-native", "fictional-session")]
            clock[0] += 301
            with patch.object(engine, "_open", wraps=engine._open) as open_session:
                for source in ("resume", "fork"):
                    self.assertEqual(engine.dispatch(self.startup(source=source)),
                                     {"status":"session_refresh_required"})
                open_session.assert_not_called()
            self.assertFalse(engine._sessions)
            self.assertNotIn(owned.token, engine.core._bindings)
            self.assertIsNone(engine._retired[("fictional-native", "fictional-session")].natural)
            self.assertEqual(engine.dispatch(self.capture("after-expiry")),
                             {"status":"session_refresh_required"})
        self.assertEqual(self.book().version, 0)

    def test_controlled_native_fifo_without_nested_workspace_expiry(self):
        from contextlib import contextmanager
        from memorystrata import local_engine, workspace

        engine = self.engine
        clock = [1000.0]
        with patch.object(local_engine, "monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(engine.dispatch(self.startup("fictional-peer", "peer-session")), {"status":"ready"})
            old = engine._sessions[("fictional-peer", "peer-session")]
            clock[0] += 4
            self.assertEqual(engine.dispatch(self.startup()), {"status":"ready"})
            owned = engine._sessions[("fictional-native", "fictional-session")]
            with patch.object(engine.core, "tick", return_value={"status":"idle"}):
                self.assertEqual(engine.dispatch(self.capture("turn-a")), {"status":"queued"})
                self.assertEqual(engine.dispatch(self.capture("turn-b")), {"status":"queued"})
            first, second = tuple(engine.core._queue)
            self.assertEqual(self.book().version, 0)
            original = workspace.locked
            depth = [0]
            repeated = []

            @contextmanager
            def observe_lock(path, *args, **kwargs):
                if path != self.workspace.lockfile:
                    with original(path, *args, **kwargs):
                        yield
                    return
                if depth[0]:
                    repeated.append(True)
                    raise AssertionError("recursive workspace acquisition")
                with original(path, *args, **kwargs):
                    depth[0] += 1
                    try:
                        yield
                    finally:
                        depth[0] -= 1

            # The earlier unrelated live binding becomes due while this
            # original waits; its cleanup must remain outside the write lock.
            clock[0] = 1301.0
            with patch.object(workspace, "locked", observe_lock), patch.object(local_engine, "locked", observe_lock):
                self.assertEqual(engine.tick(), {"status":"capture_dispatched", "outcome":"received"})
            self.assertEqual(repeated, [])
            received = engine.core.result(owned.token, first.ticket)
            self.assertEqual(received["status"], "received")
            self.assertEqual(engine.core.result(owned.token, second.ticket), {"status":"queued"})
            self.assertEqual(len(self.book().raw), 1)
            self.assertNotIn(old.token, engine.core._bindings)
            self.assertIsNone(engine._retired[("fictional-peer", "peer-session")].natural)
            self.assertEqual(engine.dispatch(self.startup("fictional-peer", "peer-session")),
                             {"status":"session_refresh_required"})
            self.assertEqual(engine.tick(), {"status":"capture_dispatched", "outcome":"received"})
            self.assertNotEqual(engine.core.result(owned.token, second.ticket)["receipt"], received["receipt"])
            self.assertEqual(len(self.book().raw), 2)

    def test_controlled_native_mute_and_unknown_outcome_without_replay(self):
        from memorystrata.git_bridge import GitProcessError

        engine = self.engine
        self.assertEqual(engine.dispatch(self.startup()), {"status":"ready"})
        owned = engine._sessions[("fictional-native", "fictional-session")]
        with patch.object(engine.core, "tick", return_value={"status":"idle"}):
            self.assertEqual(engine.dispatch(self.capture("discard")), {"status":"queued"})
        discarded = engine.core._queue[0].ticket
        engine.core.mute_capture(owned.token, True)
        self.assertEqual(engine.core.result(owned.token, discarded), {"status":"discarded", "reason":"capture_muted"})
        self.assertEqual(engine.tick(), {"status":"idle"})
        self.assertEqual(self.book().version, 0)
        engine.core.mute_capture(owned.token, False)

        original = Client._commit_native_capture
        # Simulate an acknowledgement lost after a real synthetic Git write;
        # neither a physical failure nor a real transport operation occurs.
        def unknown(client, offer, **kw):
            result = original(client, offer, **kw)
            self.assertEqual(result["status"], "received")
            raise GitProcessError("update-ref", timed_out=True)

        with patch.object(Client, "_commit_native_capture", unknown):
            self.assertEqual(engine.dispatch(self.capture("unknown")), {"status":"unavailable"})
        book = self.book()
        receipt = next(iter(book.raw))
        self.assertEqual(engine.tick(), {"status":"idle"})
        self.assertEqual(self.book().version, book.version)
        self.assertEqual(engine.dispatch(self.capture("unknown")), {"status":"already_recorded", "receipt":receipt})
        self.assertEqual(self.book().version, book.version)


if __name__ == "__main__":
    unittest.main()
