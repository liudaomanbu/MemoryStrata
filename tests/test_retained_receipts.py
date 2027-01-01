from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority
from memorystrata.journal import attestation, reconstruct
from memorystrata.recovery import Kit
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_journal import event, receipt, review, DAY


@unittest.skipUnless(which("git"), "Git required")
class HistoricalReceipts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cfg = default_config("unit")
        self.cfg["scopes"]["spare"] = "private"

    def seed(self):
        w = Workspace.create(self.root/"old", self.cfg, restoring=True)
        prefix = [dict(e, scope="spare") for e in receipt("cross", "omit-this")]
        steps = prefix+receipt("keep", "kept-value")+[
            event("used", "signal", interaction="user", anchor="channel", stage="adopted", reference=4)]
        decision = review("keep", ["keep"])
        b = reconstruct("private", steps)[2]
        decision["data"]["attestation"] = attestation(b, decision, "private")
        w.broker.stores["private"]._recover_empty(steps+[decision])
        with self.assertRaises(Invalid):
            w.broker.stores["private"]._recover_empty(steps)
        (w.root/"incomplete").unlink()
        w = w.change(paused=False)
        return w, Kit.create(self.root/"keys", w)

    def test_persisted_review_requires_current_receipt(self):
        steps = receipt("keep", "kept-value")
        for fmt in (None, "decision-1", "decision-2", "unknown"):
            decision = review("keep", ["keep"])
            if fmt is not None:
                decision["data"]["attestation"] = {"format": fmt}
            with self.subTest(fmt=fmt), self.assertRaisesRegex(Invalid, "review receipt"):
                reconstruct("private", steps+[decision])

    def test_scoped_basis_survives_exclusion_and_signal_removal(self):
        w, kit = self.seed()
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
        self.assertEqual(proof["format"], "decision")
        self.assertEqual(original, b.events["review"])
        reopened = obj.change(paused=False)
        next_kit = Kit.create(self.root/"newkeys", reopened)
        next_kit.backup(reopened, self.root/"next")
        next_kit.restore(self.root/"next", self.root/"restored")
        other = Workspace(self.root/"restored")
        self.assertEqual(authority.export(fresh/"private.git"), authority.export(other.paths["private"]))
