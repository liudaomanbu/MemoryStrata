"""Synthetic linked work rounds, using the existing owner and scoped client."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.journal import Journal
from memorystrata.loops import LoopRef, phase_intervals, suggest_report_link
from memorystrata.loops import OwnerProjection
from memorystrata.operator import operate
from memorystrata.tasks import prepare_round_finish, prepare_round_start
from memorystrata.wire import Invalid, Stale
from memorystrata.workspace import Workspace, default_config


SCOPE, LEVEL, DAY = "synthetic-rounds", "private", "2020-01-06"
MATCH = dict(subject="fictional-meter", batch="sample", category="calibration",
             start="2020-01-01", end="2020-01-31")
NOTE = dict(goal="合成轮次", next="不可自动沉淀的临时断点", ruled_out="", constraints="", pointers="")


@unittest.skipUnless(which("git"), "synthetic workspace needs Git")
class WorkRounds(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"fixture", default_config(SCOPE))
        self.p = LoopRef(SCOPE, LEVEL, "ongoing")
        self.client = Client(self.w, SCOPE)
        self.addCleanup(self.client.close)
        self.legacy("ongoing", "awaiting_evidence", "need-evidence", goal="合成长线",
                    requirements={"width": "mm"}, match=MATCH)

    def owner(self, action, **data):
        return operate(self.w, SCOPE, {"action": action, "level": LEVEL, **data})

    def legacy(self, task, phase, uid, previous=None, **extra):
        return self.owner("submit", expected=self.version(), events=[dict(id=uid, op="task", data={
            "task": task, "phase": phase, "previous": previous, "reason": "合成操作", **extra})])

    def version(self):
        return self.owner("status")["version"]

    def state(self, task="ongoing"):
        return self.owner("task", task=task, day=DAY)

    def submit(self, plan):
        return operate(self.w, plan["scope"], plan["request"])

    def start(self, task="work-one", **kwargs):
        return self.submit(prepare_round_start(self.w, self.p, task, goal="合成轮次", **kwargs))

    def finish(self, task="work-one", **kwargs):
        return prepare_round_finish(self.w, self.p, task, **{
            "event": "round-done", "phase": "completed", "reason": "合成轮次已结束", "confirm": True, **kwargs})

    def handoff(self, task="work-one", **kwargs):
        return self.client.call(dict(action="handoff", task=task, level=LEVEL, **kwargs))

    def test_link_survives_new_session_pause_and_cleanup_without_changing_parent(self):
        original = self.state()
        self.start()
        opening = self.state("work-one")["generation"]
        self.assertIn(self.p.task, self.owner("receipt", id=opening)["data"]["reason"])
        self.assertEqual(self.handoff(content=NOTE)["status"], "ready")
        self.legacy("work-one", "paused", "pause", previous=opening)
        self.w = Workspace(self.w.root)
        other = Client(self.w, SCOPE)
        self.addCleanup(other.close)
        self.assertEqual(other.call(dict(action="handoff", level=LEVEL, task="work-one"))["content"], NOTE)
        plan = self.finish()
        self.assertEqual(other.call(plan["request"]), {"status": "denied"})
        self.assertEqual(len(plan["request"]["events"]), 1)
        self.submit(plan)
        self.assertEqual(self.state(), original)
        self.assertEqual(self.handoff()["status"], "denied")
        self.assertFalse(any((self.w.root/"work").iterdir()))
        later = self.version()
        self.submit(plan)  # Replay does not write a duplicate or revive the checkpoint.
        self.assertEqual(self.version(), later)

    def test_explicit_stage_persists_once_without_consuming_waiting_evidence(self):
        self.start()
        self.handoff(content=NOTE)
        plan = self.finish(phase="dropped", confirm=False, conclusion="支架已复核；外部标定仍待回传。")
        self.assertEqual(len(plan["request"]["events"]), 2)
        self.assertFalse(any(NOTE["next"] in str(item) for item in plan["request"]["events"]))
        self.submit(plan)
        self.submit(plan)
        loop = self.state()
        self.assertEqual((loop["phase"], loop["missing"], loop["can_confirm"]), ("awaiting_evidence", ["width"], False))
        self.assertEqual(self.state("work-one")["phase"], "dropped")
        store = self.w.broker.stores[LEVEL]
        replay = Journal.rebuild(self.root/"replay.git", store.inputs()).read()
        row = replay.tasks[(SCOPE, self.p.task)]
        intervals = phase_intervals(self.p, row, replay.events)
        self.assertEqual(len(intervals), 1)
        self.assertEqual(intervals[0]["events"], loop["history"])
        self.assertEqual(len(intervals[0]["events"]), 2)
        self.assertIn("支架已复核", row["reason"])
        report = dict(subject=MATCH["subject"], batch=MATCH["batch"], category=MATCH["category"],
                      sampled=DAY, units={"width": "mm"}, locator="fixture row one")
        hint = suggest_report_link(self.client, scope=SCOPE, level=LEVEL, day=DAY, field="width",
                                   report=report, load_criteria=lambda ref: OwnerProjection(ref, self.state()))
        self.assertEqual(hint["anchor"], {"scope": SCOPE, "level": LEVEL, "task": "ongoing", "field": "width"})
        self.assertEqual(self.state(), loop)

    def test_stale_missing_and_unauthorized_write_leave_both_untouched(self):
        self.start(requirements={"deliverable": None})
        self.handoff(content=NOTE)
        stage = self.finish(conclusion="不应沉淀")
        self.legacy("ongoing", "paused", "parent-paused", "need-evidence")
        baseline = self.version()
        with self.assertRaises(Stale):
            self.submit(stage)
        with self.assertRaises(Invalid):
            self.submit(self.finish(conclusion="仍不应沉淀"))
        with self.assertRaises(Invalid):
            self.finish(confirm=False)
        with self.assertRaises(Invalid):
            self.finish(conclusion=" ")
        self.assertEqual(self.version(), baseline)
        self.assertEqual(self.handoff()["content"], NOTE)
        self.assertEqual(self.state()["event"], "parent-paused")

    def test_no_rebinding_old_api_or_a_reopened_generation(self):
        self.start()
        self.legacy("independent", "active", "independent-open", goal="未关联的旧接口任务")
        self.legacy("other", "active", "other-open", goal="无关的合成长期事务")
        for ref, task in [(self.p, "independent"), (LoopRef(SCOPE, LEVEL, "other"), "work-one"),
                          (LoopRef("elsewhere", LEVEL, "ongoing"), "work-one"),
                          (LoopRef(SCOPE, "public", "ongoing"), "work-one")]:
            with self.subTest(ref=ref, task=task), self.assertRaises(Invalid):
                prepare_round_finish(self.w, ref, task, event="wrong", phase="dropped", reason="不适用")
        for task in ["ongoing", "work-one"]:
            with self.assertRaises(Invalid):
                self.start(task=task)
        self.submit(self.finish())
        self.legacy("work-one", "active", "reopen-round", previous="round-done", reopen=True)
        self.assertEqual(self.handoff()["status"], "absent")
        with self.assertRaises(Invalid):
            self.finish(event="newer-close")
        # Legacy independent tasks keep their original owner API and phase behavior.
        self.legacy("independent", "completed", "independent-closed", "independent-open", confirm=True)
        self.assertEqual(self.state("independent")["phase"], "completed")

    def test_no_stage_on_closed_or_reopened_parent_but_round_can_be_cleaned(self):
        self.start()
        self.start("work-two")
        self.legacy("ongoing", "dropped", "parent-drop", "need-evidence")
        with self.assertRaises(Invalid):
            self.start("work-three")
        with self.assertRaises(Invalid):
            self.finish(conclusion="不可改写已终结父事务")
        self.submit(self.finish())
        self.legacy("ongoing", "planned", "parent-renewed", "parent-drop", reopen=True)
        with self.assertRaises(Invalid):
            self.finish(task="work-two", event="bad-relink", conclusion="不可跨代沉淀")
        # Old-format single-round owner cleanup is still possible and independent.
        self.legacy("work-two", "dropped", "abandoned", self.state("work-two")["event"])
        self.assertEqual(self.state()["event"], "parent-renewed")


if __name__ == "__main__":
    unittest.main()
