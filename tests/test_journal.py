"""Synthetic full-size journal operations. Never reads a personal workspace."""
from copy import deepcopy
from itertools import permutations
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import authority, git_bridge, storage
from memorystrata.book import Book
from memorystrata.journal import Journal, _append, attestation, read_snapshot, reconstruct
from memorystrata.security import screen
from memorystrata.wire import Invalid, Reuse, Stale, digest

DAY = "2032-01-01"


def moment(n):
    return f"2032-01-{n:02}T00:00:00Z"


def event(uid, op, day=1, scope="unit", **data):
    return {"id": uid, "op": op, "scope": scope, "at": moment(day), "data": data}


def receipt(uid, value, anchor="channel", *, when=DAY, checked=False,
            day=1, replaces=(), direction="for", kind="state", **extra):
    sentence = f"On {when}: {direction} {value}."
    claim = {"id": uid, "when": when, "anchor": anchor, "grade": "direct",
             "direction": direction, "kind": kind, "fragment": sentence, "replaces": list(replaces)}
    if kind != "stop":
        claim["value"] = value
    raw = event("raw-"+uid, "capture", day, origin="verified", edition="v1", text=sentence,
                targets=[anchor], authority=checked, independent=True, source="pair", **extra)
    return [raw, event("read-"+uid, "assess", day, receipt=raw["id"], outcome="ok", claims=[claim])]


def review(choice, reviewed, *, uid="review", anchor="channel", when=DAY, day=1):
    return event(uid, "review", day, actor="owner", anchor=anchor, when=when,
                 choose=choice, reviewed=reviewed, reason="checked originals")


def policy(anchor="channel", threshold=.75, prefix="p"):
    """Equal checked base rates; measured end-to-end likelihoods 4:1."""
    raw = []
    for x, y in (("A", "B"), ("B", "A")):
        raw.append({"actual": x, "role": "prior"})
        for read in [x]*4 + [y]:
            raw.append({"actual": x, "source": "pair", "read": read, "role": "train"})
    samples = [event(f"{prefix}-{i}", "audit", anchor=anchor,
                     sample={**r, "event": f"test-{prefix}-{i}", "channel": "random",
                             "basis": "synthetic fixture"}) for i, r in enumerate(raw)]
    cfg = {"groups": {"pair": {"axis": "joint", "conditions": "text",
                               "version": "v1", "grade": "direct"}},
           "labels": ["A", "B"], "threshold": threshold, "basis": "experiment only", "mode": "joint"}
    return samples+[event(prefix, "parameters", anchor=anchor, config=cfg,
                          previous=None, audits=[e["id"] for e in samples])]


def answer(book, day=1, anchor="channel"):
    return book.query("unit", anchor, moment(day)[:10])


def apply(events):
    b = Book()
    for e in events:
        b.accept(e)
    return b


