"""Small, offline checks of the external measurements, without loading the datasets."""

import unittest

from analyze import five_slots, recovery, wands


class TestOracle(unittest.TestCase):
    def test_exact_purchase_requires_every_distinct_sku(self):
        block = {
            "a": dict(top=["3", "4"], pool=[["3", "4", "5"]]),
            "b": dict(top=["7", "8"], pool=[["7", "8"]]),
        }
        counts = recovery(block, {"a": ["3", "5"], "b": ["7", "8"]})
        self.assertEqual(counts["orders_full"], 1)
        self.assertEqual(counts["orders_any"], 2)
        self.assertEqual(counts["bought_lines"], 3)
        self.assertEqual(counts["bought_in_pool"], 4)

    def test_list_does_not_pass_for_two_or_partial(self):
        labels = {"a": {"p": "Exact"}, "b": {"q": "Exact"}, "c": {"r": "Exact", "s": "Partial"}}
        exact = {"a": {"p"}, "b": {"q"}, "c": {"r"}}

        def record(*ids):
            return {"top": list(ids), "pool": [list(ids)]}

        block = {
            "qa": record("p"),
            "qb": record("q"),
            "qc": record("unknown", "s"),
            "list0": record("p", "q", "s", "unknown"),
        }
        result, score = wands(block, list(labels), labels, exact, [list(labels)])
        self.assertEqual(score["c"], 0)
        self.assertEqual(result["unjudged"], 1)
        self.assertEqual(result["partial_or_exact"], 3)
        self.assertEqual(result["lists_3"], 0)
        self.assertEqual(result["two_plus"], 1)
        self.assertEqual(result["lines"], 2)

    def test_round_robin_has_five_total_slots_and_never_uses_labels(self):
        actual = five_slots([["a", "d", "f"], ["a", "e", "g"], ["b", "c", "h"]])
        self.assertEqual(actual, ["a", "b", "d", "e", "c"])
        self.assertEqual(five_slots([[], ["x"], ["x"]]), ["x"])


if __name__ == "__main__":
    unittest.main()
