"""Executable compatibility vectors for the published synthetic preview contract."""
import base64
from contextlib import closing
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from shutil import which
import sqlite3
import tempfile
import unittest

from memorystrata import git_bridge, storage
from memorystrata.ledger import package, replay, unpackage
from memorystrata.wire import FORMAT, Invalid, Reuse, Stale, decode, digest, encode, sha

# Do not use json.loads here: the input contains valid opaque numeric lexemes
# outside IEEE-754 precision and spellings that must not be normalized.
EXTENSION_INPUT = (
    b'{"z-note":[true,null,"kept"],"a-future":{"z-counter":900719925474099312345,'
    b'"a-value":[1e+02,-0,2.50],"middle":{"second":2,"first":1}}}'
)
EXTENSION_EXPECTED = (
    b'{"a-future":{"z-counter":900719925474099312345,"a-value":[1e+02,-0,2.50],'
    b'"middle":{"second":2,"first":1}},"z-note":[true,null,"kept"]}'
)
BODY = "公开合成示例 β\r\n---\r\n\r\n保持末尾的空格  "
RAW = b"\x00\xffSynthetic attachment\r\n"
SYNTHETIC_VECTOR_SHA = "b68fda2339bb51e39a22b5b6d0a200e71b40074578b2559f85c924c6d802862a"
CONTRACT_SHA = "d15c5579587e0452a81d4e0db95b091bde279892cfc3f6c124b8e1c8ac1ce606"
LANDING = {"scope": "release", "anchor": "release.channel", "valid_at": "2034-04-06"}


def time(day):
    return f"2034-04-{day:02d}T12:00:00Z"


def source(rid, seq, at):
    return {
        "receipt_id": rid, "seq": seq, "origin": "synthetic", "edition": f"edition-{seq}",
        "issued": "unknown", "received": at, "sha256": sha(RAW),
        "bytes": base64.b64encode(RAW).decode("ascii"),
    }


def evidence(rid, direction="for"):
    return {
        "source": rid, "fragment": "line 1", "event_group": "shared-origin",
        "direction": direction, "grade": "demo-label",
    }


def record(rid, scope, anchor, effective, status, published, **fields):
    return {
        "id": rid, "revision": 1, "kind": "state", "level": "private",
        "scope": scope, "anchor": anchor, "valid_from": effective, "timezone": "UTC",
        "status": status, "confidence": 0.25, "created_at": published, "updated_at": published,
        "author": "synthetic", "evidence": [evidence("r-first")], "body": "Synthetic only.",
        **fields,
    }


def operation(n, at, **fields):
    return {
        "operation_id": f"contract-{n}", "base": n - 1, "level": "private",
        "published_at": at, "policy": "preview-v1",
        **fields,
    }


def decision(r, at):
    return {
        "id": r["decision"], "target": {"id": r["id"], "revision": r["revision"]},
        "reviewed": [e["source"] for e in r["evidence"]],
        "reviewer": "synthetic-reviewer", "at": at, "reason": "Synthetic evidence deliberately reviewed.",
    }


def operations():
    first, late, disputed, corrected = [time(d) for d in (2, 5, 8, 9)]
    before = record("baseline", "release", "release.channel", "2034-04-01", "accepted", first, value="A")
    cross = record("other", "tools", "tools.mode", "2034-04-01", "accepted", first, value="original")
    draft = record(
        "mode", "release", "release.channel", "unknown", "candidate", first, value="B", confidence=None,
        extensions=decode(EXTENSION_INPUT), body=BODY, links=[{"id": "other", "revision": 1}],
    )
    accepted = {
        **draft, "revision": 2, "valid_from": "2034-04-03", "status": "accepted",
        "updated_at": late, "decision": "review-2", "confidence": 0.125,
        "evidence": [evidence("r-repeat")],
    }
    held = {
        **accepted, "revision": 3, "status": "disputed", "updated_at": disputed,
        "decision": "review-3", "evidence": [evidence("r-repeat"), evidence("r-first", "against")],
    }
    stop = record("stop", "release", "release.channel", "2034-04-07", "accepted", disputed, kind="stop")
    cross_2 = {**cross, "revision": 2, "updated_at": disputed, "value": "revised"}
    withdrawn = {
        **held, "revision": 4, "status": "retracted", "updated_at": corrected,
        "decision": "review-4",
    }
    return [
        operation(1, first, sources=[source("r-first", 1, first)], scan_to=1, records=[before, cross, draft]),
        operation(2, late, sources=[source("r-repeat", 2, late)], scan_to=2, records=[accepted],
                  decisions=[decision(accepted, late)]),
        operation(3, disputed, records=[held, stop, cross_2], decisions=[decision(held, disputed)]),
        operation(4, corrected, records=[withdrawn], decisions=[decision(withdrawn, corrected)]),
    ]


