"""Only synthetic accounts, real Git + derived SQLite, and local fake models."""
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from shutil import which
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import sleep
import unittest
from unittest.mock import patch

from memorystrata.access import Profile
from memorystrata.client import Client
from memorystrata.journal import stable
from memorystrata.recall import Navigator, SemanticIndex, fold
from memorystrata.semantic_sqlite import (EndpointAdapter, EndpointConfig, LocalEncoder, SemanticSqliteBackend, anchor_prompt,
                                         validate_anchor_proposals)
from memorystrata.wire import Invalid, sha
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, receipt
from test_recall import key


PART = ("unit", "private")


class Fake:
    def __init__(self):
        self.calls = []
        self.response = None

    def __call__(self, value):
        self.calls.append(value)
        if self.response is not None:
            if isinstance(self.response, Exception):
                raise self.response
            return self.response
        return [1.0, 0.0] if any(word in value for word in ("orange", "citrus", "apples")) else [0.0, 1.0]


@unittest.skipUnless(which("git"), "real Git fixture required")
class CanonicalCacheIdentityTests(unittest.TestCase):
    def test_legacy_or_unknown_cache_identity_rejects_search_and_vector_reuse(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        workspace = Workspace.create(folder / "vault", default_config("unit"))
        client = Client(workspace, "unit")
        self.addCleanup(client.close)
        fake = Fake()
        backend = SemanticSqliteBackend(workspace, client.session, DAY,
                                        LocalEncoder("synthetic-v1", 2, "mean", fake))
        store = workspace.broker.stores["private"]
        store.commit(key("fruit", "orange trees") + key("building", "brick wall"))
        version = store.read().version
        def recall(query, *, semantic=True):
            nav = Navigator(workspace.broker, semantic=backend.index() if semantic else None)
            return nav.recall(client.session, "unit", DAY, query=query, mode="question")
        self.assertTrue(backend.build(PART))
        files = list((workspace.root / "cache").glob("*.sqlite"))
        self.assertEqual(len(files), 1)
        lexical = recall("orange", semantic=False)
        self.assertEqual(lexical["items"][0]["anchor"], "fruit")
        for field, tag in (("format", "semantic-sqlite-v1"), ("format", "other"),
                           ("tokenizer", "nfkc-casefold-han2-ascii-v1"), ("tokenizer", "other")):
            with self.subTest(field=field, tag=tag):
                with closing(sqlite3.connect(files[0])) as con, con:
                    meta = json.loads(con.execute("SELECT payload FROM metadata").fetchone()[0])
                    self.assertEqual(meta["format"], "semantic-sqlite")
                    self.assertEqual(meta["header"]["tokenizer"], "nfkc-casefold-han2-ascii")
                    (meta if field == "format" else meta["header"])[field] = tag
                    # Keep the fixture internally consistent: only its identity is obsolete.
                    env = {k: v for k, v in meta.items() if k not in ("checksum", "count")}
                    rows = con.execute("SELECT item,digest FROM vectors ORDER BY item").fetchall()
                    meta["checksum"] = sha(stable([env, rows]))
                    con.execute("UPDATE metadata SET payload=?", (stable(meta),))
                fake.calls.clear()
                self.assertEqual(recall("orange"), lexical)
                self.assertEqual(recall("citrus")["items"], [])
                self.assertFalse(fake.calls)
                self.assertTrue(backend.build(PART))
                self.assertCountEqual(fake.calls, ["building\nbrick wall", "fruit\norange trees"])
                items = recall("citrus")["items"]
                self.assertEqual([(row["anchor"], row["match"]) for row in items],
                                 [("fruit", "semantic")])
                self.assertEqual(store.read().version, version)


@unittest.skipUnless(which("git"), "real Git fixture required")
class SemanticIndexTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["scopes"]["neighbor"] = "private"
        cfg["scopes"]["open-zone"] = "public"
        cfg["levels"] = ["public", "private", "sensitive"]
        cfg["admitted"] = True
        self.workspace = Workspace.create(folder/"vault", cfg)
        self.client = Client(self.workspace, "unit")
        self.addCleanup(self.client.close)
        self.g = self.workspace.broker
        self.s = self.client.session
        self.fake = Fake()
        self.encoder = LocalEncoder("synthetic-v1", 2, "mean", self.fake)
        self.backend = SemanticSqliteBackend(self.workspace, self.s, DAY, self.encoder)
        self.store = self.g.stores["private"]
        self.store.commit(key("fruit", "orange trees") + key("building", "brick wall"))
        self.store.commit(receipt("candidate-sample", "apples candidate-only", anchor="hidden-candidate"))
        self.assertEqual(self.store.read().effective(("unit","hidden-candidate",DAY))["status"], "candidate")
        neighbor = receipt("neighbor-record", "neighbor secret fixture", anchor="neighbor-anchor")
        for event in neighbor:
            event["scope"] = "neighbor"
        self.store.commit(neighbor)
        protected = receipt("protected-record", "protected-only fiction", anchor="protected-anchor")
        self.g.stores["sensitive"].commit(protected)

    def _file(self):
        paths = list((self.workspace.root/"cache").glob("*.sqlite"))
        self.assertEqual(len(paths), 1)
        return paths[0]

    def _recall(self, query="citrus", *, backend=True, **kwargs):
        nav = Navigator(self.g, semantic=self.backend.index() if backend else None)
        return nav.recall(self.s, "unit", DAY, query=query, mode="question", **kwargs)

    def _prepare(self):
        self.assertTrue(self.backend.build(PART))
        file = self._file()
        if os.name != "nt":
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        return file

    def _edit(self, callback):
        with closing(sqlite3.connect(self._file())) as con, con:
            callback(con)

    def test_real_navigation_semantic_synonym_only_and_no_candidate_or_foreign_words(self):
        self.assertEqual(self._recall(backend=False)["items"], [])
        self.assertEqual(self.fake.calls, [])
        file = self._prepare()
        self.assertEqual(set(self.fake.calls), {"fruit\norange trees", "building\nbrick wall"})
        with closing(sqlite3.connect(file)) as con, con:
            items = con.execute("SELECT item FROM vectors ORDER BY item").fetchall()
            self.assertEqual(items, [("building",), ("fruit",)])
            self.assertNotIn(b"orange trees", file.read_bytes())
            self.assertNotIn(b"candidate-only", file.read_bytes())
        result = self._recall()
        self.assertEqual([(x["anchor"], x["value"], x["match"]) for x in result["items"]],
                         [("fruit", "orange trees", "semantic")])
        self.assertEqual(self.fake.calls[-1], "citrus")
        self.assertNotIn("pin", result["items"][0])
        self.assertEqual(self._recall("orange")["items"][0]["match"], "hybrid")
        plain = Navigator(self.g, semantic=self.backend.index())
        before = len(self.fake.calls)
        self.assertEqual(plain.recall(self.s, "unit", DAY, query="fruit")["items"][0]["anchor"], "fruit")
        self.assertEqual(len(self.fake.calls), before)

    def test_all_identity_fields_including_membership_fail_closed_without_encoding(self):
        file = self._prepare()
        original = file.read_bytes()
        baseline = self._recall("orange", backend=False)
        for field, bad in (("source_version","old"), ("partition",["neighbor","private"]),
                           ("model","wrong-model"), ("dims",3), ("pooling","max"),
                           ("view","0"*64), ("tokenizer","wrong")):
            with self.subTest(field=field):
                def mutate(con):
                    value = json.loads(con.execute("SELECT payload FROM metadata").fetchone()[0])
                    value["header"][field] = bad
                    con.execute("UPDATE metadata SET payload=?", (stable(value),))
                self._edit(mutate)
                calls = len(self.fake.calls)
                self.assertEqual(self._recall("orange"), baseline)
                self.assertEqual(len(self.fake.calls), calls)
                file.write_bytes(original)
        view = self.backend.open(PART)
        self.assertEqual(view.search("citrus", frozenset({"fruit","unauthorized"})), [])
        self.assertEqual(view.search("citrus", frozenset({"fruit"})), [])
        self.assertEqual(self.fake.calls, ["building\nbrick wall", "fruit\norange trees"])

    def test_incremental_only_current_matching_hashes_and_deleted_cache_rebuild(self):
        file = self._prepare()
        self.fake.calls.clear()
        self.store.commit(key("third","apples"))
        # New source publication must not use a stale cache.
        self.assertEqual(self._recall()["items"], [])
        self.assertFalse(self.fake.calls)
        self.assertTrue(self.backend.build(PART))
        self.assertEqual(self.fake.calls, ["third\napples"])
        new = self._recall()
        self.assertEqual({item["anchor"] for item in new["items"]}, {"fruit","third"})
        self.fake.calls.clear()
        file.unlink()
        self.assertEqual(self._recall()["items"], [])
        self.assertFalse(self.fake.calls)
        self.assertTrue(self.backend.build(PART))
        self.assertEqual(set(self.fake.calls), {"building\nbrick wall","fruit\norange trees","third\napples"})
        self.assertEqual(stable(self._recall()), stable(new))

    def test_damage_wrong_dimensions_timeout_or_invalid_numbers_preserve_lexical(self):
        file = self._prepare()
        old = file.read_bytes()
        lexical = self._recall("orange", backend=False)
        for value in (TimeoutError("synthetic offline"), [1.0], [0,0], [1,float("nan")], [True,1]):
            with self.subTest(value=type(value)):
                self.fake.response = value
                self.assertEqual(self._recall("orange"), lexical)
        self.fake.response = None
        self.fake.calls.clear()
        self._edit(lambda con: con.execute("UPDATE vectors SET vector=? WHERE item='fruit'", (b"broken",)))
        self.assertEqual(self._recall("orange"), lexical)
        self.assertEqual(self.fake.calls, [])
        file.write_bytes(old)
        self._edit(lambda con: con.execute("INSERT INTO vectors SELECT 'unknown',input_hash,vector,digest FROM vectors LIMIT 1"))
        self.assertEqual(self._recall("orange"), lexical)
        self.assertEqual(self.fake.calls, [])
        file.write_bytes(old)
        file.write_bytes(b"not sqlite")
        self.assertEqual(self._recall("orange"), lexical)
        self.assertEqual(self.fake.calls, [])

    def test_scope_revocation_taint_protected_and_unsafe_query_do_not_open_cache(self):
        self._prepare()
        old = self.backend.open(PART)
        self.fake.calls.clear()
        with patch("memorystrata.semantic_sqlite._connection", side_effect=AssertionError("cache should not open")) as no_open:
            self.assertFalse(self.backend.build(("neighbor","private")))
            self.assertFalse(self.backend.build(("unit","sensitive")))
            self.assertFalse(self.backend.build(("unit","public")))
            self.assertEqual(old.search("password: synthetic-do-not-send", frozenset({"fruit","building"})), [])
            self.assertEqual(old.search("patient_id: fictional", frozenset({"fruit","building"})), [])
            self.s.taint = "sensitive"
            self.assertEqual(old.search("citrus", frozenset({"fruit","building"})), [])
            self.assertFalse(self.backend.build(PART))
            self.s.taint = "public"  # controlled test fixture restores the original state
            self.g.authorize(self.s,"unit","private",allow=False)
            self.assertEqual(old.search("citrus", frozenset({"fruit","building"})), [])
            self.assertFalse(self.backend.build(PART))
            self.assertFalse(no_open.called)
        self.assertFalse(self.fake.calls)

    def test_context_rotation_foreign_session_and_source_proof_fail_closed(self):
        self._prepare()
        view = self.backend.open(PART)
        self.fake.calls.clear()
        foreign_g = Workspace(self.workspace.root).broker
        other = foreign_g.issue(Profile("other","model","host",("unit",)))
        other_backend = SemanticSqliteBackend(self.workspace, other, DAY, self.encoder)
        self.assertFalse(other_backend.build(PART))
        with patch.object(self.g, "_revalidate_request", return_value=False):
            self.assertEqual(view.search("citrus", frozenset({"fruit","building"})), [])
            self.assertFalse(self.backend.build(PART))
        self.assertFalse(self.fake.calls)
        self.assertTrue(Workspace(self.workspace.root).rotate_context("unit"))
        self.assertEqual(view.search("citrus", frozenset({"fruit","building"})), [])
        self.assertFalse(self.backend.build(PART))
        self.assertFalse(self.fake.calls)
        fresh = Workspace(self.workspace.root)
        new = fresh.issue()
        fresh_backend = SemanticSqliteBackend(fresh,new,DAY,self.encoder)
        self.assertEqual(fresh_backend.navigator().recall(new,"unit",DAY,query="citrus",mode="question")["items"],[])
        self.assertFalse(self.fake.calls)
        self.assertTrue(fresh_backend.build(PART))
        self.assertEqual(set(self.fake.calls),{"building\nbrick wall","fruit\norange trees"})

    def test_new_higher_partition_dependency_blocks_old_lower_even_same_ref(self):
        file = self._prepare()
        old = file.read_bytes()
        self.fake.calls.clear()
        self.g.stores["sensitive"].commit(receipt("upper", "higher fictional proposal", anchor="fruit"))
        self.assertEqual(self._recall()["items"], [])
        self.assertEqual(self.fake.calls, [])
        self.assertTrue(self.backend.build(PART))
        # No old hidden row was read as a model input or reused as a result.
        self.assertEqual(self.fake.calls, [])
        with closing(sqlite3.connect(file)) as con, con:
            self.assertEqual(con.execute("SELECT item FROM vectors").fetchall(), [("building",)])
        self.assertNotEqual(file.read_bytes(), old)
        self.assertEqual(self._recall()["items"], [])

    def test_linked_cache_or_wrong_file_perms_fail_without_read_or_replace(self):
        file = self._prepare()
        if os.name != "nt":
            file.chmod(0o644)
            self.fake.calls.clear()
            self.assertEqual(self._recall()["items"], [])
            self.assertFalse(self.backend.build(PART))
            self.assertFalse(self.fake.calls)
            file.chmod(0o600)
        separate = file.with_name("fixture-sentinel")
        file.rename(separate)
        try:
            file.symlink_to(separate)
        except (OSError, NotImplementedError):
            # Windows may lack symlink privileges; linked regular file
            # is also refused and its source must stay untouched.
            os.link(separate, file)
        before = separate.read_bytes()
        self.fake.calls.clear()
        self.assertEqual(self._recall()["items"], [])
        self.assertFalse(self.backend.build(PART))
        self.assertEqual(separate.read_bytes(), before)
        self.assertFalse(self.fake.calls)

    def test_public_and_private_partitions_separate_and_bound_navigator_no_session_reuse(self):
        public = key("open-fruit","orange trees")
        for event in public:
            event["scope"] = "open-zone"
        self.g.stores["public"].commit(public)
        multi = self.g.issue(Profile("multi", "model", "host", ("unit","open-zone")))
        backend = SemanticSqliteBackend(self.workspace,multi,DAY,self.encoder)
        self.assertTrue(backend.build(("open-zone","public")))
        self.assertTrue(backend.build(PART))
        headers = {}
        for path in (self.workspace.root/"cache").glob("*.sqlite"):
            with closing(sqlite3.connect(path)) as con:
                meta = json.loads(con.execute("SELECT payload FROM metadata").fetchone()[0])
                headers[tuple(meta["header"]["partition"])] = {row[0] for row in con.execute("SELECT item FROM vectors")}
        self.assertEqual(headers,{("open-zone","public"):{"open-fruit"},PART:{"fruit","building"}})
        navigator = backend.navigator()
        other = self.g.issue(Profile("same-scope","model","host",("unit",)))
        self.fake.calls.clear()
        self.assertEqual(navigator.recall(other,"unit",DAY,query="citrus",mode="question")["items"],[])
        self.assertFalse(self.fake.calls)
        self.assertEqual(navigator.recall(multi,"open-zone",DAY,query="citrus",mode="question")["items"][0]["anchor"],
                         "open-fruit")
        self.assertEqual(multi.taint,"public")
        self.assertEqual(navigator.recall(multi,"unit",DAY,query="citrus",mode="question")["items"][0]["anchor"],"fruit")
        self.assertEqual(multi.taint,"private")
        self.fake.calls.clear()
        self.assertEqual(navigator.recall(multi,"open-zone",DAY,query="citrus",mode="question")["items"],[])
        self.assertFalse(self.fake.calls)

    def test_cache_header_model_instance_and_sidecar_invalidated(self):
        file = self._prepare()
        self.fake.calls.clear()
        another = SemanticSqliteBackend(self.workspace,self.s,DAY,replace(self.encoder,model="synthetic-v2"))
        self.assertEqual(Navigator(self.g,semantic=another.index()).recall(self.s,"unit",DAY,query="citrus",mode="question")["items"],[])
        self.assertFalse(self.fake.calls)
        original = file.read_bytes()
        sidecar = Path(str(file)+"-wal")
        sidecar.write_bytes(b"untrusted synthetic sidecar")
        with patch("memorystrata.semantic_sqlite._connection",
                   side_effect=AssertionError("unexpected journal cannot be opened")) as no_open:
            self.assertEqual(self._recall()["items"],[])
            self.assertFalse(self.backend.build(PART))
            self.assertFalse(no_open.called)
        self.assertFalse(self.fake.calls)
        self.assertEqual(file.read_bytes(),original)
        self.assertEqual(sidecar.read_bytes(),b"untrusted synthetic sidecar")

    def test_publication_change_during_encode_never_publishes_stale_cache(self):
        changed = False
        def racing(word):
            nonlocal changed
            if not changed:
                changed = True
                Workspace(self.workspace.root).broker.stores["private"].commit(key("new","apples"))
            return self.fake(word)
        backend = SemanticSqliteBackend(self.workspace, self.s, DAY, replace(self.encoder, encode=racing))
        self.assertFalse(backend.build(PART))
        self.assertEqual(list((self.workspace.root/"cache").glob("*.sqlite")), [])
        self.assertTrue(changed)


@unittest.skipUnless(which("git"), "real Git fixture required")
class UnicodeWorkspaceTests(unittest.TestCase):
    def test_unicode_uri_path_and_exact_original_survive_real_cache_rebuild(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "合成 空格%#"
        w = Workspace.create(root, default_config("unit"))
        c = Client(w, "unit")
        self.addCleanup(c.close)
        # Decomposed accent, literal newline and full ordinary qualifiers.
        # The encoder sees the existing folded text; the recalled fact must
        # preserve its original spelling and complete conditions.
        original = "柑橘 Cafe\u0301\n仅周末开放，检修期间除外。"
        w.owner("private", key("fruit", original), expected=0)
        calls = []

        def encoder(value):
            calls.append(value)
            return [1.0, 0.0]

        backend = SemanticSqliteBackend(w, c.session, DAY,
                                        LocalEncoder("unicode-fixture", 2, "mean", encoder))
        nav = backend.navigator()
        query = "橙类"
        expected_word = fold("fruit\n" + original)
        self.assertEqual(Navigator(w.broker).recall(c.session, "unit", DAY,
                                                    query=query, mode="question")["items"], [])
        self.assertTrue(backend.build(PART))
        self.assertEqual(calls, [expected_word])
        path, = (w.root/"cache").glob("semantic-*.sqlite")
        uri = path.as_uri()
        for escape in ("%20", "%25", "%23", "%E5"):
            self.assertIn(escape, uri)
        # Read normal rows using the same URI form, in addition to actual
        # successful Navigator retrieval through the backend.
        with closing(sqlite3.connect(uri+"?mode=ro&immutable=1", uri=True)) as con:
            rows = con.execute("SELECT item,input_hash,vector,digest FROM vectors").fetchall()
            self.assertEqual([(row[0], row[1]) for row in rows],
                             [("fruit", sha(expected_word.encode("utf-8")))])
        self.assertNotIn(original.encode("utf-8"), path.read_bytes())

        def recall():
            return nav.recall(c.session, "unit", DAY, query=query, mode="question")

        actual = recall()
        self.assertEqual([(x["anchor"], x["value"], x["match"]) for x in actual["items"]],
                         [("fruit", original, "semantic")])
        self.assertEqual(calls[-1], fold(query))
        self.assertTrue(all(q in actual["items"][0]["value"] for q in ("仅周末开放", "检修期间除外")))
        self.assertNotIn("pin", actual["items"][0])
        calls.clear()
        path.unlink()  # only the synthetic derivative; the formal Git ledger remains intact
        self.assertEqual(recall()["items"], [])
        self.assertEqual(calls, [])
        self.assertTrue(backend.build(PART))
        self.assertEqual(calls, [expected_word])
        with closing(sqlite3.connect(uri+"?mode=ro&immutable=1", uri=True)) as con:
            self.assertEqual(con.execute("SELECT item,input_hash,vector,digest FROM vectors").fetchall(), rows)
        self.assertEqual(stable(recall()), stable(actual))


class AnchorTests(unittest.TestCase):
    def setUp(self):
        self.anchors = {"project.channel":"Fictional decision", "existing":"An existing anchor"}
        self.original = "Use amber only on weekends, except during the mock closure."
        self.proposal = dict(anchor="project.channel", value="Use amber only on weekends, except during the mock closure.",
                             fragment="Use amber only on weekends", qualifiers=["only on weekends","except during the mock closure"],
                             temporal="current")

    def test_soft_prompt_and_exact_literals_candidate_only_with_trusted_date(self):
        prompt = anchor_prompt(self.anchors,self.original)
        self.assertEqual(prompt["data"]["original"], self.original)
        self.assertEqual(prompt["data"]["anchors"], self.anchors)
        def validate(**kw):
            return validate_anchor_proposals(self.anchors,self.original,[self.proposal],**kw)[0]
        candidate = validate(session_day="2034-02-01", current_decision=True,
                             required_qualifiers=["except during the mock closure"])
        self.assertEqual(candidate["when"], "2034-02-01")
        self.assertEqual(candidate["source_context"],self.original)
        self.assertEqual(candidate["qualifiers"],self.proposal["qualifiers"])
        self.assertEqual(candidate["status"],"candidate")
        self.assertTrue(candidate["review_required"])
        self.assertEqual(validate(session_day="2034-02-01")["when"],"unknown")
        self.proposal["temporal"]="historical_or_unknown"
        self.assertEqual(validate(session_day="2034-02-01",current_decision=True)["when"],"unknown")
        self.proposal["anchor"]="new.topic"
        self.assertEqual(validate()["anchor"],"new.topic")
        self.proposal["anchor"]="existing"
        self.assertEqual(validate()["anchor"],"existing")

    def test_reject_hallucinations_lost_qualifiers_fake_dates_or_authority(self):
        for changes in ({"fragment":"not the original"},{"qualifiers":["not in source"]},
                        {"qualifiers":["only on weekends"]},{"anchor":"newkey"},{"when":"2034-01-01"},
                        {"status":"ready"},{"value":"password: fixture-no-export"}):
            with self.subTest(changes=changes),self.assertRaises(Invalid):
                validate_anchor_proposals(self.anchors,self.original,[{**self.proposal,**changes}],
                                          required_qualifiers=["except during the mock closure"])
        with self.assertRaises(Invalid):
            anchor_prompt(self.anchors,"password: fixture-no-export")
        with self.assertRaises(Invalid):
            validate_anchor_proposals(self.anchors,self.original,[self.proposal],current_decision=True)


@unittest.skipUnless(which("git"), "Git required")
class PortableTests(unittest.TestCase):
    def test_installed_package_exports_trusted_adapter_and_no_default_service(self):
        root = Path(__file__).resolve().parents[1]
        server = FixtureServer()
        self.addCleanup(server.close)
        endpoint = server.base+"/v1/embeddings"
        with TemporaryDirectory() as tmp:
            external = Path(tmp).resolve()
            package = external/"memorystrata.pyz"
            subprocess.run([sys.executable,"-I",str(root/"tools"/"build_zipapp.py"),str(package)],
                           check=True,timeout=90)
            # Genuine source-external import of the reviewed module, plus a
            # whole real Git-backed Navigator/SemanticIndex integration.
            code = """
import sys
sys.path.insert(0, sys.argv[1])
from memorystrata import semantic_sqlite as m
from memorystrata.workspace import Workspace, default_config
from memorystrata.client import Client
from memorystrata.operator import operate
from memorystrata.recall import Navigator
assert m.__file__.startswith(sys.argv[1])
cfg=default_config('unit');cfg['destinations'][sys.argv[3]]='private'
w=Workspace.create(sys.argv[2],cfg)
c=Client(w,'unit')
candidate=c.call({'action':'suggest','id':'sample','anchor':'fruit','day':'2020-01-01','text':'orange trees','value':'orange trees'})
review=operate(w,'unit',{'action':'review','anchor':'fruit','when':'2020-01-01'})
result=operate(w,'unit',{'action':'decide','anchor':'fruit','when':'2020-01-01','ticket':review['ticket'],'choose':candidate['claim'],'reason':'Synthetic review.'})
assert result['status']=='recorded'
backend=m.SemanticSqliteBackend(w,c.session,'2020-01-01',m.LocalEncoder('synthetic-v1',2,'mean',lambda s:[1,0]))
assert not Navigator(w.broker).recall(c.session,'unit','2020-01-01',query='citrus',mode='question')['items']
assert backend.build(('unit','private'))
assert Navigator(w.broker,semantic=backend.index()).recall(c.session,'unit','2020-01-01',query='citrus',mode='question')['items'][0]['anchor']=='fruit'
endpoint=m.EndpointAdapter(m.EndpointConfig('openai_compatible','embedding',sys.argv[3],'fixture-model','fixture-v1',('private',),dims=2,loopback_test=True))
assert endpoint.embed('Synthetic fruit',broker=w.broker,session=c.session,scope='unit',level='private',destination=sys.argv[3],target_level='private')==(0.6,0.8)
assert m.validate_anchor_proposals({},'Synthetic fruit',[{'anchor':'fruit.color','value':'Synthetic fruit','fragment':'fruit','qualifiers':[],'temporal':'current'}])[0]['when']=='unknown'
"""
            result = subprocess.run([sys.executable,"-I","-c",code,str(package),str(external/"vault"),endpoint],
                                    cwd=external,capture_output=True,timeout=120)
            self.assertEqual(result.returncode,0,result.stderr.decode("utf-8","replace"))
            self.assertEqual(len(server.requests),1)





class FixtureServer:
    """Actual isolated loopback socket only; never an external model service."""
    def __init__(self):
        self.requests = []
        self.response = None
        self.raw_handler = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length","0")))
                owner.requests.append((self.path, dict(self.headers), body))
                if owner.raw_handler is not None:
                    owner.raw_handler(self)
                    return
                if owner.response is None:
                    status, headers, data = 200, {}, stable({"model":"fixture-model","data":[{"index":0,"embedding":[3,4]}]})
                else:
                    status, headers, data = owner.response(self.path, body)
                try:
                    self.send_response(status)
                    for name,value in headers.items():
                        self.send_header(name,value)
                    if "Content-Length" not in headers:
                        self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
        self.server.daemon_threads = True
        self.worker = Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=5)


@unittest.skipUnless(which("git"), "actual Git workspace authorization required")
class PublicUnicodeEndpointTests(unittest.TestCase):
    def test_public_to_public_same_session_exact_utf8_and_qualifiers_both_dialects(self):
        server = FixtureServer()
        self.addCleanup(server.close)
        root = Path(self.enterContext(TemporaryDirectory())) / "公开 合成%#"
        cfg = default_config("unit")
        cfg["levels"], cfg["scopes"]["unit"] = ["public"], "public"
        routes = {
            "openai_compatible": (server.base+"/v1/embeddings", server.base+"/v1/chat/completions"),
            "gemini_native": (server.base+"/v1beta/models/fixture-model:embedContent",
                              server.base+"/v1beta/models/fixture-model:generateContent"),
        }
        cfg["destinations"] = {url: "public" for urls in routes.values() for url in urls}
        w = Workspace.create(root, cfg)
        g, s = w.broker, w.issue()
        self.addCleanup(g.revoke, s)
        original = "柑橘 Cafe\u0301\n仅周末开放，检修期间除外。"
        anchors = {"fruit.color": "合成色块"}
        clauses = ["仅周末开放", "检修期间除外"]
        proposal = {"anchor": "fruit.color", "value": original, "fragment": original,
                    "qualifiers": clauses, "temporal": "current"}
        raw = json.dumps([proposal], ensure_ascii=False)
        expected = [{"anchor": "fruit.color", "value": original, "fragment": original, "qualifiers": clauses,
                     "source_context": original, "when": "2034-02-01",
                     "status": "candidate", "review_required": True}]
        self.assertEqual(s.taint, "public")
        for protocol, (embed_url, extract_url) in routes.items():
            with self.subTest(protocol=protocol):
                embedder = EndpointAdapter(EndpointConfig(protocol, "embedding", embed_url,
                                             "fixture-model", "fixture-v1", ("public",),
                                             dims=2, loopback_test=True))
                extractor = EndpointAdapter(EndpointConfig(protocol, "extraction", extract_url,
                                             "fixture-model", "fixture-v1", ("public",),
                                             loopback_test=True))
                if protocol == "openai_compatible":
                    embedded = {"model": "fixture-model", "data": [{"index": 0, "embedding": [3, 4]}]}
                    extracted = {"choices": [{"message": {"content": raw}, "finish_reason": "stop"}]}
                    expected_embedding = {"model": "fixture-model", "input": original}
                else:
                    embedded = {"embedding": {"values": [3, 4]}}
                    extracted = {"candidates": [{"content": {"parts": [{"text": raw}]}, "finishReason": "STOP"}]}
                    expected_embedding = {"model": "models/fixture-model", "content": {"parts": [{"text": original}]}}
                server.response = lambda *a, data=embedded: (200, {}, stable(data))
                common = dict(broker=g, session=s, scope="unit", level="public", target_level="public")
                with patch.object(g, "release", wraps=g.release) as permit:
                    self.assertEqual(embedder.embed(original, destination=embed_url, **common), (0.6, 0.8))
                    sent = server.requests[-1][2]
                    self.assertEqual(json.loads(sent.decode("utf-8")), expected_embedding)
                    self.assertEqual(sent, embedder.embedding_payload(original))
                    self.assertIn("Cafe\u0301".encode("utf-8"), sent)
                    self.assertIn("仅周末开放".encode("utf-8"), sent)
                    self.assertEqual(permit.call_count, 1)
                    self.assertEqual(permit.call_args.args, (s, "unit", "semantic-embedding",
                                                            embed_url, "public", sent.decode("utf-8")))
                    self.assertIsNone(permit.call_args.kwargs["approval"])
                    server.response = lambda *a, data=extracted: (200, {}, stable(data))
                    self.assertEqual(extractor.extract(anchors, original, destination=extract_url, **common,
                                         session_day="2034-02-01", current_decision=True,
                                         required_qualifiers=clauses), expected)
                    data = server.requests[-1][2]
                    self.assertEqual(data, extractor.extraction_payload(anchors, original))
                    self.assertIn("Cafe\u0301".encode("utf-8"), data)
                    self.assertIn("检修期间除外".encode("utf-8"), data)
                    decoded = json.loads(data.decode("utf-8"))
                    user_text = (decoded["messages"][1]["content"] if protocol == "openai_compatible"
                                 else decoded["contents"][0]["parts"][0]["text"])
                    self.assertEqual(json.loads(user_text), {"anchors": anchors, "original": original})
                    self.assertEqual(permit.call_count, 2)
                    self.assertEqual(permit.call_args.args, (s, "unit", "semantic-extraction",
                                                            extract_url, "public", data.decode("utf-8")))
                    self.assertIsNone(permit.call_args.kwargs["approval"])
                self.assertEqual(s.taint, "public")
        self.assertEqual(len(server.requests), 4)
        self.assertTrue(all("Authorization" not in headers and "x-goog-api-key" not in headers
                            for _, headers, _ in server.requests))
        # A candidate is not a ledger mutation or a new approval/authority.
        self.assertEqual(g.stores["public"].read().version, 0)
        self.assertEqual(g.audit, {})


@unittest.skipUnless(which("git"), "actual Git workspace authorization required")
class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.server = FixtureServer()
        self.addCleanup(self.server.close)
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.embed_url = self.server.base+"/v1/embeddings"
        self.chat_url = self.server.base+"/v1/chat/completions"
        self.gemini_embed = self.server.base+"/v1beta/models/fixture-model:embedContent"
        self.gemini_chat = self.server.base+"/v1beta/models/fixture-model:generateContent"
        self.lower_url = self.server.base+"/lower-test"
        self.redirect_url = self.server.base+"/unexpected-target"
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["destinations"] = {url:"private" for url in (self.embed_url,self.chat_url,self.gemini_embed,self.gemini_chat)}
        cfg["destinations"][self.lower_url] = "public"
        cfg["destinations"][self.redirect_url] = "private"
        self.w = Workspace.create(folder/"vault", cfg)
        self.g = self.w.broker
        self.s = self.w.issue()
        self.addCleanup(self.g.revoke,self.s)

    def adapter(self, *, protocol="openai_compatible", operation="embedding", url=None, **kwargs):
        config = EndpointConfig(protocol,operation,url or self.embed_url,"fixture-model","fixture-v1",("private",),
                                dims=2 if operation=="embedding" else None, loopback_test=True, **kwargs)
        return EndpointAdapter(config)

    def args(self, destination=None, **kw):
        return {"broker":self.g,"session":self.s,"scope":"unit","level":"private",
                "destination":destination or self.embed_url,"target_level":"private",**kw}

    def test_actual_openai_and_gemini_embedding_shapes_final_bytes_and_identity(self):
        self.server.response = lambda *args:(200,{},stable({"model":"fixture-model","data":[{"index":0,"embedding":[3,4]}]}))
        endpoint = self.adapter()
        with patch.object(self.g,"release",wraps=self.g.release) as permit:
            result = endpoint.embed("Synthetic orange trees",**self.args())
            self.assertEqual(result,(0.6,0.8))
            self.assertEqual(permit.call_count,1)
            sent = self.server.requests[0][2]
            self.assertEqual(sent,endpoint.embedding_payload("Synthetic orange trees"))
            self.assertEqual(permit.call_args.args[5].encode(),sent)
        self.assertEqual(json.loads(sent), {"model":"fixture-model","input":"Synthetic orange trees"})
        self.assertNotIn("Authorization",self.server.requests[0][1])
        self.server.response = lambda *args:(200,{},stable({"embedding":{"values":[0,2]}}))
        gemini = self.adapter(protocol="gemini_native",url=self.gemini_embed)
        self.assertEqual(gemini.embed("Synthetic fruit",**self.args(self.gemini_embed)),(0.0,1.0))
        self.assertEqual(json.loads(self.server.requests[-1][2]),
                         {"model":"models/fixture-model","content":{"parts":[{"text":"Synthetic fruit"}]}})
        self.assertNotEqual(endpoint._config.identity,gemini._config.identity)
        self.assertEqual(len(self.server.requests),2)

    def test_actual_both_extraction_dialects_candidate_only_and_exact_qualifiers(self):
        original = "Use amber only on weekends, except during the mock closure."
        anchors = {"project.channel":"Fictional decision"}
        proposal = {"anchor":"project.channel","fragment":"Use amber only on weekends",
                    "value":original,"qualifiers":["only on weekends","except during the mock closure"],
                    "temporal":"current"}
        raw = json.dumps([proposal])
        self.server.response = lambda *a:(200,{},stable({"choices":[{"message":{"content":raw},"finish_reason":"stop"}]}))
        endpoint = self.adapter(operation="extraction",url=self.chat_url)
        result = endpoint.extract(anchors,original,**self.args(self.chat_url),session_day="2034-02-01",
                                  current_decision=True,required_qualifiers=["except during the mock closure"])
        self.assertEqual(result[0]["when"],"2034-02-01")
        self.assertEqual(result[0]["status"],"candidate")
        sent = self.server.requests[-1][2]
        self.assertEqual(sent,endpoint.extraction_payload(anchors,original))
        messages = json.loads(sent)["messages"]
        self.assertNotIn(original,messages[0]["content"])
        self.assertEqual(json.loads(messages[1]["content"])["original"],original)
        self.server.response = lambda *a:(200,{},stable({"candidates":[{"content":{"parts":[{"text":raw}]},"finishReason":"STOP"}]}))
        gemini = self.adapter(protocol="gemini_native",operation="extraction",url=self.gemini_chat)
        result = gemini.extract(anchors,original,**self.args(self.gemini_chat),session_day="2034-02-01")
        self.assertEqual(result[0]["when"],"unknown")
        self.assertEqual(result[0]["qualifiers"],proposal["qualifiers"])
        self.assertEqual(result[0]["source_context"],original)
        self.assertEqual(json.loads(json.loads(self.server.requests[-1][2])["contents"][0]["parts"][0]["text"])["original"],original)
        before = len(self.server.requests)
        self.assertIsNone(gemini.extract(anchors,original,**self.args(self.gemini_chat),current_decision=True))
        self.assertEqual(len(self.server.requests),before)
        hallucination = json.dumps([{**proposal,"fragment":"not in the original"}])
        self.server.response = lambda *a:(200,{},stable({"candidates":[{"content":{"parts":[{"text":hallucination}]}}]}))
        self.assertIsNone(gemini.extract(anchors,original,**self.args(self.gemini_chat)))

    def test_disallowed_level_taint_secret_destination_and_stale_session_zero_network(self):
        a = self.adapter()
        high = self.g.issue(Profile("synthetic","fixture","host",("unit",),clearance="sensitive",
                                    model_limit="sensitive",environment_limit="sensitive"))
        self.g.authorize(high,"unit","sensitive",allow=True)
        with patch("memorystrata.semantic_sqlite.http.client.HTTPConnection",
                   side_effect=AssertionError("must not even connect")) as no_connect:
            self.assertIsNone(a.embed("Fictional upper data",**self.args(session=high,level="sensitive")))
            special = a.embedding_payload("Fictional upper data")
            approval = self.g.approve(high,"unit","semantic-embedding",self.embed_url,"private",special.decode(),ttl=60)
            self.assertIsNone(a.embed("Fictional upper data",**self.args(session=high,level="sensitive"),approval=approval))
            self.assertNotIn(approval,self.g.audit)
            self.assertIsNone(a.embed("Fictional upper data",**self.args(session=high,level="private"),
                                      credential="not-a-real-key"))
            high.taint="sensitive"  # controlled fixture source taint
            self.assertIsNone(a.embed("Fictional lower label",**self.args(session=high,level="public")))
            self.assertIsNone(a.embed("password: simulated-fixture",**self.args()))
            self.assertIsNone(a.embed("patient_id: fictional",**self.args()))
            self.assertIsNone(a.embed("Synthetic note",**self.args(self.redirect_url)))
            self.assertIsNone(a.embed("Synthetic note",**self.args(target_level="public")))
            self.assertIsNone(a.embed("Synthetic note",**self.args(scope="no-scope")))
            with patch.object(self.g,"release",return_value={"status":"permitted","sha256":"0"*64}):
                self.assertIsNone(a.embed("Synthetic note",**self.args()))
            self.assertTrue(Workspace(self.w.root).rotate_context("unit"))
            self.assertIsNone(a.embed("Synthetic note",**self.args()))
            self.assertFalse(no_connect.called)
        self.assertEqual(self.server.requests,[])

    def test_default_public_network_disallowed_and_http_host_not_literal_loopback(self):
        cfg = EndpointConfig("openai_compatible","embedding","https://example.invalid/v1/embeddings",
                             "fixture-model","fixture-v1",("private",),dims=2)
        with patch("memorystrata.semantic_sqlite.http.client.HTTPSConnection",
                   side_effect=AssertionError("no public requests")) as denied:
            self.assertIsNone(EndpointAdapter(cfg).embed("Synthetic",**self.args(cfg.url)))
            self.assertFalse(denied.called)
        for bad in ("http://example.invalid/embeddings","http://localhost:12345/embeddings",
                    "http://127.0.0.2:12345/embeddings","http://127.0.0.1:12345/embeddings?token=fixture",
                    "http://fixture@127.0.0.1:12345/embeddings"):
            with self.subTest(url=bad),self.assertRaises(Invalid):
                EndpointConfig("openai_compatible","embedding",bad,"fixture-model","fixture-v1",("private",),
                               dims=2,loopback_test=True)
        self.assertEqual(self.server.requests,[])

    def test_actual_single_use_approval_for_exact_bytes_not_implicit_lowering(self):
        a = self.adapter(url=self.lower_url)
        args = self.args(self.lower_url,target_level="public")
        self.assertIsNone(a.embed("Synthetic",**args))
        body = a.embedding_payload("Synthetic")
        approval = self.g.approve(self.s,"unit","semantic-embedding",self.lower_url,"public",
                                  body.decode("utf-8"),ttl=60)
        self.assertIsNone(a.embed("Different synthetic",**args,approval=approval))
        self.assertEqual(self.server.requests,[])
        self.assertEqual(a.embed("Synthetic",**args,approval=approval),(0.6,0.8))
        self.assertEqual(self.g.audit[approval],{"digest":sha(body),"status":"consumed"})
        self.assertIsNone(a.embed("Synthetic",**args,approval=approval))
        self.assertEqual(len(self.server.requests),1)

    def test_no_redirect_retry_oversized_bad_schema_or_timeout(self):
        a = self.adapter()
        self.server.response = lambda *args:(302,{"Location":self.redirect_url},b"")
        self.assertIsNone(a.embed("Synthetic",**self.args()))
        self.assertEqual([r[0] for r in self.server.requests],["/v1/embeddings"])
        strict = self.adapter(max_response_bytes=64)
        self.server.response = lambda *a:(200,{},b"x"*100)
        self.assertIsNone(strict.embed("Synthetic",**self.args()))
        for payload in (b'{"model":"wrong","data":[{"embedding":[1,0]}]}',
                        b'{"data":[{"embedding":[1]}]}',
                        b'{"data":[{"index":1,"embedding":[1,0]}]}',
                        b'{"data":[{"embedding":[1,NaN]}]}',
                        b'{"data":[],"data":[{"embedding":[1,0]}]}'):
            self.server.response=lambda *a, p=payload:(200,{},p)
            self.assertIsNone(a.embed("Synthetic",**self.args()))
        def slow(*_):
            sleep(1.0)
            return 200,{},stable({"data":[{"embedding":[1,0]}]})
        self.server.response = slow
        fast = self.adapter(timeout=.5)
        self.assertIsNone(fast.embed("Synthetic",**self.args()))
        self.assertEqual(len(self.server.requests),8)
        self.assertTrue(all(path=="/v1/embeddings" for path,_,_ in self.server.requests))


    def test_slow_response_headers_cannot_keep_the_authorized_broker_lock_past_deadline(self):
        began, completed_headers, finished = Event(), Event(), Event()
        sent = []
        def trickle(handler):
            try:
                handler.connection.sendall(b"HTTP/1.1 200 OK\r\nX-Fixture-Slow: ")
                began.set()
                # Every fragment arrives within the old 1s per-socket
                # timeout, but completing the actual header takes 3 s.
                for _ in range(20):
                    sleep(.15)
                    handler.connection.sendall(b"x")
                    sent.append(1)
                payload = b'{"data":[{"embedding":[1,0]}]}'
                handler.connection.sendall(b"\r\nContent-Length: "+str(len(payload)).encode()+b"\r\n\r\n"+payload)
                completed_headers.set()
            except OSError:
                pass
            finally:
                finished.set()

        self.server.raw_handler = trickle
        fast = self.adapter(timeout=1.0)
        self.assertIsNone(fast.embed("Synthetic slow response",**self.args()))
        self.assertTrue(began.is_set(), "the fake service did not receive the request")
        self.assertLess(len(sent),20,"waited for the whole slow HTTP header")
        self.assertFalse(completed_headers.is_set(), "waited for the whole slow HTTP header")
        self.assertTrue(finished.wait(5), "the private connection was not closed")
        self.assertEqual(len(self.server.requests),1)
        # A timed-out socket is never reused, and the independent Broker
        # remains alive and able to authorize a fresh explicit request.
        self.server.raw_handler = None
        self.assertEqual(fast.embed("Synthetic fresh request",**self.args()),(0.6,0.8))
        self.assertEqual(len(self.server.requests),2)



@unittest.skipUnless(which("git"), "requires Git")
class ControlledSemanticProjectionTests(unittest.TestCase):
    def test_logical_local_binding_is_not_encoder_or_cache_route(self):
        from test_security_local_bound import WorkspaceLocalBinding
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", WorkspaceLocalBinding().config(), device_id="node-fixture")
        s = w._issue_local_bound("local", "unit")
        def no_encode(value):
            self.fail("unknown controlled encoder route must not be invoked")
        backend = SemanticSqliteBackend(w, s, DAY, LocalEncoder("fixture-local", 2, "mean", no_encode))
        self.assertFalse(backend.build(PART))
        with self.assertRaises(Invalid):
            backend.open(PART)
        self.assertEqual(list((w.root/"cache").iterdir()), [])
        self.assertEqual(w.broker.stores["private"].read().version, 0)


if __name__ == "__main__":
    unittest.main()
