import math
import unittest

from examples.tasks import integrate
from hiphpclib.tasks import _batch_sizes, map_tasks


class TaskTests(unittest.TestCase):
    def test_serial_generator_and_empty_input(self):
        self.assertEqual(map_tasks(lambda item: item * 2, iter([3, 1, 2])), [6, 2, 4])
        self.assertEqual(map_tasks(abs, []), [])

    def test_process_pool_preserves_order(self):
        values = [81, 4, 25, 4, 0]
        self.assertEqual(map_tasks(math.isqrt, values, workers=2), [9, 2, 5, 2, 0])

    def test_function_errors_reach_caller(self):
        for workers in (1, 2):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                map_tasks(math.sqrt, [1, -1], workers=workers)

    def test_local_arguments(self):
        for workers in (0, -1, True, 1.5):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                map_tasks(abs, [1], workers=workers)
        with self.assertRaises(ValueError):
            map_tasks(abs, [1], weights=[1])
        with self.assertRaises(TypeError):
            map_tasks(None, [])

    def test_weighted_split(self):
        self.assertEqual(_batch_sizes(4, 3, None), [2, 1, 1])
        self.assertEqual(_batch_sizes(2, 3, None), [1, 1, 0])
        self.assertEqual(_batch_sizes(0, 3, [0, 1, 2]), [0, 0, 0])
        self.assertEqual(_batch_sizes(11, 3, [0, 1, 2]), [0, 4, 7])
        self.assertEqual(_batch_sizes(1, 3, [0, 1, 7]), [0, 0, 1])

    def test_invalid_weights(self):
        for weights in ([], [1], [1, -1], [0, 0], [1, 2.5], [True, 1]):
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                _batch_sizes(10, 2, weights)

    def test_integral_example(self):
        parts = map_tasks(integrate, [(0, 250, 1000), (250, 1000, 1000)])
        self.assertAlmostEqual(math.fsum(parts), math.pi, places=6)
