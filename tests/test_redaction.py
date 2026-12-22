"""Only new, in-memory, deliberately fictional data and a fake owner boundary."""
from copy import deepcopy
from dataclasses import asdict, replace
import json
import unittest

from memorystrata.redact import (HumanDecision, Record, Rule, Snapshot, apply_before_restore,
                                  emergency_redact, verify_manifest)
from memorystrata.wire import Invalid


A = "SYNTHETIC-DEMO-TOKEN-0001"
B = "SYNTHETIC-DEMO-VALUE-0002"
C = "SYNTHETIC-HISTORY-ONLY-0003"
MARK = "<REDACTED_API_KEY>"
VALUE_MARK = "<REDACTED_ID_NUMBER>"
PAST_MARK = "<REDACTED_CUSTOM_SECRET>"
KEY = b"FIXTURE-ONLY-NOT-A-REAL-KEY".ljust(32, b"!")
RULES = (Rule("API_KEY", A), Rule("ID_NUMBER", B), Rule("CUSTOM_SECRET", C))
DECISION = HumanDecision("fixture-owner", "fixture-approval", "misfiled-credential",
                         "2020-04-02T15:00:00Z", "human")


def projection(source):
    # Replay a legal derived view from the supplied authoritative fixture.
    body = source.content.split("。")[0]
    return {"summary": body, "metadata": {"fictional": True, "trace": [source.id, 1, None]}}


def bundle():
    raw = Record("fixture-original", "original", (), f"前置:{A}，语义保留。第二部分:{B}。")
    return Snapshot("fixture-scope", "fixture-current", (
        raw,
        Record("fixture-proj", "projection", (raw.id,), projection(raw)),
        Record("fixture-view", "snapshot", ("fixture-proj",), f"{A} / {A}"),
        Record("fixture-work", "workspace", ("fixture-view",), ["保留", A, B]),
        Record("fixture-cache", "index", ("fixture-proj",), B),
        Record("fixture-temp", "temporary", (), {"text": A}),
        Record("fixture-unrelated", "original", (), "完全不相干的合法语境"),
    ))


class FixtureController:
    """Fake protected pin store. A decision string alone cannot authorize it."""

    def __init__(self, request=None):
        self.pending = request
        self.checked = 0

    def verify(self, *args):
        self.checked += 1
        if self.pending is None or self.pending != args:
            return False
        self.pending = None
        return True


