import unittest

import mocks
import reviewer


class DeterministicReviewerTests(unittest.TestCase):
    def metric_issues(self, metric):
        issues = reviewer.deterministic_issues({"success_metrics": [metric]})
        return [issue for issue in issues if issue["location"] == "success_metrics[0]"]

    def test_baseline_without_target_is_rejected(self):
        issues = self.metric_issues("Baseline: 10 tickets")
        self.assertEqual(len(issues), 1)

    def test_target_without_baseline_is_rejected(self):
        issues = self.metric_issues("Target: 5 tickets")
        self.assertEqual(len(issues), 1)

    def test_baseline_and_measurable_target_are_accepted(self):
        metric = "Baseline: 10 tickets; target: 5 tickets within 30 days"
        self.assertEqual(self.metric_issues(metric), [])

    def test_project_mock_metric_remains_accepted(self):
        self.assertEqual(self.metric_issues(mocks.pm({"title": "Test"}, None)["success_metrics"][0]), [])


if __name__ == "__main__":
    unittest.main()
