"""Compatibility of the standalone worksheet checker with the stock audit tools."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config
from tools.build_zipapp import build
from tools.check_blind_worksheet import Refused, check

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "check_blind_worksheet.py"


def slot(anchor="example", when="unknown", **fields):
    return {"anchor": anchor, "when": when, "kind": "state", "direction": "for",
            "values": ["example"], "qualifiers": [], **fields}


def fixture():
    return {"format": "blind-extraction-v1", "snapshot": "a" * 40,
            "cases": [{"receipt": "synthetic-" + str(i), "sha256": str(i) * 64, "expect": None}
                      for i in (1, 2, 3)]}


class WorksheetStructure(unittest.TestCase):
    def setUp(self):
        self.template = fixture()
        self.completed = deepcopy(self.template)

    def fault(self, code, *, table="completed", row=None, index=None):
        with self.assertRaises(Refused) as caught:
            check(self.template, self.completed)
        error = {"status": "refused", "error": code, "table": table}
        error.update({k:v for k,v in (("row", row), ("slot", index)) if v is not None})
        self.assertEqual(caught.exception.report, error)

    def test_blank_partial_and_completed_are_distinct(self):
        empty = check(self.template, self.completed)
        self.assertEqual(empty, {"status": "incomplete", "counts": {
            "rows": 3, "unjudged": 3, "positive": 0, "negative": 0, "slots": 0}})
        self.completed["cases"][0]["expect"] = []
        self.completed["cases"][1]["expect"] = [slot(), slot("another")]
        self.completed["cases"].reverse()
        self.assertEqual(check(self.template, self.completed), {"status": "incomplete", "counts": {
            "rows": 3, "unjudged": 1, "positive": 1, "negative": 1, "slots": 2}})
        self.completed["cases"][0]["expect"] = []
        self.assertEqual(check(self.template, self.completed), {"status": "structure_ok", "counts": {
            "rows": 3, "unjudged": 0, "positive": 1, "negative": 2, "slots": 2}})

    def test_bad_envelopes(self):
        for changes, err in [
            ({"format": "other"}, "invalid_format"),
            ({"snapshot": "secret"}, "invalid_snapshot"),
            ({"snapshot": "b" * 40}, "snapshot_mismatch"),
            ({"cases": []}, "invalid_row_count"),
            ({"selection": []}, "table_fields"),
            ({"processor_answers": []}, "table_fields"),
        ]:
            with self.subTest(err=err):
                self.completed = {**self.template, **changes}
                self.fault(err)
        self.completed = fixture()
        self.template["cases"] = []
        self.fault("invalid_row_count", table="template")

    def test_template_must_be_blank_and_one_to_one(self):
        self.template["cases"][0]["expect"] = []
        self.fault("template_not_blank", table="template", row=1)
        self.template = fixture()
        self.template["cases"][1]["sha256"] = self.template["cases"][0]["sha256"]
        self.fault("duplicate_row", table="template", row=2)
        self.template = fixture()
        self.template["cases"][1]["receipt"] = self.template["cases"][0]["receipt"]
        self.fault("duplicate_row", table="template", row=2)

    def test_missing_repeated_added_and_swapped_rows(self):
        self.completed["cases"].pop(1)
        self.fault("missing_row", table="template", row=2)
        for change, err in [
            (self.template["cases"][0], "duplicate_row"),
            ({"receipt": "extra", "sha256": "f" * 64, "expect": None}, "unexpected_row"),
            ({**self.template["cases"][1], "sha256": "f" * 64}, "digest_mismatch"),
            ({**self.template["cases"][1], "channel": "random"}, "row_fields"),
            ({**self.template["cases"][1], "processor_answers": []}, "row_fields"),
            ({**self.template["cases"][1], "receipt": "秘密"}, "invalid_receipt"),
        ]:
            with self.subTest(err=err):
                self.completed = fixture()
                self.completed["cases"][1] = change
                self.fault(err, row=2)
        self.completed = fixture()
        self.completed["cases"].append({"receipt": "extra", "sha256": "f" * 64, "expect": None})
        self.fault("unexpected_row", row=4)

    def test_slot_schema_and_boundaries(self):
        for variants, err, index in [
            ({"expect": False}, "invalid_slots", None),
            ({"expect": [slot()] * 33}, "invalid_slots", None),
            ({"expect": [slot(), slot()]}, "duplicate_slot", 2),
            ({"expect": [slot(answer="extra")]}, "slot_fields", 1),
            ({"expect": [slot(anchor=[])]}, "invalid_anchor", 1),
            ({"expect": [slot(when="2020-02-30")]}, "invalid_effective_time", 1),
            ({"expect": [slot(when="2020-02-29T01:02:03.123Z")]}, "invalid_effective_time", 1),
            ({"expect": [slot(kind="date")]}, "invalid_kind", 1),
            ({"expect": [slot(direction="neutral")]}, "invalid_direction", 1),
            ({"expect": [slot(until="2030-01-01")]}, "invalid_until", 1),
            ({"expect": [slot(when="2020-02-29", until="2020-02-29")]}, "invalid_until", 1),
            ({"expect": [slot(when="2020-02-29", until="2020-03-01T00:00:00Z")]}, "invalid_until", 1),
            ({"expect": [slot(when="2020-02-29", until="2020-03-01", kind="event")]},
             "invalid_until", 1),
            ({"expect": [slot(values=["secret", "secret"])]}, "invalid_values", 1),
            ({"expect": [slot(values=[None])]}, "invalid_values", 1),
            ({"expect": [slot(kind="stop", values=["secret"])]}, "invalid_values", 1),
            ({"expect": [slot(values=["secret"], qualifiers=["not in value"])]}, "invalid_qualifiers", 1),
            ({"expect": [slot(values=["夜班仅限"], qualifiers=["夜班", "夜班"])]}, "invalid_qualifiers", 1),
        ]:
            with self.subTest(err=err):
                self.completed["cases"][0].update(variants)
                self.fault(err, row=1, index=index)
        self.completed["cases"][0]["expect"] = [slot(kind="stop", values=[None], until=None)]
        self.assertEqual(check(self.template, self.completed)["counts"]["positive"], 1)


class WorksheetCLI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.template = self.root / "private-template-path.json"
        self.completed = self.root / "private-completed-path.json"
        self.template.write_text(json.dumps(fixture()), encoding="utf-8")
        self.completed.write_text(json.dumps(fixture()), encoding="utf-8")

    @staticmethod
    def command(*args, cwd):
        return subprocess.run([sys.executable, "-I", *map(str, args)], cwd=cwd,
                              capture_output=True, timeout=60)

    def test_diagnostics_are_fixed_and_inputs_unchanged(self):
        data = self.completed.read_text(encoding="utf-8")
        variants = [
            (data.replace('"expect": null', '"expect": null, "expect": []', 1),
             "duplicate_json_key"),
            (data.replace('"expect": null', '"expect": null, "Expect": []', 1),
             "duplicate_json_key"),
            (data.replace('"expect": null', '"expect": NaN', 1), "invalid_json"),
            (data[:-3] + "!", "invalid_json"),
            (data.replace('"expect": null', '"private-label": "\\ud800", "expect": null', 1),
             "invalid_json"),
            (data.replace('"expect": null', '"private-label": []', 1), "row_fields"),
            (" [" + " " * (4 * 1024 * 1024), "input_too_large"),
        ]
        for changed, error in variants:
            with self.subTest(error=error):
                self.completed.write_text(changed, encoding="utf-8")
                before = [p.read_bytes() for p in (self.template, self.completed)]
                result = self.command(TOOL, "--template", self.template,
                                      "--completed", self.completed, cwd=self.root)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, b"")
                report = json.loads(result.stderr)
                self.assertEqual(report["error"], error)
                self.assertTrue(all(v not in result.stderr for v in (
                    b"private-label", b"private-completed-path", b"synthetic-1", b"Traceback")))
                self.assertEqual(before, [p.read_bytes() for p in (self.template, self.completed)])
        result = self.command(TOOL, "--unknown", self.completed, cwd=self.root)
        self.assertEqual(json.loads(result.stderr), {"status": "refused", "error": "invalid_arguments"})

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_real_planner_and_evaluator_with_detached_synthetic_worksheet(self):
        planning = self.root / "planning"
        planning.mkdir()
        app = planning / "memorystrata.pyz"
        build(app)
        home = planning / "workspace"
        workspace = Workspace.create(home, default_config("unit"))
        examples = [
            ("夜班仅限西门，雨后暂停。", [
                slot("access", "2020-02-29", until="2020-03-03",
                     values=["夜班仅限西门", "仅夜班从西门"], qualifiers=["夜班"]),
                slot("weather", direction="against", kind="pattern", values=["雨后暂停"]),
            ]),
            ("At 2020-02-29T08:30:05Z, open only after inspection.", [
                slot("inspection", "2020-02-29T08:30:05Z", kind="event",
                     values=["open only after inspection"], qualifiers=["after inspection"]),
            ]),
            ("Fictional greeting contains no durable decision.", []),
            ("Synthetic example still awaiting a reviewer.", None),
        ]
        by_receipt, population = {}, []
        writer = Client(workspace, "unit")
        try:
            for i, (original, labels) in enumerate(examples, 1):
                receipt = writer.call({"action": "capture", "id": "example-" + str(i),
                                       "text": original})["receipt"]
                by_receipt[receipt] = labels
                population.append({"event": "sample-" + str(i), "receipt": receipt,
                                   "sha256": sha256(original.encode()).hexdigest(),
                                   "processor": "fixture", "evidence_type": "note"})
        finally:
            writer.close()
        stamp = workspace.broker._snapshot()[1]
        manifest = {"format": "selection-v1", "population": population, "history": [],
                    "known_processors": ["fixture"], "known_types": ["note"],
                    "policy": {"random_budget": len(examples), "targeted_budget": 0,
                               "min_judged": 1, "increase_pp": 1}}
        spec = planning / "spec.json"
        spec.write_text(json.dumps(manifest), encoding="utf-8")
        out = planning / "samples"
        args = ("--program", app, "--home", home, "--scope", "unit")
        plan = self.command(ROOT / "tools" / "plan_extraction_audit.py", *args,
                            "--manifest", spec, "--out", out, cwd=planning)
        self.assertEqual(plan.returncode, 0, plan.stderr)
        blank = out / "labels.json"
        labeled = json.loads(blank.read_text(encoding="utf-8"))
        for row in labeled["cases"]:
            row["expect"] = by_receipt[row["receipt"]]
        labeled["cases"].reverse()

        blind = self.root / "review-only"
        blind.mkdir()
        checker = blind / TOOL.name
        shutil.copyfile(TOOL, checker)
        template, completed = blind / "template.json", blind / "completed.json"
        shutil.copyfile(blank, template)
        completed.write_text(json.dumps(labeled, ensure_ascii=False), encoding="utf-8")
        before = [p.read_bytes() for p in (template, completed)]

        detached = self.root / "offline-planner"
        planning.rename(detached)
        try:
            self.assertFalse(home.exists())
            self.assertFalse((out / "selection.json").exists())
            self.assertEqual({p.name for p in blind.iterdir()},
                             {checker.name, template.name, completed.name})
            for table, expected in [
                (template, {"rows": 4, "unjudged": 4, "negative": 0, "positive": 0, "slots": 0}),
                (completed, {"rows": 4, "unjudged": 1, "negative": 1, "positive": 2, "slots": 3}),
            ]:
                result = self.command(checker, "--template", template, "--completed", table, cwd=blind)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"status": "incomplete", "counts": expected})
            self.assertEqual(before, [p.read_bytes() for p in (template, completed)])
        finally:
            detached.rename(planning)

        report = self.command(ROOT / "tools" / "evaluate_extraction.py", *args,
                              "--labels", completed, "--selection", out / "selection.json", cwd=planning)
        self.assertEqual(report.returncode, 0, report.stderr)
        group = json.loads(report.stdout)["groups"]["random"]
        self.assertEqual({k: group[k] for k in ("not_judged", "positive_receipts", "negative_receipts",
                                               "expected_slots", "verified_receipts")},
                         {"not_judged": 1, "positive_receipts": 2, "negative_receipts": 1,
                          "expected_slots": 3, "verified_receipts": 4})
        self.assertEqual(stamp, workspace.broker._snapshot()[1])


if __name__ == "__main__":
    unittest.main()