class Transitions(unittest.TestCase):
    def test_project_history_replay_compares_exact_order_and_bytes(self):
        steps, decision = receipt("a", "A"), review("a", ["a"])
        decision["data"]["attestation"] = attestation(reconstruct("private", steps)[2], decision, "private")
        original, _, _ = reconstruct("private", steps + [decision])
        verified, _, book = read_snapshot(original)
        self.assertEqual(verified, original)
        self.assertEqual(book.query("unit", "channel", DAY)["value"], "A")
        # Returned data do not alias the verified input's event bytes.
        book.raw["raw-a"]["text"] = "change just this book"
        self.assertEqual(read_snapshot(original)[2].raw["raw-a"]["text"], "On 2032-01-01: for A.")
        for alter in ("entry-order","request-order","wrong-receipt","extra-entry","history-not-array"):
            data = deepcopy(original)
            entry = data["history"][-1]
            if alter == "entry-order":
                data["history"][-1] = {"receipt":entry["receipt"],"request":entry["request"]}
            elif alter == "request-order":
                entry["request"] = dict(reversed(list(entry["request"].items())))
            elif alter == "wrong-receipt":
                entry["receipt"]["affected"].append("unverified receipt detail")
            elif alter == "extra-entry":
                entry["unexpected"] = None
            else:
                data["history"] = tuple(data["history"])
            with self.subTest(alter=alter), self.assertRaises(Invalid):
                read_snapshot(data)
        # A deliberately selected earlier cutoff is still an earlier
        # project view, not verification of later entries.
        self.assertEqual(read_snapshot(original, version=2)[2].query("unit", "channel", DAY)["status"], "absent")

    def test_exact_task_replay_requires_marker_while_date_only_tasks_do_not(self):
        for boundary in (DAY + "T00:00:00Z", DAY):
            steps = receipt("a", "A", when=boundary)
            decision = review("a", ["a"], when=boundary)
            decision["data"]["attestation"] = attestation(reconstruct("private", steps)[2], decision, "private")
            steps += [decision, event("start", "task", task="example", phase="active", previous=None,
                                     goal="check", requirements={"channel": "A"}, reason="planned")]
            finish = event("end", "task", task="example", phase="completed", previous="start",
                           confirm=True, reason="met")
            if boundary != DAY:
                with self.assertRaisesRegex(Invalid, "task acceptance clock"):
                    reconstruct("private", steps + [finish])
                finish["data"]["acceptance_clock"] = "utc-second"
            self.assertEqual(reconstruct("private", steps + [finish])[2].tasks["unit", "example"]["phase"],
                             "completed")

    def test_scoped_slots_pending_and_forward_corrections_match_complete_replay(self):
        c = receipt("fix", "B", checked=True, replaces=["a"])
        owned = receipt("a", "A", checked=True)
        later = receipt("late", "C", anchor="other", day=2)
        foreign = receipt("foreign", "D", day=2)
        for entry in foreign:
            entry["scope"] = "neighbor"
        raw = event("open", "capture", day=2, origin="fixture", edition="v1",
                    text="An unresolved item", targets=[])
        gap = event("not-ready", "assess", day=2, receipt="open", outcome="degraded", claims=[],
                    reason="context missing", retry="ask owner")
        done = event("clarified", "assess", day=2, receipt="open", outcome="ok", claims=[])
        book = Book()
        for e in [*c, *owned, *later, *foreign, raw, gap, done]:
            book.accept(e)
            self.assertEqual(book.cards, book.rerun())
            for scope in ("unit", "neighbor", "elsewhere"):
                for anchor in ("channel", "other", "unseen"):
                    key = scope, anchor
                    self.assertEqual(book.slots(*key), tuple(k for k in book.cards if k[:2] == key))
                    self.assertEqual(book.pending(*key), any(
                        book.events[rid]["scope"] == scope and (not book.raw[rid]["targets"]
                            or anchor in book.raw[rid]["targets"]) for rid in book.queue))

    def test_conflict_correction_order_and_partial_coverage(self):
        raw = [receipt("a", "A", checked=True), receipt("b", "B", checked=True),
               receipt("cor", "B", checked=True, replaces=["a"])]
        for order in permutations(raw):
            b = apply(policy() + sum(order, []))
            self.assertEqual(answer(b)["value"], "B")
            self.assertEqual(b.cards, b.rerun())
        b = apply(policy() + raw[0] + raw[1] + receipt("repeat", "B", checked=True))
        self.assertEqual(answer(b)["status"], "disputed")
        self.assertNotIn("value", answer(b))
        alone = apply(raw[2])
        self.assertEqual(answer(alone)["status"], "pending")
        cycle = apply(raw[2]+receipt("a", "A", checked=True, replaces=["cor"]))
        self.assertEqual(answer(cycle)["status"], "pending")

    def test_new_challenge_after_review(self):
        both = receipt("a", "A", checked=True) + receipt("b", "B", checked=True)
        fixed = receipt("c", "B", checked=True, replaces=["a"])
        for choice, outcome in (("a", "disputed"), ("b", "ready")):
            b = apply(both+[review(choice, ["a", "b"])])
            self.assertEqual(answer(b)["value"], choice.upper())
            for e in fixed:
                b.accept(e)
            self.assertEqual(answer(b)["status"], outcome)
            b.accept(review("b", ["a", "b", "c"], uid="review2"))
            self.assertEqual(answer(b)["value"], "B")
        with self.assertRaises(Invalid):
            apply(both+[review("b", ["b"])])

    def test_dispute_not_numerically_cancelled(self):
        steps = policy()+receipt("a", "A")+receipt("negative", "A", direction="against", checked=True)
        b = apply(steps)
        self.assertEqual(answer(b)["status"], "disputed")
        b.accept(event("cancel", "withdraw", claims=["negative"], actor="owner", reason="mistake"))
        self.assertEqual(answer(b)["value"], "A")
        self.assertAlmostEqual(answer(b)["confidence"], .8)
        self.assertIsNone(answer(b)["review"])
        self.assertEqual(b.transitions[-1]["status"], "ready")
        guess = apply(policy()+receipt("a", "A")+[review(None, ["a"])]+receipt("syn", "A"))
        self.assertEqual(answer(guess)["status"], "absent")

    def test_late_event_stop_and_correction(self):
        timeline = policy()+receipt("a", "A")+receipt("c", "A", when="2032-01-08", day=8)
        late = receipt("b", "B", when="2032-01-05", day=10)
        stop = receipt("z", "stop", kind="stop", when="2032-01-07", day=11)
        decision = review("z", ["z"], when="2032-01-07", day=11)
        b = apply(timeline+late+stop+[decision])
        self.assertEqual([answer(b, i).get("value") for i in (1, 5, 6, 7, 8)], ["A", "B", "B", None, "A"])
        b.accept(review(None, ["z"], uid="undo", when="2032-01-07", day=12))
        self.assertEqual(answer(b, 7)["value"], "B")
        self.assertEqual(answer(b, 7)["until"], "2032-01-08")

    def test_progress_and_outage(self):
        b = apply(receipt("a", "A")+[review("a", ["a"])])
        raw, digest = receipt("b", "B", when="2032-01-05", day=5)
        b.accept(raw)
        self.assertEqual(answer(b, 5)["status"], "pending")
        b.accept(event("failed", "assess", day=5, receipt="raw-b",
                       outcome="degraded", claims=[], reason="missing input", retry="on next scan"))
        for step in receipt("c", "C", anchor="color", day=5)+[review("c", ["c"], anchor="color",
                                                                        uid="green", day=5)]:
            b.accept(step)
        self.assertEqual(b.progress(), {"head": 3, "scanned": 3, "pending": 1, "gaps": [2]})
        self.assertEqual(answer(b, 5, "color")["value"], "C")
        self.assertNotIn("value", answer(b, 5))
        b.accept(digest)
        b.accept(review("b", ["b"], uid="decide", when="2032-01-05", day=5))
        self.assertEqual(answer(b, 5)["value"], "B")
        self.assertFalse(b.progress()["gaps"])

    def test_no_model_shortcut(self):
        for changes in ({"status": "ready"}, {"authority": True}, {"confidence": 1.0},
                        {"fragment": "not present"}, {"anchor": "elsewhere"}, {"replaces": ["other"]}):
            events = receipt("a", "A")
            events[1]["data"]["claims"][0].update(changes)
            with self.assertRaises(Invalid):
                apply(events)
        self.assertEqual(answer(apply(receipt("a", "A", when="unknown")))["status"], "absent")


