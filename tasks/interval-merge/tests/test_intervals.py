import copy
import os
import sys
import unittest

sys.path.insert(0, os.environ["WORKDIR"])
from intervals import merge_intervals


class TestMergeIntervals(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(merge_intervals([]), [])

    def test_single(self):
        self.assertEqual(merge_intervals([[2, 5]]), [[2, 5]])

    def test_unsorted_overlap(self):
        self.assertEqual(
            merge_intervals([[8, 10], [1, 3], [2, 6], [15, 18]]),
            [[1, 6], [8, 10], [15, 18]],
        )

    def test_touching_merges(self):
        self.assertEqual(merge_intervals([[1, 3], [3, 5], [5, 5]]), [[1, 5]])

    def test_nested(self):
        self.assertEqual(merge_intervals([[1, 10], [2, 3], [4, 5]]), [[1, 10]])

    def test_zero_length_kept(self):
        self.assertEqual(merge_intervals([[4, 4], [1, 2]]), [[1, 2], [4, 4]])

    def test_tuples_and_negative(self):
        self.assertEqual(merge_intervals([(-5, -1), (-2, 0), (3, 3)]), [[-5, 0], [3, 3]])

    def test_input_not_mutated(self):
        src = [[3, 5], [1, 2]]
        snapshot = copy.deepcopy(src)
        merge_intervals(src)
        self.assertEqual(src, snapshot)

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            merge_intervals([[5, 1]])
        with self.assertRaises(ValueError):
            merge_intervals([[1, 2], [9, 8]])


if __name__ == "__main__":
    unittest.main()
