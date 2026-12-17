"""Question navigation remains separate from literal matching and authority."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.transport import tools
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, receipt
from test_recall import key


@unittest.skipUnless(which("git"), "requires Git")
class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        self.w = Workspace.create(self.root/"vault", cfg)
        self.w.broker.stores["private"].commit(
            key("venue", "常用会场在西厅") + key("entrance", "东入口集合") +
            key("classes", "weekly dance class") + key("unused", "dancer") +
            receipt("clue", "可借用北厅", anchor="pending-room"))
        self.c = Client(self.w, "unit")

    def query(self, text, **options):
        return self.c.call({"action": "recall", "day": DAY, "mode": "question",
                            "query": text, **options})

    def keys(self, text, **options):
        return [row["anchor"] for row in self.query(text, **options)["items"]]

    def test_questions_are_opt_in(self):
        question = "平常去哪个会场？"
        self.assertFalse(self.keys(question, mode="literal"))
        self.assertEqual(self.keys(question), ["venue"])
        self.assertEqual(self.keys("Where is the ＤＡＮＣＥ?"), ["classes"])
        self.assertEqual(self.keys("不存在的楼梯？"), [])
        self.assertFalse(self.keys("什么？"))
        self.assertFalse(self.keys("北厅"))
        self.assertEqual(self.keys("去哪里？", terms=["西厅", "会场"]), ["venue"])
        self.assertEqual(self.query(question)["items"][0]["match"], "overlap")
        self.assertEqual(self.keys("西庭"), [])  # no sound-alike guessing
        self.assertEqual(self.keys("在会场集合吗", terms=["西厅"], lines=1), ["venue"])
        self.assertEqual(self.keys("集合", terms=["西厅"], lines=1), ["entrance"])
        self.assertTrue(self.query("集合", terms=["会场"], lines=1)["truncated"])
        self.assertEqual(self.keys("西厅", required=["classes"], lines=1), ["classes"])
        self.assertEqual(self.query("西厅", required=["venue"], budget=10), {"status": "budget_exceeded"})

    def test_modal_words_alone_do_not_match_the_wrong_subject(self):
        self.w.broker.stores["private"].commit(
            key("a-pool", "泳池允许佩戴泳镜。Swimming allowed today.") +
            key("z-hall", "会议厅安排茶歇。Coffee break in the auditorium."))
        self.assertEqual(self.keys("会议厅是否允许茶歇？"), ["z-hall"])
        self.assertEqual(self.keys("Is coffee allowed?", lines=1), ["z-hall"])
        self.assertEqual(self.keys("Can I use the auditorium?"), ["z-hall"])
        self.assertFalse(self.keys("Is parking allowed?"))
        self.assertFalse(self.keys("是否允许滑板？"))
        self.assertEqual(self.keys("允许"), ["a-pool"])
        self.assertEqual(self.keys("是否允许？"), ["a-pool"])
        self.assertEqual(self.keys("允许", mode="literal"), ["a-pool"])
        self.assertEqual(self.keys("Are visitors allowed?", terms=["allowed"]), ["a-pool"])

    def test_restricted_and_unknown(self):
        self.w.broker.stores["sensitive"].commit(key("venue", "restricted hall"))
        self.assertFalse(self.keys("常用会场在哪里？", terms=["hall"]))
        self.assertEqual(self.query("西厅", required=["venue"])["status"], "permission_required")
        self.assertEqual(self.c.session.taint, "public")

    def test_limits_and_mcp_contract(self):
        for text, opts in [(" ", {}), ("x"*513, {}), ("x", {"mode": "semantic"}),
                           ("x", {"mode": "literal", "terms": ["a"]}), ("x", {"terms": "hall"}),
                           ("x", {"terms": [0]}), ("x", {"terms": [" "]}), ("x", {"terms": ["x"]*9}),
                           ("x", {"terms": ["a"*65]})]:
            with self.subTest(text=text, opts=opts):
                self.assertEqual(self.query(text, **opts), {"status": "denied"})
        schema = next(x for x in tools(self.c) if x["name"] == "memory_recall")["inputSchema"]
        self.assertIn("question", schema["properties"]["mode"]["enum"])
        self.assertEqual(schema["properties"]["terms"]["maxItems"], 8)
