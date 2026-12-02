import unittest
from unittest.mock import patch

import mocks
import reviewer


class DeterministicReviewerTests(unittest.TestCase):
    def valid_prd(self, metric="Baseline: 10 tickets; target: 5 tickets"):
        return {
            "title": "PRD",
            "problem": "Problem",
            "goals": ["Goal"],
            "non_goals": ["Non-goal"],
            "user_stories": [{
                "as": "a user",
                "want": "use the feature",
                "so_that": "complete my task",
                "acceptance_criteria": [
                    "Given one user, When the action runs, Then 1 record appears",
                ],
            }],
            "requirements": ["Requirement"],
            "dependencies": ["Dependency"],
            "risks": ["Risk"],
            "edge_cases": ["Edge case"],
            "success_metrics": [metric],
            "open_questions": ["Question"],
        }

    def llm_issue(self, issue_id, severity, location, problem):
        return {
            "issue_id": issue_id,
            "severity": severity,
            "category": "testability",
            "location": location,
            "problem": problem,
            "suggestion": "Review this finding.",
        }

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

    def test_target_without_a_measurable_value_is_rejected(self):
        self.assertEqual(len(self.metric_issues("Baseline: 10 tickets; target TBD")), 1)

    def test_baseline_without_a_measurable_value_is_rejected(self):
        self.assertEqual(len(self.metric_issues("Baseline TBD; target: 5 tickets")), 1)

    def test_acceptance_criterion_must_measure_the_outcome(self):
        prd = {
            "user_stories": [{
                "as": "a user",
                "want": "use the feature",
                "so_that": "complete my task",
                "acceptance_criteria": [
                    "Given 100 users, When they use the feature, Then it works",
                ],
            }],
        }
        issues = reviewer.deterministic_issues(prd)
        self.assertTrue(any("measurable threshold" in issue["problem"] for issue in issues))

    def test_malformed_story_and_metric_shapes_are_reported(self):
        issues = reviewer.deterministic_issues({
            "user_stories": ["not an object"],
            "goals": [None],
            "success_metrics": [None],
        })
        self.assertTrue(any(issue["location"] == "user_stories[0]" for issue in issues))
        self.assertTrue(any(issue["location"] == "goals[0]" for issue in issues))
        self.assertTrue(any(issue["location"] == "success_metrics[0]" for issue in issues))

    def test_story_fields_must_be_strings(self):
        issues = reviewer.deterministic_issues({
            "user_stories": [{
                "as": ["a user"],
                "want": "use the feature",
                "so_that": "complete my task",
                "acceptance_criteria": [],
            }],
        })
        self.assertTrue(any(issue["location"] == "user_stories[0].as" for issue in issues))

    def test_project_mock_metric_remains_accepted(self):
        self.assertEqual(self.metric_issues(mocks.pm({"title": "Test"}, None)["success_metrics"][0]), [])

    def test_existing_mock_prd_preserves_legacy_reviewer_output_contract(self):
        prd = mocks.pm({"title": "Existing fixture"}, None)
        with patch.object(reviewer.llm, "MOCK", True):
            result = reviewer.review(prd)

        self.assertEqual(set(result), {"score", "issues", "passed"})
        self.assertIsInstance(result["score"], int)
        self.assertTrue(result["passed"])
        self.assertEqual(result["issues"], [])

    def test_reviewer_response_schema_is_enforced(self):
        with patch.object(reviewer.llm, "MOCK", True), patch.object(
            reviewer.mocks, "review", return_value={"issues": ["not an object"]}
        ):
            with self.assertRaisesRegex(ValueError, "must be an object"):
                reviewer.review({})

    def test_deterministic_major_cannot_be_downgraded_by_llm_minor(self):
        prd = self.valid_prd("Baseline TBD; target: 5 tickets")
        deterministic = reviewer.deterministic_issues(prd)
        major = next(issue for issue in deterministic if issue["rule_id"] == "PRD.SUCCESS_METRIC")
        llm_issue = self.llm_issue(
            major["issue_id"], "minor", major["location"], major["problem"]
        )
        with patch.object(reviewer.llm, "MOCK", True), patch.object(
            reviewer.mocks, "review", return_value={"issues": [llm_issue]}
        ):
            result = reviewer.review(prd)

        finding = next(issue for issue in result["issues"] if issue["issue_id"] == major["issue_id"])
        self.assertFalse(result["passed"])
        self.assertEqual(finding["severity"], "major")
        self.assertEqual(finding["validation"]["authoritative_severity"], "major")
        self.assertEqual(len(finding["evidence"]), 2)

    def test_major_and_llm_minor_preserve_full_legacy_and_validation_contract(self):
        prd = self.valid_prd("Baseline TBD; target: 5 tickets")
        major = next(
            issue for issue in reviewer.deterministic_issues(prd)
            if issue["rule_id"] == "PRD.SUCCESS_METRIC"
        )
        llm_issue = self.llm_issue(
            major["issue_id"], "minor", major["location"], major["problem"]
        )
        with patch.object(reviewer.llm, "MOCK", True), patch.object(
            reviewer.mocks, "review", return_value={"issues": [llm_issue]}
        ):
            result = reviewer.review(prd)

        self.assertEqual(set(result), {"score", "issues", "passed"})
        self.assertIsInstance(result["score"], int)
        self.assertFalse(result["passed"])
        finding = next(
            issue for issue in result["issues"] if issue["issue_id"] == major["issue_id"]
        )
        self.assertTrue({
            "issue_id", "severity", "category", "location", "problem", "suggestion"
        }.issubset(finding))
        self.assertEqual(finding["severity"], "major")
        self.assertEqual(finding["source"], "deterministic")
        self.assertEqual(finding["sources"], ["deterministic", "llm"])
        self.assertEqual(len(finding["evidence"]), 2)
        self.assertEqual(finding["validation"], major["validation"])

    def test_deterministic_major_with_llm_major_remains_blocking(self):
        prd = self.valid_prd("Baseline TBD; target: 5 tickets")
        major = next(
            issue for issue in reviewer.deterministic_issues(prd)
            if issue["rule_id"] == "PRD.SUCCESS_METRIC"
        )
        with patch.object(reviewer.llm, "MOCK", True), patch.object(
            reviewer.mocks,
            "review",
            return_value={"issues": [
                self.llm_issue(major["issue_id"], "major", major["location"], major["problem"])
            ]},
        ):
            result = reviewer.review(prd)
        self.assertFalse(result["passed"])

    def test_deterministic_minor_and_llm_major_preserve_highest_severity(self):
        deterministic = {
            "issue_id": "RULE.TEST:location",
            "rule_id": "RULE.TEST",
            "severity": "minor",
            "category": "testability",
            "location": "location",
            "problem": "Problem",
            "suggestion": "Deterministic suggestion.",
            "source": "deterministic",
            "validation": {
                "deterministic": True,
                "status": "failed",
                "authoritative_severity": "minor",
            },
        }
        llm_issue = self.llm_issue("RULE.TEST:location", "major", "location", "Problem")
        finding = reviewer._merge_findings([deterministic], [llm_issue])[0]
        self.assertEqual(finding["severity"], "major")
        self.assertEqual(finding["validation"], deterministic["validation"])
        self.assertEqual(len(finding["evidence"]), 2)

    def test_duplicate_findings_preserve_all_evidence_and_highest_severity(self):
        first = self.llm_issue("LLM.DUPLICATE", "minor", "area", "Same problem")
        second = self.llm_issue("llm.duplicate", "major", "area moved", "Same problem")
        merged = reviewer._merge_findings([], [first, second])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["severity"], "major")
        self.assertEqual(len(merged[0]["evidence"]), 2)

    def test_similar_descriptions_with_different_ids_remain_distinct(self):
        first = self.llm_issue("LLM.RULE_A", "minor", "area", "Similar problem")
        second = self.llm_issue("LLM.RULE_B", "minor", "area", "Similar problem")
        merged = reviewer._merge_findings([], [first, second])
        self.assertEqual([issue["issue_id"] for issue in merged], ["LLM.RULE_A", "LLM.RULE_B"])

    def test_missing_and_invalid_severities_are_rejected(self):
        for issue, message in [
            ({key: value for key, value in self.llm_issue(
                "LLM.MISSING", "major", "area", "Problem"
            ).items() if key != "severity"}, "missing severity"),
            ({**self.llm_issue("LLM.INVALID", "major", "area", "Problem"), "severity": "urgent"},
             "invalid severity"),
        ]:
            with self.subTest(message=message), patch.object(reviewer.llm, "MOCK", True), patch.object(
                reviewer.mocks, "review", return_value={"issues": [issue]}
            ):
                with self.assertRaisesRegex(ValueError, message):
                    reviewer.review(self.valid_prd())

    def test_multiple_deterministic_findings_keep_distinct_rule_ids(self):
        issues = reviewer.deterministic_issues({
            "success_metrics": ["Baseline TBD; target: 5 tickets"],
            "user_stories": ["not an object"],
        })
        deterministic = [issue for issue in issues if issue["source"] == "deterministic"]
        self.assertGreaterEqual(len(deterministic), 2)
        self.assertEqual(len({issue["issue_id"] for issue in deterministic}), len(deterministic))

    def test_unresolved_deterministic_major_prevents_approval(self):
        prd = self.valid_prd("Baseline TBD; target: 5 tickets")
        with patch.object(reviewer.llm, "MOCK", True), patch.object(
            reviewer.mocks, "review", return_value={"issues": []}
        ):
            result = reviewer.review(prd)
        self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
