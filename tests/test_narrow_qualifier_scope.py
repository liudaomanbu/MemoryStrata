"""Synthetic checks for explicitly bound conditions under single/absent field selection."""
from itertools import product
import unittest

from memorystrata import worker
from memorystrata.client import Client
from memorystrata.console import Console
from memorystrata.intake import intake
from memorystrata.tasks import status
from memorystrata.wire import Invalid
from memorystrata.workspace import Workspace

import test_partial_review


ANCHOR = "room.access"
OTHER = "room.rollout"
APPROVED = "Field room.access is approved: the clerk may copy the register locally."
ENGLISH = "Condition for field \x60room.access\x60: only if a steward has checked the seal."
CHINESE = "\u5b57\u6bb5\u3000\x60room.access\x60\u3000\u7684\u4f8b\u5916\uff1a\u4ec5\u5728\u5ba1\u6838\u5458\u6838\u5bf9\u65f6\u9002\u7528\u3002"
OTHER_RULE = "Condition for field room.rollout: keep preview copies separate."
GENERIC_RULE = "Condition for this same rule: return the register before noon."
LATER_EXCEPTION = "Exception for field room.access: never copy during an audit."
INTERLEAVED = "\n\n".join((APPROVED, OTHER_RULE, GENERIC_RULE, LATER_EXCEPTION))
GENERIC_PREFIX = "\n\n".join((APPROVED, GENERIC_RULE, LATER_EXCEPTION))
LONGER_FIELD = "The steward may use room.accessV2 to copy the register."
UNNAMED_RULE = "Approved rule: the clerk may copy the register locally."
WEAK_MULTI = "Condition for this rule: return the register before noon."
WEAK_MULTI_SOURCE = "\n\n".join((UNNAMED_RULE, WEAK_MULTI, LATER_EXCEPTION))


def assess(text, targets, *positions):
    data = {"outcome": "ok", "claims": [
        {"anchor": ANCHOR, "when": "unknown", "passage": i} for i in positions]}
    accepted = []
    result = worker._standing_assessment(data, worker._passages(text), targets,
                                         original=text, accepted_rows=accepted)
    return result, accepted


