"""V0 security-root tests. All identities and content are fictional.

These tests are deterministic data/ledger checks, not an OS/host/identity
probe. They neither contact a service nor exercise a real privileged action.
"""
from copy import deepcopy
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest

from memorystrata.security import (
    CompleteRoute, PHYSICAL_MINIMUM, SecurityHistory, TierPolicy, local_default_tiers,
    owner_turn_matches, route_allowed, validate_admission, validate_owner_turn,
)
from memorystrata.wire import Invalid, sha

BASE = "2031-05-01T00:00:00Z"
LATER = "2031-05-01T01:00:00Z"
HEAD = "a" * 40
OBS = {"observation": "local_bound", "producer": "unverified",
       "authorization": "unverified", "execution": "unverified"}
PUBLIC = frozenset()
PRIVATE = PHYSICAL_MINIMUM["private"]


def route(a="local-harness-bound", b="group-alpha", c="private-store"):
    return CompleteRoute.parse({"A": None if a is None else [a],
                                "B": None if b is None else [b],
                                "C": None if c is None else [c],
                                "purpose": "read-note", "shape": "paraphrase",
                                "retention": "local-session"})


def admission(position, ident, *, after=(), C=(), K_c=(), K_i=(), lock=None, frontier="policy-1"):
    return {"principal_id": "agent:workstation", "device_id": "node-fixture",
            "venue": "local-bound", "binding_id": "binding-fixture", "binding_epoch": "epoch-1",
            "policy_epoch": "policy-1", "governance_frontier": frontier,
            "acceptance_position": position, "occurrence_id": ident,
            "roles": {"observer": "agent:workstation", "producer": "unknown", "signer": None,
                      "authorizer": None, "executor": None},
            "p_hist": [], "proof": deepcopy(OBS), "tier_id": "private",
            "after": list(after), "C": list(C), "K_c": list(K_c), "K_i": list(K_i), "W_lock": lock}


def action(route_value=None, head=HEAD, target="proposal-fixture", kind="confirm-scope", effect="first option"):
    return {"action": kind, "target": target, "head": head,
            "effect": effect, "route": (route_value or route()).record(),
            "tier_id": "private", "expires_at": LATER, "uses": 1, "revocation": "policy-bound"}


def turn(*, authorized=True, ident="native-one", scope_action=None, frontier="policy-1"):
    text = "1" if authorized else "A fictional ordinary turn"
    scope_action = scope_action or action()
    return {"ingress": "console", "principal_id": "owner", "device_id": "node-fixture",
            "binding_epoch": "epoch-1", "policy_epoch": "policy-1",
            "governance_frontier": frontier, "native_id": ident,
            "text": text, "text_sha256": sha(text.encode()),
            "proposal": {"title": "Fictional proposal", "target": scope_action["target"],
                         "head": scope_action["head"], "options": [scope_action["effect"], "second option"], "chosen": 0}
            if authorized else None, "action_scope": scope_action if authorized else "none"}


def event(uid, op, data, **more):
    return {"id": uid, "at": BASE, "scope": "unit", "op": op, "data": data, **more}


def consume(receipt, turn_data, operation="operation-one"):
    return {"receipt": receipt, "proposal": turn_data["proposal"],
            "action_scope": turn_data["action_scope"], "policy_epoch": "policy-1",
            "binding_epoch": "epoch-1", "governance_frontier": turn_data["governance_frontier"],
            "operation_id": operation}


def governance_events(uid, target, kind, reason, previous, *, target_event):
    from memorystrata.journal import stable
    fixture = turn(ident=uid+"-native", frontier=previous or "policy-1",
                   scope_action=action(head=sha(stable(target_event)), target=target, kind=kind, effect=reason))
    receipt, op = uid+"-turn", uid+"-operation"
    return [event(receipt, "security-owner-turn", fixture),
            event(uid+"-consume", "security-consume", consume(receipt, fixture, op)),
            event(uid, "security-governance",
                  {"target": target, "action": kind, "reason": reason, "previous": previous,
                   "receipt": receipt, "operation_id": op})]


class RouteContract(unittest.TestCase):
    def test_complete_pair_not_independent_columns_and_display_rename(self):
        one, two = route(), route("approved-cloud", "group-beta")
        rows = local_default_tiers({"private": [one.record(), two.record()]})
        policy = TierPolicy(rows)
        def can(actual, payload="fictional note", sources=None, closure=None, **args):
            return route_allowed(policy, actual, own_tier="private", payload=payload,
                                 sources=sources or {}, source_closure=closure or {"C": [], "K_c": [], "K_i": []},
                                 live=args.get("live", True), evidence_ok=args.get("evidence_ok", True),
                                 authority_ok=args.get("authority_ok", True),
                                 sink=args.get("sink", "sink-1"),
                                 protection_by_partition={"private": PRIVATE})
        self.assertTrue(can(one))
        self.assertTrue(can(two))
        self.assertFalse(can(route("approved-cloud", "group-alpha")))
        for flag in ("live", "evidence_ok", "authority_ok"):
            self.assertFalse(can(one, **{flag: False}))
        self.assertFalse(can(route(a=None)))
        with self.assertRaises(Invalid):
            route(a="unknown")
        renamed = deepcopy(rows)
        renamed[2]["display"] = "公开"
        self.assertEqual(policy.effective_digest(), TierPolicy(renamed).effective_digest())
        swapped = deepcopy(renamed)
        swapped[2]["routes"] = [route("approved-cloud", "group-alpha").record(),
                                route("local-harness-bound", "group-beta").record()]
        delta = policy.changes(TierPolicy(swapped))
        self.assertEqual((len(delta["added"]), len(delta["removed"])), (2, 2))
        self.assertEqual(policy.resolve("mentionable").physical_partition_id,
                         policy.resolve("private").physical_partition_id)

    def test_transitive_sources_and_explicit_route_lock(self):
        one, two = route(), route("approved-cloud", "group-beta")
        policy = TierPolicy(local_default_tiers({"private": [one.record(), two.record()]}))
        sources = {"old": {"status": "admitted", "admission": admission(1, "old", lock=[one.record()])},
                   "new": {"status": "admitted", "admission": admission(2, "new", K_c=["old"])}}
        check = lambda actual, closure, sink="sink-1": route_allowed(
            policy, actual, own_tier="private", payload="fictional note", sources=sources,
            source_closure=closure, live=True, evidence_ok=True, authority_ok=True,
            sink=sink, protection_by_partition={"private": PRIVATE})
        closure = {"C": ["new"], "K_c": [], "K_i": []}
        self.assertTrue(check(one, closure))
        self.assertFalse(check(two, closure))  # inherited route lock
        self.assertFalse(check(one, {"C": [], "K_c": [], "K_i": ["new"]}, "sink-4"))
        self.assertTrue(check(one, {"C": [], "K_c": [], "K_i": ["new"]}))
        sources["old"]["status"] = "isolated"
        self.assertFalse(check(one, closure))

    def test_missing_physical_evidence_and_unknown_or_retired_tier(self):
        one = route()
        policy = TierPolicy(local_default_tiers({"private": [one.record()]}))
        kwargs = dict(own_tier="private", payload="fictional", sources={},
                      source_closure={"C": [], "K_c": [], "K_i": []},
                      live=True, evidence_ok=True, authority_ok=True,
                      sink="sink-1", protection_by_partition={"private": PUBLIC})
        self.assertFalse(route_allowed(policy, one, **kwargs))
        with self.assertRaises(Invalid):
            policy.resolve("unknown")
        rows = local_default_tiers({"private": [one.record()]})
        rows[2]["retired"] = True
        newer = TierPolicy(rows)
        self.assertTrue(newer.resolve("private").retired)
        with self.assertRaises(Invalid):
            newer.resolve("private", new=True)
        with self.assertRaises(Invalid):
            newer.changes(policy)
        # Once retired, an old reference still resolves through the current
        # route and physical requirements; no new assignment or new route.
        kwargs["protection_by_partition"] = {"private": PRIVATE}
        self.assertFalse(route_allowed(newer, one, **kwargs))
        self.assertTrue(route_allowed(newer, one, **kwargs, assigning=False))
        self.assertFalse(route_allowed(newer, route(b="group-beta"), **kwargs, assigning=False))
        kwargs["own_tier"] = "unknown"
        self.assertFalse(route_allowed(newer, one, **kwargs, assigning=False))


