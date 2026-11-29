"""Contract tests for the isolated PR repair acceptance fixture."""
import unittest

from job_agent.ci_acceptance_probe import total


class AcceptanceProbeRegressionTests(unittest.TestCase):
    def test_total_contains_only_supplied_values(self):
        self.assertEqual(total([2, 3]), 5)
        self.assertEqual(total([-2, 2]), 0)

    def test_empty_total_is_zero(self):
        self.assertEqual(total([]), 0)
