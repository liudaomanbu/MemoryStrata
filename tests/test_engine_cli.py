"""Ordinary local-owner CLI fixtures only; no live hook, IPC or host mapping."""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


def skill(name, body="普通合成技能说明。"):
    return f"---\nname: {name}\ndescription: 合成说明。\n---\n{body}\n"


class HookRegistryPreflightTests(unittest.TestCase):
    """Ordinary isolated registered routes; no actual listener or host event."""
    def setUp(self):
        from memorystrata.engine_service import register_binding
        from memorystrata.workspace import Workspace, default_config
        self.home = Path(self.enterContext(TemporaryDirectory())) / "vault"
        self.workspace = Workspace.create(self.home, default_config("fixture-a"))
        register_binding(self.home, binding_id="fixture-binding", host="codex",
                         scope="fixture-a", auto_capture=True)

    def _emit(self, frame, **changes):
        from io import BytesIO
        from types import SimpleNamespace
        from memorystrata.engine_cli import run_cli
        args = SimpleNamespace(**{
            "command": "hook-emit", "host": "codex", "home": self.home,
            "binding_id": "fixture-binding", "scope": "fixture-a", **changes,
        })
        output, errors = BytesIO(), BytesIO()
        code = run_cli(args, stream=BytesIO(json.dumps(frame).encode("utf-8")), output=output, errors=errors)
        if args.host == "codex" and code:
            self.assertEqual(output.getvalue(), b"")
            return code, json.loads(errors.getvalue())
        self.assertEqual(errors.getvalue(), b"")
        return code, json.loads(output.getvalue()) if output.getvalue() else None

    @staticmethod
    def _input(turn="fixture-turn-a", text="Fictional normal input."):
        return {"hook_event_name": "UserPromptSubmit", "session_id": "fictional-session",
                "turn_id": turn, "prompt": text}

    def test_native_capture_wire_states_are_not_publications(self):
        from unittest.mock import patch
        from memorystrata import engine_cli
        for status in ("queued", "pending", "denied", "unavailable", "busy"):
            with self.subTest(status=status), patch.object(engine_cli,"_request",return_value={"status":status}):
                self.assertEqual(self._emit(self._input()), (1, {"status":status}))
        for receipt in ("wrong", None):
            with patch.object(engine_cli,"_request",return_value={"status":"received","receipt":receipt}):
                self.assertEqual(self._emit(self._input()), (1, {"status":"invalid"}))

    def test_exact_recorded_receipt_uses_existing_success_dialects(self):
        from unittest.mock import patch
        from memorystrata import engine_cli, engine_service, harness_plugins

        frames = {
            "codex": self._input(),
            "claude-code": {"hook_event_name":"UserPromptSubmit", "session_id":"fictional-session",
                            "prompt_id":"12345678-1234-4234-9234-123456789abc", "prompt":"Fictional original."},
            "agy": {"hookEventName":"PreInvocation", "conversationId":"fictional-session",
                    "invocationNum":0, "lastUserInput":"Fictional original."},
        }
        rid = "r-" + "a" * 52
        self.assertNotIn("already_recorded", engine_cli._SERVICE_STATES)
        for host, frame in frames.items():
            key = "fixture-binding" if host == "codex" else "fixture-" + host
            if host != "codex":
                engine_service.register_binding(self.home, binding_id=key, host=host,
                                                scope="fixture-a", auto_capture=True)
            # Pure fixed response dialect checks. An actual AGY host still
            # lacks independently verified turn ID; no live host is invoked.
            for status in ("received", "already_recorded"):
                with self.subTest(host=host, status=status), patch.object(engine_cli, "_request", return_value={
                        "status":status, "receipt":rid, "text":"Fictional internal payload."}) as sent:
                    self.assertEqual(engine_cli._capture_reply({"status":status, "receipt":rid}), {"status":status})
                    self.assertEqual(self._emit(frame, host=host, binding_id=key),
                                     (0, harness_plugins.encode_capture_success(host)))
                    sent.assert_called_once()
            for bad in (None, 12, "r-"+"a"*51, "r-"+"a"*53, "r-"+"A"*52, rid+"\n", "fake"):
                with self.subTest(host=host, receipt=bad), patch.object(engine_cli, "_request", return_value={
                        "status":"already_recorded", "receipt":bad, "text":"Fictional internal payload."}) as sent:
                    self.assertEqual(self._emit(frame, host=host, binding_id=key), (1, {"status":"invalid"}))
                    sent.assert_called_once()

    def test_controlled_exact_replay_reaches_hook_success_without_new_write(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from memorystrata import engine_service
        from memorystrata.workspace import Workspace
        from test_engine_service import _controlled_native_config

        # The ordinary in-process authority handles both real synthetic receipts.
        # Replace only the transport seam; never launch a process/listener/host.
        home = self.home.parent/"controlled"
        workspace = Workspace.create(home, _controlled_native_config(), device_id="node-fixture")
        engine_service.register_binding(home, binding_id="fictional-native", host="codex", scope="unit",
                                        auto_capture=True, read_enabled=False)
        _, digest = engine_service._program()
        runtime = engine_service.EngineRuntime(home, program_digest=digest)
        self.addCleanup(runtime.close)
        replies = []
        def dispatch(body):
            reply = runtime.dispatch(body)
            replies.append(reply)
            return reply
        client = SimpleNamespace(request=dispatch)
        opts = {"home":home, "binding_id":"fictional-native", "scope":"unit"}
        with patch.object(engine_service, "ensure_engine", side_effect=lambda *a, **kw: nullcontext(client)) as sent:
            start = {"hook_event_name":"SessionStart", "source":"startup", "session_id":"fictional-session"}
            self.assertEqual(self._emit(start, **opts), (0, None))
            frame = self._input()
            self.assertEqual(self._emit(frame, **opts), (0, None))
            self.assertEqual(self._emit(frame, **opts), (0, None))
            self.assertEqual(sent.call_count, 3)
        self.assertEqual([r["status"] for r in replies], ["ready", "received", "already_recorded"])
        self.assertEqual(replies[1]["receipt"], replies[2]["receipt"])
        book = workspace.broker.stores["private"].read()
        self.assertEqual(len(book.raw), 1)
        self.assertEqual(book.raw[replies[1]["receipt"]]["text"], frame["prompt"])
        self.assertEqual(runtime._state["digests"], {})

    def test_registered_hook_preflight_busy_does_not_send(self):
        from unittest.mock import patch
        from memorystrata import engine_cli, engine_service
        for reason in ("timeout", "busy"):
            with (
                self.subTest(reason=reason),
                patch.object(engine_service, "_lock",
                             side_effect=engine_service.EngineUnavailable(reason)),
                patch.object(engine_cli, "_request") as send,
            ):
                self.assertEqual(self._emit(self._input()), (1, {"status": "busy"}))
                send.assert_not_called()
        self.assertTrue(engine_service.binding_registered(
            self.home, "fixture-binding", host="codex", scope="fixture-a"))

    def test_hook_absence_mismatch_and_unreadable_are_distinct(self):
        from unittest.mock import patch
        from memorystrata import engine_cli, engine_service
        # Real ordinary metadata mismatch, never a business RPC.
        with patch.object(engine_cli, "_request") as send:
            absent = (1, {"status": "unavailable", "reason": "trusted_native_binding_required"})
            self.assertEqual(self._emit(self._input(), binding_id="not-listed"), absent)
            self.assertEqual(self._emit(self._input(), scope="other"), absent)
            # Startup shape is shared by these ordinary synthetic dialects.
            startup = {"hook_event_name": "SessionStart", "source": "startup",
                       "session_id": "fictional-session"}
            self.assertEqual(self._emit(startup, host="claude-code"), absent)
            with patch.object(engine_service, "_registry", side_effect=OSError("fictional diagnostic")):
                self.assertEqual(self._emit(self._input()),
                                 (1, {"status": "unavailable", "reason": "engine_unavailable"}))
            send.assert_not_called()

    def test_hook_unknown_request_result_is_not_replayed(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        from memorystrata import engine_service
        # Only a mocked request result is unknown: there is no transport or
        # publication here, and the CLI cannot infer a receipt or retry.
        client = Mock()
        client.request.side_effect = engine_service.EngineUnavailable("timeout")
        with patch.object(engine_service, "ensure_engine",
                          return_value=nullcontext(client)) as connect:
            self.assertEqual(self._emit(self._input()),
                             (1, {"status": "unavailable", "reason": "engine_unavailable"}))
            connect.assert_called_once_with(self.home, start=True)
            client.request.assert_called_once()

    def test_registered_hook_ordinary_turns_reach_serial_dispatch(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from memorystrata import engine_service
        # Real trusted in-process dispatcher and Git publication. Substitute
        # only the ordinary client transport; no listener and no concurrency.
        _, digest = engine_service._program()
        runtime = engine_service.EngineRuntime(self.home, program_digest=digest)
        self.addCleanup(runtime.close)
        client = SimpleNamespace(request=runtime.dispatch)
        with patch.object(engine_service, "ensure_engine",
                          side_effect=lambda *a, **kw: nullcontext(client)) as connect:
            startup = {"hook_event_name": "SessionStart", "source": "startup",
                       "session_id": "fictional-session"}
            self.assertEqual(self._emit(startup)[0], 0)
            first = self._input("fixture-turn-a", "Fictional first input.")
            second = self._input("fixture-turn-b", "Fictional second input.")
            for frame in (first, second, first):
                self.assertEqual(self._emit(frame), (0, None))
            self.assertEqual(connect.call_count, 4)
        book = self.workspace.broker.stores["private"].read()
        self.assertEqual(sum(item["text"] == "Fictional first input."
                             for item in book.raw.values()), 1)
        self.assertEqual(sum(item["text"] == "Fictional second input."
                             for item in book.raw.values()), 1)


class EngineCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        cls.program = cls.build_dir / "memorystrata.pyz"
        built = subprocess.run(
            [sys.executable, "-I", str(ROOT / "tools" / "build_zipapp.py"), str(cls.program)],
            cwd=cls.build_dir, capture_output=True, check=False, timeout=60,
        )
        if built.returncode:
            raise RuntimeError("could not build synthetic test package")

    def setUp(self):
        self.lab = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.lab / "vault"
        self.home.mkdir(mode=0o700)
        self.out = self.lab / "preview"
        self.out.mkdir(mode=0o700)

    def cli(self, *args, payload=b"", code=0, packaged=False):
        command = ([sys.executable, "-I", str(self.program)] if packaged
                   else [sys.executable, "-B", "-m", "memorystrata"])
        result = subprocess.run(command + list(map(str, args)), input=payload,
                                cwd=self.lab if packaged else ROOT, capture_output=True,
                                timeout=60, check=False)
        self.assertEqual(result.returncode, code, result.stderr.decode("utf-8", "replace"))
        if args[:3] == ("hook-emit", "--host", "codex") and code:
            self.assertEqual(result.stdout, b"")
            return json.loads(result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout.count(b"\n"), 1)
        return json.loads(result.stdout.decode("utf-8"))

    def guidance(self, *args, **options):
        return self.cli(*args, "--home", self.home, **options)

    def initialize(self, **options):
        return self.guidance("skill", "init", "--scope", "fixture-a", **options)

    def plugin(self, *args, host="agy", binding_id="fixture-binding", **options):
        return self.cli("plugin", *args, "--home", self.home, "--root", self.out,
                        "--program", self.program, "--host", host, "--host-version", "fixture-v1",
                        "--scope", "fixture-a", "--binding-id", binding_id, **options)

    def test_guidance_global_scoped_utf8_and_idempotency(self):
        self.assertEqual(self.initialize(), {"status": "ready"})
        for scope in ([], ["--scope", "fixture-a"]):
            data = skill("ordinary").encode("utf-8")
            self.assertEqual(self.guidance("skill", "add", "--name", "ordinary", *scope, payload=data),
                             {"status": "added"})
            self.assertEqual(self.guidance("skill", "add", "--name", "ordinary", *scope, payload=data),
                             {"status": "unchanged"})
            catalog = self.guidance("skill", "list", *scope)
            self.assertEqual([s["name"] for s in catalog["skills"]], ["ordinary"])
        self.assertEqual(self.guidance("skill", "remove", "--name", "ordinary"), {"status": "removed"})
        self.assertEqual(self.guidance("skill", "list")["skills"], [])
        scoped = self.guidance("skill", "list", "--scope", "fixture-a")
        self.assertEqual([s["name"] for s in scoped["skills"]], ["ordinary"])

    def test_guidance_public_resources_and_unverified_model_preview(self):
        self.initialize()
        data = json.dumps({"text": skill("checker", "阅读 [说明](references/note.md)。"),
                           "resources": {"references/note.md": "合成说明。"}}, ensure_ascii=False).encode("utf-8")
        result = self.guidance("skill", "add", "--name", "checker", "--kind", "capability",
                               "--satisfied-by", "fixture-model", "--input-format", "json", payload=data)
        self.assertEqual(result, {"status": "added"})
        entry = self.guidance("skill", "map")["entry"]
        self.assertEqual(entry["exclude"], [])
        self.assertEqual(Path(entry["path"]), self.home / "guidance" / "global" / "skills")
        self.assertEqual((Path(entry["path"]) / "checker" / "references" / "note.md").read_text("utf-8"), "合成说明。")

    def test_guidance_managed_name_conflict_is_structured(self):
        self.initialize()
        first, second = skill("ordinary"), skill("ordinary", "另一份合成说明。")
        self.guidance("skill", "add", "--name", "ordinary", payload=first.encode("utf-8"))
        conflict = self.guidance("skill", "add", "--name", "ordinary",
                                 payload=second.encode("utf-8"), code=1)
        self.assertEqual(conflict, {"status": "conflict"})
        self.assertEqual((self.home / "guidance" / "global" / "skills" / "ordinary" / "SKILL.md")
                         .read_bytes(), first.encode("utf-8"))

    def test_bounded_ordinary_text_and_json_errors(self):
        self.initialize()
        original = self.guidance("rule", "read")["text"]
        oversized = b"ordinary-fixture" * (1024 * 1024 // len(b"ordinary-fixture") + 1)
        self.assertEqual(self.guidance("rule", "set", payload=oversized, code=1),
                         {"status": "invalid"})
        self.assertEqual(self.guidance("skill", "add", "--name", "ordinary",
                                      "--input-format", "json", payload=b'{"text":"ordinary"}', code=1),
                         {"status": "invalid"})
        self.assertEqual(self.guidance("rule", "read")["text"], original)
        self.assertEqual(self.guidance("skill", "list")["skills"], [])

    def test_rule_read_set_and_scoped_preservation(self):
        self.initialize()
        old = self.guidance("rule", "read")["text"]
        payload = "# 普通项目规则\n".encode("utf-8")
        self.assertEqual(self.guidance("rule", "set", "--scope", "fixture-a", payload=payload),
                         {"status": "updated"})
        self.assertEqual(self.guidance("rule", "set", "--scope", "fixture-a", payload=payload),
                         {"status": "unchanged"})
        self.assertEqual(self.guidance("rule", "read", "--scope", "fixture-a")["text"], payload.decode())
        self.assertEqual(self.guidance("rule", "read")["text"], old)

    def test_rule_reference_existing_unambiguous_fixture(self):
        self.initialize()
        target = (self.home / "guidance" / "global" / "AGENTS.md").as_posix()
        if re.fullmatch(r"(?:[A-Za-z]:)?/(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+", target) is None:
            self.skipTest("temporary fixture's path cannot use the original unquoted include syntax")
        agy = self.guidance("rule", "ref", "--host", "antigravity")
        claude = self.guidance("rule", "ref", "--host", "claude")
        self.assertEqual(agy["reference"], f"@[MemoryStrata]({target})")
        self.assertEqual(claude["reference"], f"@{target}")

    def test_plugin_plan_is_inert_and_legacy_capture_defaults_off(self):
        result = self.plugin("plan", "--legacy-prefix")
        preview = result["preview"]
        self.assertEqual(result["status"], "preview")
        self.assertTrue(preview["legacy_prefix"])
        self.assertFalse(preview["auto_capture"])
        self.assertFalse(preview["with_mcp"])
        self.assertFalse(preview["native_install_verified"])
        self.assertEqual(preview["program_sha256"], sha256(self.program.read_bytes()).hexdigest())
        self.assertEqual(self.plugin("plan", "--legacy-prefix"), result)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_scheme_a_current_process_confirmed_isolated_materialization(self):
        # Real original apply_install in its issuing process, not an engine
        # stub. Neither registration nor a live host is involved in this
        # isolated positives-only check; the complete CLI must attach #325.
        from memorystrata import engine_cli, harness_plugins
        from memorystrata.__main__ import parser
        for automatic in (False, True):
            options = ["--auto-capture"] if automatic else []
            preview = self.plugin("plan", *options)["preview"]
            self.assertIs(preview["auto_capture"], automatic)
            confirm = preview["confirm"]
            args = ["plugin", "install", "--home", str(self.home), "--root", str(self.out),
                    "--program", str(self.program), "--host", "agy", "--host-version", "fixture-v1",
                    "--scope", "fixture-a", "--binding-id", "fixture-binding", *options,
                    "--confirm", confirm]
            if automatic:
                args += ["--confirm-auto-capture", "auto-capture:" + confirm]
            plan, receipt = engine_cli._materialize_plugin(parser().parse_args(args))
            self.assertIs(type(receipt), harness_plugins.InstallReceipt)
            self.assertEqual(receipt.preview_id, confirm)
            self.assertEqual(receipt.target, plan.target)
            self.assertEqual({name for name, _ in receipt.files},
                             {path.name for path in plan.target.iterdir()})
            for name, digest in receipt.files:
                self.assertEqual(sha256((plan.target / name).read_bytes()).hexdigest(), digest)
            command = engine_cli._hook_command(plan)
            self.assertEqual(command["args"], ["-I", str(self.program), "hook-emit",
                                                "--host", "agy", "--home", str(self.home),
                                                "--binding-id", "fixture-binding", "--scope", "fixture-a"])
            self.assertFalse(plan.preview()["native_install_verified"])

    def test_actual_cli_install_registers_only_after_confirmed_scheme_a(self):
        # Real #325 registration + real current-process package materialization
        # through the source and assembled portable CLI. Neither starts a
        # listener, opens a native host or acts on a real vault.
        from memorystrata.engine_cli import _capture_reply, _engine_status, _navigation_reply
        from memorystrata.harness_plugins import encode_startup
        from memorystrata.engine_service import EngineRuntime, binding_registered
        from memorystrata.journal import parse
        from memorystrata.workspace import Workspace, default_config
        self.home = self.lab / "registered-vault"
        Workspace.create(self.home, default_config("fixture-a"))
        for host, binding_id, automatic, packaged in (
                ("agy", "fixture-binding", False, False),
                ("codex", "fixture-codex", True, True),
                ("claude-code", "fixture-claude", True, False)):
            options = ["--auto-capture"] if automatic else []
            preview = self.plugin("plan", *options, packaged=packaged, host=host,
                                  binding_id=binding_id)["preview"]
            confirm = preview["confirm"]
            if automatic:
                options += ["--confirm-auto-capture", "auto-capture:" + confirm]
            result = self.plugin("install", *options, "--confirm", confirm, packaged=packaged,
                                 host=host, binding_id=binding_id)
            self.assertEqual(result["status"], "installed")
            self.assertTrue(result["materialized"])
            self.assertTrue(result["binding_registered"])
            self.assertFalse(result["native_install_verified"])
            self.assertEqual(result["receipt_lifetime"], "current_process_only")
            self.assertIs(result["auto_capture"], automatic)
            self.assertTrue(binding_registered(self.home, binding_id, host=host, scope="fixture-a"))
            record = parse((self.home / "runtime" / "engine-bindings.json").read_bytes())
            self.assertIs(record["bindings"][binding_id]["auto_capture"], automatic)
            self.assertEqual(result["hook_command"]["args"],
                             ["-I", str(self.program), "hook-emit", "--host", host,
                              "--home", str(self.home), "--binding-id", binding_id,
                              "--scope", "fixture-a"])

        # Same actual registered private fixture, now exercise the real
        # server's in-process dispatcher directly. This is not a listener
        # test or a fake server, and no brand host executes a callback here.
        runtime = EngineRuntime(self.home, program_digest=sha256(self.program.read_bytes()).hexdigest())
        self.addCleanup(runtime.close)
        report = _engine_status(runtime.dispatch({"op": "status"}))
        self.assertIs(report["native_route_ready"], True)
        self.assertEqual(report["active_sessions"], 0)
        self.assertEqual(report["queue_depth"], 0)
        prompts = []
        for host, binding_id in (("agy", "fixture-binding"), ("codex", "fixture-codex"),
                                 ("claude-code", "fixture-claude")):
            native = "fictional-" + host + "-conversation"
            route = {"binding": binding_id, "host": host, "scope": "fixture-a", "day": "2020-01-10"}
            event = ({"hookEventName": "SessionStart", "conversationId": native}
                     if host == "agy" else
                     {"hook_event_name": "SessionStart", "source": "startup", "session_id": native})
            summary = runtime.dispatch({**route, "op": "session_start", "event": event})
            self.assertEqual(summary["persona"], {"status": "unmounted", "mounted": False,
                                                 "mode": "off"})
            self.assertTrue(summary["navigation_only"])
            self.assertEqual(_navigation_reply(host, "startup", summary),
                             encode_startup(host, summary["text"]))
            if host == "agy":
                continue  # this installation explicitly leaves auto-capture off
            prompt = "Fictional original from the ordinary " + host + " route."
            turn = ({"turn_id": "fixture-turn-one"} if host == "codex" else
                    {"prompt_id": "12345678-1234-4234-8234-123456789abc"})
            event = {"hook_event_name": "UserPromptSubmit", "session_id": native,
                     **turn, "prompt": prompt}
            reply = runtime.dispatch({**route, "op": "capture", "event": event})
            self.assertEqual(_capture_reply(reply), {"status": "received"})
            prompts.append(prompt)
        book = runtime.workspace.broker.stores["private"].read()
        for prompt in prompts:
            self.assertEqual(sum(item["text"] == prompt for item in book.raw.values()), 1)

    def test_real_ordinary_persona_startup_ttl_and_agy_missing_turn(self):
        # Actual merged center and original private persona resolver. Only
        # the synthetic lifecycle clock is substituted; no native transport,
        # prior pin/write re-use, real host, source proof or permission probe.
        from unittest.mock import patch
        from memorystrata import harness_plugins, local_engine, persona
        from memorystrata.engine_cli import _capture_reply, _navigation_reply
        from memorystrata.engine_service import EngineRuntime, register_binding
        from memorystrata.workspace import Workspace, default_config

        self.home = self.lab / "ordinary-vault"
        Workspace.create(self.home, default_config("fixture-a"))
        persona.create_cabin(self.home, "fictional-cabin", lineage="fictional-lineage",
                             level="private", owner_wishes="Fictional quiet conversation.",
                             at="2020-01-01")
        persona.configure_policy(self.home, mode="scoped", bind_scopes={"fixture-a": "fictional-cabin"})
        for host, scope in (("codex", "ordinary"), ("agy", "ordinary-agy")):
            self.assertEqual(register_binding(self.home, binding_id=scope, host=host,
                                              scope="fixture-a", auto_capture=host == "agy"),
                             {"status": "ready"})
        clock = [1000.0]
        with patch.object(local_engine, "monotonic", side_effect=lambda: clock[0]):
            runtime = EngineRuntime(self.home, program_digest=sha256(self.program.read_bytes()).hexdigest())
            self.addCleanup(runtime.close)
            pair = ("ordinary", "fictional-native")
            route = {"binding": pair[0], "host": "codex", "scope": "fixture-a", "day": "2020-01-10"}
            event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": pair[1]}
            request = {**route, "op": "session_start", "event": event}
            reply = runtime.dispatch(request)
            self.assertEqual(reply["persona"], {"status": "ready", "mounted": True, "mode": "scoped"})
            self.assertEqual(_navigation_reply("codex", "startup", reply),
                             harness_plugins.encode_startup("codex", reply["text"]))
            first = runtime._sessions[pair].client
            clock[0] += 301
            self.assertEqual(runtime.tick()["status"], "idle")
            self.assertNotIn(pair, runtime._sessions)
            persona.configure_policy(self.home, mode="off")
            renewed = runtime.dispatch(request)
            self.assertEqual(renewed["persona"], {"status": "unmounted", "mounted": False, "mode": "off"})
            self.assertIsNot(first, runtime._sessions[pair].client)
            self.assertEqual(runtime._sessions[pair].client.session.taint, "private")
            self.assertEqual(_navigation_reply("codex", "startup", renewed),
                             harness_plugins.encode_startup("codex", renewed["text"]))
            # Ordinary compaction retirement yields only the fixed navigation
            # reminder. It neither restores old authorization nor emits persona.
            compact = runtime.dispatch({**route, "op": "compact_start",
                                        "event": {**event, "source": "compact"}})
            self.assertNotIn("persona", compact)
            self.assertEqual(_navigation_reply("codex", "compact_start", compact),
                             harness_plugins.encode_startup("codex", compact["text"], compact=True))
            self.assertNotIn(pair, runtime._sessions)

            agy = {"binding": "ordinary-agy", "host": "agy", "scope": "fixture-a", "day": "2020-01-10"}
            native = "fictional-agy-conversation"
            summary = runtime.dispatch({**agy, "op": "session_start", "event": {
                "hookEventName": "SessionStart", "conversationId": native}})
            self.assertEqual(_navigation_reply("agy", "startup", summary),
                             harness_plugins.encode_startup("agy", summary["text"]))
            ordinary = runtime.dispatch({**agy, "op": "capture", "event": {
                "hookEventName": "PreInvocation", "conversationId": native, "invocationNum": 0,
                "lastUserInput": "Fictional AGY ordinary input."}})
            self.assertEqual(_capture_reply(ordinary),
                             {"status": "manual_required", "reason": "missing_native_turn_id"})
            self.assertEqual(runtime.dispatch({"op": "status"})["queue_depth"], 0)
            for muted in (True, False):
                self.assertEqual(runtime.dispatch({"op": "control", "action": "mute_capture",
                                                   "scope": "fixture-a", "muted": muted}),
                                 {"status": "ready"})
                self.assertIs(runtime.dispatch({"op": "status"})["capture_muted"], muted)

    def test_scheme_a_short_lived_retirement_is_unavailable(self):
        for packaged in (False, True):
            for verb in ("upgrade", "uninstall"):
                # Do not furnish or reconstruct a receipt; a new short-lived
                # process has none. Check only its fixed documented outcome.
                self.assertEqual(self.cli("plugin", verb, code=1, packaged=packaged),
                                 {"status": "unavailable", "reason": "in_process_receipt_required"})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_skill_map_static_preview_and_unwired_owner_receipt(self):
        self.initialize()
        self.guidance("skill", "add", "--name", "ordinary", "--scope", "fixture-a",
                      payload=skill("ordinary").encode("utf-8"))
        registry = self.home / "guidance" / "mappings.json"
        before = registry.read_bytes()
        refused = {"status": "unavailable", "reason": "owner_receipt_not_wired",
                   "owner_receipt_verified": False, "host_load_verified": False}
        heads = set()
        for packaged in (False, True):
            for mode, kind, target in (("directory", "skills", self.out/"skills"),
                                       ("directory", "rules", self.out/"rules"),
                                       ("antigravity", "skills", self.out/"skills.json")):
                options = ["--scope", "fixture-a", "--mode", mode, "--kind", kind,
                           "--target", target]
                preview = self.guidance("skill", "map", *options, "--preview", packaged=packaged)
                self.assertEqual(preview["status"], "preview")
                self.assertFalse(preview["owner_receipt_verified"])
                self.assertFalse(preview["host_load_verified"])
                self.assertEqual(preview["closure"]["scope"], "fixture-a")
                self.assertEqual(preview["closure"]["target"], str(target))
                self.assertEqual(preview["closure"]["mode"], mode)
                self.assertEqual(preview["closure"]["kind"], kind)
                self.assertIn("skills/ordinary/SKILL.md", preview["closure"]["files"])
                digest = preview["expected_closure"]
                heads.add(digest)
                for supplied in ([], ["--expected-closure", "0"*64]):
                    self.assertEqual(self.guidance("skill", "map", *options, *supplied,
                                                   code=1, packaged=packaged), {"status": "invalid"})
                self.assertEqual(self.guidance("skill", "map", *options, "--expected-closure", digest,
                                               code=1, packaged=packaged), refused)
        self.assertEqual(len(heads), 3)
        self.assertEqual(registry.read_bytes(), before)
        self.assertFalse(list(self.out.iterdir()))

    def test_skill_mapping_requires_explicit_appropriate_target(self):
        self.initialize()
        invalid = {"status": "invalid"}
        registry = self.home / "guidance" / "mappings.json"
        original = registry.read_bytes()
        for options in (("--target", self.out / "unused"), ("--kind", "rules"),
                        ("--mode", "directory"), ("--mode", "directory", "--target", "relative"),
                        ("--mode", "antigravity"), ("--mode", "antigravity", "--target", "skills.json"),
                        ("--mode", "antigravity", "--target", self.out / "wrong.json"),
                        ("--mode", "antigravity", "--target", self.out / "skills.json", "--kind", "rules")):
            with self.subTest(options=options):
                self.assertEqual(self.guidance("skill", "map", *options, code=1), invalid)
        self.assertEqual(self.guidance("skill", "map", "--mode", "plan")["status"], "preview")
        self.assertEqual(registry.read_bytes(), original)
        self.assertEqual(list(self.out.iterdir()), [])
        forged = subprocess.run([sys.executable, "-I", str(self.program), "skill", "map",
                                 "--home", str(self.home), "--mode", "antigravity",
                                 "--target", str(self.out / "skills.json"), "--verified-model", "fixture-model"],
                                cwd=self.lab, capture_output=True, timeout=60, check=False)
        self.assertEqual(forged.returncode, 2)
        self.assertIn(b"--verified-model", forged.stderr)
        self.assertFalse((self.out / "skills.json").exists())

    def test_skill_mapping_declines_unmanaged_targets(self):
        self.initialize()
        # Both conflicts use ordinary files/directories, never a physical link.
        directory = self.out / "already-present"
        directory.mkdir()
        marker = directory / "user.txt"
        marker.write_bytes(b"fixture")
        config = self.out / "skills.json"
        entry = self.guidance("skill", "map")["entry"]
        contents = json.dumps({"entries": [entry]}).encode("utf-8")
        config.write_bytes(contents)
        for mode, target in (("directory", directory), ("antigravity", config)):
            self.assertEqual(self.guidance("skill", "map", "--mode", mode, "--target", target, code=1),
                             {"status": "conflict"})
            self.assertEqual(self.guidance("skill", "unlink", "--target", target, code=1),
                             {"status": "conflict"})
        self.assertEqual(config.read_bytes(), contents)
        self.assertEqual(marker.read_bytes(), b"fixture")

    def test_antigravity_cli_capability_cannot_enter_static_mapping(self):
        self.initialize()
        self.guidance("skill", "add", "--name", "checker", "--kind", "capability",
                      "--satisfied-by", "fixture-model", payload=skill("checker").encode("utf-8"))
        self.assertEqual(self.guidance("skill", "map", "--mode", "plan")["entry"]["exclude"], [])
        before = (self.home / "guidance" / "mappings.json").read_bytes()
        for mode, kind, name in (("directory", "skills", "skills"), ("directory", "rules", "rules"),
                                 ("antigravity", "skills", "skills.json")):
            options = ["--mode", mode, "--kind", kind, "--target", self.out/name]
            self.assertEqual(self.guidance("skill", "map", *options, "--preview", code=1),
                             {"status": "invalid"})
            self.assertEqual(self.guidance("skill", "map", *options, "--expected-closure", "0"*64, code=1),
                             {"status": "invalid"})
        self.assertEqual((self.home / "guidance" / "mappings.json").read_bytes(), before)
        self.assertFalse(list(self.out.iterdir()))

    def test_antigravity_cli_existing_config_unlink_and_frozen_writes(self):
        from memorystrata import guidance_sync as sync
        self.initialize()
        original_skill = skill("ordinary").encode("utf-8")
        scope = ["--scope", "fixture-a"]
        self.guidance("skill", "add", *scope, "--name", "ordinary", payload=original_skill)
        root = self.home / "guidance"
        source = root / "scopes" / "fixture-a" / "skills"
        config = self.out / "skills.json"
        original = {"entries": [{"path": "fixture-user-skills"}], "enabled": True}
        entry = {"path": str(source), "exclude": []}
        # Model the OLD, already registered mapping on a plain synthetic JSON
        # file; not a new authorized mapping and not an owner receipt.
        published = sync._json_bytes({**original, "entries": [*original["entries"], entry]})
        config.write_bytes(published)
        record = {"kind": "antigravity", "target": str(config),
                  "parent": sync._identity(config.parent.stat(), parent=True),
                  "identity": sync._identity(config.stat()), "digest": sha256(published).hexdigest(),
                  "managed": [{"scope": "fixture-a", "entry": entry}]}
        with sync._lock(root) as registry:
            _, prior = sync._records(registry)
            sync._save_records(registry, [record], prior)
        before = (root / "mappings.json").read_bytes()
        # A matching pre-existing record does not supply a new owner receipt.
        options = ["--mode", "antigravity", "--target", config, *scope]
        preview = self.guidance("skill", "map", *options, "--preview")
        result = self.guidance("skill", "map", *options, "--expected-closure",
                               preview["expected_closure"], code=1)
        self.assertEqual(result["reason"], "owner_receipt_not_wired")
        self.assertEqual(self.guidance("skill", "add", *scope, "--name", "ordinary", payload=original_skill),
                         {"status": "unchanged"})
        for args, payload in ((["skill", "add", "--name", "new"], skill("new").encode("utf-8")),
                              (["skill", "remove", "--name", "ordinary"], b""),
                              (["rule", "set"], b"# Changed synthetic rule")):
            self.assertEqual(self.guidance(*args, *scope, payload=payload, code=1), {"status": "conflict"})
        self.assertEqual((root / "mappings.json").read_bytes(), before)
        self.assertEqual(config.read_bytes(), published)
        self.assertEqual((source / "ordinary" / "SKILL.md").read_bytes(), original_skill)
        self.assertEqual(self.guidance("skill", "unlink", "--target", config, packaged=True),
                         {"status": "unmapped"})
        self.assertEqual(json.loads(config.read_bytes()), original)
        self.assertEqual((source / "ordinary" / "SKILL.md").read_bytes(), original_skill)
        self.assertEqual(self.guidance("skill", "add", *scope, "--name", "new",
                                       payload=skill("new").encode("utf-8")), {"status": "added"})

    def test_inactive_hook_entry_has_no_native_output(self):
        # Ordinary fictional startup events in known dialects. No real
        # host source/endpoint, credential, capture or permission operation.
        startup = {"hook_event_name": "SessionStart", "source": "startup",
                   "session_id": "synthetic-conversation"}
        frames = {
            "agy": {"hookEventName": "SessionStart", "conversationId": "synthetic-conversation"},
            "codex": startup, "claude-code": startup,
        }
        for host, frame in frames.items():
            result = self.cli("hook-emit", "--host", host,
                              payload=json.dumps(frame).encode("utf-8"), code=1)
            self.assertEqual(result, {"status": "unavailable", "reason": "trusted_native_binding_required"})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_hook_normal_dialect_shapes_and_bounded_frame(self):
        input_frame = {"hookEventName": "PreInvocation", "conversationId": "synthetic-conversation",
                       "invocationNum": 0, "lastUserInput": "普通合成输入"}
        for frame, reason in ((input_frame, "trusted_native_binding_required"),
                              ({**input_frame, "invocationNum": 1}, "native_event_ignored")):
            result = self.cli("hook-emit", "--host", "agy",
                              payload=json.dumps(frame, ensure_ascii=False).encode("utf-8"), code=1)
            self.assertEqual(result, {"status": "unavailable", "reason": reason})
        # Unrecognized ordinary layout and oversized ordinary fixture are
        # input validation only, not an attempted capture or authority test.
        self.assertEqual(self.cli("hook-emit", "--host", "codex", payload=b"{}", code=1),
                         {"status": "invalid"})
        self.assertEqual(self.cli("hook-emit", "--host", "agy", payload=b"f" * (128 * 1024 + 1), code=1),
                         {"status": "invalid"})
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_engine_and_bound_hook_help_on_source_and_portable_entry(self):
        # The new registered commands are actual CLI entry points. Help
        # exercises parsing without opening a vault, starting a server,
        # constructing credentials, or running a native host.
        for prefix, cwd in (([sys.executable, "-B", "-m", "memorystrata"], ROOT),
                            ([sys.executable, "-I", str(self.program)], self.lab)):
            for words, expected in (
                (["engine", "--help"], ("start", "status", "stop", "mute", "unmute")),
                (["engine", "mute", "--help"], ("--home", "--scope")),
                (["hook-emit", "--help"], ("--host", "--home", "--binding-id", "--scope")),
            ):
                result = subprocess.run(prefix + words, capture_output=True, cwd=cwd,
                                        timeout=60, check=False)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stderr, b"")
                for fragment in expected:
                    self.assertIn(fragment.encode(), result.stdout)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(list(self.out.iterdir()), [])

    def test_ordinary_navigation_formatter_for_three_dialects(self):
        # Pure formatter contract, not an engine or simulated receipt:
        # the source data is an explicitly ordinary fictional navigation line.
        from memorystrata.engine_cli import _capture_reply, _navigation_reply
        from memorystrata.wire import encode
        text = "合成导航：先核验实际记忆；不将摘要视为已确认。"
        projection = {"status": "selected", "navigation_only": True,
                      "text": text, "lines": 1, "bytes": len(text.encode("utf-8")),
                      "truncated": False}
        for target in ("agy", "codex", "claude-code"):
            for kind in ("startup", "compact_start"):
                message = _navigation_reply(target, kind, projection)
                if target == "agy":
                    content = message["injectSteps"][0]["systemMessage"]["systemMessage"]
                else:
                    self.assertEqual(message["hookSpecificOutput"]["hookEventName"], "SessionStart")
                    content = message["hookSpecificOutput"]["additionalContext"]
                self.assertIn(text, content)
                self.assertIn("verify", content)
                if kind == "compact_start":
                    self.assertIn("After compaction", content)
                self.assertLessEqual(len(encode(message)) + 1, 8192)
        self.assertEqual(_capture_reply({"status": "manual_required", "reason": "missing_native_turn_id"}),
                         {"status": "manual_required", "reason": "missing_native_turn_id"})
        self.assertEqual(_capture_reply({"status": "manual_required", "reason": "compaction_revalidation_required"}),
                         {"status": "manual_required", "reason": "compaction_revalidation_required"})
        self.assertEqual(_navigation_reply("codex", "startup", {"status": "ready"}), {"status": "ready"})

    def test_session_refresh_required_is_a_fixed_non_injecting_state(self):
        # Pure reply-formatting contract only, not an engine fixture or
        # evidence that expiration, rebind, authorization or a write ran.
        from memorystrata.engine_cli import (_SERVICE_STATES, _capture_reply,
                                             _engine_status, _navigation_reply)
        state = {"status": "session_refresh_required"}
        self.assertIn(state["status"], _SERVICE_STATES)
        for reply in (state, {**state, "reason": "ordinary diagnostic fixture",
                              "text": "ordinary non-navigation fixture"}):
            self.assertEqual(_engine_status(reply), state)
            self.assertEqual(_capture_reply(reply), state)
            for host in ("agy", "codex", "claude-code"):
                for kind in ("startup", "compact_start"):
                    self.assertEqual(_navigation_reply(host, kind, reply), state)

    def test_actual_portable_cli_from_outside_source_tree(self):
        self.assertEqual(self.initialize(packaged=True), {"status": "ready"})
        added = self.guidance("skill", "add", "--name", "ordinary",
                              payload=skill("ordinary").encode("utf-8"), packaged=True)
        self.assertEqual(added, {"status": "added"})
        self.assertEqual([s["name"] for s in self.guidance("skill", "list", packaged=True)["skills"]],
                         ["ordinary"])
        self.assertEqual(self.guidance("rule", "set", payload=b"# Fictional rule\n", packaged=True),
                         {"status": "updated"})
        self.assertEqual(self.guidance("rule", "read", packaged=True)["text"], "# Fictional rule\n")
        self.assertEqual(self.plugin("plan", packaged=True)["status"], "preview")
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
