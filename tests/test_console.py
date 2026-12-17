from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.console import Console, show
from memorystrata.operator import operate
from memorystrata.workspace import Workspace, default_config
from test_client import ask, DAY, suggest


@unittest.skipUnless(which("git"), "requires git")
class OperatorConsole(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"vault", default_config("unit"))
        self.client = Client(self.w, "unit")

    def enter(self, *answers):
        display = []
        stream = iter(answers)
        Console(self.w, "unit", ask=lambda _: next(stream), say=display.append).loop()
        self.assertIsNone(next(stream, None))
        return "\n".join(display)

    def test_cancel_before_and_after_publication(self):
        self.enter("2", "use A", "channel", DAY, "A", "", "")
        self.assertEqual(operate(self.w, "unit", {"action": "status"})["version"], 0)
        self.enter("2", "use A", "channel", DAY, "A", "YES", "", "")
        self.assertEqual(self.client.call(ask())["status"], "absent")
        output = self.enter("1", "1", "1", "verified", "YES", "")
        self.assertIn("use A", output)
        self.assertIn("已记录裁决", output)
        self.assertEqual(self.client.call(ask())["value"], "A")
        self.enter("3", "channel", "1", "W", "1", "invalid", "YES", "")
        self.assertEqual(self.client.call(ask())["status"], "disputed")

    def test_rejection_and_new_value(self):
        self.client.call(suggest())
        self.enter("1", "1", "NO", "no basis", "YES", "")
        self.client.call(suggest("copy", "A"))
        self.assertIn("没有待审", self.enter("1", ""))
        self.client.call(suggest("changed", "B"))
        self.assertIn("候选  channel", self.enter("1", "", ""))

    def test_search_pending_change_and_overlap(self):
        self.client.call(suggest(value="会场设在西厅"))
        self.enter("1", "1", "1", "verified", "YES", "")
        self.client.call(suggest("change", "明天改用东厅"))
        shown = self.enter("5", "?去哪个会场？", DAY, "")
        self.assertIn("会场设在西厅", shown)
        self.assertIn("不能照旧执行", shown)
        self.assertIn("只匹配了部分词", shown)
        self.assertNotIn("东厅", shown)

    def test_recover_pending_and_read(self):
        self.client.call({"action": "capture", "id": "fresh", "text": "a note"})
        self.enter("4", "1", "", "")
        self.assertEqual(self.client.call(ask())["status"], "pending")
        self.enter("4", "1", "F", "channel", DAY, "A", "YES", "1", "checked", "YES", "")
        self.assertIn('channel："A"', self.enter("5", "channel", DAY, ""))
        self.client.call({"action": "capture", "id": "another", "text": "thank you"})
        self.enter("4", "1", "N", "YES", "")
        self.assertEqual(self.client.call(ask())["value"], "A")

    def test_task_and_pause(self):
        self.enter("6", "one", "finish", "", "2", "begin", "YES", "")
        self.enter("6", "one", "5", "verified", "YES", "")
        self.assertIn("completed", self.enter("6", "one", "", ""))
        self.enter("8", "YES", "8", "YES", "")
        self.assertEqual(self.client.call(ask())["status"], "denied")
        self.assertTrue(Workspace(self.w.root).active())

    def test_terminal_controls_escaped_and_noninteractive_refused(self):
        value = show("quoted\x1b[2J\r\n> \u202e")
        for c in ("\x1b", "\r", "\n", "\u202e"):
            self.assertNotIn(c, value)
        run = subprocess.run([sys.executable, "-B", "-m", "memorystrata", "project", "console",
                              "--home", self.w.root, "--scope", "unit"],
                             capture_output=True, input=b"8\nYES\n", timeout=30)
        self.assertEqual(run.returncode, 1)
        self.assertIn(b"interactive terminal required", run.stderr)
        self.assertTrue(self.w.active())

    def test_owner_backup(self):
        self.enter("7", str(self.root/"kit"), "YES", str(self.root/"daily"), "YES", "")
        self.assertTrue((self.root/"daily"/"manifest").is_file())
