"""Host-side read-only mount contract; isolated, fictional ledger only."""
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memorystrata.client import Client
from memorystrata.context import mount_start, mount_refresh, mount_read, mount_check
from memorystrata.journal import stable
from memorystrata.workspace import Workspace, default_config
from test_access import DAY, record
from test_journal import receipt
from test_workspace import task, handoff


def under(scope, entries):
    return [{**e, "scope": scope} for e in entries]


@unittest.skipUnless(which("git"), "requires Git")
class MultiScope(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        cfg = default_config("unit")
        cfg["levels"].append("sensitive")
        cfg["admitted"] = True
        cfg["scopes"].update(reference="private", extra="private", archive="sensitive")
        cfg["profiles"]["local"]["scopes"] = ["unit", "reference", "archive"]
        cfg["profiles"]["upper"] = {**cfg["profiles"]["local"], "clearance": "sensitive",
                                    "model_limit": "sensitive", "environment_limit": "sensitive",
                                    "automatic": "sensitive"}
        self.w = Workspace.create(base/"vault", cfg)
        self.c = Client(self.w, "unit")
        self.addCleanup(self.c.close)
        self.w.owner("private", record("a", "blue", DAY)
                     + under("reference", record("b", "amber", DAY)), expected=0)

    def start(self, *scopes, **kw):
        return mount_start(self.c, scopes or ("unit", "reference"), DAY, **kw)

    def test_same_anchor_distinct_sources_and_same_session_proof(self):
        start = self.start()
        self.assertEqual(start["status"], "selected")
        token = start["snapshot"]
        self.assertEqual([(r["scope"], r["anchor"]) for r in start["items"]],
                         [("unit", "channel"), ("reference", "channel")])
        self.assertNotIn(b"amber", stable(start))
        self.assertEqual(start["bytes"], len(stable(start)))
        for scope, value in (("unit", "blue"), ("reference", "amber")):
            hit = mount_read(self.c, token, scope, "channel", DAY)
            self.assertEqual((hit["scope"], hit["value"]), (scope, value))
            self.assertEqual(mount_check(self.c, token, hit["pin"], DAY), {"status": "ready"})
            self.assertEqual(self.c.call({"action": "check", "pin": hit["pin"], "day": DAY}), {"status": "denied"})
        other = Client(self.w, "unit")
        self.addCleanup(other.close)
        self.assertEqual(mount_refresh(other, token, DAY), {"status": "denied"})
        self.assertEqual(mount_check(self.c, self.start()["snapshot"], hit["pin"], DAY), {"status": "denied"})
        self.assertEqual(self.c.session.taint, "private")

    def test_protected_start_rechecks_the_same_snapshot_before_issuing_a_handle(self):
        gate, session = self.c.gate, self.c.session
        snapshot, revalidate = gate._snapshot, gate._revalidate_request
        observed = {}

        def capture(*, proof):
            self.assertIsInstance(proof, dict)
            books, heads = snapshot(proof=proof)
            observed.update(heads=heads, proof=proof)
            return books, heads

        def verify(heads, proof):
            self.assertIs(heads, observed["heads"])
            self.assertIs(proof, observed["proof"])
            self.assertEqual(set(proof), set(gate.stores))
            self.assertFalse(session.mounts)
            observed["verified"] = revalidate(heads, proof)
            return observed["verified"]

        with patch.object(gate, "_snapshot", side_effect=capture), \
                patch.object(gate, "_revalidate_request", side_effect=verify) as check:
            result = self.start()
        check.assert_called_once()
        self.assertTrue(observed["verified"])
        self.assertEqual(result["status"], "selected")
        self.assertIn(result["snapshot"], session.mounts)
        self.assertEqual(result["bytes"], len(stable(result)))

    def test_incomplete_protected_recheck_withholds_all_scoped_results(self):
        fresh = Client(self.w, "unit")
        self.addCleanup(fresh.close)
        self.start()  # one warmed session and one with no issued navigation
        for client in (fresh, self.c):
            gate, session = client.gate, client.session
            before, taint = dict(session.mounts), session.taint
            for behavior in ({"return_value": False}, {"side_effect": OSError()}, {"new": None}):
                for budget in (4096, 1):
                    with self.subTest(warm=bool(before), behavior=behavior, budget=budget), \
                            patch.object(gate, "_revalidate_request", **behavior), \
                            patch("memorystrata.context.token_hex") as issue:
                        result = mount_start(client, ("unit", "reference"), DAY, budget=budget)
                        self.assertEqual(result, {"status": "pending"})
                        issue.assert_not_called()
                        self.assertEqual(session.mounts, before)
                        self.assertEqual(session.taint, taint)

    def test_secondary_withdrawal_during_final_read_withholds_even_a_budget_notice(self):
        gate = self.c.gate
        for budget in (4096, 1):
            client = Client(self.w, "unit")
            self.addCleanup(client.close)
            session = client.session
            archive = gate._archive
            reads = []

            def withdraw(level):
                result = archive(level)
                reads.append(level)
                if len(reads) == 2 * len(gate.stores):
                    gate.authorize(session, "reference", "private", allow=False)
                return result

            with self.subTest(budget=budget), patch.object(gate, "_archive", side_effect=withdraw), \
                    patch("memorystrata.context.token_hex") as issue:
                reply = mount_start(client, ("unit", "reference"), DAY, budget=budget)
                self.assertIn(("reference", "private"), session.refused)
                self.assertEqual(reply, {"status": "denied"})
                self.assertFalse(session.mounts)
                self.assertEqual(session.taint, "public")
                issue.assert_not_called()

    def test_recovery_floor_change_during_recheck_blocks_mount(self):
        gate = self.c.gate
        verify = gate._revalidate_request

        def advance(*args):
            verified = verify(*args)
            gate.floors["private"] = 100
            return verified

        with patch.object(gate, "_revalidate_request", side_effect=advance):
            self.assertEqual(self.start(), {"status": "pending"})
        self.assertFalse(self.c.session.mounts)
        self.assertEqual(self.c.session.taint, "public")

    def test_private_only_start_keeps_the_existing_reference_check(self):
        with TemporaryDirectory() as root:
            w = Workspace.create(Path(root)/"vault", default_config("unit"))
            c = Client(w, "unit")
            try:
                with patch.object(c.gate, "_revalidate_request",
                                  side_effect=AssertionError("private-only workspace")), \
                        patch.object(c.gate, "_current", wraps=c.gate._current) as current:
                    self.assertEqual(mount_start(c, ("unit",), DAY)["status"], "selected")
                    self.assertTrue(current.called)
            finally:
                c.close()

    def test_primary_write_and_single_scope_contract_are_unchanged(self):
        original = self.c.call({"action": "start", "day": DAY})
        self.assertEqual(set(r["value"] for r in original["items"]), {"blue"})
        mounted = self.start()["snapshot"]
        self.assertEqual(mount_refresh(self.c, mounted, DAY), {"status": "ready"})
        self.assertEqual(self.c.call({"action": "refresh", "snapshot": original["snapshot"], "day": DAY}),
                         {"status": "ready"})
        self.assertEqual(self.c.call({"action": "read", "anchor": "channel", "day": DAY})["value"], "blue")
        with patch("memorystrata.access.utc", return_value="2032-01-06T00:00:00Z"):
            result = self.c.call({"action": "capture", "id": "fiction", "text": "Synthetic local note"})
        self.assertEqual(result["status"], "received")
        self.assertEqual(self.w.broker.stores["private"].read().events[result["receipt"]]["scope"], "unit")
        self.assertEqual(mount_refresh(self.c, mounted, DAY), {"status": "pending"})

    def test_failed_admission_is_uniform_and_does_not_read_a_partition(self):
        token = self.start("unit")["snapshot"]
        with patch.object(self.c.gate, "_snapshot", side_effect=AssertionError("no access")):
            for scope in ("unknown", "extra", "archive"):
                self.assertEqual(self.start("unit", scope), {"status": "denied"})
                self.assertEqual(mount_read(self.c, token, scope, "channel", DAY), {"status": "denied"})
            self.assertEqual(mount_read(self.c, token, "reference", "channel", DAY), {"status": "denied"})
        self.assertEqual(self.start("reference", "unit"), {"status": "denied"})
        self.assertEqual(self.start("unit", "unit"), {"status": "denied"})

    def test_taint_and_exact_level_dependency_no_old_value_or_label(self):
        self.w.owner("sensitive", under("reference", record("c", "fictional upper", DAY)), expected=0)
        view = self.start()
        self.assertEqual([r["scope"] for r in view["items"]], ["unit"])
        for field in ("channel", "unknown"):
            self.assertEqual(mount_read(self.c, view["snapshot"], "reference", field, DAY),
                             {"status": "denied"})
        # Only this independently admitted ordinary session can read this
        # synthetic upper-level fact through its existing, unmodified API.
        upper = Client(self.w, "reference", "upper")
        self.addCleanup(upper.close)
        lower_view = mount_start(upper, ("reference", "unit"), DAY)
        self.assertEqual(upper.call({"action": "read", "anchor": "channel", "day": DAY})["status"], "disputed")
        self.assertEqual(upper.session.taint, "sensitive")
        self.assertEqual(mount_refresh(upper, lower_view["snapshot"], DAY), {"status": "denied"})
        self.assertEqual(mount_start(upper, ("reference", "unit"), DAY), {"status": "denied"})
        self.assertEqual(upper.session.taint, "sensitive")

    def test_revoke_secondary_or_publish_invalidates_entire_mount_and_pins(self):
        a = self.start()["snapshot"]
        pin = mount_read(self.c, a, "unit", "channel", DAY)["pin"]
        self.w.broker.authorize(self.c.session, "reference", "private", allow=False)
        self.assertEqual(mount_check(self.c, a, pin, DAY), {"status": "denied"})
        self.assertEqual(self.start(), {"status": "denied"})
        self.w.broker.authorize(self.c.session, "reference", "private", allow=True)
        b = self.start()["snapshot"]
        self.assertNotEqual(a, b)
        self.assertEqual(mount_refresh(self.c, a, DAY), {"status": "denied"})
        pin = mount_read(self.c, b, "reference", "channel", DAY)["pin"]
        self.w.owner("private", record("d", "south", DAY, anchor="direction"), expected=6)
        self.assertEqual(mount_refresh(self.c, b, DAY), {"status": "pending"})
        self.assertEqual(mount_check(self.c, b, pin, DAY), {"status": "pending"})
        c = self.start()["snapshot"]
        self.assertTrue(self.w.rotate_context("reference"))
        self.assertEqual(mount_read(self.c, c, "unit", "channel", DAY), {"status": "denied"})
        self.assertEqual(self.c.call({"action": "read", "anchor": "channel", "day": DAY})["value"], "blue")
        a = self.start("unit")["snapshot"]
        self.c.close()
        self.assertEqual(mount_refresh(self.c, a, DAY), {"status": "denied"})

    def test_budgets_warnings_priorities_and_selected_handoff_invalidation(self):
        changes = under("reference", receipt("c", "north", anchor="fork", when=DAY, checked=True)
                        + receipt("d", "south", anchor="fork", when=DAY, checked=True)
                        + [task("open-item", "active")])
        self.w.owner("private", changes, expected=6)
        self.assertEqual(self.start(lines=1), {"status": "budget_exceeded"})
        self.assertEqual(self.start(budget=1), {"status": "budget_exceeded"})
        warning = self.start(lines=2)
        self.assertEqual(warning["items"], [{"scope": "reference", "kind": "disputed", "anchor": "fork"}])
        self.assertTrue(warning["truncated"])
        self.assertEqual(mount_read(self.c, warning["snapshot"], "reference", "fork", DAY),
                         {"status": "disputed"})
        with_task = self.start(lines=3)
        self.assertEqual(with_task["items"][1]["kind"], "task")
        self.assertEqual(with_task["bytes"], len(stable(with_task)))
        self.assertEqual(self.start(lines=3, budget=with_task["bytes"])["items"], with_task["items"])
        self.w.handoff(self.w.issue(), "private", "reference", "task", content=handoff("next step"))
        self.assertEqual(mount_refresh(self.c, with_task["snapshot"], DAY), {"status": "pending"})
        self.assertEqual(mount_refresh(self.c, warning["snapshot"], DAY), {"status": "ready"})

    def test_unreviewed_candidate_is_not_a_fact_or_a_landmark(self):
        self.w.owner("private", under("reference", receipt("d", "not confirmed", anchor="proposal", when=DAY)),
                     expected=6)
        result = self.start()
        self.assertNotIn(b"proposal", stable(result))
        got = mount_read(self.c, result["snapshot"], "reference", "proposal", DAY)
        self.assertNotEqual(got["status"], "ready")
        self.assertNotIn("pin", got)
        self.assertNotIn("value", got)

    def test_unsettled_change_withholds_previous_value_and_does_not_mark_it_ready(self):
        later = "2032-01-06"
        proposed = under("reference", receipt("c", "new proposal", when=later))
        self.w.owner("private", proposed, expected=6)
        result = mount_start(self.c, ("unit", "reference"), later)
        self.assertIn({"scope": "reference", "kind": "pending"}, result["items"])
        self.assertNotIn(("reference", "channel"), {(r["scope"], r.get("anchor")) for r in result["items"]})
        self.assertEqual(mount_read(self.c, result["snapshot"], "reference", "channel", later),
                         {"status": "pending"})
        main = mount_read(self.c, result["snapshot"], "unit", "channel", later)
        self.assertEqual(main["value"], "blue")
        self.assertEqual(mount_check(self.c, result["snapshot"], main["pin"], later), {"status": "ready"})
