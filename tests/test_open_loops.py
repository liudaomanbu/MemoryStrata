"""Open-loop contracts through the real owner and scoped client on fiction only."""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.journal import Journal
from memorystrata.loops import (LoopRef, OwnerProjection, phase_intervals,
                                prepare_transition, suggest_report_link)
from memorystrata.operator import operate
from memorystrata.tasks import PHASES, status
from memorystrata.wire import Invalid, Stale
from memorystrata.workspace import Workspace, default_config

DAY = "2020-02-04"
SCOPE, LEVEL = "fixture-project", "private"
FOLLOW_UP = {"subject": "fictional-device", "batch": "fictional-batch", "category": "fictional-test",
             "start": "2020-02-01", "end": "2020-02-08"}
REPORT = {"subject": FOLLOW_UP["subject"], "batch": FOLLOW_UP["batch"], "category": FOLLOW_UP["category"],
          "sampled": DAY, "units": {"length": "mm", "mass": "g"}, "locator": "invented page one"}


def loop(task="long-loop"):
    return LoopRef(SCOPE, LEVEL, task)


class PlanningTest(unittest.TestCase):
    def test_create_payload_is_exact_existing_owner_command_and_detached(self):
        expected = {"length": "mm"}
        window = deepcopy(FOLLOW_UP)
        plan = prepare_transition(loop(), version=0, event="plan", phase="planned",
                                  reason="确认合成目标", goal="交付虚构指标",
                                  requirements=expected, match=window)
        expected["length"] = "g"
        window["subject"] = "different"
        req = plan["request"]
        self.assertEqual(plan["scope"], SCOPE)
        self.assertEqual({k: req[k] for k in ("action", "level", "expected")},
                         {"action": "submit", "level": LEVEL, "expected": 0})
        data = req["events"][0]["data"]
        self.assertEqual((data["task"], data["previous"]), ("long-loop", None))
        self.assertEqual(data["requirements"], {"length": "mm"})
        self.assertEqual(data["match"], FOLLOW_UP)
        self.assertNotIn("confirm", data)
        self.assertNotIn("reopen", data)

    def test_planner_refuses_invented_phase_unbound_scope_or_flags(self):
        with self.assertRaises(Invalid):
            LoopRef(SCOPE, "unknown", "task")
        with self.assertRaises(Invalid):
            LoopRef("", LEVEL, "task")
        base = {"version": 0, "event": "start", "phase": "planned", "reason": "合成理由",
                "goal": "合成目标"}
        for bad in ({"phase": "shipped"}, {"version": True}, {"phase": "awaiting_evidence"},
                    {"phase": "completed"}, {"confirm": True}, {"reopen": True}, {"reason": ""}):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                prepare_transition(loop(), **{**base, **bad})
        current = {"scope": "another-scope", "task": "long-loop", "event": "old", "phase": "active"}
        with self.assertRaises(Invalid):
            prepare_transition(loop(), **{**base, "current": current, "goal": None})