class LocalSecurityHistory(unittest.TestCase):
    def test_non_authorizing_observation_and_portable_disabled(self):
        data = admission(1, "fixture-turn")
        self.assertEqual(validate_admission(data)["proof"]["producer"], "unverified")
        for key, value in (("venue", "remote-unverified"), ("device_id", "unknown"),
                           ("roles", {**data["roles"], "observer": "unknown"})):
            mismatch = {**data, key: value}
            with self.assertRaises(Invalid):
                validate_admission(mismatch)
        for claim in ("producer", "observation", "authorization"):
            invalid = deepcopy(data)
            invalid["proof"][claim] = "portable_verified"
            with self.assertRaises(Invalid):
                validate_admission(invalid)

    def test_displayed_choice_and_ordinary_turn_are_distinct(self):
        valid = turn()
        validate_owner_turn(valid)
        match = lambda obj, proposal, scope: owner_turn_matches(
            obj, proposal=proposal, action_scope=scope, policy_epoch="policy-1",
            binding_epoch="epoch-1", governance_frontier="policy-1", now=BASE)
        self.assertTrue(match(valid, valid["proposal"], valid["action_scope"]))
        normal = turn(authorized=False)
        validate_owner_turn(normal)
        self.assertFalse(match(normal, valid["proposal"], valid["action_scope"]))
        changed = deepcopy(valid["proposal"])
        changed["options"].reverse()
        changed["chosen"] = 1
        self.assertFalse(match(valid, changed, valid["action_scope"]))
        self.assertFalse(match(valid, valid["proposal"], action(head="b"*40)))
        relayed = {**valid, "ingress": "user"}
        with self.assertRaises(Invalid):
            validate_owner_turn(relayed)

    def test_same_own_receipt_cannot_be_consumed_twice_in_pure_replay(self):
        h = SecurityHistory()
        original = turn()
        h.accept(event("owner-turn", "security-owner-turn", original), 1)
        h.accept(event("receipt-use", "security-consume", consume("owner-turn", original)), 2)
        with self.assertRaises(Invalid):
            h.accept(event("receipt-use-two", "security-consume",
                           consume("owner-turn", original, "operation-two")), 3)

    def test_bad_backing_proof_isolated_without_erasing_earlier_observation(self):
        from memorystrata.security import SecurityHistory
        h = SecurityHistory()
        original = event("fact-a", "security-observe", {"payload": "fictional observed value"},
                         admission=admission(1, "occurrence-a"))
        h.accept(original, 1)
        after = deepcopy(h.view(accepted=1, governance=1))
        invalid = {"target_event_id": "fact-a", "purpose": "cross-check", "claim": "producer",
                   "requested_kind": "portable_verified", "status": "verification_failed",
                   "material_sha256": sha(b"fictional certificate material")}
        h.accept(event("failed-proof", "security-proof", invalid), 2)
        self.assertEqual(h.view(accepted=2, governance=2), after)
        self.assertEqual(h.proofs["failed-proof"]["data"]["status"], "verification_failed")

    def test_two_cutoffs_dependencies_and_latest_tombstone(self):
        h = SecurityHistory()
        originals = {}
        for i, (uid, sources) in enumerate((("a", []), ("x", ["a"]), ("y", ["x"]), ("z", ["a"])), 1):
            originals[uid] = event(uid, "security-observe", {"payload": "fictional "+uid},
                                    admission=admission(i, "occurrence-"+uid, C=sources))
            h.accept(originals[uid], i)
        for i, step in enumerate(governance_events("g1", "x", "invalidate",
                                      "fictional suspect window", None, target_event=originals["x"]), 5):
            h.accept(step, i)
        self.assertEqual(h.view(accepted=4, governance=4)["y"]["status"], "admitted")
        self.assertEqual(h.view(accepted=4, governance=7)["y"]["status"], "isolated")
        self.assertEqual(h.view(accepted=4, governance=7)["z"]["status"], "admitted")
        for i, step in enumerate(governance_events("g2", "a", "tombstone",
                                      "fictional new tombstone", "g1", target_event=originals["a"]), 8):
            h.accept(step, i)
        self.assertEqual(h.view(accepted=4, governance=1)["z"]["status"], "isolated")
        self.assertEqual(h.view(accepted=4, governance=7), h.view(accepted=4, governance=7))

    def test_native_ordinary_receipt_links_exact_source_and_never_authorizes(self):
        from memorystrata.security import native_owner_turn_id
        h = SecurityHistory()
        meta = admission(1, "fictional-native-occurrence")
        meta.update(principal_id="owner", roles={**meta["roles"],"observer":"owner"})
        source = event("native-source","capture",{"text":"fictional original","harness":"codex"},
                       admission=meta)
        h.accept(source,1)
        receipt = {**turn(authorized=False), "ingress":"native-hook",
                   "source_receipt":"native-source","native_binding_id":meta["binding_id"],
                   "native_occurrence_id":meta["occurrence_id"],"native_host":"codex",
                   "text":source["data"]["text"],"text_sha256":sha(source["data"]["text"].encode()),
                   "native_id":native_owner_turn_id("native-source",meta["binding_id"],meta["occurrence_id"])}
        # Pure grammar/replay fixture, not a claim about a living person's
        # submission, and never sent to Journal or the native verifier.
        with self.assertRaises(Invalid):
            h.accept(event("bad-native-text","security-owner-turn",
                           {**receipt,"text":"fictional other","text_sha256":sha(b"fictional other")}),2)
        with self.assertRaises(Invalid):
            validate_owner_turn({**receipt,"action_scope":action()})
        from memorystrata.journal import _validate_native_owner_new_source
        from types import SimpleNamespace
        pending_receipt = event("native-receipt","security-owner-turn",receipt)
        # A pure structural comparison: it does not publish a receipt.
        _validate_native_owner_new_source(SimpleNamespace(security_history=h),pending_receipt,0)
        with self.assertRaises(Invalid):
            _validate_native_owner_new_source(SimpleNamespace(security_history=h),pending_receipt,1)
        h.accept(pending_receipt,2)
        self.assertEqual(h.native_owner_sources,{"native-source":"native-receipt"})
        self.assertEqual(h.admissions["native-source"]["admission"],meta)
        self.assertFalse(owner_turn_matches(receipt,proposal=None,action_scope=action(),
                         policy_epoch=meta["policy_epoch"],binding_epoch=meta["binding_epoch"],
                         governance_frontier=meta["governance_frontier"],now=BASE))
        with self.assertRaises(Invalid):
            h.accept(event("duplicate-native","security-owner-turn",receipt),3)

    def test_replay_rejects_old_frontier_and_a_changed_governance_target(self):
        from memorystrata.journal import stable
        h = SecurityHistory()
        source = event("source", "security-observe", {"payload": "fictional original"},
                       admission=admission(1, "source-occurrence"))
        h.accept(source, 1)
        stale = turn(ident="stale-native",
                     scope_action=action(head=sha(stable(source)), target="source"))
        h.accept(event("stale-turn", "security-owner-turn", stale), 2)
        for i, row in enumerate(governance_events("new-g", "source", "invalidate", "fictional",
                                                  None, target_event=source), 3):
            h.accept(row, i)
        with self.assertRaises(Invalid):
            h.accept(event("stale-new", "security-observe", {"payload": "fictional later"},
                           admission=admission(6, "later")), 6)
        with self.assertRaises(Invalid):
            h.accept(event("stale-use", "security-consume", consume("stale-turn", stale)), 6)
        self.assertNotIn("stale-turn", h.consume)
        self.assertNotIn("stale-new", h.admissions)
        later = event("later", "security-observe", {"payload":"fictional independent"},
                      admission=admission(6, "later", frontier="new-g"))
        h.accept(later, 6)
        bad = governance_events("bad-g", "later", "tombstone", "fictional altered source",
                                "new-g", target_event={**later, "data": {"payload":"different"}})
        h.accept(bad[0], 7)
        h.accept(bad[1], 8)
        with self.assertRaises(Invalid):
            h.accept(bad[2], 9)
        self.assertNotIn("bad-g", h.governance)
        self.assertEqual(h.view(accepted=6, governance=9)["later"]["status"], "admitted")


