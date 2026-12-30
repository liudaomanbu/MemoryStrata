"""Cross-platform entry-point and persistence acceptance tests."""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from shutil import which
from subprocess import PIPE, run
from tempfile import TemporaryDirectory
import itertools
import json
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch

from memorystrata import demo, storage
from memorystrata.git_bridge import export_git, import_git
from memorystrata.ledger import Invalid, Reuse, Stale, package, replay, unpackage
from memorystrata.wire import Number, canonical, decode, digest, encode, sha


def cli(*args, check=True, cwd=None, exe=None):
    action = [sys.executable, str(exe)] if exe is not None else [sys.executable, "-B", "-m", "memorystrata"]
    return run(action + [str(a) for a in args], stdout=PIPE, stderr=PIPE,
               check=check, timeout=50, cwd=cwd)


class Preview(unittest.TestCase):
    def setUp(self):
        self.ops = demo.fixture()
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "local # + 数据.sqlite"

    def snapshot(self, n=8):
        return storage.from_operations(self.ops[:n])

    def test_go_vector_and_stable_ids(self):
        raw = files("memorystrata").joinpath("data/late-v3.json").read_bytes()
        self.assertEqual(sha(package(unpackage(raw))), demo.VECTOR_DIGEST)
        self.assertEqual(sha(package(self.snapshot())), demo.FULL_DIGEST)
        p = replay(self.snapshot())
        a, b = p.sources["r-b"], p.sources["r-b-again"]
        self.assertEqual((a["sha256"], a["bytes"]), (b["sha256"], b["bytes"]))
        self.assertNotEqual(a["receipt_id"], b["receipt_id"])
        self.assertNotEqual(a["seq"], b["seq"])
        x = p.evidence("b", 1)
        self.assertEqual(x["decision"]["id"], "confirm-b")
        self.assertEqual(x["record"]["confidence"], 0.17)
        self.assertEqual(x["record"]["extensions"]["future"]["counter"], Number("9007199254740993"))
        self.assertIsNone(p.evidence("guess", 1)["record"]["confidence"])
        self.assertEqual(p.evidence("format", 1)["record"]["links"], [{"id": "b", "revision": 1}])

    def test_packaging_reuses_only_replayed_pairs_in_canonical_order(self):
        for n in (0, 1, 8):
            snapshot = self.snapshot(n)
            expected = encode({"snapshot": snapshot, "sha256": digest(snapshot)})
            # Physical input order is not canonical. Empty history is omitted.
            incoming = {"history": [{"receipt": dict(reversed(c["receipt"].items())),
                                     "request": dict(reversed(c["request"].items()))}
                                    for c in snapshot.get("history", [])],
                        "level": snapshot["level"], "format": snapshot["format"]}
            with self.subTest(n=n), patch("memorystrata.ledger.encode", wraps=encode) as encoded:
                self.assertEqual(package(incoming), expected)
                objects = [call.args[0] for call in encoded.call_args_list if type(call.args[0]) is dict]
                self.assertEqual(objects, [v for c in snapshot.get("history", []) for v in c.values()])

    def test_sqlite_restore_and_fail_closed(self):
        initial = package(self.snapshot())
        storage.restore(self.db, initial)
        self.assertEqual(storage.export(self.db), initial)
        with self.assertRaises(FileExistsError):
            storage.restore(self.db, initial)
        lost = deepcopy(self.snapshot())
        lost["history"][2]["receipt"]["affected"] = []
        with self.assertRaisesRegex(Invalid, "receipt"):
            package(lost)
        forged_outer = encode({"snapshot": lost, "sha256": digest(lost)})
        with self.assertRaisesRegex(Invalid, "receipt"):
            storage.restore(self.root / "lost.sqlite", forged_outer)
        self.assertFalse((self.root / "lost.sqlite").exists())
        # sqlite3's context manager commits/rolls back but does not close.
        # On Windows the open handle prevents TemporaryDirectory cleanup.
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE operations SET receipt=? WHERE version=3", (b'{}',))
        with self.assertRaises(Invalid):
            storage.export(self.db)

    def test_writers(self):
        for mode in ("same", "reuse", "stale"):
            with self.subTest(mode=mode):
                db = self.root / (mode + ".sqlite")
                storage.initialize(db, snapshot=self.snapshot(2))
                op = self.ops[2]
                other = deepcopy(op)
                if mode == "reuse":
                    other["policy"] = "other"
                elif mode == "stale":
                    other["operation_id"] = "other"

                def submit(o):
                    try:
                        return storage.commit(db, o)
                    except (Reuse, Stale) as err:
                        return err

                with ThreadPoolExecutor(max_workers=2) as ex:
                    first, second = ex.map(submit, (op, other))
                if isinstance(first, Exception):
                    first, second = second, first
                self.assertEqual(first["version"], 3)
                if mode == "same":
                    self.assertEqual(first, second)
                else:
                    self.assertIsInstance(second, Reuse if mode == "reuse" else Stale)
                _, head = storage.load(db)
                self.assertEqual(head.version, 3)

    def test_process_loss_then_portable_recovery(self):
        # Hard-exit before commit to verify rollback, then publish and discard
        # its only response before starting a fresh CLI against a restored DB.
        storage.initialize(self.db, snapshot=self.snapshot(2))
        child = """
import os, sys
from memorystrata import storage
from memorystrata.demo import fixture
with storage.connection(sys.argv[1],write=True) as conn:
    s, v=storage._read(conn)
    m=fixture()[2]
    ack=v.append(m)
    storage._insert(conn, {"request":m,"receipt":ack})
    conn.execute('UPDATE metadata SET published=3')
    os._exit(42)
"""
        r = run([sys.executable, "-B", "-c", child, str(self.db)], timeout=30)
        self.assertEqual(r.returncode, 42)
        self.assertEqual(storage.load(self.db)[1].version, 2)
        op = self.root / "request.json"
        op.write_bytes(encode(self.ops[2]))
        ignored = cli("apply", "--db", self.db, "--from", op)
        self.assertEqual(ignored.returncode, 0)  # caller discards the original reply
        bundle, new = self.root / "bundle.json", self.root / "fresh.sqlite"
        cli("export", "--db", self.db, "--out", bundle)
        cli("restore", "--db", new, "--from", bundle)
        ack = json.loads(cli("apply", "--db", new, "--from", op).stdout)
        self.assertEqual(ack, self.snapshot(3)["history"][2]["receipt"])
        self.assertEqual(sha(storage.export(new)), demo.VECTOR_DIGEST)

    def test_dates_and_gap(self):
        s = self.snapshot()
        demo.verify(s)
        some = replay(s, version=6).query(**demo.OPTIONS, valid_at=demo.day(6))
        self.assertEqual(some["sources"], ["r-b", "r-z"])
        self.assertNotIn("value", some)
        view = replay(s)
        self.assertEqual(view.query(scope="new", anchor="new.key", valid_at=demo.day(16))["status"], "pending")
        with self.assertRaises(Invalid):
            view.query(**demo.OPTIONS, valid_at="2031-02-31")
        with self.assertRaises(Invalid):
            replay(s, version=12)
        for cutoff,value in [
            ("2031-03-10T09:59:59.999999999Z", "A"),
            ("2031-03-10T10:00:00Z", "B"),
        ]:
            view = replay(s, known_at=cutoff)
            result = view.query(**demo.OPTIONS, valid_at=demo.day(6))
            self.assertEqual(result["value"], value)
        recovered = self.snapshot(11)
        for n,d,status,value in [(9,17,"ready","C"), (9,18,"ready","D"), (10,19,"pending",None), (11,19,"ready","D")]:
            answer = replay(recovered, version=n).query(**demo.OPTIONS, valid_at=demo.day(d))
            self.assertEqual((answer["status"], answer.get("value")), (status,value))

    def test_bad_input(self):
        for where, key, value in [
            ("sources", "seq", 301),
            ("sources", "bytes", "AAAA"),
            ("records", "status", "mystery"),
            ("records", "valid_from", "2031-03-32"),
            ("records", "body", "\udc80"),
            ("records", "scope", "../escape"),
            ("records", "confidence", None),
        ]:
            m = deepcopy(self.ops[0])
            m[where][0][key] = value
            with self.subTest(where=where,key=key), self.assertRaises(Invalid):
                storage.from_operations([m])
        for raw in [b'{"known":0,"KNOWN":1}', b'{"dup":1,"dup":2}', b'{}{}', b'{"x":NaN}',b'\xff']:
            with self.assertRaises(Invalid):
                decode(raw)
        parsed = decode(b'{"z":["a",1e+04,-0,900719925474099312345]}')
        self.assertEqual(encode(parsed), b'{"z":["a",1e+04,-0,900719925474099312345]}')
        for n,want in [(1e-6,"0.000001"),(1e-7,"1e-7"),(1e20,"100000000000000000000"),(1e21,"1e+21"),(-0.0,"-0")]:
            self.assertEqual(encode(n), want.encode())

    def test_go_escapes_keys_values_and_preserves_literal_escapes(self):
        data = {"<a&b>": [{"行\u2028尾": "\u2029&<>\\u0026\n\""}, Number("1e+04"), -0.0]}
        expected = (r'{"\u003ca\u0026b\u003e":[{"行\u2028尾":"\u2029\u0026\u003c\u003e\\u0026\n\""},'
                    r'1e+04,-0]}').encode()
        self.assertEqual(encode(data), expected)
        self.assertEqual(encode(decode(expected)), expected)
        for invalid in ({"\ud800": 1}, [{"x": "\udfff"}], Number("3&4")):
            with self.assertRaises(Invalid):
                encode(invalid)

    def test_permutations(self):
        checked = 0
        for indexes in ((0,1,2), (0,1,2,3), (0,1)):
            for sequence in itertools.permutations(indexes):
                ops = []
                for j,i in enumerate(sequence):
                    op = deepcopy(self.ops[i])
                    op.update(base=j, operation_id=f"test-{i}", published_at=demo.moment(15+j), scan_to=j+1)
                    op["sources"][0]["seq"] = j+1
                    op["records"][0].update(created_at=op["published_at"],updated_at=op["published_at"])
                    for d in op.get("decisions", []):
                        d["at"] = op["published_at"]
                    ops.append(op)
                view = replay(storage.from_operations(ops + ops))
                self.assertEqual(view.version, len(indexes))
                for i in range(1,13):
                    want = "C" if i >= 8 else (
                        None if i == 7 and len(indexes) == 4 else ("B" if i >= 5 and len(indexes) >= 3 else "A")
                    )
                    self.assertEqual(view.query(**demo.OPTIONS, valid_at=demo.day(i)).get("value"),want)
                    checked += 1
        self.assertEqual(checked,384)

    @unittest.skipUnless(which("git"), "Git applies only to optional bridge")
    def test_git_and_new_physical_history(self):
        s = self.snapshot()
        target = self.root / "record.git"
        original = package(s)
        import_git(target, original)
        self.assertEqual(export_git(target), original)
        storage.restore(self.db, export_git(target))
        back = self.root / "restored.git"
        import_git(back, storage.export(self.db))
        self.assertEqual(original, export_git(back))
        n = run(["git",f"--git-dir={back}","rev-list","--count","HEAD"], stdout=PIPE, check=True, timeout=20)
        self.assertEqual(n.stdout.strip(), b"1")
        with self.assertRaises(FileExistsError):
            import_git(target, original)

    def test_partition_and_bytes(self):
        op = deepcopy(self.ops[0])
        op["level"] = "sensitive"
        op["records"][0].update(value="TEST-CANARY",level="sensitive")
        high = package(storage.from_operations([op],level="sensitive"))
        low = package(self.snapshot(1))
        self.assertNotIn(b"TEST-CANARY",low)
        storage.restore(self.db, low)
        cross = deepcopy(op)
        cross.update(base=1,operation_id="other")
        with self.assertRaises(Invalid):
            storage.commit(self.db,cross)
        self.assertEqual(storage.export(self.db),low)
        self.assertEqual(sha(b64decode(op["sources"][0]["bytes"])),op["sources"][0]["sha256"])
        self.assertIn(b"TEST-CANARY", high)

    def test_cli_and_zipapp_offline(self):
        r = cli("demo", "--out", self.root / "演示 #")
        self.assertEqual(json.loads(r.stdout)["retry_o_3"],3)
        d = self.root / "演示 #" / "source.sqlite"
        q = cli("query","--db",d,"--scope","launch","--anchor","launch.channel","--valid-at",demo.day(6),"--known-at",demo.moment(6))
        self.assertEqual(json.loads(q.stdout)["value"],"A")
        e = cli("evidence","--db",d,"--id","b","--revision","1")
        self.assertEqual(json.loads(e.stdout)["decision"]["id"],"confirm-b")
        out = self.root / "dist" / "memorystrata.pyz"
        run([sys.executable,"tools/build_zipapp.py",str(out)],check=True,timeout=30)
        result = cli("demo",exe=out,cwd=self.root)
        self.assertIn(demo.FULL_DIGEST.encode(),result.stdout)
        wrong = cli("status","--db",self.root/"missing",check=False)
        self.assertNotEqual(wrong.returncode,0)
        self.assertFalse((self.root/"missing").exists())


if __name__ == "__main__":
    unittest.main()