class NarrowQualifierReview(unittest.TestCase):
    def test_exact_bound_condition_preserved_in_english_and_chinese_scopes(self):
        for condition in (ENGLISH, CHINESE):
            source = APPROVED + "\r\n\r\n" + condition
            for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
                with self.subTest(source=source, targets=targets):
                    got, kept = assess(source, targets, 0)
                    self.assertEqual(kept, [0])
                    self.assertEqual(got["claims"], [{"anchor": ANCHOR, "when": "unknown",
                        "fragment": source, "value": source, "grade": "reported"}])

    def test_documented_markdown_qualifiers_survive_verbatim_or_stay_pending(self):
        decorated = (
            "- " + ENGLISH,
            "2. " + CHINESE,
            "**" + ENGLISH.replace(":", "**:", 1),
            "- **" + CHINESE.replace("\uff1a", "\uff1a**", 1),
        )
        for qualifier in decorated:
            for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
                with self.subTest(qualifier=qualifier, targets=targets):
                    source = APPROVED + "\r\n\r\n" + qualifier
                    got, kept = assess(source, targets, 0)
                    self.assertEqual(kept, [0])
                    self.assertEqual(got["claims"][0]["fragment"], source)
                    self.assertEqual(got["claims"][0]["value"], source)
                    self.assertEqual(assess(source, targets, 1),
                                     ({"outcome": "degraded", "claims": []}, []))
        weak = "- **" + GENERIC_RULE.replace(":", ":**", 1)
        later = "+ " + LATER_EXCEPTION
        other = "1. " + OTHER_RULE
        for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
            source = "\r\n\r\n".join((APPROVED, other, weak, later))
            self.assertEqual(assess(source, targets, 0),
                             ({"outcome": "degraded", "claims": []}, []))

    def test_soft_wrapped_and_full_width_bold_header_retains_original_bytes(self):
        qualifier = ("- **\u5b57\u6bb5\r\n  \x60room.access\x60 \u7684"
                     "\u4f8b\u5916**\u3000\uff1a\u4ec5\u5ba1\u6838\u540e\u9002\u7528\u3002")
        source = APPROVED + "\r\n\r\n" + qualifier
        for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
            got, kept = assess(source, targets, 0)
            self.assertEqual(kept, [0])
            self.assertEqual(got["claims"][0]["fragment"], source)
            self.assertEqual(assess(source, targets, 1),
                             ({"outcome": "degraded", "claims": []}, []))
        # The ordinary first-reply passage numbering is unchanged; the
        # continuation inside the list is only additional safety evidence.
        adjacent = "1. " + OTHER_RULE + "\r\n" + qualifier
        self.assertEqual(worker._passages(APPROVED + "\r\n\r\n" + adjacent),
                         [APPROVED, adjacent])
        with_body = "1. " + OTHER_RULE + "\r\n   - Check every label first.\r\n" + qualifier
        self.assertEqual(assess(APPROVED + "\r\n\r\n" + with_body, [ANCHOR], 0),
                         ({"outcome": "degraded", "claims": []}, []))
        for sep in ("\r\n", "\r\n\r\n"):
            with_example = ("1. " + OTHER_RULE + "\r\n\x60\x60\x60md"
                            + sep + qualifier + sep + "\x60\x60\x60")
            got, _ = assess(APPROVED + "\r\n\r\n" + with_example, [ANCHOR], 0)
            self.assertEqual(got["claims"][0]["fragment"], APPROVED)


    def test_incomplete_prefence_qualification_keeps_selected_rule_pending(self):
        cases = (
            "- Condition for field room.access:\r\n\x60\x60\x60text\r\nIllustrative condition.\r\n\x60\x60\x60",
            "- " + ENGLISH + "\r\n\x60\x60\x60text\r\nUnclosed example.",
            "- " + ENGLISH + "\r\n\x60\x60\x60text\r\nExample.\r\n\x60\x60\x60\r\n" + LATER_EXCEPTION,
            "- " + ENGLISH + "\r\n\x60\x60\x60text\r\nExample.\r\n\x60\x60\x60\r\n\r\n" + LATER_EXCEPTION,
        )
        for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
            for following in cases:
                with self.subTest(following=following, targets=targets):
                    self.assertEqual(assess(APPROVED + "\r\n\r\n" + following, targets, 0),
                                     ({"outcome": "degraded", "claims": []}, []))

    def test_quoted_fences_are_held_but_prose_quotes_and_lists_remain_eligible(self):
        for quote, marker in (("> ", "\x60\x60\x60"), ("> > ", "~~~~")):
            example = "\r\n".join((quote+marker+"text", quote+"The effective date is contingent.",
                                     quote+marker))
            original = "\r\n\r\n".join((APPROVED, "- "+ENGLISH+"\r\n"+example))
            for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
                self.assertEqual(assess(original, targets, 0),
                                 ({"outcome": "degraded", "claims": []}, []))
            # An already separated foreign qualifier still does not get attached.
            foreign = "\r\n\r\n".join((APPROVED, "- "+OTHER_RULE+"\r\n"+example))
            self.assertEqual(assess(foreign, [ANCHOR], 0)[0]["claims"][0]["fragment"], APPROVED)
        for text in ("> A supporting note uses \x60\x60\x60 inside prose.",
                     "- A clerk records the reviewed sample.",
                     "> \x60\x60\x60 inline marker \x60\x60\x60 is not a fence opener."):
            original = "\r\n\r\n".join((APPROVED, "- "+ENGLISH+"\r\n"+text))
            self.assertEqual(assess(original, [ANCHOR], 0)[0]["claims"][0]["fragment"], original)

    def test_spanning_fences_do_not_renumber_passages_or_cross_independent_text(self):
        example = APPROVED + " It takes effect on 2031-07-09."
        for decorated in (("\x60\x60\x60text",example,"\x60\x60\x60"),
                          ("> ~~~~text","> "+example,"> ~~~~"),
                          ("1. \x60\x60\x60text","   "+example,"   \x60\x60\x60")):
            block = "\r\n\r\n".join(decorated)
            self.assertEqual(len(worker._passages(block)), 3)
            for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
                self.assertEqual(assess(block, targets, 1),
                                 ({"outcome": "degraded", "claims": []}, []))
                near = "\r\n\r\n".join((APPROVED, block, "- " + LATER_EXCEPTION))
                self.assertEqual(assess(near, targets, 0),
                                 ({"outcome": "degraded", "claims": []}, []))
                note = "An independent note on the archive."
                far = "\r\n\r\n".join((APPROVED, block, note, "- "+LATER_EXCEPTION))
                got, kept = assess(far, targets, 0)
                self.assertEqual(kept,[0])
                self.assertEqual(got["claims"][0]["fragment"], APPROVED)
                separate_field = "\r\n\r\n".join((APPROVED, block, "- " + OTHER_RULE))
                self.assertEqual(assess(separate_field, targets, 0)[0]["claims"][0]["fragment"],
                                 APPROVED)

    def test_long_ordinary_quote_prefix_is_not_a_fence(self):
        text = ("> " * 400) + "Independent text."
        self.assertEqual(worker._passages(text), [text])
        self.assertEqual(worker._fenced_span_states([text], text), {})

    def test_container_indentation_and_closed_foreign_example_boundaries(self):
        for prefix, opening, body, real_close in (
                ("","\x60\x60\x60text","    ","   \x60\x60\x60"),
                ("> ","> \x60\x60\x60text",">     ",">    \x60\x60\x60"),
                ("","1. \x60\x60\x60text","       ","      \x60\x60\x60")):
            # A marker four spaces deeper than the container is code text.
            fenced = (opening+"\r\n"+body+"\x60\x60\x60\r\n\r\n"+prefix+APPROVED
                      +"\r\n\r\n"+prefix+"An example note.\r\n\r\n"+real_close)
            self.assertEqual(assess(fenced, [ANCHOR], 1),
                             ({"outcome": "degraded", "claims": []}, []))
            # Closing at the maximum legal indent still leaves real prose available.
            outside = opening+"\r\n"+prefix+"Example prose.\r\n"+real_close+"\r\n\r\n"+APPROVED
            got, kept = assess(outside, [ANCHOR], 1)
            self.assertEqual(kept,[0])
            self.assertEqual(got["claims"][0]["fragment"], APPROVED)
        other = "- " + OTHER_RULE + "\r\n\x60\x60\x60text\r\nExample for the other field.\r\n\x60\x60\x60"
        for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
            source = "\r\n\r\n".join((APPROVED,other,LATER_EXCEPTION))
            self.assertEqual(assess(source, targets, 0),
                             ({"outcome": "degraded", "claims": []}, []))
            control = "\r\n\r\n".join((APPROVED,other,"A separate planning note.",LATER_EXCEPTION))
            got, kept = assess(control, targets, 0)
            self.assertEqual(kept,[0])
            self.assertEqual(got["claims"][0]["fragment"],APPROVED)
            mixed = other + "\r\n" + LATER_EXCEPTION + "\r\n\x60\x60\x60text\r\nAnother example.\r\n\x60\x60\x60"
            self.assertEqual(assess(APPROVED + "\r\n\r\n" + mixed, targets, 0),
                             ({"outcome": "degraded", "claims": []}, []))

    def test_markdown_decoration_does_not_make_an_ambiguous_heading_a_qualifier(self):
        for following in ("- **Exceptions:** unrelated planning material.",
                          "2. " + OTHER_RULE,
                          "```text\n- " + ENGLISH + "\n```",
                          "- " + ENGLISH.replace(ANCHOR, ANCHOR+".backup")):
            got, kept = assess(APPROVED + "\n\n" + following, [ANCHOR], 0)
            self.assertEqual(kept, [0])
            self.assertEqual(got["claims"][0]["fragment"], APPROVED)

    def test_selected_named_qualifier_never_creates_a_decision_or_closes_its_field(self):
        for condition in (ENGLISH, CHINESE):
            source = APPROVED + "\n\n" + condition
            for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
                for selected in ((1,), (0, 1), (1, 0)):
                    with self.subTest(source=source, targets=targets, selected=selected):
                        got, kept = assess(source, targets, *selected)
                        self.assertEqual((got, kept), ({"outcome": "degraded", "claims": []}, []))

    def test_preserves_legacy_generic_scope_and_excludes_explicit_other_field(self):
        generic = "Exception to this same rule: auditors may verify the seal."
        quote = APPROVED + "\n\n" + generic
        self.assertEqual(assess(quote, [ANCHOR], 0)[0]["claims"][0]["fragment"], quote)
        self.assertEqual(assess(quote, [], 0)[0]["claims"][0]["fragment"], APPROVED)
        with self.assertRaisesRegex(Invalid, "not a standalone decision"):
            assess(quote, [ANCHOR], 1)
        for targets in ([ANCHOR], []):
            got, _ = assess(APPROVED + "\n\n" + OTHER_RULE, targets, 0)
            self.assertEqual(got["claims"][0]["fragment"], APPROVED)

    def test_keeps_named_extension_pending_if_binding_or_further_scope_is_unclear(self):
        vague = "A clerk may make local copies."
        source = vague + "\n\n" + ENGLISH
        self.assertEqual(assess(source, [ANCHOR], 0)[0], {"outcome": "degraded", "claims": []})
        wrong = APPROVED + "\n\n" + ENGLISH.replace(ANCHOR, ANCHOR.upper())
        self.assertEqual(assess(wrong, [ANCHOR], 0)[0], {"outcome": "degraded", "claims": []})
        tail = "Condition for this same decision: confirm the format."
        extended = APPROVED + "\n\n" + ENGLISH + "\n\n" + tail
        self.assertEqual(assess(extended, [ANCHOR], 0)[0]["claims"][0]["fragment"], extended)
        self.assertEqual(assess(extended, [], 0)[0], {"outcome": "degraded", "claims": []})

    def test_interleaved_explicit_fields_never_truncate_same_field_qualifiers(self):
        for targets in ([ANCHOR], [], [ANCHOR, OTHER]):
            for rows in ((ENGLISH, OTHER_RULE, LATER_EXCEPTION), (OTHER_RULE, LATER_EXCEPTION),
                         (OTHER_RULE, GENERIC_RULE, LATER_EXCEPTION), (OTHER_RULE, GENERIC_RULE)):
                with self.subTest(targets=targets, rows=rows):
                    source = "\n\n".join((APPROVED, *rows))
                    got, kept = assess(source, targets, 0)
                    self.assertEqual((got, kept), ({"outcome": "degraded", "claims": []}, []))
            control = "\n\n".join((APPROVED, ENGLISH, OTHER_RULE, "Another deliberation.",
                                  GENERIC_RULE, LATER_EXCEPTION))
            got, _ = assess(control, targets, 0)
            self.assertEqual(got["claims"][0]["fragment"], APPROVED + "\n\n" + ENGLISH)

    def test_unbound_generic_prefix_cannot_hide_a_named_same_field_qualifier(self):
        for tail in ((LATER_EXCEPTION,), (OTHER_RULE, LATER_EXCEPTION),
                     (GENERIC_RULE, LATER_EXCEPTION)):
            text = "\n\n".join((APPROVED, GENERIC_RULE, *tail))
            self.assertEqual(assess(text, [], 0), ({"outcome": "degraded", "claims": []}, []))
        got, _ = assess(GENERIC_PREFIX, [ANCHOR], 0)
        self.assertEqual(got["claims"][0]["fragment"], GENERIC_PREFIX)
        for tail in ((), (OTHER_RULE,), ("Independent operations.", LATER_EXCEPTION)):
            text = "\n\n".join((APPROVED, GENERIC_RULE, *tail))
            got, _ = assess(text, [], 0)
            self.assertEqual(got["claims"][0]["fragment"], APPROVED)

    def test_multi_binding_weak_prefix_cannot_hide_a_named_same_field_qualifier(self):
        targets = [ANCHOR, OTHER]
        for tail in ((LATER_EXCEPTION,), (OTHER_RULE, LATER_EXCEPTION),
                     (WEAK_MULTI, LATER_EXCEPTION)):
            text = "\n\n".join((UNNAMED_RULE, WEAK_MULTI, *tail))
            self.assertEqual(assess(text, targets, 0), ({"outcome": "degraded", "claims": []}, []))
        for tail in ((), (OTHER_RULE,), ("Independent operations.", LATER_EXCEPTION)):
            text = "\n\n".join((UNNAMED_RULE, WEAK_MULTI, *tail))
            got, _ = assess(text, targets, 0)
            self.assertEqual(got["claims"][0]["fragment"], UNNAMED_RULE)

    def test_no_accepted_prefix_omits_a_named_condition_in_the_contiguous_block(self):
        # Check combinations rather than just one weak/named ordering. Each
        # paragraph has unique text so a repeated heading cannot hide omission.
        forms = {
            "same": "Exception for field room.access: review sample {}.",
            "other": "Condition for field room.rollout: archive sample {}.",
            "weak": "Condition for this rule: return sample {}.",
            "strong": "Condition for this same rule: return sample {}.",
            "prose": "A separate deliberation concerns sample {}.",
        }
        for targets in ([], [ANCHOR], [ANCHOR, OTHER]):
            for head in (APPROVED, UNNAMED_RULE):
                for length in range(5):
                    for labels in product(forms, repeat=length):
                        rows = [forms[label].format(i) for i, label in enumerate(labels)]
                        try:
                            evidence, _ = assess("\n\n".join((head, *rows)), targets, 0)
                        except Invalid:
                            continue  # rejecting ambiguous evidence is allowed
                        if not evidence["claims"]:
                            continue
                        quote = evidence["claims"][0]["fragment"]
                        end = labels.index("prose") if "prose" in labels else len(labels)
                        description = (targets, head, labels)
                        for i, label in enumerate(labels):
                            if label == "same" and i < end:
                                self.assertIn(rows[i], quote, description)
                            if label == "other":
                                self.assertNotIn(rows[i], quote, description)

    def test_unbound_field_is_not_a_substring_of_a_longer_source_identifier(self):
        for field in ("room.accessV2", "Newroom.access", "room.access.V2",
                      "room.access-v2", "space.room.access", "Room.access"):
            with self.subTest(field=field), self.assertRaises(worker._OwnerFieldNeeded):
                assess(LONGER_FIELD.replace("room.accessV2", field), [], 0)
        exact_field = LONGER_FIELD.replace("room.accessV2", "room.access")
        got, kept = assess(exact_field, [], 0)
        self.assertEqual((got["claims"][0]["fragment"], kept), (exact_field, [0]))

    def test_unbound_generic_condition_with_field_token_is_not_a_decision(self):
        condition = "Condition for this same decision: field room.access is restricted to audit days."
        got, kept = assess(APPROVED + "\n\n" + condition, [], 1)
        self.assertEqual((got, kept), ({"outcome": "degraded", "claims": []}, []))

    def test_named_extension_does_not_create_a_start_date_or_truncate_later_conditions(self):
        day = "2030-07-12"
        qualifier = ENGLISH + f" The condition takes effect on {day}."
        text = APPROVED + "\r\n\r\n" + qualifier
        model = object.__new__(worker.LocalModel)
        model.review_undated = True
        answers = iter([{"outcome":"ok","claims":[{"anchor":ANCHOR,"passage":0,"when":"unknown"}]},
                        {"verdict":"confirmed"}])
        model._exchange = lambda *_args, **_kwargs: next(answers)
        got = model({"operation":"extract","targets":[ANCHOR],"current":text})["claims"][0]
        self.assertEqual((got["when"], got["fragment"]), ("unknown", text))
        third = "\n\nLimit of this same policy: only for audit."
        too_long = APPROVED + ("\n\n" + ENGLISH) * 2 + third
        with self.assertRaisesRegex(Invalid,"smaller complete original"):
            assess(too_long, [ANCHOR], 0)


