"""Negative controls for synthetic multiclass normalization and corrections."""
from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
import random
import subprocess
import sys
import unittest

from tools import replay_multiclass as lab


class MulticlassReplay(unittest.TestCase):
    def setUp(self):
        self.frame, self.prior, self.tables = lab.component_fixtures()
        self.cases = lab.fixture()["cases"]
        self.first = lab.Report("first", 10, "camera", "optics-v1", "amber")
        self.second = lab.Report("second", 15, "gate", "gate-v1", "blue")
        self.pair = [lab.Independence(self.frame, ("camera", "gate"))]

    def run_fusion(self, reports, **kwargs):
        return lab.infer(kwargs.pop("frame", self.frame), kwargs.pop("prior", self.prior),
                         reports, self.tables, known_at=kwargs.pop("known_at", 50), **kwargs)

    def test_fusion_uses_exact_simplex_with_nonzero_complement(self):
        one = self.cases["single_with_other"]
        two = self.cases["independent_pair"]
        self.assertEqual(one["posterior"], {"amber": "14/17", "blue": "2/17", "other": "1/17"})
        self.assertEqual(two["posterior"], {"amber": "7/16", "blue": "1/2", "other": "1/16"})
        for result in (one, two):
            self.assertEqual(sum(map(Fraction, result["posterior"].values())), 1)
            self.assertGreater(Fraction(result["posterior"]["other"]), 0)
            self.assertNotIn("fact", result)
            self.assertNotIn("accepted", result)
        self.assertEqual(one["normalizer"], "17/40")
        self.assertEqual(two["normalizer"], "2/25")

    def test_overlapping_or_incomplete_categories_never_renormalize(self):
        for key, reason in (("overlap", "overlapping-categories"), ("incomplete", "uncovered-categories")):
            with self.subTest(case=key):
                result = self.cases[key]
                self.assertEqual(result["reason"], reason)
                self.assertIsNone(result["posterior"])
                self.assertIsNone(result["normalizer"])
        # A label named 'other' is not an implicit complement.
        incomplete = lab.Frame(self.frame.universe, self.frame.buckets[:2] + (("other", ("c",)),))
        self.assertEqual(self.run_fusion([self.first], frame=incomplete)["reason"], "uncovered-categories")

    def test_missing_prior_or_calibration_does_not_drop_the_other_bucket(self):
        for key in ("missing_class_calibration", "zero_cell"):
            result = self.cases[key]
            self.assertEqual(result["reason"], "missing-or-inapplicable-calibration")
            self.assertIsNone(result["posterior"])
            self.assertEqual(result["terms"], [])
        for prior in (None, {"amber": Fraction(3, 4), "blue": Fraction(1, 4)},
                      {**self.prior, "other": Fraction(1, 2)}):
            result = self.run_fusion([self.first], prior=prior)
            self.assertEqual(result["reason"], "missing-or-incomplete-prior")
            self.assertIsNone(result["posterior"])
        both = self.run_fusion([self.first, replace(self.second, profile="partial")], independent=self.pair)
        self.assertIsNone(both["posterior"])
        self.assertEqual(both["terms"], [])

    def test_same_labels_different_atomic_members_or_missing_independence(self):
        alt = lab.Frame(self.frame.universe, (("amber", ("c",)), ("blue", ("b",)), ("other", ("a", "d"))))
        self.assertIsNone(lab.partition(alt)[0])
        bad_table = self.run_fusion([self.first], frame=alt)
        self.assertEqual(bad_table["reason"], "missing-or-inapplicable-calibration")
        mismatched = (
            [],
            [lab.Independence(alt, ("camera", "gate"))],
            [lab.Independence(self.frame, ("camera", "gate", "gate"))],
        )
        for certificates in mismatched:
            result = self.run_fusion([self.first, self.second], independent=certificates)
            self.assertEqual(result["reason"], "unproven-conditional-independence")
            self.assertIsNone(result["posterior"])
        rearranged = lab.Frame(tuple(reversed(self.frame.universe)), tuple(reversed(self.frame.buckets)))
        self.assertEqual(self.run_fusion([self.first, self.second], frame=rearranged, independent=self.pair)
                         ["posterior"], self.cases["independent_pair"]["posterior"])

    def test_correcting_a_report_preserves_historical_knowledge_and_late_copy_is_inert(self):
        former = self.cases["before_correction"]
        later = self.cases["at_correction"]
        late = self.cases["late_old_copy"]
        self.assertEqual(former["posterior"], {"amber": "14/17", "blue": "2/17", "other": "1/17"})
        self.assertEqual(former["active_reports"], ["initial"])
        self.assertEqual(former["copies_ignored"], ["copy"])
        self.assertEqual(former["corrections"], [])
        self.assertEqual(later["posterior"], {"amber": "1/3", "blue": "1/2", "other": "1/6"})
        self.assertEqual(later["active_reports"], ["correction"])
        self.assertEqual(later["corrections"], [{"previous": "initial", "replacement": "correction"}])
        self.assertEqual(late["posterior"], later["posterior"])
        self.assertEqual(late["terms"], later["terms"])
        self.assertEqual(late["copies_ignored"], ["copy", "late-copy"])

    def test_bad_lineage_stale_correction_and_unqualified_group_refuse(self):
        for name, r, expected in [
            ("unknown", lab.Report("unknown", 20, "camera", "optics-v1", "blue", corrects="not-seen"),
             "unknown-or-incompatible-lineage"),
            ("same time", lab.Report("time", 10, "camera", "optics-v1", "blue", corrects="first"),
             "unknown-or-incompatible-lineage"),
            ("wrong group", lab.Report("wrong", 20, "gate", "optics-v1", "blue", corrects="first"),
             "unknown-or-incompatible-lineage"),
            ("changed copy", lab.Report("wrong-copy", 20, "camera", "optics-v1", "blue", copy_of="first"),
             "copy-does-not-match-original"),
            ("two unqualified reports", lab.Report("extra", 20, "camera", "optics-v1", "amber"),
             "unresolved-common-origin"),
            ("unproven origin", lab.Report("ambiguous", 20, None, "optics-v1", "blue"),
             "unknown-source-relationship"),
        ]:
            with self.subTest(case=name):
                result = self.run_fusion([self.first, r])
                self.assertIsNone(result["posterior"])
                self.assertEqual(result["reason"], expected)
        self.assertEqual(self.cases["conflicting_correction"]["reason"], "correction-does-not-target-active-report")
        self.assertIsNone(self.cases["conflicting_correction"]["posterior"])

    def test_replay_order_stability_and_a_future_bad_correction_is_not_yet_visible(self):
        copy = lab.Report("duplicate", 20, "camera", "optics-v1", "amber", copy_of="first")
        correction = lab.Report("replacement", 25, "camera", "optics-v1", "blue", corrects="first")
        future_bad = lab.Report("future-unknown", 60, "camera", "optics-v1", "amber", corrects="absent")
        rows = [self.first, self.first, self.second, copy, correction, future_bad]
        expected = self.run_fusion(rows, independent=self.pair)
        self.assertIsNotNone(expected["posterior"])
        for seed in range(8):
            random.Random(seed).shuffle(rows)
            self.assertEqual(self.run_fusion(rows, independent=self.pair), expected)
        late = self.run_fusion(rows, known_at=60, independent=self.pair)
        self.assertIsNone(late["posterior"])
        self.assertEqual(late["reason"], "unknown-or-incompatible-lineage")

    def test_silence_and_three_groups_withhold_contributions_without_a_joint_model(self):
        self.assertEqual(self.cases["silence"]["status"], "unchanged")
        quiet = lab.Report("quiet", 20, "camera", "optics-v1", lab.SILENT, corrects="first")
        after = self.run_fusion([self.first, quiet])
        self.assertEqual(after["posterior"], {key: str(p) for key, p in self.prior.items()})
        self.assertEqual(after["terms"], [])
        self.assertEqual(after["active_reports"], ["quiet"])
        third = lab.Report("third", 18, "third", "gate-v1", "blue")
        pairs = self.pair + [lab.Independence(self.frame, ("camera", "third")),
                             lab.Independence(self.frame, ("gate", "third"))]
        result = self.run_fusion([self.first, self.second, third], independent=pairs)
        self.assertEqual(result["reason"], "joint-independence-not-modeled")
        self.assertIsNone(result["posterior"])

    def test_cli_is_synthetic_deterministic_and_has_no_file_input(self):
        path = Path(__file__).resolve().parents[1] / "tools" / "replay_multiclass.py"

        def cli(*args, check=True):
            return subprocess.run([sys.executable, "-B", str(path), *args], check=check,
                                  capture_output=True, timeout=20)
        summary = json.loads(cli("--summary").stdout)
        self.assertEqual(summary["scope"], "synthetic-only")
        self.assertIsNone(summary["production_choice"])
        self.assertEqual(summary["frame"]["other"], ["c", "d"])
        self.assertEqual(cli().stdout, cli().stdout)
        self.assertNotEqual(cli("--input", "not-a-fixture.json", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
