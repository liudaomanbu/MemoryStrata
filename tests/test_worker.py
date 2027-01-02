"""Independent loopback protocol fixture; no external model or credentials."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from memorystrata.client import Client
from memorystrata.console import Console, pending_reason
from memorystrata.intake import intake
from memorystrata.journal import parse, stable
from memorystrata.operator import operate
from memorystrata.security import utc
from memorystrata.worker import LocalModel, Worker
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import Invalid
from test_journal import event, policy


def proposal(value):
    return {"outcome": "ok", "claims": [{"anchor": "channel", "fragment": value, "value": value,
                                          "grade": "reported", "when": "2020-05-02"}]}


@unittest.skipUnless(which("git"), "Git required")
class NativeDigestConversionTests(unittest.TestCase):
    def test_unknown_date_retained_for_review_without_an_effective_claim(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from memorystrata.book import Book
        from memorystrata.worker import NativeDigest
        w = object.__new__(NativeDigest)
        # Pure conversion fixture, not an actual model endpoint or a
        # workspace grant: explicit prepared-source identity for this test.
        w.client = SimpleNamespace(scope="unit", gate=SimpleNamespace(
            _security_policy=None, _current=lambda _stamp: True))
        original = "演示包离线时使用青色，生效日期待定。"
        book = Book()
        w._source_view = (book, "fictional-head", None)
        w.processor = Mock()
        w.processor._bound_source = ("fictional-head", None, frozenset())
        w.processor._exchange.return_value = {"outcome":"ok", "claims":[{
            "anchor":"demo.label", "kind":"state", "when":"unknown", "effective_basis":"unknown",
            "fragment":original, "value":original, "qualifiers":["离线时"]}]}
        actual = w.evaluate("synthetic", (book, {"current":original, "targets":[]}, None))
        self.assertEqual((actual["outcome"], actual["claims"]), ("degraded", []))
        self.assertIn('"valid_from":null', actual["reason"])
        self.assertIn("离线时", actual["reason"])
        self.assertEqual(w.processor._exchange.call_count, 1)

    def test_unavailable_source_does_not_become_native_assessment(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from memorystrata.book import Book
        from memorystrata.worker import NativeDigest
        # Pure internal return-state contract. A fictional stale stamp is
        # never supplied to a model, and no external request is created.
        w = object.__new__(NativeDigest)
        book = Book()
        w.client = SimpleNamespace(scope="unit", gate=SimpleNamespace(
            _security_policy=None, _current=lambda _stamp: False))
        w._source_view = (book, "retired-fictional-head", None)
        w.processor = Mock()
        w.processor._bound_source = ("retired-fictional-head", None, frozenset())
        prepared = (book, {"current":"fictional original", "targets":[]}, "fictional")
        self.assertIsNone(w.evaluate("sample", prepared))
        self.assertEqual(w.commit_native("sample", "dummy", "dummy", None, "epoch"), "superseded")
        w.processor._exchange.assert_not_called()
        w.client.gate._security_policy = object()  # unknown endpoint, no real binding
        self.assertIsNone(w.prepare("sample", "dummy"))
        w.processor._exchange.assert_not_called()


class Digestion(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.w = Workspace.create(self.root/"vault", default_config("unit"))
        self.c = Client(self.w, "unit")

    def send(self, key, text, **changes):
        reply = self.c.call({"action": "capture", "id": key, "text": text, **changes})
        self.assertEqual(reply["status"], "received")
        return reply["receipt"]

    def book(self):
        return self.w.broker.stores["private"].read()

    def test_notation_preserves_checked_utc_seconds_without_rounding_or_approval(self):
        first, second = "2031-06-01T08:30:00Z", "2031-06-01T08:30:01Z"
        origins = [self.send("earlier", f"remember {first} channel: blue"),
                   self.send("later", f"remember {second} channel: green")]
        worker = Worker(self.c)
        self.assertEqual(worker.step(), {"ok":2})
        claims = sorted(self.book().claims.values(), key=lambda row: row["when"])
        self.assertEqual([(row["when"],row["value"],row["receipt"]) for row in claims],
                         [(first,"blue",origins[0]),(second,"green",origins[1])])
        for row in claims:
            self.assertIn(row["when"], row["fragment"])
            when = row["when"]
            self.assertEqual(self.book().effective(("unit","channel",when))["status"], "candidate")
        for row in claims:
            info = operate(self.w, "unit", {"action":"review","anchor":"channel","when":row["when"]})
            result = operate(self.w, "unit", {"action":"decide","anchor":"channel","when":row["when"],
                             "ticket":info["ticket"],"choose":row["id"],"reason":"verified fictional input"})
            self.assertEqual(result["status"],"recorded")
        self.assertEqual(self.c.call({"action":"read","anchor":"channel","day":first})["value"], "blue")
        self.assertEqual(self.c.call({"action":"read","anchor":"channel","day":second})["value"], "green")
        self.assertEqual(self.c.call({"action":"read","anchor":"channel","day":"2031-06-01"})["reason"],
                         "time_precision_required")
        bad = {
            self.send(ident,f"remember {unverified} channel: not a proposal")
            for ident,unverified in (("offset","2031-06-01T08:30:02+00:00"),
                                      ("fraction","2031-06-01T08:30:02.001Z"),
                                      ("invalid","2031-02-30T08:30:02Z"))
        }
        self.assertEqual(worker.step(), {"degraded":3})
        self.assertEqual(set(self.book().queue), bad)
        self.assertEqual(len(self.book().claims), 2)

    def test_lost_notification_restart_fairness_and_idempotency(self):
        worker = Worker(self.c)
        failed = self.send("a", "ambiguous")
        self.assertEqual(worker.step(1), {"degraded": 1})
        self.send("b", "remember 2020-05-02 channel: blue")
        restarted = Worker(Client(Workspace(self.w.root), "unit"))
        self.assertEqual(restarted.step(1), {"ok": 1})
        self.assertEqual(self.book().queue.keys(), {failed})
        self.assertEqual(self.book().progress()["gaps"], [1])
        n = self.book().version
        self.assertEqual(restarted.step(1), {"degraded": 1})
        self.assertEqual(self.book().version, n)
        self.assertEqual(self.book().query("unit", "channel", "2020-05-02")["status"], "pending")
        self.assertEqual(Worker(self.c, lambda item: {"outcome": "ok", "claims": []}).step(), {"ok": 1})

    def test_intake_rotation_cold_instances_preserves_pending_and_budget(self):
        cfg = default_config("unit")
        cfg["profiles"]["local"]["source"] = "pair"
        w = Workspace.create(self.root/"fair-vault", cfg)
        seed = Client(w, "unit")
        rows = policy()
        rows[-1]["data"]["config"]["groups"]["pair"]["version"] = seed.session.profile.edition
        for row in rows:
            row["at"] = utc()
        w.owner("private", rows, expected=0)
        raw = ["A first", "A second", "B third", "B fourth"]
        ids = [seed.call({"action": "capture", "id": f"note-{i}", "text": text})["receipt"]
               for i, text in enumerate(raw)]
        seed.close()
        seen = []
        corrected = False

        def run(item):
            original = item["current"]
            seen.append(original)
            claim = proposal(original.split()[0])
            claim["claims"][0]["grade"] = ("direct" if corrected or original.startswith("B")
                                          else "reported")
            return claim

        def cold(limit):
            c = Client(Workspace(w.root), "unit")
            try:
                return Worker(c, run).step(limit)
            finally:
                c.close()

        store = w.broker.stores["private"]
        before = store.read()
        self.assertEqual(cold(1), {"denied": 1})
        self.assertEqual(cold(1), {"denied": 1})
        self.assertEqual(store.read().version, before.version)
        self.assertEqual(store.read().raw, before.raw)
        self.assertEqual(cold(1), {"ok": 1})
        # The previous anchor is no longer pending; still rotate beyond it.
        self.assertEqual(cold(1), {"ok": 1})
        self.assertEqual(seen, raw)
        after = store.read()
        self.assertEqual(set(after.queue), set(ids[:2]))
        self.assertTrue(after.pending("unit", "channel"))
        self.assertEqual(after.raw, before.raw)
        corrected = True
        self.assertEqual(cold(2), {"ok": 2})
        self.assertEqual(seen[-2:], raw[:2])
        self.assertFalse(store.read().queue)

    def test_intake_structured_cli_once_cold_processes(self):
        cfg = default_config("unit")
        cfg["profiles"]["paired"] = {**cfg["profiles"]["local"], "source": "pair"}
        w = Workspace.create(self.root/"cli-vault", cfg)
        paired, ordinary = Client(w, "unit", "paired"), Client(w, "unit")
        ids = []
        for collector, key, value in ((paired, "first", "blue"), (paired, "second", "green"),
                                       (ordinary, "third", "white")):
            capture = collector.call({"action": "capture", "id": key,
                                      "text": f"remember 2020-05-02 channel: {value}"})
            self.assertEqual(capture["status"], "received")
            ids.append(capture["receipt"])
        paired.close()
        ordinary.close()
        store = w.broker.stores["private"]
        before = store.read()
        cmd = [sys.executable, "-B", "-m", "memorystrata", "project", "worker",
               "--home", str(w.root), "--scope", "unit", "--once", "--batch", "1"]
        # The first two fictional originals belong to another measurement
        # channel, and ordinary structured assessment cannot settle them.
        for expected in ("denied", "denied", "ok"):
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout), {"status": "checked", "results": {expected: 1}})
        after = store.read()
        self.assertEqual(set(after.queue), set(ids[:2]))
        self.assertEqual(after.raw, before.raw)
        self.assertEqual(after.version, before.version + 1)

    def test_intake_interleaved_reservations_do_not_rewind_on_late_completion(self):
        from unittest.mock import patch
        ids = [self.send(f"note-{i}", f"fictional {i}") for i in range(3)]
        seen = []
        peer = Client(Workspace(self.w.root), "unit")
        self.addCleanup(peer.close)

        def second(item):
            seen.append(item["current"])
            return {"outcome": "ok", "claims": []}

        def first(item):
            seen.append(item["current"])
            with patch.object(peer.gate, "assess", return_value={"status": "denied"}):
                self.assertEqual(Worker(peer, second).step(1), {"denied": 1})
            return {"outcome": "ok", "claims": []}

        self.assertEqual(Worker(self.c, first).step(1), {"ok": 1})
        self.assertEqual(Worker(peer, second).step(1), {"ok": 1})
        self.assertEqual(seen, ["fictional 0", "fictional 1", "fictional 2"])
        self.assertEqual(set(self.book().queue), {ids[1]})

    def test_intake_reservation_error_does_not_start_extraction(self):
        from unittest.mock import patch
        from memorystrata.client import _IntakeScheduleUnavailable
        rid = self.send("note", "fictional note")
        seen = []

        def run(item):
            seen.append(item["current"])
            return {"outcome": "ok", "claims": []}

        worker = Worker(self.c, run)
        before = self.book().version
        with patch("memorystrata.client.atomic", side_effect=OSError("fixture write failed")):
            with self.assertRaisesRegex(_IntakeScheduleUnavailable, "intake scheduler unavailable"):
                worker.step(1)
        self.assertFalse(seen)
        self.assertEqual(self.book().version, before)
        self.assertIn(rid, self.book().queue)
        self.assertEqual(worker.step(1), {"ok": 1})
        self.assertEqual(seen, ["fictional note"])

    def test_intake_partial_batch_reservation_failure_is_not_zero_attempt(self):
        from unittest.mock import patch
        from memorystrata.client import _IntakeScheduleUnavailable
        from memorystrata.workspace import atomic
        first = self.send("first", "fictional first")
        second = self.send("second", "fictional second")
        before = self.book().version
        writes, seen = [], []

        def reserve(path, obj):
            writes.append(obj)
            if len(writes) == 2:
                raise OSError("fixture second reservation unavailable")
            atomic(path, obj)

        def run(item):
            seen.append(item["current"])
            return {"outcome": "ok", "claims": []}

        worker = Worker(self.c, run)
        with patch("memorystrata.client.atomic", side_effect=reserve):
            with self.assertRaisesRegex(Invalid, "after 1 charged slots") as failure:
                worker.step(2)
        self.assertNotIsInstance(failure.exception, _IntakeScheduleUnavailable)
        self.assertEqual(len(writes), 2)
        self.assertEqual(seen, ["fictional first"])
        self.assertEqual(self.book().version, before + 1)
        self.assertNotIn(first, self.book().queue)
        self.assertIn(second, self.book().queue)
        self.assertEqual(worker.step(1), {"ok": 1})
        self.assertEqual(seen, ["fictional first", "fictional second"])

    def test_intake_engine_reservation_failure_preserves_fixed_attempt_budget(self):
        from unittest.mock import patch
        from memorystrata.local_engine import LocalEngineCore
        rid = self.send("note", "remember 2020-05-02 channel: blue")
        before = self.book()
        engine = LocalEngineCore(self.w)
        self.addCleanup(engine.close)
        token = engine.bind(self.c, digest_budget=1)
        bound = engine._bindings[token]
        with patch.object(bound.worker, "processor", wraps=bound.worker.processor) as processor:
            with patch("memorystrata.client.atomic", side_effect=OSError("fixture reservation unavailable")):
                self.assertEqual(engine.tick(), {"status": "digest_pending"})
                self.assertEqual(processor.call_count, 0)
                self.assertEqual(bound.attempts, 1)
                self.assertTrue(bound.digest_pending)
                self.assertEqual(self.book().version, before.version)
                self.assertEqual(self.book().queue, before.queue)
                self.assertEqual(self.book().raw, before.raw)
            self.assertTrue(engine.wake_digest(token))
            self.assertEqual(engine.tick(), {"status": "digest_dispatched"})
            self.assertEqual(processor.call_count, 1)
        self.assertEqual(bound.attempts, 0)
        self.assertNotIn(rid, self.book().queue)
        self.assertEqual(self.book().version, before.version + 1)
        self.assertFalse(engine.wake_digest(token))

    def test_intake_engine_other_invalid_and_unknown_or_failed_attempt_still_charged(self):
        from unittest.mock import patch
        from memorystrata.local_engine import LocalEngineCore
        for kind in ("invalid", "unknown", "processor_failure"):
            with self.subTest(kind=kind):
                w = Workspace.create(self.root/kind, default_config("unit"))
                client = Client(w, "unit")
                store = w.broker.stores["private"]
                rid = client.call({"action": "capture", "id": "note",
                                   "text": "remember 2020-05-02 channel: blue"})["receipt"]
                before = store.read()
                engine = LocalEngineCore(w)
                self.addCleanup(engine.close)
                token = engine.bind(client, digest_budget=1)
                bound = engine._bindings[token]
                if kind == "invalid":
                    with patch.object(bound.worker, "_snapshot", side_effect=Invalid("ordinary fixture error")):
                        self.assertEqual(engine.tick(), {"status": "digest_pending"})
                    self.assertEqual(store.read().version, before.version)
                elif kind == "unknown":
                    with (patch.object(bound.worker, "processor", wraps=bound.worker.processor) as processor,
                          patch.object(client.gate, "assess", return_value={"status": "unavailable"}) as assess):
                        self.assertEqual(engine.tick(), {"status": "digest_dispatched"})
                        self.assertEqual(processor.call_count, 1)
                        self.assertEqual(assess.call_count, 1)
                    self.assertEqual(store.read().version, before.version)
                else:
                    with patch.object(bound.worker, "processor", side_effect=ValueError("fictional failure")) as processor:
                        self.assertEqual(engine.tick(), {"status": "digest_dispatched"})
                        self.assertEqual(processor.call_count, 1)
                    self.assertEqual(store.read().queue[rid]["status"], "degraded")
                self.assertEqual(bound.attempts, 0)
                self.assertTrue(bound.digest_pending)
                self.assertIn(rid, store.read().queue)
                self.assertFalse(engine.wake_digest(token))

    def test_intake_rotation_unknown_result_stops_batch_without_replay(self):
        from unittest.mock import patch
        ids = [self.send("one", "fictional one"), self.send("two", "fictional two")]
        seen = []
        def run(item):
            seen.append(item["current"])
            return {"outcome": "ok", "claims": []}

        before = self.book().version
        worker = Worker(self.c, run)
        with patch.object(self.c.gate, "assess", return_value={"status": "unavailable"}) as assess:
            self.assertEqual(worker.step(2), {"unavailable": 1})
            self.assertEqual(assess.call_count, 1)
        self.assertEqual(self.book().version, before)
        self.assertEqual(seen, ["fictional one"])
        self.assertEqual(worker.step(1), {"ok": 1})
        self.assertEqual(seen, ["fictional one", "fictional two"])
        self.assertEqual(set(self.book().queue), {ids[0]})

    def test_focus_prefers_explicit_targets_with_fifo_bounded_and_still_pending(self):
        scope, key, day = "unit", "focus.channel", "2020-05-02"
        earlier = self.c.call({"action": "suggest", "id": "prior", "anchor": key,
                               "day": "2020-05-01", "text": "synthetic prior", "value": "synthetic prior"})
        slot = operate(self.w, scope, {"action": "review", "anchor": key, "when": "2020-05-01"})
        operate(self.w, scope, {"action": "decide", "anchor": key, "when": "2020-05-01",
                                "ticket": slot["ticket"], "choose": earlier["claim"],
                                "reason": "synthetic baseline reviewed"})
        prior = self.c.call({"action": "read", "anchor": key, "day": day})
        self.assertEqual(prior.get("value"), "synthetic prior")
        p = self.c.session.profile
        rows = [
            event("old-unbound", "capture", origin=p.actor, edition=p.edition,
                  text=f"remember {day} other: phrase mentions {key}", targets=[]),
            event("old-wrong-target", "capture", origin=p.actor, edition=p.edition,
                  text=f"remember {day} other: no focus", targets=["other"]),
            event("focused-multiple", "capture", origin=p.actor, edition=p.edition,
                  text=f"remember {day} {key}: a single claim does not cover the other field", targets=[key, "other"]),
            event("focused-exact", "capture", origin=p.actor, edition=p.edition,
                  text=f"remember {day} {key}: legitimate candidate", targets=[key]),
        ]
        arrived_at = utc()
        for row in rows:
            row["at"] = arrived_at
        self.w.owner("private", rows, expected=self.book().version)
        worker = Worker(self.c)
        with self.assertRaisesRegex(Invalid, "invalid focus field"):
            worker.step(1, focus="?")
        self.assertEqual(worker.step(1, focus=key), {"degraded": 1})
        self.assertEqual(self.book().queue["focused-multiple"]["reason"], "incomplete_target_coverage")
        self.assertEqual(self.book().queue["focused-exact"]["status"], "received")
        restarted = Worker(Client(Workspace(self.w.root), scope))
        self.addCleanup(restarted.client.close)
        self.assertEqual(restarted.step(1, focus=key), {"ok": 1})
        self.assertEqual(restarted.step(1, focus="not.present"), {"ok": 1})
        self.assertNotIn("old-unbound", self.book().queue)
        self.assertEqual(self.book().queue["old-wrong-target"]["status"], "received")
        self.assertEqual(len([c for c in self.book().claims.values()
                              if c["receipt"] == "focused-exact"]), 1)
        self.assertEqual(self.c.call({"action": "read", "anchor": key, "day": day}), {"status": "pending"})
        self.assertNotEqual(self.c.call({"action": "check", "day": day, "pin": prior["pin"]})["status"], "ready")

    def test_failures_rotated_and_not_accepted_as_facts(self):
        seen = []

        def fail(item):
            seen.append(item["current"])
            raise ValueError("private service diagnostics")

        w = Worker(self.c, fail)
        for key in ("a", "b", "c"):
            self.send(key, key)
            w.step(1)
        for _ in range(3):
            w.step(1)
        self.assertEqual(seen, list("abcabc"))
        self.assertNotIn(b"diagnostics", self.w.broker.stores["private"].inputs())
        self.assertEqual(len(self.book().claims), 0)

    def test_same_context_only_and_no_neighbour_as_proof(self):
        seen = []
        self.send("a", "blue", context="rollout")
        self.send("b", "other", context="different")
        self.send("c", "yes", context="rollout")

        def process(item):
            seen.append(item)
            return proposal("blue") if item["current"] == "yes" else {"outcome": "ok", "claims": []}

        self.assertEqual(Worker(self.c, process).step(), {"ok": 2, "degraded": 1})
        self.assertEqual(seen[-1]["before"], ["blue"])
        self.assertEqual(self.book().claims, {})

    def test_attempted_escalation_and_stale_worker(self):
        self.send("a", "blue")
        w = Worker(self.c, lambda item: {**proposal("blue"), "authority": True})
        self.assertEqual(w.step(), {"degraded": 1})
        self.assertFalse(self.book().claims)

        def switch(item):
            self.w.change(paused=True)
            return proposal("blue")

        with self.assertRaises(Invalid):
            Worker(self.c, switch).step()
        self.assertFalse(self.book().claims)

    def test_context_changed_during_inference(self):
        self.send("a", "blue", context="same")

        def interleave(item):
            self.send("b", "not blue", context="same")
            return proposal("blue")

        self.assertEqual(Worker(self.c, interleave).step(), {"context_changed": 1})
        self.assertFalse(self.book().claims)

    def test_no_implicit_endpoint_or_sampling(self):
        with self.assertRaises(Invalid):
            LocalModel(self.c, 9999, 2)
        with self.assertRaises(Invalid):
            Worker(self.c).step(checks=1)

    def test_stalled_old_receipt_shares_idle_budget_with_spotchecks(self):
        seen = []
        def process(item):
            seen.append((item["operation"], item["current"]))
            if item["operation"] == "sample":
                return {"result": "uncertain"}
            if item["current"] == "ambiguous":
                return {"outcome": "degraded", "claims": []}
            return {"outcome": "ok", "claims": []}

        w = Worker(self.c, process)
        stuck = self.send("old", "ambiguous")
        one = self.send("one", "no change")
        two = self.send("two", "no change either")
        self.assertEqual(w.step(3), {"degraded": 1, "ok": 2})
        self.assertEqual(w.step(1, checks=1), {"sampled": 1})
        self.send("new", "fresh receipt")
        self.assertEqual(w.step(1, checks=1), {"ok": 1})
        self.assertEqual(seen[-1], ("extract", "fresh receipt"))
        # Even if sampled items still remain, neither old work class starves.
        for _ in range(4):
            w.step(1, checks=1)
        self.assertEqual(seen[5], ("extract", "ambiguous"))
        b = self.book()
        self.assertEqual(set(b.queue), {stuck})
        self.assertTrue({one, two} <= set(b.spotchecks))
        self.assertFalse(b.audits)
        self.assertEqual(len(b.spotchecks), 3)
        self.assertEqual(len(seen), 9)

    def test_actual_local_adapter_and_idle_sample(self):
        payloads = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                p = parse(self.rfile.read(int(self.headers["Content-Length"])))
                payloads.append((self.path, p))
                result = proposal("blue") if len(payloads) <= 3 else {"result": "check"}
                if len(payloads) == 1:
                    result["claims"][0]["value"] = "full statement"
                if len(payloads) == 2:
                    result["claims"][0]["when"] = "2039-01-01"  # not the date of the source
                data = stable({"model": "fixture", "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(result)}}]})
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = str(server.server_port)
                rid = self.send("a", "from 2020-05-02 use blue")
                answers = iter(["9", "fixture", port, "YES", ""])
                Console(self.w, "unit", ask=lambda _: next(answers), say=lambda _: None).loop()
                cmd = [sys.executable, "-B", "-m", "memorystrata", "project", "worker", "--once",
                       "--home", self.w.root, "--scope", "unit", "--local-port", port,
                       "--profile", "digest", "--timeout", "5", "--sample", "1"]
                for expected in ({"degraded": 1}, {"degraded": 1}, {"ok": 1}, {"sampled": 1}, {}):
                    reply = subprocess.run(cmd, capture_output=True, timeout=45)
                    self.assertEqual(reply.returncode, 0, reply.stderr)
                    self.assertEqual(json.loads(reply.stdout)["results"], expected)
                    self.assertNotIn(b"blue", reply.stdout)
                    if expected == {"degraded": 1}:
                        self.assertIn(rid, self.book().queue)
                        self.assertFalse(self.book().claims)
                self.assertEqual([p for p, _ in payloads], ["/v1/chat/completions"]*4)
                w = Workspace(self.w.root)
                self.assertEqual(w.config["profiles"]["local"]["model"], "unspecified")
                self.assertEqual(operate(w, "unit", {"action": "queue"})["spotchecks"][0]["receipt"], rid)
                self.assertEqual(self.book().query("unit", "channel", "2020-05-02")["status"], "absent")
                self.assertEqual(self.book().audits, {})
                answers = iter(["9", "OFF", "YES", ""])
                Console(w, "unit", ask=lambda _: next(answers), say=lambda _: None).loop()
                with self.assertRaises(Invalid):
                    Client(Workspace(w.root), "unit", "digest")
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_undated_empty_without_targets_needs_an_owner_to_close_the_receipt(self):
        requests = []
        magic = "已决定：2020-05-03 起通道改成绿色，夜间仍走原通道。"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = parse(self.rfile.read(int(self.headers["Content-Length"])))
                self.server.requests.append(request)
                answer = {"outcome": "ok", "claims": []}
                raw = stable({"model": "fixture", "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(answer)}}]})
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        earlier = self.send("earlier", "remember 2020-05-02 channel: blue")
        self.assertEqual(Worker(self.c).step(), {"ok": 1})
        known = next(iter(self.book().claims.values()))
        info = operate(self.w, "unit", {"action": "review", "anchor": "channel", "when": known["when"]})
        operate(self.w, "unit", {"action": "decide", "anchor": "channel", "when": known["when"],
                 "ticket": info["ticket"], "choose": known["id"], "reason": "verified fictional input"})
        self.assertEqual(self.book().query("unit", "channel", "2020-05-03")["value"], "blue")
        negative = self.send("negative", "有人问：大家下午几点来开会？")
        missed = self.send("missed", magic)
        self.assertEqual(self.book().query("unit", "channel", "2020-05-03")["status"], "pending")

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.requests = requests
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = str(server.server_port)
                answers = iter(["9", "fixture", port, "YES", ""])
                Console(self.w, "unit", ask=lambda _: next(answers), say=lambda _: None).loop()
                cmd = [sys.executable, "-B", "-m", "memorystrata", "project", "worker", "--once",
                       "--review-undated", "--home", self.w.root, "--scope", "unit",
                       "--local-port", port, "--profile", "digest", "--timeout", "5"]
                for attempt in range(2):
                    reply = subprocess.run(cmd, capture_output=True, timeout=45)
                    self.assertEqual(reply.returncode, 0, reply.stderr)
                    self.assertEqual(json.loads(reply.stdout)["results"], {"degraded": 2})
                    self.assertNotIn(magic.encode(), reply.stdout)
                    b = self.book()
                    self.assertEqual(set(b.queue), {negative, missed})
                    self.assertEqual(set(b.claims), {known["id"]})
                    for rid in (negative, missed):
                        self.assertEqual(b.queue[rid]["reason"], "no_supported_candidate")
                        self.assertIn("不是没有需要记忆的内容", pending_reason(b.queue[rid]))
                    self.assertEqual(b.query("unit", "channel", "2020-05-03")["status"], "pending")
                    if attempt == 0:
                        first_generation = b.version
                    else:
                        self.assertEqual(b.version, first_generation)
                self.assertEqual(len(requests), 4)
                self.assertTrue(all(r["response_format"]["json_schema"]["name"] == "standing_decisions"
                                    for r in requests))

                reopened = Workspace(self.w.root)
                answers = iter(["N", ""])
                Console(reopened, "unit", ask=lambda _: next(answers), say=lambda _: None).intake(negative)
                self.assertEqual(self.book().version, first_generation)

                answers = iter(["N", "YES"])
                Console(reopened, "unit", ask=lambda _: next(answers), say=lambda _: None).intake(negative)
                self.assertEqual(set(self.book().queue), {missed})
                self.assertEqual(self.book().query("unit", "channel", "2020-05-03")["status"], "pending")

                answers = iter(["P", "channel", "", "1", "2020-05-03", "YES"])
                Console(reopened, "unit", ask=lambda _: next(answers), say=lambda _: None).intake(missed)
                final = self.book()
                self.assertFalse(final.queue)
                later = next(c for c in final.claims.values() if c["receipt"] == missed)
                self.assertEqual(later["value"], magic)
                self.assertEqual(final.claims[known["id"]]["receipt"], earlier)
                self.assertEqual(final.effective(("unit", "channel", later["when"]))["status"], "candidate")
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_loopback_does_not_guess_the_date_of_a_standing_decision(self):
        replies = iter([
            {},
            {"kind": "event"},
            {"until": "2020-05-02"},
            {"when": "2020-05-02"},
            {"anchor": "fabricated.anchor"},
            {"passage": 9},
            {"passage": True},
            {},
            {},
        ])
        verdicts = iter(["not_final", "uncertain"])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = parse(self.rfile.read(int(self.headers["Content-Length"])))
                if request["response_format"].get("json_schema", {}).get("name") == "confirm_standing":
                    result = {"verdict": next(verdicts)}
                else:
                    result = {"outcome": "ok", "claims": [
                        {"anchor": "room.access", "when": "unknown", "passage": 1}]}
                    result["claims"][0].update(next(replies))
                raw = stable({"model": "fixture", "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(result)}}]})
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                quote = "已确定 **room.access**：仅周二开放，检修期间除外。"
                rid = self.send("undated", "旧公告发布日期 2020-05-02。\n\n"+quote)
                port = server.server_port
                answers = iter(["9", "fixture", str(port), "YES", ""])
                Console(self.w, "unit", ask=lambda _: next(answers), say=lambda _: None).loop()
                client = Client(Workspace(self.w.root), "unit", "digest")
                self.assertEqual(Worker(client, LocalModel(client, port, 5)).step(1), {"degraded": 1})
                worker = Worker(client, LocalModel(client, port, 5, review_undated=True))
                for i in range(7):
                    self.assertEqual(worker.step(1), {"degraded": 1})
                    held = self.book()
                    self.assertIn(rid, held.queue)
                    self.assertFalse(held.claims)
                    if i == 3:  # a valid-looking but fabricated field
                        self.assertEqual(held.queue[rid]["reason"], "owner_field_required")
                        self.assertIn("按原文选段", pending_reason(held.queue[rid]))
                        self.assertNotIn(b"fabricated.anchor", self.w.broker.stores["private"].inputs())
                        self.assertEqual(held.query("unit", "room.access", "2020-05-02")["status"], "pending")
                    elif i < 3:
                        self.assertNotEqual(held.queue[rid]["reason"], "owner_field_required")
                    # A retry of an identical checked failure is idempotent;
                    # it need not replace the more recent distinct reason.
                self.assertEqual(worker.step(1), {"ok": 1})
                b = self.book()
                self.assertNotIn(rid, b.queue)
                self.assertEqual([(c["when"], c["value"]) for c in b.claims.values()],
                                 [("unknown", quote)])
                self.assertEqual([c["fragment"] for c in b.claims.values()], [quote])
                self.assertEqual(b.query("unit", "room.access", "2020-05-02")["status"], "absent")
                self.assertIn({"anchor": "room.access", "when": "unknown"},
                              operate(client.w, "unit", {"action": "queue"})["candidates"])
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_mixed_undecided_target_keeps_receipt_and_old_proofs_pending(self):
        scope, earlier, later = "unit", "2031-06-01", "2031-06-12"
        old = {"room.access": "Old desk access", "room.rollout": "Deployment on hold"}
        release = "现有操作授权继续生效：自2031-06-12起仅值班员可以读取，不得转发。"
        undecided = "新服务是否部署还在讨论，尚未批准。"
        for i, (key, value) in enumerate(old.items()):
            proposal = self.c.call({"action": "suggest", "id": "seed-" + str(i), "anchor": key,
                                    "day": earlier, "value": value, "text": value})
            review = operate(self.w, scope, {"action": "review", "anchor": key, "when": earlier})
            self.assertEqual(operate(self.w, scope, {"action": "decide", "anchor": key, "when": earlier,
                             "ticket": review["ticket"], "choose": proposal["claim"],
                             "reason": "Synthetic owner policy only"})["status"], "recorded")

        requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                request = parse(self.rfile.read(int(self.headers["Content-Length"])))
                stage = request["response_format"]["json_schema"]["name"]
                requests.append((stage, parse(request["messages"][1]["content"].encode())))
                if stage == "standing_decisions":
                    reply = {"outcome": "ok", "claims": [
                        {"anchor": "room.access", "when": later, "passage": 0}]}
                    # Reproduce the broad classifier's observed mistaken extra
                    # proposal without depending on a model in CI.
                    if "You only nominate a passage" in request["messages"][0]["content"]:
                        reply["claims"].append({"anchor": "room.rollout", "when": "unknown",
                                                "passage": 1})
                else:
                    reply = {"verdict": "confirmed"}
                payload = stable({"model": "fixture", "choices": [{"finish_reason": "stop",
                    "message": {"role": "assistant", "content": json.dumps(reply)}}]})
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_port
                answers = iter(["9", "fixture", str(port), "YES", ""])
                Console(self.w, scope, ask=lambda _: next(answers), say=lambda _: None).loop()
                w = Workspace(self.w.root)
                c = Client(w, scope)
                pins = {k: c.call({"action": "read", "anchor": k, "day": later})["pin"] for k in old}
                for pin in pins.values():
                    self.assertEqual(c.call({"action": "check", "pin": pin, "day": later})["status"], "ready")

                source = self.root/"mixed.md"
                source.write_text(release+"\n\n"+undecided, encoding="utf8")
                opts = {"path": source, "external": "mixed-deployment", "targets": list(old)}
                preview = intake(w, scope, **opts)
                receipt = intake(w, scope, approve=preview["approve"], **opts)["receipt"]
                digest = Client(w, scope, "digest")
                processor = Worker(digest, LocalModel(digest, port, 5, review_undated=True))
                self.assertEqual(processor.step(1), {"partial": 1})
                b = w.broker.stores["private"].read()
                q = b.queue[receipt]
                self.assertEqual(q["reason"], "partial_target_review")
                self.assertEqual([p["anchor"] for p in q["partial_candidates"]], ["room.access"])
                self.assertFalse(any(row["receipt"] == receipt for row in b.claims.values()))
                self.assertEqual([stage for stage, _ in requests], ["standing_decisions", "confirm_standing"])
                self.assertEqual(requests[1][1]["proposed"],
                                 [{"anchor": "room.access", "when": later, "passage": 0}])
                for key, pin in pins.items():
                    read = c.call({"action": "read", "anchor": key, "day": later})
                    self.assertEqual(read["status"], "pending")
                    self.assertNotIn("value", read)
                    self.assertEqual(c.call({"action": "check", "pin": pin, "day": later})["status"],
                                     "pending")
            finally:
                server.shutdown()
                thread.join(timeout=5)
