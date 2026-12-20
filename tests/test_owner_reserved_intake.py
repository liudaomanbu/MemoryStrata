"""Owner-reserved intake round trips; fictional data, no models or external accounts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from memorystrata import authority, git_bridge, storage
from memorystrata.client import Client
from memorystrata.journal import read_snapshot
from memorystrata.operator import operate
from memorystrata.recovery import Kit
from memorystrata.wire import FORMAT, OWNER_REVIEW_FORMAT, Invalid, Reuse, Stale
from memorystrata.worker import Worker
from memorystrata.workspace import Workspace, default_config

SCOPE = "fixture"
DAY = "2040-05-03"
SOURCE = "For the evening trial, use cedar only in the mock room. Leave the training room unchanged."
DRAFT = "Use cedar in the mock room only."
EDIT = "Kept the mock room exception in the draft."
CHECK = "Compared the signed fictional trial decision again; the training room remains out of scope."


@unittest.skipUnless(which("git"), "Git required")
class OwnerReserved(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config(SCOPE)
        cfg["profiles"]["local"]["raw_access"] = True
        cfg["profiles"]["reserved-lookalike"] = {
            **cfg["profiles"]["local"], "actor": "owner-reserved", "edition": "owner-intake-1"}
        self.vault = self.root / "vault"
        self.w = Workspace.create(self.vault, cfg)
        self.c = Client(self.w, SCOPE)
        self.addCleanup(self.c.close)

    def op(self, action, **data):
        return operate(self.w, SCOPE, {"action": action, **data})

    def reserve(self, ident="edited-note", field="channel"):
        return self.op("owner-intake-capture", id=ident, anchor=field,
                       source=SOURCE, value=DRAFT, rationale=EDIT)

    def seed(self, field, value):
        previous = self.c.call({"action": "suggest", "id": "ordinary-"+field, "anchor": field,
                                "text": value, "value": value, "day": "2040-05-01"})
        self.assertEqual(previous["status"], "assessed")
        card = self.op("review", anchor=field, when="2040-05-01")
        self.assertEqual(self.op("decide", anchor=field, when="2040-05-01",
                                 choose=previous["claim"], ticket=card["ticket"],
                                 reason="Explicit fictional prior decision.")["status"], "recorded")

    def read(self, field):
        return self.c.call({"action": "read", "anchor": field, "day": DAY})

    def current(self):
        return git_bridge.pinned_snapshot(self.w.paths["private"])[0]

    def book(self):
        return self.w.broker.stores["private"].read()

    def test_reserved_lock_dominates_reader_pin_worker_and_raw_routes(self):
        self.seed("channel", "wood")
        self.seed("training-room", "unchanged")
        old = self.read("channel")
        self.assertEqual(old["status"], "ready")
        self.op("submit", expected=self.book().version, events=[
            {"id":"start-trial-check","op":"task","data":{"task":"trial-check",
             "phase":"awaiting_evidence","previous":None,"goal":"Use only checked trial instructions.",
             "reason":"Begin fictional verification.","requirements":{"channel":"wood"}}}])
        self.assertTrue(self.op("task",task="trial-check",day=DAY)["can_confirm"])
        self.assertEqual(self.reserve()["status"], "owner_review_pending")
        self.assertEqual(self.op("task",task="trial-check",day=DAY)["missing"], ["channel"])
        with self.assertRaisesRegex(Invalid, "acceptance criteria not met"):
            self.op("submit",expected=self.book().version,events=[
                {"id":"finish-trial-check","op":"task","data":{"task":"trial-check",
                 "phase":"completed","previous":"start-trial-check",
                 "confirm":True,"reason":"Try with withheld current evidence."}}])
        self.assertEqual(self.read("channel")["status"], "pending")
        self.assertFalse({"value", "pin"} & self.read("channel").keys())
        self.assertFalse({"value", "pin"} & self.c.call({"action": "check", "pin": old["pin"], "day": DAY}).keys())
        self.assertEqual(self.read("training-room")["value"], "unchanged")
        self.assertEqual(self.op("owner-intake-list"), {"receipts": [{"receipt":"edited-note", "field":"channel"}]})
        self.assertEqual(self.c.call({"action":"pending", "level":"private"})["items"], [])
        self.assertEqual(self.c.call({"action":"source", "level":"private", "receipt":"edited-note"})["status"], "denied")
        ver, head = self.book().version, self.current()
        lookalike = Client(self.w, SCOPE, "reserved-lookalike")
        self.addCleanup(lookalike.close)
        worker = Worker(lookalike, lambda _: self.fail("worker opened human-reserved text"))
        self.assertNotIn("edited-note", worker._snapshot()[1])
        for _ in range(4):
            self.assertEqual(worker.step(), {})
        self.assertEqual((self.book().version, self.current()), (ver, head))

    def test_every_unattended_outcome_and_generic_owner_submit_rejected(self):
        self.reserve()
        head = self.current()
        ver = self.book().version
        for outcome in ("ok", "partial", "degraded", "rejected"):
            with self.subTest(outcome=outcome):
                data = {"receipt":"edited-note", "outcome":outcome, "claims":[]}
                if outcome in ("degraded", "rejected"):
                    data.update(reason="fictional result", retry="never")
                self.assertEqual(self.c.call({"action":"assess", "level":"private",
                                              "id":"direct-"+outcome, **data})["status"], "denied")
                with self.assertRaisesRegex(Invalid, "cannot be processed"):
                    self.op("submit", expected=ver,
                            events=[{"id":"direct-"+outcome, "op":"assess", "data":data}])
        view = self.op("owner-intake-view", receipt="edited-note")
        with self.assertRaisesRegex(Invalid, "dedicated"):
            self.op("submit", expected=ver, events=[{"id":"fake-owner-event", "op":"owner-intake-review",
                     "data":{"receipt":"edited-note", "choice":"nominate", "reason":CHECK, "basis":view["basis"]}}])
        self.assertEqual(self.current(), head)
        self.assertEqual(self.book().queue["edited-note"]["status"], "owner_review_pending")

    def test_owner_review_idempotency_stale_distinct_basis_and_no_auto_use(self):
        self.seed("channel","wood")
        self.reserve()
        old = self.op("owner-intake-view", receipt="edited-note")
        self.assertEqual((old["source"], old["draft"]["value"]), (SOURCE,DRAFT))
        self.c.call({"action":"capture", "id":"unrelated-normal", "text":"ordinary unrelated source"})
        with self.assertRaisesRegex(Invalid, "stale"):
            self.op("owner-intake-review", receipt="edited-note", choice="nominate", ticket=old["ticket"], reason=CHECK)
        # Complete separate unrelated work so it cannot mask the key-level test.
        Worker(self.c, lambda _: {"outcome":"ok","claims":[]}).step()
        view = self.op("owner-intake-view", receipt="edited-note")
        args = {"receipt":"edited-note","choice":"nominate","ticket":view["ticket"],"reason":CHECK}
        with self.assertRaisesRegex(Invalid, "separate"):
            self.op("owner-intake-review", **{**args, "reason": EDIT})
        review = self.op("owner-intake-review", **args)
        self.assertEqual(review["status"], "reviewed")
        self.assertEqual(self.op("owner-intake-review", **args)["status"], "already_reviewed")
        with self.assertRaises(Invalid):
            self.op("owner-intake-review", **{**args,"choice":"dismiss"})
        self.assertEqual(self.reserve()["status"], "already_reviewed")
        with self.assertRaises(Reuse):
            self.op("owner-intake-capture", id="edited-note", anchor="training-room",
                    source=SOURCE, value=DRAFT, rationale=EDIT)
        b = self.book()
        candidates = [row for row in b.claims.values() if row["receipt"]=="edited-note"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual((candidates[0]["when"], candidates[0]["value"], candidates[0]["fragment"]),
                         ("unknown", DRAFT, SOURCE))
        self.assertEqual(self.read("channel")["status"], "pending")
        self.assertEqual(b.raw["edited-note"]["text"], SOURCE)
        self.assertEqual(b.events[review["review"]]["data"]["reason"], CHECK)
        self.assertEqual(len([item for item in b.raw if item == "edited-note"]), 1)

    def test_dismiss_and_duplicate_reservations_do_not_clear_another_receipt(self):
        self.seed("channel","wood")
        self.reserve("a-checked")
        self.reserve("b-check")
        for rid, want in (("a-checked","pending"), ("b-check","ready")):
            view = self.op("owner-intake-view", receipt=rid)
            self.op("owner-intake-review", receipt=rid, choice="dismiss", ticket=view["ticket"], reason=CHECK)
            self.assertEqual(self.read("channel")["status"], want)
        self.assertNotIn("a-checked", self.book().queue)
        self.assertNotIn("b-check", self.book().queue)

    def test_format_fence_and_transport_only_sqlite(self):
        self.seed("channel","wood")
        path = self.w.paths["private"]
        self.assertEqual(git_bridge.pinned_snapshot(path)[1]["format"], FORMAT)
        before = authority.export(path)
        self.reserve()
        current, snapshot = git_bridge.pinned_snapshot(path)
        self.assertEqual(snapshot["format"], OWNER_REVIEW_FORMAT)
        new = authority.export(path)
        with self.assertRaisesRegex(Invalid, "owner-review history"):
            authority.load(path)
        with self.assertRaisesRegex(Invalid, "owner-review history"):
            authority.commit(path, snapshot["history"][0]["request"])
        self.assertEqual(self.current(), current)
        sql = self.root/"travel.sqlite"
        storage.restore(sql, new)
        self.assertEqual(storage.export(sql), new)
        with self.assertRaisesRegex(Invalid, "transport-only"):
            storage.load(sql)
        with self.assertRaisesRegex(Invalid, "transport-only"):
            storage.commit(sql,snapshot["history"][0]["request"])
        with self.assertRaisesRegex(Invalid, "capability"):
            read_snapshot({**snapshot,"format":FORMAT})
        safe_legacy_copy = self.root/"pre-change.git"
        authority.restore(safe_legacy_copy,before)
        self.assertEqual(authority.export(safe_legacy_copy),before)
        safe_current_copy = self.root/"post-change.git"
        authority.restore(safe_current_copy,storage.export(sql))
        self.assertEqual(git_bridge.pinned_snapshot(safe_current_copy)[1], snapshot)

    def test_date_review_cannot_expose_owner_only_source_or_basis(self):
        self.reserve()
        view = self.op("owner-intake-view", receipt="edited-note")
        self.op("owner-intake-review", receipt="edited-note", choice="nominate",
                ticket=view["ticket"], reason=CHECK)
        b = self.book()
        private = next(row for row in b.claims.values() if row["receipt"] == "edited-note")
        undated = self.op("review", anchor="channel", when="unknown")
        dated = self.op("date-candidate", anchor="channel", when=DAY, claim=private["id"],
                        ticket=undated["ticket"], reason="Verified the trial date locally.")
        before = self.op("review", anchor="channel", when=DAY)
        self.op("decide", anchor="channel", when=DAY, ticket=before["ticket"],
                choose=dated["claim"], reason="Approved fictional decision after comparing both statements.")
        answer = self.read("channel")
        self.assertEqual(answer["value"], DRAFT)
        self.assertNotIn(SOURCE, str(answer))
        self.assertEqual(self.book().raw[dated["receipt"]]["owner_source"], "edited-note")
        for rid in ("edited-note", dated["receipt"]):
            with self.subTest(receipt=rid):
                reply = self.c.call({"action":"source","level":"private","receipt":rid})
                self.assertEqual(reply["status"], "denied")
                self.assertNotIn(SOURCE, str(reply))

        original = self.c.call({"action":"suggest","id":"ordinary-undated","anchor":"ordinary-field",
                                "text":"ordinary local note","value":"ordinary value","day":"unknown"})
        normal = self.op("review", anchor="ordinary-field", when="unknown")
        dated_normal = self.op("date-candidate", anchor="ordinary-field", when=DAY, claim=original["claim"],
                               ticket=normal["ticket"], reason="Verified ordinary trial date.")
        self.assertNotIn("owner_source", self.book().raw[dated_normal["receipt"]])
        self.assertEqual(self.c.call({"action":"source","level":"private",
                                     "receipt":dated_normal["receipt"]})["status"],"ready")

    def test_core_restore_and_existing_client_no_resurrection(self):
        self.seed("channel","wood")
        self.seed("training-room","unchanged")
        old = self.read("channel")["pin"]
        self.reserve()
        archive = self.root/"snapshot.ms"
        kit_path = self.root/"kit"
        Kit.create(kit_path, self.w)
        kit = Kit(kit_path)
        kit.backup(self.w, archive)
        target = self.root/"empty-restore"
        kit.restore(archive,target)
        other = Workspace(target)
        self.assertTrue(other.state["paused"])
        other = other.change(paused=False)
        restored_reader = Client(other,SCOPE)
        self.addCleanup(restored_reader.close)
        self.assertEqual(restored_reader.call({"action":"read","anchor":"channel","day":DAY})["status"],"pending")
        self.assertEqual(restored_reader.call({"action":"read","anchor":"training-room","day":DAY})["value"],"unchanged")
        self.assertNotIn("value",restored_reader.call({"action":"check","pin":old,"day":DAY}))
        self.assertEqual(operate(other,SCOPE,{"action":"owner-intake-view","receipt":"edited-note"})["source"], SOURCE)

    def test_first_marker_publication_is_atomic_and_response_loss_idempotent(self):
        self.seed("channel","wood")
        path = self.w.paths["private"]
        base = self.current()
        original = git_bridge._publish_git
        with patch.object(git_bridge, "_publish_git", side_effect=Invalid("interrupted before publication")):
            with self.assertRaisesRegex(Invalid, "interrupted"):
                self.reserve()
        self.assertEqual(self.current(),base)
        self.assertEqual(git_bridge.pinned_snapshot(path)[1]["format"],FORMAT)
        self.assertEqual(self.read("channel")["value"], "wood")

        def published_then_disconnected(*a, **k):
            original(*a, **k)
            raise Invalid("response interrupted after publication")
        with patch.object(git_bridge, "_publish_git", side_effect=published_then_disconnected):
            self.assertEqual(self.reserve()["status"],"owner_review_pending")
        fresh = self.current()
        self.assertNotEqual(fresh,base)
        self.assertEqual(git_bridge.pinned_snapshot(path)[1]["format"],OWNER_REVIEW_FORMAT)
        self.assertEqual(self.read("channel")["status"],"pending")
        self.assertEqual(self.reserve()["status"],"owner_review_pending")
        self.assertEqual(self.current(),fresh)

    def test_owner_review_competing_with_worker_and_restart(self):
        self.seed("channel","wood")
        self.reserve()
        ready = Barrier(2, timeout=15)
        view = self.op("owner-intake-view", receipt="edited-note")
        def admin():
            other = Workspace(self.vault)
            ready.wait()
            return operate(other,SCOPE,{"action":"owner-intake-review","ticket":view["ticket"],
                          "receipt":"edited-note","choice":"nominate","reason":CHECK})
        def processor():
            other = Workspace(self.vault)
            c = Client(other,SCOPE,"reserved-lookalike")
            try:
                ready.wait()
                return Worker(c,lambda _: self.fail("reserved material reached processor")).step()
            finally:
                c.close()
        with ThreadPoolExecutor(2) as ex:
            reviewed, checked = ex.submit(admin), ex.submit(processor)
            self.assertEqual(reviewed.result(timeout=30)["status"], "reviewed")
            self.assertEqual(checked.result(timeout=30),{})
        reopened = Workspace(self.vault)
        self.assertFalse(operate(reopened,SCOPE,{"action":"owner-intake-list"})["receipts"])
        self.assertEqual(self.read("channel")["status"],"pending")


if __name__ == "__main__":
    unittest.main()