class PreviewV1Contract(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "contract # 云.sqlite"
        self.ops = operations()

    def snapshot(self, n=4):
        return storage.from_operations(self.ops[:n])

    def create(self, n=4):
        storage.initialize(self.db)
        for m in self.ops[:n]:
            storage.commit(self.db, m)

    def test_current_synthetic_vector_survives_native_restore(self):
        # This is the checked-in synthetic fixture, not regenerated
        # using current writer code. Transport whitespace may differ.
        raw = files("memorystrata").joinpath("data/late-v3.json").read_bytes()
        self.assertEqual(storage.restore(self.db, raw), {"published": 3, "level": "private"})
        portable = storage.export(self.db)
        self.assertEqual(sha(portable), SYNTHETIC_VECTOR_SHA)
        self.assertEqual(unpackage(portable)["format"], FORMAT)
        self.assertEqual(portable, package(unpackage(raw)))

    def test_revisions_knowledge_and_real_stop_are_distinct(self):
        self.create()
        s, live = storage.load(self.db)
        self.assertEqual(sha(storage.export(self.db)), CONTRACT_SHA)
        expected = [
            (1, "ready", "A"),
            (2, "ready", "B"),
            (3, "disputed", None),
            (4, "ready", "A"),
        ]
        for v, status, value in expected:
            with self.subTest(version=v):
                world = replay(s, version=v)
                query = world.query(**LANDING)
                self.assertEqual((query["status"], query.get("value")), (status, value))
                if status == "disputed":
                    self.assertNotIn("value", query)
                    self.assertEqual(query["records"], [{"id": "mode", "revision": 3}])
        current_gap = live.query(**{**LANDING, "valid_at": "2034-04-07"})
        self.assertEqual(current_gap["status"], "absent")
        self.assertEqual(current_gap["from"], "2034-04-07")
        self.assertEqual(current_gap["records"], [{"id": "stop", "revision": 1}])
        self.assertEqual(replay(s, known_at=time(4)).query(**LANDING)["value"], "A")
        self.assertEqual(replay(s, known_at=time(5)).query(**LANDING)["value"], "B")
        self.assertEqual(live.evidence("mode", 1)["record"]["status"], "candidate")
        self.assertIsNone(live.evidence("mode", 1)["record"]["confidence"])
        reviewed = live.evidence("mode", 2)
        self.assertEqual(reviewed["record"]["confidence"], 0.125)
        self.assertEqual(reviewed["decision"]["target"], {"id": "mode", "revision": 2})
        self.assertEqual(reviewed["decision"]["reviewed"], ["r-repeat"])
        self.assertNotIn("bytes", reviewed["receipts"][0])
        self.assertEqual(live.evidence("mode", 4)["record"]["status"], "retracted")

    @unittest.skipUnless(which("git"), "Git required for optional bridge conformance")
    def test_exact_opaque_fields_and_physical_granularity_across_adapters(self):
        self.create()
        bundle = storage.export(self.db)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM metadata").fetchone(), (1,))
            self.assertEqual(conn.execute("SELECT count(*) FROM operations").fetchone(), (4,))

        git1, git2 = self.root / "out.git", self.root / "return.git"
        again = self.root / "restored.sqlite"
        commit = git_bridge.import_git(git1, bundle)
        paths = set(git_bridge._git(git1, "ls-tree", "-r", "--name-only", commit).decode().splitlines())
        self.assertEqual(paths, {
            "manifest/header.json", *(f"manifest/{v:06}.json" for v in range(1, 5)),
            "raw/r-first.json", "raw/r-repeat.json", f"objects/{sha(RAW)}.bin",
            "scopes/release/facts/baseline/r000001.md", "scopes/release/facts/stop/r000001.md",
            "scopes/release/inbox/mode/r000001.md",
            *(f"scopes/release/facts/mode/r{v:06}.md" for v in range(2, 5)),
            "scopes/tools/facts/other/r000001.md", "scopes/tools/facts/other/r000002.md",
            *(f"decisions/review-{v}.json" for v in range(2, 5)),
        })
        md = git_bridge._git(git1, "show", f"{commit}:scopes/release/facts/mode/r000004.md")
        header, delim, body = md[4:].partition(b"\n---\n")
        self.assertEqual((md[:4], delim, body), (b"---\n", b"\n---\n", BODY.encode()))
        self.assertEqual(encode(decode(header)["extensions"]), EXTENSION_EXPECTED)
        self.assertEqual(git_bridge._git(git1, "show", f"{commit}:objects/{sha(RAW)}.bin"), RAW)

        storage.restore(again, git_bridge.export_git(git1))
        git_bridge.import_git(git2, storage.export(again))
        self.assertEqual(git_bridge.export_git(git2), bundle)
        _, p = storage.load(again)
        self.assertEqual(p.latest["other"]["revision"], 2)
        self.assertEqual(p.evidence("mode", 4)["record"]["links"], [{"id": "other", "revision": 1}])
        self.assertEqual(p.evidence("other", 1)["record"]["value"], "original")
        self.assertNotEqual(p.sources["r-first"]["seq"], p.sources["r-repeat"]["seq"])
        self.assertEqual(p.sources["r-first"]["bytes"], p.sources["r-repeat"]["bytes"])
        self.assertEqual(p.evidence("mode", 2)["decision"]["reviewed"], ["r-repeat"])
        ack = storage.commit(again, self.ops[1])
        self.assertEqual(ack, self.snapshot(2)["history"][-1]["receipt"])
        self.assertEqual(storage.export(again), bundle)

    def test_mutation_invariants_reject_without_changing_published_bytes(self):
        self.create(1)
        before = storage.export(self.db)
        cases = [
            ("unrecognized record field", lambda m: m["records"][0].update(future_core="not opaque")),
            ("invalid record status", lambda m: m["records"][0].update(status="mystery")),
            ("invalid revision lineage", lambda m: m["records"][0].update(revision=5)),
            ("invalid revision lineage", lambda m: m["records"][0].update(scope="tools")),
            ("invalid or missing effective date", lambda m: m["records"][0].update(valid_from="unknown")),
            ("record identity, author, body, level or publication", lambda m: m["records"][0].pop("body")),
            ("invalid or unavailable evidence", lambda m: m["records"][0]["evidence"][0].update(source="r-missing")),
            ("decision target mismatch", lambda m: m["decisions"][0]["target"].update(revision=3)),
            ("missing pinned record", lambda m: m["records"][0]["links"][0].update(revision=7)),
            ("operation identity or partition", lambda m: m.update(level="sensitive")),
            ("record identity, author, body, level or publication", lambda m: m["records"][0].update(level="sensitive")),
        ]
        for reason, edit in cases:
            with self.subTest(reason=reason):
                op = deepcopy(self.ops[1])
                edit(op)
                with self.assertRaisesRegex(Invalid, reason):
                    storage.commit(self.db, op)
                self.assertEqual(storage.export(self.db), before)
        # Prove the unmodified operation would have committed on this base.
        self.assertEqual(storage.commit(self.db, self.ops[1])["version"], 2)

    def test_reserved_old_and_unknown_project_policy_do_not_fall_back_to_generic(self):
        self.create(1)
        before = storage.export(self.db)
        for policy in ("project-v1", "project-next", "project-"):
            mutation = {**self.ops[1], "policy": policy}
            with self.subTest(policy=policy), self.assertRaisesRegex(Invalid, "unknown project policy"):
                storage.commit(self.db, mutation)
            self.assertEqual(before, storage.export(self.db))

    def test_reviewed_replacement_stale_reuse_and_illegal_first_revision(self):
        self.create(2)
        before = storage.export(self.db)
        no_review = deepcopy(self.ops[2])
        no_review.pop("decisions")
        no_review["records"][0].pop("decision")
        with self.assertRaisesRegex(Invalid, "cannot replace human review"):
            storage.commit(self.db, no_review)
        changed = {**self.ops[1], "policy": "changed"}
        with self.assertRaises(Reuse):
            storage.commit(self.db, changed)
        stale = {**self.ops[2], "base": 1}
        with self.assertRaises(Stale):
            storage.commit(self.db, stale)
        first_retracted = deepcopy(self.ops[2])
        first_retracted["records"][1]["status"] = "retracted"
        with self.assertRaisesRegex(Invalid, "invalid first revision"):
            storage.commit(self.db, first_retracted)
        self.assertEqual(storage.export(self.db), before)

    def test_unknown_format_and_bad_extension_reject_not_drop_fields(self):
        for case, why, mutate in [
            ("retired", "unsupported protocol", lambda s: s.update(format="memorystrata.p12/1")),
            ("future", "unsupported protocol", lambda s: s.update(format="memorystrata.p12/2")),
            ("unknown-top", "unrecognized snapshot field", lambda s: s.update(extension_at_wrong_level={})),
            ("bad-extension", "expected an object for extensions",
             lambda s: s["history"][0]["request"]["records"][-1].update(extensions=["not an object"])),
        ]:
            with self.subTest(case=case):
                s = self.snapshot(1)
                mutate(s)
                # Outer integrity is valid; rejection is not a checksum mismatch.
                bad = encode({"snapshot": s, "sha256": digest(s)})
                target = self.root / (case + ".sqlite")
                with self.assertRaisesRegex(Invalid, why):
                    storage.restore(target, bad)
                self.assertFalse(target.exists())
        with self.assertRaisesRegex(Invalid, "duplicate JSON key"):
            decode(b'{"extensions":{"future":{"key":1,"KEY":2}}}')
        self.create(1)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE metadata SET format=?", ("memorystrata.p12/2",))
        with self.assertRaisesRegex(Invalid, "unsupported protocol"):
            storage.export(self.db)

    def test_git_parser_refuses_future_format_and_misplaced_candidate(self):
        # Test malformed disposable trees as objects. The normal writer never
        # generates these, and the real round trip above tests its full path.
        parts = git_bridge._files(self.snapshot(1))
        h = decode(parts["manifest/header.json"])
        h["format"] = "memorystrata.p12/2"
        with self.assertRaisesRegex(Invalid, "unsupported Git format"):
            git_bridge._parse({**parts, "manifest/header.json": encode(h)})
        path = "scopes/release/inbox/mode/r000001.md"
        parts[path.replace("/inbox/", "/facts/")] = parts.pop(path)
        with self.assertRaisesRegex(Invalid, "Markdown scope or candidate area mismatch"):
            git_bridge._parse(parts)


if __name__ == "__main__":
    unittest.main()
