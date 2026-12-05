from service.domain import tender_search
from tests.business_support import RoutedCase


class OnlineRecall(RoutedCase):
    def test_project_query_admission_reports_invalid_input(self):
        self.set_policy()
        code = self.rejects(422, 13, self.query(criteria=self.spec["query_failure"]))
        self.assertEqual(code, "invalid_action_input")

    def test_search_excludes_source_without_control(self):
        self.set_policy()
        self.submit()
        response = self.call(13, self.query())
        self.assertEqual(response["total"], 0)
        self.assertEqual(response["excluded_totals"], {"missing_control": 1})

    def test_candidate_carries_dependency_versions_and_proof(self):
        self.populate()
        [candidate] = self.call(13, self.query())["results"]
        self.assertEqual(candidate["key"], self.key)
        self.assertEqual(candidate["revision"], 1)
        self.assertEqual(candidate["control_version"], 1)
        self.assertEqual(candidate["policy_version"], "v1")
        self.assertEqual(len(candidate["token"]), 64)
        self.assertTrue(candidate["proof"])

    def test_explanation_checks_tombstone_before_rating(self):
        self.populate()
        self.submit(2, active=False)
        result = self.call(14, self.query(key=self.key))
        self.assertIsNone(result["result"])
        self.assertEqual(result["reason"], "source_inactive")

    def test_comparison_explains_withdrawn_online_eligibility(self):
        self.populate()
        self.approve(2, config=self.spec["block"], begins="2026-10-10")
        compare = self.call(15, self.query(earlier=self.day, day="2026-10-10"))
        self.assertEqual(compare["removed"], [self.key])
        self.assertEqual(compare["current_version"], "v1")

    def test_recall_never_reuses_volatile_idempotency_key(self):
        self.populate()
        before = self.call(13, self.query(), "query")
        self.submit(2, active=False)
        after = self.call(13, self.query(), "query")
        self.assertEqual((before["total"], after["total"]), (1, 0))

    def test_rejects_empty_query_text(self):
        with self.assertRaises(ValueError):
            tender_search.text(" ", "filter")
