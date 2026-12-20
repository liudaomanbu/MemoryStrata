import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from memorystrata import git_bridge
from memorystrata.client import Client
from memorystrata.operator import operate
from memorystrata.recovery import Kit
from memorystrata.security import DENIED
from memorystrata.wire import Invalid, Reuse, Stale
from memorystrata.workspace import Workspace, default_config


class OwnerIntakePrepareTest(unittest.TestCase):
    scope = "training"
    field = "practice-sign"
    when = "2020-04-01"

    def setUp(self):
        tmp = TemporaryDirectory(prefix="owner-cas-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = default_config(self.scope)
        cfg["scopes"]["discarded-training"] = "private"
        self.w = Workspace.create(self.root/"primary", cfg)

    def op(self, w, action, **kw):
        return operate(w, self.scope, {"action": action, **kw})

    def prepare(self, w=None, field=None):
        return self.op(w or self.w, "owner-intake-prepare", anchor=field or self.field, when=self.when)

    def capture(self, rid, w=None, field=None, **kw):
        return self.op(w or self.w, "owner-intake-capture", id=rid, anchor=field or self.field,
                       source="Fictional example evidence.", value="Synthetic decision.",
                       rationale="Owner review required.", **kw)

    def published(self, w=None):
        w = w or self.w
        return git_bridge.pinned_snapshot(w.paths["private"])

    def version(self, w=None):
        return self.op(w or self.w, "status")["version"]

    def test_reads_field_and_version_from_same_snapshot(self):
        c = Client(self.w, self.scope)
        self.addCleanup(c.close)
        c.call({"action":"suggest", "id":"seed-field", "anchor":self.field, "day":self.when,
                "text":"Synthetic prior state.", "value":"Choose the green sign."})
        review = self.op(self.w, "review", anchor=self.field, when=self.when)
        self.op(self.w, "decide", anchor=self.field, when=self.when, ticket=review["ticket"],
                choose=review["claims"][0]["id"], reason="Synthetic training confirmation.")
        prepared = self.prepare()
        self.assertEqual(prepared["field"]["value"], "Choose the green sign.")
        self.assertEqual(prepared["field"]["version"], prepared["basis"]["version"])
        self.assertEqual(prepared["basis"]["version"], self.version())

    def test_interleaved_during_pinned_read_returns_no_basis(self):
        original = git_bridge.pinned_snapshot
        peer = Workspace(self.w.root)
        def interleave(path):
            snap = original(path)
            with patch.object(git_bridge, "pinned_snapshot", original):
                self.capture("intervening", peer, field="another-field")
            return snap
        with patch.object(git_bridge, "pinned_snapshot", side_effect=interleave):
            with self.assertRaises(Stale):
                self.prepare()
        current = self.prepare()
        self.assertEqual(current["field"]["status"], "absent")
        self.assertEqual(current["basis"]["version"], self.version())

    def test_unrelated_same_partition_change_requires_new_human_review(self):
        basis = self.prepare()["basis"]
        self.capture("other-receipt", field="another-field")
        last = self.published()
        with self.assertRaises(Stale):
            self.capture("potential-edit", basis=basis)
        self.assertEqual(last, self.published())
        updated = self.prepare()
        self.assertEqual(updated["field"]["status"], "absent")
        self.assertEqual(self.capture("potential-edit", basis=updated["basis"])["status"],
                         "owner_review_pending")

    def test_basis_binds_field_and_authority_and_exact_retry_is_read_only(self):
        basis = self.prepare()["basis"]
        peer = Workspace.create(self.root/"peer", default_config(self.scope))
        self.assertEqual(self.version(peer), basis["version"])
        for args in ({"w":peer}, {"field":"another-field"}):
            with self.assertRaises(Stale):
                self.capture("pending-draft", basis=basis, **args)
        self.assertEqual(self.capture("pending-draft", basis=basis)["status"], "owner_review_pending")
        after = self.published()
        self.assertEqual(self.capture("pending-draft", basis=basis)["status"], "owner_review_pending")
        self.assertEqual(self.published(), after)
        review = self.op(self.w, "owner-intake-view", receipt="pending-draft")
        self.op(self.w, "owner-intake-review", receipt="pending-draft",
                ticket=review["ticket"], choice="dismiss", reason="Different explicit review reason.")
        after = self.published()
        self.assertEqual(self.capture("pending-draft", basis=basis)["status"], "already_reviewed")
        self.assertEqual(self.published(), after)
        with self.assertRaises(Reuse):
            self.op(self.w, "owner-intake-capture", id="pending-draft", anchor=self.field,
                    source="Changed synthetic bytes.", value="Synthetic decision.",
                    rationale="Owner review required.", basis=basis)
        self.assertEqual(self.published(), after)

    def test_policy_and_restored_equal_version_do_not_match(self):
        self.capture("retained-receipt")
        original = self.prepare()["basis"]
        Kit.create(self.root/"kit", self.w)
        kit = Kit(self.root/"kit")
        kit.backup(self.w, self.root/"snapshot.ms")
        kit.restore(self.root/"snapshot.ms", self.root/"restored")
        restored = Workspace(self.root/"restored").change(paused=False)
        # Authenticated restore deliberately retains vault ID, but rotates policy.
        self.assertEqual(restored.identity, self.w.identity)
        self.assertNotEqual(restored.policy, self.w.policy)
        self.assertEqual(self.version(restored), original["version"])
        changed_policy = self.w.change(paused=True).change(paused=False)
        self.assertEqual(self.version(changed_policy), original["version"])
        for w in (changed_policy, restored):
            last = self.published(w)
            for receipt in ("future-receipt", "retained-receipt"):
                with self.assertRaises(Stale):
                    self.capture(receipt, w, basis=original)
            self.assertEqual(last, self.published(w))
        self.assertEqual(self.capture("future-receipt", restored, basis=self.prepare(restored)["basis"])["status"],
                         "owner_review_pending")

    def test_filtered_recovery_has_new_identity_even_at_same_numeric_version(self):
        self.capture("retained-receipt")
        basis = self.prepare()["basis"]
        Kit.create(self.root/"filter-kit", self.w)
        kit = Kit(self.root/"filter-kit")
        paused = self.w.change(paused=True)
        clean = self.root/"clean"
        plan = kit.plan(paused, ["discarded-training"], clean)
        kit.isolate(paused, ["discarded-training"], clean, plan["approve"])
        restored = Workspace(clean).change(paused=False)
        self.assertNotEqual(restored.identity, self.w.identity)
        self.assertEqual(self.version(restored), basis["version"])
        before = self.published(restored)
        with self.assertRaises(Stale):
            self.capture("new-receipt", restored, basis=basis)
        self.assertEqual(before, self.published(restored))

    def test_concurrent_publication_after_validation_is_refused_by_journal(self):
        basis = self.prepare()["basis"]
        original = self.w.owner_reserved
        peer = Workspace(self.w.root)
        published = []
        def update(level, event, *, expected, expected_authority):
            self.capture("published-before-lock", peer, field="unrelated-field")
            published.append(self.published())
            return original(level, event, expected=expected, expected_authority=expected_authority)
        with patch.object(self.w, "owner_reserved", side_effect=update):
            with self.assertRaises(Stale):
                self.capture("must-not-write", basis=basis)
        self.assertEqual(published, [self.published()])

    def test_context_rotation_after_operator_validation_is_refused_under_lock(self):
        basis = self.prepare()["basis"]
        original = self.w.owner_reserved
        before = self.published()
        def rotate(level, event, *, expected, expected_authority):
            self.assertTrue(Workspace(self.w.root).rotate_context(self.scope))
            return original(level, event, expected=expected, expected_authority=expected_authority)
        with patch.object(self.w, "owner_reserved", side_effect=rotate):
            with self.assertRaises(Stale):
                self.capture("must-not-write", basis=basis)
        self.assertEqual(before, self.published())
        current = Workspace(self.w.root)
        self.assertEqual(self.capture("can-retry-after-fresh-preview", current,
                                      basis=self.prepare(current)["basis"])["status"], "owner_review_pending")

    def test_future_boundary_can_change_field_without_a_publication(self):
        c = Client(self.w, self.scope)
        self.addCleanup(c.close)
        c.call({"action":"suggest", "id":"future-source", "anchor":self.field, "day":self.when,
                "text":"Fictional future state.", "value":"Choose the red sign."})
        draft = self.op(self.w, "review", anchor=self.field, when=self.when)
        self.op(self.w, "decide", anchor=self.field, when=self.when, ticket=draft["ticket"],
                choose=draft["claims"][0]["id"], reason="Fictional future sign confirmed.")
        before = self.op(self.w, "owner-intake-prepare", anchor=self.field, when="2020-03-31")
        after = self.prepare()
        self.assertEqual(before["basis"]["version"], after["basis"]["version"])
        self.assertEqual(before["field"]["status"], "absent")
        self.assertEqual(after["field"]["value"], "Choose the red sign.")
        self.assertEqual(after["field"]["status"], "ready")
        self.assertEqual(self.capture("future-change-draft", basis=before["basis"])["status"],
                         "owner_review_pending")
        self.assertEqual(self.prepare()["field"]["status"], "pending")

    def test_pending_and_withdrawn_views_never_return_current_value(self):
        c = Client(self.w, self.scope)
        self.addCleanup(c.close)
        c.call({"action":"suggest", "id":"withdrawn-source", "anchor":self.field, "day":self.when,
                "text":"Fictional prior state.", "value":"Choose the white sign."})
        draft = self.op(self.w, "review", anchor=self.field, when=self.when)
        claim = draft["claims"][0]["id"]
        self.op(self.w, "decide", anchor=self.field, when=self.when, ticket=draft["ticket"],
                choose=claim, reason="Fictional sign confirmed.")
        ready_basis = self.prepare()["basis"]
        self.op(self.w, "withdraw", id="withdrawn-change", claims=[claim],
                reason="Sign removed in the fictional trial.", expected=self.version())
        withdrawn = self.prepare()
        self.assertNotIn("value", withdrawn["field"])
        self.assertNotEqual(withdrawn["field"]["status"], "ready")
        with self.assertRaises(Stale):
            self.capture("stale-withdrawn", basis=ready_basis)
        saved = self.capture("withdrawn-followup", basis=withdrawn["basis"])
        self.assertEqual(saved["status"], "owner_review_pending")
        pending = self.prepare()
        self.assertEqual(pending["field"]["status"], "pending")
        self.assertNotIn("value", pending["field"])
        self.assertEqual(self.capture("another-pending", basis=pending["basis"])["status"],
                         "owner_review_pending")

    def test_same_validated_authority_tuple_is_forwarded(self):
        basis = self.prepare()["basis"]
        authority = self.w.owner_authority(self.scope)
        actual = self.w.owner_reserved
        tracked = []
        def commit(level, event, *, expected, expected_authority):
            tracked.append(expected_authority)
            return actual(level, event, expected=expected, expected_authority=expected_authority)
        with patch.object(self.w, "owner_authority", side_effect=[authority]), \
             patch.object(self.w, "owner_reserved", side_effect=commit):
            self.assertEqual(self.capture("carried-binding", basis=basis)["status"],
                             "owner_review_pending")
        self.assertIs(tracked[0], authority)

    def test_model_facing_client_cannot_prepare_or_submit_owner_capture(self):
        c = Client(self.w, self.scope)
        self.addCleanup(c.close)
        before = self.published()
        self.assertEqual(c.call({"action":"owner-intake-prepare", "anchor":self.field, "when":self.when}),
                         DENIED)
        self.assertEqual(c.call({"action":"owner-intake-capture", "id":"forged-owner-capture",
                                 "anchor":self.field, "basis":self.prepare()["basis"]}), DENIED)
        self.assertEqual(before, self.published())

    def test_legacy_and_numeric_compare_and_swap_remain_explicit(self):
        version = self.version()
        self.capture("legacy-receipt")
        saved = self.published()
        with self.assertRaises(Stale):
            self.capture("stale-receipt", expected_version=version)
        with self.assertRaises(Invalid):
            self.capture("mixed-preconditions", expected_version=version, basis=self.prepare()["basis"])
        self.assertEqual(saved, self.published())
        self.assertEqual(self.capture("numeric-receipt", expected_version=self.version())["status"],
                         "owner_review_pending")


if __name__ == "__main__":
    unittest.main()

