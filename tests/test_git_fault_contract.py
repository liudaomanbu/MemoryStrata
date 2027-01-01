"""Ordinary synthetic process failures and verified readback; no real IPC or hosts."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata import authority, demo, engine_cli, git_bridge
from memorystrata.access import Broker
from memorystrata.client import Client
from memorystrata.git_bridge import GitProcessError
from memorystrata.intake import intake
from memorystrata.journal import Journal, reconstruct, stable
from memorystrata.local_engine import LocalEngineCore
from memorystrata.transport import RPC, serve
from memorystrata.wire import Invalid, Reuse, Stale
from memorystrata.workspace import Workspace, default_config

DAY = "2032-01-01"
UNAVAILABLE = {"status": "unavailable"}
DENIED = {"status": "denied"}
ORIGINAL = "Fictional blue tiles."
SENTINEL = "fictional process diagnostic"


def interruption():
    return GitProcessError("update-ref", returncode=0xC000013A)


def capture(uid="ordinary-capture", text=ORIGINAL):
    return {"action": "capture", "id": uid, "text": text}


def suggest(uid="ordinary-suggestion"):
    return {"action": "suggest", "id": uid, "anchor": "floor.color",
            "day": DAY, "text": ORIGINAL, "value": "blue", "grade": "direct"}


class GitProcessTests(unittest.TestCase):
    def test_windows_only_creationflags_preserve_original_arguments(self):
        # Replace only the module's platform/environment observation; never
        # invoke a process or mutate the interpreter's actual os.name.
        common = {"environ": {"PATH": "fixture-bin", "OTHER": "ignored"},
                  "devnull": "fixture-null"}
        calls = {}
        for platform in ("posix", "nt"):
            with (
                patch.object(git_bridge, "os", SimpleNamespace(name=platform, **common)),
                patch.object(git_bridge.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
                patch.object(git_bridge.subprocess, "run",
                             return_value=SimpleNamespace(stdout=b"fixture-result")) as run,
            ):
                self.assertEqual(git_bridge._git("fixture", "init", "--quiet", init=True,
                                                  data=b"fixture-data", index="fictional-index",
                                                  cwd="fixture-cwd"), b"fixture-result")
                run.assert_called_once()
                calls[platform] = run.call_args
        self.assertEqual(calls["posix"].args, calls["nt"].args)
        self.assertEqual(calls["posix"].kwargs, {
            "input": b"fixture-data",
            "env": {"PATH": "fixture-bin", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": "fixture-null", "GIT_ATTR_NOSYSTEM": "1",
                    "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
                    "GIT_INDEX_FILE": "fictional-index"},
            "capture_output": True, "check": True, "timeout": 60, "cwd": "fixture-cwd",
        })
        self.assertEqual(calls["nt"].kwargs,
                         {**calls["posix"].kwargs, "creationflags": 0x08000000})

    def test_known_process_failures_have_fixed_diagnostics(self):
        for operation, error, expected in (
            ("update-ref", subprocess.CalledProcessError(
                0xC000013A, [SENTINEL], output=SENTINEL.encode(), stderr=SENTINEL.encode()),
             ("update-ref", 0xC000013A, False)),
            ("archive", subprocess.TimeoutExpired([SENTINEL], 60, output=SENTINEL.encode()),
             ("archive", None, True)),
            ("init", FileNotFoundError(SENTINEL), ("init", None, False)),
            (SENTINEL, subprocess.CalledProcessError(-7, [SENTINEL]), ("unknown", -7, False)),
        ):
            with self.subTest(kind=type(error).__name__), patch.object(
                    git_bridge.subprocess, "run", side_effect=error) as run:
                try:
                    git_bridge._git("fictional", operation, init=True)
                except GitProcessError as fault:
                    self.assertIsInstance(fault, Invalid)
                    self.assertEqual((fault.operation, fault.returncode, fault.timed_out), expected)
                    self.assertEqual(str(fault), "Git process unavailable; outcome unknown")
                    self.assertTrue(fault.__suppress_context__)
                    self.assertNotIn(SENTINEL, "".join(traceback.format_exception(fault)))
                    run.assert_called_once()
                else:
                    self.fail("Git failure was swallowed")

    def test_unknown_or_ordinary_os_error_is_not_fabricated_process_code(self):
        self.assertIsNone(GitProcessError("archive", returncode=True).returncode)
        self.assertIsNone(GitProcessError("archive", returncode=9, timed_out=True).returncode)
        # A generic ordinary OSError, unlike the explicit process failures,
        # is not reclassified by the wrapper.
        with patch.object(git_bridge.subprocess, "run", side_effect=OSError(SENTINEL)):
            with self.assertRaises(OSError):
                git_bridge._git("fictional", "init", init=True)


class JournalReadbackTests(unittest.TestCase):
    @staticmethod
    def _event(uid, text=ORIGINAL):
        return {"id": uid, "op": "capture", "scope": "unit",
                "at": "2032-01-01T00:00:00Z",
                "data": {"origin": "fictional", "edition": "v1",
                         "text": text, "targets": []}}

    def test_mocked_readback_different_event_or_conflicting_content(self):
        # Two independently reconstructed ordinary snapshots, not real
        # concurrent writers or an injected untrusted identity.
        target = self._event("wanted")
        before, _, _ = reconstruct("private", [])
        for winner, expected in (
            (self._event("other"), Stale),
            (self._event("wanted", "Fictional different content."), Reuse),
        ):
            after, _, _ = reconstruct("private", [winner])
            with (
                self.subTest(expected=expected.__name__),
                patch.object(git_bridge, "pinned_snapshot",
                             side_effect=[("a"*40, before), ("b"*40, after)]) as read,
                patch.object(git_bridge, "_publish_git", side_effect=interruption()) as publish,
            ):
                with self.assertRaises(expected):
                    Journal(Path("ordinary-fixture.git")).commit([target], expected=0)
                self.assertEqual(read.call_count, 2)
                publish.assert_called_once()

    def test_owner_authority_reads_back_same_mutation_without_repeating(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ordinary.git"
            authority.initialize(path)
            original = git_bridge.pinned_git(path)
            request = demo.fixture()[0]
            with patch.object(git_bridge, "_publish_git", side_effect=interruption()) as publish:
                with self.assertRaises(GitProcessError):
                    authority.commit(path, request)
                publish.assert_called_once()
            self.assertEqual(git_bridge.pinned_git(path), original)
            write = git_bridge._publish_git

            def published_then_interrupted(*args, **kwargs):
                write(*args, **kwargs)
                raise interruption()

            with patch.object(git_bridge, "_publish_git", side_effect=published_then_interrupted) as publish:
                acknowledged = authority.commit(path, request)
                publish.assert_called_once()
            self.assertNotEqual(git_bridge.pinned_git(path)[0], original[0])
            _, verified = authority.load(path)
            self.assertEqual(verified.matches(request), acknowledged)
            self.assertEqual(verified.version, 1)


class OrdinaryStorageContractTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root / "vault", default_config("unit"))
        self.c = Client(self.w, "unit")
        self.addCleanup(self.c.close)
        self.gate = self.c.gate
        self.store = self.gate.stores["private"]

    def test_capture_and_assess_classify_only_git_process_failure(self):
        source = self.gate.collect(self.c.session, "unit", "fixture-original",
                                   ORIGINAL, targets=["floor.color"])
        self.assertEqual(source["status"], "received")
        assessment = {"receipt": source["receipt"], "outcome": "ok",
                      "claims": [{"id": "fixture-claim", "anchor": "floor.color",
                                  "when": DAY, "fragment": ORIGINAL,
                                  "grade": "direct", "value": "blue"}]}
        before = git_bridge.pinned_snapshot(self.store.path)
        for fault, expected in (
            (interruption(), UNAVAILABLE),
            (GitProcessError("archive", timed_out=True), UNAVAILABLE),
            (Invalid(SENTINEL), DENIED),
            (OSError(SENTINEL), DENIED),
            (ValueError(SENTINEL), DENIED),
        ):
            # Ordinary current approved scope and valid request; inject only
            # an implementation failure where the original authority would write.
            with self.subTest(fault=type(fault).__name__):
                with patch.object(self.gate, "_commit", side_effect=fault) as commit:
                    self.assertEqual(self.gate.collect(
                        self.c.session, "unit", "another-input", ORIGINAL), expected)
                    commit.assert_called_once()
                with patch.object(self.gate, "_commit", side_effect=fault) as commit:
                    self.assertEqual(self.gate.assess(
                        self.c.session, "unit", "private", "fixture-assess", assessment), expected)
                    commit.assert_called_once()
        self.assertEqual(git_bridge.pinned_snapshot(self.store.path), before)

    def test_failed_before_ref_and_timeout_return_unknown_without_replay(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        for fault in (interruption(), GitProcessError("update-ref", timed_out=True)):
            with self.subTest(timeout=fault.timed_out), patch.object(
                    git_bridge, "_publish_git", side_effect=fault) as publish:
                self.assertEqual(self.c.call(capture()), UNAVAILABLE)
                publish.assert_called_once()
            # In this controlled fixture the real authority read establishes
            # no published change. The public status alone does not imply it.
            self.assertEqual(git_bridge.pinned_snapshot(self.store.path), before)

    def test_lost_response_after_real_swap_verifies_same_original_once(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        write = git_bridge._publish_git

        def published_then_interrupted(*args, **kwargs):
            write(*args, **kwargs)
            raise interruption()

        with patch.object(git_bridge, "_publish_git", side_effect=published_then_interrupted) as publish:
            received = self.c.call(capture())
            publish.assert_called_once()
        self.assertEqual(received["status"], "received")
        self.assertNotEqual(git_bridge.pinned_snapshot(self.store.path)[0], before[0])
        book = self.store.read()
        self.assertEqual(book.version, 1)
        self.assertEqual(book.raw[received["receipt"]]["text"], ORIGINAL)
        self.assertEqual(len(book.raw), 1)

    def test_readback_failure_unknown_write_is_not_retried(self):
        before = git_bridge.pinned_snapshot(self.store.path)
        with (
            patch.object(git_bridge, "_publish_git", side_effect=interruption()) as publish,
            patch.object(git_bridge, "pinned_snapshot",
                         side_effect=[before, GitProcessError("archive", timed_out=True)]) as read,
        ):
            self.assertEqual(self.c.call(capture()), UNAVAILABLE)
            publish.assert_called_once()
            self.assertEqual(read.call_count, 2)
        # No assumption about actual publication is made by the error path.
        # Here an explicit ordinary read of the fixture happens after the mock.
        self.assertEqual(git_bridge.pinned_snapshot(self.store.path), before)

    def test_suggest_never_assesses_unreceived_or_missing_receipt(self):
        for result, expected in ((UNAVAILABLE, UNAVAILABLE), (DENIED, DENIED),
                                 ({"status": "received"}, DENIED),
                                 ({"status": "received", "receipt": ""}, DENIED),
                                 ({"status": "received", "receipt": "r-incomplete"}, DENIED)):
            with (
                self.subTest(result=result),
                patch.object(self.gate, "collect", return_value=result) as collect,
                patch.object(self.gate, "assess") as assess,
            ):
                self.assertEqual(self.c.call(suggest()), expected)
                collect.assert_called_once()
                assess.assert_not_called()

    def test_ordinary_suggest_still_returns_real_assessed(self):
        before = self.store.read().version
        reply = self.c.call(suggest())
        self.assertEqual(reply["status"], "assessed")
        book = self.store.read()
        self.assertEqual(book.version, before + 2)
        self.assertEqual(book.raw[reply["receipt"]]["text"], ORIGINAL)

    def test_suggest_assessment_fault_retains_unknown_not_assessed(self):
        before = self.store.read().version
        # Real original receipt under the ordinary authority, then a mocked
        # assessment failure. Never invent a new receipt or repeat either call.
        with (
            patch.object(self.gate, "collect", wraps=self.gate.collect) as collect,
            patch.object(self.gate, "assess", return_value=UNAVAILABLE) as assess,
        ):
            self.assertEqual(self.c.call(suggest()), UNAVAILABLE)
            collect.assert_called_once()
            assess.assert_called_once()
        book = self.store.read()
        self.assertEqual(book.version, before + 1)
        self.assertEqual([item["text"] for item in book.raw.values()], [ORIGINAL])

    def test_queue_fault_is_terminal_unknown_without_receipt_or_repeat(self):
        core = LocalEngineCore(self.w)
        self.addCleanup(core.close)
        client = Client(self.w, "unit")
        bound = core.bind(client)
        for uid, fault in (("first-fault", None), ("second-fault", interruption())):
            ticket, queued = core.submit_capture(bound, uid, ORIGINAL)
            self.assertEqual(queued, {"status": "queued"})
            mode = {"return_value": UNAVAILABLE} if fault is None else {"side_effect": fault}
            with patch.object(client, "call", **mode) as send:
                self.assertEqual(core.tick(), {"status": "capture_dispatched", "outcome": "unavailable"})
                self.assertEqual(core.result(bound, ticket), UNAVAILABLE)
                self.assertEqual(core.tick(), {"status": "idle"})
                send.assert_called_once()
        self.assertEqual(self.store.read().version, 0)

    def test_mcp_and_jsonl_capture_or_suggest_expose_fixed_unavailable(self):
        rpc = RPC(self.c)
        rpc.call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-11-25"}})
        rpc.call({"jsonrpc": "2.0", "method": "notifications/initialized"})
        for i, action in enumerate((capture(), suggest()), start=2):
            params = {"name": "memory_" + action["action"],
                      "arguments": {k: v for k, v in action.items() if k != "action"}}
            with (
                patch.object(self.gate, "collect", return_value=UNAVAILABLE) as collect,
                patch.object(self.gate, "assess") as assess,
            ):
                got = rpc.call({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                "params": params})["result"]
                self.assertTrue(got["isError"])
                self.assertEqual(json.loads(got["content"][0]["text"]), UNAVAILABLE)
                collect.assert_called_once()
                assess.assert_not_called()
        # Real JSONL loop with ordinary synthetic input/output, no transport.
        other = Client(self.w, "unit")
        incoming = BytesIO(b"".join(stable(item) + b"\n" for item in (capture(), suggest())))
        output = BytesIO()
        with (
            patch.object(other.gate, "collect", return_value=UNAVAILABLE) as collect,
            patch.object(other.gate, "assess") as assess,
        ):
            serve(other, incoming, output)
            self.assertEqual([json.loads(line) for line in output.getvalue().splitlines()],
                             [UNAVAILABLE, UNAVAILABLE])
            self.assertEqual(collect.call_count, 2)
            assess.assert_not_called()

    def test_registered_hook_unavailable_is_nonzero_without_retry(self):
        from memorystrata.engine_service import register_binding
        register_binding(self.w.root, binding_id="fixture-binding", host="codex",
                         scope="unit", auto_capture=True)
        args = SimpleNamespace(command="hook-emit", host="codex", home=self.w.root,
                               binding_id="fixture-binding", scope="unit")
        frame = {"hook_event_name": "UserPromptSubmit", "session_id": "fictional-session",
                 "turn_id": "fictional-turn", "prompt": ORIGINAL}
        output, errors = BytesIO(), BytesIO()
        # The already registered ordinary preflight is real. Only the reply
        # to the single business RPC is substituted; no actual connection.
        with patch.object(engine_cli, "_request", return_value=UNAVAILABLE) as send:
            code = engine_cli.run_cli(args, stream=BytesIO(stable(frame)), output=output,
                                      errors=errors)
            send.assert_called_once()
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue(), b"")
        self.assertEqual(errors.getvalue(), b'{"status":"unavailable"}\n')

    def test_intake_cli_distinguishes_unknown_storage_from_refusal(self):
        from memorystrata.__main__ import main
        source = self.root / "ordinary.txt"
        source.write_text(ORIGINAL, encoding="utf-8")
        plan = intake(self.w, "unit", path=source, external="fixture-intake")
        argv = ["project", "intake", "--home", str(self.w.root), "--scope", "unit",
                "--id", "fixture-intake", "--file", str(source), "--approve", plan["approve"]]
        for result, message in (
            (UNAVAILABLE, "memorystrata: storage unavailable; outcome unknown\n"),
            (DENIED, "memorystrata: source identity reused or intake refused\n"),
        ):
            stdout, stderr = StringIO(), StringIO()
            with (
                self.subTest(result=result),
                patch.object(Broker, "collect", autospec=True, return_value=result) as collect,
                redirect_stdout(stdout), redirect_stderr(stderr),
            ):
                self.assertEqual(main(argv), 1)
                collect.assert_called_once()
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), message)
