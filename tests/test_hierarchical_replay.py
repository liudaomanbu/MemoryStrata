"""Executable controls for a finite hierarchical Beta-binomial fixture."""
from collections import Counter, defaultdict
from dataclasses import replace
from fractions import Fraction
import json
from math import factorial, prod
from pathlib import Path
import random
import subprocess
import sys
import unittest

from tools import replay_hierarchical as lab


class HierarchicalPooling(unittest.TestCase):
    def setUp(self):
        self.groups, self.rows = lab.fixture()
        self.report = lab.evaluate(self.groups, self.rows)

    def test_hierarchical_math_matches_independent_posterior_predictive_ratio(self):
        groups, events = lab.validate(self.groups, self.rows)
        counts = defaultdict(Counter)
        for a in events:
            if a.phase == "train":
                counts[a.group][a.correct] += 1
        models = lab.estimates(groups, counts)
        part = models["sparse"]
        peer_counts = [(counts[key][True], counts[key][False]) for key in part["peer_training"]]
        self.assertEqual(part["local_training"], {"correct": 1, "incorrect": 0, "unknown": 1})
        self.assertEqual(part["no_pool"], Fraction(2, 3))

        def integer_beta(a, b):
            return Fraction(factorial(a - 1) * factorial(b - 1), factorial(a + b - 1))

        def marginal(rows):
            return sum(Fraction(1, len(lab.GRID)) * prod(
                (integer_beta(a + s, b + f) / integer_beta(a, b) for s, f in rows),
                start=Fraction(1),
            ) for a, b in lab.GRID)

        expected = marginal([(2, 0)] + peer_counts) / marginal([(1, 0)] + peer_counts)
        self.assertEqual(part["partial_pool"], expected)
        self.assertEqual(sum(Fraction(row["mass"]) for row in part["hyperposterior"]), 1)

    def test_small_group_shares_statistical_strength_not_observations(self):
        m = self.report["models"]
        self.assertGreater(m["sparse"]["partial_pool"], m["sparse"]["no_pool"])
        self.assertLess(m["rough-b"]["partial_pool"], m["rough-b"]["no_pool"])
        self.assertEqual(m["sparse"]["local_training"]["correct"], 1)
        self.assertEqual(m["sparse"]["local_training"]["unknown"], 1)
        self.assertEqual(set(m["sparse"]["peer_training"]), {"dense-a", "dense-b"})
        self.assertNotEqual(m["dense-a"]["partial_pool"], m["dense-b"]["partial_pool"])
        self.assertIsNone(m["peer-only"]["no_pool"])
        self.assertIsNotNone(m["peer-only"]["partial_pool"])
        self.assertEqual(m["peer-only"]["partial_basis"], "compatible-peers-only")
        self.assertEqual(m["peer-only"]["local_training"]["correct"], 0)

    def test_different_scope_conditions_version_or_unattested_groups_do_not_share(self):
        ref = self.report["models"]
        changed = {"foreign-scope", "rough-a", "rough-b", "missing-attestation"}
        self.assertEqual(ref["foreign-scope"]["peer_training"], {})
        self.assertEqual(ref["missing-attestation"]["no_pool"], ref["missing-attestation"]["partial_pool"])
        self.assertEqual(ref["new-version"]["partial_basis"], "unknown")
        self.assertIsNone(ref["new-version"]["partial_pool"])
        altered = [
            replace(a, correct=not a.correct) if a.phase == "train" and a.group in changed
            and a.correct is not None else a for a in self.rows
        ]
        now = lab.evaluate(self.groups, altered)["models"]
        self.assertEqual(now["sparse"], ref["sparse"])
        self.assertNotEqual(now["rough-b"]["partial_pool"], ref["rough-b"]["partial_pool"])
        # A newly verified v2 event establishes local data, not an invitation
        # to import v1 measurements as v2 evidence or even borrow a prior.
        v2_event = lab.Audit("new-v2", "new-v2", 50, "train", "new-version", False)
        v2 = lab.evaluate(self.groups, altered + [v2_event])["models"]["new-version"]
        self.assertEqual(v2["peer_training"], {})
        self.assertEqual(v2["no_pool"], v2["partial_pool"])
        self.assertEqual(v2["local_training"], {"correct": 0, "incorrect": 1, "unknown": 0})

    def test_same_metadata_without_exchangeability_or_different_source_stays_separate(self):
        g = next(g for g in self.groups if g.id == "sparse")
        altered = [replace(g, source="human-notes") if x.id == g.id else x for x in self.groups]
        separate = lab.evaluate(altered, self.rows)["models"]["sparse"]
        self.assertEqual(separate["partial_pool"], separate["no_pool"])
        self.assertEqual(separate["peer_training"], {})
        detached = [replace(g, exchangeable=None) if x.id == g.id else x for x in self.groups]
        r = lab.evaluate(detached, self.rows)["models"]["sparse"]
        self.assertEqual(r["partial_basis"], "no-compatible-peers")

    def test_holdout_is_frozen_and_only_common_support_is_compared(self):
        changed = [replace(a, correct=not a.correct) if a.phase == "holdout" and a.correct is not None else a
                   for a in self.rows]
        report = lab.evaluate(self.groups, changed)
        for g in self.report["models"]:
            both = (self.report["models"][g], report["models"][g])
            for field in ("no_pool", "partial_pool", "local_training", "hyperposterior", "peer_training"):
                self.assertEqual(both[0][field], both[1][field])
        self.assertNotEqual(report["common_support"], self.report["common_support"])
        common = self.report["common_support"]
        self.assertEqual(common["no_pool"]["scored"], 19)
        self.assertEqual(common["partial_pool"]["scored"], 19)
        self.assertEqual(self.report["holdout"]["no_pool"]["scored"], 19)
        self.assertEqual(self.report["holdout"]["partial_pool"]["scored"], 21)
        self.assertEqual(self.report["holdout"]["partial_pool"]["unknown_outcome"], 1)

    def test_reject_duplicate_event_leakage_and_bad_timing_or_claim(self):
        first = self.rows[0]
        with self.assertRaisesRegex(ValueError, "crosses training"):
            lab.evaluate(self.groups, self.rows + [replace(first, delivery="late", phase="holdout", known=999)])
        with self.assertRaisesRegex(ValueError, "conflicting audit"):
            lab.evaluate(self.groups, self.rows + [replace(first, delivery="different", correct=False)])
        with self.assertRaisesRegex(ValueError, "delivery ID reused"):
            lab.evaluate(self.groups, self.rows + [replace(first, event="other")])
        with self.assertRaisesRegex(ValueError, "after the frozen"):
            lab.evaluate(self.groups, [replace(x, known=9) if x.event == "holdout-dense-a-00" else x for x in self.rows])
        with self.assertRaisesRegex(ValueError, "invalid synthetic audit"):
            lab.evaluate(self.groups, self.rows + [replace(first, event="bad", delivery="bad", correct=1)])

    def test_event_order_and_duplicate_receipt_do_not_change_the_experiment(self):
        rows = list(self.rows)
        self.assertEqual(len(rows) - self.report["distinct_events"], 1)
        for seed in range(8):
            random.Random(seed).shuffle(rows)
            self.assertEqual(lab.evaluate(self.groups, rows), self.report)

    def test_cli_is_local_and_leaves_production_model_undecided(self):
        script = Path(__file__).resolve().parents[1] / "tools" / "replay_hierarchical.py"

        def cli(*args, check=True):
            return subprocess.run([sys.executable, "-B", str(script), *args], check=check,
                                  capture_output=True, timeout=20)

        self.assertEqual(cli().stdout, cli().stdout)
        summary = json.loads(cli("--summary").stdout)
        self.assertEqual(summary["scope"], "synthetic-only")
        self.assertIsNone(summary["production_choice"])
        self.assertAlmostEqual(summary["models"]["sparse"]["partial_pool"], 0.793633785, places=9)
        self.assertIsNone(summary["models"]["new-version"]["partial_pool"])
        self.assertNotEqual(cli("--input", "not-a-fixture.json", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
