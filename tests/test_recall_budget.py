"""The byte budget must keep the same rows as measuring whole JSON arrays."""
from unittest import TestCase
from unittest.mock import patch

from memorystrata.journal import stable
from memorystrata.recall import _lines, _trim


class RecallBudget(TestCase):
    def test_exact_edges_and_skipped_wide_rows(self):
        a = {"value": '晴 😀 <&> " slash\\', "citations": [{"id": "注"}]}
        b = {"value": "first\nsecond\u2028third", "score": 0.02,
             "nested": [False, None, "a" * 50]}
        c = {"value": "x"}
        for rows in ([a, b, c], [b, a, c], [], [c, c, a, b]):
            budgets = {1, 2, 4096}
            for mask in range(1 << len(rows)):
                n = len(stable([row for i, row in enumerate(rows) if mask >> i & 1]))
                budgets.update((n - 1, n, n + 1))
            for n in budgets:
                for lines in (1, 2, 3, 8):
                    accepted, used = [], 0
                    for row in rows:
                        count = _lines(row)
                        if used + count <= lines and len(stable(accepted + [row])) <= n:
                            accepted.append(row)
                            used += count
                    self.assertEqual(_trim(rows, lines, n), accepted)

    def test_does_not_reencode_an_accepted_prefix(self):
        rows = [{"anchor": str(i), "value": "多字节"} for i in range(180)]
        with patch("memorystrata.recall.stable", wraps=stable) as enc:
            self.assertEqual(_trim(rows, len(rows), 65536), rows)
            self.assertEqual([c.args[0] for c in enc.call_args_list], rows)
