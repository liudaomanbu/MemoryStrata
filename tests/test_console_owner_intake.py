"""合成单工作区上的核心人工控制台流程，不测试真实资料。"""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.console import Console, show
from memorystrata.operator import operate
from memorystrata.workspace import Workspace, default_config

DAY = "2032-03-18"
FIELD = "trial.room"
ORIGINAL = "虚构活动只在预约成功时使用西厅。\n\n如遇设备检修则改期。"
VALUE = "须预约成功且非设备检修时，虚构活动使用西厅。"
CAPTURE = ("10", "1", FIELD, DAY, *ORIGINAL.split("\n"), ".", VALUE, "保留虚构限定条件", "YES")
NOMINATE = ("10", "2", "1", "N", "逐项核对了预约与检修例外", "YES")
DATE = ("1", "1", "D", "1", DAY, "虚构日程的发文核对", "YES")
DECIDE = ("1", "1", "1", "另行核对同一日程及限制", "YES")
DENIED = {"status": "denied"}


@unittest.skipUnless(which("git"), "requires Git")
class OwnerIntakeConsole(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.fresh("vault")

    def fresh(self, name, cfg=None):
        self.home = self.root / name
        return Workspace.create(self.home, default_config("unit") if cfg is None else cfg)

    def current(self):
        return Workspace(self.home)

    def book(self):
        return self.current().broker.stores["private"].read()

    def enter(self, *answers, on_prompt=None, scope="unit"):
        answers = iter((*answers, ""))
        calls, output = [], []

        def ask(prompt):
            answer = next(answers)
            if on_prompt:
                on_prompt(prompt, answer)
            return answer

        def record(workspace, selected_scope, request):
            calls.append([deepcopy(request), None])
            entry = calls[-1]
            result = operate(workspace, selected_scope, request)
            entry[1] = deepcopy(result)
            return result

        with patch("memorystrata.console.operate", side_effect=record):
            Console(self.current(), scope, ask=ask, say=output.append).loop()
        self.assertIsNone(next(answers, None))
        return "\n".join(output), calls

    def rows(self, calls, action):
        return [c for c in calls if c[0]["action"] == action]

    def once(self, calls, action):
        rows = self.rows(calls, action)
        self.assertEqual(len(rows), 1, action)
        return rows[0]

    def query(self):
        client = Client(self.current(), "unit")
        try:
            return client.call({"action": "read", "anchor": FIELD, "day": DAY})
        finally:
            client.close()

    def independently_publish(self):
        client = Client(self.current(), "unit")
        try:
            r = client.call({"action": "capture", "id": "another-note", "text": "独立的合成原件。"})
            self.assertEqual(r["status"], "received")
        finally:
            client.close()

    def before_yes(self, action):
        count = 0

        def hook(prompt, answer):
            nonlocal count
            if "输入 YES" in prompt and answer == "YES":
                count += 1
                self.assertEqual(count, 1)
                action()
        return hook

    def test_full_console_roundtrip_is_explicit_and_uses_exact_basis_ticket_and_versions(self):
        shown, calls = self.enter(*CAPTURE)
        prepared = self.once(calls, "owner-intake-prepare")[1]
        saved, result = self.once(calls, "owner-intake-capture")
        self.assertEqual(saved["basis"], prepared["basis"])
        self.assertNotIn("expected_version", saved)
        self.assertIn("同一发布的字段状态", shown)
        self.assertIn(show(ORIGINAL), shown)
        rid = result["receipt"]
        self.assertEqual(self.book().raw[rid]["text"], ORIGINAL)
        self.assertEqual(self.book().raw[rid]["owner_review"]["value"], VALUE)
        self.assertEqual(self.book().queue[rid]["status"], "owner_review_pending")
        self.assertFalse(self.book().claims)
        self.assertNotEqual(self.query()["status"], "ready")

        _, calls = self.enter(*NOMINATE)
        self.once(calls, "owner-intake-list")
        view = self.once(calls, "owner-intake-view")[1]
        marked = self.once(calls, "owner-intake-review")[0]
        self.assertEqual((marked["receipt"], marked["ticket"], marked["choice"]),
                         (rid, view["ticket"], "nominate"))
        self.assertEqual(self.book().version, 2)
        self.assertEqual([claim["key"][2] for claim in self.book().claims.values()], ["unknown"])
        before = self.book().version
        denied, calls = self.enter("1", "1", "1")
        self.assertIn("未核实日期不能确认", denied)
        self.assertFalse(self.rows(calls, "decide"))
        self.assertEqual(self.book().version, before)

        shown, calls = self.enter(*DATE)
        draft = [p for request, p in self.rows(calls, "review") if request.get("owner_nomination")][0]
        dated, result = self.once(calls, "date-candidate")
        self.assertEqual((dated["ticket"], dated["guard_version"], dated["claim"]),
                         (draft["ticket"], draft["version"], draft["eligible"][0]))
        self.assertFalse(self.rows(calls, "decide"))
        self.assertIn("单独确认是否采信", shown)
        self.assertEqual(self.book().raw[result["receipt"]]["owner_source"], rid)
        self.assertNotEqual(self.query()["status"], "ready")

        shown, calls = self.enter(*DECIDE)
        draft = [p for request, p in self.rows(calls, "review") if request.get("owner_nomination")][0]
        decided, _ = self.once(calls, "decide")
        self.assertEqual((decided["ticket"], decided["guard_version"], decided["choose"]),
                         (draft["ticket"], draft["version"], draft["eligible"][0]))
        self.assertNotEqual(decided["ticket"], dated["ticket"])
        self.assertIn("补日期记录", shown)
        self.assertEqual(self.query()["value"], VALUE)
        self.assertEqual(self.book().version, 4)

    def test_cancel_has_no_write_and_manual_dismiss_keeps_exact_escaped_original(self):
        shown, calls = self.enter(*CAPTURE[:-1], "")
        self.assertFalse(self.rows(calls, "owner-intake-capture"))
        self.assertEqual(self.book().version, 0)
        raw = "虚构引文" + chr(27) + "[2J" + chr(0x202e)
        _, calls = self.enter("10", "1", FIELD, DAY, raw, ".", VALUE, "保留给人工核对", "YES")
        rid = self.once(calls, "owner-intake-capture")[1]["receipt"]
        shown, calls = self.enter("4", "1", "D", "虚构草稿误写了适用场所", "YES")
        self.assertIn(show(raw), shown)
        self.assertNotIn(chr(27), shown)
        self.assertNotIn(chr(0x202e), shown)
        self.assertEqual(self.once(calls, "owner-intake-review")[0]["choice"], "dismiss")
        self.assertFalse(self.book().claims)
        self.assertNotIn(rid, self.book().queue)
        self.assertEqual(self.book().raw[rid]["text"], raw)

    def test_stale_capture_basis_is_submitted_once_without_refresh_or_fallback(self):
        shown, calls = self.enter(*CAPTURE, on_prompt=self.before_yes(self.independently_publish))
        prepared = self.once(calls, "owner-intake-prepare")[1]
        attempted, result = self.once(calls, "owner-intake-capture")
        self.assertEqual(attempted["basis"], prepared["basis"])
        self.assertNotIn("expected_version", attempted)
        self.assertIsNone(result)
        self.assertIn("请重新打开条目核对", shown)
        self.assertNotIn("已加入人工待审", shown)
        self.assertEqual(self.book().version, 1)
        self.assertFalse(any(row.get("owner_review") for row in self.book().raw.values()))

    def test_stale_owner_intake_ticket_never_substitutes_a_new_preview(self):
        _, previous = self.enter(*CAPTURE)
        rid = self.once(previous, "owner-intake-capture")[1]["receipt"]
        shown, calls = self.enter(*NOMINATE, on_prompt=self.before_yes(self.independently_publish))
        view = self.once(calls, "owner-intake-view")[1]
        attempted, result = self.once(calls, "owner-intake-review")
        self.assertEqual(attempted["ticket"], view["ticket"])
        self.assertIsNone(result)
        self.assertIn("请重新打开条目核对", shown)
        self.assertEqual(self.book().version, 2)
        self.assertIn(rid, self.book().queue)
        self.assertFalse(self.book().claims)

    def test_stale_guarded_versions_stop_each_mutation_without_legacy_retry(self):
        for stage, answers, action in (("date", DATE, "date-candidate"), ("decide", DECIDE, "decide")):
            with self.subTest(stage=stage):
                self.fresh(stage)
                self.enter(*CAPTURE)
                self.enter(*NOMINATE)
                if stage == "decide":
                    self.enter(*DATE)
                prior = self.book().version
                shown, calls = self.enter(*answers, on_prompt=self.before_yes(self.independently_publish))
                drafts = [p for request, p in self.rows(calls, "review") if request.get("owner_nomination")]
                self.assertEqual(len(drafts), 1)
                attempted, result = self.once(calls, action)
                self.assertEqual((attempted["ticket"], attempted["guard_version"]),
                                 (drafts[0]["ticket"], drafts[0]["version"]))
                self.assertIsNone(result)
                self.assertIn("请重新打开条目核对", shown)
                self.assertEqual(self.book().version, prior+1)
                self.assertNotEqual(self.query()["status"], "ready")

    def test_scope_renewal_or_pause_stops_while_waiting_for_human_confirmation(self):
        for stage, answers, action in (("prepare", CAPTURE, "owner-intake-capture"),
                                       ("nominate", NOMINATE, "owner-intake-review"),
                                       ("date", DATE, "date-candidate"),
                                       ("decide", DECIDE, "decide")):
            with self.subTest(stage=stage):
                self.fresh(stage)
                if stage != "prepare":
                    self.enter(*CAPTURE)
                if stage in ("date", "decide"):
                    self.enter(*NOMINATE)
                if stage == "decide":
                    self.enter(*DATE)
                prior = self.book().version

                def revoke():
                    workspace = self.current()
                    if stage in ("prepare", "date"):
                        self.assertTrue(workspace.rotate_context("unit"))
                    else:
                        workspace.change(paused=True)

                shown, calls = self.enter(*answers, on_prompt=self.before_yes(revoke))
                self.assertFalse(self.rows(calls, action))
                self.assertIn("请重新打开条目核对", shown)
                self.assertEqual(self.book().version, prior)

    def test_owner_intake_review_carries_scope_generation_into_atomic_commit(self):
        self.enter(*CAPTURE)
        workspace = self.current()
        original = Workspace.owner_reserved
        checked = []

        def reserve(w, level, event, *, expected, expected_authority=None):
            if event["op"] == "owner-intake-review":
                checked.append(expected_authority)
                self.assertEqual(expected_authority, workspace.owner_authority("unit"))
                self.assertTrue(self.current().rotate_context("unit"))
            return original(w, level, event, expected=expected, expected_authority=expected_authority)

        with patch.object(Workspace, "owner_reserved", reserve):
            shown, calls = self.enter(*NOMINATE)
        self.once(calls, "owner-intake-review")
        self.assertEqual(len(checked), 1)
        self.assertIn("请重新打开条目核对", shown)
        self.assertEqual(self.book().version, 1)

    def test_guarded_view_refusal_does_not_enter_ordinary_review(self):
        self.enter(*CAPTURE)
        self.enter(*NOMINATE)
        # The first ordinary view is only for routing; age the console's scope
        # before it requests the guarded view, not by exercising the old path.
        original = Console.owner

        def read(console, action, **params):
            result = original(console, action, **params)
            if action == "review" and not params.get("owner_nomination"):
                self.assertTrue(self.current().rotate_context("unit"))
            return result

        with patch.object(Console, "owner", read):
            shown, calls = self.enter("1", "1")
        self.assertIn("请重新打开条目核对", shown)
        self.assertFalse(self.rows(calls, "date-candidate"))
        self.assertFalse(self.rows(calls, "decide"))
        self.assertEqual(self.book().version, 2)

    def test_protected_review_displays_ordinary_evidence_without_making_it_selectable(self):
        self.enter(*CAPTURE)
        self.enter(*NOMINATE)
        client = Client(self.current(), "unit")
        try:
            ordinary = client.call({"action": "suggest", "id": "fictional-alternative", "anchor": FIELD,
                                    "day": "unknown", "text": "虚构候选：可能换成东厅。", "value": "可能换成东厅。"})
        finally:
            client.close()
        view = operate(self.current(), "unit", {"action": "review", "anchor": FIELD,
                                               "when": "unknown", "owner_nomination": True})
        number = next(i for i, claim in enumerate(view["claims"], 1) if claim["id"] == ordinary["claim"])
        prior = self.book().version
        shown, calls = self.enter("1", "1", "D", str(number))
        self.assertIn("可能换成东厅", shown)
        self.assertIn("该项仅供核对，不可补日期", shown)
        self.assertFalse(self.rows(calls, "date-candidate"))
        self.assertEqual(self.book().version, prior)

    def test_workspace_scope_and_client_entry_point_remain_separate(self):
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        self.fresh("two", cfg)
        self.enter(*CAPTURE)
        shown, _ = self.enter("10", "2", scope="other")
        self.assertIn("没有人工保留原文待审", shown)
        self.assertNotIn(FIELD, shown)
        client = Client(self.current(), "unit")
        try:
            self.assertEqual(client.call({"action": "owner-intake-list"}), DENIED)
        finally:
            client.close()
        with self.assertRaisesRegex(ValueError, "single private partition"):
            multi = default_config("unit")
            multi["levels"].append("public")
            Console(self.fresh("multi", multi), "unit")


if __name__ == "__main__":
    unittest.main()
