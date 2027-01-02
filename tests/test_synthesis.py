"""Synthetic project data only. Real Git journals; no network, workers or models."""
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.access import Profile
from memorystrata.operator import operate
from memorystrata.security import DENIED

from memorystrata.journal import stable
from memorystrata.synthesis import (FOOTNOTE_HEADING, MAX_FOOTNOTE_BYTES, MAX_MARKDOWN_BYTES,
                                    prepare_page, read_authorized_page, read_page)
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_propositions import AT, BODY, CONDITION, SCOPE, STATEMENT, capture, event, legacy, pattern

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

    def prepare(self, *, page="tiles", rev="page-r1", refs=None, nav=(), version=None, **kwargs):
        return prepare_page(self.w, SCOPE, page, expected=self.v if version is None else version,
                            revision=rev, upstream=REFS if refs is None else refs, navigation=nav, **kwargs)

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

    def test_explicit_markdown_note_publish_and_authorized_owner_role_read(self):
        body = "# 虚构瓷砖说明\n\n仅在干燥条件下。"
        note = "修订记录：已查阅虚构依据。"
        draft = self.prepare(body=body, footnote=note)
        data = draft["request"]["events"][0]["data"]
        self.assertEqual(set(data), {"page", "previous", "body", "upstream", "navigation"})
        self.assertEqual(data["body"], body + FOOTNOTE_HEADING + note)
        self.assertEqual(self.view(), {"status": "absent"})
        self.persist(draft)
        self.assertEqual(self.view()["page"]["body"], data["body"])

        gate = self.w.broker
        denied = gate.issue(Profile("reader", "model", "host", (SCOPE,)))
        self.assertEqual(read_authorized_page(gate, denied, scope=SCOPE, page="tiles"), DENIED)
        s = gate.issue(Profile("reader", "model", "host", (SCOPE,), raw_access=True))
        before = gate.stores["private"].read().version
        answer = read_authorized_page(gate, s, scope=SCOPE, page="tiles")
        self.assertEqual(answer["page"]["body"], data["body"])
        self.assertEqual((answer["status"], answer["level"], answer["view_only"], answer["untrusted"]),
                         ("ready", "private", True, True))
        self.assertNotIn("pin", answer)
        self.assertFalse(s.pins)
        self.assertEqual(s.taint, "private")
        self.assertEqual(gate.stores["private"].read().version, before)
        gate.revoke(s)
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), DENIED)

    def test_explicit_markdown_validated_without_relaxing_lineage(self):
        self.persist(self.prepare())
        version = self.v
        for bad in ({"body": ""}, {"body": "  \n"}, {"body": 12},
                    {"body": "字" * MAX_MARKDOWN_BYTES},
                    {"body": "普通说明", "footnote": ""},
                    {"body": "普通说明", "footnote": "字" * MAX_FOOTNOTE_BYTES},
                    {"body": "普通说明", "footnote": "password: simulated"},
                    {"body": "patient_id: demo"},
                    {"body": "password: simulated"},
                    {"footnote": "普通说明"}):
            with self.subTest(kind=list(bad)), self.assertRaises(Invalid):
                self.prepare(page="new", rev="new-r1", **bad)
        with self.assertRaises(Invalid):
            self.prepare(page="new", rev="new-r1", body="合法说明",
                         refs=[{"kind": "synthesis", "id": "tiles"}])
        with self.assertRaises(Invalid):
            self.prepare(page="new", rev="new-r1", body="合法说明",
                         refs=[{"kind": "source", "id": "page-r1"}])
        self.assertEqual(self.w.broker.stores["private"].read().version, version)

    def test_disputed_prior_input_hides_body_and_emits_noncontent_warning(self):
        self.persist(self.prepare(refs=[REFS[1]], body="旧综合说明，仅作合成验证。"))
        gate = self.w.broker
        s = gate.issue(Profile("reader", "model", "host", (SCOPE,), raw_access=True))
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles")["status"], "ready")
        self.append([event("withdraw", "withdraw", {"claims": ["claim-state"],
                          "reason": "Fictional withdrawal.", "actor": "operator"})])
        book = gate.stores["private"].read()
        self.assertEqual(book.effective(book.claims["claim-state"]["key"])["status"], "disputed")
        self.assertEqual(self.view(), PENDING)
        self.assertEqual(self.prepare(rev="page-r2", refs=[REFS[1]], body="新综述"), PENDING)
        with self.assertRaises(Invalid):
            self.prepare(page="new", rev="new-r1", refs=[REFS[1]], body="新综述")
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"),
                         {"status": "pending", "warning": "disputed"})

    def test_authorized_read_rechecks_coverage_and_final_authority(self):
        self.persist(self.prepare(body="# 只读说明"))
        gate = self.w.broker
        s = gate.issue(Profile("reader", "model", "host", (SCOPE,), raw_access=True))
        # Archive proof is checked before delivery, not just the ref identity.
        with patch.object(gate, "_revalidate_request", return_value=False):
            self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), PENDING)
        self.assertEqual(s.taint, "public")
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles")["status"], "ready")
        self.append(capture("late", "Later fictional original.")[:1])
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), PENDING)
        self.assertTrue(self.w.rotate_context(SCOPE))
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), DENIED)

    def test_authorized_delivery_discarded_when_normal_publication_or_grant_changes(self):
        self.persist(self.prepare(body="# Fictional current page"))
        gate = self.w.broker
        s = gate.issue(Profile("reader", "model", "host", (SCOPE,), raw_access=True))
        revalidate = gate._revalidate_request

        def publish(stamp, proof):
            self.assertEqual(set(proof), {"private"})
            self.append(capture("new", "Fictional newly received note.")[:1])
            return revalidate(stamp, proof)

        with patch.object(gate, "_revalidate_request", side_effect=publish):
            self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), PENDING)
        self.assertEqual(s.taint, "public")
        self.append(capture("new", "Fictional newly received note.")[1:])
        draft = self.prepare(rev="page-r2", body="Updated fictional page",
                             refs=REFS+[{"kind": "source", "id": "new"}])
        self.persist(draft)

        def revoke(stamp, proof):
            gate.authorize(s, SCOPE, "private", allow=False)
            return revalidate(stamp, proof)

        with patch.object(gate, "_revalidate_request", side_effect=revoke):
            self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="tiles"), DENIED)
        self.assertEqual(s.taint, "public")

    def test_multipartition_explicit_level_owner_and_authorized_current_read(self):
        self.enterContext(patch("memorystrata.operator.utc", return_value=AT))
        cfg = default_config(SCOPE)
        cfg["levels"] = ["public", "private"]
        cfg["scopes"] = {SCOPE: "public", "open-scope": "public"}
        w = Workspace.create(self.root.parent/"multi", cfg)
        # Two partitions, but the selected scope's originals are confined to
        # one partition, and the unrelated scope remains independently usable.
        w.owner("private", capture("private-origin", "A fictional private tile."), expected=0)
        w.owner("public", capture("public-origin", "A fictional open tile.", scope="open-scope"), expected=0)
        draft = prepare_page(w, SCOPE, "tiles", level="private", expected=2, revision="private-page",
                             upstream=[{"kind": "source", "id": "private-origin"}], body="Private study.")
        self.assertEqual(draft["request"]["level"], "private")
        self.assertEqual(len(operate(w, SCOPE, draft["request"])["receipts"]), 1)
        self.assertEqual(read_page(w, SCOPE, "tiles", level="private", expected=3)["page"]["body"],
                         "Private study.")
        self.assertEqual(read_page(w, SCOPE, "tiles", expected=2), PENDING)
        pub = prepare_page(w, "open-scope", "guide", expected=2, revision="open-page",
                           upstream=[{"kind": "source", "id": "public-origin"}], body="Open study.")
        self.assertNotIn("level", pub["request"])
        self.assertEqual(len(operate(w, "open-scope", pub["request"])["receipts"]), 1)
        gate = w.broker
        limited = gate.issue(Profile("reader", "model", "host", (SCOPE,), clearance="public", raw_access=True))
        self.assertEqual(read_authorized_page(gate, limited, scope=SCOPE, page="tiles"),
                         {"status": "permission_required", "required_level": "private"})
        full = gate.issue(Profile("reader", "model", "host", (SCOPE, "open-scope"), raw_access=True))
        self.assertEqual(read_authorized_page(gate, full, scope=SCOPE, page="tiles")["page"]["body"],
                         "Private study.")
        self.assertEqual(full.taint, "private")
        self.assertEqual(read_authorized_page(gate, full, scope="open-scope", page="guide")["page"]["body"],
                         "Open study.")
        self.assertEqual(full.taint, "private")

    def test_authorized_sensitive_scope_and_no_mixed_lower_view(self):
        self.enterContext(patch("memorystrata.operator.utc", return_value=AT))
        cfg = default_config(SCOPE)
        cfg["levels"] = ["private", "sensitive"]
        cfg["admitted"] = True  # isolated existing trusted-host test fixture
        cfg["scopes"]["protected-scope"] = "sensitive"
        w = Workspace.create(self.root.parent/"protected", cfg)
        w.owner("private", capture("private-source", "Fictional ordinary note."), expected=0)
        w.owner("sensitive", capture("protected-source", "Fictional higher-level note.",
                                     scope="protected-scope"), expected=0)
        for scope, level, rid, pid in ((SCOPE, "private", "private-source", "private-page"),
                                       ("protected-scope", "sensitive", "protected-source", "protected-page")):
            draft = prepare_page(w, scope, "guide", expected=2, revision=pid,
                                 upstream=[{"kind": "source", "id": rid}], body="Fictional study.")
            self.assertEqual(len(operate(w, scope, draft["request"])["receipts"]), 1)
        with self.assertRaises(Invalid):
            prepare_page(w, "protected-scope", "lower", expected=3, revision="lower-r1",
                         upstream=[{"kind": "source", "id": "protected-source"}],
                         body="Fictional study.", level="private")
        with self.assertRaises(Invalid):
            prepare_page(w, SCOPE, "wrong-evidence", expected=3, revision="wrong-r1",
                         upstream=[{"kind": "source", "id": "protected-source"}], body="Fictional study.")
        gate = w.broker
        s = gate.issue(Profile("reader", "model", "host", (SCOPE, "protected-scope"),
                               clearance="sensitive", model_limit="sensitive",
                               environment_limit="sensitive", raw_access=True))
        self.assertEqual(read_authorized_page(gate, s, scope="protected-scope", page="guide"),
                         {"status": "permission_required", "required_level": "sensitive"})
        self.assertEqual(s.taint, "public")
        gate.authorize(s, "protected-scope", "sensitive", allow=True)
        self.assertEqual(read_authorized_page(gate, s, scope="protected-scope", page="guide")["status"], "ready")
        self.assertEqual(s.taint, "sensitive")
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="guide")["status"], "ready")
        self.assertEqual(s.taint, "sensitive")
        gate.authorize(s, "protected-scope", "sensitive", allow=False)
        self.assertEqual(read_authorized_page(gate, s, scope="protected-scope", page="guide"), DENIED)
        # A later higher-level original in the same scope invalidates the
        # lower compilation, even though the lower journal did not change.
        w.owner("sensitive", capture("later", "Fictional related note.")[:1], expected=3)
        view = read_authorized_page(gate, s, scope=SCOPE, page="guide")
        self.assertEqual(view, {"status": "permission_required", "required_level": "sensitive"})
        self.assertEqual(read_page(w, SCOPE, "guide", expected=3), PENDING)
        gate.authorize(s, SCOPE, "sensitive", allow=True)
        self.assertEqual(read_authorized_page(gate, s, scope=SCOPE, page="guide"), PENDING)
        self.assertEqual(prepare_page(w, SCOPE, "guide", expected=3, revision="private-page-r2",
                                     upstream=[{"kind": "source", "id": "private-source"}],
                                     body="Updated study."), PENDING)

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
                    "from memorystrata.access import Profile;"
                    "assert s.__file__.startswith(sys.argv[1]);w=Workspace(sys.argv[2]);"
                    "print(json.dumps("+expression+"))")
            return json.loads(run("-c", code, program, home))
        p = module("s.prepare_page(w,'sandbox','guide',expected=2,revision='rev1',"
                   "upstream=[{'kind':'source','id':'original'}])")
        self.assertEqual(cli("admin", {"action":"status"})["version"], 2)
        self.assertEqual(len(cli("admin", p["request"])["receipts"]), 1)
        self.assertEqual(cli("admin", {"action":"receipt","id":"rev1"})["data"], p["request"]["events"][0]["data"])
        self.assertEqual(module("s.read_page(w,'sandbox','guide',expected=3)")["status"], "ready")
        md = module("s.prepare_page(w,'sandbox','markdown',expected=3,revision='rev2',"
                    "upstream=[{'kind':'source','id':'original'}],body='# Summary',footnote='Fictional note')")
        self.assertEqual(len(cli("admin", md["request"])["receipts"]), 1)
        loaded = module("s.read_authorized_page(w.broker,"
                        "w.broker.issue(Profile('reader','model','host',('sandbox',),raw_access=True)),"
                        "scope='sandbox',page='markdown')")
        self.assertEqual(loaded["page"]["body"], "# Summary" + FOOTNOTE_HEADING + "Fictional note")
        self.assertTrue(loaded["view_only"])
        self.assertNotIn("pin", loaded)
        extra = capture("late", "Later original.")[0]
        cli("admin", {"action":"submit","expected":4,"events":[{k:extra[k] for k in ("id","op","data")}]})
        self.assertEqual(module("s.read_page(w,'sandbox','guide',expected=5)"), PENDING)
        self.assertEqual(module("s.read_page(w,'sandbox','markdown',expected=5)"), PENDING)


@unittest.skipUnless(which("git"), "requires Git")
class ControlledSynthesisProjectionTests(unittest.TestCase):
    def test_missing_page_tier_cannot_inherit_the_physical_partition(self):
        from test_security_local_bound import WorkspaceLocalBinding
        cfg = WorkspaceLocalBinding().config()
        cfg["profiles"]["local"]["raw_access"] = True
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", cfg, device_id="node-fixture")
        s = w._issue_local_bound("local", "unit")
        self.assertEqual(read_authorized_page(w.broker, s, scope="unit", page="missing"),
                         {"status": "denied"})
        self.assertEqual(read_page(w, "unit", "missing", expected=0), PENDING)
        self.assertEqual(w.broker.stores["private"].read().version, 0)
