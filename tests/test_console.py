from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.console import Console, show
from memorystrata.operator import operate
from memorystrata.worker import Worker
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
        before = self.enter("5", "?去哪个会场？", DAY, "")
        self.assertIn("会场设在西厅", before)
        self.assertIn("只匹配了部分词", before)
        replacement = self.client.call(suggest("change", "明天改用东厅"))
        shown = self.enter("5", "?去哪个会场？", DAY, "")
        self.assertIn("没有可展示的匹配项", shown)
        self.assertNotIn("西厅", shown)
        self.assertNotIn("东厅", shown)
        history = self.enter("3", "channel", "", "")
        self.assertIn("会场设在西厅", history)
        self.assertIn("历史与依据仅供核对，不能作为当前执行凭据。", history)
        draft = operate(self.w, "unit", {"action": "review", "anchor": "channel", "when": DAY})
        operate(self.w, "unit", {"action": "decide", "anchor": "channel", "when": DAY,
                                 "ticket": draft["ticket"], "choose": replacement["claim"],
                                 "reason": "checked the synthetic venue change"})
        self.assertIn("明天改用东厅", self.enter("5", "东厅", DAY, ""))

    def test_recover_pending_and_read(self):
        self.client.call({"action": "capture", "id": "fresh", "text": "a note"})
        self.enter("4", "1", "", "")
        self.assertEqual(self.client.call(ask())["status"], "pending")
        self.enter("4", "1", "F", "channel", DAY, "A", "YES", "1", "checked", "YES", "")
        self.assertIn('channel："A"', self.enter("5", "channel", DAY, ""))
        self.client.call({"action": "capture", "id": "another", "text": "thank you"})
        self.enter("4", "1", "N", "YES", "")
        self.assertEqual(self.client.call(ask())["value"], "A")

    def test_pending_summary_distinguishes_no_parser_from_no_information(self):
        note = "Do not echo the unselected contents of this engineering note."
        row = self.client.call({"action":"capture", "id":"ordinary", "text":note})
        label = self.enter("4", "", "")
        self.assertIn("已收件，尚未处理", label)
        self.assertNotIn(note, label)
        self.assertEqual(Worker(self.client).step(1), {"degraded":1})
        label = self.enter("4", "", "")
        self.assertIn("默认处理器只读约定格式", label)
        self.assertNotIn(note, label)
        self.assertEqual(self.client.call(ask())["status"], "pending")
        v = operate(self.w, "unit", {"action":"status"})["version"]
        operate(self.w, "unit", {"action":"submit", "expected":v, "events":[{
            "id":"manual-gap", "op":"assess", "data":{"receipt":row["receipt"], "claims":[],
               "outcome":"degraded", "reason":"outside private processor detail", "retry":"later"}
        }]})
        label = self.enter("4", "", "")
        self.assertIn("仍待核对", label)
        self.assertNotIn("private processor detail", label)
        self.assertEqual(self.client.call(ask())["status"], "pending")

    def test_review_passages_cannot_partially_close_a_multi_field_original(self):
        first = "Use the west hall only by reservation."
        second = "Coat room is closed if the staff are away."
        original = first+"\n\n"+second
        # Operator-predeclared fields, not hints supplied by an automated client.
        self.w.owner("private", [{
            "id": "original", "at": "2026-01-01T00:00:00Z", "scope": "unit", "op": "capture", "data": {
                "origin": "owner-file", "edition": "v1", "text": original,
                "targets": ["channel", "coats"]}}],
            expected=0)
        self.assertIn("涉及多个", self.enter("4", "1", "F", ""))
        self.assertIn("第 2 段", self.enter("4", "1", "P", "2", "", "", ""))
        self.assertEqual(self.client.call(ask())["status"], "pending")
        self.assertEqual(self.w.broker.stores["private"].read().version, 1)
        self.enter("4", "1", "P", "2", "", "3", DAY, "", "")
        self.assertEqual(self.w.broker.stores["private"].read().version, 1)
        self.assertIn("全部候选", self.enter("4", "1", "P", "2", "", "3", DAY, "YES", ""))
        book = self.w.broker.stores["private"].read()
        self.assertEqual(book.version, 2)
        self.assertEqual(book.raw["original"]["text"], original)
        self.assertEqual({(c["key"][1], c["key"][2], c["fragment"], c["value"], c["receipt"])
                          for c in book.claims.values()},
                         {("channel", "unknown", first, first, "original"),
                          ("coats", DAY, second, second, "original")})
        self.assertEqual(self.client.call(ask())["status"], "absent")
        self.assertEqual(self.client.call({**ask(), "anchor": "coats"})["status"], "absent")

    def test_unknown_fields_can_reuse_only_owner_checked_names_without_auto_approval(self):
        self.client.call({**suggest("old-name", "prior-private-room-value"), "anchor":"agenda.room"})
        self.enter("1", "1", "1", "checked", "YES", "")
        self.client.call({**suggest("denied-name", "prior-private-backup-value"), "anchor":"agenda.backup"})
        self.enter("1", "1", "NO", "rejected", "YES", "")
        self.client.call({**suggest("guess-name", "unreviewed-private-guess"), "anchor":"agenda.model-guess"})
        original = "Future events will use the second hall only when it is reserved."
        new = self.client.call({"action":"capture", "id":"fresh-original", "text":original})
        store = self.w.broker.stores["private"]
        version = store.read().version
        shown = self.enter("4", "1", "P", "/agenda", "", "", "")
        self.assertIn("1. agenda.room", shown)
        self.assertNotIn("agenda.backup", shown)
        self.assertNotIn("agenda.model-guess", shown)
        self.assertNotIn("prior-private-room-value", shown)
        self.assertNotIn("unreviewed-private-guess", shown)
        self.assertEqual(store.read().version, version)
        self.assertIn(new["receipt"], store.read().queue)
        shown = self.enter("4", "1", "P", "/agenda", "1", "", "1", DAY, "YES", "")
        self.assertIn("全部候选", shown)
        b = store.read()
        self.assertEqual(b.version, version+1)
        self.assertEqual(b.raw[new["receipt"]]["targets"], [])
        self.assertEqual(b.raw[new["receipt"]]["text"], original)
        fresh = [c for c in b.claims.values() if c["receipt"] == new["receipt"]]
        self.assertEqual(len(fresh), 1)
        self.assertEqual((fresh[0]["key"], fresh[0]["fragment"]), (("unit","agenda.room",DAY), original))
        self.assertNotEqual(self.client.call({**ask(), "anchor":"agenda.room"}).get("value"), original)

    def test_known_fields_never_list_other_scope_or_future_reviews(self):
        from test_journal import DAY as filed_day, receipt, review
        cfg = default_config("unit")
        cfg["scopes"]["other"] = "private"
        isolated = Workspace.create(self.root/"two-scopes", cfg)
        store = isolated.broker.stores["private"]
        first = receipt("foreign", "foreign", "agenda.foreign")
        first += [review("foreign", ["foreign"], uid="foreign-review", anchor="agenda.foreign")]
        store.commit([{**e, "scope":"other"} for e in first])
        own = receipt("own", "own", "agenda.own")
        own += [review("own", ["own"], uid="own-review", anchor="agenda.own", when=filed_day)]
        store.commit(own)
        output = []
        console = Console(isolated, "unit", ask=lambda _: "1", say=output.append)
        self.assertIsNone(console.known_fields("agenda", 3))
        self.assertEqual(console.known_fields("agenda", 6), "agenda.own")
        self.assertNotIn("agenda.foreign", "\n".join(output))

    def test_known_field_projection_refuses_latest_clear_dependency(self):
        from copy import deepcopy
        from unittest.mock import patch
        from memorystrata.book import Book
        from test_journal import receipt, review
        from test_security_local_bound import BASE, admission, event, governance_events
        prefix = Book()
        ancestor = event("upstream","security-observe",{"payload":"fictional upstream"},
                         admission=admission(1,"upstream"))
        prefix.accept(ancestor)
        rows = receipt("field","fictional old","agenda.masked") + [
            review("field",["field"],uid="review-field",anchor="agenda.masked")]
        for n, existing in enumerate(rows,2):
            row = {**deepcopy(existing),"at":BASE}
            if row["op"] == "capture":
                row["admission"] = admission(n,"masked",C=["upstream"])
            prefix.accept(row)
        latest = deepcopy(prefix)
        for row in governance_events("mask","upstream","tombstone","fictional",None,
                                     target_event=ancestor):
            latest.accept(row)
        shown = []
        console = Console(self.w,"unit",ask=lambda _:self.fail("must not select hidden field"),say=shown.append)
        # Only a pure replay view is injected, no governance write or native
        # control is performed. The current tombstone takes precedence.
        with patch("memorystrata.console.read_snapshot",
                   side_effect=lambda _data,version=None:(None,None,latest if version is None else prefix)):
            self.assertIsNone(console.known_fields("agenda",prefix.version))
        self.assertNotIn("agenda.masked",chr(10).join(shown))

    def test_controlled_task_metadata_stops_before_old_display_or_creation(self):
        from test_security_local_bound import WorkspaceLocalBinding
        cfg = WorkspaceLocalBinding.config(None)
        w = Workspace.create(self.root/"controlled-task",cfg,device_id="node-fixture")
        shown = []
        console = Console(w,"unit",ask=lambda _:"fragment",say=shown.append)
        from memorystrata.wire import Invalid
        with self.assertRaises(Invalid):
            console.task()
        self.assertFalse(shown)
        self.assertEqual(w.broker.stores["private"].read().version,0)

    def test_manual_passage_can_propose_an_explicit_utc_second_but_not_guess_one(self):
        at = "2032-03-18T10:11:12Z"
        original = "Final theatre schedule takes effect at "+at+"."
        source = self.client.call({"action":"capture", "id":"precise-original", "text":original})
        ledger = self.w.broker.stores["private"]
        before = ledger.read().version
        self.enter("4", "1", "P", "schedule", "", "1", "2032-03-18T10:11:13Z", "YES", "")
        self.assertEqual(ledger.read().version, before)
        self.assertIn(source["receipt"], ledger.read().queue)
        result = self.enter("4", "1", "P", "schedule", "", "1", at, "YES", "")
        self.assertIn("全部候选", result)
        self.assertEqual(ledger.read().version, before+1)
        self.assertEqual(ledger.read().effective(("unit","schedule",at))["status"], "candidate")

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

    def test_new_wording_carries_prior_owner_basis_only_in_same_slot(self):
        first = self.client.call(suggest("first", "use the west gate"))
        self.enter("1", "1", "NO", "north entrance remains in force", "YES", "")
        second = self.client.call(suggest("rephrased", "enter on the west side"))
        same = {"action": "review", "anchor": "channel", "when": DAY}
        reopened = Workspace(self.w.root)
        basis = operate(reopened, "unit", same)["prior_decision"]
        self.assertIsNone(basis["choose"])
        self.assertEqual(basis["reviewed"], [first["claim"]])
        self.assertNotIn(second["claim"], basis["reviewed"])
        self.assertEqual(basis["reason"], "north entrance remains in force")
        self.assertEqual(operate(reopened, "unit", {"action": "receipt", "id": basis["id"]})
                         ["data"]["reason"], basis["reason"])
        shown = self.enter("1", "1", "", "")
        for snippet in ("上次之后新增", "上次已审", "驳回当时整组提议", basis["reason"]):
            self.assertIn(snippet, shown)
        self.assertNotIn(basis["reason"], str(self.client.call(ask())))
        self.client.call({**suggest("later", "enter on the west side"), "day": "2033-07-01"})
        self.assertNotIn("prior_decision", operate(reopened, "unit", {**same, "when": "2033-07-01"}))
        self.client.call({**suggest("other-field", "enter on the west side"), "anchor": "other"})
        self.assertNotIn("prior_decision", operate(reopened, "unit", {**same, "anchor": "other"}))

    def test_undated_candidate_has_a_separate_dating_confirmation(self):
        self.client.call({**suggest("undated", "West"), "day": "unknown"})
        before = operate(self.w, "unit", {"action": "status"})["version"]
        self.enter("1", "1", "D", "1", DAY, "", "")
        self.assertEqual(operate(self.w, "unit", {"action": "status"})["version"], before)
        output = self.enter("1", "1", "D", "1", DAY, "Checked the approved schedule", "YES", "")
        self.assertIn("已保留原引用", output)
        self.assertEqual(self.client.call(ask())["status"], "absent")
        self.assertIn("已记录裁决", self.enter("1", "1", "1", "checked separately", "YES", ""))
        self.assertEqual(self.client.call(ask())["value"], "West")

    def test_owner_backup(self):
        self.enter("7", str(self.root/"kit"), "YES", str(self.root/"daily"), "YES", "")
        self.assertTrue((self.root/"daily"/"manifest").is_file())
