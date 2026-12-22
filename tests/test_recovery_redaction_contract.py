"""Clean-room recovery of fictional inputs; no live restore or production redaction wiring."""
from base64 import b64decode, b64encode
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from secrets import token_bytes
from shutil import copytree, ignore_patterns, which
from tempfile import TemporaryDirectory
import unittest

from memorystrata import authority
from memorystrata.client import Client
from memorystrata.journal import Journal
from memorystrata.recovery import Kit
from memorystrata.redact import (HumanDecision, Record, Rule, Snapshot, apply_before_restore,
                                 emergency_redact)
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace, default_config
from test_journal import DAY, event, receipt, review
from test_redaction import FixtureController


LITERAL = "SYNTHETIC-DEMO-MAROON"
MARK = "<REDACTED_CUSTOM_SECRET>"
SCOPE = "unit"


def fixture(*, revision="release-b", control_key=None):
    """The fictional independent controller is never bootstrapped from a backup."""
    rules = (Rule("CUSTOM_SECRET", LITERAL),)
    latest = Snapshot(SCOPE, revision, (Record("note", "original", (), f"swatch: {LITERAL}"),))
    decision = HumanDecision("fixture-owner", "fixture-approval", "misfiled-sensitive-value",
                             "2032-01-04T00:00:00Z", "human")
    controller = FixtureController((decision, latest.scope, latest.revision, rules))
    key = token_bytes(32) if control_key is None else control_key  # ephemeral control material; not put in the archive or log
    _, manifest, checkpoint = emergency_redact(latest, rules, decision,
                                              confirm_owner=controller.verify, control_key=key)
    archived = replace(latest, revision="release-a", records=(
        Record("note", "original", (), f"historical swatch: {LITERAL}; finish: matte"),
        Record("card", "projection", ("note",), f"colour={LITERAL}"),
    ))
    return archived, manifest, rules, checkpoint, key


