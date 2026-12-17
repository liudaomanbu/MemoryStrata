from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority
from memorystrata.journal import attestation, reconstruct, stable
from memorystrata.recovery import Kit
from memorystrata.wire import Invalid, sha
from memorystrata.workspace import Workspace, default_config
from test_journal import event, receipt, review, DAY


@unittest.skipUnless(which("git"), "Git required")
class HistoricalReceipts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = default_config("unit")
        self.cfg["scopes"]["spare"] = "private"

    def seed(self, format_name):
        w = Workspace.create(self.root/"old", self.cfg, restoring=True)
        prefix = [dict(e, scope="spare") for e in receipt("cross", "omit-this")]
        steps = prefix+receipt("keep", "kept-value")+[
            event("used", "signal", interaction="user", anchor="channel", stage="adopted", reference=4)]
        decision = review("keep", ["keep"])
        if format_name == "decision-1":
            decision["data"]["attestation"] = {"format": "decision-1"}
            b = reconstruct("private", steps)[2]
            decision["data"]["attestation"] = attestation(b, decision, "private")
        elif format_name == "decision-2":
            b = reconstruct("private", steps)[2]
            decision["data"]["attestation"] = attestation(b, decision, "private")
        w.broker.stores["private"]._recover_empty(steps+[decision])
        with self.assertRaises(Invalid):
            w.broker.stores["private"]._recover_empty(steps)
        (w.root/"incomplete").unlink()
        w = w.change(paused=False)
        return w, Kit.create(self.root/"keys", w)

    def test_pre_receipt_no_retrospective_attestation(self):
        w, kit = self.seed("pre-receipt")
        kit.backup(w, self.root/"backup")
        kit.restore(self.root/"backup", self.root/"restored")
        other = Workspace(self.root/"restored")
        self.assertEqual(authority.export(w.paths["private"]), authority.export(other.paths["private"]))
        journal = other.broker.stores["private"]
        self.assertNotIn("attestation", journal.read().events["review"]["data"])
        with self.assertRaises(Invalid):
            journal._recover_empty([])

    def isolate(self, version):
        w, kit = self.seed(version)
        original = w.broker.stores["private"].read().events["review"]
        disabled = w.change(paused=True)
        fresh = self.root/"fresh"
        plan = kit.plan(disabled, ["spare"], fresh)
        kit.isolate(disabled, ["spare"], fresh, plan["approve"])
        obj = Workspace(fresh)
        journal = obj.broker.stores["private"]
        self.assertNotIn(b"omit-this", journal.inputs())
        b = journal.read()
        self.assertFalse(b.signals)
        self.assertEqual(b.query("unit", "channel", DAY)["value"], "kept-value")
        self.assertEqual(b.events["review"]["at"], original["at"])
        proof = b.events["review"]["data"]["attestation"]
        self.assertEqual(proof["format"], "decision-2")
        if version == "decision-1":
            self.assertEqual(proof["origin_receipt"]["sha256"], sha(stable(original["data"]["attestation"])))
        else:
            self.assertEqual(original, b.events["review"])
        reopened = obj.change(paused=False)
        next_kit = Kit.create(self.root/"newkeys", reopened)
        next_kit.backup(reopened, self.root/"next")
        next_kit.restore(self.root/"next", self.root/"restored")
        other = Workspace(self.root/"restored")
        self.assertEqual(authority.export(fresh/"private.git"), authority.export(other.paths["private"]))

    def test_original_global_positions_are_bound_to_their_old_receipt(self):
        self.isolate("decision-1")

    def test_scoped_basis_survives_exclusion_and_signal_removal(self):
        self.isolate("decision-2")
