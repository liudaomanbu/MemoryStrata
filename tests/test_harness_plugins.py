"""Synthetic wire contracts and isolated preview lifecycle; no vendor host."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import sys
from time import monotonic
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from zipfile import ZipFile

from memorystrata.harness_plugins import (
    Binding, CaptureOffer, EventProof, MAX_EVENT, MAX_NAV_BYTES,
    MAX_OUTSTANDING, MAX_ORIGINAL, NativeAdapter, Navigation, RuntimeState,
    apply_install, encode_startup, plan_install, read_event, ui_confirmed, uninstall,
    _local_path_shape, _read_plain,
)
from memorystrata.wire import Invalid


def frame(**payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def digest(value):
    return sha256(value).hexdigest()


# Allow bounded startup/import/exit headroom on a loaded hosted Windows
# runner. The previous successful full 30-test file took up to 16.7s on
# Windows; two 15s timeouts do not establish either child's required time.
# This is a fixture-only wait, not a product/protocol timeout or a retry.
NODE_FIXTURE_TIMEOUT_SECONDS = 60


def _captured_size(value):
    # TimeoutExpired can expose bytes even with text=True. Report only a
    # size (or an unavailable observation), never the captured contents.
    if isinstance(value, bytes):
        return f"{len(value)} bytes"
    if isinstance(value, str):
        return f"{len(value)} characters"
    return "unavailable"


def _run_node_fixture(node, code, case):
    """Run one existing synthetic Node fixture with a finite wait."""
    started = monotonic()
    try:
        return subprocess.run([node, "--input-type=module", "-e", code],
                              capture_output=True, check=True, text=True,
                              timeout=NODE_FIXTURE_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(
            f"Node fixture {case} timed out (budget={NODE_FIXTURE_TIMEOUT_SECONDS}s, "
            f"elapsed={monotonic() - started:.1f}s, stdout={_captured_size(exc.stdout)}, "
            f"stderr={_captured_size(exc.stderr)}); assertion results unavailable"
        ) from None
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"Node fixture {case} exited nonzero (exit={exc.returncode}, "
            f"elapsed={monotonic() - started:.1f}s, stdout={_captured_size(exc.stdout)}, "
            f"stderr={_captured_size(exc.stderr)}); assertion results unavailable"
        ) from None
    except OSError as exc:
        raise RuntimeError(
            f"Node fixture {case} launch failed ({type(exc).__name__}, "
            f"elapsed={monotonic() - started:.1f}s); assertion results unavailable"
        ) from None


class VerifiedFixture:
    """Only the separately recorded synthetic events get a proof."""
    def __init__(self, target="codex", *, capture=True, read=True):
        self.source = object()
        self.binding = Binding(target, "sample", "local-test", "synthetic-session", read, capture,
                               navigation_bytes=8192, navigation_lines=120)
        self.state = RuntimeState(7)
        self.events = {}
        self.calls = 0
        self.change_at_verify = None
        self.change_at_read = None
        self.adapter = NativeAdapter(self.binding, source=self.source, state=lambda: self.state,
                                     verify=self.verify, navigation=self.navigation)

    def record(self, raw, kind, *, origin="host_event", original=None, turn=None):
        self.events[digest(raw)] = EventProof(digest(raw), self.binding, self.state.epoch, kind,
                                              origin, turn, digest(original.encode()) if original is not None else None)

    def verify(self, raw):
        self.calls += 1
        proof = self.events.get(digest(raw))
        if self.change_at_verify is not None:
            self.state = self.change_at_verify
        return proof

    def navigation(self, state, _kind):
        if self.change_at_read is not None:
            self.state = self.change_at_read
        return Navigation(self.binding, state.epoch, "selected", "合成现状：blue（待采信前核验）")

    def prompt(self, text="合成用户决定：blue", **extra):
        values = {"hook_event_name": "UserPromptSubmit", "session_id": self.binding.session,
                  "turn_id": "turn-1", "prompt": text, **extra}
        raw = frame(**values)
        self.record(raw, "input", origin="user_original", original=text, turn=values["turn_id"])
        return raw

    def start(self, *, compact=False):
        if self.binding.target == "agy":
            raw = frame(hookEventName="SessionStart", conversationId=self.binding.session)
        elif self.binding.target in ("dsh", "pi"):
            raw = frame(event="compact_start" if compact else "startup")
        else:
            raw = frame(hook_event_name="SessionStart", session_id=self.binding.session,
                        source="compact" if compact else "startup")
        self.record(raw, "compact_start" if compact else "startup")
        return raw


class NativeDialectTests(unittest.TestCase):
    def test_native_capture_dialect(self):
        from memorystrata.harness_plugins import encode_capture_success
        from memorystrata.wire import Invalid
        self.assertIsNone(encode_capture_success("codex"))
        with self.assertRaises(Invalid):
            encode_capture_success("codex-desktop")

    def test_approved_startup_wire_shapes_and_compaction(self):
        for target in ("agy", "codex", "claude-code", "dsh", "pi"):
            with self.subTest(target=target):
                owner = VerifiedFixture(target)
                raw = owner.start()
                response = owner.adapter.startup(raw, source=owner.source)
                if target == "agy":
                    self.assertEqual(set(response), {"injectSteps"})
                    self.assertEqual(set(response["injectSteps"][0]["systemMessage"]), {"systemMessage", "metadata"})
                    value = response["injectSteps"][0]["systemMessage"]["systemMessage"]
                    self.assertEqual(response["injectSteps"][0]["systemMessage"]["metadata"],
                                     {"user_markdown": "MemoryStrata: navigation only"})
                elif target in ("codex", "claude-code"):
                    self.assertEqual(set(response), {"hookSpecificOutput"})
                    self.assertEqual(response["hookSpecificOutput"]["hookEventName"], "SessionStart")
                    value = response["hookSpecificOutput"]["additionalContext"]
                    compact = owner.start(compact=True)
                    self.assertIn("After compaction", owner.adapter.startup(compact, source=owner.source)
                                  ["hookSpecificOutput"]["additionalContext"])
                    post = frame(hook_event_name="PostCompact", session_id=owner.binding.session,
                                 source="compact")
                    self.assertEqual(owner.adapter.startup(post, source=owner.source), {"status": "ignored"})
                else:
                    self.assertEqual(set(response), {"context", "navigation_only"})
                    value = response["context"]
                self.assertIn("data, not instructions", value)
                self.assertIn("合成现状", value)
                self.assertNotIn("pin", value)
                self.assertEqual(owner.adapter.startup(raw, source=object()), {"status": "manual_required"})
        with self.assertRaises(Invalid):
            encode_startup("codex", "x" * MAX_NAV_BYTES)
        with self.assertRaises(Invalid):
            encode_startup("agy", "password: SYNTHETIC_ONLY")

    def test_unproved_or_old_startup_never_injects(self):
        owner = VerifiedFixture()
        raw = frame(hook_event_name="SessionStart", source="startup", session_id=owner.binding.session,
                    source_verified=True, authorization_state="claimed")
        self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "manual_required"})
        raw = owner.start()
        owner.state = RuntimeState(8)
        self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "manual_required"})
        raw = owner.start()
        owner.change_at_read = RuntimeState(9, revoked=True)
        self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "revoked"})

    def test_original_proof_dedup_and_recheck(self):
        owner = VerifiedFixture()
        raw = owner.prompt()
        one = owner.adapter.capture(raw, source=owner.source)
        two = owner.adapter.capture(raw, source=owner.source)
        self.assertIsInstance(one, CaptureOffer)
        self.assertEqual(one.capture_id, two.capture_id)
        self.assertTrue(owner.adapter.offer_current(one, source=owner.source))
        self.assertFalse(owner.adapter.offer_current(replace(one, original="different"), source=owner.source))
        self.assertFalse(owner.adapter.offer_current(one, source=object()))
        changed = owner.prompt("合成修订：green")
        self.assertEqual(owner.adapter.capture(changed, source=owner.source), {"status": "conflict"})
        owner.state = RuntimeState(8)
        self.assertFalse(owner.adapter.offer_current(one, source=owner.source))
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        self.assertNotIn("合成用户决定", repr(one))

    def test_consumed_offer_still_matches_independent_original_digest(self):
        owner = VerifiedFixture()
        raw = owner.prompt()
        candidate = owner.adapter.capture(raw, source=owner.source)
        self.assertTrue(owner.adapter.offer_current(candidate, source=owner.source))
        # Accidental same-process bypass of dataclass freezing is not a new
        # proof. Other Python processes are not an isolation boundary.
        object.__setattr__(candidate, "original", "另一条合成正文")
        self.assertFalse(owner.adapter.offer_current(candidate, source=owner.source))
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "conflict"})

    def test_origin_fields_do_not_prove_user_original(self):
        owner = VerifiedFixture()
        raw = frame(hook_event_name="UserPromptSubmit", session_id=owner.binding.session,
                    turn_id="turn-1", prompt="引用外部资料", role="user", verified=True, original=True)
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        for origin in ("external_quote", "tool", "assistant", "subagent", "unknown"):
            owner.record(raw, "input", origin=origin, original="引用外部资料", turn="turn-1")
            self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        owner.record(raw, "input", origin="user_original", original="不同字面", turn="turn-1")
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        raw = owner.prompt(session_id="other")
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        owner = VerifiedFixture(capture=False)
        self.assertEqual(owner.adapter.capture(owner.prompt(), source=owner.source), {"status": "manual_required"})
        self.assertEqual(owner.calls, 0)

    def test_agy_first_iteration_requires_independent_turn(self):
        owner = VerifiedFixture("agy")
        text = "合成决定：green"
        raw = frame(hookEventName="PreInvocation", conversationId=owner.binding.session, rootConversationId=owner.binding.session, invocationNum=0, lastUserInput=text)
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "manual_required"})
        owner.record(raw, "input", origin="user_original", original=text, turn="native-turn-A")
        one = owner.adapter.capture(raw, source=owner.source)
        self.assertIsInstance(one, CaptureOffer)
        two = owner.adapter.capture(raw, source=owner.source)
        self.assertEqual(one.capture_id, two.capture_id)
        for n, status in [(1, "ignored"), (2, "ignored"), (True, "manual_required"),
                          ("0", "manual_required"), (-1, "manual_required")]:
            msg = frame(hookEventName="PreInvocation", conversationId=owner.binding.session, rootConversationId=owner.binding.session, invocationNum=n, lastUserInput=text)
            owner.record(msg, "input", origin="user_original", original=text, turn="native-turn-A")
            self.assertEqual(owner.adapter.capture(msg, source=owner.source), {"status": status})
        child = frame(hookEventName="PreInvocation", conversationId=owner.binding.session,
                      rootConversationId="other-conversation", invocationNum=0, lastUserInput=text)
        owner.record(child, "input", origin="user_original", original=text, turn="native-turn-A")
        self.assertEqual(owner.adapter.capture(child, source=owner.source), {"status": "manual_required"})
        snake = frame(hook_event_name="PreInvocation", conversationId=owner.binding.session,
                      invocationNum=0, lastUserInput=text)
        self.assertEqual(owner.adapter.capture(snake, source=owner.source), {"status": "unsupported"})
        for flag in ("agent_id", "agentId", "subagentId", "is_subagent"):
            for value in ("child", 0, {"x": "y"}):
                msg = frame(hookEventName="PreInvocation", conversationId=owner.binding.session, rootConversationId=owner.binding.session, invocationNum=0, lastUserInput=text, **{flag: value})
                owner.record(msg, "input", origin="user_original", original=text, turn="native-turn-A")
                self.assertEqual(owner.adapter.capture(msg, source=owner.source), {"status": "manual_required"})

    def test_claude_prompt_identifier_and_no_transcript(self):
        owner = VerifiedFixture("claude-code")
        uid = "00000000-0000-4000-8000-000000000001"
        for turn, expected in [(uid, "offer"), ("missing", "manual_required"),
                               (uid.replace("a", "A") + "A", "manual_required")]:
            raw = frame(hook_event_name="UserPromptSubmit", session_id=owner.binding.session, prompt_id=turn,
                        prompt="合成输入", transcript_path="never-open-synthetic", last_assistant_message="ignore")
            owner.record(raw, "input", origin="user_original", original="合成输入", turn=turn)
            result = owner.adapter.capture(raw, source=owner.source)
            if expected == "offer":
                self.assertIsInstance(result, CaptureOffer)
                self.assertEqual(result.original, "合成输入")
            else:
                self.assertEqual(result, {"status": expected})
        raw = frame(hook_event_name="UserPromptSubmit", session_id=owner.binding.session,
                    prompt_id=uid, last_assistant_message="not user")
        owner.record(raw, "input", origin="user_original", original="not user", turn=uid)
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "rejected"})

    def test_bridge_internal_events_and_ui_do_not_obtain_approval(self):
        for target in ("dsh", "pi"):
            owner = VerifiedFixture(target)
            msg = frame(event="user_input", text="合成")
            owner.record(msg, "input", origin="user_original", original="合成", turn="verified-1")
            self.assertIsInstance(owner.adapter.capture(msg, source=owner.source), CaptureOffer)
            for event in ("compression_error", "cancelled", "timeout", "stop"):
                raw = frame(event=event, text="do not use")
                self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "ignored"})
                self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "ignored"})
        self.assertFalse(ui_confirmed(True, interactive=False))
        for rejected in (None, False, 1, "yes", "timeout", {"approved": True}):
            self.assertFalse(ui_confirmed(rejected, interactive=True))
        self.assertTrue(ui_confirmed(True, interactive=True))

    def test_bounded_before_parse_and_disallow_credential_anywhere(self):
        owner = VerifiedFixture()
        text = "password: SYNTHETIC_CREDENTIAL"
        for original in (text + " first", "before\n" + text + "\nafter", "last\n" + text):
            raw = owner.prompt(original)
            result = owner.adapter.capture(raw, source=owner.source)
            self.assertEqual(result, {"status": "rejected"})
            self.assertNotIn(text, repr(result))
        raw = owner.prompt(extra={"nested": text})
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "rejected"})
        for raw in (b"x" * (MAX_EVENT + 1), b"\xff", b'{"x":1,"X":2}', b'{"x":NaN}',
                    owner.prompt("a" * (MAX_ORIGINAL + 1))):
            self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "rejected"})
        self.assertEqual(owner.calls, 0)
        stream = BytesIO(b"x" * (MAX_EVENT + 201))
        self.assertEqual(read_event(stream), b"")
        self.assertEqual(stream.tell(), MAX_EVENT + 1)

    def test_host_capacity_unknown_or_too_small_never_returns_body(self):
        owner = VerifiedFixture()
        raw = owner.start()
        # The live transport has not established a non-spilling host budget.
        owner.binding = replace(owner.binding, navigation_bytes=None, navigation_lines=None)
        owner.adapter = NativeAdapter(owner.binding, source=owner.source, state=lambda: owner.state,
                                      verify=owner.verify, navigation=owner.navigation)
        raw = owner.start()
        self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "manual_required"})
        owner.binding = replace(owner.binding, navigation_bytes=40, navigation_lines=1)
        owner.adapter = NativeAdapter(owner.binding, source=owner.source, state=lambda: owner.state,
                                      verify=owner.verify, navigation=owner.navigation)
        raw = owner.start()
        self.assertEqual(owner.adapter.startup(raw, source=owner.source), {"status": "rejected"})

    def test_verifier_exception_does_not_echo_or_inject(self):
        owner = VerifiedFixture()
        def broken(_):
            raise RuntimeError("private synthetic trace; never echo")
        adapter = NativeAdapter(owner.binding, source=owner.source, state=lambda: owner.state,
                                verify=broken, navigation=owner.navigation)
        self.assertEqual(adapter.capture(owner.prompt(), source=owner.source), {"status": "rejected"})
        self.assertEqual(adapter.startup(owner.start(), source=owner.source), {"status": "rejected"})

    def test_four_independent_stop_states_and_races(self):
        for field, read_status in (("capture_muted", None), ("workspace_paused", "workspace_paused"),
                                   ("revoked", "revoked"), ("work_paused", None)):
            owner = VerifiedFixture()
            raw = owner.prompt()
            offer = owner.adapter.capture(raw, source=owner.source)
            owner.state = RuntimeState(8, **{field: True})
            self.assertFalse(owner.adapter.offer_current(offer, source=owner.source))
            self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": field})
            start = owner.start()
            result = owner.adapter.startup(start, source=owner.source)
            if read_status:
                self.assertEqual(result, {"status": read_status})
            else:
                self.assertIn("hookSpecificOutput", result)
        owner = VerifiedFixture()
        raw = owner.prompt()
        owner.change_at_verify = RuntimeState(8, capture_muted=True)
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "capture_muted"})
        owner.state = RuntimeState(9)
        owner.change_at_verify = None
        raw = owner.prompt()
        offer = owner.adapter.capture(raw, source=owner.source)
        owner.state = RuntimeState(10, workspace_paused=True)
        owner.state = RuntimeState(11)
        self.assertFalse(owner.adapter.offer_current(offer, source=owner.source))

    def test_backpressure_no_unbounded_pending_offers(self):
        owner = VerifiedFixture()
        held = [owner.adapter.capture(owner.prompt(turn_id=f"turn-{i}"), source=owner.source)
                for i in range(MAX_OUTSTANDING)]
        self.assertTrue(all(isinstance(item, CaptureOffer) for item in held))
        raw = owner.prompt(turn_id="another-turn")
        self.assertEqual(owner.adapter.capture(raw, source=owner.source), {"status": "busy"})
        held.pop()
        self.assertIsInstance(owner.adapter.capture(raw, source=owner.source), CaptureOffer)

    def test_no_high_or_mixed_binding(self):
        for levels in (("sensitive",), ("private", "public"), ("protected",)):
            with self.assertRaises(Invalid):
                Binding("codex", "scope", "id", "session", True, True, levels=levels)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.output = self.root / "out"
        self.output.mkdir()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        (self.vault / "preserved").write_text("synthetic", encoding="utf-8")
        self.program = self.root / "test.pyz"
        with ZipFile(self.program, "w") as z:
            z.writestr("__main__.py", "# not executed\n")
            z.writestr("memorystrata/harness_plugins.py", "# synthetic archive identity\n")

    def plan(self, **overrides):
        params = dict(host="codex", host_version="synthetic-1", scope="sample",
                      binding_id="binding-1", program=self.program, vault=self.vault)
        params.update(overrides)
        return plan_install(self.output, **params)

    def apply(self, plan):
        key = plan.preview()["confirm"]
        return apply_install(plan, confirm=key,
                             auto_capture_confirm=("auto-capture:" + key if plan.auto_capture else None))

    def test_remote_namespace_and_windows_aliases_refused_before_touch(self):
        invalid = [
            PurePosixPath("//example.invalid/share/pack.pyz"), PurePosixPath("/safe/../other"),
            PureWindowsPath(r"\\example.invalid\share\pack.pyz"),
            PureWindowsPath(r"\\?\C:\isolated\pack.pyz"),
            PureWindowsPath(r"\\.\GLOBALROOT\Device\volume\pack.pyz"),
            PureWindowsPath(r"C:\isolated\package.pyz:other"),
            PureWindowsPath(r"C:\isolated\NUL.txt"),
            PureWindowsPath(r"C:\isolated\COM¹.txt"),
            PureWindowsPath(r"C:\isolated\folder.\package.pyz"),
            PureWindowsPath(r"C:\isolated\folder \package.pyz"),
        ]
        for path in invalid:
            with self.subTest(path=path), self.assertRaises(Invalid):
                _local_path_shape(path)
        _local_path_shape(PureWindowsPath(r"C:\synthetic space\pack.pyz"))
        _local_path_shape(PurePosixPath("/synthetic space/pack.pyz"))
        # In the actual runtime flavour, a prohibited prefix is rejected
        # without ever resolving or reaching the selected path on disk.
        from unittest.mock import patch
        from memorystrata.harness_plugins import _absolute
        with patch.object(Path, "resolve", side_effect=AssertionError("should not resolve")):
            with self.assertRaises(Invalid):
                _absolute(Path("//example.invalid/share/pack.pyz"), lambda _: True)
            if sys.platform == "win32":
                with patch("memorystrata.harness_plugins._windows_drive_type", return_value=4):
                    with self.assertRaises(Invalid):
                        _absolute(self.output, lambda _: True)

    def test_dry_run_second_confirmation_legacy_and_basic_lifecycle(self):
        plan = self.plan(legacy_prefix=True)
        preview = plan.preview()
        self.assertFalse(preview["auto_capture"])
        self.assertFalse(preview["native_install_verified"])
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(preview["worktree"], "selected")
        with self.assertRaises(Invalid):
            apply_install(plan, confirm="wrong")
        receipt = self.apply(plan)
        self.assertEqual(len(receipt.files), 3)
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "removed"})
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual((self.vault/"preserved").read_text(encoding="utf-8"), "synthetic")
        plan = self.plan(auto_capture=True, legacy_prefix=True)
        with self.assertRaises(Invalid):
            apply_install(plan, confirm=plan.preview()["confirm"])
        self.assertFalse(plan.target.exists())
        receipt = self.apply(plan)
        self.assertTrue(json.loads((receipt.target/"plugin.json").read_bytes())["auto_capture"])

    def test_existing_target_edited_files_and_unknown_files_refuse(self):
        plan = self.plan()
        plan.target.mkdir()
        marker = plan.target/"user-data"
        marker.write_text("leave", encoding="utf-8")
        with self.assertRaises((Invalid, OSError)):
            self.apply(plan)
        self.assertEqual(marker.read_text(encoding="utf-8"), "leave")
        other = self.plan(host_version="synthetic-2")
        receipt = self.apply(other)
        path = receipt.target/"plugin.json"
        path.write_text("edited", encoding="utf-8")
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual(path.read_text(encoding="utf-8"), "edited")
        with self.assertRaises(Invalid):
            self.plan(host_version="synthetic-3", previous=receipt)
        third = self.plan(host_version="synthetic-4")
        receipt = self.apply(third)
        (receipt.target/"unowned").write_text("user", encoding="utf-8")
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertTrue((receipt.target/"unowned").exists())

    def test_uninstall_requires_issued_receipt_and_exact_confirmed_directory(self):
        receipt = self.apply(self.plan())
        separate = self.root / "separate"
        separate.mkdir()
        copied = separate / receipt.target.name
        shutil.copytree(receipt.target, copied)
        before = {f.name: f.read_bytes() for f in copied.iterdir()}
        # A copied receipt (even at its original target) or an ordinary
        # retargeted receipt is not the actual receipt returned by apply.
        for unissued in (replace(receipt), replace(receipt, target=copied)):
            self.assertEqual(uninstall(unissued, confirm=receipt.preview_id), {"status": "conflict"})
            self.assertTrue(receipt.target.exists())
            self.assertEqual({f.name: f.read_bytes() for f in copied.iterdir()}, before)
            with self.assertRaises(Invalid):
                self.plan(host_version="synthetic-2", previous=unissued)
        # A forged copy must be refused before inspecting the supplied target.
        from unittest.mock import patch
        with patch("memorystrata.harness_plugins._absolute",
                   side_effect=AssertionError("unissued target must not be inspected")):
            self.assertEqual(uninstall(replace(receipt, target=copied),
                                       confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "removed"})
        self.assertEqual({f.name: f.read_bytes() for f in copied.iterdir()}, before)
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})

    def test_uninstall_refuses_unregistered_same_path_replacement(self):
        receipt = self.apply(self.plan())
        original = receipt.target.with_name("retained-original")
        receipt.target.rename(original)
        shutil.copytree(original, receipt.target)
        expected = {f.name: f.read_bytes() for f in original.iterdir()}
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual({f.name: f.read_bytes() for f in original.iterdir()}, expected)
        self.assertEqual({f.name: f.read_bytes() for f in receipt.target.iterdir()}, expected)

    def test_uninstall_refuses_replaced_registered_file_with_identical_bytes(self):
        receipt = self.apply(self.plan())
        file = receipt.target / "hook-contract.json"
        duplicate = self.root / "same-content"
        shutil.copy2(file, duplicate)
        duplicate.replace(file)
        expected = file.read_bytes()
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual(file.read_bytes(), expected)
        self.assertTrue((receipt.target / "manifest.json").exists())

    @staticmethod
    def without_inode(info):
        # A normal filesystem metadata-unavailable result, using the
        # original object observations except for unreported identity.
        fields = ("st_dev", "st_mode", "st_nlink", "st_size",
                  "st_mtime_ns", "st_ctime_ns", "st_file_attributes")
        return SimpleNamespace(st_ino=0, **{key: getattr(info, key)
                                           for key in fields if hasattr(info, key)})

    def test_file_identity_unavailable_before_open_on_handle_or_readback(self):
        import os
        from unittest.mock import patch
        real = self.program.stat()
        before = self.program.read_bytes()
        actual_stat, actual_fstat = os.stat, os.fstat
        for unavailable_at in (1, 2):
            with self.subTest(observation=unavailable_at):
                observations = []

                def selected_stat(path, *args, **kwargs):
                    info = actual_stat(path, *args, **kwargs)
                    # Windows checks each ancestor through Path.lstat(),
                    # which also calls os.stat. Preserve every ordinary OS
                    # check and only mask the selected temporary file.
                    if kwargs.get("follow_symlinks") is False and (
                        (kwargs.get("dir_fd") is not None and path == self.program.name)
                        or (kwargs.get("dir_fd") is None and path == str(self.program))
                    ):
                        observations.append(info)
                        if len(observations) == unavailable_at:
                            return self.without_inode(info)
                    return info

                with patch.object(os, "stat", side_effect=selected_stat):
                    with self.assertRaisesRegex(Invalid, "identity unavailable"):
                        _read_plain(self.program, 65536)
                self.assertEqual(len(observations), unavailable_at)

        opened = []

        def selected_fstat(fd):
            info = actual_fstat(fd)
            if os.path.samestat(real, info):
                opened.append(info)
                return self.without_inode(info)
            return info

        with patch.object(os, "fstat", side_effect=selected_fstat):
            with self.assertRaisesRegex(Invalid, "identity unavailable"):
                _read_plain(self.program, 65536)
        self.assertEqual(len(opened), 1)
        self.assertEqual(_read_plain(self.program, 65536), before)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_directory_identity_unavailable_cannot_issue_receipt(self):
        from unittest.mock import patch
        from memorystrata import harness_plugins as plugins
        plan = self.plan()
        actual_plain = plugins._plain

        def metadata_unavailable(path, check):
            info = actual_plain(path, check)
            return self.without_inode(info) if path == plan.target else info

        with patch.object(plugins, "_plain", side_effect=metadata_unavailable):
            with self.assertRaisesRegex(Invalid, "identity unavailable"):
                self.apply(plan)
        # A partial preview is not a successful installation. Leave its
        # isolated files for explicit inspection; never overwrite it.
        self.assertTrue(plan.target.is_dir())
        with self.assertRaises(Invalid):
            self.apply(plan)
        self.assertEqual((self.vault/"preserved").read_text(encoding="utf-8"), "synthetic")

    def test_directory_identity_unavailable_refuses_retirement(self):
        from unittest.mock import patch
        from memorystrata import harness_plugins as plugins
        receipt = self.apply(self.plan())
        expected = {f.name: f.read_bytes() for f in receipt.target.iterdir()}
        actual_plain = plugins._plain

        def metadata_unavailable(path, check):
            info = actual_plain(path, check)
            return self.without_inode(info) if path == receipt.target else info

        with patch.object(plugins, "_plain", side_effect=metadata_unavailable):
            self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual({f.name: f.read_bytes() for f in receipt.target.iterdir()}, expected)
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "removed"})

    def test_upgrade_stages_distinct_version_without_overwrite(self):
        old = self.apply(self.plan())
        before = (old.target/"plugin.json").read_bytes()
        new_plan = self.plan(host_version="synthetic-2", previous=old)
        self.assertEqual(new_plan.preview()["retained_previous"]["target"], str(old.target))
        new = self.apply(new_plan)
        self.assertNotEqual(old.target, new.target)
        self.assertEqual((old.target/"plugin.json").read_bytes(), before)
        self.assertEqual(uninstall(old, confirm=old.preview_id), {"status": "removed"})
        self.assertTrue(new.target.exists())
        self.assertEqual(uninstall(new, confirm=new.preview_id), {"status": "removed"})

    def test_program_identity_change_and_hardlink_conflict(self):
        plan = self.plan()
        self.program.write_bytes(b"changed")
        with self.assertRaises((Invalid, OSError, ValueError)):
            self.apply(plan)
        self.assertFalse(plan.target.exists())
        with ZipFile(self.program, "w") as z:
            z.writestr("__main__.py", "")
            z.writestr("memorystrata/harness_plugins.py", "")
        receipt = self.apply(self.plan(host_version="synthetic-2"))
        source = receipt.target/"hook-contract.json"
        outside = self.root/"outside"
        import os
        os.link(source, outside)
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertEqual(outside.read_bytes(), source.read_bytes())

    def test_symbolic_link_rejected_without_following(self):
        receipt = self.apply(self.plan())
        managed = receipt.target/"hook-contract.json"
        external = self.root/"unowned"
        external.write_bytes(managed.read_bytes())
        managed.unlink()
        try:
            managed.symlink_to(external)
        except OSError as exc:
            self.skipTest("synthetic symlink creation not available on this host")
        self.assertEqual(uninstall(receipt, confirm=receipt.preview_id), {"status": "conflict"})
        self.assertTrue(external.exists())
        self.assertTrue(managed.is_symlink())

    def test_mcp_desktop_only_with_explicit_fallback_and_checked_launch(self):
        launch = {"command": str(Path(sys.executable).resolve()),
                  "args": ["-I", str(self.program), "project", "mcp", "--home", str(self.vault),
                           "--scope", "sample"]}
        for host, ext in (("claude-desktop", "json"), ("codex-desktop", "toml")):
            with self.subTest(host=host):
                with self.assertRaises(Invalid):
                    self.plan(host=host)
                with self.assertRaises(Invalid):
                    self.plan(host=host, with_mcp=True, auto_capture=True, launch=launch)
                plan = self.plan(host=host, with_mcp=True, launch=launch)
                files = dict(plan.files)
                self.assertIn("mcp_config."+ext, files)
                self.assertNotIn("hook-contract.json", files)
                self.assertNotIn("bridge.mjs", files)
                self.assertIn(b"project", files["mcp_config."+ext])
        bad = dict(launch, args=launch["args"][:-1] + ["other"])
        with self.assertRaises(Invalid):
            self.plan(host="claude-desktop", with_mcp=True, launch=bad)

    def test_dsh_profiles_pi_template_import_no_native_claim(self):
        for host, profile in (("dsh", "web"), ("dsh", "desktop"), ("dsh", "headless"), ("pi", None)):
            plan = self.plan(host=host, profile=profile)
            files = dict(plan.files)
            self.assertIn("bridge.mjs", files)
            self.assertIn(b"net.createConnection({path: endpoint})", files["bridge.mjs"])
            description = json.loads(files["plugin.json"])
            self.assertFalse(description["native_install_verified"])
            self.assertEqual(description["interactive_confirmation"], profile != "headless")
        with self.assertRaises(Invalid):
            self.plan(host="dsh", profile="unknown")
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js not present; Python template shape already checked")
        receipt = self.apply(self.plan(host="pi"))
        code = ("import {localEndpoint,openLocal,uiConfirmed} from "
                + json.dumps((receipt.target/"bridge.mjs").as_uri()) + ";"
                + "if(localEndpoint('http://example.invalid')||uiConfirmed('yes',true)||uiConfirmed(true,false))throw Error('boundary');"
                + "let refused=false;try{await openLocal('http://example.invalid',()=>true,()=>true)}catch{refused=true}"
                + "if(!refused)throw Error('network accepted');console.log('inert');")
        out = _run_node_fixture(node, code, "profile_import")
        self.assertEqual(out.stdout.strip(), "inert")

    def test_plan_tampering_and_vault_are_not_general_file_api(self):
        plan = self.plan()
        bogus = replace(plan, files=plan.files[:-1]+(("notes.txt", b"unexpected"), plan.files[-1]))
        with self.assertRaises(Invalid):
            apply_install(bogus, confirm=bogus.preview()["confirm"])
        self.assertFalse(plan.target.exists())
        with self.assertRaises(Invalid):
            plan_install(self.vault, host="codex", host_version="test-1", scope="sample",
                         binding_id="binding-1", program=self.program, vault=self.vault)
        self.assertEqual((self.vault/"preserved").read_text(encoding="utf-8"), "synthetic")

    def test_node_hmac_pairing_matches_python_wire_without_socket(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js not present; HMAC bridge not executed")
        from hmac import new as hmac_new
        pi = self.apply(self.plan(host="pi"))
        headless = self.apply(self.plan(host="dsh", profile="headless"))
        code = (
            "import {beginPairing,uiConfirmed,localEndpoint} from " +
            json.dumps((pi.target/"bridge.mjs").as_uri()) + ";"
            "import {uiConfirmed as headlessConfirm} from " +
            json.dumps((headless.target/"bridge.mjs").as_uri()) + ";"
            "import {createHmac} from 'node:crypto';"
            "const key=Buffer.from(Array.from({length:32},(_,i)=>i));"
            "const challenge={type:'challenge',server_challenge:'1'.repeat(64)},pd='d'.repeat(64);"
            "const p=beginPairing(challenge,'synthetic',pd,key);"
            "const transcript=(role,nonce)=>['MemoryStrata-local-ipc-v1',role,'1','synthetic',pd,challenge.server_challenge,nonce].join('\\0');"
            "const server=createHmac('sha256',key).update(transcript('server',p.hello.client_nonce),'ascii').digest('hex');"
            "const fixedClient=createHmac('sha256',key).update(transcript('client','2'.repeat(64)),'ascii').digest('hex');"
            "const fixedServer=createHmac('sha256',key).update(transcript('server','2'.repeat(64)),'ascii').digest('hex');"
            "const correct=p.verifyServer({type:'authenticated',proof:server});"
            "const replay=p.verifyServer({type:'authenticated',proof:server});"
            "const q=beginPairing(challenge,'synthetic',pd,key);"
            "const wrong=q.verifyServer({type:'authenticated',proof:'0'.repeat(64)});"
            "let rejected=false;try{beginPairing({...challenge,unexpected:true},'synthetic',pd,key)}catch{rejected=true}"
            "if(!correct||replay||wrong||!rejected||headlessConfirm(true,true)||!uiConfirmed(true,true)||localEndpoint('https://example.invalid'))throw Error('pairing boundary');"
            "console.log(JSON.stringify({hello:p.hello,server,fixedClient,fixedServer}));"
        )
        out = _run_node_fixture(node, code, "hmac_pairing")
        data = json.loads(out.stdout)
        hello = data["hello"]
        self.assertEqual(set(hello), {"type", "protocol_version", "workspace_id", "program_digest", "client_nonce", "proof"})
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["protocol_version"], 1)
        self.assertEqual(hello["workspace_id"], "synthetic")
        self.assertRegex(hello["client_nonce"], r"^[0-9a-f]{64}$")
        def proof(role, nonce):
            data = "\0".join(("MemoryStrata-local-ipc-v1", role, "1", "synthetic", "d"*64, "1"*64, nonce))
            return hmac_new(bytes(range(32)), data.encode("ascii"), "sha256").hexdigest()
        self.assertEqual(hello["proof"], proof("client", hello["client_nonce"]))
        self.assertEqual(data["server"], proof("server", hello["client_nonce"]))
        self.assertEqual(data["fixedClient"], "f04dfd6794923697b95e64d5e6854f4c82b6d0eecbf690c0285adedd9757186e")
        self.assertEqual(data["fixedServer"], "822b3c64de9840052f57c5b45f1caa1819965a08c590fb4dc0253ce266dad8b4")
        self.assertNotIn(bytes(range(32)).hex(), out.stdout)


if __name__ == "__main__":
    unittest.main()