class GitNarrowQualifier(test_partial_review.PartialReview):
    earliest = "2020-06-01"

    def synthetic_ingress(self, name, targets, selected, source=APPROVED + "\r\n\r\n" + CHINESE,
                          reported="unknown", pre_receive=None):
        port = 12347
        ans = iter(["9", "fixture", str(port), "YES", ""])
        Console(self.w, self.scope, ask=lambda _: next(ans), say=lambda _: None).loop()
        self.w = Workspace(self.w.root)
        if pre_receive is not None:
            pre_receive(self.w)
        p = self.root / (name + ".md")
        p.write_bytes(source.encode("utf-8"))
        options = {"path": p, "external": name}
        if targets:
            options["targets"] = targets
        prev = intake(self.w, self.scope, **options)
        rid = intake(self.w, self.scope, approve=prev["approve"], **options)["receipt"]
        digest = Client(self.w, self.scope, "digest")
        self.addCleanup(digest.close)
        processor = worker.LocalModel(digest, port, 5, review_undated=True)
        stages = []
        def reply(_p, _body, shape, **_):
            k = shape["json_schema"]["name"]
            stages.append(k)
            if k == "standing_decisions":
                return {"outcome": "ok", "claims": [{"anchor": ANCHOR, "passage": selected, "when": reported}]}
            return {"verdict": "confirmed"}
        processor._exchange = reply
        return rid, source, worker.Worker(digest, processor).step(1), stages

    def test_single_binding_keeps_verbatim_full_candidate_in_git(self):
        rid, source, result, stages = self.synthetic_ingress("narrow-bound", [ANCHOR], 0)
        self.assertEqual(result, {"ok": 1})
        book = Workspace(self.w.root).broker.stores["private"].read()
        row, = [c for c in book.claims.values() if c["receipt"] == rid]
        self.assertEqual((row["fragment"], row["value"], row["when"]), (source, source, "unknown"))
        self.assertEqual(stages, ["standing_decisions", "confirm_standing"])

    def test_chinese_minutes_keep_markdown_condition_and_hold_stated_date_in_git(self):
        selected = ("\u5b57\u6bb5 \x60room.access\x60\uff1a\u5df2\u6279\u51c6\u672c\u5730\u590d\u5236\u767b\u8bb0\u7c3f\u3002"
                    "\u751f\u6548\u65e5\u671f\uff1a2031-03-17\u3002")
        clause = ("- **\u5b57\u6bb5 \x60room.access\x60 \u7684\u6761\u4ef6\uff1a**"
                  "\u751f\u6548\u65e5\u671f\u5f85\u5b9a\uff1b\u5ba1\u6838\u671f\u95f4\u4e0d\u5f97\u590d\u5236\u3002")
        source = selected + "\r\n\r\n" + clause
        rid, _, result, stages = self.synthetic_ingress(
            "markdown-chinese-minutes", [ANCHOR], 0, source, reported="2031-03-17")
        self.assertEqual((result, stages), ({"ok": 1}, ["standing_decisions", "confirm_standing"]))
        fresh = Workspace(self.w.root)
        book = fresh.broker.stores["private"].read()
        row, = [c for c in book.claims.values() if c["receipt"] == rid]
        self.assertEqual((row["fragment"], row["value"], row["when"]), (source, source, "unknown"))
        client = Client(fresh, self.scope)
        self.addCleanup(client.close)
        live = self.state(client, ANCHOR)
        self.assertNotIn("value", live)
        self.assertNotIn("pin", live)

    def test_decorated_interleaving_blocks_task_without_consuming_old_pin(self):
        source = "\r\n\r\n".join((APPROVED, "1. " + OTHER_RULE,
                                    "- " + GENERIC_RULE,
                                    "**" + LATER_EXCEPTION.replace(":", "**:", 1)))
        self.check_interleaved_conditions_block_task([ANCHOR], source)

    def _same_paragraph_list(self, targets):
        other = "1. " + OTHER_RULE
        extra = "2. **" + LATER_EXCEPTION.replace(":", "**:", 1)
        source = APPROVED + "\r\n\r\n" + other + "\r\n" + extra
        self.check_interleaved_conditions_block_task(targets, source)
        if targets == [ANCHOR]:
            reader = Client(self.w, self.scope)
            self.addCleanup(reader.close)
            unaffected = self.state(reader, OTHER)
            self.assertEqual((unaffected["status"], unaffected["value"]),
                             ("ready", self.old[OTHER]))
            self.assertEqual(reader.call({"action": "check", "day": self.day,
                                          "pin": unaffected["pin"]})["status"], "ready")

    def test_adjacent_list_with_no_field_binding_blocks_truncated_task(self):
        self._same_paragraph_list([])

    def test_adjacent_list_with_single_binding_blocks_truncated_task(self):
        self._same_paragraph_list([ANCHOR])

    def test_adjacent_list_with_multiple_bindings_blocks_truncated_task(self):
        self._same_paragraph_list([ANCHOR, OTHER])

    def _bold_alpha_foreign_scope(self, targets):
        source = (APPROVED + "\r\n\r\n- " + ENGLISH
                  + "\r\n- **Exception for field billing**: never include invoice text.")
        self.check_interleaved_conditions_block_task(targets, source)

    def test_decorated_alpha_foreign_scope_with_no_binding_is_not_attached(self):
        self._bold_alpha_foreign_scope([])

    def test_decorated_alpha_foreign_scope_with_single_binding_is_not_attached(self):
        self._bold_alpha_foreign_scope([ANCHOR])

    def test_decorated_alpha_foreign_scope_with_multi_binding_is_not_attached(self):
        self._bold_alpha_foreign_scope([ANCHOR, OTHER])

    def test_fenced_illustration_does_not_enter_source_or_veto_real_date(self):
        effective = "2031-07-09"
        selected = APPROVED + " It takes effect on " + effective + "."
        condition = "- " + ENGLISH
        source = ("\r\n\r\n".join((selected, condition))
                  + "\r\n\x60\x60\x60text\r\nThe effective date is contingent on approval."
                  + "\r\n- Exception for field room.access: never copy the example.\r\n\x60\x60\x60")
        rid, _, result, stages = self.synthetic_ingress(
            "markdown-fence-illustration", [ANCHOR], 0, source, reported=effective)
        self.assertEqual((result, stages), ({"ok": 1}, ["standing_decisions", "confirm_standing"]))
        book = Workspace(self.w.root).broker.stores["private"].read()
        row, = [c for c in book.claims.values() if c["receipt"] == rid]
        expected = selected + "\r\n\r\n" + condition
        self.assertEqual((row["fragment"], row["value"], row["when"]), (expected, expected, effective))
        self.assertEqual(book.raw[rid]["text"], source)

    def test_quoted_fenced_illustration_keeps_the_rule_pending_in_git(self):
        selected = APPROVED + " It takes effect on 2031-07-09."
        quoted = ("> \x60\x60\x60text\r\n> The effective date is contingent on approval."
                  "\r\n> \x60\x60\x60")
        original = selected + "\r\n\r\n- " + ENGLISH + "\r\n" + quoted
        self.check_interleaved_conditions_block_task([ANCHOR], original)

    def _blocked_example_range(self, targets, *, inside):
        decision = APPROVED + " It takes effect on 2031-07-09."
        example = "\r\n\r\n".join(("\x60\x60\x60text",decision,"\x60\x60\x60"))
        if inside:
            self.check_interleaved_conditions_block_task(
                targets,example,selected=1,reported="2031-07-09")
        else:
            self.check_interleaved_conditions_block_task(
                targets,"\r\n\r\n".join((decision,example,"- " + LATER_EXCEPTION)),reported="2031-07-09")

    def test_spanning_example_selected_unbound_never_creates_a_candidate(self):
        self._blocked_example_range([],inside=True)

    def test_spanning_example_selected_single_never_creates_a_candidate(self):
        self._blocked_example_range([ANCHOR],inside=True)

    def test_spanning_example_selected_multi_never_creates_a_candidate(self):
        self._blocked_example_range([ANCHOR,OTHER],inside=True)

    def test_spanning_example_before_real_unbound_exception_blocks_task(self):
        self._blocked_example_range([],inside=False)

    def test_spanning_example_before_real_single_exception_blocks_task(self):
        self._blocked_example_range([ANCHOR],inside=False)
        reader = Client(self.w,self.scope)
        self.addCleanup(reader.close)
        fact = self.state(reader,OTHER)
        self.assertEqual((fact["status"],fact["value"]),("ready",self.old[OTHER]))
        self.assertEqual(reader.call({"action":"check","day":self.day,"pin":fact["pin"]})["status"],"ready")

    def test_spanning_example_before_real_multi_exception_blocks_task(self):
        self._blocked_example_range([ANCHOR,OTHER],inside=False)

    def _overindented_false_closer(self, targets):
        decision = APPROVED + " It takes effect on 2031-07-09."
        original = ("\x60\x60\x60text\r\n    \x60\x60\x60\r\n\r\n" + decision
                    + "\r\n\r\nAn example-only paragraph.\r\n\r\n\x60\x60\x60")
        self.check_interleaved_conditions_block_task(targets,original,selected=1,reported="2031-07-09")

    def test_false_overindented_closer_holds_unbound_receipt_in_git(self):
        self._overindented_false_closer([])

    def test_false_overindented_closer_holds_single_binding_in_git(self):
        self._overindented_false_closer([ANCHOR])

    def test_false_overindented_closer_holds_multi_binding_in_git(self):
        self._overindented_false_closer([ANCHOR,OTHER])

    def _nested_list_fence(self, targets):
        decision = APPROVED + " It takes effect on 2031-07-09."
        original = ("- - ~~~text\r\n\r\n    " + decision
                    + "\r\n\r\n    An example-only paragraph.\r\n\r\n    ~~~")
        self.check_interleaved_conditions_block_task(
            targets, original, selected=1, reported="2031-07-09")

    def test_nested_list_fence_holds_unbound_receipt_in_git(self):
        self._nested_list_fence([])

    def test_nested_list_fence_holds_single_binding_in_git(self):
        self._nested_list_fence([ANCHOR])

    def test_nested_list_fence_holds_multi_binding_in_git(self):
        self._nested_list_fence([ANCHOR, OTHER])

    def test_closed_nested_list_fence_does_not_block_independent_prose(self):
        decision = APPROVED + " It takes effect on 2031-07-09."
        original = ("- - ~~~text\r\n\r\n    Example only.\r\n    ~~~\r\n\r\n"
                    + decision)
        self.assertEqual(assess(original, [ANCHOR], 2)[0]["claims"][0]["fragment"], decision)
        self.assertEqual(worker._fenced_span_states(["- - Ordinary nested list."],
                                                  "- - Ordinary nested list."), {})

    def _nested_list_exception(self, targets):
        source = APPROVED + "\r\n\r\n- - " + LATER_EXCEPTION
        rid, _, result, stages = self.synthetic_ingress("nested-exception", targets, 0, source)
        self.assertEqual(stages, ["standing_decisions", "confirm_standing"])
        book = Workspace(self.w.root).broker.stores["private"].read()
        formal = [c for c in book.claims.values() if c["receipt"] == rid]
        if targets == [ANCHOR, OTHER]:
            self.assertEqual(result, {"partial": 1})
            self.assertEqual(formal, [])
            draft = self.owner("partial-review", receipt=rid, anchor=ANCHOR)
            row, = draft["candidates"]
            self.assertCountEqual(draft["remaining"], [ANCHOR, OTHER])
        else:
            self.assertEqual(result, {"ok": 1})
            row, = formal
        self.assertEqual((row["fragment"], row["value"], row["when"]), (source, source, "unknown"))
        live_client = Client(Workspace(self.w.root), self.scope)
        self.addCleanup(live_client.close)
        live = self.state(live_client, ANCHOR)
        self.assertEqual(live["status"], "pending")
        self.assertNotIn("pin", live)
        self.assertNotIn("value", live)
        if targets == [ANCHOR]:
            unrelated = self.state(live_client, OTHER)
            self.assertEqual((unrelated["status"], unrelated["value"]),
                             ("ready", self.old[OTHER]))

    def test_nested_exception_is_verbatim_for_unbound_git_intake(self):
        self._nested_list_exception([])

    def test_nested_exception_is_verbatim_for_single_bound_git_intake(self):
        self._nested_list_exception([ANCHOR])

    def test_nested_exception_is_verbatim_for_multi_bound_git_intake(self):
        self._nested_list_exception([ANCHOR, OTHER])

    def test_unrelated_nested_exception_and_normal_nested_prose_are_not_attached(self):
        for paragraph in ("- - Exception for field room.rollout: pause during an audit.",
                          "- - A new paragraph reporting a public meeting."):
            with self.subTest(paragraph=paragraph):
                whole = APPROVED + "\r\n\r\n" + paragraph
                self.assertEqual(assess(whole, [ANCHOR], 0)[0]["claims"][0]["fragment"], APPROVED)

    def _foreign_example_before_real_exception(self, targets):
        decision = APPROVED + " It takes effect on 2031-07-09."
        foreign = "- " + OTHER_RULE + "\r\n\x60\x60\x60text\r\nExample of the other field.\r\n\x60\x60\x60"
        original = "\r\n\r\n".join((decision,foreign,LATER_EXCEPTION))
        self.check_interleaved_conditions_block_task(targets,original,reported="2031-07-09")

    def test_foreign_example_does_not_hide_real_unbound_exception(self):
        self._foreign_example_before_real_exception([])

    def test_foreign_example_does_not_hide_real_single_exception(self):
        self._foreign_example_before_real_exception([ANCHOR])
        reader = Client(self.w,self.scope)
        self.addCleanup(reader.close)
        fact = self.state(reader,OTHER)
        self.assertEqual((fact["status"],fact["value"]),("ready",self.old[OTHER]))
        self.assertEqual(reader.call({"action":"check","day":self.day,"pin":fact["pin"]})["status"],"ready")

    def test_foreign_example_does_not_hide_real_multi_exception(self):
        self._foreign_example_before_real_exception([ANCHOR,OTHER])

    def test_no_binding_selected_condition_keeps_original_pending_and_old_pin_unusable(self):
        rid, _, result, stages = self.synthetic_ingress("narrow-unbound", [], 1)
        fresh_w = Workspace(self.w.root)
        book = fresh_w.broker.stores["private"].read()
        self.assertEqual((result, rid in book.queue), ({"degraded": 1}, True))
        self.assertFalse(any(c["receipt"] == rid for c in book.claims.values()))
        self.assertEqual(stages, ["standing_decisions"])
        fresh = Client(fresh_w, self.scope)
        self.addCleanup(fresh.close)
        live = self.state(fresh, ANCHOR)
        self.assertEqual(live["status"], "pending")
        self.assertNotIn("value", live)
        self.assertNotIn("pin", live)
        result = fresh.call({"action": "check", "day": self.day, "pin": self.pins[ANCHOR]})
        self.assertNotEqual(result["status"], "ready")

    def check_interleaved_conditions_block_task(self, targets, source=INTERLEAVED, *, selected=0, reported="unknown"):
        task = "register-check"
        self.owner("submit", expected=self.owner("status")["version"], events=[
            {"id": "begin-register", "op": "task", "data": {
                "task": task, "phase": "awaiting_evidence", "previous": None,
                "reason": "Start synthetic task", "goal": "Use the known register rule",
                "requirements": {ANCHOR: self.old[ANCHOR]}}}])
        before = self.w.broker.stores["private"].read()
        self.assertTrue(status(before, self.scope, task, self.day)["can_confirm"])
        prior_proof = {}
        def observe_before_receive(workspace):
            client = Client(workspace, self.scope)
            self.addCleanup(client.close)
            proof = self.state(client, ANCHOR)["pin"]
            self.assertEqual(client.call({"action": "check", "day": self.day, "pin": proof})["status"],
                             "ready")
            prior_proof.update(client=client, pin=proof)
        rid, _, result, stages = self.synthetic_ingress("interleaved", targets, selected, source,
                                                        reported=reported, pre_receive=observe_before_receive)
        self.assertEqual((result, stages), ({"degraded": 1}, ["standing_decisions"]))
        self.w = Workspace(self.w.root)
        book = self.w.broker.stores["private"].read()
        self.assertIn(rid, book.queue)
        self.assertFalse(any(c["receipt"] == rid for c in book.claims.values()))
        fresh = Client(self.w, self.scope)
        self.addCleanup(fresh.close)
        live = self.state(fresh, ANCHOR)
        self.assertEqual(live["status"], "pending")
        self.assertNotIn("value", live)
        self.assertNotIn("pin", live)
        self.assertNotEqual(prior_proof["client"].call({
            "action": "check", "day": self.day, "pin": prior_proof["pin"]})["status"], "ready")
        self.assertEqual(status(book, self.scope, task, self.day)["missing"], [ANCHOR])
        with self.assertRaisesRegex(Invalid, "acceptance criteria not met"):
            self.owner("submit", expected=self.owner("status")["version"], events=[
                {"id": "finish-register", "op": "task", "data": {
                    "task": task, "phase": "completed", "previous": "begin-register",
                    "confirm": True, "reason": "Try to finish with unresolved conditions"}}])

    def test_bound_interleaved_conditions_block_task(self):
        self.check_interleaved_conditions_block_task([ANCHOR])

    def test_unbound_interleaved_conditions_block_task(self):
        self.check_interleaved_conditions_block_task([])

    def test_unbound_generic_prefix_holds_later_explicit_condition_and_blocks_task(self):
        self.check_interleaved_conditions_block_task([], GENERIC_PREFIX)

    def test_multi_binding_weak_prefix_holds_later_explicit_condition_and_blocks_task(self):
        self.check_interleaved_conditions_block_task([ANCHOR, OTHER], WEAK_MULTI_SOURCE)

    def test_unbound_longer_identifier_requires_owner_field_binding(self):
        rid, _, result, stages = self.synthetic_ingress("identifier-prefix", [], 0, LONGER_FIELD)
        self.assertEqual((result, stages), ({"degraded": 1}, ["standing_decisions"]))
        book = Workspace(self.w.root).broker.stores["private"].read()
        self.assertIn(rid, book.queue)
        self.assertFalse(any(c["receipt"] == rid for c in book.claims.values()))


