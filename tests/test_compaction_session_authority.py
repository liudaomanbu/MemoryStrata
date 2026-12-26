"""Deterministic, synthetic lifecycle pairing; no vendor session or IPC."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.client import Client
from memorystrata.compaction import SessionCompactionRegistry, _dsh_event, _pi_event, _session_codex_event
from memorystrata.lifecycle import Kind, LifecycleEvent, _SessionEpoch
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config


def operation(phase, turn="turn-a", ident="operation-a"):
    return LifecycleEvent(phase, "context-a", turn_id=turn, operation_id=ident)


def terminal(turn="turn-a", status="completed"):
    return LifecycleEvent(Kind.TURN_END, "context-a", turn_id=turn, terminal=status)


class Pairing(unittest.TestCase):
    def test_pair_and_settled_turn_require_explicit_rebind(self):
        s = _SessionEpoch()
        start = operation(Kind.COMPACTION_START)
        end = operation(Kind.COMPACTION_END)
        self.assertEqual(s.generation, 1)
        self.assertFalse(s.ready_to_rebind)
        self.assertTrue(s.observe(start))
        self.assertTrue(s.awaiting_rebind)
        self.assertFalse(s.ready_to_rebind)
        self.assertFalse(s.observe(end))
        self.assertFalse(s.ready_to_rebind)
        self.assertFalse(s.observe(terminal()))
        self.assertTrue(s.ready_to_rebind)
        s.rebound()
        self.assertEqual(s.generation, 2)
        self.assertFalse(s.awaiting_rebind)

    def test_replay_remains_idempotent_across_rebind(self):
        s = _SessionEpoch()
        sequence = [operation(Kind.COMPACTION_START), operation(Kind.COMPACTION_END),
                    terminal()]
        self.assertEqual([s.observe(event) for event in sequence], [True, False, False])
        s.rebound()
        self.assertEqual([s.observe(event) for event in sequence], [False, False, False])
        self.assertFalse(s.awaiting_rebind)
        self.assertEqual(s.generation, 2)
        self.assertFalse(s.failed)
        second = operation(Kind.COMPACTION_START, turn="turn-b", ident="operation-b")
        self.assertTrue(s.observe(second))

    def test_sequential_compactions_within_one_turn_retire_once(self):
        s = _SessionEpoch()
        self.assertTrue(s.observe(operation(Kind.COMPACTION_START)))
        self.assertFalse(s.observe(operation(Kind.COMPACTION_END)))
        self.assertFalse(s.observe(operation(Kind.COMPACTION_START, ident="operation-b")))
        self.assertFalse(s.observe(operation(Kind.COMPACTION_END, ident="operation-b")))
        self.assertFalse(s.observe(terminal()))
        self.assertTrue(s.ready_to_rebind)
        s.rebound()
        self.assertEqual(s.generation, 2)

    def test_unpaired_end_and_incomplete_settlement_fail_closed(self):
        for events in ((operation(Kind.COMPACTION_END),),
                       (operation(Kind.COMPACTION_START), terminal()),
                       (operation(Kind.COMPACTION_START), operation(Kind.COMPACTION_END),
                        terminal(status="failed")),
                       (terminal(), operation(Kind.COMPACTION_START))):
            with self.subTest(events=events):
                s = _SessionEpoch()
                for event in events:
                    s.observe(event)
                self.assertTrue(s.failed)
                self.assertFalse(s.ready_to_rebind)
                self.assertEqual(s.generation, 1)

    def test_operation_identity_is_not_recycled_in_new_turn(self):
        s = _SessionEpoch()
        self.assertTrue(s.observe(operation(Kind.COMPACTION_START)))
        self.assertFalse(s.observe(operation(Kind.COMPACTION_END)))
        self.assertFalse(s.observe(terminal()))
        s.rebound()
        self.assertFalse(s.observe(operation(Kind.COMPACTION_START, turn="turn-b")))
        self.assertTrue(s.failed)

    def test_new_turn_before_pending_binding_is_completed(self):
        s = _SessionEpoch()
        self.assertTrue(s.observe(operation(Kind.COMPACTION_START)))
        self.assertFalse(s.observe(operation(Kind.COMPACTION_END)))
        self.assertFalse(s.observe(terminal()))
        self.assertTrue(s.ready_to_rebind)
        self.assertFalse(s.observe(terminal(turn="turn-b")))
        self.assertTrue(s.failed)
        self.assertFalse(s.ready_to_rebind)

    def test_ordinary_turn_end_never_creates_a_rebind(self):
        s = _SessionEpoch()
        self.assertFalse(s.observe(terminal(status="interrupted")))
        self.assertFalse(s.awaiting_rebind)
        self.assertFalse(s.failed)
        self.assertFalse(s.ready_to_rebind)


def dsh(kind, **data):
    # Receiver envelope, not stored session log. Native data fields below
    # are from the documented numbered-turn event family.
    return {"context_id": "context-a", "event": {"type": kind, "data": data}}


def pi(kind, **data):
    # Run and operation identity are bridge metadata, not native RPC fields.
    if kind in ("compaction_start", "compaction_end"):
        data.setdefault("reason", "threshold")
    if kind == "compaction_end":
        data.setdefault("willRetry", False)
    return {"context_id": "context-a", "turn_id": "pi-run-a",
            "operation_id": "pi-compaction-a", "terminal": "completed",
            "event": {"type": kind, **data}}


def pi_result():
    return {"summary": "A completely fictional conversation summary.",
            "firstKeptEntryId": "entry-a", "tokensBefore": 100,
            "estimatedTokensAfter": 20}


def codex(phase):
    if phase == "turn":
        return {"method": "turn/completed", "params": {
            "threadId": "context-a", "turn": {"id": "turn-a", "status": "completed"}}}
    return {"method": "item/" + phase, "params": {
        "threadId": "context-a", "turnId": "turn-a",
        "item": {"type": "contextCompaction", "id": "operation-a"}}}


class Decoders(unittest.TestCase):
    def test_codex_numbered_context_and_pair(self):
        def notice(phase):
            return {"method": "item/" + phase,
                    "params": {"threadId": "context-a", "turnId": "turn-a",
                               "item": {"type": "contextCompaction", "id": "operation-a"}}}
        self.assertEqual(_session_codex_event(notice("started"), "context-a"),
                         operation(Kind.COMPACTION_START))
        self.assertEqual(_session_codex_event(notice("completed"), "context-a"),
                         operation(Kind.COMPACTION_END))
        end = {"method": "turn/completed",
               "params": {"threadId": "context-a", "turn": {"id": "turn-a", "status": "completed"}}}
        self.assertEqual(_session_codex_event(end, "context-a"), terminal())
        self.assertIsNone(_session_codex_event({"method": "ordinary"}, "context-a"))

    def test_dsh_numbered_turn_and_compaction_id(self):
        s = _SessionEpoch()
        for phase, want in (("start", True), ("end", False)):
            event = _dsh_event(dsh("compaction/" + phase, turn=7, compactionId="compact-a"),
                               "context-a")
            self.assertEqual(event.turn_id, "dsh-turn-7")
            self.assertEqual(event.operation_id, "compact-a")
            self.assertEqual(s.observe(event), want)
        self.assertFalse(s.observe(_dsh_event(dsh("turn/end", turn=7,
                                                  reason={"kind": "completed"}), "context-a")))
        self.assertTrue(s.ready_to_rebind)

    def test_dsh_explicit_failure_is_not_a_completion(self):
        for record in (dsh("compaction/end", turn=7, compactionId="compact-a", error="failed"),
                       dsh("compaction/end", turn=7, compactionId="compact-a", error="")):
            with self.assertRaises(Invalid):
                _dsh_event(record, "context-a")
        result = _dsh_event(dsh("turn/end", turn=7, reason={"kind": "aborted"}), "context-a")
        self.assertEqual(result.terminal, "interrupted")

    def test_pi_settle_not_agent_end(self):
        s = _SessionEpoch()
        self.assertTrue(s.observe(_pi_event(pi("compaction_start"), "context-a")))
        self.assertFalse(s.observe(_pi_event(pi("compaction_end", result=pi_result(), aborted=False),
                                             "context-a")))
        self.assertIsNone(_pi_event(pi("agent_end"), "context-a"))
        self.assertFalse(s.ready_to_rebind)
        self.assertFalse(s.observe(_pi_event(pi("agent_settled", aborted=False), "context-a")))
        self.assertTrue(s.ready_to_rebind)

    def test_pi_successful_retry_still_waits_for_settled(self):
        s = _SessionEpoch()
        self.assertTrue(s.observe(_pi_event(pi("compaction_start"), "context-a")))
        result = pi("compaction_end", result=pi_result(), aborted=False, willRetry=True)
        self.assertFalse(s.observe(_pi_event(result, "context-a")))
        self.assertIsNone(_pi_event(pi("agent_end"), "context-a"))
        self.assertFalse(s.ready_to_rebind)
        self.assertFalse(s.observe(_pi_event(pi("agent_settled", aborted=False), "context-a")))
        self.assertTrue(s.ready_to_rebind)

    def test_pi_complete_mandatory_result_with_optional_metrics(self):
        actual = pi_result()
        actual.pop("estimatedTokensAfter")
        event = _pi_event(pi("compaction_end", result=actual, aborted=False), "context-a")
        self.assertIs(event.kind, Kind.COMPACTION_END)
        for invalid in ({}, {"summary": "fixture"}, {"summary": "fixture",
                        "firstKeptEntryId": "entry-a", "tokensBefore": False}):
            with self.subTest(result=invalid), self.assertRaises(Invalid):
                _pi_event(pi("compaction_end", result=invalid, aborted=False), "context-a")

    def test_pi_abort_and_failed_end_are_not_success(self):
        for record in (pi("compaction_end", aborted=True), pi("compaction_end", aborted=False,
                                                              errorMessage="failed")):
            with self.assertRaises(Invalid):
                _pi_event(record, "context-a")


@unittest.skipUnless(which("git"), "requires Git")
class OrdinaryOwnedSession(unittest.TestCase):
    """Fresh default-private fixtures, normal actual Client dispatch only."""

    def setUp(self):
        self.w = Workspace.create(Path(self.enterContext(TemporaryDirectory())) / "vault",
                                  default_config("sample"))
        self.registry = SessionCompactionRegistry(self.w)
        value, sentence = "synthetic blue", "On 2032-01-01: choose synthetic blue."
        def event(uid, op, **data):
            return {"id": uid, "op": op, "scope": "sample", "at": "2032-01-01T00:00:00Z",
                    "data": data}
        self.w.owner("private", [
            event("raw-a", "capture", origin="verified", edition="v1", text=sentence,
                  targets=["channel"], authority=False, independent=True, source="pair"),
            event("read-a", "assess", receipt="raw-a", outcome="ok", claims=[
                {"id": "choice-a", "when": "2032-01-01", "anchor": "channel",
                 "grade": "direct", "direction": "for", "kind": "state",
                 "fragment": sentence, "value": value, "replaces": []}]),
            event("review-a", "review", actor="owner", anchor="channel", when="2032-01-01",
                  choose="choice-a", reviewed=["choice-a"], reason="checked fictional original"),
        ], expected=0)
        self.read = {"action": "read", "anchor": "channel", "day": "2032-01-05"}

    def client(self):
        client = Client(self.w, "sample")
        self.addCleanup(client.close)
        return client

    def lifecycle(self, dialect, records):
        original, sibling = self.client(), self.client()
        source, sibling_source = object(), object()
        guard = self.registry.bind_context(original, "context-a", source=source, dialect=dialect)
        other = self.registry.bind_context(sibling, "context-b", source=sibling_source, dialect=dialect)
        scope_epoch = self.w.owner_authority("sample")
        for current, origin in ((guard, source), (other, sibling_source)):
            result = current.call(self.read, source=origin)
            self.assertEqual((result["status"], result["value"]), ("ready", "synthetic blue"))
        self.assertEqual(guard.record_taint(source=source), "private")

        self.assertTrue(guard.observe(records[0], source=source, sequence=1))
        self.assertFalse(guard.safe_to_dispatch())
        self.assertFalse(guard.observe(records[1], source=source, sequence=2))
        self.assertFalse(guard.safe_to_dispatch())
        self.assertEqual(other.call(self.read, source=sibling_source)["value"], "synthetic blue")
        self.assertFalse(guard.observe(records[2], source=source, sequence=3, settled=True))
        self.assertFalse(guard.safe_to_dispatch())

        new = self.client()
        self.assertEqual(new.session.taint, "public")
        self.assertEqual(guard.rebind_context(new, source=source), "private")
        self.assertEqual((guard.session_epoch, guard.effective_taint), (2, "private"))
        self.assertEqual(new.session.taint, "private")
        # Duplicate lifecycle records consumed from the live receiver do
        # not restart this newly bound lawful generation.
        for i, record in enumerate(records, 4):
            self.assertFalse(guard.observe(record, source=source, sequence=i, settled=i == 6))
        self.assertTrue(guard.safe_to_dispatch())
        self.assertEqual(guard.call(self.read, source=source)["value"], "synthetic blue")
        self.assertEqual(other.call(self.read, source=sibling_source)["value"], "synthetic blue")
        self.assertEqual(other.session_epoch, 1)
        self.assertEqual(Workspace(self.w.root).owner_authority("sample"), scope_epoch)

    def test_normal_codex_owned_session(self):
        self.lifecycle("codex", [codex("started"), codex("completed"), codex("turn")])

    def test_normal_dsh_owned_session(self):
        self.lifecycle("dsh", [dsh("compaction/start", turn=7, compactionId="compact-a"),
                              dsh("compaction/end", turn=7, compactionId="compact-a"),
                              dsh("turn/end", turn=7, reason={"kind": "completed"})])

    def test_normal_pi_owned_session(self):
        self.lifecycle("pi", [pi("compaction_start"),
                             pi("compaction_end", result=pi_result(), aborted=False),
                             pi("agent_settled", aborted=False)])


if __name__ == "__main__":
    unittest.main()
