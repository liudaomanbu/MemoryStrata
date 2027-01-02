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
