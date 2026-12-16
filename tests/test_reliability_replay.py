"""Fixture invariants for the separate source/extraction calibration experiment."""
from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
import random
import subprocess
import sys
import unittest

from tools import replay_reliability as lab


def audits(report):
    return {a["event"]: a for a in report["audits"]}


def trace(report, stage, phase, strength=2):
    model = next(c for c in report["candidates"] if c["experimental_strength"] == strength)
    return {p["event"]: p for p in model[stage][phase]["predictions"]}


class SyntheticReliability(unittest.TestCase):
    def setUp(self):
        self.rows = lab.fixture()
        self.report = lab.replay(self.rows)

    def test_wrong_source_and_wrong_extraction_are_distinct(self):
        got = audits(self.report)
        for event, expected in {
            "faithful-source-error": (False, True),
            "extraction-error": (True, False),
            "source-truth-unknown": (None, False),
            "held-new-source-group": (False, None),
            "held-unchecked": (None, None),
            "seed-silent": (None, True),
        }.items():
            with self.subTest(event=event):
                self.assertEqual((got[event]["source_correct"], got[event]["extraction_correct"]), expected)
        self.assertEqual(self.report["seed_random"]["source"][0]["correct"], 2)
        self.assertEqual(self.report["seed_random"]["extraction"][0]["correct"], 3)

    def test_silence_is_not_denial_and_tiers_do_not_supply_probabilities(self):
        matrix = next(m for m in self.report["source_confusion_random"] if m["phase"] == "seed")
        self.assertEqual(matrix["truth_then_report"], {
            "yes": {"yes": 1, "no": 0, "unmentioned": 1},
            "no": {"yes": 1, "no": 1, "unmentioned": 0},
        })
        retagged = lab.replay([replace(a, directness="indirect", span="multiple") for a in self.rows])
        self.assertNotEqual(retagged["evidence_strata"], self.report["evidence_strata"])
        self.assertEqual(retagged["candidates"], self.report["candidates"])
        self.assertEqual(retagged["source_confusion_random"], self.report["source_confusion_random"])

    def test_beta_arithmetic_prequential_order_and_same_slot_no_leak(self):
        events = lab.deduplicate(self.rows)
        source = lab.predicted_outcomes(events, "source", 2)["tune"]
        ai = lab.predicted_outcomes(events, "extraction", 2)["tune"]
        self.assertEqual((source[0]["estimate"], source[0]["observed"]), (Fraction(2, 3), True))
        self.assertEqual(source[1]["estimate"], Fraction(7, 9))
        self.assertEqual((ai[0]["estimate"], ai[0]["observed"]), (Fraction(3, 4), False))
        self.assertEqual(ai[1]["estimate"], Fraction(1, 2))
        tied = [p for p in ai if p["known"] == 22]
        self.assertEqual(len(tied), 2)
        self.assertEqual(tied[0]["estimate"], tied[1]["estimate"])
        self.assertEqual(tied[0]["prior_updates"], 2)

    def test_holdout_labels_never_feed_current_or_later_predictions(self):
        changed = [replace(a, truth="yes", readout="no") if a.event == "held-a" else a for a in self.rows]
        result = lab.replay(changed)
        for stage in lab.STAGES:
            for strength in lab.STRENGTHS:
                original = trace(self.report, stage, "holdout", strength)
                altered = trace(result, stage, "holdout", strength)
                self.assertNotEqual(original["held-a"]["observed"], altered["held-a"]["observed"])
                self.assertEqual({k: v["estimate"] for k, v in original.items()},
                                 {k: v["estimate"] for k, v in altered.items()})
                self.assertEqual({k: v["prior_updates"] for k, v in original.items()},
                                 {k: v["prior_updates"] for k, v in altered.items()})
                self.assertEqual(trace(self.report, stage, "tune", strength),
                                 trace(result, stage, "tune", strength))

    def test_audit_streams_and_unverified_layer_omit_updates_independently(self):
        random_only = lab.replay([a for a in self.rows if a.sampling == "random"])
        self.assertEqual(random_only["candidates"], self.report["candidates"])
        self.assertEqual(self.report["audit_counts"]["tune"]["targeted"]["source"]["incorrect"], 1)
        self.assertEqual(self.report["audit_counts"]["holdout"]["correction"]["extraction"]["incorrect"], 1)
        removed = lab.replay([a for a in self.rows if a.event != "source-truth-unknown"])
        before = trace(self.report, "source", "holdout")["held-a"]
        after = trace(removed, "source", "holdout")["held-a"]
        self.assertEqual(before, after)
        self.assertNotEqual(trace(self.report, "extraction", "holdout")["held-a"]["estimate"],
                            trace(removed, "extraction", "holdout")["held-a"]["estimate"])

    def test_new_versions_and_thin_seeds_are_unknown_not_imputed(self):
        a = trace(self.report, "extraction", "holdout")
        self.assertIsNone(a["held-new-model"]["estimate"])
        self.assertIsNone(a["held-new-parser"]["estimate"])
        self.assertEqual(a["held-new-model"]["prior_updates"], 0)
        src = trace(self.report, "source", "holdout")
        self.assertIsNotNone(src["held-new-model"]["estimate"])
        self.assertIsNone(src["held-new-source-group"]["estimate"])
        # One-sided seed isn't silently interpreted as perfect reliability;
        # toy strengths only take effect with a two-sided earlier seed.
        thin = [a for a in self.rows if a.phase != "seed" or a.event == "seed-match"]
        for c in lab.replay(thin)["candidates"]:
            for stage in lab.STAGES:
                summary = c[stage]["holdout"]["summary"]
                self.assertEqual(summary["scored"], 0)
                self.assertEqual(summary["events"], summary["unknown_estimate"])
                self.assertIsNone(summary["brier"])

    def test_repeat_invariance_and_reject_leaky_or_conflicting_inputs(self):
        reordered = list(self.rows)
        for seed in range(8):
            random.Random(seed).shuffle(reordered)
            self.assertEqual(lab.replay(reordered), self.report)
        self.assertEqual(self.report["duplicate_deliveries"], 1)
        existing = self.rows[0]
        with self.assertRaisesRegex(ValueError, "crosses a split"):
            lab.replay(self.rows + [replace(existing, delivery="copied-later", phase="holdout", known=39)])
        with self.assertRaisesRegex(ValueError, "conflicting audits"):
            lab.replay(self.rows + [replace(existing, delivery="different-copy", truth="no")])
        with self.assertRaisesRegex(ValueError, "delivery identity reused"):
            lab.replay(self.rows + [replace(existing, event="shadow")])
        with self.assertRaisesRegex(ValueError, "disjoint and chronological"):
            lab.replay([replace(a, known=13) if a.event == "early-reading-error" else a for a in self.rows])

    def test_frozen_fixture_golden_summary_and_no_external_ingress(self):
        path = Path(__file__).resolve().parents[1] / "tools" / "replay_reliability.py"

        def cli(*args, check=True):
            return subprocess.run([sys.executable, "-B", str(path), *args], check=check,
                                  capture_output=True, timeout=20)

        output = json.loads(cli("--summary").stdout)
        self.assertIsNone(output["production_choice"])
        self.assertEqual(output["scope"], "synthetic-only")
        self.assertEqual((output["received_deliveries"], output["events"]), (20, 19))
        self.assertEqual(output["candidates"][0]["source"]["holdout"], {
            "brier": 0.225308642, "events": 8, "scored": 4, "unknown_estimate": 1, "unknown_outcome": 3,
        })
        self.assertEqual(output["candidates"][1]["extraction"]["holdout"], {
            "brier": 0.194444444, "events": 8, "scored": 4, "unknown_estimate": 2, "unknown_outcome": 2,
        })
        self.assertEqual(cli().stdout, cli().stdout)
        self.assertNotEqual(cli("--input", "disallowed.json", check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
