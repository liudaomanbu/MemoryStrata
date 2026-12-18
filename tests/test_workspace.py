"""Account for the whole task, not merely a step or a stale working copy."""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.tasks import status
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid, Stale
from test_journal import receipt, review, event, apply, DAY


def task(uid, phase, previous=None, tid="task", **params):
    ground = {} if previous else {"goal": "ship the feature"}
    return event(uid, "task", task=tid, phase=phase, previous=previous, reason="owner decision",
                 **ground, **params)


def handoff(step):
    return {"goal": "three checks", "next": step, "ruled_out": "not encoding",
            "constraints": "only parser", "pointers": "local test summary"}


@unittest.skipUnless(which("git"), "requires Git")
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.w = Workspace.create(Path(tmp)/"project", default_config("unit"))
        self.client = self.w.issue()

    def test_config_change_and_freeze(self):
        with self.assertRaises(FileExistsError):
            Workspace.create(self.w.root, self.w.config)
        updated = deepcopy(self.w.config)
        updated["rules"]["unit"] = {"style": "short"}
        updated["profiles"]["local"]["model"] = "declared-v1"
        updated["skills"] = [
            {"name": name, "kind": kind, "scope": "unit", "level": "private",
             "satisfied_by": ["declared-v1", "unspecified"], "trigger": "test", "body": "details"}
            for name, kind in (("guide", "procedure"), ("extra", "capability"))]
        fresh = self.w.change(cfg=updated)
        self.assertEqual(self.w.guidance(self.client, "unit")["status"], "denied")
        active = fresh.issue()
        result = fresh.guidance(active, "unit")
        self.assertEqual([s["name"] for s in result["skills"]], ["guide", "extra"])
        self.assertNotIn("details", str(result))
        self.assertEqual(fresh.guidance(active, "unit", skill="extra")["body"], "details")
        stopped = fresh.change(paused=True)
        self.assertEqual(fresh.broker.collect(active, "unit", "event", "untrusted")["status"], "denied")
        with self.assertRaises(Invalid):
            stopped.issue()
        restarted = stopped.change(paused=False)
        self.assertTrue(restarted.active())
        self.assertFalse(fresh.active())
        with self.assertRaises(Invalid):
            self.w.change(paused=False)

    def test_handoff_owner_or_client_cannot_skip_goals(self):
        w = self.w
        w.owner("private", [task("step", "active", requirements={"channel": "A"})], expected=0)
        args = (self.client, "private", "unit", "task")
        first = w.handoff(*args, content=handoff("step 1"))
        other = w.issue()
        self.assertEqual(first, w.handoff(other, *args[1:]))
        w.handoff(*args, content=handoff("step 2"), previous=first["version"])
        with self.assertRaises(Stale):
            w.handoff(other, *args[1:], content=handoff("stale"), previous=first["version"])
        with self.assertRaises(Invalid):
            w.owner("private", [task("bad", "completed", "step", confirm=True)], expected=1)
        w.owner("private", [task("pause", "paused", "step")], expected=1)
        self.assertEqual(w.handoff(*args)["content"]["next"], "step 2")
        w.owner("private", receipt("a", "A")+[review("a", ["a"])], expected=2)
        with self.assertRaises(Invalid):
            w.owner("private", [task("no", "completed", "pause")], expected=5)
        done = task("finish", "completed", "pause", confirm=True)
        w.owner("private", [done], expected=5)
        self.assertFalse(list((w.root/"work").iterdir()))
        self.assertNotIn(b"step 2", w.broker.stores["private"].inputs())
        w.owner("private", [task("again", "active", "finish", reopen=True)], expected=6)
        self.assertEqual(w.handoff(*args)["status"], "absent")
        w.handoff(*args, content=handoff("new plan"))
        w.owner("private", [done], expected=5)
        self.assertEqual(w.handoff(*args)["content"]["next"], "new plan")

    def test_new_completion_rejects_a_conflicting_candidate_in_same_atomic_batch(self):
        w = self.w
        req = task("begin", "active", requirements={"channel": "A"})
        w.owner("private", [req]+receipt("a", "A")+[review("a", ["a"])], expected=0)
        done = task("finish", "completed", "begin", confirm=True, day=2)
        latest = receipt("b", "B", when="2032-01-02", day=2)
        store = w.broker.stores["private"]
        initial = store.inputs()
        with self.assertRaisesRegex(Invalid, "acceptance criteria"):
            w.owner("private", latest+[done], expected=4)
        self.assertEqual(store.inputs(), initial)
        w.owner("private", latest, expected=4)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["missing"], ["channel"])
        with self.assertRaisesRegex(Invalid, "acceptance criteria"):
            w.owner("private", [done], expected=6)
        w.owner("private", [review(None, ["b"], uid="reject-b", when="2032-01-02", day=2)],
                expected=6)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["missing"], [])
        w.owner("private", [done], expected=7)
        self.assertEqual(status(store.read(), "unit", "task", "2032-01-02")["effective_phase"], "completed")

    def test_existing_completion_is_replayable_but_live_status_reports_missing(self):
        from memorystrata.ledger import package, unpackage
        from memorystrata.journal import read_snapshot, reconstruct

        req = task("begin", "active", requirements={"channel": "A"})
        prior = [req]+receipt("a", "A")+[review("a", ["a"])]
        later = receipt("b", "B", when="2032-01-02", day=2)
        done = task("finish", "completed", "begin", confirm=True, day=2)
        # The old format allowed publishing finish with a historical value.
        snapshot, _, _ = reconstruct("private", prior+later+[done])
        contents = package(snapshot)
        clean, _, b = read_snapshot(unpackage(contents))
        self.assertEqual(package(clean), contents)
        projected = status(b, "unit", "task", "2032-01-02")
        self.assertEqual((projected["phase"], projected["effective_phase"], projected["missing"]),
                         ("completed", "awaiting_evidence", ["channel"]))
        self.assertEqual(status(b, "unit", "task", DAY)["missing"], [])


class FollowUp(unittest.TestCase):
    def test_match_unit_partial_conflicts_and_reopening(self):
        criteria = {"requirements": {"a": "mm", "b": "g"},
                    "match": {"subject": "sample", "batch": "session", "category": "series",
                              "start": DAY, "end": DAY}}
        start = task("start", "awaiting_evidence", **criteria)
        report = {"subject": "sample", "batch": "session", "category": "series",
                  "sampled": DAY, "units": {"a": "mm", "b": "g"}, "locator": "synthetic page one"}

        def part(key, raw):
            return receipt(key, "1", anchor=key, report=raw)+[review(key, [key], uid="ok-"+key, anchor=key)]

        a, b = [part(k, report) for k in ("a", "b")]
        for bad in ({"subject": "other"}, {"batch": "other"}, {"sampled": "2031-12-31"},
                    {"units": {"b": "ml"}}):
            book = apply([start]+a+part("b", {**report, **bad}))
            self.assertEqual(status(book, "unit", "task", DAY)["missing"], ["b"])
        double = apply([start, task("duplicate", "awaiting_evidence", tid="another", **criteria)]+a+b)
        self.assertFalse(status(double, "unit", "task", DAY)["can_confirm"])
        book = apply([start]+a+b)
        self.assertTrue(status(book, "unit", "task", DAY)["can_confirm"])
        book.accept(task("finish", "completed", "start", confirm=True))
        self.assertEqual(status(book, "unit", "task", DAY)["effective_phase"], "completed")
        for step in receipt("new", "2", anchor="b", checked=True, report=report):
            book.accept(step)
        self.assertEqual(status(book, "unit", "task", DAY)["effective_phase"], "awaiting_evidence")
