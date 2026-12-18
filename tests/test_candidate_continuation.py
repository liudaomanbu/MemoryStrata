"""Only attach explicitly linked text; never guess dates or approval."""
import unittest

from memorystrata.worker import _passages, _standing_assessment
from memorystrata.wire import Invalid


def assess(source, *, targets=("scope.policy",), pos=0, when="unknown"):
    output = {"outcome": "ok", "claims": [
        {"anchor": "scope.policy", "passage": pos, "when": when},
    ]}
    return _standing_assessment(output, _passages(source), targets, original=source)


class CandidateContinuation(unittest.TestCase):
    def test_keeps_adjacent_conditions_in_exact_original_text(self):
        approved = "Final rule: use the small room only when reserved."
        exception = "Exception to this same approved rule: staff may open it for checks."
        constraint = "Limit of that same approved policy: no guests during checks."
        source = approved + "\r\n\r\n" + exception + "\r\n\r\n" + constraint + "\n\nAnother topic: lamps."
        expected = source.split("\n\nAnother")[0]
        c = assess(source)["claims"][0]
        self.assertEqual((c["fragment"], c["value"]), (expected, expected))
        self.assertIn(expected, source)
        self.assertEqual((c["when"], c["grade"]), ("unknown","reported"))

    def test_no_guess_for_independent_sources_unverified_scope_or_date(self):
        final = "Approved rule: carry one pass."
        extra = "Exception to this rule: the change mentioned 2030-10-01 elsewhere."
        source = final+"\n\n"+extra
        self.assertEqual(assess(source, targets=("scope.policy","extra.policy"))["claims"][0]["value"],final)
        self.assertEqual(assess(final+"\n\nException to the OTHER rule: ignore the pass.")["claims"][0]["value"],final)
        with self.assertRaisesRegex(Invalid,"date is not in selected passage"):
            assess(source,when="2030-10-01")
        with self.assertRaisesRegex(Invalid,"not a standalone decision"):
            assess(source,pos=1)

    def test_does_not_skip_a_longer_contiguous_qualification(self):
        source = ("Approved rule: use one token.\n\n"
                  "Condition of this rule: the token is current.\n\n"
                  "Prerequisite of this rule: a supervisor confirms.\n\n"
                  "Exception to this rule: closed all winter.")
        with self.assertRaisesRegex(Invalid, "smaller complete original"):
            assess(source)
