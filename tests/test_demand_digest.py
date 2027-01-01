"""Scope-bound read digestion using fictional records only."""
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.journal import parse, stable
from memorystrata.operator import operate
from memorystrata.security import utc
from memorystrata.worker import Worker
from memorystrata.workspace import Workspace, default_config

DAY = "2031-06-02"
BASE = "2031-06-01"
FIELD = "release.channel"
SCOPE = "unit"
WAIT = {"status": "pending"}
DENIED = {"status": "denied"}


@skipUnless(which("git"), "Git required")
class DemandDigest(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config(SCOPE)
        cfg["scopes"]["other"] = "private"
        local = cfg["profiles"]["local"]
        local["scopes"] = [SCOPE, "other"]
        cfg["profiles"].update({
            "reader": {**local, "process": False, "collect": False},
            "node": {**local, "model": "configured-model", "loopback_port": 8080},
            "other-actor": {**local, "actor": "other-actor"},
            "other-edition": {**local, "edition": "v2"},
        })
        self.w = Workspace.create(root/"vault", cfg)
        self.c = self.client()

    def client(self, profile="local"):
        c = Client(self.w, SCOPE, profile)
        self.addCleanup(c.close)
        return c

    def book(self):
        return self.w.broker.stores["private"].read()

    def add(self, *rows):
        self.w.owner("private", list(rows), expected=self.book().version)

    def source(self, rid, value="fictional green", *, scope=SCOPE, targets=(FIELD,), day=DAY,
               text=None, **meta):
        return {"id": rid, "op": "capture", "scope": scope, "at": utc(), "data": {
            "origin": "local", "edition": self.c.session.profile.edition, "targets": list(targets),
            "text": text or f"remember {day} {FIELD}: {value}", **meta}}

    def read(self, client=None, **changes):
        return (client or self.c).call({"action": "read", "anchor": FIELD, "day": DAY, **changes})

    def approve(self, claim, day=DAY):
        review = operate(self.w, SCOPE, {"action": "review", "anchor": FIELD, "when": day})
        result = operate(self.w, SCOPE, {"action": "decide", "anchor": FIELD, "when": day,
                             "ticket": review["ticket"], "choose": claim,
                             "reason": "independent review of the fictional fixture"})
        self.assertEqual(result["status"], "recorded")

    def prior(self):
        cited = self.c.call({"action": "suggest", "id": "prior", "anchor": FIELD, "day": BASE,
                             "text": "fictional blue", "value": "fictional blue"})
        self.approve(cited["claim"], BASE)
        return self.read()["pin"]

    def test_fifo_scope_actor_edition_and_explicit_target(self):
        self.prior()
        others = (
            self.source("unbound", targets=()),
            self.source("not-target", targets=("release.note",)),
            self.source("foreign-scope", scope="other"),
            self.source("foreign-actor", origin="other-actor"),
            self.source("foreign-edition", edition="v2"),
            self.source("authority", authority=True),
        )
        valid = self.source("first", "fictional green on Mondays except closures", context="topic")
        self.add(*others, valid, self.source("second", "fictional green Friday"))
        orig = self.book()
        self.assertEqual(self.read(), WAIT)
        self.c.call({"action": "start", "day": DAY, "required": [FIELD]})
        self.assertEqual(self.book().version, orig.version)
        self.assertEqual(self.read(budget=1), WAIT)
        got = self.book()
        self.assertEqual(set(got.queue), {row["id"] for row in others} | {"second"})
        proposal = next(c for c in got.claims.values() if c["receipt"] == "first")
        self.assertEqual(proposal["value"], "fictional green on Mondays except closures")
        self.assertEqual(proposal["fragment"], valid["data"]["text"])
        self.assertEqual(got.effective((SCOPE, FIELD, DAY))["status"], "candidate")
        self.assertEqual(self.read(budget=5), WAIT)
        got = self.book()
        self.assertEqual(set(got.queue), {row["id"] for row in others})
        self.assertEqual(len(got.claims) - len(orig.claims), 2)
        self.assertEqual(self.read(budget=5), WAIT)
        self.assertEqual(self.book().version, got.version)

    def test_no_match_or_no_work_is_idempotent_and_manual_fallback_stays(self):
        n = self.book().version
        self.assertEqual(self.read(budget=1), {"status": "absent"})
        self.assertEqual(self.book().version, n)
        self.add(self.source("unbound", targets=()))
        n = self.book().version
        self.assertEqual(self.read(budget=5), WAIT)
        self.assertEqual(self.read(budget=5), WAIT)
        self.assertEqual(self.book().version, n)
        self.assertEqual(Worker(self.c).step(1, focus="release.other"), {"ok": 1})

    def test_opt_in_does_not_grant_cross_scope_or_processing(self):
        self.add(self.source("a"))
        n = self.book().version
        reader = self.client("reader")
        self.assertEqual(self.read(reader), WAIT)
        self.assertEqual(self.read(reader, budget=1), DENIED)
        self.assertEqual(self.read(self.client("node"), budget=1), DENIED)
        self.assertEqual(self.read(budget=1, scope="other"), DENIED)
        self.assertEqual(self.read(budget=1, profile="other-actor"), DENIED)
        self.assertEqual(self.read(budget=1, known_at=utc()), DENIED)
        for invalid in (0, 6, True, "1", 1.5, None):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.read(budget=invalid), DENIED)
        self.assertEqual(self.read(self.client("other-actor"), budget=1), WAIT)
        self.assertEqual(self.read(self.client("other-edition"), budget=1), WAIT)
        self.assertEqual(self.book().version, n)
        self.w.change(paused=True)
        self.assertEqual(self.read(budget=1), DENIED)
        self.assertEqual(self.book().version, n)

    def test_first_proposal_waits_for_human_review(self):
        self.add(self.source("only"))
        self.assertEqual(self.read(budget=1), WAIT)
        b = self.book()
        self.assertEqual(len(b.claims), 1)
        self.assertEqual(self.read(self.client(), budget=1), WAIT)
        self.assertEqual(self.read(), {"status": "absent"})
        self.assertEqual(self.book().version, b.version)
        self.approve(next(iter(b.claims)))
        answer = self.read(budget=1)
        self.assertEqual(answer["value"], "fictional green")
        self.assertEqual(self.c.call({"action": "check", "pin": answer["pin"], "day": DAY}), {"status": "ready"})

    def test_established_value_and_previous_pin_stay_blocked_after_digestion(self):
        old = self.prior()
        self.add(self.source("change"))
        self.assertEqual(self.read(budget=1), WAIT)
        self.assertEqual(self.book().queue, {})
        for reply in (self.read(), self.read(self.client("reader")), self.read(budget=1)):
            self.assertEqual(reply, {"status": "pending", "reason": "verify_change", "action_status": "verify_change"})
        self.assertNotEqual(self.c.call({"action": "check", "pin": old, "day": DAY})["status"], "ready")
        self.approve(next(c["id"] for c in self.book().claims.values() if c["receipt"] == "change"))
        self.assertEqual(self.read()["value"], "fictional green")

    def test_unrelated_or_future_cannot_restore_prior(self):
        old = self.prior()
        self.add(self.source("unchanged", "fictional blue"),
                 self.source("future", day="2031-06-03"))
        before = self.book().version
        self.assertEqual(self.read(budget=2), WAIT)
        self.assertEqual(self.book().version, before)
        self.assertEqual(self.read(), WAIT)
        self.assertNotEqual(self.c.call({"action": "check", "pin": old, "day": DAY})["status"], "ready")

    def test_batch_and_session_budget_charge_degraded_attempts_without_retry(self):
        self.add(self.source("multi", targets=(FIELD, "release.note")),
                 self.source("prose", text="Needs independent review."),
                 self.source("good"), self.source("next"))
        with patch("memorystrata.worker.READ_DIGEST_BUDGET", 3):
            self.assertEqual(self.read(budget=2), WAIT)
            b = self.book()
            self.assertEqual(b.queue["multi"]["reason"], "incomplete_target_coverage")
            self.assertEqual(b.queue["prose"]["reason"], "notation_required")
            self.assertEqual(b.queue["good"]["status"], "received")
            self.assertEqual(self.read(budget=5), WAIT)
            b = self.book()
            self.assertEqual(set(b.queue), {"multi", "prose", "next"})
            self.assertEqual(len(b.claims), 1)
            self.assertEqual(self.read(budget=5), WAIT)
            self.assertEqual(self.book().version, b.version)
            self.assertEqual(self.read(self.client(), budget=1), WAIT)
            self.assertNotIn("next", self.book().queue)

    def test_stdio_read_budget_contract(self):
        self.add(self.source("via-stdio"))
        command = [sys.executable, "-B", "-m", "memorystrata", "project", "mcp", "--home", str(self.w.root),
                   "--scope", SCOPE]
        frames = ({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                  {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"},
                  {"id": 3, "method": "tools/call", "params": {"name": "memory_read", "arguments": {
                      "anchor": FIELD, "day": DAY, "budget": 1}}})
        run = subprocess.run(command, check=True, capture_output=True, timeout=30,
                             input=b"".join(stable({"jsonrpc": "2.0", **f})+b"\n" for f in frames))
        replies = [parse(line)["result"] for line in run.stdout.splitlines()]
        tool = next(t for t in replies[1]["tools"] if t["name"] == "memory_read")
        self.assertEqual(tool["inputSchema"]["properties"]["budget"]["type"], "integer")
        self.assertNotIn("budget", tool["inputSchema"]["required"])
        self.assertEqual(parse(replies[2]["content"][0]["text"]), WAIT)
        self.assertEqual(len(self.book().claims), 1)
