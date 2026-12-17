"""Qualifiers guard declared scope, not natural language correctness."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.operator import operate
from memorystrata.transport import tools
from memorystrata.worker import Worker, assessed
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_journal import DAY

CONDITIONS = ["仅限周二", "检修期间除外"]
VALUE = "仅限周二可借用东厅，检修期间除外"
SOURCE = "会场来信："+VALUE+"。"
CLAIM = {"anchor": "hall", "value": VALUE, "when": DAY, "fragment": VALUE,
         "grade": "reported", "qualifiers": CONDITIONS}


class ModelOutput(unittest.TestCase):
    def test_does_not_accept_partial_fragments_or_expand_a_condition_into_a_stop(self):
        def proposal(**kw):
            return assessed({"outcome": "ok", "claims": [{**CLAIM, **kw}]},
                            {"text": SOURCE, "targets": []}, "paper")
        english = {**CLAIM, "value": "Open except weekends", "fragment": "Open except weekends",
                   "qualifiers": ["except weekends"]}
        excerpt = {"text": english["fragment"], "targets": []}
        self.assertTrue(assessed({"outcome": "ok", "claims": [english]}, excerpt, "english")["claims"])
        with self.assertRaises(Invalid):
            assessed({"outcome": "ok", "claims": [english]}, {"text": "Open", "targets": []}, "foreign")
        valid = proposal()["claims"][0]
        self.assertEqual(valid["value"], VALUE)
        self.assertNotIn("qualifiers", valid)  # canonical journal format is unchanged
        for changes in [dict(value="可借用东厅"), dict(fragment="可借用东厅"),
                        dict(qualifiers=["邻文"]), dict(qualifiers=[" "]),
                        dict(qualifiers=CONDITIONS*5), dict(qualifiers="周二")]:
            with self.subTest(changes=changes), self.assertRaises(Invalid):
                proposal(**changes)
        stop = {**CLAIM, "kind": "stop"}
        del stop["value"]
        with self.assertRaises(Invalid):
            assessed({"outcome": "ok", "claims": [stop]}, {"text": SOURCE, "targets": []}, "paper")


@unittest.skipUnless(which("git"), "requires Git")
class QualifierTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(root/"vault", default_config("unit"))
        self.c = Client(self.w, "unit")

    def test_declared_conditions_survive_owner_review_and_new_session(self):
        request = {"action": "suggest", "id": "day1", "day": DAY, "text": SOURCE,
                   "anchor": "hall", "qualifiers": CONDITIONS}
        for field in ({"value": "可借用东厅"}, {"fragment": "可借用东厅", "value": VALUE}):
            self.assertEqual(self.c.call({**request, **field}), {"status": "denied"})
        self.assertEqual(operate(self.w, "unit", {"action": "status"})["version"], 0)
        request["value"] = VALUE
        result = self.c.call(request)
        self.assertEqual(result["status"], "assessed")
        self.assertEqual(result, self.c.call(request))
        slot = {"anchor": "hall", "when": DAY}
        draft = operate(self.w, "unit", {"action": "review", **slot})
        operate(self.w, "unit", {"action": "decide", **slot, "choose": result["claim"],
                                  "ticket": draft["ticket"], "reason": "verified full original"})
        fresh = Client(Workspace(self.w.root), "unit")
        row = fresh.call({"action": "read", "day": DAY, "anchor": "hall"})
        self.assertEqual(row["value"], VALUE)
        self.assertEqual(fresh.call({"action": "check", "day": DAY, "pin": row["pin"]}), {"status": "ready"})

    def test_incomplete_worker_output_does_not_clear_the_queue(self):
        rid = self.c.call({"action": "capture", "id": "reference", "text": SOURCE})["receipt"]
        def omit_exception(item):
            return {"outcome": "ok", "claims": [{**CLAIM, "value": VALUE.split("，")[0]}]}
        self.assertEqual(Worker(self.c, omit_exception).step(), {"degraded": 1})
        request = {"action": "assess", "level": "private", "receipt": rid, "id": "agent",
                   "outcome": "ok", "claims": [{**CLAIM, "id": "held", "value": "可借用东厅"}]}
        self.assertEqual(self.c.call(request), {"status": "denied"})
        self.assertEqual(self.c.call({"action": "pending", "level": "private"})["items"][0]["receipt"], rid)
        request["claims"][0]["value"] = VALUE
        self.assertEqual(self.c.call(request)["status"], "ok")
        for f in tools(self.c):
            fields = f["inputSchema"]["properties"]
            if f["name"] == "memory_suggest":
                self.assertIn("qualifiers", fields)
            if f["name"] == "memory_assess":
                self.assertIn("qualifiers", fields["claims"]["items"]["properties"])