class VerifiedReviewPrefix(unittest.TestCase):
    def test_a_recomputed_scope_prefix_is_not_treated_as_source_text(self):
        # This historical synthetic scope sequence produced a coincidental
        # 18-digit run inside a 64-hex digest. After tightening CN ID boundary
        # and checksum validation in security.py, hex digests stay public while
        # tampered attestations and real personal-ID shapes in reason remain blocked.
        ids = [f"{kind}{n}" for n in range(1, 3259)
               for kind in ("raw-evidence-", "read-evidence-", "human-")]
        ids += ["raw-evidence-3259", "read-evidence-3259"]
        collision = digest(ids)
        self.assertEqual(screen(collision), "public")
        # Algorithmically generated synthetic 18-digit CN ID (GB 11643 valid, non-real).
        synthetic_cn_id = "110101200001010010"
        self.assertEqual(screen(synthetic_cn_id), "sensitive")
        snapshot, head, book = reconstruct("private", receipt("synthetic", "allowed for trials"))
        decision = review("synthetic", ["synthetic"])
        with patch.object(book, "review_basis", return_value=collision):
            decision["data"]["attestation"] = attestation(book, decision, "private")
            bad = deepcopy(decision)
            bad["data"]["attestation"]["basis"] = "f" * 64
            with self.assertRaisesRegex(Invalid, "does not match"):
                _append(snapshot, head, book, bad, publish=True)
            unsafe = deepcopy(decision)
            unsafe["data"]["reason"] = f"核验备注 {synthetic_cn_id}"
            unsafe["data"]["attestation"] = attestation(book, unsafe, "private")
            with self.assertRaisesRegex(Invalid, "higher partition"):
                _append(snapshot, head, book, unsafe, publish=True)
            self.assertEqual(book.version, 2)
            ack = _append(snapshot, head, book, decision, publish=True)
        self.assertEqual(ack["version"], 3)
        self.assertEqual(book.events[decision["id"]]["data"]["attestation"]["basis"], collision)
        self.assertEqual(book.query("unit","channel",DAY)["value"], "allowed for trials")


