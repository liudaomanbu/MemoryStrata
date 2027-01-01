"""Continuous worker scheduling and existing atomic recomputation, fictional data only."""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.measurement import calibrate
from memorystrata.operator import operate
from memorystrata.security import utc
from memorystrata.worker import Worker, run
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_measurement import measured


DAY = "2031-06-02"
EARLIER = "2031-06-01"
SCOPE = "unit"
FIELD = "channel"
EMPTY = {"outcome": "ok", "claims": []}


@unittest.skipUnless(which("git"), "Git required")
class IdleAudit(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(root/"vault", default_config(SCOPE))
        self.c = Client(self.w, SCOPE)
        self.addCleanup(self.c.close)
        self.now = 100
        self.calls = []
        self.enterContext(patch("memorystrata.worker.monotonic", lambda: self.now))

    def book(self):
        return self.w.broker.stores["private"].read()

    def send(self, ident, text, *, client=None, **extra):
        reply = (client or self.c).call({"action": "capture", "id": ident, "text": text, **extra})
        self.assertEqual(reply["status"], "received")
        return reply["receipt"]

    def process(self, item):
        self.calls.append(item["operation"])
        return {"result": "consistent"} if item["operation"] == "sample" else EMPTY

    def settle(self, *ids):
        for ident in ids:
            self.send(ident, "fictional note "+ident)
        self.assertEqual(Worker(self.c, self.process).step(limit=len(ids)), {"ok": len(ids)})
        self.calls.clear()

    def review(self, claim, day=DAY):
        view = operate(self.w, SCOPE, {"action": "review", "anchor": FIELD, "when": day})
        result = operate(self.w, SCOPE, {"action": "decide", "anchor": FIELD, "when": day,
                          "ticket": view["ticket"], "choose": claim,
                          "reason": "checked fictional evidence independently"})
        self.assertEqual(result["status"], "recorded")

    def read(self, client=None, day=DAY, **extra):
        return (client or self.c).call({"action": "read", "anchor": FIELD, "day": day, **extra})

    def test_continuous_waits_full_idle_interval_and_fresh_work_resets_it(self):
        self.settle("one", "two")
        worker = Worker(self.c, self.process, idle_interval=10)
        for invalid in (0, True, -1, 3601, 0.5):
            with self.subTest(invalid=invalid), self.assertRaises(Invalid):
                Worker(self.c, self.process, idle_interval=invalid)
        old = self.book().version
        self.assertEqual(worker.step(checks=1), {})
        self.now = 109
        self.assertEqual(worker.step(checks=1), {})
        self.assertEqual(self.book().version, old)
        self.now = 110
        self.assertEqual(worker.step(checks=1), {"sampled": 1})
        self.now = 111
        self.assertEqual(worker.step(checks=1), {})
        self.now = 119
        self.send("new", "fictional fresh note")
        self.assertEqual(worker.step(checks=1), {"ok": 1})
        self.now = 128
        self.assertEqual(worker.step(checks=1), {})
        self.now = 129
        self.assertEqual(worker.step(checks=1), {"sampled": 1})
        self.assertEqual(self.calls, ["sample", "extract", "sample"])
        self.assertEqual(len(self.book().spotchecks), 2)
        self.assertFalse(self.book().audits)

    def test_other_worker_consumed_new_original_between_polls_restarts_idle_window(self):
        self.settle("old-one", "old-two")
        worker = Worker(self.c, self.process, idle_interval=10)
        other = Client(Workspace(self.w.root), SCOPE)
        self.addCleanup(other.close)
        self.assertEqual(worker.step(checks=1), {})
        self.now = 109
        rid = self.send("parallel", "fictional newly received note", client=other)
        self.assertEqual(Worker(other, lambda _: EMPTY).step(1), {"ok": 1})
        self.assertIn(rid, self.book().raw)
        self.assertFalse(self.book().queue)
        version = self.book().version
        self.now = 110
        self.assertEqual(worker.step(checks=1), {})
        self.now = 119
        self.assertEqual(worker.step(checks=1), {})
        self.assertEqual(self.book().version, version)
        self.assertEqual(self.calls, [])
        self.now = 120
        self.assertEqual(worker.step(checks=1), {"sampled": 1})
        self.assertEqual(self.calls, ["sample"])

    def test_consumed_arrival_during_sample_yields_and_uses_one_attempt(self):
        self.settle("old-one", "old-two")
        other = Client(Workspace(self.w.root), SCOPE)
        self.addCleanup(other.close)
        waits = []
        attempted = []

        class Adapter:
            def __init__(_, *args, **kwargs):
                pass

            def __call__(_, item):
                attempted.append(item["operation"])
                if len(attempted) == 1:
                    self.send("parallel", "fictional during sample", client=other)
                    self.assertEqual(Worker(other, lambda _: EMPTY).step(1), {"ok": 1})
                    self.assertFalse(self.book().queue)
                    self.assertFalse(self.book().spotchecks)
                return {"result": "check"}

        def sleep_for(interval):
            waits.append(interval)
            self.now += interval

        args = SimpleNamespace(interval=10, focus=None, once=False, review_undated=False,
                               local_port=8080, timeout=5, budget=2, batch=3, sample=2)
        with patch("memorystrata.worker.LocalModel", Adapter), \
                patch("memorystrata.worker.sleep", sleep_for), redirect_stdout(StringIO()) as stdout:
            result = run(self.c, args)
        self.assertEqual(result, {"status": "budget_exhausted"})
        self.assertEqual(waits, [10, 10])
        self.assertEqual(attempted, ["sample", "sample"])
        self.assertEqual(stdout.getvalue().splitlines(),
                         ['{"results":{"sample_yielded":1}}', '{"results":{"sampled":1}}'])
        self.assertEqual(len(self.book().spotchecks), 1)
        self.assertFalse(self.book().audits)

    def test_idle_watermark_excludes_other_scope_actor_edition_and_revocation_still_stops(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config(SCOPE)
        cfg["scopes"]["other-scope"] = "private"
        local = cfg["profiles"]["local"]
        local["scopes"] = [SCOPE, "other-scope"]
        cfg["profiles"]["different-actor"] = {**local, "actor": "other-actor"}
        cfg["profiles"]["different-edition"] = {**local, "edition": "v2"}
        self.w = Workspace.create(root/"vault", cfg)
        self.c = Client(self.w, SCOPE)
        self.addCleanup(self.c.close)
        self.settle("only-in-scope")
        worker = Worker(self.c, self.process, idle_interval=10)
        self.assertEqual(worker.step(checks=1), {})
        self.now = 109
        for scope, profile, ident in (("other-scope", "local", "scope"),
                                      (SCOPE, "different-actor", "actor"),
                                      (SCOPE, "different-edition", "edition")):
            with self.subTest(scope=scope, profile=profile):
                other = Client(Workspace(self.w.root), scope, profile)
                self.addCleanup(other.close)
                self.send(ident, "fictional unrelated note "+ident, client=other)
                self.assertEqual(Worker(other, lambda _: EMPTY).step(1), {"ok": 1})
        self.now = 110
        self.assertEqual(worker.step(checks=1), {"sampled": 1})
        b, allowed = worker._snapshot()
        self.assertEqual(len(allowed), 1)
        self.assertEqual(set(b.spotchecks), set(allowed))
        self.assertEqual(self.calls, ["sample"])
        self.send("own-fresh", "fictional later note")
        before = self.book().version
        self.assertTrue(self.w.rotate_context(SCOPE))
        self.now = 120
        with self.assertRaises(Invalid):
            worker.step(checks=1)
        self.assertEqual(self.book().version, before)
        self.assertEqual(self.calls, ["sample"])
        self.assertEqual(self.read()["status"], "denied")

    def test_continuous_run_entry_honors_idle_wait_and_total_attempt_budget(self):
        self.settle("old-one", "old-two", "old-three")
        waits = []

        def sleep_for(interval):
            waits.append(interval)
            self.now += interval

        args = SimpleNamespace(interval=10, focus=None, once=False, review_undated=False,
                               local_port=8080, timeout=5, budget=2, batch=3, sample=1)
        # Replay the production continuous scheduling entry with a local
        # fictional processor, not an actual LLM or endpoint.
        class Adapter:
            def __call__(_, item):
                return self.process(item)

        with patch("memorystrata.worker.LocalModel", return_value=Adapter()), \
                patch("memorystrata.worker.sleep", sleep_for), redirect_stdout(StringIO()) as stdout:
            result = run(self.c, args)
        self.assertEqual(result, {"status": "budget_exhausted"})
        self.assertEqual(waits, [10, 10])
        self.assertEqual(self.calls, ["sample", "sample"])
        self.assertEqual(stdout.getvalue().splitlines(), ['{"results":{"sampled":1}}']*2)
        self.assertEqual(len(self.book().spotchecks), 2)
        self.assertFalse(self.book().audits)

    def test_new_original_while_sampling_yields_without_committing_and_stops_batch(self):
        self.settle("one", "two")
        sent = []

        def interleave(item):
            self.calls.append(item["operation"])
            if item["operation"] == "sample":
                sent.append(self.send("interleaved", "fictional incoming note"))
                return {"result": "check"}
            return EMPTY

        worker = Worker(self.c, interleave, idle_interval=5)
        self.assertEqual(worker.step(checks=2), {})
        self.now += 5
        self.assertEqual(worker.step(checks=2), {"sample_yielded": 1})
        self.assertEqual(self.calls, ["sample"])
        b = self.book()
        self.assertFalse(b.spotchecks)
        self.assertEqual(list(b.queue), sent)
        self.assertEqual(worker.step(checks=2), {"ok": 1})
        self.assertEqual(self.calls, ["sample", "extract"])
        self.assertEqual(worker.step(checks=2), {})

    def test_failed_sample_retries_in_next_window_and_success_survives_restart(self):
        self.settle("old")
        attempts = []

        def processor(item):
            attempts.append(item["operation"])
            if len(attempts) == 1:
                raise RuntimeError("synthetic processor unavailable")
            return {"result": "uncertain"}

        worker = Worker(self.c, processor, idle_interval=7)
        before = self.book().version
        self.assertEqual(worker.step(checks=1), {})
        self.now += 7
        self.assertEqual(worker.step(checks=1), {"sample_deferred": 1})
        self.assertEqual(self.book().version, before)
        self.assertEqual(worker.step(checks=1), {})
        fresh = Client(Workspace(self.w.root), SCOPE)
        self.addCleanup(fresh.close)
        restarted = Worker(fresh, processor, idle_interval=7)
        self.assertEqual(restarted.step(checks=1), {})
        self.now += 7
        self.assertEqual(restarted.step(checks=1), {"sampled": 1})
        after = self.book().version
        again = Worker(fresh, processor, idle_interval=7)
        self.assertEqual(again.step(checks=1), {})
        self.now += 7
        self.assertEqual(again.step(checks=1), {})
        self.assertEqual(self.book().version, after)
        self.assertEqual(attempts, ["sample", "sample"])
        self.assertFalse(self.book().audits)

    def test_explicit_read_budget_only_digests_focused_fresh_original_and_waits(self):
        prior = self.c.call({"action": "suggest", "id": "reviewed", "anchor": FIELD,
                             "day": EARLIER, "text": "fictional blue", "value": "fictional blue"})
        self.review(prior["claim"], EARLIER)
        pin = self.read()["pin"]
        self.settle("ready-sample")
        self.w.owner("private", [{"id": "change", "scope": SCOPE, "at": utc(), "op": "capture",
                                 "data": {"origin": "local", "edition": self.c.session.profile.edition,
                                          "targets": [FIELD],
                                          "text": f"remember {DAY} {FIELD}: fictional green"}}],
                     expected=self.book().version)
        before = self.book().version
        self.assertEqual(self.read(), {"status": "pending"})
        self.assertEqual(self.book().version, before)
        self.assertEqual(self.read(budget=1), {"status": "pending"})
        book = self.book()
        self.assertFalse(book.spotchecks)
        self.assertFalse(book.audits)
        self.assertFalse(book.queue)
        self.assertEqual(book.effective((SCOPE, FIELD, DAY))["status"], "candidate")
        self.assertNotEqual(self.c.call({"action": "check", "day": DAY, "pin": pin})["status"], "ready")
        self.assertEqual(self.read(budget=1)["status"], "pending")
        self.assertEqual(self.book().version, book.version)

    def test_sampling_does_not_change_human_decision_and_revocation_prevents_write(self):
        note = self.c.call({"action": "suggest", "id": "note", "anchor": FIELD,
                            "day": DAY, "text": "fictional blue", "value": "fictional blue"})
        self.review(note["claim"])
        worker = Worker(self.c, lambda _: {"result": "check"})
        self.assertEqual(worker.step(checks=1), {"sampled": 1})
        after = self.book()
        self.assertEqual(self.read()["value"], "fictional blue")
        self.assertFalse(after.audits)
        self.settle("extra")
        before = self.book().version

        def revoked(_):
            self.w.change(paused=True)
            return {"result": "uncertain"}

        with self.assertRaises(Invalid):
            Worker(self.c, revoked).step(checks=1)
        self.assertEqual(self.book().version, before)
        self.assertEqual(self.read()["status"], "denied")
        self.assertEqual(len(self.book().spotchecks), 1)

    def test_parameter_publish_recomputes_existing_history_once_without_worker_writer(self):
        def confirm(plan):
            first = calibrate(self.w, SCOPE, plan)
            self.assertEqual(first["status"], "preview")
            return calibrate(self.w, SCOPE, plan, approve=first["approve"])

        p = measured()
        self.assertEqual(confirm(p)["status"], "published")
        self.assertEqual(confirm({"action": "bind", "anchor": FIELD, "profile": "pair-v1",
                                  "source": "pair", "model": "v1"})["status"], "bound")
        self.w = Workspace(self.w.root)
        calibrated = Client(self.w, SCOPE, "pair-v1")
        self.addCleanup(calibrated.close)
        for day, ident, value in ((EARLIER, "first", "A"), (DAY, "second", "B")):
            answer = calibrated.call({"action": "suggest", "id": ident, "anchor": FIELD,
                                      "day": day, "text": "fictional "+value, "value": value, "grade": "direct"})
            self.assertEqual(answer["status"], "assessed")
            if day == DAY:
                self.review(answer["claim"], day)
        old = self.book()
        old_pin = self.read(calibrated, EARLIER)["pin"]
        self.assertAlmostEqual(self.read(calibrated, EARLIER)["confidence"], .8)
        strict = deepcopy(p)
        strict.update(previous="first", batch="strict")
        strict["config"]["threshold"] = .95
        preview = calibrate(self.w, SCOPE, strict)
        self.assertEqual(self.book().version, old.version)
        self.assertEqual([(r["prior"], r["next"]) for r in preview["recalculated"]],
                         [("ready", "candidate"), ("ready", "ready")])
        self.assertEqual(calibrate(self.w, SCOPE, strict, approve=preview["approve"])["measurements_added"], 0)
        latest = self.book()
        self.assertEqual(latest.effective((SCOPE, FIELD, EARLIER))["status"], "candidate")
        self.assertEqual(self.read(calibrated)["value"], "B")
        self.assertNotEqual(calibrated.call({"action": "check", "pin": old_pin, "day": EARLIER})["status"], "ready")
        prior = self.w.broker.stores["private"].read(version=old.version)
        self.assertEqual(prior.query(SCOPE, FIELD, EARLIER)["value"], "A")
        self.assertEqual(prior.parameters[(SCOPE, FIELD)], "first")
        self.assertEqual(latest.parameters[(SCOPE, FIELD)], "strict")
        worker = Worker(calibrated, self.process, idle_interval=10)
        self.assertEqual(worker.step(), {})
        self.assertEqual(self.book().version, latest.version)
        self.assertEqual(calibrate(self.w, SCOPE, strict)["status"], "already_recorded")
        self.assertEqual(self.book().version, latest.version)


if __name__ == "__main__":
    unittest.main()
