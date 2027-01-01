from contextlib import closing
import json
from pathlib import Path
from shutil import which
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.access import Broker, Profile
from memorystrata.journal import Journal
from memorystrata.recall import Lexicon, Navigator, attention, review_metrics, review_queue
from memorystrata.wire import Invalid, sha
from memorystrata.journal import stable
from test_journal import DAY, receipt, review, event, apply


def key(name, value):
    return receipt(name, value, anchor=name) + [review(name, [name], uid="review-"+name, anchor=name)]


@unittest.skipUnless(which("git"), "requires Git")
class LiteralFormatTests(unittest.TestCase):
    def test_literal_header_mismatch_uses_current_words_without_reading_postings(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Journal.create(root / "private.git", "private")
        store.commit(key("file", "retryable input"))
        gate = Broker({"private": root / "private.git"}, {"unit": "private"},
                      policy="test", admitted=False)
        user = gate.issue(Profile("guest", "stub", "system", ("unit",)))
        nav = Navigator(gate)
        def show(**options):
            return nav.recall(user, "unit", DAY, query="retry", **options)
        version = store.read().version
        index = Lexicon(root / "synthetic.sqlite")
        expected = show()
        self.assertEqual(expected["items"][0]["anchor"], "file")
        self.assertEqual(show(index=index, build=True), expected)
        with closing(sqlite3.connect(index.path)) as db:
            header = json.loads(db.execute("SELECT header FROM metadata").fetchone()[0])
            self.assertEqual(header["format"], "literal-trigram")
            for tag in ("literal-trigram-v1", "other"):
                with self.subTest(tag=tag), db:
                    db.execute("UPDATE metadata SET header=?", (stable({**header, "format": tag}),))
                    db.commit()
                    with patch.object(index, "_entries", side_effect=AssertionError("read stale postings")):
                        self.assertEqual(show(index=index), expected)
        self.assertEqual(store.read().version, version)


@unittest.skipUnless(which("git"), "requires Git")
class RecallTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        paths = {k: Path(self.root) / (k+".git") for k in ("private", "sensitive")}
        self.low, self.high = [Journal.create(path, level) for level, path in paths.items()]
        self.low.commit(key("file", "retryable input") + key("format", "共用模板") +
                        receipt("hidden", "guess", anchor="not-confirmed"))
        gate = Broker(paths, {"unit": "private"}, policy="test", admitted=False)
        self.user = gate.issue(Profile("guest", "stub", "system", ("unit",)))
        self.nav = Navigator(gate)

    def show(self, **kwargs):
        return self.nav.recall(self.user, "unit", DAY, **kwargs)

    def test_boundaries(self):
        full = self.show()
        self.assertEqual(len(full["items"]), 2)
        self.assertNotIn("guess", str(full))
        self.assertEqual(self.show(query="模")["items"][0]["anchor"], "format")
        self.assertEqual(self.show(query="ＲＥＴＲＹ")["items"][0]["anchor"], "file")
        self.high.commit(key("file", "confidential"))
        result = self.show(query="retry")
        self.assertEqual(result["items"], [])
        restricted = self.show(required=["file"])
        self.assertEqual(restricted, {"status": "permission_required", "required_level": "sensitive"})
        self.assertEqual(self.show()["items"][0]["anchor"], "format")
        self.assertNotIn("file", str(self.show()))

    def test_delete_stale_or_corrupt_index(self):
        path = Path(self.root)/"lookup.sqlite"
        index = Lexicon(path)
        want = self.show(query="retry")
        self.assertEqual(self.show(query="retry", index=index, build=True), want)
        self.assertEqual(self.show(query="retry", index=index), want)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM postings")
        self.assertEqual(self.show(query="retry", index=index), want)
        path.unlink()
        self.assertEqual(self.show(query="retry", index=index), want)
        self.show(index=index, build=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE metadata SET header='different-dimension'")
        self.assertEqual(self.show(query="retry", index=index), want)
        self.high.commit(key("file", "private"))
        self.assertEqual(self.show(query="retry", index=index)["items"], [])

    def test_token_budget_warning_and_reflect(self):
        self.assertEqual(self.show(budget=12, required=["file"]), {"status": "budget_exceeded"})
        compiled = self.nav.reflect(self.user, "unit", DAY, ["file", "format"])
        self.assertEqual(compiled["status"], "compiled")
        self.assertEqual(len(compiled["citations"]), 2)
        self.assertEqual(self.nav.reflect(self.user, "unit", DAY, ["not-confirmed"])["status"], "absent")
        self.low.commit(receipt("a", "A", anchor="alarm", checked=True)
                        +receipt("b", "B", anchor="alarm", checked=True))
        item = self.show(lines=1)["items"][0]
        self.assertEqual(item["status"], "disputed")
        self.assertNotIn("value", item)
        result = self.nav.reflect(self.user, "unit", DAY, ["file", "alarm"])
        self.assertEqual(result, {"status": "disputed", "warnings": ["alarm"]})

    def test_newlines_in_required_text_count_as_separate_lines(self):
        self.low.commit(key("break", "first\rsecond\u2028three\r\n四"))
        self.assertEqual(self.show(lines=3, required=["break"]), {"status": "budget_exceeded"})
        self.assertEqual(self.show(lines=4, required=["break"])["items"][0]["anchor"], "break")

    def test_no_feedback_loop(self):
        signals = [event("signal-"+str(i), "signal", anchor="file", interaction="turn",
                         stage=tag, reference=3)
                   for i, tag in enumerate(["hit", "injected", "adopted", "mentioned", "unknown"])]
        before = self.low.read()
        self.low.commit(signals)
        after = self.low.read()
        self.assertEqual(before.cards, after.cards)
        a = attention(after, "unit", "file", "2032-01-02", 1)
        self.assertEqual(a["unique"], 1)
        self.assertAlmostEqual(a["heat"], .5)
        self.assertEqual(self.show(lines=1, pinned=["format"])["items"][0]["anchor"], "format")

    def test_neutral_ranking_skips_signal_counts_but_explicit_decay_still_uses_them(self):
        self.low.commit([event("signal", "signal", anchor="format", interaction="turn",
                               stage="mentioned", reference=6)])
        with patch("memorystrata.recall.attention", wraps=attention) as count:
            self.assertEqual(self.show(lines=1)["items"][0]["anchor"], "file")
            count.assert_not_called()
            self.assertEqual(self.show(lines=1, half_life=3)["items"][0]["anchor"], "format")
            self.assertTrue(count.called)


class ReviewTests(unittest.TestCase):
    def test_ordinary_budget_does_not_hide_a_conflict(self):
        b = apply(receipt("a", "A", checked=True)+receipt("b", "B", checked=True)
                  +receipt("c", "C", anchor="third")+receipt("d", "D", anchor="fourth"))
        pool = [sha(stable(["unit", anchor, DAY]))[:32] for anchor in ("third", "fourth")]
        ranking = {uid: {"impact": i, "difficulty": 1, "activity": 2, "conflict": 0}
                   for i, uid in enumerate(pool)}
        queue = review_queue(b, "unit", quota=1, ranking=ranking, alternate=pool)
        self.assertEqual(len(queue["urgent"]), 1)
        self.assertEqual(len(queue["ordinary"]), 1)
        self.assertEqual(len(queue["disagreements"]), 2)
        self.assertFalse(review_queue(b, "unit", quota=1, ignored=1, ranking=ranking)["ordinary"])
        ranking[pool[-1]]["self_resolving"] = True
        context = review_queue(b, "unit", focus="third", ranking=ranking, quota=2)
        self.assertFalse(context["ordinary"])
        self.assertEqual(len(context["in_context"]), 1)
        with self.assertRaises(Invalid):
            review_queue(b, "unit", ranking=ranking, alternate=["unknown"])
        self.assertEqual(review_metrics(pool[:1], [], pool)["missed"], pool[1:])
