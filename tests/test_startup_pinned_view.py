"""Synthetic race, damage and authorization cases for an ephemeral startup view."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import memorystrata.access as access
from memorystrata.access import Profile
from memorystrata.client import Client
from memorystrata.git_bridge import _git, _pinned_commit
from memorystrata.workspace import Workspace, default_config
from test_access import ASK, DAY, record
from test_journal import receipt
from test_workspace import task

START = {"action":"start","day":DAY,"required":["channel"]}


def canonical(value):
    return {k:v for k,v in value.items() if k != "snapshot"}


@unittest.skipUnless(which("git"), "requires Git")
class RequiredNotices(unittest.TestCase):
    verify = {"status": "pending", "reason": "verify_change", "action_status": "verify_change"}
    precision = {"status": "pending", "reason": "time_precision_required"}

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        cfg = default_config("unit")
        cfg.update(levels=["private", "sensitive"], admitted=True)
        cfg["profiles"]["local"].update(clearance="sensitive", environment_limit="sensitive",
                                        model_limit="sensitive")
        cfg["skills"] = [{"name": "upper", "scope": "unit", "level": "sensitive",
                          "trigger": "test", "body": "synthetic", "kind": "procedure", "satisfied_by": []}]
        self.w = Workspace.create(root, cfg)
        self.w.owner("private", record("old", "blue", "2032-01-01")
                     + record("timed", "red", DAY + "T12:00:00Z", anchor="clock")
                     + receipt("waiting", "green", anchor="inbox")[:1], expected=0)
        self.w.owner("sensitive", receipt("change", "yellow", when=DAY)
                     + record("later", "blue", DAY + "T08:00:00Z", anchor="later"), expected=0)

    def client(self, allow=True):
        client = Client(Workspace(self.w.root), "unit")
        self.addCleanup(client.close)
        if allow is not None:
            client.gate.authorize(client.session, "unit", "sensitive", allow=allow)
        return client

    def assert_notice(self, client, request, expected, level="public"):
        session = client.session
        focus = (session.active_scope, session.active_level, session.active_task, session.active_note)
        self.assertEqual(client.call(request), expected)
        self.assertEqual(session.taint, level)
        self.assertFalse(session.snapshots)
        self.assertFalse(session.pins)
        self.assertEqual((session.active_scope, session.active_level,
                          session.active_task, session.active_note), focus)

    def test_start_matches_direct_recall_for_verify_change(self):
        for action in ("recall", "start"):
            with self.subTest(action=action):
                self.assert_notice(self.client(), {**START, "action": action}, self.verify, "sensitive")

    def test_precision_counts_only_the_first_blocking_dependency(self):
        # Recall resolves required keys in sorted order. Neither the other
        # blocked key nor the unreturned sensitive skill counts as delivered.
        self.assert_notice(self.client(), {**START, "required": ["later", "clock"]},
                           self.precision, "private")
        self.assert_notice(self.client(), {**START, "required": ["later"]},
                           self.precision, "sensitive")

    def test_plain_failures_and_permission_prompt_do_not_raise_taint(self):
        self.assert_notice(self.client(allow=None), START, ASK)
        self.assert_notice(self.client(allow=False), START, {"status": "denied"})
        self.assert_notice(self.client(), {**START, "required": ["inbox"]}, {"status": "pending"})

    def test_notice_preserves_prior_level_and_focus(self):
        client = self.client()
        session = client.session
        client.w.guidance(session, "unit")
        self.assertEqual(session.taint, "sensitive")
        store = client.gate.stores["private"]
        store.commit([task("begin", "active", tid="prior")], expected=store.read().version)
        board = client.call({"action": "board", "day": DAY, "task": "prior"})
        self.assertEqual(board["self"]["task"], "prior")
        self.assert_notice(client, {**START, "required": ["clock"]}, self.precision, "sensitive")

    def test_view_change_after_resolution_withholds_the_reason(self):
        for change in ("grant", "session", "policy", "floor"):
            client = self.client()
            gate, session = client.gate, client.session
            recall = client.nav.recall

            def invalidate(*args, **kwargs):
                result = recall(*args, **kwargs)
                self.assertEqual(result, self.verify)
                if change == "grant":
                    gate.authorize(session, "unit", "sensitive", allow=False)
                elif change == "session":
                    gate.revoke(session)
                elif change == "policy":
                    gate.policy = "replaced"
                else:
                    gate.floors["private"] = 1000
                return result

            with self.subTest(change=change), patch.object(client.nav, "recall", side_effect=invalidate):
                self.assert_notice(client, START, {"status": "pending"})

    def test_publication_after_resolution_withholds_the_reason(self):
        client = self.client()
        recall = client.nav.recall
        store = client.gate.stores["private"]
        version = store.read().version

        def publish(*args, **kwargs):
            result = recall(*args, **kwargs)
            self.assertEqual(result, self.precision)
            store.commit(record("next", "blue", "2032-01-06", anchor="clock"), expected=version)
            return result

        with patch.object(client.nav, "recall", side_effect=publish):
            self.assert_notice(client, {**START, "required": ["clock"]}, {"status": "pending"})


@unittest.skipUnless(which("git"), "requires Git")
class OrdinaryStartup(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        w = Workspace.create(root, default_config("unit"))
        w.owner("private", record("old", "blue", DAY), expected=0)
        self.c = Client(Workspace(root), "unit")
        self.addCleanup(self.c.close)
        self.g = self.c.gate
        # Exercise the large-archive path with a small, real Git fixture.
        self.enterContext(patch.object(access, "MAX_VERIFIED_TREE_BYTES", 1))

    def test_uncached_start_replays_once_but_rereads_archive_each_time(self):
        with patch.object(self.g, "_archive", wraps=self.g._archive) as reads, \
                patch.object(access, "read_snapshot", wraps=access.read_snapshot) as replay:
            first = self.c.call(START)
            second = self.c.call(START)
        self.assertEqual(first["items"][0]["value"], "blue")
        self.assertEqual(canonical(first), canonical(second))
        self.assertNotEqual(first["snapshot"], second["snapshot"])
        self.assertEqual(reads.call_count, 4)
        self.assertEqual(replay.call_count, 2)
        self.assertFalse(self.g._verified)
        self.assertFalse(self.c.session.direct_reads)

    def test_second_read_must_match_even_if_git_ref_was_unchanged(self):
        original = self.g._archive
        oid, raw = original("private")
        # Extra tar padding parses to the same logical snapshot.
        for limit in (1, len(raw) + 512):
            with self.subTest(limit=limit), patch.object(access, "MAX_VERIFIED_TREE_BYTES", limit), \
                    patch.object(self.g, "_archive", side_effect=[(oid, raw), (oid, raw + bytes(512))]):
                self.assertEqual(self.c.call(START), {"status": "pending"})
        self.assertFalse(self.c.session.snapshots)
        self.assertFalse(self.c.session.pins)

    def test_small_warm_start_keeps_normal_snapshot_rechecks(self):
        with patch.object(access, "MAX_VERIFIED_TREE_BYTES", 1024 * 1024), \
                patch.object(self.g, "_revalidate_request", side_effect=AssertionError("extra Git checks")), \
                patch.object(self.g, "_archive", wraps=self.g._archive) as reads, \
                patch.object(access, "read_snapshot", wraps=access.read_snapshot) as replay:
            first = self.c.call(START)
            second = self.c.call(START)
        self.assertEqual(first["status"], "selected")
        self.assertEqual(canonical(first), canonical(second))
        self.assertEqual(reads.call_count, 4)
        self.assertEqual(replay.call_count, 1)

    def test_changed_recovery_floor_blocks_reuse(self):
        recall = self.c.nav.recall

        def raise_floor(*args, **kwargs):
            self.g.floors["private"] = 100
            return recall(*args, **kwargs)

        with patch.object(self.c.nav, "recall", side_effect=raise_floor):
            self.assertEqual(self.c.call(START), {"status": "pending"})
        self.assertFalse(self.c.session.snapshots)

    def test_grant_withdrawn_during_guidance_withholds_the_whole_slice(self):
        guidance = self.c.w.guidance

        def withdraw(*args, **kwargs):
            result = guidance(*args, **kwargs)
            self.assertEqual(result["status"], "ready")
            self.g.authorize(self.c.session, "unit", "private", allow=False)
            return result

        for budget in (4096, 1):
            with self.subTest(budget=budget), patch.object(self.c.w, "guidance", side_effect=withdraw):
                self.g.authorize(self.c.session, "unit", "private", allow=True)
                reply = self.c.call({"action": "start", "day": DAY, "budget": budget})
                self.assertEqual(reply, {"status": "pending"})
                self.assertFalse(self.c.session.snapshots)
                self.assertEqual(self.c.session.taint, "public")
                self.assertIsNone(self.c.session.active_scope)

    def test_grant_withdrawn_after_task_scan_withholds_the_whole_slice(self):
        store = self.g.stores["private"]
        store.commit([task("begin", "active")], expected=store.read().version)
        recall = self.c.nav.recall

        def withdraw(*args, **kwargs):
            self.g.authorize(self.c.session, "unit", "private", allow=False)
            return recall(*args, **kwargs)

        with patch.object(self.c.nav, "recall", side_effect=withdraw):
            self.assertEqual(self.c.call({"action": "start", "day": DAY}), {"status": "pending"})
        self.assertFalse(self.c.session.snapshots)
        self.assertIsNone(self.c.session.active_scope)

    def test_publication_during_thread_lookup_prevents_issuing_a_stale_snapshot(self):
        store = self.g.stores["private"]
        version = store.read().version

        def publish(*args):
            store.commit(record("new", "green", "2032-01-06"), expected=version)
            return []

        with patch.object(self.c.w, "_visible_threads_unlocked", side_effect=publish):
            self.assertEqual(self.c.call(START), {"status": "pending"})
        self.assertFalse(self.c.session.snapshots)
        self.assertEqual(self.c.session.taint, "public")
        self.assertEqual(self.c.call({**START, "day": "2032-01-06"})["items"][0]["value"], "green")


@unittest.skipUnless(which("git"), "requires Git")
class MixedStartup(unittest.TestCase):
    def test_only_the_partition_at_the_limit_survives_between_starts(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        config = default_config("unit")
        config["levels"] = ["public", "private"]
        workspace = Workspace.create(root, config)
        workspace.owner("private", record("known", "blue", DAY), expected=0)
        client = Client(workspace, "unit")
        self.addCleanup(client.close)
        gate = client.gate
        limit = len(gate._archive("public")[1])
        self.assertGreater(len(gate._archive("private")[1]), limit)
        with patch.object(access, "MAX_VERIFIED_TREE_BYTES", limit), \
                patch.object(gate, "_archive", wraps=gate._archive) as reads, \
                patch.object(access, "read_snapshot", wraps=access.read_snapshot) as replay:
            for _ in range(2):
                self.assertEqual(client.call(START)["items"][0]["value"], "blue")
                self.assertEqual(set(gate._verified), {"public"})
        self.assertEqual(Counter(c.args[0] for c in reads.call_args_list), {"public": 4, "private": 4})
        self.assertEqual(Counter(c.args[0]["level"] for c in replay.call_args_list), {"public": 1, "private": 2})


@unittest.skipUnless(which("git"), "requires Git")
class PinnedStartup(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))/"vault"
        cfg=default_config("unit")
        cfg.update(levels=["private","sensitive"], admitted=True,
                   scopes={"unit":"private","other":"sensitive"})
        trusted=Profile("reader","synthetic","isolated",("unit","other"), clearance="sensitive",
                        environment_limit="sensitive",model_limit="sensitive")
        cfg["profiles"]["reader"]={**asdict(trusted),"scopes":list(trusted.scopes)}
        self.w=Workspace.create(root,cfg)
        self.w.owner("private",record("old","synthetic public baseline","2032-01-01"),expected=0)
        self.w.owner("sensitive",[{**e,"scope":"other"} for e in
                                  record("protected","synthetic restricted marker","2032-01-01")],expected=0)
        self.c=Client(Workspace(self.w.root),"unit","reader")
        self.addCleanup(self.c.close)
        self.g=self.c.gate

    def assert_blank(self, reply):
        self.assertIn(reply["status"], ("pending","denied"))
        for k in ("items","snapshot","value","pin","guidance"):
            self.assertNotIn(k,reply)
        self.assertNotIn("synthetic restricted marker",str(reply))

    def test_exact_output_byte_checks_and_replays(self):
        legacy=self.c.nav.recall
        def only_legacy(*args,**kwargs):
            kwargs.pop("_startup_view",None)
            return legacy(*args,**kwargs)
        with patch.object(self.c.nav,"recall",side_effect=only_legacy):
            original=self.c.call(START)
        with patch.object(self.g,"_archive",wraps=self.g._archive) as reads, patch.object(
                access,"read_snapshot",wraps=access.read_snapshot) as replay:
            result=self.c.call(START)
        self.assertEqual(result["status"],"selected")
        self.assertEqual(canonical(result),canonical(original))
        self.assertNotIn("synthetic restricted marker",str(result))
        self.assertEqual(result["items"][0]["value"],"synthetic public baseline")
        self.assertEqual(replay.call_count,2)
        self.assertEqual(Counter(x.args[0] for x in reads.call_args_list),{"private":2,"sensitive":2})
        self.assertFalse(self.g._verified)
        # A later request starts with a fresh full replay, never the prior protected book.
        with patch.object(access,"read_snapshot",wraps=access.read_snapshot) as next_replay:
            self.assertEqual(self.c.call(START)["status"],"selected")
        self.assertEqual(next_replay.call_count,2)

    def test_changed_literal_archive_bytes_with_identical_ref(self):
        for target in ("private","sensitive"):
            with self.subTest(target=target):
                count=Counter()
                original=self.g._archive
                def changed(level):
                    count[level]+=1
                    oid,raw=original(level)
                    if level==target and count[level]==2:
                        return oid,raw+b"synthetic damaged archive bytes"
                    return oid,raw
                with patch.object(self.g,"_archive",side_effect=changed):
                    self.assert_blank(self.c.call(START))

    def test_missing_physical_git_object_with_identical_ref(self):
        p=self.w.broker.stores["sensitive"].path
        oid=_pinned_commit(p)
        rows=_git(p,"ls-tree","-r",oid,"objects").splitlines()
        blob=rows[0].split(b"\t")[0].split()[-1].decode()
        obj=p/"objects"/blob[:2]/blob[2:]
        data=obj.read_bytes()
        work=self.g._archive
        counters=Counter()
        def missing(level):
            counters[level]+=1
            if level=="sensitive" and counters[level]==2:
                obj.unlink()
            return work(level)
        try:
            with patch.object(self.g,"_archive",side_effect=missing):
                self.assert_blank(self.c.call(START))
            self.assertEqual(_pinned_commit(p),oid)
        finally:
            if not obj.exists(): obj.write_bytes(data)

    def test_concurrent_publication_during_startup_refuses_old_state(self):
        entered,done=Event(),Event()
        baseline=self.c.nav.recall
        journal=self.w.broker.stores["private"]
        expected=journal.read().version
        def pause(*args,**params):
            entered.set()
            self.assertTrue(done.wait(15),"writer did not finish")
            return baseline(*args,**params)
        def publish():
            try:
                self.assertTrue(entered.wait(15),"reader never reached startup boundary")
                # A distinct writer publishes at the Git CAS boundary.
                journal.commit(record("new","future synthetic state","2032-01-03"),expected=expected)
            finally: done.set()
        with patch.object(self.c.nav,"recall",side_effect=pause), ThreadPoolExecutor(1) as pool:
            writer=pool.submit(publish)
            self.assert_blank(self.c.call(START))
            writer.result(timeout=15)
        self.assertEqual(self.c.call(START)["items"][0]["value"],"future synthetic state")

    def test_revoked_session_during_second_physical_check_issues_nothing(self):
        original=self.g._archive
        calls=Counter()
        def revoke(level):
            calls[level]+=1
            answer=original(level)
            if level=="sensitive" and calls[level]==2:
                self.g.revoke(self.c.session)
            return answer
        with patch.object(self.g,"_archive",side_effect=revoke):
            self.assert_blank(self.c.call(START))
        self.assertFalse(self.c.session.snapshots)
        self.assertFalse(self.c.session.pins)
        self.assertEqual(self.c.call(START)["status"],"denied")


if __name__ == "__main__":
    unittest.main()
