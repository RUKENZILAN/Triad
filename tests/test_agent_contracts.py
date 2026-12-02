import unittest

import mocks
import llm
import pm_agent
import researcher
from unittest.mock import patch


class AgentContractTests(unittest.TestCase):
    def test_pm_mock_output_satisfies_prd_contract(self):
        prd = pm_agent._validate_prd(mocks.pm({"title": "Feature"}, None))
        self.assertEqual(prd["title"], "Feature İyileştirmesi")

    def test_pm_output_rejects_missing_sections_and_malformed_stories(self):
        with self.assertRaisesRegex(ValueError, "field goals must be a list"):
            pm_agent._validate_prd({"title": "PRD", "problem": "Problem"})

        prd = {field: [] for field in pm_agent.LIST_FIELDS}
        prd.update(title="PRD", problem="Problem", user_stories=["malformed"])
        with self.assertRaisesRegex(ValueError, "user story 0 must be an object"):
            pm_agent._validate_prd(prd)

    def test_researcher_tagging_requires_all_requested_ids_and_valid_fields(self):
        with self.assertRaisesRegex(ValueError, "missing ids: 2"):
            researcher._validate_tag_response({
                "items": [{"id": 1, "theme_key": "issue", "theme_title": "Issue", "root_cause": "Cause"}],
            }, {1, 2})

        with self.assertRaisesRegex(ValueError, "missing a valid root_cause"):
            researcher._validate_tag_response({
                "items": [{"id": 1, "theme_key": "issue", "theme_title": "Issue"}],
            }, {1})

    def test_researcher_report_rejects_missing_and_unknown_theme_results(self):
        complete_item = {
            "theme_key": "known",
            "insight": "Insight",
            "recommended_next_step": "Next step",
        }
        with self.assertRaisesRegex(ValueError, "missing one or more requested themes"):
            researcher._validate_report_response(
                {"summary": "Summary", "items": []}, {"known"}
            )
        with self.assertRaisesRegex(ValueError, "unknown theme_key"):
            researcher._validate_report_response({
                "summary": "Summary",
                "items": [{**complete_item, "theme_key": "invented"}],
            }, {"known"})

    def test_llm_json_retries_invalid_json_and_rejects_non_object_roots(self):
        with patch.object(llm, "_provider", return_value="anthropic"), patch.object(
            llm, "_anthropic", side_effect=["not json", '{"valid": true}']
        ) as call:
            self.assertEqual(llm.call_json("system", "prompt", retries=1), {"valid": True})
        self.assertEqual(call.call_count, 2)

        with patch.object(llm, "_provider", return_value="anthropic"), patch.object(
            llm, "_anthropic", return_value='["not", "an", "object"]'
        ) as call:
            with self.assertRaisesRegex(RuntimeError, "geçerli JSON"):
                llm.call_json("system", "prompt", retries=0)
        call.assert_called_once()

        with patch.object(llm, "_provider", return_value="anthropic"), patch.object(
            llm, "_anthropic", return_value=None
        ):
            with self.assertRaisesRegex(RuntimeError, "geçerli JSON"):
                llm.call_json("system", "prompt", retries=0)

    def test_llm_json_retry_limit_is_enforced(self):
        with self.assertRaisesRegex(ValueError, "between 0 and"):
            llm.call_json("system", "prompt", retries=llm.MAX_JSON_RETRIES + 1)


if __name__ == "__main__":
    unittest.main()
