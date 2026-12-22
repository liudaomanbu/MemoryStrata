"""Synthetic project data only. Real Git journals; no network, workers or models."""
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.journal import stable
from memorystrata.synthesis import prepare_page, read_page
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_propositions import BODY, CONDITION, SCOPE, STATEMENT, capture, event, legacy, pattern

FIELDS = {"statement": STATEMENT, "conditions": [CONDITION], "exceptions": []}
REFS = [{"kind": "source", "id": "original"}, {"kind": "state", "id": "claim-state"},
        {"kind": "event", "id": "claim-event"}, {"kind": "pattern", "id": "tile", "revision": "tile-r1"}]
PENDING = {"status": "pending"}


@unittest.skipUnless(which("git"), "requires Git journal")
class SynthesisTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "synthetic"
        cfg = default_config(SCOPE)
        cfg["scopes"]["other"] = "private"
        self.w = Workspace.create(self.root, cfg)
        self.rows = legacy() + [pattern("tile-r1", "tile", status="accepted",
                                patch={"statement": STATEMENT, "conditions": [CONDITION]}, approved=FIELDS)]
        self.v = 0
        self.append(self.rows)

    def append(self, rows):
        self.w.owner("private", rows, expected=self.v)
        self.v += len(rows)

    def prepare(self, *, page="tiles", rev="page-r1", refs=None, nav=(), version=None):
        return prepare_page(self.w, SCOPE, page, expected=self.v if version is None else version,
                            revision=rev, upstream=REFS if refs is None else refs, navigation=nav)

    def persist(self, draft):
        req = draft["request"]
        self.assertEqual(req["expected"], self.v)
        self.append([event(e["id"], e["op"], e["data"]) for e in req["events"]])

    def view(self, page="tiles"):
        return read_page(self.w, SCOPE, page, expected=self.v)

    def test_deterministic_extract_with_direct_citations_and_no_implicit_writes(self):
        first = self.prepare()
        self.assertEqual(first, self.prepare(refs=list(reversed(REFS))))
        self.assertEqual((first["version"], first["scope"], first["covered_through"]),
                         (self.v, SCOPE, "original"))
        self.assertEqual(self.view(), {"status": "absent"})
        data = first["request"]["events"][0]["data"]
        extracts = {r["kind"]: r for r in json.loads(data["body"])}
        self.assertEqual(extracts["source"]["text"], BODY)
        self.assertEqual(extracts["pattern"]["conditions"], [CONDITION])
        self.assertEqual(extracts["pattern"]["statement"], STATEMENT)
        self.assertEqual(extracts["pattern"]["exceptions"], [])
        self.assertEqual(extracts["state"]["receipt"], "original")
        self.assertEqual(extracts["event"]["until"], "2030-02-02")
        self.persist(first)
        self.assertEqual(self.view()["page"]["body"], data["body"])

    def test_same_timestamp_late_arrival_pending_then_recompile_and_replay(self):
        before = self.prepare()
        self.persist(before)
        self.append(capture("unrelated", "Unrelated note.", scope="other"))
        self.assertEqual(self.view()["status"], "ready")
        late = capture("late", "Late-arriving note.")
        late[0]["data"]["issued"] = "2029-01-01T00:00:00Z"
        self.append(late[:1])
        self.assertEqual(self.view(), PENDING)
        self.assertEqual(self.prepare(rev="page-r2"), PENDING)
        self.assertEqual(self.prepare(rev="page-r2", refs=[{"kind":"source","id":"late"}]), PENDING)
        self.append(late[1:])
        self.assertEqual(self.view(), PENDING)
        draft = self.prepare(rev="page-r2", refs=REFS+[{"kind":"source", "id":"late"}])
        self.assertEqual(draft["covered_through"], "late")
        self.assertEqual(draft["request"]["events"][0]["data"]["previous"], "page-r1")
        self.persist(draft)
        live = self.view()
        self.assertEqual(live["page"]["covered_through"], "late")
        self.assertIn("Late-arriving note.", live["page"]["body"])
        from memorystrata.journal import Journal
        rebuilt = Journal.rebuild(self.root.parent / "rebuilt.git", self.w.broker.stores["private"].inputs())
        self.assertEqual(stable(rebuilt.read().synthesis_view(SCOPE, "tiles")), stable(live))

    def test_pattern_demotion_and_primitive_withdrawal_do_not_serve_old_body(self):
        self.persist(self.prepare())
        demoted = pattern("tile-r2", "tile", "tile-r1", status="candidate", patch={}, approved=FIELDS)
        self.append([demoted])
        self.assertEqual(self.view(), PENDING)
        self.assertEqual(self.prepare(rev="page-r2"), PENDING)
        self.persist(self.prepare(page="state-only", rev="state-only-r1", refs=[REFS[1]]))
        self.append([event("withdraw", "withdraw", {"claims":["claim-state"], "reason":"Synthetic retraction.",
                                                     "actor":"operator"})])
        self.assertEqual(self.view("state-only"), PENDING)

    def test_navigation_is_not_evidence_and_denied_proposals_never_publish(self):
        self.persist(self.prepare())
        self.persist(self.prepare(page="index", rev="index-r1", nav=["tiles"]))
        self.persist(self.prepare(rev="page-r2", nav=["index"]))
        self.assertEqual(self.view()["page"]["navigation"], ["index"])
        self.append(capture("other-origin", "Other scope.", scope="other"))
        from memorystrata import git_bridge
        store = self.w.broker.stores["private"]
        old = git_bridge.pinned_snapshot(store.path)[0]
        for ref in ({"kind":"synthesis","id":"index"}, {"kind":"source","id":"index-r1"},
                    {"kind":"event","id":"verify-state"}, {"kind":"source","id":"other-origin"},
                    {"kind":"pattern","id":"tile","revision":"not-reviewed"}):
            with self.subTest(ref=ref), self.assertRaises(Invalid):
                self.prepare(page="another", rev="unpublished", refs=[ref])
        with self.assertRaises(Invalid):
            self.prepare(page="another", rev="unpublished", nav=["unavailable"])
        self.assertEqual(git_bridge.pinned_snapshot(store.path)[0], old)

    def test_stale_version_or_authority_cannot_return_content(self):
        stale = self.prepare(page="stale-page", rev="stale-r1")
        self.persist(self.prepare())
        from memorystrata.operator import operate
        with self.assertRaises(Invalid):
            operate(self.w, SCOPE, stale["request"])
        self.assertEqual(self.view(page="stale-page"), {"status":"absent"})
        self.assertEqual(self.prepare(rev="page-r2", version=self.v-1), PENDING)
        self.assertEqual(read_page(self.w, SCOPE, "tiles", expected=self.v-1), PENDING)
        with self.assertRaises(Invalid):
            read_page(self.w, "unknown-scope", "tiles", expected=self.v)
        self.assertTrue(self.w.rotate_context(SCOPE))
        with self.assertRaises(Invalid):
            self.view()
        self.assertEqual(read_page(Workspace(self.root), SCOPE, "tiles", expected=self.v)["status"], "ready")

    def test_portable_owner_submit_and_new_process_read_from_archive(self):
        root = Path(__file__).resolve().parents[1]
        temp = self.root.parent
        program = temp / "sample.pyz"
        def run(*args, request=None):
            return subprocess.run([sys.executable, "-I", *map(str,args)], cwd=temp,
                                  input=stable(request) if request is not None else None,
                                  capture_output=True, check=True, timeout=120).stdout
        run(root/"tools"/"build_zipapp.py", program)
        home = temp / "portable-home"
        def cli(command, request=None):
            return json.loads(run(program, "project", command, "--home", home, "--scope", SCOPE, request=request))
        cli("init")
        source = capture("original", "A synthetic slate tile.")
        cli("admin", {"action":"submit", "expected":0, "events":[{k:e[k] for k in ("id","op","data")} for e in source]})
        def module(expression):
            code = ("import sys,json;sys.path.insert(0,sys.argv[1]);"
                    "from memorystrata import synthesis as s;from memorystrata.workspace import Workspace;"
                    "assert s.__file__.startswith(sys.argv[1]);w=Workspace(sys.argv[2]);"
                    "print(json.dumps("+expression+"))")
            return json.loads(run("-c", code, program, home))
        p = module("s.prepare_page(w,'sandbox','guide',expected=2,revision='rev1',"
                   "upstream=[{'kind':'source','id':'original'}])")
        self.assertEqual(cli("admin", {"action":"status"})["version"], 2)
        self.assertEqual(len(cli("admin", p["request"])["receipts"]), 1)
        self.assertEqual(cli("admin", {"action":"receipt","id":"rev1"})["data"], p["request"]["events"][0]["data"])
        self.assertEqual(module("s.read_page(w,'sandbox','guide',expected=3)")["status"], "ready")
        extra = capture("late", "Later original.")[0]
        cli("admin", {"action":"submit","expected":3,"events":[{k:extra[k] for k in ("id","op","data")}]})
        self.assertEqual(module("s.read_page(w,'sandbox','guide',expected=4)"), PENDING)