@unittest.skipUnless(which("git"), "Git required")
class PersistentJournal(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = Journal.create(self.root/"main.git")

    def test_ledger_reopen_lost_ack_and_snapshot(self):
        first, second = receipt("a", "A", checked=True)
        self.journal.commit([first])
        self.assertEqual(answer(self.journal.read())["status"], "pending")
        self.journal.commit([second])
        self.assertEqual(answer(self.journal.read())["status"], "absent")
        act = review("a", ["a"])
        ack = self.journal.commit([act], expected=2)
        self.assertEqual(self.journal.commit([act], expected=2), ack)
        tampered = deepcopy(act)
        tampered["data"]["reason"] = "changed review"
        with self.assertRaises(Reuse):
            self.journal.commit([tampered])
        self.assertEqual(answer(self.journal.read())["value"], "A")
        self.assertIsNone(answer(self.journal.read())["confidence"])
        with self.assertRaises(Invalid):
            authority.load(self.journal.path)[1].query(scope="unit", anchor="channel", valid_at=DAY)
        self.journal.commit(receipt("b", "B", checked=True, day=2))
        self.assertEqual(answer(self.journal.read())["status"], "disputed")
        self.assertEqual(answer(self.journal.read(known_at=moment(1)))["value"], "A")
        restored = Journal.rebuild(self.root/"verified.git", self.journal.inputs())
        portable = authority.export(self.journal.path)
        self.assertEqual(authority.export(restored.path), portable)
        legacy = self.root/"test.sqlite"
        storage.restore(legacy, portable)
        self.assertEqual(answer(read_snapshot(storage.load(legacy)[0])[2])["status"], "disputed")

    def test_suffix_staging_matches_complete_tree_and_refuses_wrong_prefix(self):
        events = receipt("increment", "checked")
        events.append(review("increment", ["increment"]))
        self.journal.commit(events[:1])
        previous, previous_bytes = git_bridge.pinned_git(self.journal.path)
        _, _, pre_review = reconstruct("private", events[:2])
        events[-1]["data"]["attestation"] = attestation(pre_review, events[-1], "private")
        snapshot, _, _ = reconstruct("private", events)
        paths = self.journal.path
        full = git_bridge._stage(paths, snapshot, previous)
        incremental = git_bridge._stage(paths, snapshot, previous, after=1)
        trees = [git_bridge._git(paths, "rev-parse", commit+"^{tree}")
                 for commit in (full, incremental)]
        self.assertEqual(trees[0], trees[1])
        self.assertEqual(git_bridge._read(paths, full), git_bridge._read(paths, incremental))
        with self.assertRaises(Invalid):
            git_bridge._stage(paths, snapshot, previous, after=2)
        self.assertEqual(git_bridge.pinned_git(paths), (previous, previous_bytes))
        self.journal.commit(events[1:], expected=1)
        latest, _ = git_bridge.pinned_git(paths)
        self.assertEqual(git_bridge._git(paths, "rev-parse", latest+"^{tree}"), trees[0])

    def test_published_calibration_history_unknown_and_review(self):
        steps = policy()+receipt("a", "A")
        self.journal.commit(steps)
        b = self.journal.read()
        self.assertEqual(answer(b)["value"], "A")
        self.assertAlmostEqual(answer(b)["confidence"], .8)
        new = deepcopy(steps[12])
        new["id"] = "strict"
        new["data"].update(previous="p")
        new["data"]["config"]["threshold"] = .95
        self.journal.commit([new], expected=b.version)
        self.assertEqual(answer(self.journal.read())["status"], "absent")
        self.assertEqual(answer(self.journal.read(version=b.version))["value"], "A")
        with self.assertRaises(Stale):
            self.journal.commit([review("a", ["a"])], expected=b.version)
        self.journal.commit([review("a", ["a"])], expected=b.version+1)
        self.assertAlmostEqual(answer(self.journal.read())["confidence"], .8)
        rollback = deepcopy(steps[12])
        rollback["id"] = "back"
        rollback["data"]["previous"] = "strict"
        self.journal.commit([rollback])
        self.assertEqual(answer(self.journal.read())["review"], "review")
        changed = deepcopy(rollback)
        changed["id"] = "obsolete"
        with self.assertRaises(Invalid):
            self.journal.commit([changed])
        self.assertEqual(answer(self.journal.read())["parameters"], "back")

    def test_failed_batch_is_invisible(self):
        r, bad = receipt("missing", "A")
        bad["data"]["claims"][0]["fragment"] = "wrong"
        with self.assertRaises(Invalid):
            self.journal.commit([r, bad])
        self.assertEqual(self.journal.read().version, 0)