@unittest.skipUnless(which("git"), "synthetic workspace needs Git")
class InstalledContract(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(root/"synthetic-vault", default_config(SCOPE))
        self.client = Client(self.w, SCOPE)
        self.addCleanup(self.client.close)
        self.read = self.w.broker.stores[LEVEL]
        self.replay_path = root/"synthetic-replay.git"

    def owner(self, action, **kwargs):
        return operate(self.w, SCOPE, {"action": action, "level": LEVEL, **kwargs})

    def observe(self, ref):
        self.assertEqual((ref.scope, ref.level), (SCOPE, LEVEL))
        return self.owner("task", task=ref.task, day=DAY)

    def prepare(self, ref, phase, event, *, new=False, **kwargs):
        current = None if new else OwnerProjection(ref, self.observe(ref))
        return prepare_transition(ref, version=self.owner("status")["version"],
                                  event=event, phase=phase, reason="合成进度由所有者明确确认",
                                  current=current, **kwargs)

    def phase(self, ref, phase, event, **kwargs):
        plan = self.prepare(ref, phase, event, **kwargs)
        return operate(self.w, plan["scope"], plan["request"])

    def propose_field(self, field, uid):
        value = "1 synthetic unit"
        body = f"Fictional test: {value}."
        self.owner("submit", expected=self.owner("status")["version"], events=[
            {"id": f"raw-{uid}", "op": "capture", "data":
             {"origin": "fixture", "edition": "v1", "text": body, "targets": [field],
              "independent": True, "source": "fixture", "report": deepcopy(REPORT)}},
            {"id": f"assess-{uid}", "op": "assess", "data":
             {"receipt": f"raw-{uid}", "outcome": "ok",
              "claims": [{"id": uid, "anchor": field, "when": DAY, "grade": "direct", "value": value,
                          "fragment": body}]}},
        ])

    def accept_field(self, field, uid):
        draft = self.owner("review", anchor=field, when=DAY)
        return self.owner("decide", anchor=field, when=DAY, ticket=draft["ticket"], choose=uid,
                          reason="合成原件手工验收")

    def history(self, ref):
        current = self.observe(ref)
        originals = {u: self.owner("receipt", id=u) for u in current["history"]}
        return current, originals, phase_intervals(ref, current, originals)

    def hint(self, ref, field="length", report=None, provider=None, **overrides):
        return suggest_report_link(self.client, **{
            "scope": ref.scope, "level": ref.level, "day": DAY, "field": field,
            "report": deepcopy(REPORT) if report is None else report,
            "load_criteria": (lambda item: OwnerProjection(item, self.observe(item)))
                             if provider is None else provider, **overrides,
        })

    def test_seven_phases_jump_drop_reopen_with_actual_order_and_replay(self):
        ref = loop()
        self.phase(ref, "exploring", "s1", new=True, goal="合成研发事务", requirements={"length": None})
        self.phase(ref, "planned", "s2")
        self.phase(ref, "awaiting_evidence", "s3")  # Legal jump with no fake active interval.
        self.phase(ref, "paused", "s4")
        self.phase(ref, "active", "s5")
        self.propose_field("length", "ready-length")
        self.accept_field("length", "ready-length")
        self.phase(ref, "completed", "s6", confirm=True)
        self.assertIsNone(self.history(ref)[2][-1]["end_before"])
        with self.assertRaises(Invalid):
            self.prepare(ref, "active", "forbidden-reopen")
        self.phase(ref, "planned", "s7", reopen=True)
        self.phase(ref, "dropped", "s8")
        with self.assertRaises(Invalid):
            self.prepare(ref, "completed", "forbidden-terminal", confirm=True, reopen=True)
        self.phase(ref, "active", "s9", reopen=True)
        selected, originals, intervals = self.history(ref)
        self.assertEqual({row["phase"] for row in intervals}, set(PHASES))
        self.assertEqual([row["phase"] for row in intervals],
                         ["exploring", "planned", "awaiting_evidence", "paused", "active",
                          "completed", "planned", "dropped", "active"])
        self.assertEqual(intervals[5]["end_before"], intervals[6]["from"])
        self.assertEqual(intervals[7]["end_before"], intervals[8]["from"])
        self.assertIsNone(intervals[-1]["end_before"])
        self.assertEqual(selected["history"], [f"s{i}" for i in range(1, 10)])
        self.assertEqual(intervals[5]["from"]["at"], originals["s6"]["at"])
        reconstructed = Journal.rebuild(self.replay_path, self.read.inputs()).read()
        replayed = status(reconstructed, SCOPE, ref.task, DAY)
        self.assertEqual(phase_intervals(ref, replayed, reconstructed.events), intervals)
        with self.assertRaises(Invalid):
            phase_intervals(ref, selected, {**originals, "s3": {**originals["s3"], "scope": "elsewhere"}})

    def test_original_owner_gate_rejects_unmet_evidence_and_stale_change(self):
        ref = loop()
        self.phase(ref, "active", "open", new=True, goal="合成目标", requirements={"length": None})
        prior = self.read.inputs()
        with self.assertRaises(Invalid):
            self.phase(ref, "completed", "not-complete", confirm=True)
        self.assertEqual(self.read.inputs(), prior)
        plan = self.prepare(ref, "paused", "stale-plan")
        self.phase(ref, "awaiting_evidence", "latest-transition")
        with self.assertRaises(Stale):
            operate(self.w, plan["scope"], plan["request"])
        self.assertEqual(self.observe(ref)["phase"], "awaiting_evidence")
        self.assertEqual(self.client.call(plan["request"]), {"status": "denied"})

    def test_exact_report_attach_partial_evidence_and_confirmed_completion(self):
        ref = loop()
        self.phase(ref, "planned", "s1", new=True, goal="两个合成量测判收",
                   requirements={"length": "mm", "mass": "g"}, match=FOLLOW_UP)
        self.phase(ref, "awaiting_evidence", "s2")
        before = self.read.inputs()
        self.assertEqual(self.hint(ref), {"status": "suggested", "anchor":
                         {"scope": SCOPE, "level": LEVEL, "task": ref.task, "field": "length"}})
        for report in ({**REPORT, "subject": "other-device"}, {**REPORT, "batch": "other-batch"},
                       {**REPORT, "category": "other-test"}, {**REPORT, "sampled": "2020-03-01"},
                       {**REPORT, "units": {"length": "cm", "mass": "g"}}):
            self.assertEqual(self.hint(ref, report=report), {"status": "not_matched"})
        self.assertEqual(self.read.inputs(), before)
        self.propose_field("length", "length-first")
        self.assertEqual(self.observe(ref)["missing"], ["length", "mass"])
        with self.assertRaises(Invalid):
            self.phase(ref, "completed", "premature-one", confirm=True)
        self.accept_field("length", "length-first")
        self.assertEqual(self.observe(ref)["missing"], ["mass"])
        self.assertEqual(self.hint(ref), {"status": "not_matched"})
        self.assertEqual(self.hint(ref, field="mass")["status"], "suggested")
        with self.assertRaises(Invalid):
            self.phase(ref, "completed", "premature-two", confirm=True)
        self.propose_field("mass", "mass-second")
        self.accept_field("mass", "mass-second")
        self.assertEqual(self.observe(ref)["phase"], "awaiting_evidence")  # Not auto-closed.
        self.phase(ref, "completed", "accepted", confirm=True)
        self.assertEqual(self.observe(ref)["effective_phase"], "completed")
        self.assertEqual(self.hint(ref, field="mass"), {"status": "not_matched"})

    def test_ambiguous_or_inaccessible_metadata_is_never_attached(self):
        ref = loop()
        other = loop("another-loop")
        for index, item in enumerate((ref, other)):
            self.phase(item, "awaiting_evidence", f"begin-{index}", new=True, goal="合成等待",
                       requirements={"length": "mm"}, match=FOLLOW_UP)
        before = self.read.inputs()
        self.assertEqual(self.hint(ref), {"status": "ambiguous"})
        self.assertEqual(self.hint(ref, provider=lambda ref: None), {"status": "pending"})
        wrong = {**self.observe(ref), "effective_phase": "paused"}
        self.assertEqual(self.hint(ref, provider=lambda item: OwnerProjection(
            item, wrong if item == ref else self.observe(item))), {"status": "pending"})
        self.assertEqual(self.hint(ref, provider=lambda item: OwnerProjection(
            LoopRef(item.scope, "restricted", item.task), self.observe(item))), {"status": "denied"})
        calls = []

        def loader(item):
            calls.append(item)

        self.assertEqual(self.hint(ref, scope="another-scope", provider=loader), {"status": "denied"})
        self.assertEqual(self.hint(ref, level="restricted", provider=loader), {"status": "denied"})
        self.assertEqual(calls, [])
        partial = {**REPORT, "pages": 2, "checked_pages": [1], "units": {"length": "mm"}, "rows": {
            "length": {"page": 1, "location": "row one", "label": "Length", "value": "1",
                       "fragment": "Length 1 mm", "checked": True}}}
        self.assertEqual(self.hint(ref, report=partial), {"status": "pending"})
        self.assertEqual(self.read.inputs(), before)

        def revoked_after_first_read(item):
            observed = OwnerProjection(item, self.observe(item))
            self.client.close()
            return observed

        self.assertEqual(self.hint(ref, provider=revoked_after_first_read), {"status": "denied"})
        self.assertEqual(self.read.inputs(), before)

    def test_round_working_memory_cleanup_does_not_end_long_loop(self):
        lasting, round_task = loop("long-loop"), loop("round-one")
        self.phase(lasting, "active", "parent-open", new=True, goal="全部合成研发轮次")
        self.phase(round_task, "active", "round-open", new=True, goal="第一轮")
        args = {"action": "handoff", "task": round_task.task, "level": LEVEL}
        note = {"goal": "第一轮", "next": "合成断点", "ruled_out": "", "constraints": "", "pointers": ""}
        self.assertEqual(self.client.call({**args, "content": note})["status"], "ready")
        self.phase(round_task, "paused", "round-pause")
        self.assertEqual(self.client.call(args)["content"], note)
        self.phase(round_task, "completed", "round-closed", confirm=True)
        self.assertFalse(any((self.w.root/"work").iterdir()))
        self.assertEqual(self.client.call(args)["status"], "denied")
        self.assertEqual(self.observe(lasting)["phase"], "active")
        self.assertEqual(self.observe(lasting)["history"], ["parent-open"])
        self.phase(round_task, "active", "round-reopened", reopen=True)
        self.assertEqual(self.client.call(args)["status"], "absent")
        recreated = Journal.rebuild(self.replay_path, self.read.inputs()).read()
        self.assertEqual(status(recreated, SCOPE, lasting.task, DAY)["phase"], "active")


if __name__ == "__main__":
    unittest.main()