@unittest.skipUnless(which("git"), "ordinary local Git fixture required")
class ControlledJournalRecords(unittest.TestCase):
    def test_security_observation_and_failed_proof_rebuild_same_bytes(self):
        from memorystrata import authority
        from memorystrata.journal import Journal
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Journal.create(root/"journal.git")
        record = event("fact-a", "security-observe", {"payload": "fictional local input"},
                       admission=admission(1, "occurrence-a"))
        with self.assertRaises(Invalid):
            store.commit([record], expected=0)  # not an ordinary submit shape
        first = store._commit_security([record], expected=0)
        self.assertEqual(store._commit_security([record], expected=0), first)
        self.assertEqual(store.read().version, 1)
        self.assertEqual(store.read().raw, {})
        self.assertEqual(store.security_view(accepted=1, governance=1)["fact-a"]["status"], "admitted")
        bad = event("bad-proof", "security-proof",
                    {"target_event_id": "fact-a", "purpose": "cross-check", "claim": "producer",
                     "requested_kind": "portable_verified", "status": "verification_failed",
                     "material_sha256": sha(b"fictional unsupported proof")})
        store._commit_security([bad], expected=1)
        self.assertEqual(store.read().events["fact-a"], record)
        tomb = governance_events("g1", "fact-a", "tombstone", "fictional deletion marker", None,
                                 target_event=record)
        store._commit_security(tomb, expected=2)
        self.assertEqual(store.security_view(accepted=1, governance=1), {"fact-a": {"status": "isolated"}})
        # Only the test's newly created synthetic Git stores are compared.
        from memorystrata.journal import parse, reconstruct
        from memorystrata.ledger import package
        saved = store.inputs()
        snapshot, _, reconstructed = reconstruct("private", parse(saved)["journal"]["events"])
        self.assertEqual(package(snapshot), authority.export(store.path))
        self.assertEqual(reconstructed.security_history.view(accepted=1, governance=1),
                         store.security_view(accepted=1, governance=1))
        # Deterministic historical bytes do not authorize use of a restored
        # copy with an unverified current governance frontier.
        target = root/"reconstructed.git"
        with self.assertRaisesRegex(Invalid, "security frontier unverified"):
            Journal.rebuild(target, saved)
        self.assertFalse(target.exists())
        self.assertEqual(store.inputs(), saved)

    def test_ordinary_journal_submit_cannot_mint_owner_turn_or_admission(self):
        from memorystrata.journal import Journal
        root = Path(self.enterContext(TemporaryDirectory()))
        store = Journal.create(root/"journal.git")
        forged = event("self-claimed", "security-owner-turn", turn())
        false_admission = event("fake-capture", "capture",
                                {"origin": "fictional", "edition": "default",
                                 "text": "fictional note", "targets": []},
                                admission=admission(1, "fake"))
        before = store.inputs()
        for proposed in (forged, false_admission):
            with self.assertRaises(Invalid):
                store.commit([proposed], expected=0)
            self.assertEqual(store.inputs(), before)

    def test_new_security_backup_preserves_archive_but_not_unknown_future_authority(self):
        from memorystrata.recovery import Kit
        from memorystrata.workspace import Workspace, default_config
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"ordinary-fixture", default_config("unit"))
        store = w.broker.stores["private"]
        record = event("observation", "security-observe", {"payload": "fictional private observation"},
                       admission=admission(1, "new-native"))
        store._commit_security([record], expected=0)
        kit = Kit.create(root/"independent-fixture", w)
        archive = root/"synthetic-archive"
        kit.backup(w, archive)
        saved = {p.name: p.read_bytes() for p in archive.iterdir()}
        self.assertEqual(kit.verify_backup(archive)["status"],
                         "preflight_security_frontier_unverified")
        target = root/"not-created"
        with self.assertRaisesRegex(Invalid, "security frontier unverified"):
            kit.restore(archive, target)
        self.assertFalse(target.exists())
        self.assertEqual({p.name: p.read_bytes() for p in archive.iterdir()}, saved)
        self.assertEqual(store.read().events["observation"], record)


