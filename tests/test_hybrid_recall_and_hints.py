"""Channel 1 and hybrid navigation use synthetic data and an in-process vector fixture."""
from dataclasses import replace
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.journal import stable
from memorystrata.operator import operate
from memorystrata.recall import Navigator, SemanticIndex, fold
from memorystrata.workspace import Workspace, default_config
from test_client import request
from test_journal import DAY, receipt
from test_recall import key


class VectorFixture:
    """Immutable two-dimensional documents; a local dot product, no model."""
    def __init__(self):
        self.calls = []
        self.docs = {"alpha": (0, 1), "beta": (1, 1), "gamma": (2, 0)}
        self.header = None
        self.offline = False

    def open(self, partition):
        if self.offline:
            raise OSError("unavailable")
        return self

    def search(self, query, eligible):
        self.calls.append(eligible)
        q = (1, 0) if query == "orchard" else (0, 0)
        scores = {k: sum(a*b for a, b in zip(q, self.docs[k])) for k in eligible if k in self.docs}
        return sorted((k for k in scores if scores[k] > 0), key=lambda k: (-scores[k], k))


@unittest.skipUnless(which("git"), "requires Git")
class HybridTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["scopes"]["neighbor"] = "private"
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True  # isolated synthetic host, reader remains private
        self.w = Workspace.create(root/"synthetic", cfg)
        self.c = Client(self.w, "unit")
        self.store = self.w.broker.stores["private"]

    def recall(self, text="orchard", **kwargs):
        return self.c.call({"action": "recall", "day": DAY, "query": text, "mode": "question", **kwargs})

    def vectors(self):
        values = {"alpha": "orchard east", "beta": "orchard west", "gamma": "citrus grove"}
        self.store.commit(sum((key(k, v) for k, v in values.items()), []))
        backend = VectorFixture()
        idx = SemanticIndex(backend, "synthetic-v1", 2, "mean")
        _, stamp = self.w.broker._snapshot()
        words = {k: fold(k+"\n"+v) for k, v in values.items()}
        backend.header = idx.header(stamp["private"], ("unit", "private"), DAY, self.w.policy, words)
        self.c.nav = Navigator(self.w.broker, semantic=idx)
        return backend

    def propose(self, uid="fixture", anchor="demo.venue",
                value="Orchard Hall on weekends only, except during repairs."):
        return self.c.call({"action": "suggest", "id": uid, "anchor": anchor, "day": DAY,
                            "value": value, "text": "Synthetic note: "+value})

    def test_rrf_unifies_distinct_ids_but_preserves_required(self):
        vec = self.vectors()
        out = self.recall()
        self.assertEqual([(r["anchor"], r["match"]) for r in out["items"]],
                         [("beta", "hybrid"), ("alpha", "literal"), ("gamma", "semantic")])
        self.assertEqual(vec.calls, [frozenset(("alpha", "beta", "gamma"))])
        self.assertEqual(self.recall(required=["gamma"], lines=1)["items"][0]["anchor"], "gamma")
        self.assertNotIn("candidate_hints", out)
        # Exact/literal calls never consult the plugin.
        prior = len(vec.calls)
        self.assertEqual([r["anchor"] for r in self.recall(mode="literal")["items"]], ["alpha", "beta"])
        self.assertEqual(len(vec.calls), prior)

    def test_identity_or_unavailable_falls_back_byte_for_byte(self):
        vec = self.vectors()
        base = vec.header
        vec.offline = True
        expected = self.recall()
        legacy = Client(self.w, "unit").call({"action": "recall", "query": "orchard", "day": DAY, "mode": "question"})
        self.assertEqual(stable(expected), stable(legacy))
        vec.offline = False
        for patch in ({"source_version": "obsolete"}, {"partition": ("neighbor", "private")},
                      {"model": "another"}, {"dims": 3}, {"pooling": "sum"}, {"view": "stale"},
                      {"tokenizer": "nfkc-casefold-han2-ascii-v1"}, {"tokenizer": "different"}):
            with self.subTest(patch=patch):
                vec.header = replace(base, **patch)
                self.assertEqual(stable(self.recall()), stable(legacy))
        self.assertFalse(vec.calls)
        vec.header = base
        vec.search = lambda *_: [123]   # corrupt postings do not hide lexical matches
        self.assertEqual(self.recall(), legacy)

    def test_new_publication_invalidates_vector_and_tainted_session_skips_lower_view(self):
        vec = self.vectors()
        self.store.commit(receipt("unrelated", "A", anchor="fixture", day=2))
        self.assertEqual([r["match"] for r in self.recall()["items"]], ["literal", "literal"])
        self.assertFalse(vec.calls)
        self.c.session.taint = "sensitive"
        self.assertEqual(self.recall()["items"][0]["match"], "literal")
        self.assertFalse(vec.calls)

    def test_hints_are_separate_untrusted_whole_and_budgeted(self):
        candidate = self.propose()
        self.assertEqual(candidate["status"], "assessed")
        before = self.recall()
        self.assertEqual(before, {"status": "selected", "items": [], "truncated": False, "bytes": 2})
        self.assertEqual(stable(before), stable(self.recall(include_hints=False)))
        out = self.recall(include_hints=True)
        self.assertEqual(out["items"], [])
        self.assertIn("不可作为已采信事实", out["candidate_hints_notice"])
        self.assertEqual(out["candidate_hints"], [{"intake_id": candidate["receipt"],
            "summary": "demo.venue（2032-01-01）：Orchard Hall on weekends only, except during repairs."}])
        self.assertNotIn("Synthetic note", str(out))
        self.assertEqual(self.c.session.taint, "private")
        self.assertEqual(self.c.call({"action":"read", "day":DAY, "anchor":"demo.venue"})["status"], "absent")
        for query in ("", "Can I?", "unrelated hall renovation"):
            self.assertEqual(self.recall(query, mode="literal", include_hints=True)["candidate_hints"], [])
        self.assertEqual(self.recall(budget=24, include_hints=True)["candidate_hints"], [])
        for value in (0, 1, "true", None):
            self.assertEqual(self.recall(include_hints=value), {"status": "denied"})

    def test_scopes_levels_and_receipt_visibility_apply_before_disclosure(self):
        mine = self.propose()
        # Adds identical anchors in another scope and a separate protected partition.
        other = receipt("neighbor-only", "orchard neighbor", anchor="demo.remote")
        for e in other:
            e["scope"] = "neighbor"
        self.store.commit(other + receipt("foreign-author", "orchard foreign", anchor="other"))
        self.w.broker.stores["sensitive"].commit(receipt("protected", "orchard sensitive", anchor="demo.high"))
        out = self.recall(include_hints=True)
        self.assertEqual([h["intake_id"] for h in out["candidate_hints"]], [mine["receipt"]])
        for token in ("neighbor", "foreign", "protected", "demo.high", "demo.remote"):
            self.assertNotIn(token, str(out))
        self.w.broker.stores["sensitive"].commit(receipt("dependency", "restricted", anchor="demo.venue"))
        self.assertEqual(self.recall(include_hints=True)["candidate_hints"], [])
        self.assertEqual(self.recall(required=["demo.venue"], include_hints=True),
                         {"status": "permission_required", "required_level": "sensitive"})

    def test_candidates_retire_after_owner_decides_and_are_not_layer_one_items(self):
        first = self.propose()
        admin = lambda action, **kw: operate(self.w, "unit", dict(action=action, **kw))
        review = admin("review", anchor="demo.venue", when=DAY)
        self.assertEqual(admin("decide", anchor="demo.venue", when=DAY, ticket=review["ticket"],
                               choose=None, reason="synthetic decision")["status"], "recorded")
        self.assertEqual(self.recall(include_hints=True)["candidate_hints"], [])
        self.assertNotIn(first["receipt"], str(self.c.call({"action": "start", "day": DAY})))

    def test_visible_processor_scope_does_not_expose_owner_reserved_candidate(self):
        admin = lambda action, **kw: operate(self.w, "unit", dict(action=action, **kw))
        receipt_id = "owner-note"
        result = admin("owner-intake-capture", id=receipt_id, anchor="demo.venue",
                       source="Only the orchard during the mock trial.", value="Only the orchard",
                       rationale="Synthetic editing")
        self.assertEqual(result["status"], "owner_review_pending")
        view = admin("owner-intake-view", receipt=receipt_id)
        admin("owner-intake-review", receipt=receipt_id, choice="nominate",
              ticket=view["ticket"], reason="Synthetic owner review")
        # The nomination created a real candidate, not an empty test fixture.
        self.assertTrue(any(r["receipt"] == receipt_id for r in self.store.read().claims.values()))
        self.assertEqual(self.recall(include_hints=True)["candidate_hints"], [])
        self.assertNotIn(receipt_id, str(self.recall(include_hints=True)))

    def test_unrelated_future_expired_and_oversized_candidates_are_not_hints(self):
        self.propose("too-long", "long-note", "orchard " * 90 + "except during repairs")
        for uid, start, end in [("future", "2033-01-01", None),
                                 ("expired", "2021-01-01", "2031-01-01")]:
            events = receipt(uid, "orchard in mock room", anchor=uid, when=start)
            events[0]["data"]["origin"] = self.c.session.profile.actor
            if end:
                events[1]["data"]["claims"][0]["until"] = end
            self.store.commit(events)
        self.assertEqual(self.recall(include_hints=True)["candidate_hints"], [])

    def test_real_stdio_mcp_entry_and_fresh_client(self):
        candidate = self.propose()
        messages = [request(1, "initialize", protocolVersion="2025-11-25"),
                    {"jsonrpc":"2.0","method":"notifications/initialized"}, request(2, "tools/list")]
        for i, options in enumerate(({}, {"include_hints":True}), 3):
            messages.append(request(i, "tools/call", name="memory_recall",
                                    arguments={"day":DAY,"query":"orchard","mode":"question", **options}))
        result = subprocess.run([sys.executable, "-B", "-m", "memorystrata", "project", "mcp",
                                 "--home", self.w.root, "--scope", "unit"], check=True, timeout=60,
                                input=b"".join(stable(m)+b"\n" for m in messages), capture_output=True)
        resp = [json.loads(s)["result"] for s in result.stdout.splitlines()]
        schema = next(t["inputSchema"] for t in resp[1]["tools"] if t["name"] == "memory_recall")
        self.assertEqual(schema["properties"]["include_hints"], {"type": "boolean", "default": False})
        self.assertNotIn("include_hints", schema["required"])
        plain, enabled = [json.loads(x["content"][0]["text"]) for x in resp[2:]]
        self.assertEqual(plain["items"], enabled["items"])
        self.assertNotIn("candidate_hints", plain)
        self.assertEqual(enabled["candidate_hints"][0]["intake_id"], candidate["receipt"])
