"""Synthetic partial review keeps pending facts unusable until explicit field approval."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.console import Console
from memorystrata.intake import intake
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from memorystrata.worker import LocalModel, Worker


@unittest.skipUnless(which("git"), "Git required")
class PartialReview(unittest.TestCase):
    scope = "unit"
    earliest = "2031-06-01"
    day = "2031-06-12"
    old = {"room.access": "Old access rule", "room.rollout": "Rollout on hold"}
    accepted = "Gate staff must sign out a key before entry. During evacuation this does not apply."
    alternative = "Only the on-duty steward may take the key."
    unresolved = "Whether to deploy the new gate is undecided."
    resolved = "The approved rollout will remain local to the test building."

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"ledger", default_config(self.scope))
        self.c = Client(self.w, self.scope)
        for i, (key, value) in enumerate(self.old.items()):
            reply = self.c.call({"action": "suggest", "id": f"old-{i}", "anchor": key, "day": self.earliest,
                                 "value": value, "text": value})
            draft = self.owner("review", anchor=key, when=self.earliest)
            self.owner("decide", anchor=key, when=self.earliest, ticket=draft["ticket"],
                       choose=reply["claim"], reason="Independent synthetic prior review")
        self.pins = {key: self.c.call({"action": "read", "anchor": key, "day": self.day})["pin"]
                     for key in self.old}

    def owner(self, action, **params):
        return operate(self.w, self.scope, {"action": action, **params})

    def intake(self, name="mixed", targets=None):
        p = self.root/(name+".txt")
        p.write_text("\n\n".join((self.accepted, self.alternative, self.unresolved, self.resolved)),
                     encoding="utf8")
        opts = {"path": p, "external": name, "targets": list(self.old) if targets is None else targets}
        preview = intake(self.w, self.scope, **opts)
        return intake(self.w, self.scope, approve=preview["approve"], **opts)["receipt"]

    def claim(self, cid, anchor, quote, day=None):
        return {"id": cid, "anchor": anchor, "fragment": quote, "value": quote,
                "grade": "reported", "when": day or self.day}

    def submit(self, rid, uid, claims, outcome="partial"):
        return self.owner("submit", expected=self.owner("status")["version"], events=[
            {"id": uid, "op": "assess", "data": {"receipt": rid, "outcome": outcome, "claims": claims}}])

    def state(self, client, key):
        return client.call({"action": "read", "anchor": key, "day": self.day})

    def test_staging_conflict_review_and_restore_preserve_per_field_block(self):
        rid = self.intake()
        a, b = "room.access", "room.rollout"
        self.submit(rid, "partial-one", [self.claim("first", a, self.accepted, "unknown")])
        self.assertEqual([self.state(self.c, k)["status"] for k in self.old], ["pending", "pending"])
        self.assertEqual(self.owner("status")["progress"]["pending"], 1)
        draft = self.owner("partial-review", receipt=rid, anchor=a)
        self.assertEqual(draft["candidates"][0]["when"], "unknown")
        self.assertEqual(draft["candidates"][0]["value"], self.accepted)
        self.assertEqual(self.owner("queue")["pending"][0]["receipt"], rid)
        with self.assertRaises(Invalid):
            self.owner("partial-review", receipt=rid, anchor=b)

        self.submit(rid, "partial-conflict", [self.claim("second", a, self.alternative)])
        with self.assertRaisesRegex(Invalid, "stale partial review ticket"):
            self.owner("partial-decide", receipt=rid, anchor=a, ticket=draft["ticket"], choose="first",
                       when=self.day, reason="Checked the dated source")
        self.w = Workspace(self.w.root)
        self.c = Client(self.w, self.scope)
        draft = self.owner("partial-review", receipt=rid, anchor=a)
        self.assertEqual({row["id"] for row in draft["candidates"]}, {"first", "second"})
        opts = dict(receipt=rid, anchor=a, ticket=draft["ticket"], choose="first", when=self.day,
                    reason="Independently checked rule, its exception and its effective day")
        self.assertEqual(self.owner("partial-decide", **opts)["status"], "recorded")
        self.assertEqual(self.owner("partial-decide", **opts)["status"], "already_recorded")
        q = self.owner("queue")["pending"]
        self.assertEqual(q[0]["partial_approved"], [a])
        fresh = Client(Workspace(self.w.root), self.scope)
        approved = self.state(fresh, a)
        self.assertEqual(approved["value"], self.accepted)
        self.assertEqual(fresh.call({"action": "check", "pin": approved["pin"], "day": self.day})["status"], "ready")
        self.assertEqual(self.state(fresh, b)["status"], "pending")
        self.assertNotIn("value", self.state(fresh, b))
        self.assertNotEqual(fresh.call({"action": "check", "pin": self.pins[b], "day": self.day})["status"], "ready")

        self.submit(rid, "last-partial", [self.claim("last-option", b, self.resolved)])
        self.assertEqual(self.state(fresh, b)["status"], "pending")
        self.assertEqual(self.owner("status")["progress"]["pending"], 1)
        last = self.owner("partial-review", receipt=rid, anchor=b)
        self.owner("partial-decide", receipt=rid, anchor=b, ticket=last["ticket"], choose="last-option",
                   when=self.day, reason="Later written authorization verified independently")
        self.assertEqual(self.owner("status")["progress"]["pending"], 0)
        self.assertEqual(self.state(Client(Workspace(self.w.root), self.scope), b)["value"], self.resolved)

    def test_each_human_review_releases_only_one_sources_block_even_after_restart(self):
        rid = self.intake()
        a, b = "room.access", "room.rollout"
        self.submit(rid, "stage-one", [self.claim("one", a, self.accepted)])
        with self.assertRaisesRegex(Invalid, "separate field decisions"):
            self.submit(rid, "premature-close", [], "ok")
        other = self.intake("other")
        self.submit(other, "stage-other", [self.claim("alternate-source", a, self.alternative)])
        first = self.owner("partial-review", receipt=rid, anchor=a)
        self.assertEqual(first["other_blockers"], [other])
        stale = self.owner("partial-review", receipt=other, anchor=a)
        first_decision = self.owner("partial-decide", receipt=rid, anchor=a, ticket=first["ticket"],
                                    choose="one", when=self.day, reason="This source reviewed only")
        evidence = self.owner("receipt", id=first_decision["decision"])["data"]["attestation"]
        self.assertEqual(evidence["partial_selection"]["other_source_blockers"], [other])

        self.w = Workspace(self.w.root)
        self.c = Client(self.w, self.scope)
        self.assertEqual(self.owner("status")["progress"]["pending"], 2)
        for k in (a, b):
            self.assertEqual(self.state(self.c, k)["status"], "pending")
            self.assertNotIn("value", self.state(self.c, k))
        with self.assertRaisesRegex(Invalid, "stale partial review ticket"):
            self.owner("partial-decide", receipt=other, anchor=a, ticket=stale["ticket"],
                       choose="alternate-source", when=self.day, reason="Must see the new evidence first")
        now = self.owner("partial-review", receipt=other, anchor=a)
        self.assertEqual(now["other_blockers"], [])
        self.assertTrue(any(card.get("value") == self.accepted for card in now["current"]))
        self.owner("partial-decide", receipt=other, anchor=a, ticket=now["ticket"],
                   choose="alternate-source", when=self.day,
                   reason="Compared overlapping originals and resolved the conflicting rule")
        self.assertEqual(self.state(self.c, a)["value"], self.alternative)
        self.assertEqual(self.state(self.c, b)["status"], "pending")
        self.assertEqual(self.owner("status")["progress"]["pending"], 2)

    def test_invalid_or_full_coverage_does_not_silently_become_partial(self):
        rid = self.intake()
        a, b = "room.access", "room.rollout"
        with self.assertRaises(Invalid):
            self.submit(rid, "outside", [self.claim("outside-claim", "room.other", self.accepted)])
        with self.assertRaises(Invalid):
            self.submit(rid, "invented-value", [dict(self.claim("bad", a, self.accepted), value="faked")])
        complete = [self.claim("a", a, self.accepted), self.claim("b", b, self.resolved)]
        with self.assertRaisesRegex(Invalid, "full-coverage"):
            self.submit(rid, "incorrect-mode", complete)
        self.submit(rid, "normal-full", complete, "ok")
        self.assertEqual(self.owner("status")["progress"]["pending"], 0)
        book = self.w.broker.stores["private"].read()
        self.assertEqual([book.effective((self.scope, k, self.day))["status"] for k in self.old],
                         ["candidate", "candidate"])

    def test_authorized_local_worker_stages_without_publishing_or_reprocessing(self):
        a, b = "room.access", "room.rollout"
        port = 12347   # configured loopback role; classification is a fixture
        opts = iter(["9", "fixture", str(port), "YES", ""])
        Console(self.w, self.scope, ask=lambda _: next(opts), say=lambda _: None).loop()
        self.w = Workspace(self.w.root)
        self.c = Client(self.w, self.scope)
        rid = self.intake()

        digest = Client(self.w, self.scope, "digest")
        processor = LocalModel(digest, port, 5, review_undated=True)
        replies = iter([{"outcome": "ok", "claims": [
            {"anchor": a, "when": "unknown", "passage": 0}]}, {"verdict": "confirmed"}])
        processor._exchange = lambda *args, **kw: next(replies)
        worker = Worker(digest, processor)
        self.assertEqual(worker.step(1), {"partial": 1})
        self.assertEqual(worker.step(1), {})
        q = self.owner("queue")["pending"]
        self.assertEqual(q[0]["receipt"], rid)
        self.assertEqual([x["anchor"] for x in q[0]["partial_candidates"]], [a])
        self.assertEqual(self.owner("partial-review", receipt=rid, anchor=a)["remaining"], [a, b])
        self.assertEqual([self.state(self.c, k)["status"] for k in self.old], ["pending", "pending"])
        self.assertFalse([c for c in self.w.broker.stores["private"].read().claims.values()
                          if c["receipt"] == rid])

    def test_console_reviews_only_the_explicitly_chosen_field(self):
        rid = self.intake()
        a, b = "room.access", "room.rollout"
        self.submit(rid, "stage-access", [self.claim("first", a, self.accepted, "unknown")])
        answers = iter(["1", "1", "A", "1", self.day, "Checked the effective day and exceptions", "YES"])
        Console(self.w, self.scope, ask=lambda _: next(answers), say=lambda _: None).pending()
        self.assertEqual(self.state(self.c, a)["value"], self.accepted)
        self.assertEqual(self.state(self.c, b)["status"], "pending")
        pending = self.owner("queue")["pending"][0]
        self.assertEqual(pending["partial_approved"], [a])
