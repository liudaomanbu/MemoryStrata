"""Core health is scoped, non-authoritative and observational; all inputs synthetic."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata import authority, health
from memorystrata.access import Broker, Profile
from memorystrata.workspace import Workspace, default_config
from test_contract import operation, record, source, time
from test_journal import event, receipt, review


def files(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@unittest.skipUnless(which("git"), "requires Git")
class Health(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "sandbox"
        cfg = default_config("unit")
        cfg["admitted"] = True  # synthetic test host
        cfg["levels"].append("sensitive")
        cfg["scopes"]["neighbor"] = "private"
        ws = Workspace.create(self.root, cfg)
        self.gate = ws.broker
        self.session = ws.issue()
        self.journal = self.gate.stores["private"]

    def check(self, **overrides):
        args = dict(scope="unit", level="private", reference_day="2032-01-05", candidate_age_days=4)
        return health.inspect_health(self.gate, self.session, **{**args, **overrides})

    def test_clean_redaction_repeatability_and_zero_writes(self):
        self.journal.commit(receipt("fixture", "do-not-emit") + [review("fixture", ["fixture"])])
        before = files(self.root)
        first = self.check()
        self.assertEqual(first["summary"], "clear")
        self.assertTrue(all(v == {"count": 0, "observed": []} for v in first["checks"].values()))
        self.assertEqual(self.check(), first)
        self.assertEqual(before, files(self.root))  # refs, objects, config & all files
        self.assertEqual(self.session.taint, "private")
        self.assertEqual(self.session.pins, {})

    def test_age_uses_candidate_arrival_not_effective_date_and_honours_window(self):
        self.journal.commit(receipt("old", "do-not-emit", when="2000-01-01", day=3))
        self.assertEqual(self.check()["checks"]["aged_candidates"]["count"], 0)
        old = self.check(candidate_age_days=2)["checks"]["aged_candidates"]
        self.assertEqual(old, {"count": 1, "observed": ["item-1"]})
        self.assertIsNone(self.check(reference_day="2032-01-02")["checks"]["aged_candidates"]["count"])
        self.journal.commit([review(None, ["old"], when="2000-01-01", day=4)])
        self.assertEqual(self.check(candidate_age_days=0)["checks"]["aged_candidates"]["count"], 0)

    def test_forward_reference_gaps_and_conflict_resolve_without_mutation(self):
        self.journal.commit(receipt("fix", "red", checked=True, replaces=["original"])
                            + receipt("r", "A", anchor="other", checked=True)
                            + receipt("b", "B", anchor="other", checked=True)
                            + [event("open-source", "capture", origin="fixture", edition="v",
                                     text="never expose me", targets=[])])
        before = files(self.root)
        out = self.check()
        for k in ("pending_gaps", "provenance"):
            self.assertEqual(out["checks"][k]["count"], 1)
        self.assertIsNone(out["checks"]["disputed_current"]["count"])  # other pending slot
        self.assertEqual(len(out["checks"]["disputed_current"]["observed"]), 1)
        self.assertEqual(out["checks"]["duplicate_current"]["count"], 0)
        for secret in ("never expose me", "original", "open-source", "other", "channel"):
            self.assertNotIn(secret, str(out))
        self.assertEqual(before, files(self.root))
        self.journal.commit(receipt("original", "blue", checked=True)
                            + [event("close", "assess", receipt="open-source", outcome="ok", claims=[])])
        self.assertEqual(self.check()["checks"]["provenance"]["count"], 0)
        self.assertEqual(self.check()["checks"]["pending_gaps"]["count"], 0)

    def test_expired_dispute_and_support_for_one_accepted_slot_are_not_duplicates(self):
        self.journal.commit(receipt("a", "A", checked=True) + receipt("b", "B", checked=True)
                            + receipt("c", "C", when="2032-01-02", day=2)
                            + receipt("d", "C", when="2032-01-02", day=2)
                            + [review("c", ["c", "d"], when="2032-01-02", day=2)])
        out = self.check()["checks"]
        self.assertEqual(out["duplicate_current"]["count"], 0)
        self.assertEqual(out["disputed_current"]["count"], 0)

    def test_unrelated_domains_do_not_change_counts_or_handles(self):
        self.journal.commit(receipt("only", "display nothing"))
        baseline = self.check()
        foreign = receipt("hidden", "masked", replaces=["missing"], checked=True)
        for e in foreign:
            e["scope"] = "neighbor"
        self.journal.commit(foreign)
        self.gate.stores["sensitive"].commit(receipt("high", "restricted-synthetic"))
        from memorystrata.git_bridge import pinned_snapshot
        with patch.object(health, "pinned_snapshot", wraps=pinned_snapshot) as observed:
            self.assertEqual(self.check(), baseline)
            observed.assert_called_once_with(self.journal.path)
            for kwargs in ({"scope": "neighbor"}, {"scope": "unknown"}, {"level": "sensitive"}):
                self.assertEqual(self.check(**kwargs), {"status": "denied"})
            observed.assert_called_once()
        self.gate.revoke(self.session)
        with patch.object(health, "pinned_snapshot") as store:
            self.assertEqual(self.check(), {"status": "denied"})
            self.session = self.gate.issue(Profile("agent", "model", "local", ("unit",)))
            self.assertEqual(self.check(), {"status": "denied"})
            store.assert_not_called()

    def test_unavailable_or_changed_head_never_means_zero(self):
        self.gate.floors["private"] = 1
        self.assertEqual(self.check(), {"status": "unverified"})
        self.gate.floors["private"] = 0
        with patch.object(health, "still_published", return_value=False):
            self.assertEqual(self.check(), {"status": "unverified"})
        # Missing selected storage must not be created; never disclose its name.
        self.journal.path = self.root / "not-created"
        self.assertEqual(self.check(), {"status": "unverified"})
        self.assertFalse(self.journal.path.exists())
        self.assertEqual(self.session.taint, "public")

    def test_invalid_arguments_and_revocation_before_delivery(self):
        for args in ({"candidate_age_days": -1}, {"candidate_age_days": True},
                     {"reference_day": "invalid"}, {"level": []}):
            self.assertEqual(self.check(**args), {"status": "invalid_request"})
        orig = health._scan
        def retire(*args):
            result = orig(*args)
            self.gate.revoke(self.session)
            return result
        with patch.object(health, "_scan", side_effect=retire):
            self.assertEqual(self.check(), {"status": "denied"})
        self.assertEqual(self.session.taint, "public")

    def test_verified_portable_ledger_duplicate_distinct_from_conflicting_values(self):
        t = time(2)
        args = ("unit", "sample", "2034-04-01", "accepted", t)
        for value, disputed in (("A", 0), ("B", 1)):
            path = self.root / ("legacy-" + value)
            authority.initialize(path)
            authority.commit(path, operation(1, t, sources=[source("r-first", 1, t)], scan_to=1,
                                              records=[record("one", *args, value="A"),
                                                       record("two", *args, value=value)]))
            self.gate = Broker({"private": path}, {"unit": "private"}, policy="r1", admitted=False)
            self.session = self.gate.issue(Profile("agent", "model", "local", ("unit",), process=True))
            out = self.check(reference_day="2034-04-03")["checks"]
            self.assertEqual(out["duplicate_current"]["count"], 1)
            self.assertEqual(out["disputed_current"]["count"], disputed)
            self.assertIsNone(out["pending_gaps"]["count"])
