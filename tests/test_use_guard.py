"""The last recorded decision is not necessarily clear for current use."""
from dataclasses import replace
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.access import Broker, Profile
from memorystrata.client import Client
from memorystrata.journal import Journal
from memorystrata.measurement import calibrate
from memorystrata.operator import operate
from memorystrata.recall import Navigator
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_access import ASK, record
from test_calibration import fixture as staged_fixture
from test_journal import DAY, apply, event, policy, receipt, review
from test_triage_health_mcp import invoke, open_rpc

NEXT = "2032-01-02"
LATER = "2032-01-03"
VERIFY = {"status": "pending", "reason": "verify_change"}
VERIFY_READ = {**VERIFY, "action_status": "verify_change"}


@unittest.skipUnless(which("git"), "Git required")
class UseGuard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"vault", default_config("unit"))
        self.c = Client(self.w, "unit")
        self.original = self.propose("east", "East", DAY)
        self.decide(DAY, self.original)
        self.propose("other", "Paint", NEXT, key="banner")

    def propose(self, uid, value, day, grade="reported", key="hall"):
        result = self.c.call({"action": "suggest", "id": uid, "anchor": key, "day": day,
                              "value": value, "text": "Use "+value, "grade": grade})
        return result["claim"]

    def decide(self, day, pick):
        slot = {"anchor": "hall", "when": day}
        draft = operate(self.w, "unit", {"action": "review", **slot})
        operate(self.w, "unit", {"action": "decide", **slot, "ticket": draft["ticket"],
                                  "choose": pick, "reason": "checked venue"})

    def read(self, day=NEXT):
        return self.c.call({"action": "read", "anchor": "hall", "day": day})

    def check(self, answer, day=NEXT):
        return self.c.call({"action": "check", "pin": answer["pin"], "day": day})

    def test_new_reader_cannot_use_old_booking_while_change_is_unresolved(self):
        old = self.read()
        self.assertEqual(self.check(old), {"status": "ready"})
        raw = self.c.call({"action": "capture", "id": "move", "text": "Use West"})
        self.assertEqual(self.read()["status"], "pending")
        self.c.call({"action": "assess", "level": "private", "id": "proposal", "outcome": "ok",
                     "receipt": raw["receipt"], "claims": [{"anchor": "hall", "when": NEXT,
                     "id": "second", "grade": "reported", "value": "West", "fragment": "Use West"}]})
        self.assertEqual(self.check(old)["status"], "pending")
        self.c = Client(Workspace(self.w.root), "unit")
        answer = self.read()
        self.assertEqual(answer, VERIFY_READ)
        # A caller looking only at the primary status also stops; no old
        # value or new proof is present for it to use.
        self.assertFalse(answer.get("status") == "ready")
        self.assertNotIn("value", answer)
        self.assertNotIn("pin", answer)
        self.assertEqual(self.check(self.read(DAY), DAY), {"status": "ready"})
        for action in ("start", "recall"):
            result = self.c.call({"action": action, "day": NEXT, "required": ["hall"]})
            self.assertEqual(result, VERIFY_READ)
            self.assertNotIn("East", str(result))
            self.assertNotIn("West", str(result))
            self.assertNotIn(raw["receipt"], str(result))
        for term in ("West", "East"):
            self.assertFalse(self.c.call({"action": "recall", "day": NEXT, "query": term})["items"])
        self.assertEqual(self.c.call({"action": "reflect", "day": NEXT, "anchors": ["hall"]}), VERIFY)
        self.decide(NEXT, "second")
        self.assertNotEqual(self.check(old)["status"], "ready")
        self.assertEqual(self.read()["value"], "West")
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.assertEqual(self.read(DAY)["value"], "East")

    def test_same_day_correction_and_restatement_after_review(self):
        self.propose("guess", "Basement", DAY, "inferred")
        self.propose("copy", "East", DAY)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.propose("move", "South", DAY, "direct")
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(DAY, self.original)
        self.propose("again", "South", DAY)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        self.assertFalse(operate(self.w, "unit", {"action": "queue"})["new_evidence"])

    def test_temporary_denial_is_visible_to_operator(self):
        raw = self.c.call({"action": "capture", "id": "pause", "text": "Not East until Friday"})
        claim = {"id": "exception", "anchor": "hall", "when": DAY, "until": LATER,
                 "grade": "reported", "value": "East", "direction": "against",
                 "fragment": "Not East until Friday"}
        self.c.call({"action": "assess", "level": "private", "id": "no-east", "outcome": "ok",
                     "receipt": raw["receipt"], "claims": [claim]})
        self.assertEqual(self.read(), VERIFY_READ)
        self.assertEqual(self.check(self.read(LATER), LATER), {"status": "ready"})
        queue = operate(self.w, "unit", {"action": "queue"})
        self.assertIn({"anchor": "hall", "when": DAY}, queue["new_evidence"])
        self.decide(DAY, self.original)
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_rejection_and_withdrawal(self):
        self.propose("move", "West", NEXT)
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(NEXT, None)
        self.propose("copy", "West", NEXT)
        self.assertEqual(self.check(self.read()), {"status": "ready"})
        claim = self.propose("another", "South", NEXT)
        self.assertEqual(self.read(), VERIFY_READ)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "undo", "claims": [claim],
                                 "reason": "not supported", "expected": version})
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_undated_standing_change_is_reviewable_but_not_executable(self):
        unknown = self.propose("undated-move", "West", "unknown")
        answer = self.read()
        self.assertEqual(answer, VERIFY_READ)
        self.assertNotIn("value", answer)
        self.assertNotIn("pin", answer)
        self.assertNotIn("West", str(answer))
        self.assertFalse(self.c.call({"action": "recall", "day": NEXT, "query": "West"})["items"])
        self.assertIn({"anchor": "hall", "when": "unknown"}, operate(self.w, "unit",
                      {"action": "queue"})["candidates"])
        with self.assertRaises(Invalid):
            self.decide("unknown", unknown)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "withdraw-undated", "claims": [unknown],
                                 "reason": "found written effective date", "expected": version})
        dated = self.propose("dated-move", "West", NEXT)
        self.decide(NEXT, dated)
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["value"], "West")
        self.assertEqual(self.check(self.read(NEXT)), {"status": "ready"})

    def test_unknown_grade_cannot_clear_a_pending_stop(self):
        old = self.read()
        rpc = open_rpc(self.c)
        fragment = "Stop using the east hall."
        raw, failed = invoke(rpc, "capture", id="stop-source", text=fragment)
        self.assertFalse(failed)
        stop = {"id": "stop", "anchor": "hall", "kind": "stop", "when": "unknown",
                "fragment": fragment, "grade": "reportd"}
        args = {"id": "bad-grade", "level": "private", "receipt": raw["receipt"],
                "outcome": "ok", "claims": [stop]}
        journal = self.w.broker.stores["private"]
        before = journal.read()
        self.assertEqual(invoke(rpc, "assess", **args), ({"status": "denied"}, True))
        self.assertEqual(self.c.call({"action": "assess", **args}), {"status": "denied"})
        # A valid first claim must not be published from a rejected batch.
        first = {**stop, "id": "first", "grade": "direct"}
        mixed = {**args, "id": "mixed", "claims": [first, stop]}
        self.assertEqual(self.c.call({"action": "assess", **mixed}), {"status": "denied"})
        after = journal.read()
        self.assertEqual(after.events, before.events)
        self.assertEqual(after.queue, before.queue)
        self.assertTrue(after.pending("unit", "hall"))
        page, failed = invoke(rpc, "pending", level="private")
        self.assertFalse(failed)
        self.assertEqual([item["receipt"] for item in page["items"]], [raw["receipt"]])
        self.assertEqual(self.check(old), {"status": "pending"})

        # An invalidated old pin alone does not rule out a fresh, usable one.
        fresh = Client(Workspace(self.w.root), "unit")
        self.addCleanup(fresh.close)
        read = {"action": "read", "anchor": "hall", "day": NEXT}
        self.assertEqual(fresh.call(read), {"status": "pending"})
        retry = {**args, "id": "corrected", "claims": [{**stop, "grade": "reported"}]}
        result, failed = invoke(rpc, "assess", **retry)
        self.assertFalse(failed)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(invoke(rpc, "pending", level="private"),
                         ({"status": "ready", "items": []}, False))
        self.assertEqual(fresh.call(read), VERIFY_READ)

    def test_unknown_grade_on_suggest_preserves_the_capture_for_retry(self):
        request = {"action": "suggest", "id": "change", "anchor": "hall", "day": "unknown",
                   "text": "Use West", "value": "West", "grade": "reportd"}
        result = self.c.call(request)
        self.assertEqual(result["status"], "denied")
        self.assertEqual(self.c.call(request), result)
        pending = self.c.call({"action": "pending", "level": "private"})
        self.assertEqual([item["receipt"] for item in pending["items"]], [result["capture"]])
        self.assertEqual(self.read(), {"status": "pending"})
        claim = {"id": "west", "anchor": "hall", "when": "unknown", "grade": "direct",
                 "fragment": request["text"], "value": request["value"]}
        retry = self.c.call({"action": "assess", "id": "retry", "level": "private",
                             "receipt": result["capture"], "outcome": "ok", "claims": [claim]})
        self.assertEqual(retry["status"], "ok")
        self.assertEqual(self.read(), VERIFY_READ)

    def publish_or_bind(self, plan):
        preview = calibrate(self.w, "unit", plan)
        return calibrate(self.w, "unit", plan, approve=preview["approve"])["status"]

    def bind_channel(self, anchor, grade):
        # A disabled threshold does not remove the declared channel.
        rows = policy(threshold=None)
        config = rows[-1]["data"]["config"]
        config["groups"]["pair"]["grade"] = grade
        plan = {"action": "publish", "anchor": anchor, "previous": None, "batch": "first",
                "config": config, "samples": [rows[0]["data"]["sample"]]}
        self.assertEqual(self.publish_or_bind(plan), "published")
        binding = {"action": "bind", "anchor": anchor, "profile": "pair-v1", "source": "pair", "model": "v1"}
        self.assertEqual(self.publish_or_bind(binding), "bound")
        self.c.close()
        self.w = Workspace(self.w.root)
        self.c = Client(self.w, "unit", "pair-v1")
        self.addCleanup(self.c.close)
        return plan

    def test_bound_stop_uses_the_channel_at_assessment_and_survives_its_removal(self):
        plan = self.bind_channel("hall", "source-grade")
        journal = self.w.broker.stores["private"]
        old = self.read()
        capture = {"action": "capture", "id": "end", "text": "Stop using East."}
        rid = self.c.call(capture)["receipt"]
        stop = {"id": "stop", "anchor": "hall", "when": "unknown", "kind": "stop",
                "fragment": capture["text"], "grade": "source-grade"}
        req = {"action": "assess", "id": "end-review", "level": "private",
               "receipt": rid, "outcome": "ok", "claims": [stop]}
        before = journal.read()
        for claims in ([{**stop, "grade": "inferred"}], [{**stop, "anchor": []}],
                       [{k: v for k, v in stop.items() if k != "anchor"}],
                       [stop, {**stop, "id": "other", "anchor": "banner"}]):
            with self.subTest(claims=claims):
                self.assertEqual(self.c.call({**req, "claims": claims}), {"status": "denied"})
        self.assertEqual(journal.read().events, before.events)
        self.assertIn(rid, journal.read().queue)
        self.assertEqual(self.check(old), {"status": "pending"})
        fresh = Client(Workspace(self.w.root), "unit")
        self.addCleanup(fresh.close)
        read = {"action": "read", "anchor": "hall", "day": NEXT}
        self.assertEqual(fresh.call(read), {"status": "pending"})
        accepted = self.c.call(req)
        self.assertEqual(accepted["status"], "ok")
        self.assertEqual(fresh.call(read), VERIFY_READ)
        prior = journal.read()
        config = plan["config"]
        replacement = {**config, "groups": {"replacement": config["groups"]["pair"]}}
        self.assertEqual(self.publish_or_bind({**plan, "previous": "first", "batch": "second",
                                               "config": replacement}), "published")
        current = journal.read()
        self.assertEqual(self.c.call(req), accepted)
        self.assertEqual(journal.read().version, current.version)
        self.assertEqual(self.check(old), {"status": "pending"})
        self.assertEqual(self.read(), VERIFY_READ)
        inputs = journal.inputs()
        rebuilt = Journal.rebuild(self.root/"calibrated.git", inputs)
        self.assertEqual(rebuilt.inputs(), inputs)
        self.assertEqual(rebuilt.read(version=prior.version).cards, prior.cards)
        self.assertEqual(rebuilt.read().cards, current.cards)
        operate(self.w, "unit", {"action": "withdraw", "id": "undo", "claims": ["stop"],
                                 "reason": "Wrong venue", "expected": current.version})
        self.assertEqual(self.read()["value"], "East")
        new = self.c.call({**capture, "id": "later"})["receipt"]
        retry = {**req, "id": "later-review", "receipt": new, "claims": [{**stop, "id": "later-stop"}]}
        self.assertEqual(self.c.call(retry), {"status": "denied"})
        self.assertIn(new, journal.read().queue)
        self.assertEqual(self.read(), {"status": "pending"})

    def check_late_channel(self, when, grade):
        plan = self.bind_channel("banner", grade)
        journal = self.w.broker.stores["private"]
        fragment = "Stop using East."
        rid = self.c.call({"action": "capture", "id": "end", "text": fragment})["receipt"]
        stop = {"id": "stop", "anchor": "hall", "when": when, "kind": "stop",
                "fragment": fragment, "grade": "inferred"}
        req = {"action": "assess", "id": "end-review", "level": "private",
               "receipt": rid, "outcome": "ok", "claims": [stop]}
        self.assertEqual(self.c.call(req)["status"], "ok")
        before = journal.read()
        self.assertEqual(before.raw[rid]["source"], "pair")
        old = self.read()
        self.assertEqual(old["value"], "East")
        self.assertEqual(self.check(old), {"status": "ready"})

        # Only now is the same channel declared for the second field.
        self.assertEqual(self.publish_or_bind({**plan, "anchor": "hall", "batch": "second"}), "published")
        self.assertEqual(self.check(old), {"status": "pending"})
        fresh = Client(Workspace(self.w.root), "unit")
        self.addCleanup(fresh.close)
        new = fresh.call({"action": "read", "anchor": "hall", "day": NEXT})
        if grade == "inferred":
            self.assertEqual(new["value"], "East")
            check = fresh.call({"action": "check", "day": NEXT, "pin": new["pin"]})
            self.assertEqual(check, {"status": "ready"})
        else:
            self.assertEqual(new, VERIFY_READ)
            card = journal.read().cards["unit", "hall", when]
            self.assertEqual(card["estimate"]["reason"], "incomparable_channel")
        rebuilt = Journal.rebuild(self.root/"late.git", journal.inputs())
        self.assertEqual(rebuilt.read(version=before.version).cards, before.cards)
        current = rebuilt.read()
        self.assertEqual(current.cards, journal.read().cards)
        confirmed = current.effective(("unit", "hall", DAY))
        self.assertEqual(current.requires_verification("unit", "hall", NEXT, confirmed), grade != "inferred")

    def test_late_channel_exposes_mislabeled_undated_stop(self):
        self.check_late_channel("unknown", "direct")

    def test_late_channel_exposes_mislabeled_dated_stop(self):
        self.check_late_channel(NEXT, "direct")

    def test_late_matching_channel_preserves_an_actual_inference(self):
        self.check_late_channel("unknown", "inferred")

    def test_undated_stop_blocks_old_value_until_dated_and_decided(self):
        old = self.read()
        self.assertEqual(self.check(old), {"status": "ready"})
        raw = self.c.call({"action": "capture", "id": "stop-source",
                           "text": "Stop using the east hall."})
        stop = {"id": "unknown-stop", "anchor": "hall", "when": "unknown",
                "grade": "reported", "kind": "stop",
                "fragment": "Stop using the east hall."}
        self.c.call({"action": "assess", "level": "private", "id": "stop-assessment",
                     "outcome": "ok", "receipt": raw["receipt"], "claims": [stop]})
        self.assertEqual(self.check(old), {"status": "pending"})

        for action in ("read", "start", "recall", "reflect"):
            if action == "read":
                result = self.read()
            elif action == "reflect":
                result = self.c.call({"action": action, "day": NEXT, "anchors": ["hall"]})
            else:
                result = self.c.call({"action": action, "day": NEXT, "required": ["hall"]})
            with self.subTest(action=action):
                self.assertEqual(result, VERIFY_READ if action != "reflect" else VERIFY)
                self.assertNotIn("East", str(result))

        date_review = operate(self.w, "unit", {"action": "review", "anchor": "hall", "when": "unknown"})
        request = {"action": "date-candidate", "anchor": "hall", "claim": stop["id"],
                   "when": NEXT, "ticket": date_review["ticket"], "reason": "Verified the written stop date."}
        journal = self.w.broker.stores["private"]
        before = journal.read()
        dated = operate(self.w, "unit", request)
        self.assertEqual(dated["status"], "dated_candidate")
        self.assertEqual(operate(self.w, "unit", request), {**dated, "status": "already_dated"})
        with self.assertRaises(Invalid):
            operate(self.w, "unit", {**request, "when": LATER})
        after = journal.read()
        self.assertEqual(after.version, before.version + 3)
        self.assertEqual(after.events[raw["receipt"]], before.events[raw["receipt"]])
        self.assertEqual(after.raw[dated["receipt"]]["trace"], before.raw[raw["receipt"]]["trace"])
        self.assertIn(stop["id"], after.removed)
        self.assertEqual(after.claims[dated["claim"]]["kind"], "stop")
        self.assertNotIn("value", after.claims[dated["claim"]])
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT), VERIFY_READ)
        decision = operate(self.w, "unit", {"action": "review", "anchor": "hall", "when": NEXT})
        self.assertEqual(operate(self.w, "unit", {"action": "decide", "anchor": "hall", "when": NEXT,
                                                   "ticket": decision["ticket"],
                                                   "choose": dated["claim"],
                                                   "reason": "Approved the verified stop boundary."})["status"], "recorded")
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["status"], "absent")
        self.assertEqual(self.read(LATER)["status"], "absent")
        self.assertEqual(self.check(old), {"status": "pending"})
        self.decide(LATER, self.propose("reopen", "West", LATER))
        self.assertEqual(self.read(NEXT)["status"], "absent")
        self.assertEqual(self.read(LATER)["value"], "West")
        inputs = journal.inputs()
        rebuilt = Journal.rebuild(self.root/"rebuilt.git", inputs)
        self.assertEqual(rebuilt.inputs(), inputs)
        self.assertEqual(rebuilt.read().cards, journal.read().cards)

    def test_withdrawing_undated_stop_restores_previous_value(self):
        raw = self.c.call({"action": "capture", "id": "withdraw-stop-source",
                           "text": "Stop using the east hall."})
        stop = {"id": "withdraw-stop", "anchor": "hall", "when": "unknown",
                "grade": "reported", "kind": "stop",
                "fragment": "Stop using the east hall."}
        self.c.call({"action": "assess", "level": "private", "id": "withdraw-stop-assessment",
                     "outcome": "ok", "receipt": raw["receipt"], "claims": [stop]})
        self.assertEqual(self.read(), VERIFY_READ)
        version = operate(self.w, "unit", {"action": "status"})["version"]
        operate(self.w, "unit", {"action": "withdraw", "id": "withdraw-stop-event",
                                  "claims": [stop["id"]], "reason": "The stop was recorded in error.",
                                  "expected": version})
        self.assertEqual(self.read()["value"], "East")
        self.assertEqual(self.check(self.read()), {"status": "ready"})

    def test_cross_partition_access_before_signal(self):
        paths = {k: self.root/(k+".git") for k in ("private", "sensitive")}
        Journal.create(paths["private"], "private").commit(record("a", "East", DAY))
        Journal.create(paths["sensitive"], "sensitive").commit(receipt("b", "West", when=NEXT))
        g = Broker(paths, {"unit": "private"}, policy="r1", admitted=True)
        p = Profile("agent", "small", "sandbox", ("unit",))
        low = g.issue(p)
        self.assertEqual(g.read(low, "unit", "channel", NEXT), ASK)
        self.assertFalse(Navigator(g).recall(low, "unit", NEXT)["items"])
        self.assertEqual(low.taint, "public")
        high = g.issue(replace(p, model_limit="sensitive", clearance="sensitive",
                               environment_limit="sensitive", automatic="sensitive"))
        self.assertEqual(Navigator(g).reflect(high, "unit", NEXT, ["channel"]), VERIFY)
        self.assertEqual(high.taint, "sensitive")
        row = g.read(high, "unit", "channel", NEXT)
        self.assertEqual(row, VERIFY_READ)
        self.assertNotIn("West", str(row))
        self.assertNotIn("East", str(row))
        self.assertEqual(high.taint, "sensitive")

    def test_owner_dates_a_proposal_without_retyping_or_auto_approving(self):
        claim = self.propose("old-date-unset", "West", "unknown")
        admin = lambda action, **p: operate(self.w, "unit", {"action": action, **p})
        slot = {"anchor": "hall", "when": "unknown"}
        seen = admin("review", **slot)
        draft = {"anchor": "hall", "when": NEXT, "claim": claim, "ticket": seen["ticket"],
                 "reason": "Read the signed schedule; effective 2 January"}
        self.assertEqual(self.c.call({"action":"date-candidate", **draft}), {"status":"denied"})
        with self.assertRaises(Invalid):
            admin("date-candidate", **{**draft, "when": "tomorrow"})
        self.propose("concurrent", "More", NEXT, key="other")
        with self.assertRaisesRegex(Invalid, "stale"):
            admin("date-candidate", **draft)
        draft["ticket"] = admin("review", **slot)["ticket"]
        journal = self.w.broker.stores["private"]
        before = journal.read()
        original_rid = before.claims[claim]["receipt"]
        dated = admin("date-candidate", **draft)
        self.assertEqual(dated["status"], "dated_candidate")
        self.assertEqual(admin("date-candidate", **draft), {**dated, "status": "already_dated"})
        with self.assertRaises(Invalid):
            admin("date-candidate", **{**draft, "reason": "a different reason cannot reuse confirmation"})
        replayed = journal.read()
        self.assertEqual(replayed.version, before.version+3)
        self.assertEqual(replayed.events[original_rid], before.events[original_rid])
        self.assertEqual(replayed.raw[dated["receipt"]]["trace"], before.raw[original_rid]["trace"])
        self.assertIn(original_rid, replayed.raw[dated["receipt"]]["text"])
        self.assertIn(draft["reason"], replayed.raw[dated["receipt"]]["text"])
        self.assertIn(claim, replayed.removed)
        self.assertEqual(replayed.claims[dated["claim"]]["fragment"], before.claims[claim]["fragment"])
        self.assertEqual(self.read(), VERIFY_READ)
        self.decide(NEXT, dated["claim"])
        self.assertEqual(self.read(DAY)["value"], "East")
        self.assertEqual(self.read(NEXT)["value"], "West")


