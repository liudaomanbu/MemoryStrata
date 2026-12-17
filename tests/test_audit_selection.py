from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from tools.build_zipapp import build
from tools.evaluate_extraction import bind_selection, evaluate
from tools.plan_extraction_audit import select


class Selection(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.w=Workspace.create(self.root/"memory",default_config("unit"))
        self.c=Client(self.w,"unit")
        self.addCleanup(self.c.close)
        self.spec={"format":"selection-v1","population":[],"history":[],
                   "known_processors":["known"],"known_types":["note"],
                   "policy":{"random_budget":3,"targeted_budget":5,"min_judged":2,"increase_pp":50,
                             "strata":[{"processor":"known","evidence_type":"note","random":1,"targeted":3},
                                       {"processor":"new","evidence_type":"note","random":1,"targeted":1},
                                       {"processor":"known","evidence_type":"newtype","random":1,"targeted":1}]}}
        for i in range(8):
            content=f"Private synthetic sample {i}"
            receipt=self.c.call({"action":"capture","id":f"r{i}","text":content})["receipt"]
            self.spec["population"].append({"event":f"case{i}","sha256":sha256(content.encode()).hexdigest(),
                "receipt":receipt,"processor":"new" if i in (4,5) else "known","evidence_type":"newtype" if i in (6,7) else "note"})
        for i,(window,channel,value) in enumerate([("baseline","random",True),("baseline","random",True),
                  ("recent","random",False),("recent","random",True),("recent","random",None),
                  ("recent","targeted",True),("recent","correction",True)]):
            token=f"old{i}"
            self.spec["history"].append({"event":token,"sha256":sha256(token.encode()).hexdigest(),
                "processor":"known","evidence_type":"note","window":window,"channel":channel,"correct":value})

    def plan(self,spec=None):
        return select(self.w,"unit",self.spec if spec is None else spec,rng=random.Random(0))

    def test_random_first_then_disjoint_targeting_and_frozen_population(self):
        receipt,labels=self.plan()
        self.assertEqual((receipt["random_draws"],receipt["targeted_draws"]),(3,5))
        self.assertEqual(len(set(x["receipt"] for x in labels["cases"])),8)
        for row in receipt["selected"]:
            expected=(["uniform_within_group"] if row["channel"]=="random" else
                      (["new_processor"] if row["processor"]=="new" else ["new_evidence_type"] if row["evidence_type"]=="newtype" else ["random_error_increase"]))
            self.assertEqual(row["reasons"],expected)
        self.assertTrue(all(x["expect"] is None and set(x)=={"receipt","sha256","expect"} for x in labels["cases"]))
        self.assertEqual(labels["cases"],sorted(labels["cases"],key=lambda row:row["receipt"]))
        corrupted=deepcopy(labels);corrupted["cases"][0]["sha256"]="0"*64
        with self.assertRaises(Invalid):bind_selection(corrupted,receipt)
        short=deepcopy(labels);short["cases"].pop()
        with self.assertRaises(Invalid):bind_selection(short,receipt)
        labels=bind_selection(labels,receipt)
        self.assertEqual(evaluate(self.w,"unit",labels)["groups"]["targeted"]["not_judged"],5)
        weak=deepcopy(self.spec)
        weak["policy"]["min_judged"]=3
        r,_=self.plan(weak)
        self.assertTrue(all("random_error_increase" not in x["reasons"] for x in r["selected"]))
        biased=deepcopy(self.spec)
        for row in biased["history"]:
            row["correct"] = True if row["channel"]=="random" else False
        r,_=self.plan(biased)
        self.assertFalse(any("random_error_increase" in x["reasons"] for x in r["selected"]))
        self.c.call({"action":"capture","id":"change","text":"after freezing"})
        with self.assertRaises(Invalid):evaluate(self.w,"unit",labels)
        with self.assertRaises(Invalid):self.plan()  # population now incomplete

    def test_no_leakage_reuse_or_duplicate_evidence(self):
        for variant in ("repeat_event","wrong_bytes","reused_event","reused_bytes","uncovered","bad_policy","missing_strata","excess_budget"):
            s=deepcopy(self.spec)
            if variant=="repeat_event":s["population"][0]["event"]=s["population"][1]["event"]
            if variant=="wrong_bytes":s["population"][0]["sha256"]="0"*64
            if variant=="reused_event":s["history"][0]["event"]=s["population"][0]["event"]
            if variant=="reused_bytes":s["history"][0]["sha256"]=s["population"][0]["sha256"]
            if variant=="uncovered":s["population"].pop()
            if variant=="missing_strata":s["policy"].pop("strata")
            if variant=="excess_budget":s["policy"]["random_budget"]=4
            if variant=="bad_policy":s["policy"]["increase_pp"]=0
            with self.subTest(variant=variant), self.assertRaises(Invalid):self.plan(s)

    def test_installed_cli_and_unchanged_source(self):
        z=self.root/"trial.zip";build(z,bundle=True)
        with ZipFile(z) as f:f.extractall(self.root/"installed")
        kit=self.root/"installed"/"MemoryStrata"
        plan=self.root/"manifest.json";plan.write_text(json.dumps(self.spec),encoding="utf-8")
        out=self.root/"new"
        def call(name,*rest):
            return sp.run([sys.executable,"-I",str(kit/"tools"/name),"--program",str(kit/"memorystrata.pyz"),
                           "--home",str(self.w.root),"--scope","unit",*map(str,rest)],capture_output=True,timeout=60)
        stamp=self.w.broker._snapshot()[1]
        inv=self.root/"inventory"
        self.assertEqual(call("plan_extraction_audit.py","--inventory","--out",inv).returncode,0)
        blank=json.loads((inv/"manifest.json").read_text(encoding="utf-8"))
        self.assertEqual({r["receipt"] for r in blank["population"]},{r["receipt"] for r in self.spec["population"]})
        self.assertTrue(all(r["event"] is None and r["processor"] is None for r in blank["population"]))
        self.assertTrue(all(v is None for v in blank["policy"].values()))
        self.spec["snapshot"]=blank["snapshot"];plan.write_text(json.dumps(self.spec),encoding="utf-8")
        r=call("plan_extraction_audit.py","--manifest",plan,"--out",out)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),{"population":8,"random_draws":3,"targeted_draws":5})
        for path in out.iterdir():self.assertNotIn("Private synthetic sample",path.read_text(encoding="utf-8"))
        self.assertNotEqual(call("evaluate_extraction.py","--labels",out/"labels.json").returncode,0)
        audit=call("evaluate_extraction.py","--labels",out/"labels.json","--selection",out/"selection.json")
        self.assertEqual(audit.returncode,0,audit.stderr)
        self.assertEqual(json.loads(audit.stdout)["groups"]["random"]["not_judged"],3)
        self.assertNotEqual(call("plan_extraction_audit.py","--manifest",plan,"--out",out).returncode,0)
        self.assertNotEqual(call("plan_extraction_audit.py","--manifest",plan,"--out",self.w.root/"output").returncode,0)
        self.assertEqual(stamp,self.w.broker._snapshot()[1])
