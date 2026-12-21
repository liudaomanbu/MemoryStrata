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


class ReservedAuditPopulation(unittest.TestCase):
    """The owner-only path and ordinary extraction have disjoint populations."""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root / "trial", default_config("unit"))
        self.c = Client(self.w, "unit")
        self.addCleanup(self.c.close)

    def op(self, action, **args):
        from memorystrata.operator import operate
        return operate(self.w, "unit", {"action": action, **args})

    def reserve(self, rid):
        self.op("owner-intake-capture", id=rid, anchor=rid,
                source="Fictional original for " + rid, value="Draft for " + rid,
                rationale="Restated the fictional note.")

    def review(self, rid, choice):
        card = self.op("owner-intake-view", receipt=rid)
        self.op("owner-intake-review", receipt=rid, choice=choice, ticket=card["ticket"],
                reason="Compared this synthetic draft with the note again.")

    def test_population_at_each_review_stage(self):
        from tools.plan_extraction_audit import inventory
        uid = self.c.call({"action":"capture", "id":"original", "text":"Ordinary trial."})["receipt"]
        self.assertEqual(self.c.call({"action":"assess", "level":"private", "id":"ordinary-assessment",
                                     "receipt":uid, "outcome":"ok", "claims":[]})["status"], "ok")
        self.reserve("first")
        self.reserve("second")

        def check():
            # Reopen from the persisted ledger rather than reusing a cached Book.
            w = Workspace(self.w.root)
            spec = inventory(w, "unit")
            self.assertEqual([r["receipt"] for r in spec["population"]], [uid])
            spec["population"][0].update(event="case", processor="ordinary", evidence_type="note")
            spec["policy"].update(random_budget=1, targeted_budget=0, min_judged=1, increase_pp=1)
            selection, sheet = select(w, "unit", spec)
            self.assertEqual(selection["population"], 1)
            self.assertEqual([r["receipt"] for r in sheet["cases"]], [uid])
            sheet["cases"][0]["expect"] = []
            self.assertEqual(evaluate(w, "unit", bind_selection(sheet, selection))["groups"]["random"]
                             ["settled_empty_negatives"], 1)
            return spec

        check()
        self.review("second", "dismiss")
        check()
        self.review("first", "nominate")
        check()
        book = self.w.broker.stores["private"].read()
        proposal = next(c["id"] for c in book.claims.values() if c["receipt"] == "first")
        ticket = self.op("review", anchor="first", when="unknown")["ticket"]
        dated = self.op("date-candidate", anchor="first", when="2040-05-03", claim=proposal,
                        ticket=ticket, reason="Checked the fictional effective date.")
        check()
        ticket = self.op("review", anchor="first", when="2040-05-03")["ticket"]
        self.op("decide", anchor="first", when="2040-05-03", choose=dated["claim"],
                ticket=ticket, reason="Made a separate fictional decision.")
        spec = check()
        saved = Workspace(self.w.root)
        book = saved.broker.stores["private"].read()
        for rid in ("first", "second", dated["receipt"]):
            with self.subTest(rid=rid):
                digest = sha256(book.raw[rid]["text"].encode()).hexdigest()
                old = deepcopy(spec)
                old["population"].append(dict(old["population"][0], event="old", receipt=rid, sha256=digest))
                with self.assertRaises(Invalid):
                    select(saved, "unit", old)
                hidden = {"receipt":rid,"sha256":digest,"expect":[]}
                sel, sheet = select(saved, "unit", spec)
                sel["selected"].append(dict(sel["selected"][0], receipt=rid, sha256=digest))
                sheet["cases"].append(hidden)
                with self.assertRaisesRegex(Invalid, "ordinary extraction samples required"):
                    evaluate(saved, "unit", bind_selection(sheet, sel))
                raw_plan = {"format":"extraction-audit-v1","cases":[dict(hidden,channel="correction")]}
                with self.assertRaisesRegex(Invalid, "ordinary extraction samples required"):
                    evaluate(saved, "unit", raw_plan)

    def test_installed_reserved_only_refuses_without_outputs(self):
        self.reserve("example")
        stamp = self.w.broker._snapshot()[1]
        package = self.root / "bundle.zip"
        build(package, bundle=True)
        with ZipFile(package) as archive:
            archive.extractall(self.root / "installation")
        kit = self.root / "installation" / "MemoryStrata"
        def cli(tool, *opts):
            return sp.run([sys.executable, "-I", str(kit / "tools" / tool), "--program",
                           str(kit / "memorystrata.pyz"), "--home", str(self.w.root), "--scope", "unit",
                           *map(str, opts)], cwd=self.root, capture_output=True, timeout=60)
        out = self.root / "selection"
        inv = cli("plan_extraction_audit.py", "--inventory", "--out", out)
        labels = self.root / "labels.json"
        book = self.w.broker.stores["private"].read()
        digest = sha256(book.raw["example"]["text"].encode()).hexdigest()
        labels.write_text(json.dumps({"format":"extraction-audit-v1",
                          "cases":[{"receipt":"example","sha256":digest,"channel":"random","expect":[]}]}))
        score = cli("evaluate_extraction.py", "--labels", labels)
        for result in (inv, score):
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            for marker in ("example", digest, book.raw["example"]["text"]):
                self.assertNotIn(marker.encode(), result.stderr)
        self.assertFalse(out.exists())
        self.assertEqual(Workspace(self.w.root).broker._snapshot()[1], stamp)

        # Add an ordinary control to the *synthetic* trial, then use only the
        # installed read-only tools, reopening the ledger in every invocation.
        rid = self.c.call({"action":"capture","id":"normal","text":"Ordinary fictional case."})["receipt"]
        stamp = Workspace(self.w.root).broker._snapshot()[1]
        cfg = Workspace(self.w.root).config
        inv = cli("plan_extraction_audit.py", "--inventory", "--out", out)
        self.assertEqual(inv.returncode, 0, inv.stderr)
        spec = json.loads((out / "manifest.json").read_text())
        self.assertEqual([row["receipt"] for row in spec["population"]], [rid])
        spec["population"][0].update(event="event-a", processor="ordinary", evidence_type="note")
        spec["policy"].update(random_budget=1, targeted_budget=0, min_judged=1, increase_pp=1)
        manifest = self.root / "filled.json"
        manifest.write_text(json.dumps(spec))
        chosen = self.root / "chosen"
        selected = cli("plan_extraction_audit.py", "--manifest", manifest, "--out", chosen)
        self.assertEqual(selected.returncode, 0, selected.stderr)
        sheet = json.loads((chosen / "labels.json").read_text())
        self.assertEqual([row["receipt"] for row in sheet["cases"]], [rid])
        for f in (out / "manifest.json", chosen / "labels.json", chosen / "selection.json"):
            payload = f.read_text()
            for marker in ('"example"', digest, book.raw["example"]["text"]):
                self.assertNotIn(marker, payload)
        score = cli("evaluate_extraction.py", "--labels", chosen / "labels.json",
                    "--selection", chosen / "selection.json")
        self.assertEqual(score.returncode, 0, score.stderr)
        self.assertEqual(json.loads(score.stdout)["groups"]["random"]["sampled"], 1)
        resumed = Workspace(self.w.root)
        self.assertEqual(resumed.broker._snapshot()[1], stamp)
        self.assertEqual(resumed.config, cfg)
