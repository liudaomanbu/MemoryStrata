"""Blueprint §9.12: synthetic core contract, not a real-host or shadow trial."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from memorystrata import authority, demo, storage
from memorystrata.client import Client
from memorystrata.git_bridge import pinned_git
from memorystrata.journal import Journal, read_snapshot
from memorystrata.ledger import replay
from memorystrata.operator import operate
from memorystrata.workspace import Workspace, default_config
from test_access import ASK, record
from test_journal import DAY, moment, policy, receipt, review
from test_workspace import handoff, task


LATER = "2032-01-05"
KEY = {"action": "read", "anchor": "channel", "day": LATER}


@unittest.skipUnless(which("git"), "requires Git for the canonical Markdown partitions")
class V1AcceptanceContract(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        cfg["admitted"] = True  # fictional trusted host; no real models or external services
        cfg["levels"].append("sensitive")
        cfg["profiles"]["local"]["model"] = "fixture-a"
        cfg["profiles"]["next"] = {**cfg["profiles"]["local"], "model": "fixture-b",
                                   "clearance": "sensitive", "model_limit": "sensitive",
                                   "environment_limit": "sensitive"}  # explicit grant required
        self.w = Workspace.create(self.root/"fictional-project", cfg)

    def client(self, profile="local"):
        client = Client(Workspace(self.w.root), "unit", profile)
        self.addCleanup(client.close)
        return client

    def publish_xy(self):
        unrelated = record("neighbor", "neighbor-only", DAY)
        self.w.owner("private", record("early", "X", DAY) +
                     record("guide", "synthetic handbook", DAY, anchor="guide") +
                     [{**e, "scope": "other"} for e in unrelated] +
                     [task("begin", "active")], expected=0)

    def publish_late_y(self):
        # Published on day 7, but effective starting day 5.
        self.w.owner("sensitive", receipt("late", "Y", when=LATER, day=7) +
                     [review("late", ["late"], uid="approve-y", when=LATER, day=7)], expected=0)

    def test_two_partition_transport_and_layer3_reconstruction(self):
        self.publish_xy()
        self.publish_late_y()
        for level, path in self.w.paths.items():
            with self.subTest(level=level):
                original = Journal(path)
                ref, packet = pinned_git(path)
                projection = original.read()
                db = self.root/(level+".transfer.sqlite")  # independent format importer, NOT search cache
                storage.restore(db, packet)
                restored_packet = storage.export(db)
                self.assertEqual(restored_packet, packet)
                replica = self.root/(level+"-return.git")
                authority.restore(replica, restored_packet)
                cold = Journal.rebuild(self.root/(level+"-reconstructed.git"), original.inputs())
                self.assertEqual(authority.export(cold.path), authority.export(replica))
                for view in (projection, read_snapshot(storage.load(db)[0])[2], Journal(replica).read(),
                             cold.read()):
                    self.assertEqual(view.events, projection.events)
                    self.assertEqual(view.cards, projection.cards)
                    if level == "private":
                        self.assertEqual(view.query("unit", "channel", LATER)["value"], "X")
                        self.assertEqual(view.query("other", "channel", LATER)["value"], "neighbor-only")
                        self.assertNotIn("raw-late", view.raw)
                    else:
                        q = view.query("unit", "channel", LATER)
                        self.assertEqual((q["value"], q["sources"], q["review"]), ("Y", ["raw-late"], "approve-y"))
                        self.assertEqual(view.query("unit", "channel", DAY)["status"], "absent")
                        self.assertEqual(view.query("other", "channel", LATER)["status"], "absent")
                self.assertEqual(pinned_git(path), (ref, packet))

    def test_granted_model_handoff_and_disposable_index_rebuild(self):
        self.publish_xy()
        first = self.client()
        x = first.call(KEY)
        self.assertEqual(x["value"], "X")
        check_x = {"action": "check", "day": LATER, "pin": x["pin"]}
        self.assertEqual(first.call(check_x), {"status": "ready"})
        checkpoint = {"action": "handoff", "task": "task", "level": "private"}
        content = handoff("Check the effective channel before continuing")
        saved = first.call({**checkpoint, "content": content})
        self.assertEqual(saved["content"], content)
        # A newly arrived, scoped original is not itself an approved decision.
        raw, assessed = receipt("private-change", "maybe", when=LATER, day=6)
        self.w.owner("private", [raw], expected=10)
        self.assertEqual(first.call(check_x), {"status": "pending"})
        self.assertEqual(self.client().call(KEY), {"status": "pending"})
        self.assertEqual(first.call({**KEY, "anchor": "guide"})["value"], "synthetic handbook")
        self.w.owner("private", [assessed, review(None, ["private-change"], uid="not-a-decision",
                                                  when=LATER, day=6)], expected=11)
        self.publish_late_y()
        self.assertEqual(first.call(check_x), {"status": "pending"})
        self.assertEqual(first.call(KEY), ASK)
        first.close()

        # The operator builds the actual authorized profile/scope search index.
        def read_surfaces():
            low, capable = self.client(), self.client("next")
            self.assertEqual(low.call(KEY), ASK)
            self.assertEqual(low.session.taint, "public")
            self.assertEqual(capable.call(check_x), {"status": "denied"})
            self.assertEqual(capable.call(checkpoint), saved)
            self.assertEqual(capable.call(KEY), ASK)
            capable.gate.authorize(capable.session, "unit", "sensitive", allow=True)
            y = capable.call(KEY)
            self.assertEqual((y["value"], y["evidence"]), ("Y", [{"level": "sensitive", "receipt": "raw-late"}]))
            self.assertEqual(capable.call({"action": "check", "day": LATER, "pin": y["pin"]}), {"status": "ready"})
            self.assertEqual(capable.session.taint, "sensitive")
            result = low.call({"action": "recall", "query": "handbook", "day": LATER})
            self.assertEqual([(i["anchor"], i["value"], i["evidence"]) for i in result["items"]],
                             [("guide", "synthetic handbook", [{"level": "private", "receipt": "raw-guide"}])])
            for query in ("channel", "neighbor-only"):
                self.assertEqual(low.call({"action": "recall", "query": query, "day": LATER})["items"], [])
            return result

        baseline = read_surfaces()
        before = {level: pinned_git(path) for level, path in self.w.paths.items()}
        index_args = {"action": "index", "day": LATER, "profile": "local"}
        for cycle in range(2):
            self.assertEqual(operate(self.w, "unit", index_args), {"status": "built", "disposable": True})
            caches = list((self.w.root/"cache").glob("*.sqlite"))
            self.assertEqual(len(caches), 1)
            # Recall can safely fall back to a scan: matching answers alone do not
            # prove that a useful index was actually built or rebuilt.
            with closing(sqlite3.connect(caches[0].resolve().as_uri()+"?mode=ro", uri=True)) as db:
                metadata = db.execute("SELECT header FROM metadata").fetchall()
                postings = db.execute("SELECT gram, item FROM postings ORDER BY gram, item").fetchall()
            self.assertEqual(len(metadata), 1)
            self.assertEqual({item for _, item in postings}, {"guide"})
            self.assertIn(("han", "guide"), postings)
            self.assertEqual(read_surfaces(), baseline)
            if cycle == 0:
                first_index = metadata, postings
                caches[0].unlink()  # sole index just built under this case's fresh TemporaryDirectory
                self.assertFalse(caches[0].exists())
                self.assertEqual(read_surfaces(), baseline)
            else:
                self.assertEqual((metadata, postings), first_index)
        self.assertEqual({lvl: pinned_git(p) for lvl, p in self.w.paths.items()}, before)

    def test_gap_102_and_late_decision_survive_portable_history(self):
        ops = demo.fixture()
        path = self.root/"gap.git"
        authority.initialize(path)
        for op in ops:
            authority.commit(path, op)
        db = self.root/"gap-transfer.sqlite"
        storage.restore(db, authority.export(path))
        for snapshot in (authority.load(path)[0], storage.load(db)[0]):
            def query(v, d):
                return replay(snapshot, version=v).query(**demo.OPTIONS, valid_at=demo.day(d))
            self.assertEqual(query(2, 6)["value"], "A")
            self.assertEqual((query(3, 6)["value"], query(3, 6)["sources"]), ("B", ["r-b"]))
            before_fix = replay(snapshot, version=8)
            self.assertEqual(before_fix.progress(), {"head": 103, "scanned": 103, "gaps": [102]})
            self.assertEqual(query(8, 15)["status"], "pending")
            self.assertNotIn("value", query(8, 15))
            manual = before_fix.query(scope="manual", anchor="manual.format", valid_at=demo.day(15))
            self.assertEqual((manual["value"], manual["sources"]), ("markdown", ["r-103"]))
            self.assertEqual(before_fix.evidence("format", 1)["record"]["links"], [{"id": "b", "revision": 1}])
            reviewed = before_fix.evidence("b", 1)
            self.assertEqual((reviewed["record"]["confidence"], reviewed["decision"]["id"]), (.17, "confirm-b"))
            self.assertEqual(replay(snapshot, version=9).progress()["gaps"], [])
            self.assertEqual(query(9, 17)["value"], "C")
            self.assertEqual((query(9, 18)["value"], query(9, 18)["sources"]), ("D", ["r-102"]))

    def test_parameter_replay_historical_authority_and_stale_pin(self):
        cfg = policy()
        before_change = cfg + receipt("auto", "A") + receipt("owner", "B", when=LATER, day=5)
        before_change += [review("owner", ["owner"], when=LATER, day=5)]
        store = self.w.broker.stores["private"]
        store.commit(before_change)
        old = self.client()
        earlier = {**KEY, "day": DAY}
        a, b = old.call(earlier), old.call(KEY)
        self.assertEqual((a["value"], a["until"], a["parameters"]), ("A", LATER, "p"))
        self.assertEqual((b["value"], b["from"], b["review"]), ("B", LATER, "review"))
        strict = deepcopy(cfg[-1])
        strict.update(id="strict", at=moment(6))
        strict["data"].update(previous="p")
        strict["data"]["config"]["threshold"] = .95  # this fixture only
        ack = store.commit([strict])
        self.assertEqual(store.commit([strict]), ack)
        self.assertEqual(old.call({"action": "check", "day": DAY, "pin": a["pin"]}), {"status": "pending"})
        current = self.client()
        self.assertEqual(current.call(earlier), {"status": "absent"})
        history = current.call({**earlier, "known_at": moment(5)})
        self.assertEqual((history["status"], history["action_status"], history["value"], history["until"],
                          history["parameters"], history["evidence"]),
                         ("historical", "historical_only", "A", LATER, "p", a["evidence"]))
        self.assertNotIn("pin", history)
        retained = current.call(KEY)
        self.assertEqual((retained["value"], retained["parameters"], retained["review"]), ("B", "strict", "review"))
        self.assertEqual(current.call({"action": "check", "day": LATER, "pin": retained["pin"]}), {"status": "ready"})
        cold = Journal.rebuild(self.root/"params-cold.git", store.inputs()).read()
        warm = store.read()
        self.assertEqual(warm.raw, cold.raw)
        self.assertEqual(warm.cards, cold.rerun())
        for d in (DAY, LATER):
            self.assertEqual(warm.query("unit", "channel", d), cold.query("unit", "channel", d))
