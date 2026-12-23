"""Synthetic review metadata only. Also runnable with the installed standard zipapp."""
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import which
import unittest

from memorystrata.access import Broker, Profile
from memorystrata.journal import Journal
from memorystrata.triage import Card, Delivery, Policy, plan
from memorystrata.wire import Invalid


def card(i, **overrides):
    base = Card("orchard", "private", f"{i:032x}", "pending", 98, None,
                False, False, False, False, False, True)
    return replace(base, **overrides)


def sent(i, at, handled=False):
    return Delivery("orchard", "private", f"{i:032x}", at, handled)


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        levels = {k: self.root/k for k in ("private", "sensitive")}
        self.broker = Broker(levels, {"orchard": "private", "grove": "private"}, policy="demo", admitted=True)
        self.s = self.broker.issue(Profile("viewer", "fixture", "local", ("orchard",)))
        # Examples only, not product tuning constants.
        self.policy = Policy(window_seconds=10, cap=3, dormant_seconds=30, ignored_windows=2,
                             quiet_windows=1, quiet_cap=1)

    def select(self, cards, deliveries=(), policy=None, now=100):
        return plan(self.broker, self.s, "orchard", "private", now=now, policy=policy or self.policy,
                    cards=cards, deliveries=deliveries)

    def test_filter_and_rank_unknown_is_not_zero(self):
        rows = [card(1, weak=True, sources=1), card(2, updated=70), card(3, heals=True),
                card(4, sources=0), card(5, active=False), card(6, weak=True, sources=None),
                card(7, tension=True), card(8, difficult=True), card(9, impact=True)]
        out = self.select(rows)
        self.assertEqual(out["filtered"], {"weak_evidence": 2, "dormant": 1, "self_healing": 1,
                                           "no_review_signal": 1})
        self.assertEqual(out["ordinary"], [card(i).key for i in (9, 8, 7)])
        self.assertEqual(out["unselected"], 1)
        self.assertEqual(self.select(rows[::-1]), out)
        self.assertEqual(self.select([card(1, updated=71)])["ordinary"], [card(1).key])

    def test_zero_quota_does_not_hide_urgent_or_promote(self):
        rows = [card(1), card(2, state="disputed", updated=0, sources=0),
                card(3, state="verify_change", heals=True), card(4, state="permission_required"),
                card(5, state="permission_required"), card(6, state="denied")]
        policy = replace(self.policy, cap=0, quiet_cap=0)
        out = self.select([*rows, rows[1]], policy=policy)
        self.assertEqual(out["status"], "review_only")
        self.assertEqual(out["ordinary"], [])
        self.assertEqual(out["unselected"], 1)
        self.assertEqual(out["urgent"], [{"key": card(2).key, "reason": "disputed"},
                                         {"key": card(3).key, "reason": "verify_change"}])
        self.assertEqual(out["boundary_warnings"], ["denied", "permission_required"])
        self.assertNotIn(card(4).key, str(out))
        # A refreshed snapshot with a resolved conflict has no stale card.
        self.assertFalse(self.select([], policy=policy)["urgent"])

    def test_hard_cap_over_multiple_calls_in_same_half_open_window(self):
        rows = [card(i) for i in range(6)]
        d = [sent(0, 99, True), sent(1, 100), sent(2, 104)]
        out = self.select(rows, d, now=109)
        self.assertEqual(out["ordinary"], [card(0).key])
        self.assertFalse(self.select(rows, d+[sent(0, 109)], now=109)["ordinary"])
        self.assertEqual(len(self.select(rows, d, now=110)["ordinary"]), 3)
        self.assertFalse(self.select([card(0, active=False)])["ordinary"])

    def test_backoff_uses_distinct_sent_windows_and_can_recover(self):
        rows = [card(i) for i in range(4)] + [card(9, state="verify_change")]
        self.assertFalse(self.select(rows, [sent(1, 90), sent(2, 91)])["backoff"])
        d = [sent(2, 80), sent(3, 99)]
        for receipts in permutations(d):
            out = self.select(rows, receipts)
            self.assertTrue(out["backoff"])
            self.assertEqual(out["effective_cap"], 0)
            self.assertEqual(out["urgent"][0]["key"], card(9).key)
        resumed = self.select(rows, d, now=110)
        self.assertTrue(resumed["backoff"])
        self.assertEqual(resumed["ordinary"], [card(0).key])
        self.assertFalse(self.select(rows, d+[sent(0, 110, True)], now=120)["backoff"])

    def test_hidden_scope_level_and_telemetry_are_invisible(self):
        visible = [card(0)]
        hidden = [card(1, scope="grove", state="disputed"),
                  card(2, level="sensitive", state="permission_required"),
                  card(3, scope="grove", key="not an opaque key")]
        history = [replace(sent(5, 100), scope="grove"),
                   replace(sent(9, 100), level="sensitive")]
        self.assertEqual(self.select(visible), self.select(visible+hidden, history))
        self.assertEqual(self.s.taint, "private")

    def test_no_grant_or_revoked_session_cannot_enumerate_even_counts(self):
        def trap():
            raise AssertionError("must not enumerate")
            yield
        def at(scope, level):
            return plan(self.broker, self.s, scope, level, now=100, policy=self.policy,
                        cards=trap(), deliveries=trap())
        self.assertEqual(at("grove", "private"), {"status": "denied"})
        self.assertEqual(at("orchard", "sensitive"), {"status": "permission_required", "required_level": "sensitive"})
        self.s.taint = "sensitive"
        self.assertEqual(at("orchard", "private"), {"status": "denied"})
        self.broker.revoke(self.s)
        self.assertEqual(at("orchard", "private"), {"status": "denied"})

    def test_revocation_during_snapshot_does_not_release_plan(self):
        def changing():
            yield card(3)
            self.broker.authorize(self.s, "orchard", "private", allow=False)
        self.assertEqual(self.select(changing()), {"status": "denied"})

    @unittest.skipUnless(which("git"), "requires Git")
    def test_reproducible_plan_neither_creates_nor_mutates_a_ledger(self):
        Journal.create(self.root/"private", "private")
        def snapshot():
            return {str(p.relative_to(self.root)): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        rows, d = (card(1), card(2, state="disputed")), (sent(4, 100),)
        self.assertEqual(self.select(rows, d), self.select(rows, d))
        self.assertEqual(before, snapshot())
        self.assertFalse((self.root/"sensitive").exists())

    def test_invalid_visible_input_fails_closed_without_echo(self):
        secret = "synthetic text that must not be echoed"
        for rows, receipts in [([card(1, key=secret)], []),
                               ([card(1, state=secret)], []),
                               ([card(1), card(1, state="disputed")], []),
                               ([card(1, sources=-1)], []),
                               ([card(1, updated=103)], []),
                               ([], [sent(1, 101)]),
                               ([], [replace(sent(1, 90), key=secret)])]:
            with self.assertRaises(Invalid) as cm:
                self.select(rows, receipts)
            self.assertNotIn(secret, str(cm.exception))
        for patch in ({"cap": True}, {"window_seconds": 0}, {"quiet_cap": 4}, {"ignored_windows": 0}):
            with self.assertRaises(Invalid):
                replace(self.policy, **patch)
