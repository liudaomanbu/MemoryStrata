"""Synthetic protected data and replayed, strictly paired host events."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from memorystrata.access import Profile
from memorystrata.client import Client
from memorystrata.compaction import TrustedCompaction
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, atomic, default_config
from test_access import ASK, DAY, record

DENIED = {"status": "denied"}
READ = {"action": "read", "anchor": "channel", "day": DAY}
OUTPUT = ("post", "simulated-notes", "public", "synthetic payload")


def notice(phase, ident="one", *, thread="native-thread", turn="one", kind="contextCompaction"):
    return {"method": "item/"+phase, "params":
            {"threadId": thread, "turnId": turn, "item": {"type": kind, "id": ident}}}


def terminal(turn="one", *, status="completed"):
    return {"method":"turn/completed","params":{"threadId":"native-thread",
            "turn":{"id":turn, "status":status}}}


@unittest.skipUnless(which("git"), "requires Git")
class Compaction(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "vault"
        cfg = default_config("unit")
        cfg.update(levels=["private", "sensitive"], admitted=True,
                   scopes={"unit":"private", "other":"private"},
                   destinations={"simulated-notes":"public"})
        profile = Profile("trusted", "local-model", "local-boundary", ("unit", "other"), clearance="sensitive",
                          model_limit="sensitive", environment_limit="sensitive", raw_access=True)
        cfg["profiles"]["trusted"] = {**asdict(profile), "scopes": list(profile.scopes)}
        self.w = Workspace.create(root, cfg)
        inputs = record("one", "synthetic A", "2032-01-01")
        inputs += [{**ev, "scope":"other"} for ev in record("other", "synthetic sibling", "2032-01-01")]
        self.w.owner("sensitive", inputs, expected=0)
        self.old = self.connect(self.w)
        self.bridge = TrustedCompaction(self.w, "unit", "native-thread")
        self.addCleanup(self.old.close)
        self.authorize(self.old)
        self.authorize(self.old, "other")

    def connect(self, w):
        return Client(w, "unit", "trusted")

    def authorize(self, c, scope="unit"):
        c.gate.authorize(c.session, scope, "sensitive", allow=True)

    def permit(self, c, scope="unit"):
        return c.gate.approve(c.session, scope, *OUTPUT, ttl=300)

    def release(self, c, approve, scope="unit"):
        return c.gate.release(c.session, scope, *OUTPUT, approval=approve)

    def test_same_connection_and_unconsumed_authority_expired(self):
        old = self.old
        policy_bytes = (self.w.root/"policies"/self.w.policy).read_bytes()
        history = self.w.broker.stores["sensitive"].inputs()
        value = old.call(READ)
        self.assertEqual(value["value"], "synthetic A")
        key = old.call({"action":"start", "day":DAY, "required":["channel"]})["snapshot"]
        self.assertEqual(old.call({"action":"refresh","day":DAY,"snapshot":key})["status"], "ready")
        old_approval = self.permit(old)
        other = old.gate.read(old.session, "other", "channel", DAY)
        sibling_approval = self.permit(old, "other")
        self.assertEqual(old.call({"action":"rotate-context","scope":"other"}), DENIED)
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.assertTrue(self.bridge.observe(notice("started")))
        self.assertFalse(self.bridge.safe_to_dispatch())
        with self.assertRaises(Invalid):
            self.bridge.rebind(Workspace(self.w.root))
        self.assertEqual(old.call(READ), DENIED)
        self.assertFalse(self.bridge.observe(notice("completed")))
        self.assertFalse(self.bridge.safe_to_dispatch())
        self.assertFalse(self.bridge.observe(terminal()))
        self.assertEqual(old.call(READ), DENIED)
        self.assertEqual(old.call({"action":"check","day":DAY,"pin":value["pin"]}), DENIED)
        self.assertEqual(old.call({"action":"refresh","day":DAY,"snapshot":key}), DENIED)
        self.assertEqual(self.release(old, old_approval), DENIED)
        self.assertNotIn(old_approval, old.gate.approvals)
        self.assertIn("unit", old.session.retired_scopes)
        self.assertEqual(old.gate.recheck(old.session, other["pin"], DAY), {"status":"ready"})
        self.assertEqual(self.release(old, sibling_approval, "other")["status"], "permitted")
        self.assertEqual(old.session.taint, "sensitive")
        fresh = self.connect(Workspace(self.w.root))
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.call(READ), ASK)
        self.authorize(fresh)
        self.bridge.rebind(fresh.w)
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.assertEqual(fresh.call(READ)["value"], "synthetic A")
        self.assertEqual(self.release(fresh, old_approval), DENIED)
        newly_approved = self.permit(fresh)
        self.assertEqual(self.release(fresh, newly_approved)["status"], "permitted")
        self.assertEqual(self.release(fresh, newly_approved), DENIED)
        self.assertEqual((self.w.root/"policies"/self.w.policy).read_bytes(), policy_bytes)
        self.assertEqual(self.w.broker.stores["sensitive"].inputs(), history)
        self.assertEqual(Workspace(self.w.root).identity, self.w.identity)

    def test_duplicated_delayed_out_of_order_and_unrelated_events(self):
        old = self.old
        self.assertFalse(self.bridge.observe(notice("started",thread="unrelated")))
        self.assertFalse(self.bridge.observe(notice("completed",thread="unrelated")))
        self.assertFalse(self.bridge.observe(notice("started","other-kind",kind="agentMessage")))
        self.assertFalse(self.bridge.observe(notice("completed","other-kind",kind="agentMessage")))
        self.assertEqual(old.call(READ)["value"], "synthetic A")
        self.assertTrue(self.bridge.observe(notice("started", "one")))
        self.assertFalse(self.bridge.observe(notice("started", "one")))
        self.assertFalse(self.bridge.observe(notice("completed", "one", turn="one", thread="unrelated")))
        self.bridge.observe(notice("completed", "one"))
        self.bridge.observe(terminal())
        fresh_w = Workspace(self.w.root)
        fresh = self.connect(fresh_w)
        self.addCleanup(fresh.close)
        self.authorize(fresh)
        self.assertEqual(fresh.call(READ)["value"], "synthetic A")
        fresh_approval = self.permit(fresh)
        self.bridge.rebind(fresh_w)
        self.assertFalse(self.bridge.observe(notice("completed","one")))
        self.assertFalse(self.bridge.observe(notice("started","one")))
        self.assertFalse(self.bridge.observe(terminal()))
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.assertEqual(fresh.call(READ)["value"], "synthetic A")
        # Replays do not consume newer valid approvals.
        self.assertEqual(self.release(fresh, fresh_approval)["status"], "permitted")
        self.assertTrue(self.bridge.observe(notice("started",turn="two")))
        self.assertEqual(fresh.call(READ), DENIED)

    def test_lost_completion_out_of_order_and_failure_never_restore_old_authority(self):
        self.assertTrue(self.bridge.observe(notice("started")))
        pending_epoch = Workspace(self.w.root).context_epochs
        self.assertEqual(self.old.call(READ), DENIED)
        self.assertFalse(self.bridge.safe_to_dispatch())
        with self.assertRaises(Invalid):
            self.bridge.rebind(Workspace(self.w.root))
        self.bridge.observe(terminal(status="failed"))
        self.assertEqual(self.old.call(READ), DENIED)
        self.assertFalse(self.bridge.safe_to_dispatch())
        after = Workspace(self.w.root)
        self.assertEqual(after.context_epochs, pending_epoch)
        self.bridge.rebind(after)
        self.assertTrue(self.bridge.safe_to_dispatch())
        self.bridge.observe(notice("completed","orphan",turn="lost"))
        self.assertFalse(self.bridge.safe_to_dispatch())
        self.assertFalse(self.bridge.observe(notice("started","orphan",turn="lost")))
        self.assertEqual(Workspace(self.w.root).context_epochs, pending_epoch)
        with self.assertRaises(Invalid):
            self.bridge.rebind(after)
        # A successful terminal event without its matching item completion is also a gap.
        second = TrustedCompaction(after, "unit", "native-thread")
        self.assertTrue(second.observe(notice("started",turn="another")))
        second.observe(terminal("another"))
        with self.assertRaises(Invalid):
            second.rebind(Workspace(self.w.root))
        self.assertFalse(second.safe_to_dispatch())

    def test_concurrent_direct_read_cannot_return_old_data_or_pin(self):
        entered, proceed = Event(), Event()
        old = self.old
        original = old.gate._direct_view
        def paused(*args, **kw):
            result = original(*args, **kw)
            entered.set()
            if not proceed.wait(12):
                raise TimeoutError("expected context generation update")
            return result
        with patch.object(old.gate,"_direct_view", side_effect=paused), ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(old.gate.read, old.session, "unit", "channel", DAY)
            try:
                self.assertTrue(entered.wait(12))
                self.assertTrue(self.bridge.observe(notice("started")))
            finally:
                proceed.set()
            self.assertIn(waiting.result(timeout=12), (DENIED, {"status":"pending"}))
        self.assertEqual(old.call(READ), DENIED)

    def test_invalid_epoch_and_policy_change_fail_closed(self):
        next_w = self.w.change()
        self.assertFalse(self.bridge.observe(notice("started")))
        self.assertEqual(next_w.context_epochs, {})
        self.assertEqual(self.old.call(READ), DENIED)
        fresh = self.connect(next_w)
        self.addCleanup(fresh.close)
        path=next_w.root/"current.json"
        # Invalid scoped metadata denies live reads rather than exposing old data.
        atomic(path,{**next_w.policy_state,"context_epochs":{"unit":"/invalid"}})
        self.assertEqual(fresh.call(READ), DENIED)
        with self.assertRaises(Invalid):
            Workspace(self.w.root)


if __name__ == "__main__":
    unittest.main()
