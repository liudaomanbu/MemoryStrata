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


if __name__ == "__main__":
    unittest.main()