class Applicability(unittest.TestCase):
    def flagged(self, rows, day=NEXT):
        b = apply(rows)
        answer = b.query("unit", "channel", day)
        self.assertEqual(answer["status"], "ready")
        confirmed = b.effective(("unit", "channel", answer["from"]))
        return b.requires_verification("unit", "channel", day, confirmed)

    def test_evidence_grades_across_claim_kinds(self):
        base = record("a", "East", DAY)
        for kind in ("state", "stop", "pattern", "event"):
            for when in ("unknown", NEXT):
                rows = receipt("b", None if kind == "stop" else "West", kind=kind, when=when)
                claim = rows[1]["data"]["claims"][0]
                for grade in ("reportd", "inferred", "direct", "reported"):
                    with self.subTest(kind=kind, when=when, grade=grade):
                        claim["grade"] = grade
                        if grade == "reportd":
                            with self.assertRaisesRegex(Invalid, "unknown evidence grade"):
                                apply(base + rows)
                        else:
                            expected = grade != "inferred" and not (kind == "event" and when == "unknown")
                            self.assertEqual(self.flagged(base + rows), expected)

    def test_joint_grade_is_scoped_and_does_not_weaken_a_stop(self):
        params = policy()
        params[-1]["data"]["config"]["groups"]["pair"]["grade"] = "source-grade"
        rows = receipt("a", "A")
        rows[1]["data"]["claims"][0]["grade"] = "source-grade"
        book = apply(params + rows)
        answer = book.query("unit", "channel", NEXT)
        self.assertEqual((answer["value"], answer["confidence"]), ("A", .8))
        for when in ("unknown", NEXT):
            stop = receipt("b", None, kind="stop", when=when)
            stop[1]["data"]["claims"][0]["grade"] = "source-grade"
            self.assertTrue(self.flagged(params + rows + stop))

        raw, assessment = rows
        ordinary = {k: v for k, v in raw["data"].items() if k != "source"}
        for channel in ({}, {"source": "other"}, {"source": "pair", "edition": "v2"},
                        {"source": "pair", "reader": "extra"}):
            with self.subTest(channel=channel), self.assertRaisesRegex(Invalid, "evidence"):
                apply(params + [{**raw, "data": {**ordinary, **channel}}, assessment])
        other_field = [{**e, "data": {**e["data"], "anchor": "other"}} for e in params]
        other_scope = [{**e, "scope": "other"} for e in params]
        for other in ([], other_field, other_scope):
            with self.assertRaisesRegex(Invalid, "unknown evidence grade"):
                apply(other + rows)
        shared = policy(anchor="other", prefix="second")
        shared[-1]["data"]["config"]["groups"]["pair"]["grade"] = "source-grade"
        also = receipt("b", "A", anchor="other")
        also[1]["data"]["claims"][0]["grade"] = "source-grade"
        self.assertEqual(apply(params + shared + also).query("unit", "other", DAY)["confidence"], .8)
        assessment["data"]["claims"][0]["grade"] = "source-grad"
        with self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
            apply(params + rows)

    def test_standard_grades_cannot_override_a_known_channel(self):
        for grade in ("direct", "source-grade", "inferred"):
            params = policy()
            params[-1]["data"]["config"]["groups"]["pair"]["grade"] = grade
            stop = receipt("b", None, kind="stop", when="unknown")
            stop[1]["data"]["claims"][0]["grade"] = "inferred"
            rows = record("a", "A", DAY) + params + stop
            with self.subTest(grade=grade):
                if grade == "inferred":
                    self.assertFalse(self.flagged(rows))
                else:
                    with self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
                        apply(rows)
        raw, assessment = receipt("b", "A")
        claim = assessment["data"]["claims"][0]
        for bad in ({**claim, "anchor": []}, {k: v for k, v in claim.items() if k != "anchor"}):
            with self.subTest(bad=bad), self.assertRaises(Invalid):
                apply(policy() + [raw, {**assessment, "data": {**assessment["data"], "claims": [bad]}}])

    def test_rejected_batch_keeps_all_assessment_state(self):
        raw, assessment = receipt("b", None, kind="stop", when="unknown")
        raw["data"]["targets"] = []
        first = assessment["data"]["claims"][0]
        for bad in (first, {**first, "id": "later", "grade": "inferred"},
                    {**first, "id": "later", "anchor": "other", "grade": "typo"}):
            with self.subTest(bad=bad):
                book = apply(policy() + [raw])
                before = book.progress()
                with self.assertRaises(Invalid):
                    book._assess("attempt", "unit", {**assessment["data"], "claims": [first, bad]})
                self.assertEqual(book.progress(), before)
                self.assertTrue(book.pending("unit", "channel"))
                self.assertFalse(book.claims or book.by_key or book.zones)
                book.accept(assessment)
                self.assertFalse(book.pending("unit", "channel"))
        for outcome in ("partial", "degraded", "rejected"):
            with self.subTest(outcome=outcome):
                book = apply([raw])
                before = book.progress()
                with self.assertRaises(Invalid):
                    book._assess("attempt", "unit", {**assessment["data"], "outcome": outcome})
                self.assertEqual(book.progress(), before)

    def test_late_parameters_cannot_measure_a_different_receipt_version(self):
        for changes in ({"edition": "v2"}, {"reader": "extra"}):
            rows = receipt("a", "A")
            rows[0]["data"].update(changes)
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
                    apply(policy() + rows)
                original = dict(rows[0]["data"])
                book = apply(rows + policy())
                card = book.cards["unit", "channel", DAY]
                self.assertEqual(card["estimate"], {"probabilities": None, "qualified": [],
                                                    "reason": "incomparable_channel"})
                self.assertEqual(card["status"], "candidate")
                self.assertEqual(book.raw["raw-a"], original)
                # The separate check for support challenged by an authority
                # must not qualify the same mismatched receipt either.
                denial = receipt("deny", "A", direction="against", checked=True)
                challenged = apply(rows + denial + policy()).cards["unit", "channel", DAY]
                self.assertNotIn("authority_denial", challenged["causes"])
        self.assertEqual(apply(receipt("a", "A") + policy()).query("unit", "channel", DAY)["confidence"], .8)
        other = receipt("a", "A")
        other[0]["data"]["source"] = "unregistered"
        estimate = apply(policy() + other).cards["unit", "channel", DAY]["estimate"]
        self.assertEqual(estimate["reason"], "unverified_group")

    def test_recalculation_checks_only_active_channels_and_keeps_human_decisions(self):
        change = receipt("b", "B", when=NEXT)
        change[1]["data"]["claims"][0]["grade"] = "reported"
        base = record("a", "A", DAY) + change + receipt("c", "B", when=NEXT) + policy()
        self.assertTrue(self.flagged(base))
        key = "unit", "channel", NEXT
        self.assertEqual(apply(base).cards[key]["estimate"]["reason"], "incomparable_channel")
        reviewed = apply(base + [review("b", ["b", "c"], when=NEXT)])
        self.assertEqual(reviewed.query("unit", "channel", NEXT)["value"], "B")
        self.assertIsNone(reviewed.query("unit", "channel", NEXT)["confidence"])
        removed = event("undo", "withdraw", claims=["b"], actor="owner", reason="Incorrect grade")
        self.assertEqual(apply(base + [removed]).query("unit", "channel", NEXT)["confidence"], .8)

    def test_unrelated_channel_conflict_does_not_strengthen_a_genuine_inference(self):
        base = record("a", "A", DAY)
        base[0]["data"].pop("source")
        inferred = policy()
        inferred[-1]["data"]["config"]["groups"]["pair"]["grade"] = "inferred"
        for when in ("unknown", NEXT):
            stop = receipt("b", None, kind="stop", when=when)
            stop[1]["data"]["claims"][0]["grade"] = "inferred"
            with self.subTest(when=when):
                # A mismatch on a different, non-challenging claim in
                # this slot cannot turn a genuine guess into a change.
                same = receipt("c", "A", when=when)
                rows = base + stop + same + inferred
                self.assertEqual(apply(rows).cards["unit", "channel", when]["estimate"]["reason"],
                                 "incomparable_channel")
                self.assertFalse(self.flagged(rows))

    def test_staged_grade_needs_both_axes_and_the_reader_version(self):
        cfg, samples = staged_fixture(threshold=None)
        groups = cfg["groups"]
        groups["source"]["version"] = "v2"
        for group in groups.values():
            group["grade"] = "measured"
        audits = [event(row["event"], "audit", anchor="channel", sample=row) for row in samples]
        params = event("params", "parameters", anchor="channel", previous=None,
                       audits=[a["id"] for a in audits], config=cfg)
        base = audits + [params] + record("a", "A", DAY)
        raw, assessment = receipt("b", "B", when=NEXT)
        raw["data"]["source"] = "source"
        assessment["data"]["claims"][0]["grade"] = "measured"
        with self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
            apply(base + [raw, assessment])  # missing reader
        raw["data"]["reader"] = "reader"
        book = apply(base + [raw, assessment])
        self.assertEqual(book.cards["unit", "channel", NEXT]["estimate"]["probabilities"]["B"], .74)
        self.assertTrue(self.flagged(base + [raw, assessment]))  # no automatic threshold
        for changes in ({"reader": "source"}, {"source": "reader"}, {"edition": "v2"},
                        {"source": "other"}, {"reader": "other"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
                apply(base + [{**raw, "data": {**raw["data"], **changes}}, assessment])
        groups["reader"]["grade"] = "other"
        with self.assertRaisesRegex(Invalid, "evidence channel mismatch"):
            apply(base + [raw, assessment])

    def test_timing_and_polarity(self):
        base = record("a", "East", DAY)
        for expected, value, args in (
                (True, "East", {"direction": "against"}),
                (False, "West", {"direction": "against"}),
                (True, None, {"kind": "stop"}),
                (True, None, {"when": "unknown", "kind": "stop"}),
                (False, None, {"when": "unknown", "kind": "stop", "direction": "against"}),
                (True, "West", {"kind": "event"}),
                (False, "West", {"when": LATER}),
                (True, "West", {"when": "unknown"}),
                (False, "East", {"when": "unknown"}),
                (False, "West", {"when": "unknown", "kind": "event"}),
                (False, "West", {"anchor": "posters"}),
                (False, "East", {})):
            with self.subTest(value=value, args=args):
                self.assertEqual(self.flagged(base+receipt("b", value, **{"when": NEXT, **args})), expected)
        short = receipt("b", "West", when=NEXT)
        short[1]["data"]["claims"][0]["until"] = LATER
        self.assertTrue(self.flagged(base+short))
        self.assertFalse(self.flagged(base+short, LATER))
        self.assertFalse(self.flagged(base+receipt("b", "West", kind="event", when=NEXT), LATER))
        self.assertFalse(self.flagged(base+short+record("c", "East", LATER), LATER))

        checked_stop = receipt("stop", None, kind="stop", when="unknown", checked=True)
        checked_stop[1]["data"]["claims"][0]["grade"] = "inferred"
        self.assertTrue(self.flagged(base + checked_stop))

    def test_calibration_review_and_checked_denial(self):
        base = policy(threshold=.9)+record("a", "A", DAY)
        self.assertFalse(self.flagged(base+receipt("b", "B", when=NEXT)))
        self.assertTrue(self.flagged(base+receipt("b", "B", when=NEXT, checked=True)))
        self.assertTrue(self.flagged(base+receipt("b", "A", direction="against", when=NEXT, checked=True)))
        self.assertTrue(self.flagged(base+receipt("c", "Other", when=NEXT)))
        denial = receipt("b", "A", direction="against", when=NEXT)
        self.assertFalse(self.flagged(base+denial))
        self.assertTrue(self.flagged(policy()+record("a", "A", DAY)+denial))
        self.assertTrue(self.flagged(policy(threshold=None)+record("a", "A", DAY)+denial))
        base = record("a", "East", DAY)+receipt("b", "West", when=NEXT)
        self.assertFalse(self.flagged(base+[review(None, ["b"], when=NEXT)]))
        self.assertTrue(self.flagged(base+[review(None, ["b"], when=NEXT)]
                                     +receipt("c", "East", when=NEXT, direction="against")))
