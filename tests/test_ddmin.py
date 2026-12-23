"""ddmin on plain lists, with no files or sandbox involved."""
import random
import unittest

from wy.ddmin import ddmin, split


class DdminTest(unittest.TestCase):
    def test_split_is_even_and_complete(self):
        self.assertEqual(split(list(range(7)), 3), [[0, 1], [2, 3], [4, 5, 6]])

    def test_pair_that_only_fails_together(self):
        self.assertEqual(ddmin(list("ABCDEFGH"), lambda c: "B" in c and "G" in c),
                         ["B", "G"])

    def test_finds_every_single_cause_quickly(self):
        for cause in range(214):
            calls = []
            result = ddmin(list(range(214)), lambda c: calls.append(1) or cause in c)
            self.assertEqual(result, [cause])
            self.assertLessEqual(len(calls), 16)

    def test_random_combinations(self):
        rng = random.Random(1)
        for _ in range(300):
            items = list(range(rng.randint(1, 40)))
            needed = set(rng.sample(items, rng.randint(1, min(5, len(items)))))
            self.assertEqual(set(ddmin(items, needed.issubset)), needed)

    def test_result_is_minimal_when_there_are_alternatives(self):
        # Fails with {1, 9} or with {4}: either answer is minimal.
        def fails(c):
            return {1, 9} <= set(c) or 4 in c
        result = ddmin(list(range(12)), fails)
        self.assertTrue(fails(result))
        for item in result:
            self.assertFalse(fails([x for x in result if x != item]))


if __name__ == "__main__":
    unittest.main()