class EmergencyRedaction(unittest.TestCase):
    def setUp(self):
        self.src = bundle()
        self.before = deepcopy(self.src)
        self.trusted = self.controller()

    def controller(self, *, data=None, rules=RULES, decision=DECISION):
        data = self.src if data is None else data
        approved = tuple(sorted(rules, key=lambda r: (r.role, r.literal)))
        return FixtureController((decision, data.scope, data.revision, approved))

    def redact(self, *, decision=DECISION, rules=RULES, controller=None, data=None, key=KEY):
        controller = self.trusted if controller is None else controller
        data = self.src if data is None else data
        return emergency_redact(data, rules, decision,
                                confirm_owner=controller.verify, control_key=key)

    def assertNoLiteral(self, *outputs):
        for result in outputs:
            public = json.dumps(result, ensure_ascii=False, sort_keys=True)
            for token in (A, B, C):
                self.assertFalse(token in public, "original fixture text remained")

    def test_refusal_does_not_consume_a_malformed_or_unauthorized_request(self):
        for decision in (None, replace(DECISION, origin="model"), replace(DECISION, reason=""),
                         replace(DECISION, operator=""), replace(DECISION, when="2020-02-30T15:00:00Z"),
                         replace(DECISION, operator="/fixture/local/path")):
            with self.subTest(decision=decision), self.assertRaisesRegex(Invalid, "^emergency redaction refused$"):
                self.redact(decision=decision)
        with self.assertRaises(Invalid):
            self.redact(rules=(Rule("NOT_AN_APPROVED_ROLE", A),))
        self.assertEqual(self.trusted.checked, 0)
        for wrong in (replace(DECISION, operator="fixture-other"), replace(DECISION, approval="fixture-other")):
            with self.assertRaises(Invalid):
                self.redact(decision=wrong)
        with self.assertRaises(Invalid):
            self.redact(data=replace(self.src, revision="fixture-other"))
        with self.assertRaises(Invalid):
            self.redact(rules=(Rule("API_KEY", B),))
        with self.assertRaises(Invalid):
            emergency_redact(self.src, RULES, DECISION, confirm_owner=lambda *_: 1, control_key=KEY)
        self.assertEqual(self.src, self.before)
        self.redact()  # Successful consent is explicitly consumed.
        with self.assertRaises(Invalid):
            self.redact()
        self.assertEqual(self.src, self.before)

    def test_owner_verifier_exception_never_echoes_private_input(self):
        def broken(*inputs):
            raise ValueError(A)
        try:
            emergency_redact(self.src, RULES, DECISION, confirm_owner=broken, control_key=KEY)
        except Invalid as err:
            self.assertEqual(str(err), "emergency redaction refused")
            self.assertIsNone(err.__context__)
        else:
            self.fail("must refuse")

    def test_replaces_only_literal_spans_preserving_evidence_and_replay(self):
        clean, manifest, checkpoint = self.redact(rules=tuple(reversed(RULES)))
        self.assertEqual(self.src, self.before)
        self.assertEqual(clean.records[0].content, f"前置:{MARK}，语义保留。第二部分:{VALUE_MARK}。")
        self.assertEqual(clean.records[1].content, projection(clean.records[0]))
        self.assertEqual(clean.records[2].content, f"{MARK} / {MARK}")
        self.assertEqual(clean.records[3].content, ["保留", MARK, VALUE_MARK])
        self.assertEqual(clean.records[-1], self.src.records[-1])
        self.assertEqual([(r.id, r.kind, r.evidence) for r in clean.records],
                         [(r.id, r.kind, r.evidence) for r in self.src.records])
        self.assertEqual((clean.scope, clean.revision), (self.src.scope, self.src.revision))
        self.assertEqual(sum(c["replacements"] for c in manifest["counts"]), 9)
        self.assertIn("CUSTOM_SECRET", manifest["roles"])  # approved for older snapshots
        self.assertEqual(verify_manifest(manifest, expected_digest=checkpoint.digest), self.src.scope)
        self.assertNotIn("rules_mac", manifest)
        self.assertNotIn(checkpoint.rules_mac, json.dumps(manifest))
        self.assertNoLiteral(asdict(clean), manifest, asdict(checkpoint))
        again = self.redact(controller=self.controller())
        self.assertEqual((clean, manifest, checkpoint), again)

    def test_missing_evidence_cycles_or_unsupported_exact_matches_fail_closed(self):
        cases = (
            (Record("fixture-proj", "projection", ("fixture-lost",), A),),
            (Record("fixture-one", "original", ("fixture-two",), A),
             Record("fixture-two", "projection", ("fixture-one",), B)),
            (Record("fixture-one", "original", (), {A: "合法业务值"}),),
            (Record("fixture-one", "original", (), A.encode()),),
            (Record("fixture-one", "original", (), "没有目标"),),
        )
        for records in cases:
            data = replace(self.src, records=records)
            original = deepcopy(data)
            with self.subTest(records=records), self.assertRaisesRegex(Invalid, "^emergency redaction refused$"):
                self.redact(data=data, controller=self.controller(data=data))
            self.assertEqual(data, original)

    def test_overlapping_matches_or_sensitive_metadata_refuse_whole_operation(self):
        rules = (Rule("API_KEY", A), Rule("CUSTOM_SECRET", A[3:]))
        with self.assertRaisesRegex(Invalid, "^emergency redaction refused$"):
            self.redact(rules=rules, controller=self.controller(rules=rules))
        other = replace(self.src, records=(Record("fixture-entry", "original", (), "fixture-owner"),))
        rule = (Rule("CUSTOM_SECRET", "fixture-owner"),)
        with self.assertRaisesRegex(Invalid, "^emergency redaction refused$"):
            self.redact(data=other, rules=rule, controller=self.controller(data=other, rules=rule))

    def test_pre_restore_removes_historical_copy_and_is_idempotent(self):
        clean, manifest, trusted = self.redact()
        historical = replace(self.src, revision="fixture-old", records=(
            *self.src.records, Record("fixture-history", "original", (), f"旧版扩展可保留:{C}"),
        ))
        original = deepcopy(historical)
        restored = apply_before_restore(historical, manifest, RULES, checkpoint=trusted, control_key=KEY)
        self.assertEqual(historical, original)
        self.assertEqual(restored.revision, "fixture-old")
        self.assertEqual(restored.records[:-1], clean.records)
        self.assertEqual(restored.records[-1].content, f"旧版扩展可保留:{PAST_MARK}")
        self.assertEqual(restored, apply_before_restore(restored, manifest, RULES,
                                                        checkpoint=trusted, control_key=KEY))
        self.assertEqual(restored.records[1].content, projection(restored.records[0]))
        self.assertNoLiteral(asdict(restored), manifest)

    def test_pre_restore_denies_tamper_wrong_scope_rollback_or_wrong_private_rules(self):
        _, manifest, current = self.redact()
        altered = deepcopy(manifest)
        altered["counts"][0]["replacements"] += 1
        _, past_manifest, past_control = self.redact(controller=self.controller(
            decision=replace(DECISION, approval="fixture-old-approval")),
            decision=replace(DECISION, approval="fixture-old-approval"))
        expected = [
            (self.src, altered, RULES, current, KEY),
            (self.src, past_manifest, RULES, current, KEY),
            (self.src, manifest, RULES, past_control, KEY),
            (self.src, manifest, RULES, None, KEY),
            (self.src, None, RULES, current, KEY),
            (self.src, manifest, RULES[:-1], current, KEY),
            (self.src, manifest, (Rule("API_KEY", C), *RULES[1:]), current, KEY),
            (self.src, manifest, RULES, current, b"!" * 32),
            (replace(self.src, scope="fixture-other"), manifest, RULES, current, KEY),
        ]
        for i, (data, audit, rules, pinned, key) in enumerate(expected):
            with self.subTest(case=i), self.assertRaisesRegex(Invalid, "^emergency redaction refused$"):
                apply_before_restore(data, audit, rules, checkpoint=pinned, control_key=key)
        self.assertEqual(self.src, self.before)


if __name__ == "__main__":
    unittest.main()
