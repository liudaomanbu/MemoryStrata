"""Exercise the report with hand-written counts and an actual synthetic scorer run."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config
from tools.evaluate_extraction import COUNTS as PRODUCER_COUNTS
from tools.report_extraction_counts import COUNTS, MAX_BYTES

ROOT = Path(__file__).resolve().parents[1]


def counts(**data):
    return dict.fromkeys(PRODUCER_COUNTS, 0) | data


def aggregate(groups, scope="workflow_not_model"):
    return {"format": "extraction-audit-v1", "assessment_scope": scope, "groups": groups}


def command(data, *args):
    return run([sys.executable, "-I", str(ROOT / "tools" / "report_extraction_counts.py"), *args],
               input=data, capture_output=True, timeout=30)


def result(groups, scope="workflow_not_model"):
    return command(json.dumps(aggregate(groups, scope)).encode("utf-8"))


class CountReport(unittest.TestCase):
    def test_legacy_workflow_draw_all_unjudged_and_zero_denominator(self):
        self.assertEqual(COUNTS, set(PRODUCER_COUNTS))
        data = counts(sampled=2, verified_receipts=1, not_received=1, not_judged=2,
                      received_but_pending=1)
        r = result({"correction": data})
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8"))
        text = r.stdout.decode("utf-8")
        self.assertIn("不是模型成绩", text)
        self.assertIn("未收到 1、已收待核 1、未判定 2", text)
        self.assertIn("正例 0、负例 0", text)
        self.assertIn("完整槽位：0 / 0（分母为 0，不可计算）", text)
        self.assertNotIn("## 随机组", text)

    def test_workflow_overlapping_errors_never_subtracted_twice(self):
        data = counts(sampled=1, verified_receipts=1, settled=1, positive_receipts=1,
                      expected_slots=2, matching_slots=2, complete_slots=1)
        data.update(proposed_claims=2, formal_proposed_claims=1, partial_proposed_claims=1,
                    wrong_value=1, missing_qualifier=1)
        r = result({"random": data})
        self.assertEqual(r.returncode, 0)
        text = r.stdout.decode("utf-8")
        self.assertIn("错值 1、缺条件 1；完整槽位：1 / 2", text)
        self.assertIn("正式 1、分项暂存 1", text)
        self.assertIn("可落在同一槽位", text)

    def test_frozen_scope_mixed_groups_and_overlapping_unattributed(self):
        good = counts(sampled=5, verified_receipts=2, settled=2, unattributed_receipts=3,
                      not_judged=3, positive_receipts=1, expected_slots=1, matching_slots=1,
                      complete_slots=1, proposed_claims=1, formal_proposed_claims=1)
        groups = {
            "correction": counts(sampled=1, verified_receipts=1, settled=1, negative_receipts=1,
                                 settled_empty_negatives=1),
            "targeted": counts(sampled=1, verified_receipts=1, not_judged=1, received_but_pending=1),
            "random": good,
        }
        r = result(groups, "frozen_local_model")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8"))
        text = r.stdout.decode("utf-8")
        self.assertLess(text.index("## 随机组"), text.index("## 定向组"))
        self.assertLess(text.index("## 定向组"), text.index("## 纠错组"))
        self.assertIn("未判定 3、未归因 3", text)
        self.assertIn("完整槽位：1 / 1", text)
        self.assertIn("已结清无提议负例 1", text)
        self.assertIn("不从评分分母再扣", text)

    def test_contradictions_and_shapes_refused_without_output(self):
        good = counts(sampled=2, verified_receipts=2, settled=2, positive_receipts=1, negative_receipts=1,
                      settled_empty_negatives=1, expected_slots=1, matching_slots=1, complete_slots=1,
                      proposed_claims=1, formal_proposed_claims=1)
        bad = [
            aggregate({}), aggregate({"unknown-original-marker": good}),
            aggregate({"random": good}, "unknown-original-marker"),
            *(aggregate({"random": good | edit}) for edit in (
                {"sampled": True}, {"not_received": -1}, {"settled": 1}, {"not_judged": 1},
                {"expected_slots": 2}, {"wrong_value": 1}, {"formal_proposed_claims": 0},
                {"negative_with_proposals": 1}, {"settled_empty_positives": 1},
                {"unknown-original-marker": 0}, {"sampled": "unknown-original-marker"},
                {"unattributed_receipts": 1, "sampled": 3}, {"matching_slots": 0},
            )),
            aggregate({"random": counts(sampled=1, not_received=1, negative_receipts=1)}, "frozen_local_model"),
            aggregate({"random": good, "targeted": good | {"wrong_value": 100}}),
        ]
        missing = deepcopy(aggregate({"random": good}))
        missing["groups"]["random"].pop("extra_claims")
        bad.append(missing)
        payloads = [b"", b" ", b"null", b"[]", b"\xff", b" " * (MAX_BYTES + 1),
                    b'{"format":"unknown-original-marker","format":"duplicate"}',
                    json.dumps(aggregate({"random": good})).replace('"sampled": 2', '"sampled": 2, "sampled": 2').encode(),
                    *[json.dumps(x).encode() for x in bad]]
        for payload in payloads:
            with self.subTest(payload=payload[:100]):
                r = command(payload)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, b"")
                self.assertNotIn(b"unknown-original-marker", r.stderr)
        r = command(b"", "unknown-original-marker")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, b"")
        self.assertNotIn(b"unknown-original-marker", r.stderr)


@unittest.skipUnless(which("git"), "requires Git")
class RealScorerPipeline(unittest.TestCase):
    def test_existing_cli_aggregate_to_new_cli(self):
        with TemporaryDirectory() as home:
            folder = Path(home)
            w = Workspace.create(folder / "trial", default_config("sample"))
            text = "合成资料标记：只限周二使用东厅。"
            day = "2030-06-01"
            client = Client(w, "sample")
            try:
                rid = client.call({"action": "capture", "id": "fixture", "text": text})["receipt"]
                proposal = {"id": "short", "when": day, "anchor": "hall", "grade": "reported",
                            "value": "东厅", "fragment": "东厅"}
                response = client.call({"action": "assess", "level": "private", "id": "assessment",
                                        "receipt": rid, "outcome": "ok", "claims": [proposal]})
                self.assertEqual(response["status"], "ok")
            finally:
                client.close()
            slot = {"anchor": "hall", "when": day, "kind": "state", "direction": "for",
                    "values": ["只限周二使用东厅"], "qualifiers": ["只限周二"]}
            plan = {"format": "extraction-audit-v1", "cases": [
                {"receipt": rid, "sha256": sha256(text.encode()).hexdigest(),
                 "channel": "random", "expect": [slot]},
                {"receipt": "not-present", "sha256": "0" * 64, "channel": "random", "expect": [slot]},
            ]}
            labels = folder / "fixture.json"
            labels.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            stamp = w.broker._snapshot()[1]
            scored = run([sys.executable, "-I", str(ROOT / "tools" / "evaluate_extraction.py"),
                          "--home", str(w.root), "--scope", "sample", "--labels", str(labels)],
                         cwd=folder, capture_output=True, timeout=45)
            self.assertEqual(scored.returncode, 0, scored.stderr)
            self.assertEqual(json.loads(scored.stdout)["groups"]["random"]["complete_slots"], 0)
            reported = command(scored.stdout)
            self.assertEqual(reported.returncode, 0, reported.stderr)
            parsed = reported.stdout.decode("utf-8")
            self.assertIn("正例 2、负例 0", parsed)
            self.assertIn("未收到 1", parsed)
            self.assertIn("应提 2、匹配 1、漏提 1、错值 1、缺条件 1；完整槽位：0 / 2", parsed)
            self.assertNotIn(text, parsed)
            self.assertNotIn(rid, parsed)
            self.assertEqual(Workspace(w.root).broker._snapshot()[1], stamp)
