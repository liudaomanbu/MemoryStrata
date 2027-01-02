"""Actual project correction, independent of the legacy synthetic editing lab."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.draft import edit
from memorystrata.operator import operate
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config

DAY, NEXT = "2020-01-01", "2020-01-02"
SLOT = {"anchor": "strategy", "day": DAY}


@unittest.skipUnless(which("git"), "requires Git")
class Edit(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(root/"vault", default_config("unit"))
        self.store = self.w.broker.stores["private"]
        self.file = root/"my draft.md"
        self.client = Client(self.w, "unit")
        self.addCleanup(self.client.close)
        result = self.client.call({"action": "suggest", "id": "prior", "text": "Use blue.",
                                   "value": "blue", **SLOT})
        opts = {"anchor": "strategy", "when": DAY}
        item = operate(self.w, "unit", dict(action="review", **opts))
        operate(self.w, "unit", dict(action="decide", ticket=item["ticket"], **opts,
                choose=result["claim"], reason="verified"))
        self.version = self.store.read().version

    def prepare(self, body=b"amber"):
        edit(self.w, "unit", self.file, **SLOT)
        self.file.write_bytes(self.file.read_bytes().replace(b"\nblue\n", b"\n"+body+b"\n"))

    def review(self, approve=None):
        return edit(self.w, "unit", self.file, reason="earlier transcription error", approve=approve)

    def test_move_exact_bytes_and_history(self):
        self.prepare("修订\n\n**正文**".encode())
        self.file = self.file.rename(self.file.with_name("moved.md"))
        source = b"\xef\xbb\xbf"+self.file.read_bytes().replace(b"\n", b"\r\n")
        self.file.write_bytes(source)
        before = self.client.call(dict(action="read", **SLOT))
        self.assertEqual(before["value"], "blue")
        plan = self.review()
        self.assertEqual((plan["before"], plan["after"]), ("blue", "修订\n\n**正文**"))
        self.assertEqual(self.store.read().version, self.version)
        result = self.review(plan["approve"])
        self.assertEqual(self.review(plan["approve"])["status"], "already_recorded")
        b = self.store.read()
        self.assertEqual(b.version, self.version+3)
        self.assertEqual(b.raw[result["receipt"]]["text"].encode(), source)
        prior = self.store.read(version=self.version)
        self.assertEqual(prior.query("unit", "strategy", DAY)["value"], "blue")
        self.assertEqual(b.query("unit", "strategy", DAY)["value"], plan["after"])
        self.assertEqual(len(b.events[result["decision"]]["data"]["attestation"]["sources"]), 2)
        self.assertEqual(self.client.call(dict(action="check", day=DAY, pin=before["pin"]))["status"], "pending")
        self.assertEqual(self.client.call(dict(action="draft", **SLOT))["status"], "denied")

    def test_retired_draft_tag_refused_before_matching_a_request(self):
        self.prepare()
        raw = self.file.read_bytes().replace(b'"format":"state"', b'"format":"state-1"')
        self.file.write_bytes(raw)
        with self.assertRaisesRegex(Invalid, "draft identity changed"):
            self.review()
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual(self.store.read().version, self.version)

    def test_no_implicit_changes(self):
        self.prepare()
        data = self.file.read_bytes()
        ticket = self.review()["approve"]
        self.file.write_bytes(data.replace(b"amber", b"green"))
        with self.assertRaises(Invalid):
            self.review(ticket)
        self.file.write_bytes(data)
        with self.assertRaises(Invalid):
            edit(self.w, "unit", self.file, reason="different", approve=ticket)
        self.client.call({"action": "suggest", "id": "other", "text": "Use green.",
                          "anchor": "other", "value": "green", "day": DAY})
        with self.assertRaises(Invalid):
            self.review(ticket)
        self.assertEqual(self.store.read().query("unit", "strategy", NEXT)["value"], "blue")

    def test_target_and_contents(self):
        with self.assertRaises(Invalid):
            edit(self.w, "unit", self.file, anchor="strategy", day=NEXT)
        with self.assertRaises(Invalid):
            edit(self.w, "unit", self.w.root/"work"/"edit.md", **SLOT)
        self.prepare()
        data = self.file.read_bytes()
        with self.assertRaises(FileExistsError):
            edit(self.w, "unit", self.file, **SLOT)
        for broken in (data.replace(b'"scope"', b'"scope":"unit","scope"'),
                       data.replace(b'"anchor"', b'"moved":true,"anchor"'),
                       data.replace(b"strategy", b"different"), data.replace(b"unit", b"else"),
                       data.replace(b"amber", b"password: synthetic"), data.replace(b"amber", b""),
                       data.replace(b"amber", b"blue"), data.replace(b"amber", b"<<<<<<< red\namber")):
            self.file.write_bytes(broken)
            with self.assertRaises(Invalid):
                self.review()
        self.assertEqual(self.store.read().version, self.version)
        self.file.write_bytes(data)
        self.w = self.w.change(paused=True).change(paused=False)
        with self.assertRaises(Invalid):
            self.review()

    def test_closed_interval(self):
        events = [
            {"id": "new", "op": "capture", "data": {"origin": "owner", "edition": "v1",
             "targets": ["strategy"], "text": "later"}},
            {"id": "next", "op": "assess", "data": {"receipt": "new", "outcome": "ok",
             "claims": [{"anchor": "strategy", "id": "other", "value": "later", "grade": "direct",
                         "fragment": "later", "when": NEXT, "until": "2020-01-04"}]}},
            {"id": "accept", "op": "review", "data": {"actor": "owner", "anchor": "strategy",
             "choose": "other", "reviewed": ["other"], "when": NEXT, "reason": "verified"}},
        ]
        operate(self.w, "unit", dict(action="submit", expected=self.version, events=events))
        self.prepare()
        preview = self.review()
        self.assertEqual(preview["until"], NEXT)
        self.review(preview["approve"])
        self.file = self.file.with_name("next.md")
        edit(self.w, "unit", self.file, anchor="strategy", day=NEXT)
        self.file.write_bytes(self.file.read_bytes().replace(b"later", b"second"))
        self.review(self.review()["approve"])
        b = self.store.read()
        self.assertEqual(b.query("unit", "strategy", DAY)["value"], "amber")
        self.assertEqual(b.query("unit", "strategy", NEXT)["value"], "second")
        self.assertEqual(b.query("unit", "strategy", "2020-01-04")["status"], "absent")
        self.assertNotIn("until", b.effective(("unit", "strategy", DAY)))

    def test_projected_tombstone_denies_draft_stage_preview_and_old_receipt(self):
        from copy import deepcopy
        from unittest.mock import patch
        from memorystrata.book import Book
        from test_security_local_bound import admission, event as control_event, governance_events

        def projection(target):
            # Replay-only fixture over ordinary disposable originals.  The
            # synthetic governance rows are NEVER published or treated as a
            # real owner action.
            full = Book()
            # Direct ordinary-capture tombstones are intentionally not
            # enabled. Use the supported isolated-observation projection
            # as an actual upstream dependency in this in-memory replay.
            observation = "fictional-upstream"
            existing_events = list(self.store.read().events.values())
            first_time, last_time = existing_events[0]["at"], existing_events[-1]["at"]
            control = control_event(observation, "security-observe", {"payload": "fictional source"},
                                    admission=admission(1, observation))
            full.accept({**control, "at": first_time})
            for position, existing in enumerate(existing_events, 2):
                event = deepcopy(existing)
                if event["id"] == target:
                    event["admission"] = admission(position, target, C=[observation])
                full.accept(event)
            for row in governance_events("testmask", observation, "tombstone", "fictional reason", None,
                                         target_event=full.events[observation]):
                full.accept({**row, "at": last_time})
            return full

        book = self.store.read()
        first = next(iter(book.raw))
        original = deepcopy(book.events[first])
        latest = projection(first)
        with patch("memorystrata.draft.read_snapshot", return_value=(None, None, latest)):
            with self.assertRaises(Invalid):
                edit(self.w, "unit", self.file, **SLOT)
            self.assertFalse(self.file.exists())
        self.prepare()
        with patch("memorystrata.draft.read_snapshot", return_value=(None, None, latest)):
            with self.assertRaises(Invalid):
                self.review()
        self.assertEqual(self.store.read().events[first], original)

        # Positive existing owner-only ordinary edit, followed by a pure
        # projection fixture with its acceptance invalidated. No old
        # original or stored bytes may be returned as an idempotent answer.
        plan = self.review()
        result = self.review(plan["approve"])
        observed = deepcopy(self.store.read().events[result["receipt"]])
        latest = projection(result["receipt"])
        with patch("memorystrata.draft.read_snapshot", return_value=(None, None, latest)):
            with self.assertRaises(Invalid):
                self.review(plan["approve"])
        self.assertEqual(self.store.read().events[result["receipt"]], observed)
