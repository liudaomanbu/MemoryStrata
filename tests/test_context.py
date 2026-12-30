from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.context import _fill, size
from memorystrata.journal import stable
from memorystrata.workspace import Workspace, default_config
from test_access import record, DAY
from test_journal import receipt
from test_workspace import task, handoff


class StartupBudget(unittest.TestCase):
    @staticmethod
    def measure(result):
        # Reference implementation: serialize the entire response on every
        # attempt, including the decimal length of its own byte count.
        def breaks(x):
            if isinstance(x, str):
                return len((x + "x").splitlines()) - 1
            if isinstance(x, dict):
                return sum(map(breaks, x.values()))
            if isinstance(x, list):
                return sum(map(breaks, x))
            return 0

        lines = 1 + len(result["items"]) + breaks(result)
        if "guidance" in result:
            guide = result["guidance"]
            lines += len(guide["rules"]) + len(guide["skills"]) + len(result["tasks"]) + result["pending"]
        result.update(lines=lines, bytes=0)
        while result["bytes"] != (used := len(stable(result))):
            result["bytes"] = used
        return lines, used

    def test_incremental_choices_match_full_response_at_budget_boundaries(self):
        rows = [{"value": "太长" * 160}, {"value": "a\r\n第二行\n"},
                {"value": "🧭<&>", "lists": [{"note": "A\u2028B"}]}, {"value": "x"}]
        common = {"status": "selected", "snapshot": "0" * 40, "items": [{"warning": "核实"}]}
        ordinary = {**common, "guidance": {"skills": [], "rules": {"style": "短\n句"}},
                    "tasks": [], "pending": True}
        for base, field in ((common, "items"), (ordinary, "items"), (ordinary, "tasks")):
            mounted = base is common
            for truncated in (False, True):
                initial = {**base, "truncated": truncated}
                budgets = set()
                for i in range(len(rows) + 1):
                    sample = deepcopy(initial)
                    sample[field].extend(rows[:i])
                    sample["truncated"] |= mounted and i < len(rows)
                    _, used = self.measure(sample)
                    budgets.update((used - 1, used, used + 1))
                for budget in budgets:
                    for lines in (6, 9, 10, 20):
                        expected, actual = deepcopy(initial), deepcopy(initial)
                        omitted = truncated
                        for i, row in enumerate(rows):
                            expected["truncated"] = omitted or (mounted and i < len(rows) - 1)
                            expected[field].append(row)
                            count, used = self.measure(expected)
                            if count > lines or used > budget:
                                expected[field].pop()
                                omitted = expected["truncated"] = True
                        self.measure(expected)
                        _fill(actual, field, rows, lines, budget, mounted=mounted)
                        size(actual)
                        self.assertEqual(actual, expected, (mounted, field, budget, lines, truncated))

    def test_self_size_uses_smallest_decimal_fixed_point(self):
        result = {"items": [], "truncated": False, "pad": ""}
        for target in (99, 999, 9999):
            result["pad"] = ""
            result.update(lines=1, bytes=target)
            result["pad"] = "x" * (target - len(stable(result)))
            self.assertEqual(size(result), (1, target))
            result["pad"] += "x"
            self.assertEqual(size(result), (1, target + 2))
            self.assertEqual(result["bytes"], len(stable(result)))

    def test_wide_start_does_not_reserialize_each_accepted_prefix(self):
        rows = [{"anchor": str(i), "value": "有条件的判断"} for i in range(180)]
        result = {"items": [], "tasks": [], "pending": False, "truncated": False,
                  "guidance": {"skills": [], "rules": {}}}
        with patch("memorystrata.context.stable", wraps=stable) as encode:
            _fill(result, "items", rows, 1000, 1048576)
            size(result)
        self.assertEqual(result["items"], rows)
        self.assertEqual(result["bytes"], len(stable(result)))
        self.assertLessEqual(sum(call.args[0] is result for call in encode.call_args_list), 2)


