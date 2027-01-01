"""A decision to reject is evidence about those options, not owner approval."""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority, storage
from memorystrata.journal import Journal, attestation, read_snapshot
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, answer, event, policy, receipt, review


KEY = ("unit", "channel", DAY)


@unittest.skipUnless(which("git"), "Git is required")
class Rejection(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"workspace", default_config("unit"))
        self.j = self.w.broker.stores["private"]
        self.j.commit(policy()+receipt("a", "A"))
        self.no = review(None, ["a"])
        self.both = receipt("b1", "B")+receipt("b2", "B")

    def test_different_eligible_choice_is_automatic_not_human(self):
        self.j.commit([self.no])
        rejected = self.j.read()
        self.assertEqual(answer(rejected)["status"], "absent")
        self.assertEqual(rejected.events["review"]["data"]["attestation"]["format"], "rejection")
        self.j.commit(self.both)
        b = self.j.read()
        value = answer(b)
        self.assertEqual(value["value"], "B")
        self.assertAlmostEqual(value["confidence"], .8)
        self.assertEqual(value["sources"], ["raw-b1", "raw-b2"])
        self.assertIsNone(value["review"])
        self.assertEqual(b.effective(KEY)["prior_rejection"], "review")
        self.assertEqual(answer(self.j.read(version=rejected.version))["status"], "absent")
        queue = operate(self.w, "unit", {"action": "queue"})
        self.assertFalse(queue["new_evidence"] or queue["urgent"] or queue["candidates"])
        _, head = authority.load(self.j.path)
        latest = next(iter(head.latest.values()))
        self.assertNotIn("decision", latest)
        self.assertTrue(set(value["sources"]) <= {e["source"] for e in latest["evidence"]})
        saved = authority.export(self.j.path)
        storage.restore(self.root/"archive.sqlite", saved)
        self.assertEqual(answer(read_snapshot(storage.load(self.root/"archive.sqlite")[0])[2]), value)
        rebuilt = Journal.rebuild(self.root/"copy.git", self.j.inputs())
        self.assertEqual(authority.export(rebuilt.path), saved)
        stricter = policy()[-1]
        stricter["id"] = "strict"
        stricter["data"].update(previous="p")
        stricter["data"]["config"]["threshold"] = .95
        self.j.commit([stricter])
        self.assertEqual(answer(self.j.read())["status"], "absent")
        original = policy()[-1]
        original["id"] = "restore"
        original["data"]["previous"] = "strict"
        self.j.commit([original])
        self.assertEqual(answer(self.j.read())["value"], "B")
        self.j.commit([review("b1", ["a", "b1", "b2"], uid="recheck")])
        after = self.j.read()
        self.assertEqual(after.events["recheck"]["data"]["attestation"]["previous"], "review")
        self.assertEqual(answer(after)["review"], "recheck")

    def test_weak_copy_and_authoritative_challenge(self):
        self.j.commit([self.no]+receipt("copy", "A"))
        self.assertEqual(answer(self.j.read())["status"], "absent")
        self.assertFalse(self.j.read().needs_review(KEY))
        self.j.commit(receipt("checked", "A", checked=True))
        self.assertEqual(answer(self.j.read())["status"], "disputed")
        self.assertIn("rejection_challenged", self.j.read().effective(KEY)["causes"])
        self.j.commit([event("remove", "withdraw", claims=["checked"], actor="owner", reason="not current")])
        self.assertEqual(answer(self.j.read())["status"], "absent")
        self.j.commit(receipt("change", "A", when="2032-01-03"))
        self.assertEqual(answer(self.j.read(), day=3)["value"], "A")

    def test_previous_rejection_is_not_a_permit_to_restore_that_option(self):
        self.j.commit([self.no])
        _, head = authority.load(self.j.path)
        latest = next(iter(head.latest.values()))
        fake = deepcopy(latest)
        fake["revision"] += 1
        del fake["decision"]
        fake.update(status="accepted", value="A", confidence=.9)
        fake["extensions"]["project"].update(
            prior_rejection="review", review=None, kind="state", status="ready", value="A")
        with self.assertRaisesRegex(Invalid, "cannot replace human review"):
            head._record(fake, latest["updated_at"])

    def test_real_approval_cannot_be_removed_by_opaque_metadata(self):
        self.j.commit([review("a", ["a"])])
        _, head = authority.load(self.j.path)
        latest = next(iter(head.latest.values()))
        fake = deepcopy(latest)
        fake["revision"] += 1
        del fake["decision"]
        fake["extensions"]["project"].update(prior_rejection="review", review=None)
        with self.assertRaisesRegex(Invalid, "cannot replace human review"):
            head._record(fake, latest["updated_at"])
        self.j.commit(receipt("copy", "A")+[
            event("gone", "withdraw", claims=["a"], actor="owner", reason="misread")])
        self.assertEqual(answer(self.j.read())["status"], "disputed")

    def test_wrong_outcome_and_old_tags_leave_original_intact(self):
        before = authority.export(self.j.path)
        for tag in ("decision-2", "rejection-1", "decision", "unknown"):
            old = deepcopy(self.no)
            old["data"]["attestation"] = {**attestation(self.j.read(), old, "private"), "format": tag}
            with self.subTest(tag=tag), self.assertRaisesRegex(Invalid, "review receipt"):
                self.j.commit([old])
            self.assertEqual(authority.export(self.j.path), before)
        self.j.commit([self.no]+self.both)
        self.j.commit([review("b1", ["a", "b1", "b2"], uid="followup")])
        s = self.j.read()
        self.assertEqual(s.events["followup"]["data"]["attestation"]["prior_state"], "ready")
        self.assertEqual(answer(s)["value"], "B")
        fresh = Journal.rebuild(self.root/"current.git", self.j.inputs())
        self.assertEqual(authority.export(fresh.path), authority.export(self.j.path))
