"""只用全新普通合成目录，不触真实宿主/数据或未获准探针。"""
from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from memorystrata.harness_plugins import encode_startup
from tools import accept_engine_e2e as e2e
from tools.accept_engine_e2e import (HOSTS, NATIVE_TEXT, NOT_RUN, SCOPE, Trial, accept, capture_fixture,
                                     check_A_boundary_reply, check_native_capture_reply,
                                     check_navigation_reply, check_stop_reply, startup_fixture)


class EngineE2E(unittest.TestCase):
    def test_short_lived_child_arguments_by_platform(self):
        # 只观察三处调用的实参，不执行构建、引擎、宿主或嵌入的驱动脚本。
        for name, flags in (("posix", {}), ("nt", {"creationflags": mock.sentinel.no_window})):
            with (self.subTest(platform=name),
                  mock.patch.object(e2e, "os", SimpleNamespace(name=name)),
                  mock.patch.object(subprocess, "CREATE_NO_WINDOW", mock.sentinel.no_window, create=True),
                  mock.patch.object(subprocess, "run", autospec=True) as run):
                base = Path("synthetic-fixture").resolve()
                program = base / "memorystrata.pyz"
                run.return_value = subprocess.CompletedProcess([], 0)
                with (mock.patch.object(e2e, "TemporaryDirectory", return_value=nullcontext(str(base))),
                      mock.patch.object(Path, "is_file", return_value=True), mock.patch.object(Path, "mkdir"),
                      e2e.trial() as fixture):
                    run.assert_called_once_with(
                        [sys.executable, "-I", str(e2e.ROOT / "tools" / "build_zipapp.py"), str(program)],
                        cwd=base, capture_output=True, timeout=e2e.COMMAND_TIMEOUT, check=False, **flags)

                run.reset_mock()
                run.return_value = subprocess.CompletedProcess([], 7, b'{"sample": 1}\n', b"")
                self.assertEqual(fixture.reply("fixture", "sample", 2, payload=b"input"), (7, {"sample": 1}))
                run.assert_called_once_with([sys.executable, "-I", str(program), "sample", "2"],
                                            input=b"input", capture_output=True, cwd=base,
                                            timeout=e2e.COMMAND_TIMEOUT, check=False, **flags)

                run.reset_mock()
                fixture.exports = 3
                evidence = {"scope": "ordinary_in_process_package"}
                run.return_value = subprocess.CompletedProcess([], 0, b'{"scope":"ordinary_in_process_package"}', b"")
                self.assertEqual(e2e._run_packaged_scenario(fixture), evidence)
                run.assert_called_once_with(
                    [sys.executable, "-I", "-c", mock.ANY, str(program), str(Path(e2e.__file__).resolve()),
                     str(base), "3"], cwd=base, capture_output=True, timeout=150, **flags)

    def test_actual_portable_preparation(self):
        result = accept(preparation_only=True)
        self.assertEqual(result["result"], "prepared")
        self.assertIs(result["synthetic"], True)
        self.assertIs(result["real_external_host_gui"], False)
        self.assertEqual(result["model_network_calls"], 0)
        self.assertEqual(result["checks"], [
            "private_git_workspace", "ordinary_rules_and_skills", "inert_three_host_previews",
            "authority_observer_explicit_capture",
        ])
        # 准备模式对总装步骤均明确未执行，而不是伪造通过/跳过测试。
        self.assertEqual([(item["check"], item["dependency"]) for item in result["not_run"]],
                         list(NOT_RUN))
        self.assertEqual(len(result["not_run"]), 12)
        # Only the existing hot-view acceptance owns TTL requirements; this
        # is evidence bookkeeping, not a fake run of the new engine.
        self.assertEqual([item["check"] for item in result["not_run"] if "ttl_checks" in item],
                         ["verified_hot_view_and_invalidation"])
        hot = next(item for item in result["not_run"]
                   if item["check"] == "verified_hot_view_and_invalidation")
        self.assertEqual([item["check"] for item in hot["ttl_checks"]], [
            "ordinary_read_natural_ttl_renewal", "background_retirement_marker",
            "changed_owner_authority_fail_closed", "compact_pending_fail_closed",
            "old_check_and_write_no_replay", "stopped_or_refused_fail_closed",
        ])
        for item in hot["ttl_checks"]:
            self.assertEqual(set(item), {"check", "status", "required_evidence"})
            self.assertEqual(item["status"], "not_run")
            self.assertTrue(item["required_evidence"])
        self.assertGreater(result["elapsed"]["commands"], 0)

    def test_actual_packaged_combination_and_evidence_boundary(self):
        result = accept()
        self.assertEqual(result["result"], "verified_in_process")
        self.assertFalse(result["full_acceptance"])
        self.assertTrue(result["synthetic"])
        self.assertFalse(result["real_external_host_gui"])
        self.assertEqual(result["model_network_calls"], 0)
        observations = result["observation"]
        self.assertEqual(observations["native_turns_committed"], 4)
        self.assertEqual(observations["duplicates_replayed_without_extra_originals"], 2)
        self.assertEqual(observations["registered_default_off"], 3)
        self.assertEqual(observations["registered_explicit_on"], 3)
        self.assertFalse(observations["kernel_ipc_tested"])
        self.assertTrue(observations["eligible_to_stop"])
        indexed = {x["check"]: x for x in result["runtime_checks"]}
        self.assertEqual(list(indexed), [k for k, _ in NOT_RUN])
        self.assertEqual(result["not_run"], ["credential_rejection"])
        self.assertEqual(indexed["verified_idle_exit"]["status"], "partial")
        self.assertEqual(indexed["durable_native_captures"]["status"], "partial")
        self.assertEqual(indexed["verified_hot_view_and_invalidation"]["status"], "partial")
        self.assertEqual(indexed["confirmed_plugin_install"]["status"], "verified")
        ttl = indexed["verified_hot_view_and_invalidation"]["ttl_checks"]
        self.assertEqual([x["status"] for x in ttl],
                         ["partial", "partial", "not_run", "verified", "not_run", "not_run"])

    def test_engine_control_arguments_match_approved_scope_contract(self):
        # Pure argument construction; no real process startup or IPC.
        fixture = Trial(Path("synthetic-fixture"), Path("memorystrata.pyz"))
        for action in ("start", "status", "stop"):
            self.assertEqual(fixture.engine_arguments(action),
                             ("engine", action, "--home", fixture.home))
        for action in ("mute", "unmute"):
            self.assertEqual(fixture.engine_arguments(action),
                             ("engine", action, "--home", fixture.home, "--scope", SCOPE))

    def test_ordinary_startup_fixture_shapes(self):
        self.assertEqual(startup_fixture("agy"), {"hookEventName": "SessionStart",
                                                  "conversationId": "fixture-agy"})
        for host in HOSTS[1:]:
            self.assertEqual(startup_fixture(host), {"hook_event_name": "SessionStart",
                                                      "source": "startup",
                                                      "session_id": "fixture-" + host})


    def test_normal_capture_fixture_shapes(self):
        agy = capture_fixture("agy")
        self.assertEqual(agy, {"hookEventName": "PreInvocation", "conversationId": "fixture-agy",
                               "invocationNum": 0, "lastUserInput": NATIVE_TEXT})
        for host, key in (("codex", "turn_id"), ("claude-code", "prompt_id")):
            a, b = capture_fixture(host, turn=1), capture_fixture(host, turn=2)
            self.assertNotEqual(a[key], b[key])
            self.assertEqual(a["prompt"], b["prompt"])
            self.assertEqual(a["session_id"], b["session_id"])
            self.assertEqual(a["hook_event_name"], "UserPromptSubmit")
        for host in HOSTS[1:]:
            self.assertEqual(startup_fixture(host, compact=True)["source"], "compact")

    def test_real_pure_navigation_formatter_contract(self):
        # 真实现有纯方言格式化，不建 Client、不调用 NativeAdapter/引擎，
        # 不当作宿主或真实交付通过。
        for host in HOSTS:
            formatted = encode_startup(host, "普通合成导航。")
            self.assertIn("普通合成导航。", check_navigation_reply(host, 0, formatted))
        compacted = encode_startup("codex", "普通合成导航。", compact=True)
        self.assertIn("After compaction", check_navigation_reply("codex", 0, compacted, compact=True))

    def test_expected_unavailable_and_stopping_not_success(self):
        # 纯合同值的分类，不召唤假服务/真正 Hook 或执行曾拒绝操作。
        self.assertEqual(check_native_capture_reply(
            "agy", 1, {"status": "manual_required", "reason": "missing_native_turn_id"}),
            "manual_required")
        self.assertEqual(check_A_boundary_reply(
            1, {"status": "unavailable", "reason": "in_process_receipt_required"}),
            "expected_unavailable")
        self.assertEqual(check_stop_reply(0, {"status": "stopping"}), "stopping_accepted")
        self.assertEqual(check_native_capture_reply("codex", 0, {"status": "queued"}),
                         "not_confirmed")


if __name__ == "__main__":
    unittest.main()