@unittest.skipUnless(which("git"), "requires Git")
class Startup(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["rules"]["unit"] = {"style": "一行\n第二行"}
        self.w = Workspace.create(self.root/"vault", cfg)
        self.c = Client(self.w, "unit")

    def start(self, **kw):
        return self.c.call({"action": "start", "day": DAY, **kw})

    def check(self, start, **kw):
        return self.c.call({"action": "refresh", "day": DAY, "snapshot": start["snapshot"], **kw})["status"]

    def test_omitted_peer_threads_leave_exact_wire_size(self):
        alone = self.start()
        other = Client(self.w, "unit")
        self.addCleanup(other.close)
        request = {"action": "start", "day": DAY}
        full = other.call(request)
        self.assertEqual([p["thread_id"] for p in full["peer_threads"]], [self.c.session.thread_id])
        self.assertEqual(full["bytes"], len(stable(full)))
        tight = other.call({**request, "budget": alone["bytes"]})
        self.assertEqual(tight["status"], "selected")
        self.assertNotIn("peer_threads", tight)
        self.assertEqual(tight["bytes"], len(stable(tight)))
        self.assertEqual(tight["bytes"], alone["bytes"])
        self.assertEqual(tight["lines"], alone["lines"])

    def test_full_answer_budget_and_new_data(self):
        self.w.owner("private", record("a", "一项\n有条件的判断", DAY), expected=0)
        s = self.start(required=["channel"])
        self.assertEqual(s["guidance"]["rules"]["style"], "一行\n第二行")
        self.assertEqual(len(stable(s)), s["bytes"])
        self.assertEqual(self.start(required=["channel"], budget=s["bytes"]-1), {"status": "budget_exceeded"})
        self.assertEqual(self.start(required=["channel"], lines=s["lines"]-1), {"status": "budget_exceeded"})
        self.assertEqual(self.start(budget=24), {"status": "budget_exceeded"})
        self.assertEqual(self.check(s), "ready")
        self.assertEqual(self.check(s, day="2032-01-06"), "pending")
        other = Client(Workspace(self.w.root), "unit")
        self.assertEqual(other.call({"action": "refresh", "day": DAY, "snapshot": s["snapshot"]})["status"], "pending")
        with patch("memorystrata.access.utc", return_value="2032-01-05T01:00:00Z"):
            raw = other.call({"action": "capture", "id": "next", "text": "new arrival"})
        self.assertEqual(raw["status"], "received")
        self.assertEqual(self.check(s), "pending")
        another = self.start()
        self.assertTrue(another["pending"])
        self.assertFalse(another["items"])
        self.assertEqual(self.start(required=["channel"]), {"status": "pending"})

    def test_task_boundaries_priority_and_handoff_invalidation(self):
        tasks = [task(f"begin-{i}", "active", tid=f"task-{i}") for i in range(5)]
        self.w.owner("private", tasks, expected=0)
        start = self.start(task="task-4")
        self.assertEqual(len(start["tasks"]), 3)
        self.assertTrue(start["truncated"])
        self.assertEqual(start["tasks"][0]["task"], "task-4")
        self.assertEqual(self.check(start), "ready")
        self.w.handoff(self.w.issue(), "private", "unit", "task-4", content=handoff("next action"))
        self.assertEqual(self.check(start), "pending")
        newer = self.start(task="task-4")
        self.assertNotIn(b"next action", stable(newer))
        self.w.broker.authorize(self.c.session, "unit", "private", allow=False)
        self.assertEqual(self.check(newer), "pending")
        self.assertEqual(self.start()["status"], "denied")

    def test_warning_retains_priority_and_cannot_lose_qualifier(self):
        inputs = record("a", "blue", DAY, anchor="optional")
        inputs += receipt("b", "B", when=DAY, checked=True)+receipt("c", "C", when=DAY, checked=True)
        self.w.owner("private", inputs, expected=0)
        self.assertEqual(self.start(lines=3)["status"], "budget_exceeded")
        result = self.start(lines=4)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["status"], "disputed")
        self.assertTrue(result["truncated"])
        self.assertNotIn("value", result["items"][0])
        self.assertEqual(self.start(lines=4, required=["optional"])["status"], "budget_exceeded")

    def test_hidden_task_and_taint_only_for_returned_material(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {**cfg["profiles"]["local"], "clearance": "sensitive",
                                   "model_limit": "sensitive", "environment_limit": "sensitive",
                                   "automatic": "sensitive"}
        w = Workspace.create(self.root/"two", cfg)
        w.owner("private", [task("begin", "active", requirements={"channel": "Y"})], expected=0)
        w.owner("sensitive", record("secret", "protected-text", DAY), expected=0)
        low = Client(w, "unit")
        self.c = low
        current = self.start()
        self.assertFalse(current["items"])
        self.assertFalse(current["tasks"])
        self.assertEqual(self.start(required=["channel"]),
                         {"status": "permission_required", "required_level": "sensitive"})
        high = Client(w, "unit", "high")
        self.c = high
        self.assertEqual(self.start(lines=1)["items"], [])
        self.assertEqual(high.session.taint, "private")
        self.assertEqual(self.start()["items"][0]["value"], "protected-text")
        self.assertEqual(high.session.taint, "sensitive")

    def test_only_disclosed_material_counts_in_a_direct_lookup(self):
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["profiles"]["high"] = {**cfg["profiles"]["local"], "clearance": "sensitive",
                                   "model_limit": "sensitive", "environment_limit": "sensitive",
                                   "automatic": "sensitive"}
        cfg["skills"] = [{"name": key, "scope": "unit", "level": level, "trigger": "test",
                          "body": key, "kind": "procedure", "satisfied_by": []}
                         for level, key in [("sensitive", "upper"), ("private", "ordinary")]]
        w = Workspace.create(self.root/"mixed", cfg)
        w.owner("private", record("a", "publicly reviewed", DAY, anchor="name"), expected=0)
        w.owner("sensitive", record("b", "other", DAY, anchor="unused"), expected=0)
        high = Client(w, "unit", "high")
        args = {"action": "reflect", "day": DAY, "anchors": ["name"]}
        self.assertEqual(high.call({**args, "budget": 2}), {"status": "budget_exceeded"})
        self.assertEqual(high.session.taint, "public")
        view = high.call(args)
        self.assertEqual([i["anchor"] for i in view["citations"]], ["name"])
        self.assertEqual(high.session.taint, "private")
        user = Client(w, "unit", "high")
        self.assertEqual(user.call({"action": "skill", "name": "ordinary"})["body"], "ordinary")
        self.assertEqual(user.session.taint, "private")
        self.assertEqual(user.call({"action": "skill", "name": "upper"})["body"], "upper")
        self.assertEqual(user.session.taint, "sensitive")
        self.assertEqual(user.call(args), view)
        self.assertEqual(user.session.taint, "sensitive")
        self.assertEqual(high.call({**args, "anchors": ["unused"]})["status"], "compiled")
        self.assertEqual(high.session.taint, "sensitive")
        low = Client(w, "unit")
        self.assertEqual(low.call({**args, "anchors": ["name", "unused"]}),
                         {"status": "permission_required", "required_level": "sensitive"})
        self.assertEqual(low.session.taint, "public")
        w.owner("private", receipt("r", "R", when=DAY, checked=True)
                +receipt("s", "S", when=DAY, checked=True), expected=3)
        fresh = Client(w, "unit", "high")
        warning = fresh.call({**args, "anchors": ["unused", "channel"]})
        self.assertEqual(warning, {"status": "disputed", "warnings": ["channel"]})
        self.assertEqual(fresh.session.taint, "private")
        budget = len(stable(view["citations"]))
        self.assertEqual(fresh.call({**args, "budget": budget}), view)

    def test_policy_and_navigation(self):
        inputs = record("a", "A", DAY, anchor="a")+record("b", "B", DAY, anchor="b")
        self.w.owner("private", inputs, expected=0)
        before = self.start()
        self.assertEqual(before["items"][0]["anchor"], "a")
        cfg = deepcopy(self.w.config)
        cfg["navigation"] = {"unit": {"pinned": ["b"], "protected": ["a"], "half_life": 14}}
        self.w = self.w.change(cfg=cfg)
        self.assertEqual(self.check(before), "denied")
        self.c = Client(self.w, "unit")
        self.assertEqual(self.start()["items"][0]["anchor"], "b")