class WorkspaceLocalBinding(unittest.TestCase):
    # These use a new disposable private workspace, fictional configuration
    # and a local text observation. They do not impersonate native input,
    # exercise any governance action, or touch an existing user workspace.
    def config(self):
        from memorystrata.workspace import _local_route, default_config
        cfg = default_config("unit")
        local = _local_route("fixture")
        native = _local_route("", console=True)
        cfg["local_security"] = {
            "tiers": local_default_tiers({"private": [local.record(), native.record()]}),
            "bindings": [{"id": "fixture", "profile": "local", "scope": "unit", "device_id": "node-fixture",
                          "principal_id": "workstation-fixture", "tier_id": "private", "route": local.record()}],
        }
        return cfg

    def test_workspace_schema_requires_complete_actual_local_pair(self):
        from memorystrata.workspace import validate_config
        cfg = self.config()
        validate_config(cfg)
        changed = deepcopy(cfg)
        changed["local_security"]["bindings"][0]["route"]["B"] = ["external-group"]
        with self.assertRaises(Invalid):
            validate_config(changed)
        changed = deepcopy(cfg)
        changed["local_security"]["bindings"][0]["profile"] = "unknown"
        with self.assertRaises(Invalid):
            validate_config(changed)
        changed = deepcopy(cfg)
        changed["local_security"]["tiers"][2]["routes"] = []
        with self.assertRaises(Invalid):
            validate_config(changed)

    @unittest.skipUnless(which("git"), "git is required")
    def test_display_change_preserves_security_epoch_in_disposable_workspace(self):
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        cfg = deepcopy(w.config)
        cfg["local_security"]["tiers"][2]["display"] = "私域改名"
        renamed = w.change(cfg=cfg)
        self.assertEqual(w.security_epoch, renamed.security_epoch)
        self.assertEqual(w.security_policy.effective_digest(), renamed.security_policy.effective_digest())
        self.assertNotEqual(w.policy, renamed.policy)
        # No real permission change or permission operation is attempted.

    @unittest.skipUnless(which("git"), "git is required")
    def test_bound_internal_observation_uses_workspace_and_same_journal(self):
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        # Ordinary existing client issue remains an ordinary local profile,
        # not an attribution promotion or an owner-turn witness.
        ordinary = w.issue("local")
        self.assertIsNone(ordinary._security_binding)
        # Explicit trusted fixture adapter; no host connection or claimed
        # native-human event. Its only claim is acceptance of fictional bytes.
        bound = w._issue_local_bound("local", "unit")
        self.assertEqual(bound._security_binding.device_id, "node-fixture")
        first = w.broker._observe_controlled_local(bound, "unit", "fixture-occurrence", "fictional text")
        self.assertEqual(first["status"], "received")
        store = w.broker.stores["private"]
        book = store.read()
        receipt = first["receipt"]
        self.assertNotIn(receipt, book.raw)
        prior = book.events[receipt]
        meta = prior["admission"]
        self.assertEqual(meta["proof"], OBS)
        self.assertEqual(meta["policy_epoch"], w.security_epoch)
        self.assertEqual(meta["governance_frontier"], w.security_epoch)
        self.assertEqual(meta["principal_id"], "workstation-fixture")
        self.assertEqual(w.broker._read_controlled_local(bound, "unit", receipt),
                         {"status": "ready", "text": "fictional text", "untrusted": True})
        second = w.broker._observe_controlled_local(bound, "unit", "fixture-second", "fictional sequel")
        again = store.read()
        self.assertEqual(again.events[receipt], prior)
        new_meta = again.events[second["receipt"]]["admission"]
        self.assertEqual((new_meta["C"], new_meta["K_c"], new_meta["K_i"]), ([receipt],)*3)
        self.assertEqual(w.broker._observe_controlled_local(bound, "unit", "fixture-occurrence", "fictional text"),
                         {"status": "already_recorded", "receipt": receipt})
        self.assertEqual(store.read().version, 2)

    @unittest.skipUnless(which("git"), "git is required")
    def test_source_projection_keeps_unverified_material_and_blocks_mismatched_route(self):
        from memorystrata.book import Book
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        bound = w._issue_local_bound("local", "unit")
        # An in-memory replay fixture, no source is written or permission
        # issued by these invented fields. All four claims are unverified.
        book = Book()
        for ident, tier, target in (("visible", "private", "independent"),
                                    ("older", "private", "shared"),
                                    ("hidden", "mentionable", "shared")):
            meta = admission(book.version+1, ident)
            meta["tier_id"] = tier
            meta["proof"] = dict.fromkeys(OBS, "unverified")
            book.accept(event(ident, "capture", {
                "origin": "local", "edition": "default", "text": "ordinary fictional material",
                "targets": [target]}, admission=meta))
        originals = deepcopy(book.events)
        gate = w.broker
        books = {"private": book}
        view = gate._source_projection(bound, books, "unit")
        self.assertTrue(view.permits("private", {"visible"}))
        self.assertTrue(view.permits("private", {"older"}))
        self.assertFalse(view.permits("private", {"hidden"}))
        # Do not drop the hidden newer/pending influence and use older.
        self.assertEqual(view.anchor_sources("private", "shared"), {"older", "hidden"})
        self.assertEqual(gate._resolve(bound, books, "unit", "shared", "2031-05-02")[0],
                         {"status": "denied"})
        self.assertEqual(gate._resolve(bound, books, "unit", "independent", "2031-05-02")[0],
                         {"status": "pending"})
        self.assertFalse(view.whole_scope("private"))
        self.assertTrue(view.remember({"private": {"visible"}}))
        self.assertEqual(bound._security_seen, {"visible"})
        self.assertFalse(view.remember({"private": {"hidden"}}))
        self.assertEqual(book.events, originals)
        self.assertEqual(set(book.raw), {"visible", "older", "hidden"})
        self.assertEqual(w.broker.stores["private"].read().version, 0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_unbound_client_cannot_read_controlled_projection_as_ordinary(self):
        from memorystrata.client import Client
        from memorystrata.workspace import Workspace
        from memorystrata.worker import Worker
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        c = Client(w, "unit")
        self.addCleanup(c.close)
        # Existing ordinary wire profile selection is not a controlled
        # binding. Use fictional current material; do not exercise a native
        # owner control plane, model, governance operation or external host.
        raw = c.call({"action": "capture", "id": "fictional", "text": "ordinary sample"})
        self.assertEqual(raw, {"status": "denied"})
        for request in (
            {"action": "pending", "level": "private"},
            {"action": "start", "day": "2031-05-02"},
            {"action": "recall", "day": "2031-05-02"},
            {"action": "read", "anchor": "example", "day": "2031-05-02"},
            {"action": "reflect", "anchors": ["example"], "day": "2031-05-02"},
        ):
            self.assertEqual(c.call(request), {"status": "denied"})
        health = c.call({"action": "health", "level": "private", "reference_day": "2031-05-02",
                         "candidate_age_days": 4})
        self.assertEqual(health, {"status": "unverified"})
        self.assertEqual(c.call({"action": "triage", "level": "private", "cap": 1}),
                         {"status": "unverified"})
        # In the configured but not-yet-integrated controlled workspace the
        # ordinary structured processor cannot receive unbound material.
        with self.assertRaises(Invalid):
            Worker(c)._snapshot()
        self.assertEqual(w.broker.stores["private"].read().version, 0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_native_dispatcher_contract_one_raw_receipt_unverified_producer(self):
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.workspace import Workspace, _local_route
        from dataclasses import replace

        cfg = self.config()
        rows = cfg["local_security"]["bindings"]
        for ident, host in (("native-codex", "codex"), ("native-agy", "agy")):
            native_route = _local_route(ident).record()
            rows.append({**rows[0], "id": ident, "host": host, "route": native_route})
            cfg["local_security"]["tiers"][2]["routes"].append(native_route)
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", cfg, device_id="node-fixture")
        state = {"current":True}
        current = lambda: state["current"]
        generation = "d"*32
        opts = dict(binding_id="native-codex", host="codex", generation=generation,
                    current=current, native_session="fictional-session")
        with self.assertRaises(Invalid):
            Client._from_native_binding(w, "unit", **{**opts,"host":"agy"})
        c = Client._from_native_binding(w, "unit", **opts)
        self.addCleanup(c.close)
        self.assertEqual(c.session._security_binding.binding_id, "native-codex")
        self.assertEqual(c.call({"action":"capture","id":"wire-in","text":"fictional"}),
                         {"status":"denied"})
        # Explicitly fictional in-process adapter contract; no native host,
        # human verification or caller-selected proof is simulated as real.
        b = Binding("codex","unit","native-codex","fictional-session",True,True)
        from memorystrata.journal import stable
        def occurrence(turn):
            return "h-" + sha(stable(["native-capture","unit","native-codex","codex",
                                      "fictional-session",turn]))[:52]
        offer = CaptureOffer(occurrence("turn-one"),b,int(generation,16),"turn-one",
                             "fictional same text",object())
        with self.assertRaises(Invalid):
            c._native_capture_level(replace(offer,binding=replace(b,session="other-session")),current=current)
        with self.assertRaises(Invalid):
            c._native_capture_level(replace(offer,epoch=1),current=current)
        with self.assertRaises(Invalid):
            c._native_capture_level(replace(offer,capture_id="h-fictional-other"),current=current)
        self.assertEqual(c._native_capture_level(offer,current=current),"private")
        def unavailable():
            raise RuntimeError("fictional read-only witness unavailable")
        with self.assertRaisesRegex(Invalid,"native capture"):
            c._native_capture_level(offer,current=unavailable)
        store = w.broker.stores["private"]
        self.assertEqual(store.read().version,0)
        first = c._commit_native_capture(offer,current=current)
        self.assertEqual(first["status"],"received")
        record = store.read().events[first["receipt"]]
        self.assertEqual(record["data"]["text"],"fictional same text")
        self.assertEqual(record["admission"]["proof"],OBS)
        self.assertEqual(record["admission"]["occurrence_id"],offer.capture_id)
        self.assertEqual(store.read().security_history.turns,{})
        self.assertEqual(c._commit_native_capture(offer,current=current),
                         {"status":"already_recorded","receipt":first["receipt"]})
        second = c._commit_native_capture(replace(offer,capture_id=occurrence("turn-two"),turn="turn-two"),
                                          current=current)
        self.assertEqual(second["status"],"received")
        self.assertNotEqual(first["receipt"],second["receipt"])
        self.assertEqual(store.read().events[second["receipt"]]["admission"]["C"],[first["receipt"]])
        state["current"]=False
        with self.assertRaises(Invalid):
            c._native_capture_level(offer,current=current)
        self.assertEqual(c._commit_native_capture(offer,current=current), {"status":"denied"})
        self.assertEqual(store.read().version,2)
        self.assertEqual(store.read().events[first["receipt"]],record)

    @unittest.skipUnless(which("git"), "git is required")
    def test_legacy_raw_prediction_and_scalar_permits_unavailable_in_controlled_mode(self):
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",self.config(),device_id="node-fixture")
        g = w.broker
        s = w.issue("local")
        # These are new-mode refusal preconditions on fictional local
        # material, with no outbound transport, owner action or approval
        # created. No legacy approval/guard workflow is exercised.
        with self.assertRaises(Invalid):
            g._capture_fields(s,"unit","fictional","fictional original")
        with self.assertRaises(Invalid):
            g.approve(s,"unit","send","fictional-destination","private","fictional text",ttl=1)
        self.assertEqual(g.release(s,"unit","send","fictional-destination","private","fictional text"),
                         {"status":"denied"})
        self.assertEqual(g.approvals,{})
        self.assertEqual(w.broker.stores["private"].read().version,0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_configured_owner_does_not_make_an_unverified_hook_owner_proof(self):
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.workspace import Workspace, _local_route
        from memorystrata.journal import stable
        cfg = self.config()
        binding = cfg["local_security"]["bindings"][0]
        binding.update(host="codex",principal_id="owner",owner_turns=True)
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",cfg,device_id="node-fixture")
        generation, session, turn_id = "b"*32, "fictional-owner-session", "sample-turn"
        c = Client._from_native_binding(w,"unit",binding_id=binding["id"],host="codex",
                   generation=generation,current=lambda:True,native_session=session)
        self.addCleanup(c.close)
        pair = Binding("codex","unit",binding["id"],session,True,True)
        occurrence = "h-"+sha(stable(["native-capture","unit",binding["id"],"codex",session,turn_id]))[:52]
        offer = CaptureOffer(occurrence,pair,int(generation,16),turn_id,"fictional original",object())
        store = w.broker.stores["private"]
        # A self-reporting fixture indicates NO verified human witness.
        def self_report(_offer):
            self.fail("a per-request self-reporter is not the bound independent native verifier")
        for fake in (True,self_report,lambda _offer: {"role":"user"}):
            self.assertEqual(c._commit_native_capture(offer,current=lambda:True,owner_evidence=fake),
                             {"status":"denied"})
        self.assertEqual(store.read().version,0)
        observed = c._commit_native_capture(offer,current=lambda:True)
        self.assertEqual(observed["status"],"received")
        book = store.read()
        self.assertEqual(book.events[observed["receipt"]]["admission"]["proof"],OBS)
        self.assertEqual(book.security_history.turns,{})
        # A later claimed source cannot upgrade the original on replay.
        self.assertEqual(c._commit_native_capture(offer,current=lambda:True,owner_evidence=lambda _: True),
                         {"status":"already_recorded","receipt":observed["receipt"]})
        self.assertEqual(store.read().version,1)
        self.assertEqual(store.read().security_history.turns,{})

    @unittest.skipUnless(which("git"), "git is required")
    def test_controlled_owner_admin_route_and_mixed_scope_aggregates(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.journal import stable
        from memorystrata.operator import operate
        from memorystrata.project_cli import run
        from memorystrata.workspace import Workspace, _local_route

        cfg = self.config()
        cfg["local_security"]["bindings"][0]["host"] = "codex"
        hidden = _local_route("host-only").record()
        cfg["local_security"]["tiers"].append({
            **deepcopy(cfg["local_security"]["tiers"][2]),
            "tier_id": "host-only-tier", "display": "Host only", "routes": [hidden]})
        cfg["local_security"]["bindings"].append({
            **cfg["local_security"]["bindings"][0], "id": "host-only", "host": "agy",
            "tier_id": "host-only-tier", "route": hidden})
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", cfg, device_id="node-fixture")
        denied = {"status": "unavailable"}
        def owner(action, **fields):
            return operate(w, "unit", dict(action=action, **fields))
        def cli(action, **fields):
            request = root/"request.json"
            request.write_bytes(stable(dict(action=action, **fields)))
            return run(SimpleNamespace(verb="admin", home=w.root, scope="unit", input=request))

        # Explicit fictional native-adapter objects in one in-process
        # ordinary disposable ledger. No actual host or human proof.
        def collect(host, ident, session, turn_id, material):
            generation = "d"*32
            current = lambda: True
            client = Client._from_native_binding(w, "unit", binding_id=ident, host=host,
                       generation=generation, current=current, native_session=session)
            self.addCleanup(client.close)
            pair = Binding(host, "unit", ident, session, True, True)
            occurrence = "h-"+sha(stable(["native-capture", "unit", ident, host, session, turn_id]))[:52]
            offer = CaptureOffer(occurrence, pair, int(generation,16), turn_id, material, object())
            result = client._commit_native_capture(offer, current=current)
            self.assertEqual(result["status"], "received")
            return result["receipt"]

        visible = collect("codex", "fixture", "fixture-session", "one", "fictional visible original")
        self.assertEqual(owner("receipt", id=visible)["data"]["text"], "fictional visible original")
        self.assertEqual(cli("receipt", id=visible)["data"]["text"], "fictional visible original")
        self.assertEqual(owner("status")["progress"]["pending"], 1)
        self.assertEqual([r["receipt"] for r in owner("queue")["pending"]], [visible])
        private = collect("agy", "host-only", "other-fictional-session", "two", "fictional host-only original")
        store = w.broker.stores["private"]
        original = store.read().events[private]
        self.assertEqual(original["admission"]["tier_id"], "host-only-tier")
        self.assertEqual(owner("receipt", id=private), denied)
        self.assertEqual(cli("receipt", id=private), denied)
        self.assertEqual(owner("receipt", id="missing"), denied)
        self.assertEqual(cli("receipt", id="missing"), denied)
        self.assertEqual(owner("receipt", id=visible)["data"]["text"], "fictional visible original")
        # Global version/sequence/queue ordering is not independently
        # classified. No count, field name or cursor escapes on this route.
        for op, args in (("status", {}), ("queue", {}), ("urgent-list", {}),
                         ("history", {"anchor":"example"}),
                         ("review-update", {"anchor":"example","when":"2031-05-02"}),
                         ("review-history", {"anchor":"example","when":"2031-05-02","version":1}),
                         ("review", {"anchor":"example","when":"2031-05-02"}),
                         ("partial-review", {"receipt":private,"anchor":"example"}),
                         ("calibration", {"anchor":"example"}),
                         ("task", {"task":"example","day":"2031-05-02"}),
                         ("owner-intake-prepare", {"anchor":"example","when":"2031-05-02"}),
                         ("owner-intake-view", {"receipt":private})):
            self.assertEqual(owner(op, **args), denied, op)
        self.assertEqual(cli("status"), denied)
        self.assertEqual(cli("queue"), denied)
        self.assertEqual(owner("owner-intake-list"), {"receipts":[]})
        self.assertEqual(store.read().version, 2)
        self.assertEqual(store.read().events[private], original)

    @unittest.skipUnless(which("git"), "git is required")
    def test_owner_receipt_cannot_disclose_global_position_of_hidden_prefix(self):
        from types import SimpleNamespace
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.journal import stable
        from memorystrata.operator import operate
        from memorystrata.project_cli import run
        from memorystrata.workspace import Workspace, _local_route

        cfg = self.config()
        cfg["local_security"]["bindings"][0]["host"] = "codex"
        hidden_route = _local_route("host-only").record()
        cfg["local_security"]["tiers"].append({
            **deepcopy(cfg["local_security"]["tiers"][2]),
            "tier_id":"host-only-tier","display":"Host only","routes":[hidden_route]})
        cfg["local_security"]["bindings"].append({
            **cfg["local_security"]["bindings"][0],"id":"host-only","host":"agy",
            "tier_id":"host-only-tier","route":hidden_route})
        root = Path(self.enterContext(TemporaryDirectory()))
        def collect(w, host, ident, session, turn_id):
            generation, current = "c"*32, lambda: True
            client = Client._from_native_binding(w,"unit",binding_id=ident,host=host,
                        generation=generation,current=current,native_session=session)
            self.addCleanup(client.close)
            pair = Binding(host,"unit",ident,session,True,True)
            occurrence = "h-"+sha(stable(["native-capture","unit",ident,host,session,turn_id]))[:52]
            offer = CaptureOffer(occurrence,pair,int(generation,16),turn_id,"fictional original",object())
            result = client._commit_native_capture(offer,current=current)
            self.assertEqual(result["status"],"received")
            return result["receipt"]
        def visible(w):
            return collect(w,"codex","fixture","fixture-session","same-visible")
        def precursor(w):
            return collect(w,"agy","host-only","other-fictional-session","precursor")
        def read(w, rid):
            args = {"action":"receipt","id":rid}
            direct = operate(w,"unit",args)
            request = root/"receipt-request.json"
            request.write_bytes(stable(args))
            cli = run(SimpleNamespace(verb="admin",home=w.root,scope="unit",input=request))
            self.assertEqual(cli,direct)
            return direct

        # Identical visible occurrence, independent disposable ledgers. A
        # second native-shaped fixture binding contributes no C/K or after
        # dependency to the visible input. It still shifts global position.
        ordinary = Workspace.create(root/"only-visible",cfg,device_id="node-fixture")
        first = visible(ordinary)
        self.assertEqual(read(ordinary,first)["admission"]["acceptance_position"],1)
        mixed = Workspace.create(root/"hidden-before",cfg,device_id="node-fixture")
        hidden = precursor(mixed)
        last = visible(mixed)
        self.assertEqual(first,last)
        book = mixed.broker.stores["private"].read()
        original = deepcopy(book.events[last])
        self.assertEqual(original["admission"]["after"],[])
        self.assertEqual(original["admission"]["acceptance_position"],2)
        denied = {"status":"unavailable"}
        self.assertEqual(read(mixed,hidden),denied)
        self.assertEqual(read(mixed,last),denied)
        self.assertEqual(read(mixed,"missing"),denied)
        self.assertEqual(mixed.broker.stores["private"].read().events[last],original)

        # A separately configured, fully permitted route may disclose that
        # same real sequence two, without renumbering the authoritative row.
        allowed = deepcopy(cfg)
        allowed["local_security"]["tiers"][-1]["routes"].append(_local_route("",console=True).record())
        clear = Workspace.create(root/"both-visible",allowed,device_id="node-fixture")
        prior = precursor(clear)
        second = visible(clear)
        self.assertEqual(read(clear,prior)["admission"]["acceptance_position"],1)
        self.assertEqual(read(clear,second)["admission"]["acceptance_position"],2)

    @unittest.skipUnless(which("git"), "ordinary local read fixture required")
    def test_owner_receipt_governance_frontier_checks_cross_scope_and_transitive_history(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from memorystrata import git_bridge
        from memorystrata.book import Book
        from memorystrata.journal import reconstruct, stable
        from memorystrata.operator import operate
        from memorystrata.project_cli import run
        from memorystrata.workspace import Workspace, _local_route

        cfg = self.config()
        cfg["scopes"]["other"] = "private"
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"read-fixture",cfg,device_id="node-fixture")
        actual_route = _local_route("",console=True)
        denied = {"status":"unavailable"}

        def original(rows, ident, scope="unit", frontier="policy-1"):
            row = event(ident,"security-observe",{"payload":"fictional "+ident},
                        scope=scope,admission=admission(len(rows)+1,ident,frontier=frontier))
            rows.append(row)
            return row

        def ordinary(ident, frontier="policy-1"):
            return event(ident,"security-owner-turn",turn(authorized=False,ident=ident,
                                                        frontier=frontier))

        def governance(uid, target, previous=None, *, kind="tombstone"):
            # Pure event grammar/replay fixture only. No Workspace native
            # human-confirmation or governance method is invoked.
            reason = "fictional reason "+uid
            action_scope = action(route_value=actual_route,head=sha(stable(target)),
                                  target=target["id"],kind=kind,effect=reason)
            selected = turn(ident=uid+"-native",frontier=previous or "policy-1",
                            scope_action=action_scope)
            receipt, operation = uid+"-turn", uid+"-operation"
            scope = target["scope"]
            return [event(receipt,"security-owner-turn",selected,scope=scope),
                    event(uid+"-consume","security-consume",consume(receipt,selected,operation),scope=scope),
                    event(uid,"security-governance",{"target":target["id"],"action":kind,
                        "reason":reason,"previous":previous,"receipt":receipt,"operation_id":operation},scope=scope)]

        observed = []
        original_visibility = Book.owner_console_visible
        def observe(book, policy, route, scope, roots, **kw):
            observed.append(set(roots))
            return original_visibility(book,policy,route,scope,roots,**kw)

        def read(rows, rid):
            # Reconstruct authentic, validated ledger bytes entirely in
            # memory. Substitute only the already pinned read result; no
            # governance commit, physical target or action is performed.
            snapshot, _, replayed = reconstruct("private",rows)
            snapshot_before = stable(snapshot)
            request = {"action":"receipt","id":rid}
            path = root/"receipt-read.json"
            path.write_bytes(stable(request))
            with patch.object(git_bridge,"pinned_snapshot",return_value=(HEAD,snapshot)),                  patch.object(git_bridge,"still_published",return_value=True),                  patch.object(Book,"owner_console_visible",observe):
                direct = operate(w,"unit",request)
                cli = run(SimpleNamespace(verb="admin",home=w.root,scope="unit",input=path))
            self.assertEqual(direct,cli)
            self.assertEqual(stable(snapshot),snapshot_before)
            return direct, replayed

        rows = [ordinary("initial")]
        self.assertEqual(read(rows,"initial")[0]["data"]["governance_frontier"],"policy-1")
        foreign = original(rows,"foreign-source","other")
        rows.extend(governance("foreign-g",foreign))
        rows.append(ordinary("after-foreign",frontier="foreign-g"))
        target = original(rows,"local-source",frontier="foreign-g")
        local = governance("local-g",target,"foreign-g")
        rows.extend(local[:2])
        for rid in ("after-foreign","local-g-consume"):
            result, replayed = read(rows,rid)
            # The old generic predicate is intentionally unchanged;
            # these receipt-only fields require the additional read gate.
            self.assertTrue(replayed.owner_console_visible(w.security_policy,actual_route,"unit",{rid}))
            self.assertEqual(result,denied)
            self.assertIn("foreign-g",observed[-1])
        rows.append(local[2])
        rows.append(ordinary("after-local",frontier="local-g"))
        self.assertEqual(read(rows,"local-g")[0],denied)
        self.assertTrue({"local-g","foreign-g"} <= observed[-1])
        result, replayed = read(rows,"after-local")
        self.assertTrue(replayed.owner_console_visible(w.security_policy,actual_route,"unit",{"after-local"}))
        self.assertEqual(result,denied)
        self.assertTrue({"local-g","foreign-g"} <= observed[-1])
        self.assertEqual(read(rows,"missing")[0],denied)

        same = [ordinary("initial")]
        source = original(same,"same-source")
        same.extend(governance("same-g",source))
        same.append(ordinary("after-same",frontier="same-g"))
        result, replayed = read(same,"after-same")
        # Same-scope original remains unchanged; the current tombstone
        # deliberately closes the display of its referencing frontier.
        self.assertEqual(replayed.events["same-source"],source)
        self.assertTrue(replayed.owner_console_visible(w.security_policy,actual_route,"unit",{"after-same"}))
        self.assertEqual(result,denied)
        self.assertIn("same-g",observed[-1])
        self.assertEqual(read(same,"initial")[0]["data"]["governance_frontier"],"policy-1")
        self.assertEqual(w.broker.stores["private"].read().version,0)

    def test_owner_receipt_governance_reference_requires_shape_and_existing_event(self):
        from types import SimpleNamespace
        from memorystrata.operator import _receipt_governance_roots
        for op in ("security-owner-turn","security-consume"):
            for fields in ({"policy_epoch":"policy-1"},
                           {"governance_frontier":"policy-1"},
                           {"governance_frontier":False,"policy_epoch":"policy-1"},
                           {"governance_frontier":"missing","policy_epoch":"policy-1"}):
                # Pure invalid input shape; no journal/owner operation.
                b = SimpleNamespace(events={"fixture":{"op":op,"data":fields}})
                with self.subTest(op=op,fields=fields), self.assertRaises(Invalid):
                    _receipt_governance_roots(b,{"fixture"})
        for previous in (False, "missing", "not-governance"):
            b = SimpleNamespace(events={
                "fixture":{"op":"security-governance","data":{"previous":previous}},
                "not-governance":{"op":"security-observe","data":{}}})
            with self.subTest(previous=previous), self.assertRaises(Invalid):
                _receipt_governance_roots(b,{"fixture"})

    def test_owner_console_route_uses_each_current_control_and_content_source(self):
        from memorystrata.book import Book
        from memorystrata.workspace import _local_route
        console = _local_route("", console=True)
        host = _local_route("fixture")
        rows = self.config()["local_security"]["tiers"]
        rows.append({**deepcopy(rows[2]), "tier_id":"host-only-tier",
                     "display":"Host only","routes":[host.record()]})
        policy = TierPolicy(rows)
        b = Book()
        for i, (rid, tier, dependency) in enumerate((
                ("public-to-console", "private", None),
                ("host-only", "host-only-tier", None),
                ("control-dep", "private", "host-only")), 1):
            meta = admission(i, rid, K_i=[dependency] if dependency else [])
            meta["tier_id"] = tier
            b.accept(event(rid, "security-observe", {"payload":"fictional material"}, admission=meta))
        self.assertTrue(b.owner_console_visible(policy, console, "unit", {"public-to-console"}))
        self.assertFalse(b.owner_console_visible(policy, console, "unit", {"host-only"}))
        self.assertFalse(b.owner_console_visible(policy, console, "unit", {"control-dep"}))
        self.assertFalse(b.owner_console_visible(policy, console, "other", {"public-to-console"}))
        # Pure replay of fictional historical events, not publication or
        # invocation of the governance/control-plane entry.
        later = deepcopy(b)
        for row in governance_events("mask", "public-to-console", "tombstone", "fictional reason", None,
                                     target_event=b.events["public-to-console"]):
            later.accept(row)
        self.assertFalse(b.owner_console_visible(policy, console, "unit", {"public-to-console"}, current=later))
        self.assertTrue(b.owner_console_visible(policy, console, "unit", {"public-to-console"}))
        self.assertEqual(later.events["public-to-console"], b.events["public-to-console"])

    @unittest.skipUnless(which("git"), "git is required")
    def test_controlled_wire_handoff_gate_and_legacy_owner_input_before_write(self):
        from unittest.mock import patch
        from memorystrata.client import Client
        from memorystrata.journal import Journal
        from memorystrata.operator import operate
        from memorystrata.workspace import Workspace, default_config
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        c = Client(w, "unit")
        self.addCleanup(c.close)
        old_taint = c.session.taint
        work = w.root/"work"
        before = tuple(work.iterdir()) if work.is_dir() else None
        # This calls only the new wire pre-gate. The forbidden older
        # Workspace.handoff function must never execute or be tested.
        with patch.object(w, "handoff", side_effect=AssertionError("old entry is outside this test")) as old:
            self.assertEqual(c.call({"action":"handoff","level":"private","task":"fictional"}),
                             {"status":"denied"})
            old.assert_not_called()
        self.assertEqual(c.session.taint, old_taint)
        self.assertEqual(tuple(work.iterdir()) if work.is_dir() else None, before)
        spec = {"id":"fictional","op":"capture","data":{
            "origin":"fixture","edition":"default","text":"fictional schedule","targets":["example"]}}
        req = {"action":"submit","expected":0,"events":[spec]}
        with patch.object(w,"owner",side_effect=AssertionError("outside write boundary")) as write:
            self.assertEqual(operate(w,"unit",req),{"status":"unavailable"})
            self.assertEqual(operate(w,"unit",{"action":"partial-decide"}),{"status":"unavailable"})
            write.assert_not_called()
        self.assertEqual(w.broker.stores["private"].read().version,0)
        # Ordinary old mode is still an ordinary synthetic owner entry;
        # no old handoff is called in either mode.
        ordinary = Workspace.create(root/"ordinary",default_config("unit"))
        self.assertEqual(len(operate(ordinary,"unit",req)["receipts"]),1)
        self.assertEqual(ordinary.broker.stores["private"].read().events["fictional"]["data"],spec["data"])

    @unittest.skipUnless(which("git"), "git is required")
    def test_controlled_date_candidate_cannot_open_legacy_write_branch(self):
        from unittest.mock import patch
        from memorystrata.book import Book
        from memorystrata.operator import _date_candidate
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",self.config(),device_id="node-fixture")
        b = Book()
        meta = admission(1,"source")
        meta.update(policy_epoch=w.security_epoch, governance_frontier=w.security_epoch)
        b.accept(event("source","capture",{"origin":"fixture","edition":"default",
                        "text":"fictional schedule","targets":["example"]}, admission=meta))
        b.accept(event("assess","assess",{"receipt":"source","outcome":"ok","claims":[{
           "id":"claim","anchor":"example","when":"unknown","fragment":"fictional schedule",
           "grade":"reported","value":"fictional schedule"}]}))
        # An in-memory replay fixture, not an old capture admitted through
        # the controlled workspace. Only the new pre-gate is under test.
        data = {"anchor":"example","claim":"claim","when":"2031-05-02",
                "ticket":"fictional","reason":"fictional evidence"}
        with patch.object(w,"owner",side_effect=AssertionError("legacy write")) as write:
            self.assertEqual(_date_candidate(w,w.broker.stores["private"],b,"private","unit",data),
                             {"status":"unavailable"})
            write.assert_not_called()
        self.assertEqual(w.broker.stores["private"].read().version,0)

    def test_controlled_publish_confirmation_distinguishes_unknown_and_verified_receipt(self):
        from unittest.mock import patch
        from memorystrata import git_bridge
        from memorystrata.journal import Journal, _CommitOutcomeUnknown, reconstruct, read_snapshot
        from memorystrata.wire import Stale
        initial = reconstruct("private",[])[0]
        item = event("fictional-source","security-observe",{"payload":"fictional"},admission=admission(1,"one"))
        store = Journal("fictional-only")
        for error in (Invalid("fixture"), OSError("fixture"), ValueError("fixture")):
            # No actual publication or process/permission fault is caused.
            # These are ordinary synthetic return/exception substitutions.
            with self.subTest(error=type(error).__name__),                  patch.object(git_bridge,"pinned_snapshot",side_effect=[(HEAD,initial),error]) as lookup,                  patch.object(git_bridge,"_publish_git",side_effect=Invalid("fixture write attempt")) as publish:
                with self.assertRaises(_CommitOutcomeUnknown):
                    store._commit_security([item],expected=0)
                self.assertEqual(publish.call_count,1)
                self.assertEqual(lookup.call_count,2)
        with patch.object(git_bridge,"pinned_snapshot",return_value=(HEAD,initial)),              patch.object(git_bridge,"_publish_git",side_effect=Invalid("known unchanged authority")) as publish:
            with self.assertRaisesRegex(Invalid,"known unchanged authority"):
                store._commit_security([item],expected=0)
            self.assertEqual(publish.call_count,1)
        with patch.object(git_bridge,"pinned_snapshot",return_value=(HEAD,initial)),              patch.object(git_bridge,"_publish_git") as publish:
            with self.assertRaises(Stale):
                store._commit_security([item],expected=1)
            publish.assert_not_called()
        won, _, _ = reconstruct("private",[item])
        expected_receipt = read_snapshot(won)[1].receipts[item["id"]]
        with patch.object(git_bridge,"pinned_snapshot",side_effect=[(HEAD,initial),("b"*40,won)]) as lookup,              patch.object(git_bridge,"_publish_git",side_effect=Invalid("fictional write attempt")) as publish:
            self.assertEqual(store._commit_security([item],expected=0),[expected_receipt])
            self.assertEqual(publish.call_count,1)
            self.assertEqual(lookup.call_count,2)

    @unittest.skipUnless(which("git"), "git is required")
    def test_native_unavailable_after_ordinary_simulated_publish_recheck_exception(self):
        from unittest.mock import patch
        from memorystrata import git_bridge
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding, CaptureOffer
        from memorystrata.journal import stable
        from memorystrata.workspace import Workspace
        cfg = self.config()
        cfg["local_security"]["bindings"][0]["host"] = "codex"
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",cfg,device_id="node-fixture")
        current = lambda: True
        generation, session, turn_id = "d"*32,"fictional-session","one"
        c = Client._from_native_binding(w,"unit",binding_id="fixture",host="codex",
                    generation=generation,current=current,native_session=session)
        self.addCleanup(c.close)
        pair = Binding("codex","unit","fixture",session,True,True)
        occurrence = "h-"+sha(stable(["native-capture","unit","fixture","codex",session,turn_id]))[:52]
        offer = CaptureOffer(occurrence,pair,int(generation,16),turn_id,"fictional original",object())
        store = w.broker.stores["private"]
        board = git_bridge.pinned_snapshot
        for error in (Invalid("fixture"), OSError("fixture"), ValueError("fixture")):
            attempted = [False]
            def publishing(*args,**kwargs):
                attempted[0] = True
                raise Invalid("fictional attempt")
            def reading(*args,**kwargs):
                if attempted[0]:
                    raise error
                return board(*args,**kwargs)
            with self.subTest(error=type(error).__name__),                  patch.object(git_bridge,"_publish_git",side_effect=publishing) as publication,                  patch.object(git_bridge,"pinned_snapshot",side_effect=reading):
                self.assertEqual(c._commit_native_capture(offer,current=current),{"status":"unavailable"})
                self.assertEqual(publication.call_count,1)
            self.assertEqual(store.read().version,0)
        with patch.object(git_bridge,"_publish_git") as publication:
            self.assertEqual(c._commit_native_capture(offer,current=lambda:False),{"status":"denied"})
            publication.assert_not_called()
        self.assertEqual(store.read().version,0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_non_native_console_cannot_supply_governance_selection(self):
        from memorystrata.console import Console
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        # A test callable is not a human submission. The native check must
        # reject before any ask, receipt write or governance action.
        def trap(*args, **kwargs):
            self.fail("untrusted callback must not reach native input")
        c = Console(w, "unit", ask=trap, say=trap)
        with self.assertRaises(Invalid):
            c._confirm_security_proposal({}, {}, expected_context={})
        with self.assertRaises(Invalid):
            c._govern_security_observation()
        self.assertEqual(w.broker.stores["private"].read().version, 0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_controlled_backup_route_absent_before_any_destination_or_prompt(self):
        from unittest.mock import patch
        from memorystrata.console import Console
        from memorystrata.recovery import Kit
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        kit = Kit(root/"fictional-not-created")
        destination = root/"fictional-not-written"
        with patch.object(kit, "_read", side_effect=AssertionError("no kit access")) as read:
            with self.assertRaisesRegex(Invalid, "controlled backup destination route not bound"):
                kit.backup(w, destination)
            read.assert_not_called()
        messages = []
        def forbidden(*args, **kwargs):
            self.fail("controlled copy must stop before asking for paths or creating kit")
        Console(w,"unit",ask=forbidden,say=messages.append).backup()
        self.assertIn("尚未登记核验", messages[0])
        self.assertFalse(destination.exists())
        self.assertFalse(kit.path.exists())
        self.assertFalse((w.root/"kit-binding").exists())
        self.assertEqual(w.broker.stores["private"].read().version, 0)

    @unittest.skipUnless(which("git"), "git is required")
    def test_display_revision_retains_current_binding_and_never_revives_rotated_generation(self):
        from memorystrata.workspace import Workspace
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture", self.config(), device_id="node-fixture")
        old = w._issue_local_bound("local", "unit")
        old_binding = old._security_binding
        def rename(workspace, value):
            cfg = deepcopy(workspace.config)
            cfg["local_security"]["tiers"][2]["display"] = value
            return workspace.change(cfg=cfg)
        renamed = rename(w,"私域显示一")
        self.assertNotEqual(renamed.policy,w.policy)
        self.assertEqual(renamed.security_epoch,w.security_epoch)
        self.assertTrue(w.scope_active("unit"))
        self.assertEqual(w.broker._security_local_scope(old,"unit"),old_binding)
        self.assertEqual(renamed._issue_local_bound("local","unit")._security_binding.binding_epoch,
                         old_binding.binding_epoch)
        # New controlled in-process, fictional context lifecycle; no old
        # handoff, host or operating-system permission operation is invoked.
        self.assertTrue(renamed.rotate_context("unit"))
        self.assertFalse(w.scope_active("unit"))
        self.assertFalse(renamed.scope_active("unit"))
        self.assertFalse(renamed.rotate_context("unit"))
        rotated = Workspace(w.root)
        live = rotated._issue_local_bound("local","unit")
        self.assertNotEqual(live._security_binding.binding_epoch,old_binding.binding_epoch)
        again = rename(rotated,"私域显示二")
        self.assertEqual(again.context_epochs,rotated.context_epochs)
        self.assertEqual(again.security_epoch,w.security_epoch)
        self.assertTrue(rotated.scope_active("unit"))
        self.assertEqual(rotated.broker._security_local_scope(live,"unit"),live._security_binding)
        self.assertEqual(again._issue_local_bound("local","unit")._security_binding.binding_epoch,
                         live._security_binding.binding_epoch)
        self.assertFalse(w.scope_active("unit"))
        self.assertFalse(renamed.scope_active("unit"))
        self.assertFalse(w.rotate_context("unit"))
        self.assertEqual(Workspace(w.root).context_epochs,again.context_epochs)
        paused = again.change(paused=True)
        self.assertNotEqual(paused.security_epoch,again.security_epoch)
        self.assertFalse(rotated.scope_active("unit"))
        self.assertFalse(again.scope_active("unit"))
        resumed = paused.change(paused=False)
        self.assertNotEqual(resumed.security_epoch,again.security_epoch)
        self.assertFalse(rotated.scope_active("unit"))
        self.assertFalse(again.scope_active("unit"))
        self.assertTrue(resumed.scope_active("unit"))

    def test_proposal_display_is_only_exact_human_fields_not_authority_context(self):
        from memorystrata.console import _security_proposal_display, show
        scope = action()
        proposal = {"title":"Fictional reason", "target":scope["target"],"head":scope["head"],
                    "options":[scope["effect"],"second option"],
                    "authority_context":{"governance_frontier":"foreign-fictional-reference"}}
        view = _security_proposal_display(proposal,scope)
        self.assertEqual(view,{"title":proposal["title"],"target":proposal["target"],
                              "head":proposal["head"],"action_scope":scope})
        self.assertNotIn("foreign-fictional-reference",show(view))
        self.assertNotIn("governance_frontier",show(view))
        self.assertEqual(proposal["options"],[scope["effect"],"second option"])
        # Never attempt a native confirmation or create an owner receipt.

    def test_fixed_native_console_material_is_not_current_decision_control(self):
        from memorystrata.book import Book
        from memorystrata.journal import stable
        from memorystrata.security import _fixed_console_observation_material_allowed
        from memorystrata.workspace import _local_route
        console = _local_route("",console=True)
        policy = TierPolicy(self.config()["local_security"]["tiers"])
        def source_book(*, lock=None, other_scope=False, wrong_op=False):
            b = Book()
            origin = event("material","security-observe",{"payload":"fictional original"},
                           admission=admission(1,"material",lock=lock))
            if other_scope:
                origin["scope"] = "other"
            b.accept(origin)
            child = event("target","security-observe",{"payload":"fictional observation"},
                          admission=admission(2,"target",C=["material"],K_c=["material"],K_i=["material"]))
            if wrong_op:
                child.update(op="capture",data={"origin":"fixture","edition":"default",
                                              "text":"fictional capture","targets":[]})
            b.accept(child)
            return b
        def candidate(b, **kw):
            return action(route_value=console,head=sha(stable(b.events["target"])),target="target",
                          kind="invalidate",effect="fictional reason",**kw)
        def material_ok(b, proposal=None, protection=PRIVATE):
            return _fixed_console_observation_material_allowed(policy,b,"unit",proposal or candidate(b),
                                                               protection_by_partition={"private":protection})
        b = source_book()
        original = deepcopy(b.events)
        self.assertTrue(material_ok(b))
        view = b.security_history.view(accepted=b.version,governance=b.version)
        for closure in ({"C":["target"],"K_c":[],"K_i":[]},
                        {"C":[],"K_c":[],"K_i":["material"]}):
            self.assertFalse(route_allowed(policy,console,own_tier="private",payload="fictional reason",
                             sources=view,source_closure=closure,live=True,evidence_ok=True,authority_ok=True,
                             sink="sink-4",protection_by_partition={"private":PRIVATE},assigning=False))
        for bad in (source_book(lock=[_local_route("fixture").record()]),source_book(other_scope=True),
                    source_book(wrong_op=True)):
            self.assertFalse(material_ok(bad))
        self.assertFalse(material_ok(b,protection=PUBLIC))
        self.assertFalse(material_ok(b,{**candidate(b),"head":"e"*64}))
        self.assertFalse(material_ok(b,{**candidate(b),"route":_local_route("fixture").record()}))
        later = deepcopy(b)
        for row in governance_events("latest","material","tombstone","fictional reason",None,
                                     target_event=original["material"]):
            later.accept(row)
        self.assertFalse(material_ok(later))
        self.assertEqual({uid:later.events[uid] for uid in original},original)
        self.assertEqual(b.events,original)

    @unittest.skipUnless(which("git"), "git is required")
    def test_legitimate_pending_and_required_absence_record_only_actual_sources(self):
        from unittest.mock import patch
        from memorystrata.book import Book
        from memorystrata.client import Client
        from memorystrata.workspace import Workspace
        cfg = self.config()
        cfg["local_security"]["bindings"][0]["host"] = "codex"
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",cfg,device_id="node-fixture")
        def client(session):
            c = Client._from_native_binding(w,"unit",binding_id="fixture",host="codex",
                      generation="d"*32,current=lambda:True,native_session=session)
            self.addCleanup(c.close)
            return c
        book = Book()
        raw_text = "fictional interval stopped"
        for uid, target, tier in (("stopped-source","stopped","private"),
                                  ("pending-source","waiting","private"),
                                  ("unrelated-source","aaa-other","private"),
                                  ("hidden-source","hidden","mentionable")):
            meta = admission(book.version+1,uid)
            meta["tier_id"] = tier
            book.accept(event(uid,"capture",{"origin":"fixture","edition":"default",
                        "text":raw_text,"targets":[target]},admission=meta))
        book.accept(event("assessed","assess",{"receipt":"stopped-source","outcome":"ok","claims":[{
            "id":"stopped-claim","anchor":"stopped","when":"2031-05-01","fragment":raw_text,
            "grade":"reported","kind":"stop"}]}))
        book.accept(event("reviewed","review",{"anchor":"stopped","when":"2031-05-01",
                    "reviewed":["stopped-claim"],"choose":"stopped-claim","actor":"fixture",
                    "reason":"fictional historical replay, not new authorization"}))
        self.assertEqual(book.query("unit","stopped","2031-05-02")["status"],"absent")
        for idx,(request,expected,roots) in enumerate((
                ({"action":"read","anchor":"waiting"},"pending",{"pending-source"}),
                ({"action":"recall","required":["waiting"]},"pending",{"pending-source"}),
                ({"action":"recall","required":["stopped"]},"absent",{"stopped-source"}),
                ({"action":"reflect","anchors":["waiting"]},"pending",{"pending-source"}),
                ({"action":"reflect","anchors":["stopped"]},"absent",{"stopped-source"}),
                ({"action":"read","anchor":"hidden"},"denied",set()),
                ({"action":"read","anchor":"missing"},"absent",set()))):
            c = client("fixture-"+str(idx))
            with self.subTest(action=request), patch.object(c.gate,"_snapshot",return_value=({"private":book},{})):
                actual = c.call({**request,"day":"2031-05-02"})
                self.assertEqual(actual["status"],expected)
                self.assertNotIn("value",actual)
                self.assertFalse(c.session.pins)
                self.assertEqual(c.session._security_seen,roots)
        c = client("stale-fixture")
        with patch.object(c.gate,"_snapshot",return_value=({"private":book},{})), \
             patch.object(c.gate,"_current",return_value=False):
            actual = c.call({"action":"read","anchor":"waiting","day":"2031-05-02"})
            self.assertEqual(actual["status"],"pending")
            self.assertFalse(c.session._security_seen)
        self.assertEqual(w.broker.stores["private"].read().version,0)
        # Real fictional native intake (ordinary, non-authorizing) now
        # observes the pending influence through the same user entry point.
        from memorystrata.harness_plugins import Binding,CaptureOffer
        from memorystrata.journal import stable
        def intake(c, native_session):
            pair = Binding("codex","unit","fixture",native_session,True,True)
            oid = "h-"+sha(stable(["native-capture","unit","fixture","codex",native_session,"one"]))[:52]
            return c._commit_native_capture(CaptureOffer(oid,pair,int("d"*32,16),"one",
                        "fictional pending original",object()),current=lambda:True)
        first = intake(client("source-window"),"source-window")
        c = client("reader-window")
        self.assertEqual(c.call({"action":"read","anchor":"waiting","day":"2031-05-02"}),
                         {"status":"pending"})
        self.assertEqual(c.session._security_seen,{first["receipt"]})
        second = intake(c,"reader-window")
        replay = w.broker.stores["private"].read()
        self.assertEqual(replay.version,2)
        meta = replay.events[second["receipt"]]["admission"]
        self.assertEqual((meta["C"],meta["K_c"],meta["K_i"]),([first["receipt"]],)*3)

    @unittest.skipUnless(which("git"), "git is required")
    def test_native_exact_confirmed_retry_after_unavailable_adds_seen_without_second_write(self):
        from dataclasses import replace
        from unittest.mock import patch
        from memorystrata.client import Client
        from memorystrata.harness_plugins import Binding,CaptureOffer
        from memorystrata.journal import stable,_CommitOutcomeUnknown
        from memorystrata.workspace import Workspace
        cfg = self.config()
        cfg["local_security"]["bindings"][0]["host"] = "codex"
        root = Path(self.enterContext(TemporaryDirectory()))
        w = Workspace.create(root/"fixture",cfg,device_id="node-fixture")
        current = lambda:True
        generation,session = "d"*32,"fictional-session"
        c = Client._from_native_binding(w,"unit",binding_id="fixture",host="codex",
                  generation=generation,current=current,native_session=session)
        self.addCleanup(c.close)
        pair = Binding("codex","unit","fixture",session,True,True)
        def occurrence(turn_id):
            return "h-"+sha(stable(["native-capture","unit","fixture","codex",session,turn_id]))[:52]
        offer = CaptureOffer(occurrence("one"),pair,int(generation,16),"one","fictional raw",object())
        store = w.broker.stores["private"]
        original = store._commit_security
        def committed_but_reply_unknown(*args,**kw):
            original(*args,**kw)
            raise _CommitOutcomeUnknown("fictional response unavailable before seen")
        # Only a return outcome of an ordinary synthetic native capture;
        # no process, actual permission, host or governance failure involved.
        with patch.object(store,"_commit_security",side_effect=committed_but_reply_unknown) as commit:
            self.assertEqual(c._commit_native_capture(offer,current=current,context="context-one"),
                             {"status":"unavailable"})
            self.assertEqual(commit.call_count,1)
        b = store.read()
        self.assertEqual(b.version,1)
        uid = next(iter(b.raw))
        first = deepcopy(b.events[uid])
        self.assertFalse(c.session._security_seen)
        with patch.object(store,"_commit_security",side_effect=AssertionError("second write")) as write:
            self.assertEqual(c._commit_native_capture(offer,current=current,context="context-other"),
                             {"status":"denied"})
            self.assertFalse(c.session._security_seen)
            self.assertEqual(c._commit_native_capture(offer,current=current,context="context-one"),
                             {"status":"already_recorded","receipt":uid})
            write.assert_not_called()
        self.assertEqual(c.session._security_seen,{uid})
        second = c._commit_native_capture(replace(offer,capture_id=occurrence("two"),turn="two"),
                                           current=current,context="context-one")
        self.assertEqual(second["status"],"received")
        b = store.read()
        self.assertEqual(b.version,2)
        self.assertEqual(b.events[uid],first)
        meta = b.events[second["receipt"]]["admission"]
        self.assertEqual((meta["C"],meta["K_c"],meta["K_i"]),([uid],)*3)
        self.assertEqual(b.security_history.turns,{})
