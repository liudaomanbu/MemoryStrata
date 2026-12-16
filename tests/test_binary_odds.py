"""Conformance tests for the isolated synthetic binary-odds comparison."""
from fractions import Fraction
import json
from itertools import combinations, product
import math
from pathlib import Path
import random
import subprocess
import sys
import unittest

from tools import replay_binary_odds as lab

HALF = Fraction(1, 2)
A = lab.Report("a", "same-chain", "good", "yes")
B = lab.Report("b", "other-chain", "good", "no")
C = lab.Report("c", "third-chain", "good", "yes")
TABLES = {"good": lab.Cells((7, 3, 0), (1, 9, 0))}


class BinaryOdds(unittest.TestCase):
    def setUp(self):
        self.demo = lab.fixture()
        self.cases = self.demo["cases"]

    def test_same_accuracy_and_truth_mix_do_not_determine_likelihood(self):
        x, y = (self.demo["calibration"][profile] for profile in ("narrow", "broad"))
        self.assertEqual(x["definite_accuracy"], y["definite_accuracy"])
        self.assertEqual(x["definite_accuracy"], "4/5")
        for column in ("if_true", "if_false"):
            self.assertEqual(sum(x[column].values()), sum(y[column].values()))
        self.assertEqual((x["false_positive_rate"], y["false_positive_rate"]), ("1/10", "3/10"))
        narrow = self.cases["equal_accuracy_narrow"]
        broad = self.cases["equal_accuracy_broad"]
        self.assertEqual((narrow["combined_likelihood_ratio"], broad["combined_likelihood_ratio"]), ("7", "3"))
        self.assertEqual((narrow["posterior_exact"], broad["posterior_exact"]), ("7/8", "3/4"))

    def test_explicit_denial_is_neither_silence_nor_complement_of_yes(self):
        denial = self.cases["explicit_denial"]
        silent = self.cases["silence"]
        term = denial["terms"][0]
        self.assertEqual((term["p_report_if_true"], term["p_report_if_false"]), ("1/10", "1/2"))
        self.assertEqual(denial["combined_likelihood_ratio"], "1/5")
        self.assertEqual(denial["posterior_exact"], "1/6")
        self.assertEqual(silent["posterior_exact"], "1/2")
        self.assertEqual(silent["status"], "unchanged")
        self.assertEqual(silent["unmentioned_ignored"], ["unmentioned-a"])
        self.assertEqual(silent["terms"], [])
        # The underlying table includes abstentions inside truth-class totals:
        # Pr(explicit no | H) is not (1 - Pr(yes | H)).
        t = lab.Cells((6, 1, 3), (2, 5, 3))
        true_yes, false_yes = t.likelihood("yes")
        self.assertNotEqual(Fraction(denial["combined_likelihood_ratio"]),
                            (1 - true_yes) / (1 - false_yes))

    def test_copies_fold_once_missing_or_conflicting_origin_does_not_score(self):
        copy = self.cases["same_origin_copy_once"]
        self.assertEqual(copy["posterior_exact"], self.cases["equal_accuracy_narrow"]["posterior_exact"])
        self.assertEqual(copy["terms"][0]["reports"], ["copy-a", "original-a"])
        self.assertEqual(len(copy["terms"]), 1)
        expected = {
            "conflicting_common_origin": "conflicting-common-origin",
            "unknown_relationship": "unknown-source-relationship",
            "two_labels_are_not_independence": "unproven-conditional-independence",
        }
        for scenario, reason in expected.items():
            with self.subTest(scenario=scenario):
                r = self.cases[scenario]
                self.assertEqual(r["reason"], reason)
                self.assertIsNone(r["posterior"])
                self.assertEqual(r["terms"], [])
        with self.assertRaisesRegex(ValueError, "report identity reused"):
            lab.estimate(HALF, [A, lab.Report("a", "same-chain", "good", "no")], TABLES)

    def test_independent_pair_can_update_and_certified_rebuttal_can_lower_odds(self):
        no = lab.estimate(HALF, [A, B], TABLES)
        self.assertEqual(no["unproven_independence"], [["other-chain", "same-chain"]])
        self.assertIsNone(no["combined_likelihood_ratio"])
        self.assertEqual(self.cases["certified_independent_pair"]["posterior_exact"], "21/22")
        self.assertEqual(self.cases["certified_independent_rebuttal"]["posterior_exact"], "7/12")

    def test_pairwise_independence_does_not_establish_joint_independence(self):
        # XOR and its negation have the same independent 2D marginals under
        # each truth condition. They disagree on the joint triple (1, 1, 1).
        data = [[(x, y, x ^ y ^ truth) for x, y in product(range(2), repeat=2)]
                for truth in (0, 1)]
        for rows in data:
            for i, j in combinations(range(3), 2):
                self.assertEqual({(r[i], r[j]) for r in rows}, set(product(range(2), repeat=2)))
        self.assertNotIn((1, 1, 1), data[0])
        self.assertIn((1, 1, 1), data[1])
        self.assertEqual(self.cases["pairwise_is_not_joint"]["reason"], "joint-independence-not-modeled")
        self.assertIsNone(self.cases["pairwise_is_not_joint"]["posterior_exact"])
        result = lab.estimate(HALF, [A, B, C], TABLES,
                              independent=[("same-chain", "other-chain"), ("other-chain", "third-chain"),
                                           ("same-chain", "third-chain")])
        self.assertIsNone(result["combined_likelihood_ratio"])

    def test_no_prior_missing_class_zero_cells_or_partial_calibration_withhold(self):
        for name, reason in (("no_prior", "no-justified-prior"),
                             ("missing_truth_class", "missing-or-zero-calibration-cell"),
                             ("zero_cell", "missing-or-zero-calibration-cell")):
            with self.subTest(case=name):
                result = self.cases[name]
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["status"], "unknown")
                self.assertIsNone(result["posterior"])
        for prior in (Fraction(0), Fraction(1), .5):
            with self.assertRaises(ValueError):
                lab.estimate(prior, [A], TABLES)
        missing = lab.Report("uncalibrated", "other-chain", "no-such-profile", "yes")
        result = lab.estimate(HALF, [A, missing], TABLES, independent=[("same-chain", "other-chain")])
        self.assertEqual(result["unsupported_groups"], ["other-chain"])
        self.assertIsNone(result["combined_likelihood_ratio"])
        self.assertIsNone(result["posterior_exact"])

    def test_log_and_exact_math_agree_and_reordering_does_not_change_result(self):
        copies = [A, lab.Report("a-copy", "same-chain", "good", "yes"), A, B]
        for prior in (Fraction(1, 1000), Fraction(2, 5), HALF, Fraction(999, 1000)):
            want_odds = prior / (1 - prior) * Fraction(7, 3)
            expected_prob = want_odds / (1 + want_odds)
            for seed in range(8):
                random.Random(seed).shuffle(copies)
                result = lab.estimate(prior, copies, TABLES, independent=[("other-chain", "same-chain")])
                self.assertEqual(len(result["terms"]), 2)
                self.assertEqual(Fraction(result["posterior_exact"]), expected_prob)
                self.assertAlmostEqual(result["posterior"], float(expected_prob), places=11)
                self.assertAlmostEqual(result["log_odds"], math.log(float(want_odds)), places=11)

    def test_cli_is_hermetic_deterministic_and_does_not_accept_aggregate_accuracy(self):
        path = Path(__file__).resolve().parents[1] / "tools" / "replay_binary_odds.py"

        def cli(*args, check=True):
            return subprocess.run([sys.executable, "-B", str(path), *args], check=check,
                                  capture_output=True, timeout=20)
        self.assertEqual(cli().stdout, cli().stdout)
        summary = json.loads(cli("--summary").stdout)
        self.assertEqual(summary["scope"], "synthetic-only")
        self.assertIsNone(summary["production_choice"])
        self.assertEqual(summary["cases"]["equal_accuracy_narrow"]["posterior_exact"], "7/8")
        self.assertNotEqual(cli("--accuracy", "0.8", check=False).returncode, 0)
        self.assertNotEqual(cli("--input", "not-a-fixture.json", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
