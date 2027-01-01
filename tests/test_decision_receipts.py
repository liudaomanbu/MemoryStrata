from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority
from memorystrata.book import Book
from memorystrata.client import Client
from memorystrata.journal import Journal, parse, reconstruct, stable
from memorystrata.ledger import package
from memorystrata.operator import operate
from memorystrata.wire import Invalid, sha
from memorystrata.workspace import Workspace, default_config
from test_client import suggest
from test_journal import answer, DAY, receipt, review, event


class ReviewBasis(unittest.TestCase):
    def test_incremental_basis_matches_legacy_array_at_every_prefix(self):
        book = Book()
        source_events = receipt("old", "A") + [
            event("foreign-a", "capture", scope="other", origin="fixture", edition="v1",
                  text="Different scope", targets=[]),
            event("attention", "signal", anchor="channel", interaction="turn",
                  stage="adopted", reference=2),
            review("old", ["old"]),
        ] + receipt("replacement", "B") + [
            review("replacement", ["old", "replacement"], uid="next-review")
        ]
        accepted = []
        for e in [*source_events, None]:
            for scope in ("unit", "other", "empty"):
                legacy = sha(stable([prior["id"] for prior in accepted
                                     if prior["scope"] == scope and prior["op"] != "signal"]))
                self.assertEqual(book.review_basis(scope), legacy)
                self.assertEqual(book.review_basis(scope), legacy)  # observing does not mutate the prefix
            if e is not None:
                before = book.review_basis(e["scope"])
                fork = deepcopy(book)
                book.accept(e)
                self.assertEqual(fork.review_basis(e["scope"]), before)
                accepted.append(e)


@unittest.skipUnless(which("git"), "requires Git")
class ReviewReceipts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.journal = Journal.create(self.root/"store.git")

    def test_full_receipt_is_recomputed_not_caller_asserted(self):
        events = receipt("a", "A", checked=True)+receipt("b", "B", checked=True)
        first = review("a", ["a", "b"])
        change = review("b", ["a", "b"], uid="revision")
        self.journal.commit(events+[first, change])
        b = self.journal.read()
        proof = b.events["review"]["data"]["attestation"]
        self.assertEqual(proof["selected"]["value"], "A")
        self.assertEqual(proof["conflicts"], ["authorities_disagree"])
        self.assertEqual(proof["effective"], DAY)
        self.assertEqual(proof["level"], "private")
        self.assertEqual(proof["sources"][0]["source_sha256"], sha(stable(events[0])))
        updated = b.events["revision"]["data"]["attestation"]
        self.assertEqual((updated["previous"], updated["prior_value"]), ("review", "A"))
        self.assertEqual(updated["selected"]["value"], "B")
        self.assertEqual(self.journal.commit([first]), self.journal.commit([b.events["review"]]))
        bad = parse(self.journal.inputs())
        bad["journal"]["events"][-1]["data"]["attestation"]["selected"]["value"] = "C"
        bad["sha256"] = sha(stable(bad["journal"]))
        with self.assertRaisesRegex(Invalid, "review receipt"):
            Journal.rebuild(self.root/"invalid.git", stable(bad))
        self.assertFalse((self.root/"invalid.git").exists())
        forged = deepcopy(first)
        forged["id"] = "forged"
        forged["data"]["attestation"] = proof
        with self.assertRaises(Invalid):
            self.journal.commit([forged])

    def test_withdrawal_only_respects_supported_reviewed_sources(self):
        events = receipt("a", "A")+[review("a", ["a"])]+receipt("copy", "A")
        remove = event("take-back", "withdraw", actor="owner", reason="misread", claims=["a"])
        self.journal.commit(events+[remove])
        self.assertEqual(answer(self.journal.read())["status"], "disputed")
        self.journal.commit([review("copy", ["a", "copy"], uid="again")])
        self.assertEqual(answer(self.journal.read())["value"], "A")
        also = Journal.create(self.root/"two.git")
        also.commit(receipt("a", "A")+receipt("copy", "A")+[review("a", ["a", "copy"]), remove])
        self.assertEqual(answer(also.read())["value"], "A")

    def test_legacy_projection_is_rejected_and_current_answer_needs_support(self):
        events = receipt("a", "A")+[review("a", ["a"])]+receipt("other", "A")
        remove = event("withdraw", "withdraw", actor="owner", reason="misread", claims=["a"])
        prior = self.root/"prior.git"
        with self.assertRaisesRegex(Invalid, "missing review receipt"):
            snap = reconstruct("private", events+[remove])[0]
            authority.restore(prior, package(snap))
        self.assertFalse(prior.exists())

        # The current writer provides the review receipt; reconstruction
        # preserves it and the reviewed-support boundary after withdrawal.
        self.journal.commit(events)
        self.assertEqual(self.journal.read().cards["unit", "channel", DAY]["status"], "ready")
        self.journal.commit([remove])
        recorded = self.journal.read()
        replay_events = [recorded.events[e["id"]] for e in events+[remove]]
        snap = reconstruct("private", replay_events)[0]
        authority.restore(prior, package(snap))
        restored = Journal(prior)
        book = restored.read()
        self.assertEqual(book.cards["unit", "channel", DAY]["status"], "disputed")
        self.assertIn("review_support_withdrawn", book.cards["unit", "channel", DAY]["causes"])
        self.assertEqual(answer(book)["status"], "disputed")
        self.assertEqual(book.events["review"]["data"]["attestation"],
                         recorded.events["review"]["data"]["attestation"])
        restored.commit([review("other", ["a", "other"], uid="new")])
        self.assertEqual(answer(restored.read())["status"], "ready")

    def test_rejection_records_no_choice(self):
        self.journal.commit(receipt("a", "A")+[review(None, ["a"])])
        b = self.journal.read()
        self.assertIsNone(b.events["review"]["data"]["attestation"]["selected"])
        self.assertEqual(answer(b)["status"], "absent")

    def test_unreviewed_disagreement_is_discoverable(self):
        w = Workspace.create(self.root/"workspace", default_config("unit"))
        c = Client(w, "unit")
        first = c.call(suggest())
        slot = {"anchor": "channel", "when": DAY}
        review_data = operate(w, "unit", {"action": "review", **slot})
        req = {"action": "decide", "ticket": review_data["ticket"], "choose": first["claim"],
               "reason": "check", **slot}
        self.assertEqual(operate(w, "unit", req)["status"], "recorded")
        c.call(suggest("other", "B"))
        self.assertEqual(operate(w, "unit", {"action": "queue"})["new_evidence"], [slot])
        self.assertEqual(operate(w, "unit", req)["status"], "already_recorded")
