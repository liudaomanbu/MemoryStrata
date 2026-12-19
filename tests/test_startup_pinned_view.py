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
from test_access import DAY, record

START = {"action":"start","day":DAY,"required":["channel"]}


def canonical(value):
    return {k:v for k,v in value.items() if k != "snapshot"}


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
