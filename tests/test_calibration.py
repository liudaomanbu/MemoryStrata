from copy import deepcopy
import unittest

from memorystrata.calibration import Calibration, partial
from memorystrata.wire import Invalid


def fixture(labels=("A", "B"), *, threshold=0.7):
    cfg = {"labels": list(labels), "threshold": threshold, "basis": "synthetic experiment",
           "groups": {g: {"axis": g, "version": "v1", "conditions": "close", "grade": "direct"}
                      for g in ("source", "reader")}}
    rows = []

    def add(**data):
        rows.append({"event": "audit-" + str(len(rows)), "basis": "synthetic oracle",
                     "role": "train", "channel": "random", **data})

    for x in labels:
        add(role="prior", actual=x)
        for y in labels:
            for _ in range(9 if x == y else 1):
                add(source="source", actual=x, reported=y)
            for _ in range(8 if x == y else 2):
                add(reader="reader", reported=x, read=y)
    return cfg, rows


def observation(event="event", value="A", **changes):
    return {"event": event, "value": value, "independent": True,
            "grade": "direct", "source": "source", "reader": "reader", **changes}


class CalibrationTests(unittest.TestCase):
    def test_marginalize_not_multiply(self):
        cfg, rows = fixture()
        c = Calibration(cfg, rows)
        result = c.infer([observation()])
        self.assertAlmostEqual(result["probabilities"]["A"], .9*.8 + .1*.2)
        self.assertEqual(result["qualified"], ["A"])
        self.assertEqual(c.infer([observation(direction="against")])["qualified"], [])
        self.assertEqual(c.infer([observation(direction="silent")])["probabilities"]["A"], .5)
        self.assertEqual(c.infer([observation(grade="low")])["reason"], "incomparable_group")
        self.assertIsNone(c.infer([observation(event="audit-0")])["probabilities"])
        self.assertFalse(Calibration({**cfg, "threshold": None}, rows).infer([observation()])["qualified"])

    def test_provenance_and_weight(self):
        c = Calibration(*fixture())
        x = observation(trace="x")
        copy = observation("copy", trace="x")
        self.assertEqual(c.infer([x, copy]), c.infer([x]))
        repeated = [observation(str(i), independent=False) for i in range(30)]
        self.assertAlmostEqual(c.infer(repeated)["probabilities"]["A"], .74)
        self.assertEqual(c.infer([x, {**copy, "value": "B"}])["reason"], "dependent_reports_disagree")
        self.assertEqual(c.infer([x, {**x, "trace": "y"}])["reason"], "ambiguous_lineage")
        n = 1000
        many = [observation(str(i), "B" if i >= n else "A") for i in range(2*n)]
        self.assertEqual(c.infer(many)["probabilities"], {"A": .5, "B": .5})
        self.assertEqual(c.infer(many[:n])["qualified"], ["A"])

    def test_closed_multiclass(self):
        cfg, rows = fixture(("A", "B", "other"))
        result = Calibration(cfg, rows).infer([observation()])
        self.assertEqual(result["formula"], "categorical")
        self.assertAlmostEqual(sum(result["probabilities"].values()), 1)
        self.assertAlmostEqual(result["probabilities"]["A"], (9*8+2+2)/(11*12))
        self.assertEqual(Calibration(cfg, rows).infer([observation(direction="against")])["reason"],
                         "uncalibrated_denial")
        with self.assertRaises(Invalid):
            Calibration({**cfg, "labels": ["A", "A"]}, rows)

    def test_unknowns_and_roles(self):
        cfg, rows = fixture()
        self.assertIsNone(Calibration(cfg, rows[1:]).infer([observation()])["probabilities"])
        no_reader = [r for r in rows if "reader" not in r]
        self.assertIsNone(Calibration(cfg, no_reader).infer([observation()])["probabilities"])
        with self.assertRaises(Invalid):
            Calibration(cfg, rows + [{**rows[-1], "role": "test"}])
        extra = [{**rows[-1], "channel": channel, "event": channel}
                 for channel in ("targeted", "correction")]
        extra += [{**rows[-1], "event": "unknown", "read": None},
                  {**rows[-1], "event": "held", "role": "test", "source": "source", "actual": "B"}]
        c = Calibration(cfg, rows+rows+extra)
        self.assertEqual(c.rates, Calibration(cfg, rows).rates)
        metrics = c.report()["test"]["random"]
        self.assertEqual((metrics["n"], metrics["unknown"], metrics["wrong_promotions"]), (1, 0, 0))
        self.assertAlmostEqual(metrics["brier"], .26**2*2)

    def test_hierarchical_exchangeability(self):
        cfg, rows = fixture()
        cfg["groups"]["source"]["family"] = "known"
        cfg["groups"]["peer"] = deepcopy(cfg["groups"]["source"])
        cfg["families"] = {"known": {"basis": "same checks", "hyper": [[8, 2, 1], [2, 8, 1]]}}
        extra = [{**r, "source": "peer", "event": "peer-" + r["event"]}
                 for r in rows if "source" in r]
        self.assertGreater(Calibration(cfg, rows+extra).rates["source", "A"],
                           Calibration(cfg, rows).rates["source", "A"])
        self.assertIsNone(Calibration(cfg, rows).rates["peer", "A"])
        self.assertEqual(partial({"a": (1, 0)}, [[2, 1, 1]])["a"], .75)
        for dimension in ("version", "grade", "conditions", "axis"):
            test = deepcopy(cfg)
            test["groups"]["peer"][dimension] = "reader"
            with self.assertRaises(Invalid):
                Calibration(test, rows)

    def test_joint_is_an_alternative_not_an_extra_factor(self):
        cfg, rows = fixture()
        cfg["mode"] = "joint"
        cfg["groups"]["source"]["axis"] = "joint"
        limited = [r for r in rows if "reader" not in r]
        for r in limited:
            if "reported" in r:
                r["read"] = r.pop("reported")
        self.assertAlmostEqual(Calibration(cfg, limited).infer([observation()])["probabilities"]["A"], .9)
        with self.assertRaises(Invalid):
            Calibration(cfg, rows)