def load_tests(loader, _tests, _pattern):
    return unittest.TestSuite((loader.loadTestsFromTestCase(NarrowQualifierReview),
        GitNarrowQualifier("test_single_binding_keeps_verbatim_full_candidate_in_git"),
        GitNarrowQualifier("test_chinese_minutes_keep_markdown_condition_and_hold_stated_date_in_git"),
        GitNarrowQualifier("test_decorated_interleaving_blocks_task_without_consuming_old_pin"),
        GitNarrowQualifier("test_adjacent_list_with_no_field_binding_blocks_truncated_task"),
        GitNarrowQualifier("test_adjacent_list_with_single_binding_blocks_truncated_task"),
        GitNarrowQualifier("test_adjacent_list_with_multiple_bindings_blocks_truncated_task"),
        GitNarrowQualifier("test_decorated_alpha_foreign_scope_with_no_binding_is_not_attached"),
        GitNarrowQualifier("test_decorated_alpha_foreign_scope_with_single_binding_is_not_attached"),
        GitNarrowQualifier("test_decorated_alpha_foreign_scope_with_multi_binding_is_not_attached"),
        GitNarrowQualifier("test_fenced_illustration_does_not_enter_source_or_veto_real_date"),
        GitNarrowQualifier("test_quoted_fenced_illustration_keeps_the_rule_pending_in_git"),
        GitNarrowQualifier("test_spanning_example_selected_unbound_never_creates_a_candidate"),
        GitNarrowQualifier("test_spanning_example_selected_single_never_creates_a_candidate"),
        GitNarrowQualifier("test_spanning_example_selected_multi_never_creates_a_candidate"),
        GitNarrowQualifier("test_spanning_example_before_real_unbound_exception_blocks_task"),
        GitNarrowQualifier("test_spanning_example_before_real_single_exception_blocks_task"),
        GitNarrowQualifier("test_spanning_example_before_real_multi_exception_blocks_task"),
        GitNarrowQualifier("test_false_overindented_closer_holds_unbound_receipt_in_git"),
        GitNarrowQualifier("test_false_overindented_closer_holds_single_binding_in_git"),
        GitNarrowQualifier("test_false_overindented_closer_holds_multi_binding_in_git"),
        GitNarrowQualifier("test_nested_list_fence_holds_unbound_receipt_in_git"),
        GitNarrowQualifier("test_nested_list_fence_holds_single_binding_in_git"),
        GitNarrowQualifier("test_nested_list_fence_holds_multi_binding_in_git"),
        GitNarrowQualifier("test_closed_nested_list_fence_does_not_block_independent_prose"),
        GitNarrowQualifier("test_nested_exception_is_verbatim_for_unbound_git_intake"),
        GitNarrowQualifier("test_nested_exception_is_verbatim_for_single_bound_git_intake"),
        GitNarrowQualifier("test_nested_exception_is_verbatim_for_multi_bound_git_intake"),
        GitNarrowQualifier("test_unrelated_nested_exception_and_normal_nested_prose_are_not_attached"),
        GitNarrowQualifier("test_foreign_example_does_not_hide_real_unbound_exception"),
        GitNarrowQualifier("test_foreign_example_does_not_hide_real_single_exception"),
        GitNarrowQualifier("test_foreign_example_does_not_hide_real_multi_exception"),
        GitNarrowQualifier("test_no_binding_selected_condition_keeps_original_pending_and_old_pin_unusable"),
        GitNarrowQualifier("test_bound_interleaved_conditions_block_task"),
        GitNarrowQualifier("test_unbound_interleaved_conditions_block_task"),
        GitNarrowQualifier("test_unbound_generic_prefix_holds_later_explicit_condition_and_blocks_task"),
        GitNarrowQualifier("test_multi_binding_weak_prefix_holds_later_explicit_condition_and_blocks_task"),
        GitNarrowQualifier("test_unbound_longer_identifier_requires_owner_field_binding")))
