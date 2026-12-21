from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import which
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.console import Console
from memorystrata.worker import LocalModel
from memorystrata.operator import operate
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from tools.build_zipapp import build
from tools.evaluate_extraction import evaluate
from tools.plan_extraction_audit import inventory
from tools.seal_model_audit_run import freeze


DAY = "2030-06-01"
REF = {"anchor":"hall", "when":DAY, "kind":"state", "direction":"for",
       "values":["仅周二可借东厅，检修期间除外"], "qualifiers":["仅周二","检修期间除外"]}


@unittest.skipUnless(which("git"),"requires Git")
class ExtractionAudit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"vault",default_config("sample"))
        self.c = Client(self.w,"sample")
        self.plan = {"format":"extraction-audit-v1","cases":[]}

    def one(self, uid, source, expected, *proposals, settled=True, channel="random"):
        rid = self.c.call({"action":"capture","id":uid,"text":source})["receipt"]
        if settled:
            claims = [{"id":f"{uid}-{i}","when":DAY,"anchor":"hall","grade":"reported",
                       "value":value,"fragment":fragment} for i,(value,fragment) in enumerate(proposals)]
            self.assertEqual(self.c.call({"action":"assess","level":"private","id":"a-"+uid,
                                   "receipt":rid,"outcome":"ok","claims":claims})["status"],"ok")
        row = {"receipt":rid,"sha256":sha256(source.encode()).hexdigest(),"expect":expected,"channel":channel}
        self.plan["cases"].append(row)
        return row

    def test_installed_operator_report_no_mutation_or_text(self):
        source=REF["values"][0]
        self.one("a","场地甲："+source,[REF],("可借东厅","可借东厅"))
        self.one("b","场地乙："+source,[REF],(source,source),("可借东厅","可借东厅"))
        self.one("c","场地丙："+source,[REF],settled=False)
        self.one("d","暂未作决定",[])
        self.one("e","尚在讨论",[],("批准","讨论"),channel="targeted")
        self.one("f","未能判断",None,settled=False,channel="correction")
        self.plan["cases"].append({"receipt":"not-in-ledger","sha256":"0"*64,
                                    "channel":"random","expect":[REF]})
        labels=self.root/"reference.json"
        labels.write_text(json.dumps(self.plan,ensure_ascii=False),encoding="utf-8")
        from zipfile import ZipFile
        z=self.root/"trial.zip"
        build(z,bundle=True)
        with ZipFile(z) as archive:
            archive.extractall(self.root/"installed")
        at=self.root/"installed"/"MemoryStrata"
        cmd=[sys.executable,"-I",str(at/"tools"/"evaluate_extraction.py"),"--program",str(at/"memorystrata.pyz"),
             "--home",str(self.w.root),"--scope","sample","--labels",str(labels)]
        before=self.w.broker._snapshot()[1]
        result=run(cmd,cwd=self.root,capture_output=True,timeout=60)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.w.broker._snapshot()[1],before)
        self.assertNotIn(source.encode(),result.stdout)
        self.assertNotIn(self.plan["cases"][0]["receipt"].encode(),result.stdout)
        groups=json.loads(result.stdout)["groups"]
        got=groups["random"]
        self.assertEqual([got[k] for k in ("sampled","expected_slots","matching_slots","missing_slots",
                         "complete_slots","wrong_value","missing_qualifier","extra_claims",
                         "received_but_pending","not_received","settled_empty_negatives")],
                         [5,4,2,2,1,1,1,1,1,1,1])
        self.assertEqual(groups["targeted"]["negative_with_proposals"],1)
        self.assertEqual(groups["correction"]["not_judged"],1)
        self.assertEqual(groups["correction"]["negative_receipts"],0)
        bad=deepcopy(self.plan)
        bad["cases"][0]["sha256"]="1"*64
        labels.write_text(json.dumps(bad),encoding="utf-8")
        reject=run(cmd,cwd=self.root,capture_output=True,timeout=60)
        self.assertNotEqual(reject.returncode,0)
        self.assertFalse(reject.stdout)
        self.assertNotIn(self.plan["cases"][0]["receipt"].encode(),reject.stderr)

    def test_model_score_needs_frozen_worker_proof_and_excludes_later_manual_extraction(self):
        quote = REF["values"][0]
        raw = self.one("known-model-miss", quote, [REF], settled=False)
        self.one("verified-model-output", "第二份明示规则：" + quote, [REF], settled=False)
        self.one("not-observed-by-model", "另一份便笺只问会议什么时候开始，尚无决定", [], settled=False)
        operate(self.w, "sample", {"action":"owner-intake-capture", "anchor":"other-field",
                "id":"manual-input", "source":"A separate fictional note.", "value":"A draft.",
                "rationale":"Kept the fictional scope."})
        staff = iter(("9", "synthetic-model", "1234", "YES", ""))
        Console(self.w, "sample", ask=lambda _: next(staff), say=lambda _: None).loop()
        w = Workspace(self.w.root)
        def fixed_reply(_, item):
            if item["current"].startswith("第二份明示规则："):
                return {"outcome": "ok", "claims": [{"anchor": "hall", "when": DAY, "grade": "reported",
                        "value": quote, "fragment": quote}]}
            return {"outcome": "degraded", "claims": []}
        with patch.object(LocalModel, "__call__", fixed_reply):
            proof, outcomes = freeze(w, "sample", profile="digest", port=1234, limit=2, timeout=5)
        self.assertEqual(outcomes, {"degraded": 1, "ok": 1})
        self.assertEqual(len(proof["assessments"]), 2)
        with self.assertRaisesRegex(Invalid, "requires frozen labels"):
            evaluate(w, "sample", self.plan, model_run=proof)
        pinned = {**self.plan, "snapshot": proof["snapshot"]}
        first = evaluate(w, "sample", pinned, model_run=proof)
        self.assertEqual(first["assessment_scope"], "frozen_local_model")
        counts = first["groups"]["random"]
        self.assertEqual([counts[k] for k in ("sampled","expected_slots","proposed_claims",
                                              "complete_slots","missing_slots","unattributed_receipts")],
                         [3,2,1,1,1,1])
        self.assertEqual(first, evaluate(Workspace(w.root), "sample", pinned, model_run=proof))
        # A real but owner-only input differs from an eligible unobserved input:
        # it invalidates the mixed plan instead of being counted as unattributed.
        manual = w.broker.stores["private"].read().raw["manual-input"]
        mixed = deepcopy(pinned)
        mixed["cases"].append({"receipt":"manual-input", "channel":"random", "expect":None,
                               "sha256":sha256(manual["text"].encode()).hexdigest()})
        with self.assertRaisesRegex(Invalid, "ordinary extraction samples required"):
            evaluate(Workspace(w.root), "sample", mixed, model_run=proof)
        duplicate = {**proof, "assessments": proof["assessments"] * 2}
        with self.assertRaisesRegex(Invalid, "repeated model assessment"):
            evaluate(w, "sample", pinned, model_run=duplicate)
        altered = deepcopy(proof)
        altered["assessments"][0]["sha256"] = "0"*64
        with self.assertRaisesRegex(Invalid, "binding changed"):
            evaluate(w, "sample", pinned, model_run=altered)
        answers = iter(("hall", "", "1", DAY, "YES"))
        console = Console(w, "sample", ask=lambda _: next(answers), say=lambda _: None)
        console.review_passages(console.original(raw["receipt"]), console.version())
        unfrozen = evaluate(w, "sample", self.plan)
        self.assertEqual(unfrozen["assessment_scope"], "workflow_not_model")
        self.assertEqual(unfrozen["groups"]["random"]["complete_slots"], 2)
        with self.assertRaisesRegex(Invalid, "population changed"):
            evaluate(w, "sample", pinned, model_run=proof)
        unsafe_new_snapshot = {**pinned, "snapshot": w.broker._snapshot()[1]["private"]}
        with self.assertRaisesRegex(Invalid, "pre-review snapshot"):
            evaluate(w, "sample", unsafe_new_snapshot, model_run=proof)

    def test_model_proof_refuses_concurrent_owner_write_instead_of_attributing_it(self):
        self.one("defined", REF["values"][0], [REF], settled=False)
        staff = iter(("9", "synthetic-model", "1234", "YES", ""))
        Console(self.w, "sample", ask=lambda _: next(staff), say=lambda _: None).loop()
        w = Workspace(self.w.root)
        def interleaved(_, item):
            with_other = Client(w,"sample")
            try:
                reply = with_other.call({"action":"capture","id":"outside-worker","text":"unrelated synthetic original"})
                self.assertEqual(reply["status"], "received")
            finally:
                with_other.close()
            return {"outcome":"ok","claims":[]}
        with patch.object(LocalModel, "__call__", interleaved), self.assertRaisesRegex(Invalid, "concurrent"):
            freeze(w, "sample", profile="digest", port=1234, limit=1, timeout=5)



    def test_exact_seconds_remain_distinct_and_positive_empty_settlement_is_visible(self):
        first, second = (f"{DAY}T{clock}Z" for clock in ("08:00:00", "19:00:00"))
        one = f"Effective {first} until {second}: west."
        two = f"Effective {second}: east."
        plain = "Only the east hall may be used after testing."
        common = {"anchor": "hall", "kind": "state", "direction": "for", "qualifiers": []}
        early = dict(common, when=first, until=second, values=["west"])
        late = dict(common, when=second, values=["east"])
        row = self.one("timed", one+" "+two, [early, late], settled=False)
        self.one("silent", plain, [dict(common, when=DAY, values=[plain])])
        self.one("waiting", plain+" Terms were confirmed.", [dict(common, when=DAY, values=[plain])],
                 settled=False)
        claims = [{"id": "from-morning", "anchor": "hall", "when": first, "until": second,
                   "grade": "reported", "fragment": one, "value": "west"},
                  {"id": "missed-instant", "anchor": "hall", "when": DAY,
                   "grade": "reported", "fragment": two, "value": "east"}]
        self.assertEqual(self.c.call({"action": "assess", "level": "private", "id": "timed-assess",
                         "receipt": row["receipt"], "outcome": "ok", "claims": claims})["status"], "ok")
        stats = evaluate(self.w, "sample", self.plan)["groups"]["random"]
        self.assertEqual([stats[x] for x in ("complete_slots", "missing_slots", "extra_claims",
                         "settled_empty_positives", "received_but_pending")], [1, 3, 1, 1, 1])
        for inappropriate in (dict(early, until=DAY), dict(late, when=f"{DAY}T19:00:01Z")):
            copy = deepcopy(self.plan)
            copy["cases"][0]["expect"] = [inappropriate]
            with self.assertRaises(Invalid):
                evaluate(self.w, "sample", copy)

    def test_fails_closed_for_invalid_labels_or_scope(self):
        source=REF["values"][0]
        self.one("a",source,[REF],(source,source))
        for change in ("repeat","repeat_bytes","bad_phrase","bad_value","ambiguous","scope","bad_dates"):
            p=deepcopy(self.plan)
            ref=p["cases"][0]["expect"][0]
            if change=="repeat": p["cases"]*=2
            if change=="repeat_bytes": p["cases"].append({**p["cases"][0],"receipt":"different"})
            if change=="bad_phrase": ref.update(qualifiers=["不在原文"],values=["不在原文"])
            if change=="bad_value": ref["values"]=[None]
            if change=="ambiguous": p["cases"][0]["expect"]*=2
            if change=="bad_dates": ref["until"]="2000-01-01"
            with self.subTest(change=change), self.assertRaises(Invalid):
                evaluate(self.w,"elsewhere" if change=="scope" else "sample",p)
        paused=self.w.change(paused=True)
        with self.assertRaises(Invalid): evaluate(paused,"sample",self.plan)

    def test_separate_rows_from_the_same_known_origin_are_not_independent(self):
        rows=[]
        for uid,src in (("raw-a","notice"),("raw-b","copy of notice")):
            rows.append({"id":uid,"scope":"sample","op":"capture","at":"2030-06-01T00:00:00Z",
                         "data":{"origin":"fixture","edition":"v1","text":src,"targets":[],"trace":"same"}})
            self.plan["cases"].append({"receipt":uid,"sha256":sha256(src.encode()).hexdigest(),
                                       "channel":"random","expect":[]})
        self.w.owner("private",rows,expected=0)
        with self.assertRaises(Invalid): evaluate(self.w,"sample",self.plan)

    def scoped(self, uid, src, ref, *, fields, staged=()):
        raw = {"origin":"fixture", "edition":"v1", "text":src, "targets":list(fields)}
        operate(self.w, "sample", {"action":"submit", "expected":self.w.broker.stores["private"].read().version,
                     "events":[{"id":uid,"op":"capture","data":raw}]})
        self.plan["cases"].append({"receipt":uid,"sha256":sha256(src.encode()).hexdigest(),
                                  "channel":"random","expect":ref})
        for index, claims in enumerate(staged):
            operate(self.w, "sample", {"action":"submit", "expected":self.w.broker.stores["private"].read().version,
                       "events":[{"id":f"partial-{uid}-{index}", "op":"assess",
                                  "data":{"receipt":uid,"outcome":"partial","claims":list(claims)}}]})

    def approve(self, uid, anchor, cid):
        draft = operate(self.w, "sample", {"action":"partial-review","receipt":uid,"anchor":anchor})
        return operate(self.w, "sample", {"action":"partial-decide","receipt":uid,"anchor":anchor,
                    "choose":cid,"ticket":draft["ticket"],"when":DAY,"reason":"independent synthetic verification"})

    @staticmethod
    def truth(value, anchor="hall", clauses=()):
        return {"anchor":anchor,"when":DAY,"kind":"state","direction":"for",
                "values":[value],"qualifiers":list(clauses)}

    @staticmethod
    def option(token, value, anchor="hall", when=DAY):
        return {"id":token,"anchor":anchor,"when":when,"grade":"reported","value":value,"fragment":value}

    def test_definitive_partial_false_negative_mixed_extra_and_true_omission(self):
        good="Use the east door, except during evacuation."
        not_a_decision="The west door is only a possible option."
        mixed_yes="The main entrance stays unlocked."
        mixed_missing="The side gate must close at arrival."
        mixed_no="Changing the delivery route is only an option."
        no_output="The elevator is confirmed out of service."
        confirmed="Wear visors in the proving area."
        unknown="Use the stairwell from 2030-06-01."
        make=self.option
        self.scoped("positive", good, [self.truth(good,clauses=["except during evacuation"])],
                    fields=("hall","other"), staged=((make("good",good),),))
        self.scoped("negative", not_a_decision, [], fields=("hall","other"),
                    staged=((make("false",not_a_decision),),))
        self.scoped("mixed", "\n".join((mixed_yes,mixed_missing,mixed_no)),
                    [self.truth(mixed_yes),self.truth(mixed_missing,"other")],
                    fields=("hall","other","spare"),
                    staged=((make("mixed-good",mixed_yes),make("mixed-bad",mixed_no,"spare")),))
        self.one("never",no_output,[self.truth(no_output)],settled=False)
        self.one("formal",confirmed,[self.truth(confirmed)],(confirmed,confirmed))
        self.scoped("unknown", unknown, [self.truth(unknown)],fields=("hall","spare"),
                    staged=((make("unknown-model-date",unknown,when="unknown"),),))
        metrics=("proposed_claims","formal_proposed_claims","partial_proposed_claims","complete_slots",
                 "missing_slots","extra_claims","negative_with_proposals","received_positives_without_proposals",
                 "received_but_pending")
        scores=lambda: evaluate(self.w,"sample",self.plan)["groups"]["random"]
        counts=scores()
        self.assertEqual([counts[key] for key in metrics],[6,1,5,3,3,3,1,1,5])
        self.approve("unknown","hall","unknown-model-date")
        # The exact date supplied by an operator must not retrospectively repair old model output.
        self.w=Workspace(self.w.root)
        counts=scores()
        self.assertEqual([counts[key] for key in metrics],[6,1,5,3,3,3,1,1,5])

    def test_partial_attribution_survives_approval_settlement_and_replay(self):
        left,right="Use the left entrance.","Secure the reader."
        self.scoped("mixed-origin",left+"\n"+right,[self.truth(left),self.truth(right,"reader")],
                    fields=("hall","reader"),
                    staged=((self.option("left",left),),(self.option("right",right,"reader"),)))
        reduce=lambda: evaluate(self.w,"sample",self.plan)["groups"]["random"]
        self.assertEqual(reduce()["received_but_pending"],1)
        self.assertEqual(reduce()["complete_slots"],2)
        self.approve("mixed-origin","hall","left")
        self.assertEqual(reduce()["partial_proposed_claims"],2)
        self.assertEqual(reduce()["received_but_pending"],1)
        self.approve("mixed-origin","reader","right")
        self.w=Workspace(self.w.root)
        stats=reduce()
        self.assertEqual([stats[k] for k in ("received_but_pending","settled","partial_proposed_claims",
                                             "formal_proposed_claims","proposed_claims","complete_slots")],
                         [0,1,2,0,2,2])
        # The copies cannot replace the source when choosing or manually assembling a blind plan.
        rows=inventory(self.w,"sample")["population"]
        self.assertEqual([row["receipt"] for row in rows],["mixed-origin"])
        book=self.w.broker.stores["private"].read()
        copies=[rid for rid,raw in book.raw.items() if raw["origin"]=="owner-partial-review"]
        self.assertEqual(len(copies),2)
        projection=deepcopy(self.plan)
        projection["cases"][0]["receipt"]=copies[0]
        with self.assertRaisesRegex(Invalid,"original extraction receipt"):
            evaluate(self.w,"sample",projection)