@unittest.skipUnless(which("git"), "synthetic recovery needs Git")
class RecoveryRedactionContract(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_only_sanitized_original_enters_new_project_and_continues(self):
        historical, manifest, rules, checkpoint, key = fixture()
        clean = apply_before_restore(historical, manifest, rules, checkpoint=checkpoint, control_key=key)
        self.assertEqual([(r.id, r.evidence, r.content) for r in clean.records], [
            ("note", (), f"historical swatch: {MARK}; finish: matte"),
            ("card", ("note",), f"colour={MARK}"),
        ])
        self.assertEqual(clean, apply_before_restore(clean, manifest, rules, checkpoint=checkpoint,
                                                     control_key=key))
        self.assertIn(LITERAL, historical.records[0].content)  # no edit to the old in-memory input

        # Explicit test orchestration, not an adapter for an existing backup.
        source = Workspace.create(self.root/"clean-source", default_config(SCOPE))
        note = event("note", "capture", origin="fixture", edition="v1", targets=["swatch"],
                     text=clean.records[0].content)
        row = event("read-note", "assess", receipt="note", outcome="ok", claims=[])
        acks = source.owner("private", [note, row], expected=0)
        kit = Kit.create(self.root/"control", source)
        archive, dest = self.root/"archive", self.root/"restored"
        saved = kit.backup(source, archive)
        source = source.change(paused=True)  # never have two active writers
        self.assertEqual(kit.verify_backup(archive), {"status": "preflight_ok", "counts": {"private": 2}})
        result = kit.restore(archive, dest)
        self.assertEqual((result["status"], result["counts"], result["generation"]),
                         ("verified_paused", {"private": 2}, saved["generation"]))
        restored = Workspace(dest)
        self.assertFalse(restored.active())
        journal = Journal(restored.paths["private"])
        original = journal.read().raw["note"]
        self.assertEqual(original["text"], clean.records[0].content)
        self.assertNotIn(LITERAL.encode(), journal.inputs())
        self.assertEqual(authority.export(journal.path), authority.export(source.paths["private"]))
        for v in (0, 1, 2):
            self.assertEqual(journal.read(version=v).events, Journal(source.paths["private"]).read(version=v).events)

        restored = restored.change(paused=False)
        self.assertEqual(restored.owner("private", [note, row], expected=0), acks)
        self.assertEqual(journal.read().version, 2)  # same delivery did not advance the ledger
        next_row = event("next", "capture", day=2, origin="fixture", edition="v1",
                         targets=["next"], text="another fictional swatch")
        self.assertEqual(restored.owner("private", [next_row], expected=2)[0]["version"], 3)
        self.assertEqual(Journal(source.paths["private"]).read().version, 2)
        self.assertFalse(source.active())

    def protected_attachment(self):
        # An inert fixture PDF; binary attachments are NOT inputs to the redaction API.
        data = b"%PDF-1.4\nsynthetic swatch chart\n%%EOF\n"
        blob = {"bytes": b64encode(data).decode("ascii"), "sha256": sha256(data).hexdigest()}
        cfg = default_config(SCOPE)
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True  # synthetic admitted, isolated environment only
        source = Workspace.create(self.root/"protected", cfg)
        item = event("swatches", "capture", origin="fixture", edition="v1", targets=["swatch"],
                     text="synthetic chart", media="application/pdf", attachment=blob, authority=True)
        source.owner("sensitive", [item], expected=0)
        return source, data

    def check_attachment(self, journal, data):
        self.assertEqual(journal.read().version, 1)
        original = journal.read().raw["swatches"]
        self.assertEqual(original["media"], "application/pdf")
        self.assertEqual(b64decode(original["attachment"]["bytes"], validate=True), data)
        self.assertEqual(original["attachment"]["sha256"], sha256(data).hexdigest())

    def test_inspected_attachment_in_new_partition_rebuild(self):
        source, data = self.protected_attachment()
        original = Journal(source.paths["sensitive"])
        replay = Journal.rebuild(self.root/"rebuilt.git", original.inputs())
        self.check_attachment(replay, data)
        before = authority.export(replay.path)
        self.assertEqual(before, authority.export(original.path))
        # A copied attachment with a truncated transport body must not advance the new ledger.
        truncated = deepcopy(replay.read().events["swatches"])
        truncated["id"] = "short-copy"
        truncated["data"]["attachment"]["bytes"] = b64encode(data[:-1]).decode("ascii")
        with self.assertRaisesRegex(Invalid, "attachment sha256 mismatch"):
            replay.commit([truncated], expected=1)
        self.assertEqual(authority.export(replay.path), before)

    @unittest.skipUnless(find_spec("cryptography"), "sealed backup provider not installed")
    def test_sealed_attachment_restore_requires_independent_admission(self):
        source, data = self.protected_attachment()
        kit = Kit.create(self.root/"attachment-kit", source)
        archive, dest = self.root/"sealed-archive", self.root/"restored"
        self.assertTrue(kit.backup(source, archive)["sealed"])
        source.change(paused=True)
        with self.assertRaises(Invalid):
            kit.restore(archive, dest)
        self.assertFalse(dest.exists())
        self.assertEqual(kit.restore(archive, dest, admitted=True)["status"], "verified_paused")
        restored = Workspace(dest)
        self.assertFalse(restored.active())
        self.check_attachment(Journal(restored.paths["sensitive"]), data)
        for level in ("private", "sensitive"):
            self.assertEqual(authority.export(restored.paths[level]), authority.export(source.paths[level]))

    def test_independent_control_material_required_before_rebuild(self):
        old, manifest, rules, checkpoint, key = fixture()
        changed = deepcopy(manifest)
        changed["counts"][0]["replacements"] += 1
        # Simulate an older separately approved manifest under the same control authority.
        _, prior_manifest, _, stale, _ = fixture(revision="prior-approval", control_key=key)
        for label, snap, audit, supplied, anchor, control in (
            ("missing manifest", old, None, rules, checkpoint, key),
            ("changed manifest", old, changed, rules, checkpoint, key),
            ("wrong scope", replace(old, scope="another"), manifest, rules, checkpoint, key),
            ("missing checkpoint", old, manifest, rules, None, key),
            ("prior checkpoint", old, manifest, rules, stale, key),
            ("prior manifest", old, prior_manifest, rules, checkpoint, key),
            ("different control material", old, manifest, rules, checkpoint, token_bytes(32)),
            ("missing rule", old, manifest, (), checkpoint, key),
        ):
            with self.subTest(label=label), self.assertRaises(Invalid):
                apply_before_restore(snap, audit, supplied, checkpoint=anchor, control_key=control)
        self.assertEqual(list(self.root.iterdir()), [])  # pure preflight; no destination or publication

    def test_missing_archive_member_is_not_a_partial_recovery(self):
        source = Workspace.create(self.root/"source", default_config(SCOPE))
        source.owner("private", receipt("blue", "blue")+[review("blue", ["blue"])], expected=0)
        kit = Kit.create(self.root/"kit", source)
        archive, partial, target = self.root/"archive", self.root/"incomplete-media", self.root/"not-created"
        kit.backup(source, archive)
        copytree(archive, partial, ignore=ignore_patterns("private.bundle"))
        self.assertTrue((archive/"private.bundle").is_file())  # the intact backup stays untouched
        with self.assertRaises(FileNotFoundError):
            kit.restore(partial, target)
        self.assertFalse(target.exists())

    def test_known_missing_original_remains_pending_across_an_intact_restore(self):
        source = Workspace.create(self.root/"source", default_config(SCOPE))
        source.owner("private", receipt("old", "blue")+[review("old", ["old"])], expected=0)
        client = Client(source, SCOPE)
        self.addCleanup(client.close)
        query = {"action": "read", "anchor": "channel", "day": DAY}
        old = client.call(query)
        self.assertEqual(old["value"], "blue")
        check = {"action": "check", "day": DAY, "pin": old["pin"]}
        self.assertEqual(client.call(check), {"status": "ready"})
        # A genuine synthetic receipt says an independent source is unavailable;
        # it is not the sought original and cannot confirm either old or new value.
        report = event("notice", "capture", day=2, origin="fixture", edition="v1",
                       targets=["channel"], text="The revised swatch sheet has not arrived.")
        gap = event("waiting", "assess", day=2, receipt="notice", outcome="degraded",
                    reason="original is missing", retry="on receipt of original", claims=[])
        source.owner("private", [report, gap], expected=3)
        self.assertEqual(client.call(check), {"status": "pending"})
        self.assertEqual(client.call(query), {"status": "pending"})
        kit = Kit.create(self.root/"independent", source)
        archive, dest = self.root/"backup", self.root/"restored"
        kit.backup(source, archive)
        source.change(paused=True)
        self.assertEqual(kit.restore(archive, dest)["status"], "verified_paused")
        fresh = Workspace(dest).change(paused=False)
        reader = Client(fresh, SCOPE)
        self.addCleanup(reader.close)
        self.assertEqual(reader.call(query), {"status": "pending"})  # neither stale value nor usable pin
        self.assertEqual(reader.call(check), {"status": "denied"})
        store = Journal(fresh.paths["private"])
        self.assertEqual(store.read().queue["notice"]["status"], "degraded")
        self.assertEqual(store.read(version=3).query(SCOPE, "channel", DAY)["value"], "blue")
