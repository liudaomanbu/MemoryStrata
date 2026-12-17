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
from memorystrata.wire import Invalid
from tools.build_zipapp import build
from tools.evaluate_extraction import evaluate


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
