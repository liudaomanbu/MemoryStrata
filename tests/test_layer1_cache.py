"""Actual authorized Git navigation on isolated synthetic projects."""
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
from shutil import rmtree, which
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest
from unittest.mock import patch

from memorystrata import layer1_cache as layer1
from memorystrata.access import Profile
from memorystrata.client import Client
from memorystrata.git_bridge import REF, _git
from memorystrata.journal import parse, stable
from memorystrata.recovery import Kit
from memorystrata.layer1_cache import (Budget, materialize_layer1, read_layer1_cache, render_layer1)
from memorystrata.loops import LoopRef
from memorystrata.tasks import prepare_round_start
from memorystrata.workspace import Workspace, default_config
from memorystrata.wire import sha
from test_journal import event, receipt, review

DAY = "2032-01-10"


def rows(result):
    return [(line.split(" ", 1)[0], json.loads(line.split(" ", 1)[1]))
            for line in result["text"].split("\n")[1:]]


def inventory(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


@unittest.skipUnless(which("git"), "synthetic navigation requires Git")
class Navigation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["scopes"]["neighbor"] = "private"
        cfg["navigation"] = {"unit": {"pinned": ["pinned"], "half_life": 4}}
        cfg["rules"] = {"unit": {"excluded-guide": "RULE-FULL " * 500}}
        cfg["skills"] = [{"name": "fixture-skill", "scope": "unit", "trigger": "fixture trigger",
                          "body": "SKILL-FULL " * 500, "kind": "procedure", "satisfied_by": []}]
        self.w = Workspace.create(self.tmp/"vault", cfg)
        self.c = self.client()

    def client(self, workspace=None, scope="unit"):
        c = Client(workspace or self.w, scope)
        self.addCleanup(c.close)
        return c

    def publish(self, events, *, w=None, level="private"):
        w = w or self.w
        w.owner(level, events, expected=w.broker.stores[level].read().version)

    def seed(self, name, value, *, anchor=None, when="2032-01-01", at=1):
        key = anchor or name
        self.publish(receipt(name, value, anchor=key, when=when, day=at)+
                     [review(name, [name], anchor=key, when=when, uid="review-"+name, day=at)])

    def render(self, *, c=None, day=DAY, budget=Budget(), parents=(), hints=()):
        return render_layer1(c or self.c, day, budget=budget,
                             parent_tasks=parents, hint_anchors=hints)

    def task(self, uid, phase, at=1):
        args = dict(task=uid, phase=phase, previous=None, reason="synthetic fixture", goal="Goal "+uid)
        if phase == "awaiting_evidence":
            args["requirements"] = {"yet-missing": "expected tile"}
        if phase == "completed":
            args["confirm"] = True
        return event("t-"+uid, "task", at, **args)

    def test_mandatory_warnings_pinned_atomic_and_exact_utf8_budget(self):
        value = "合成蓝色；仅周末，检修除外。\n整个限定必须原样保留。"
        self.seed("pinned", value)
        self.publish(receipt("d-red", "red tile", anchor="warning", checked=True)+
                     receipt("d-blue", "blue tile", anchor="warning", checked=True))
        self.seed("large", "another optional record")
        self.assertEqual(self.c.call({"action":"read", "anchor":"warning", "day":DAY})["status"], "disputed")
        before = inventory(self.w.root)
        pins, snapshots = dict(self.c.session.pins), dict(self.c.session.snapshots)
        result = self.render()
        actual = rows(result)
        self.assertEqual([(label, r["anchor"]) for label, r in actual],
                         [("警示", "warning"), ("常驻", "pinned"), ("状态", "large")])
        self.assertEqual(actual[0][1]["status"], "disputed")
        self.assertNotIn("value", actual[0][1])
        self.assertEqual(actual[1][1]["value"], value)
        self.assertNotIn("RULE-FULL", result["text"])
        self.assertNotIn("SKILL-FULL", result["text"])
        self.assertNotIn("pin", result)
        self.assertNotIn("snapshot", result)
        self.assertTrue(result["navigation_only"])
        self.assertEqual(result["lines"], len(result["text"].splitlines()))
        self.assertEqual(result["bytes"], len(result["text"].encode("utf-8")))
        exact = self.render(budget=Budget(max_lines=3))
        self.assertEqual(rows(exact), actual[:2])
        self.assertTrue(exact["truncated"])
        by_bytes = self.render(budget=Budget(max_bytes=exact["bytes"]))
        self.assertEqual(by_bytes["text"], exact["text"])
        for budget in (Budget(max_lines=2), Budget(max_bytes=exact["bytes"]-1)):
            self.assertEqual(self.render(budget=budget), {"status":"budget_exceeded"})
        self.assertEqual(inventory(self.w.root), before)
        self.assertEqual(self.c.session.pins, pins)
        self.assertEqual(self.c.session.snapshots, snapshots)

    def test_parent_navigation_order_and_no_work_memory(self):
        tasks = ["wait", "active-a", "active-b", "planned", "exploring", "paused", "done", "dropped"]
        phases = ["awaiting_evidence", "active", "active", "planned", "exploring", "paused",
                  "completed", "dropped"]
        self.publish([self.task(t, phase) for t, phase in zip(tasks, phases)])
        parent = LoopRef("unit", "private", "active-a")
        plan = prepare_round_start(self.w, parent, "round-one", goal="Round-only goal")
        # Use the actual owner-prepared event and version, preserving the
        # synthetic publication clock rather than today's real wall clock.
        request = plan["request"]
        self.w.owner(request["level"], [{**item, "scope":plan["scope"],
                      "at":"2032-01-01T00:00:00Z"} for item in request["events"]],
                      expected=request["expected"])
        note = dict(goal="SYNTHETIC WORK FIELD", next="follow", ruled_out="no", constraints="local",
                    pointers="synthetic pointer")
        self.assertEqual(self.c.call({"action":"handoff", "task":"round-one", "level":"private",
                                      "content":note})["status"], "ready")
        parents = tuple(["round-one", *reversed(tasks), "not-present"])
        out = self.render(parents=parents)
        result = [r for label, r in rows(out) if label == "事务路标"]
        self.assertEqual([(r["task"], r["phase"]) for r in result],
                         [("wait", "awaiting_evidence"), ("active-a", "active"), ("active-b", "active")])
        self.assertNotIn("Round-only goal", out["text"])
        self.assertNotIn("SYNTHETIC WORK FIELD", out["text"])
        self.assertEqual(rows(self.render()), [])  # no trusted selection, no inferred parent
        two = self.render(parents=parents, budget=Budget(max_tasks=2))
        self.assertEqual([r["task"] for _, r in rows(two)], ["wait", "active-a"])

    def test_heat_competes_only_after_mandatory_and_parent(self):
        self.seed("pinned", "pinned tile")
        self.seed("old", "older tile", at=1)
        self.seed("warm", "newer tile", at=8)
        self.publish([self.task("parent", "active", at=8)])
        # Notice + pinned + parent + one optional row.
        request = dict(parents=("parent",), budget=Budget(max_lines=4))
        self.assertEqual([r.get("anchor", r.get("task")) for _, r in rows(self.render(**request))],
                         ["pinned", "parent", "warm"])
        self.publish([event("wake-old", "signal", 10, anchor="old", interaction="turn",
                            stage="mentioned", reference=2)])
        self.assertEqual([r.get("anchor", r.get("task")) for _, r in rows(self.render(**request))],
                         ["pinned", "parent", "old"])

    def test_passive_hint_caps_and_no_candidate_text_or_foreign_scope(self):
        anchors = ("candidate-a", "candidate-b", "candidate-c", "foreign", "other-scope")
        for key in anchors[:3]:
            value = "UNAPPROVED PROPOSAL "+key
            self.assertEqual(self.c.call({"action":"suggest","id":key,"anchor":key,
                                          "day":DAY,"value":value,"text":value})["status"], "assessed")
        self.publish(receipt("foreign", "FOREIGN AUTHOR CANDIDATE", anchor="foreign", when=DAY))
        self.publish([{**e, "scope":"neighbor"} for e in
                      receipt("neighbor", "NEIGHBOR MATERIAL", anchor="other-scope", when=DAY)])
        out = self.render(hints=anchors)
        hints = [(label, r) for label, r in rows(out) if label == "候选待核"]
        self.assertEqual([r["anchor"] for _, r in hints], list(anchors[:2]))
        self.assertTrue(all(set(row) == {"anchor","status","notice"} for _, row in hints))
        for forbidden in ("UNAPPROVED PROPOSAL", "FOREIGN AUTHOR", "NEIGHBOR MATERIAL", "intake_id"):
            self.assertNotIn(forbidden, out["text"])
        self.assertEqual(len(rows(self.render(hints=anchors, budget=Budget(hint_lines=1)))), 1)
        self.assertEqual(rows(self.render(hints=anchors,budget=Budget(hint_lines=0))), [])
        self.assertEqual(rows(self.render(hints=anchors,budget=Budget(fatigued=True))), [])
        self.assertEqual(rows(self.render()), [])

    def test_pending_withholds_pinned_old_value(self):
        self.seed("pinned", "OLD-FIXTURE")
        self.publish(receipt("new", "unreviewed new", anchor="pinned", when=DAY, day=10))
        result = self.render()
        self.assertNotIn("OLD-FIXTURE", result["text"])
        self.assertEqual(rows(result)[0][1]["status"], "pending")
        self.assertNotIn("value", rows(result)[0][1])

    def test_known_dispute_remains_mandatory_when_new_evidence_pending(self):
        self.publish(receipt("d-red","red tile",anchor="warning",checked=True)+
                     receipt("d-blue","blue tile",anchor="warning",checked=True))
        self.publish([event("awaiting-new","capture",10,origin="fixture",edition="v1",
                            text="new ordinary observation",targets=["warning"])])
        result = self.render()
        warning = next(row for _,row in rows(result) if row.get("anchor")=="warning")
        self.assertEqual(warning["status"],"disputed")
        self.assertTrue(warning["pending"])
        self.assertNotIn("value",warning)
        self.assertNotIn("red tile",result["text"])
        self.assertNotIn("blue tile",result["text"])
        self.assertEqual(self.render(budget=Budget(max_lines=2)),{"status":"budget_exceeded"})

    def test_revoked_paused_mixed_and_high_taint_do_not_deliver(self):
        self.seed("pinned", "ordinary fixture")
        self.assertEqual(self.render()["status"], "selected")
        self.c.gate.authorize(self.c.session, "unit", "private", allow=False)
        self.assertEqual(self.render(), {"status":"denied"})
        fresh = self.client()
        fresh.session.taint = "sensitive"
        self.assertEqual(self.render(c=fresh), {"status":"denied"})
        before = self.client()
        self.w.change(paused=True)
        self.assertEqual(self.render(c=before), {"status":"denied"})

        cfg = default_config("unit")
        cfg["levels"].append("public")
        other = Workspace.create(self.tmp/"mixed", cfg)
        # Real ordinary-looking Client on mixed storage must not downgrade.
        c = self.client(other)
        self.assertEqual(self.render(c=c), {"status":"denied"})
        self.assertEqual(self.load(c=c), {"status":"stale","navigation_only":True})
        self.assertEqual(self.put(c=c), {"status":"stale","navigation_only":True})
        self.assertEqual(list((other.root/"cache").iterdir()), [])

    def put(self, *, c=None, day=DAY, budget=Budget()):
        return materialize_layer1(c or self.c, day, budget=budget)

    def load(self, *, c=None, day=DAY, budget=Budget()):
        return read_layer1_cache(c or self.c, day, budget=budget)

    def packet_file(self, c=None):
        root = (c or self.c).w.root/"cache"
        paths = list(root.glob("layer1-*.json"))
        self.assertEqual(len(paths), 1)
        return paths[0]

    def test_snapshot_roundtrip_headers_byte_budget_and_delete_rebuild(self):
        self.seed("pinned", "合成资料，含完整限定")
        self.assertEqual(self.load(), {"status":"miss","navigation_only":True})
        before = inventory(self.w.root)
        self.assertEqual(self.put(), {"status":"stored","navigation_only":True})
        p = self.packet_file()
        raw = p.read_bytes()
        packet = parse(raw)
        expected = self.render()
        self.assertEqual(packet["navigation"], expected)
        header = packet["header"]
        self.assertEqual(header["format"], "layer1-navigation")
        self.assertEqual(header["vault_identity"], self.w.identity)
        self.assertEqual(header["scope"], "unit")
        self.assertEqual(header["allowed_levels"], ["private"])
        self.assertEqual(header["published_oids"], {"private":_git(self.w.paths["private"],
                                                                  "rev-parse", REF).strip().decode()})
        self.assertEqual(header["policy_id"],self.w.policy)
        self.assertEqual(header["context_epoch"],None)
        self.assertEqual(header["recovery_floors"],{"private":0})
        self.assertEqual(header["effective_day"],DAY)
        self.assertEqual(header["budget_spec"],asdict(Budget()))
        self.assertEqual(header["content_sha256"],sha(expected["text"].encode("utf8")))
        self.assertEqual(self.load(), expected)
        self.assertEqual(self.load(c=self.client()), expected)  # fresh authorized connection rechecks
        self.assertEqual(self.load(budget=Budget(max_bytes=7000)), {"status":"stale","navigation_only":True})
        self.assertEqual({k:v for k,v in inventory(self.w.root).items() if not k.startswith("cache/")},
                         before)
        rmtree(self.w.root/"cache")  # only this isolated fixture's disposable cache
        self.assertEqual(self.load(), {"status":"miss","navigation_only":True})
        self.assertEqual(self.put(), {"status":"stored","navigation_only":True})
        self.assertEqual(self.packet_file().read_bytes(), raw)
        self.assertEqual(self.load(), expected)
        self.assertFalse(self.c.session.pins)
        self.assertFalse(self.c.session.snapshots)

    def test_store_only_fixed_ack_and_monotonic_delivery_taint(self):
        self.seed("pinned", "ordinary private fixture")
        stored = {"status": "stored", "navigation_only": True}
        fresh = self.client()
        self.assertEqual(fresh.session.taint, "public")
        self.assertEqual(self.put(c=fresh), stored)
        self.assertEqual(fresh.session.taint, "public")
        # A separate already-authorized ordinary reader actually receives
        # the navigation, including text and metadata, and becomes private.
        reader = self.client()
        self.assertEqual(reader.session.taint, "public")
        cached = self.load(c=reader)
        self.assertEqual(cached["status"], "selected")
        self.assertIn("ordinary private fixture", cached["text"])
        self.assertEqual(reader.session.taint, "private")
        self.assertEqual(self.put(c=reader), stored)
        self.assertEqual(reader.session.taint, "private")
        self.assertEqual(self.load(c=reader, day="2032-01-11"),
                         {"status": "stale", "navigation_only": True})
        self.assertEqual(reader.session.taint, "private")
        self.assertEqual(self.render(c=fresh), cached)
        self.assertEqual(fresh.session.taint, "private")
        self.assertEqual(self.put(c=fresh), stored)
        self.assertEqual(fresh.session.taint, "private")
        self.assertFalse(reader.session.pins or reader.session.snapshots)
        self.assertFalse(fresh.session.pins or fresh.session.snapshots)

    def test_projection_budget_status_retains_conservative_taint(self):
        self.seed("pinned", "ordinary private fixture")
        tiny = Budget(max_lines=1)  # notice fits, mandatory pinned row does not
        renderer = self.client()
        self.assertEqual(renderer.session.taint, "public")
        self.assertEqual(self.render(c=renderer, budget=tiny),
                         {"status": "budget_exceeded"})
        self.assertEqual(renderer.session.taint, "private")
        writer = self.client()
        self.assertEqual(writer.session.taint, "public")
        self.assertEqual(self.put(c=writer, budget=tiny),
                         {"status": "budget_exceeded", "navigation_only": True})
        self.assertEqual(writer.session.taint, "private")
        self.assertFalse(list((self.w.root/"cache").iterdir()))

    def test_snapshot_publication_cross_day_and_packed_ref(self):
        self.seed("pinned", "day-ten state")
        self.seed("future", "day-eleven state", anchor="pinned", when="2032-01-11", at=10)
        self.assertEqual(self.put()["status"], "stored")
        old = self.load()
        self.assertIn("day-ten state", old["text"])
        self.assertNotIn("day-eleven state", old["text"])
        self.assertEqual(self.load(day="2032-01-11"), {"status":"stale","navigation_only":True})
        self.assertIn("day-eleven state", self.render(day="2032-01-11")["text"])
        ledger = self.w.paths["private"]
        oid = _git(ledger, "rev-parse", REF)
        _git(ledger, "pack-refs", "--all")  # only this generated bare repository
        self.assertEqual(_git(ledger,"rev-parse",REF),oid)
        self.assertEqual(self.load(),old)  # same authoritative physical archive, no manual ref parser
        self.seed("new", "new published state", at=10)
        self.assertEqual(self.load(), {"status":"stale","navigation_only":True})
        self.assertEqual(self.put()["status"],"stored")
        self.assertIn("new published state",self.load()["text"])

    def test_old_and_unknown_packet_format_is_stale_until_explicit_rebuild(self):
        self.seed("pinned", "synthetic navigation")
        self.assertEqual(self.put()["status"], "stored")
        p = self.packet_file()
        expected = self.load()
        packet = parse(p.read_bytes())
        before = {k:v for k,v in inventory(self.w.root).items() if not k.startswith("cache/")}
        for tag in ("layer1-navigation-v1", "other"):
            with self.subTest(tag=tag):
                packet["header"]["format"] = tag
                p.write_bytes(stable(packet))
                self.assertEqual(self.load(), {"status": "stale", "navigation_only": True})
                self.assertEqual(self.put()["status"], "stored")
                self.assertEqual(self.load(), expected)
                self.assertEqual(parse(p.read_bytes())["header"]["format"], "layer1-navigation")
        self.assertEqual({k:v for k,v in inventory(self.w.root).items() if not k.startswith("cache/")},
                         before)

    def test_cache_corruption_even_when_self_hash_matches(self):
        self.seed("pinned", "known ordinary fixture")
        self.assertEqual(self.put()["status"],"stored")
        p = self.packet_file()
        original = p.read_bytes()
        p.write_bytes(original[:-1])
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        # A syntactically ordinary but incorrect synthetic navigation packet
        # cannot certify itself. Fresh source/projection equality is required.
        packet = parse(original)
        packet["navigation"]["text"] = packet["navigation"]["text"].replace("known ordinary fixture",
                                                                           "other ordinary fixture")
        packet["header"]["content_sha256"] = sha(packet["navigation"]["text"].encode("utf8"))
        p.write_bytes(stable(packet))
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        p.write_bytes(original)
        self.assertEqual(self.load()["status"],"selected")
    def test_cache_link_refusal(self):
        self.seed("pinned","ordinary fixture")
        self.assertEqual(self.put()["status"],"stored")
        p = self.packet_file()
        p.unlink()
        target = self.tmp/"outside-fixture.txt"
        target.write_bytes(b"outside ordinary fixture")
        try:
            p.symlink_to(target)
        except OSError:
            self.skipTest("symbolic link creation unavailable on this environment")
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(),{"status":"stale","navigation_only":True})
        self.assertTrue(p.is_symlink())
        self.assertEqual(target.read_bytes(),b"outside ordinary fixture")

    def test_cache_hardlink_refusal(self):
        self.seed("pinned","ordinary fixture")
        self.assertEqual(self.put()["status"],"stored")
        p = self.packet_file()
        original = p.read_bytes()
        p.unlink()
        target = self.tmp/"other.txt"
        target.write_bytes(original)
        try:
            os.link(target, p)
        except OSError:
            self.skipTest("hard link creation unavailable on this environment")
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(),{"status":"stale","navigation_only":True})
        self.assertEqual(target.read_bytes(),original)
    def test_cache_directory_link_refusal(self):
        self.seed("pinned","directory fixture")
        self.assertEqual(self.put()["status"],"stored")
        folder = self.w.root/"cache"
        initial = inventory(folder)
        moved = self.tmp/"other-cache"
        folder.rename(moved)
        try:
            folder.symlink_to(moved,target_is_directory=True)
        except OSError:
            moved.rename(folder)
            self.skipTest("directory symbolic link creation unavailable on this environment")
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(),{"status":"stale","navigation_only":True})
        self.assertEqual(inventory(moved),initial)
        self.assertTrue(folder.is_symlink())

    def test_directory_identity_change_before_binding_refuses_io(self):
        self.seed("pinned", "ordinary directory consistency fixture")
        self.assertEqual(self.put()["status"], "stored")
        folder = self.w.root/"cache"
        original = self.packet_file().read_bytes()
        for write in (False, True):
            with self.subTest(write=write):
                other = self.tmp/"replacement-cache"
                other.mkdir()
                (other/"ordinary.txt").write_bytes(b"separate synthetic directory")
                parked = self.tmp/"previous-cache"
                before = inventory(folder)
                unrelated = inventory(other)
                bind = layer1._child_directory

                @contextmanager
                def changed(binding, path):
                    # A normal directory replacement before the handle is opened
                    # is not the directory whose identity was verified earlier.
                    folder.rename(parked)
                    other.rename(folder)
                    with bind(binding, path) as bound:
                        yield bound

                with patch.object(layer1, "_child_directory", changed), \
                        patch.object(layer1._CacheLocation, "open", autospec=True) as opened:
                    out = self.put() if write else self.load()
                self.assertEqual(out, {"status":"stale", "navigation_only":True})
                opened.assert_not_called()
                self.assertEqual(inventory(folder), unrelated)
                self.assertEqual(inventory(parked), before)
                folder.rename(other)
                parked.rename(folder)
                rmtree(other)
        self.assertEqual(self.packet_file().read_bytes(), original)
        self.assertEqual(self.load()["status"], "selected")

    def test_bound_directory_stays_consistent_when_path_changes(self):
        self.seed("pinned", "ordinary bound directory fixture")
        self.assertEqual(self.put()["status"], "stored")
        folder = self.w.root/"cache"
        cached_name = self.packet_file().name
        for write in (False, True):
            with self.subTest(write=write):
                other = self.tmp/"new-cache"
                other.mkdir()
                (other/cached_name).write_bytes(b"separate ordinary fixture")
                parked = self.tmp/"old-cache"
                before = inventory(folder)
                unrelated = inventory(other)
                original_open = layer1._CacheLocation.open
                original_fdopen = os.fdopen
                opened_identity, descriptors, streams = [], set(), []
                replaced = False

                def check_binding(target, name, flags, mode=0o600):
                    nonlocal replaced
                    if not opened_identity:
                        # Native directory binding either prevents ordinary
                        # replacement (Windows) or anchors IO to the original
                        # directory object (POSIX), not the new pathname.
                        try:
                            folder.rename(parked)
                        except OSError:
                            if os.name != "nt":
                                raise
                        else:
                            replaced = True
                            other.rename(folder)
                    fd = original_open(target, name, flags, mode)
                    opened_identity.append(os.fstat(fd))
                    descriptors.add(fd)
                    return fd

                def track_stream(fd, *args, **kwargs):
                    if fd in descriptors:
                        streams.append(args[0])
                    return original_fdopen(fd, *args, **kwargs)

                with patch.object(layer1._CacheLocation, "open", check_binding), \
                        patch.object(layer1.os, "fdopen", track_stream):
                    out = self.put() if write else self.load()
                self.assertTrue(opened_identity)
                if os.name == "nt":
                    # The normal rename must have been prevented by the
                    # non-delete-shared directory handles on this platform.
                    self.assertFalse(replaced)
                    self.assertEqual(out["status"], "stored" if write else "selected")
                    self.assertIn("rb", streams)
                    if write:
                        self.assertIn("wb", streams)
                    self.assertEqual(inventory(other), unrelated)
                    self.assertEqual(inventory(folder), before)
                else:
                    self.assertTrue(replaced)
                    self.assertEqual(out, {"status":"stale", "navigation_only":True})
                    self.assertEqual(streams, [])  # no cache content IO after detecting mismatch
                    self.assertEqual(inventory(folder), unrelated)
                    self.assertEqual(inventory(parked), before)
                    if not write:
                        self.assertTrue(os.path.samestat(opened_identity[0],
                                                       (parked/cached_name).lstat()))
                    else:
                        self.assertEqual(opened_identity[0].st_size, 0)
                    folder.rename(other)
                    parked.rename(folder)
                rmtree(other)
        self.assertEqual(self.load()["status"], "selected")

    def test_cache_hit_rechecks_archive_and_refuses_live_revocation(self):
        self.seed("pinned","ordinary fixture")
        self.assertEqual(self.put()["status"],"stored")
        g = self.c.gate
        with patch.object(g,"_archive",wraps=g._archive) as calls:
            self.assertEqual(self.load()["status"],"selected")
        self.assertGreaterEqual(calls.call_count,2)  # actual archive calls on a warm cache
        archive = g._archive
        count = 0
        def revoke_after_read(level):
            nonlocal count
            count += 1
            raw = archive(level)
            if count == 2:
                g.revoke(self.c.session)
            return raw
        with patch.object(g,"_archive",side_effect=revoke_after_read):
            self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertFalse(self.c.session.pins)
        self.assertFalse(self.c.session.snapshots)

    def test_cache_revocation_context_policy_and_workspace_flags(self):
        self.seed("pinned","ordinary fixture")
        self.assertEqual(self.put()["status"],"stored")
        path = self.packet_file()
        original = path.read_bytes()
        self.c.gate.authorize(self.c.session,"unit","private",allow=False)
        self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(),{"status":"stale","navigation_only":True})
        fresh = self.client()
        fresh.session.taint = "sensitive"
        self.assertEqual(self.load(c=fresh),{"status":"stale","navigation_only":True})
        self.assertEqual(path.read_bytes(), original)
        good = self.client()
        for flag in ("incomplete","quarantined"):
            marker = self.w.root/flag
            marker.write_bytes(b"1")  # isolated synthetic workspace state
            self.assertEqual(self.load(c=good),{"status":"stale","navigation_only":True})
            self.assertEqual(self.put(c=good),{"status":"stale","navigation_only":True})
            marker.unlink()
        self.assertTrue(self.w.rotate_context("unit"))
        self.assertEqual(self.load(c=good),{"status":"stale","navigation_only":True})
        newer = self.client(Workspace(self.w.root))
        self.assertEqual(self.load(c=newer),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(c=newer)["status"],"stored")
        self.assertIsNotNone(parse(path.read_bytes())["header"]["context_epoch"])
        paused = newer.w.change(paused=True)
        self.assertEqual(self.load(c=newer),{"status":"stale","navigation_only":True})
        resumed = self.client(paused.change(paused=False))
        self.assertEqual(self.load(c=resumed),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(c=resumed)["status"],"stored")
        self.assertEqual(self.load(c=resumed)["status"],"selected")

    def test_same_ref_missing_actual_synthetic_source_never_returns_cache(self):
        self.seed("pinned", "ordinary published fixture")
        self.assertEqual(self.put()["status"],"stored")
        original = self.load()
        ledger = self.w.paths["private"]
        # Temporarily make exactly one generated fixture blob unavailable.
        # The published ref is unchanged; the real archived bytes cannot be read.
        oid = _git(ledger,"rev-parse",REF).strip().decode()
        entry = _git(ledger,"ls-tree","-r",oid,"objects").splitlines()[0]
        blob = entry.split(b"\t")[0].split()[-1].decode()
        obj = ledger/"objects"/blob[:2]/blob[2:]
        parked = self.tmp/"fixture-object"
        obj.rename(parked)
        try:
            self.assertEqual(_git(ledger,"rev-parse",REF).strip().decode(),oid)
            self.assertEqual(self.load(),{"status":"stale","navigation_only":True})
            self.assertEqual(self.render(),{"status":"pending"})
        finally:
            parked.rename(obj)
        self.assertEqual(self.load(),original)

    def test_actual_restore_floors_and_cached_old_generation(self):
        self.seed("pinned", "original ordinary fixture")
        self.assertEqual(self.put(), {"status": "stored", "navigation_only": True})
        p = self.packet_file()
        old = p.read_bytes()
        old_header = parse(old)["header"]
        old_profile = asdict(self.c.session.profile)
        self.assertEqual(old_profile["device_id"], self.w.device_id)
        self.assertEqual(old_header["profile_id"], sha(stable(old_profile)))
        kit = Kit.create(self.tmp/"kit", self.w)
        archive, dest = self.tmp/"archive", self.tmp/"restored"
        kit.backup(self.w, archive)
        source = self.w.change(paused=True)
        self.assertFalse(source.active())
        result = kit.restore(archive, dest)
        self.assertEqual(result["status"], "verified_paused")
        restored = Workspace(dest)
        self.assertFalse(restored.active())
        self.assertEqual(restored.identity, self.w.identity)
        self.assertNotEqual(restored.device_id, self.w.device_id)
        self.assertEqual(restored.state["floors"], result["counts"])
        resumed = self.client(restored.change(paused=False))
        new_profile = asdict(resumed.session.profile)
        self.assertEqual(new_profile, {**old_profile, "device_id": restored.device_id})
        profile_id = sha(stable(new_profile))
        self.assertNotEqual(profile_id, old_header["profile_id"])
        level = "private"
        self.assertEqual(old_header["vault_identity"], resumed.w.identity)
        self.assertEqual(old_header["scope"], resumed.scope)
        self.assertEqual(old_header["allowed_levels"], [level])
        self.assertEqual(resumed.w.config["levels"], [level])
        self.assertEqual(resumed.w.config["scopes"][resumed.scope], level)
        cache_dir = dest/"cache"
        self.assertEqual(set(cache_dir.iterdir()), set())
        self.assertEqual(self.load(c=resumed), {"status": "miss", "navigation_only": True})

        # The old disposable fixture belongs to the old effective profile.
        # The default restored device has its own legitimate namespace.
        old_path = cache_dir/p.name
        old_path.write_bytes(old)
        before = set(cache_dir.iterdir())
        self.assertEqual(before, {old_path})
        self.assertEqual(self.load(c=resumed), {"status": "miss", "navigation_only": True})
        self.assertEqual(set(cache_dir.iterdir()), before)
        self.assertEqual(old_path.read_bytes(), old)
        self.assertEqual(p.read_bytes(), old)

        fresh_name = "layer1-" + sha(stable([
            resumed.w.identity, resumed.scope, level, profile_id
        ])) + ".json"
        fresh_path = cache_dir/fresh_name
        self.assertNotEqual(fresh_path, old_path)
        self.assertEqual(self.put(c=resumed), {"status": "stored", "navigation_only": True})
        self.assertEqual(set(cache_dir.iterdir()), before | {fresh_path})
        self.assertEqual(old_path.read_bytes(), old)
        self.assertEqual(p.read_bytes(), old)
        packet = parse(fresh_path.read_bytes())
        header = packet["header"]
        self.assertEqual(header["profile_id"], profile_id)
        for field in ("vault_identity", "scope", "allowed_levels"):
            self.assertEqual(header[field], old_header[field])
        self.assertEqual(header["recovery_floors"], result["counts"])
        self.assertEqual(header["recovery_floors"], resumed.w.state["floors"])
        self.assertGreater(header["recovery_floors"][level], 0)
        loaded = self.load(c=resumed)
        self.assertEqual(loaded["status"], "selected")
        self.assertEqual(loaded, packet["navigation"])
        self.assertIn("original ordinary fixture", loaded["text"])
        self.assertEqual(old_path.read_bytes(), old)
        self.assertEqual(p.read_bytes(), old)

    def test_same_logical_device_restore_rejects_old_packet_in_current_namespace(self):
        # Explicit owner-controlled fixture profile, never a copied node.json
        # or previous session. Restore still creates a distinct local node;
        # the configured effective profile identifies the same logical device.
        cfg = default_config("unit")
        cfg["profiles"]["local"]["device_id"] = "fixture-same-device"
        cfg["navigation"] = {"unit": {"pinned": ["pinned"]}}
        source = Workspace.create(self.tmp/"same-device-vault", cfg)
        client = self.client(source)
        self.publish(receipt("same-device", "ordinary same-device fixture",
                             anchor="pinned", when="2032-01-01", day=1) +
                     [review("same-device", ["same-device"], anchor="pinned",
                             when="2032-01-01", uid="review-same-device", day=1)], w=source)
        self.assertEqual(self.put(c=client), {"status": "stored", "navigation_only": True})
        source_path = self.packet_file(client)
        old = source_path.read_bytes()
        old_header = parse(old)["header"]
        old_profile = asdict(client.session.profile)
        self.assertEqual(old_profile["device_id"], "fixture-same-device")
        profile_id = sha(stable(old_profile))
        self.assertEqual(old_header["profile_id"], profile_id)

        kit = Kit.create(self.tmp/"same-device-kit", source)
        archive, dest = self.tmp/"same-device-archive", self.tmp/"same-device-restored"
        kit.backup(source, archive)
        self.assertFalse(source.change(paused=True).active())
        result = kit.restore(archive, dest)
        self.assertEqual(result["status"], "verified_paused")
        restored = Workspace(dest)
        self.assertFalse(restored.active())
        self.assertEqual(restored.identity, source.identity)
        self.assertNotEqual(restored.device_id, source.device_id)
        self.assertNotEqual(restored.policy, old_header["policy_id"])
        self.assertEqual(restored.state["floors"], result["counts"])
        resumed = self.client(restored.change(paused=False))
        self.assertEqual(asdict(resumed.session.profile), old_profile)
        self.assertEqual(sha(stable(asdict(resumed.session.profile))), profile_id)
        self.assertEqual(resumed.scope, old_header["scope"])
        self.assertEqual(resumed.w.config["levels"], old_header["allowed_levels"])
        self.assertEqual(resumed.w.config["scopes"][resumed.scope], "private")
        cache_dir = dest/"cache"
        expected_name = "layer1-" + sha(stable([
            resumed.w.identity, resumed.scope, "private", profile_id
        ])) + ".json"
        self.assertEqual(source_path.name, expected_name)
        self.assertEqual(set(cache_dir.iterdir()), set())
        self.assertEqual(self.load(c=resumed), {"status": "miss", "navigation_only": True})

        # Same currently authorized namespace: the old disposable fixture is
        # still stale under the real restored combination (floors, policy
        # and publication), not evidence of an isolated floor-only cause.
        path = cache_dir/expected_name
        path.write_bytes(old)
        self.assertEqual(set(cache_dir.iterdir()), {path})
        self.assertEqual(self.load(c=resumed), {"status": "stale", "navigation_only": True})
        self.assertEqual(path.read_bytes(), old)
        self.assertEqual(source_path.read_bytes(), old)
        self.assertEqual(self.put(c=resumed), {"status": "stored", "navigation_only": True})
        self.assertEqual(set(cache_dir.iterdir()), {path})
        self.assertNotEqual(path.read_bytes(), old)
        packet = parse(path.read_bytes())
        header = packet["header"]
        for field in ("vault_identity", "scope", "allowed_levels", "profile_id"):
            self.assertEqual(header[field], old_header[field])
        self.assertEqual(header["recovery_floors"], result["counts"])
        self.assertEqual(header["recovery_floors"], resumed.w.state["floors"])
        self.assertGreater(header["recovery_floors"]["private"], 0)
        self.assertNotEqual(header["recovery_floors"], old_header["recovery_floors"])
        self.assertEqual(header["policy_id"], resumed.w.policy)
        self.assertNotEqual(header["policy_id"], old_header["policy_id"])
        loaded = self.load(c=resumed)
        self.assertEqual(loaded["status"], "selected")
        self.assertEqual(loaded, packet["navigation"])
        self.assertIn("ordinary same-device fixture", loaded["text"])
        self.assertEqual(source_path.read_bytes(), old)

    def test_cache_single_public_and_protected_admitted_workspace_fail_closed(self):
        cfg = default_config("unit")
        cfg["levels"] = ["public"]
        cfg["scopes"]["unit"] = "public"
        pub = Workspace.create(self.tmp/"public",cfg)
        c = self.client(pub)
        self.publish(receipt("public","plain public fixture",anchor="pinned")+
                     [review("public",["public"],anchor="pinned")],w=pub,level="public")
        self.assertEqual(self.put(c=c)["status"],"stored")
        self.assertIn("plain public fixture",self.load(c=c)["text"])
        self.assertEqual(parse(self.packet_file(c).read_bytes())["header"]["allowed_levels"],["public"])

        cfg = default_config("unit")
        cfg["levels"],cfg["scopes"]["unit"],cfg["admitted"]=["sensitive"],"sensitive",True
        high = Profile("reader","fixture","trusted-synth",("unit",), clearance="sensitive",
                       model_limit="sensitive",environment_limit="sensitive",automatic="sensitive")
        cfg["profiles"]["local"] = {**asdict(high),"scopes":["unit"]}
        protected = Workspace.create(self.tmp/"protected",cfg)
        p = self.client(protected)
        self.assertEqual(self.render(c=p),{"status":"denied"})
        self.assertEqual(self.load(c=p),{"status":"stale","navigation_only":True})
        self.assertEqual(self.put(c=p),{"status":"stale","navigation_only":True})
        self.assertEqual(list((protected.root/"cache").iterdir()),[])

    def test_scope_membership_binding_and_no_cache_text_cross_scope(self):
        cfg = default_config("unit")
        cfg["scopes"]["neighbor"] = "private"
        cfg["profiles"]["local"]["scopes"] += ["neighbor"]
        w = Workspace.create(self.tmp/"scoped",cfg)
        self.publish(receipt("one","unit fixture",anchor="color")+
                     [review("one",["one"],anchor="color")],w=w)
        self.publish([{**e,"scope":"neighbor"} for e in
                      receipt("two","neighbor fixture",anchor="color")+
                      [review("two",["two"],anchor="color",uid="review-two")]],w=w)
        a,b = self.client(w),self.client(w,scope="neighbor")
        self.assertEqual(self.put(c=a)["status"],"stored")
        self.assertEqual(self.load(c=b),{"status":"miss","navigation_only":True})
        self.assertEqual(self.put(c=b)["status"],"stored")
        self.assertIn("unit fixture",self.load(c=a)["text"])
        self.assertNotIn("neighbor fixture",self.load(c=a)["text"])
        self.assertIn("neighbor fixture",self.load(c=b)["text"])
        self.assertNotIn("unit fixture",self.load(c=b)["text"])



    def test_standard_zipapp_external_trusted_component(self):
        root = self.tmp/"outside"
        root.mkdir()
        program = root/"memorystrata.pyz"
        builder = Path(__file__).resolve().parents[1]/"tools"/"build_zipapp.py"
        subprocess.run([sys.executable,"-I",str(builder),str(program)],check=True,timeout=60)
        # Use the built portable module and a separate real subprocess
        # outside the source tree. This is not a model-facing CLI operation.
        source = r"""
import json, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from memorystrata.client import Client
from memorystrata.workspace import Workspace, default_config
from memorystrata.layer1_cache import render_layer1, materialize_layer1, read_layer1_cache
w=Workspace.create(Path("synthetic-vault"),default_config("unit"))
def event(uid,op,**data):
    return dict(id=uid,op=op,scope="unit",at="2032-01-01T00:00:00Z",data=data)
value="portable synthetic tile"
w.owner("private",[
    event("source","capture",origin="fixture",edition="v1",text=value,targets=["color"],authority=False,independent=True,source="pair"),
    event("assess-one","assess",receipt="source",outcome="ok",claims=[
        dict(id="one",when="2032-01-01",anchor="color",grade="direct",fragment=value,value=value)]),
    event("review-one","review",actor="owner",anchor="color",when="2032-01-01",choose="one",
          reviewed=["one"],reason="checked synthetic source")],expected=0)
c=Client(w,"unit")
try:
    assert c.session.taint=="public"
    assert materialize_layer1(c,"2032-01-10")=={"status":"stored","navigation_only":True}
    assert c.session.taint=="public"
    live=render_layer1(c,"2032-01-10")
    assert c.session.taint=="private"
    assert materialize_layer1(c,"2032-01-10")=={"status":"stored","navigation_only":True}
    assert c.session.taint=="private"
    cached=read_layer1_cache(c,"2032-01-10")
    assert cached==live and cached["navigation_only"] and cached["status"]=="selected"
    assert value in cached["text"]
    assert not c.session.pins and not c.session.snapshots
    exact=c.call({"action":"read","anchor":"color","day":"2032-01-10"})
    assert exact["value"]==value and c.call({"action":"check","pin":exact["pin"],"day":"2032-01-10"})=={"status":"ready"}
    print(json.dumps({"status":"verified","module":"layer1_cache","navigation_only":True}))
finally:
    c.close()
"""
        run = subprocess.run([sys.executable,"-I","-c",source,str(program)],cwd=root,
                             capture_output=True,timeout=120)
        self.assertEqual(run.returncode,0,run.stderr.decode("utf8",errors="replace"))
        self.assertEqual(json.loads(run.stdout),
                         {"status":"verified","module":"layer1_cache","navigation_only":True})



@unittest.skipUnless(which("git"), "requires Git")
class ControlledNavigationProjectionTests(unittest.TestCase):
    def test_unbound_navigation_and_unapproved_cache_route_never_deliver(self):
        from test_security_local_bound import WorkspaceLocalBinding
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", WorkspaceLocalBinding().config(), device_id="node-fixture")
        c = Client(w, "unit")
        self.addCleanup(c.close)
        self.assertEqual(render_layer1(c, DAY), {"status": "pending"})
        self.assertEqual(materialize_layer1(c, DAY)["status"], "stale")
        self.assertEqual(read_layer1_cache(c, DAY)["status"], "stale")
        self.assertEqual(list((w.root/"cache").iterdir()), [])
        self.assertEqual(w.broker.stores["private"].read().version, 0)


if __name__ == "__main__":
    unittest.main()
