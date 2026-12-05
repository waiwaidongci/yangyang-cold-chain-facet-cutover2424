from service.domain import facets, tenders
from tests.business_support import RoutedCase


class FacetCutoverPaths(RoutedCase):
    def test_stage_indexes_preexisting_revisions(self):
        self.submit()
        staged = self.call(0, {"version": "first", "settings": self.spec["settings"]})
        self.assertEqual(staged["indexed"], 1)
        with self.app.storage.connection() as db:
            row, = db.execute("SELECT market,band FROM facet_index").fetchall()
        self.assertEqual(tuple(row), ("north", "chilled"))

    def test_ingest_updates_inactive_index_without_waiting_for_switch(self):
        self.populate()
        self.call(0, {"version": "v2", "settings": self.spec["next_settings"]})
        self.submit(2, record=self.spec["record"] | {"degrees_low": 2})
        self.call(1, {"version": "v2", "starts": self.day})
        [found] = self.call(13, self.query())["results"]
        self.assertEqual((found["revision"], found["proof"]["band"]), (2, "cold"))

    def test_impossible_alias_is_rejected(self):
        settings = self.spec["settings"] | {"aliases": {"fresh": "unpublished"}}
        with self.assertRaisesRegex(ValueError, "point to a facet"):
            facets.normalize_settings(settings)

    def test_closed_offer_does_not_reappear_after_rollback(self):
        self.set_policy()
        self.submit(record=self.spec["record"] | {"closes": "2026-10-08"})
        self.approve()
        self.set_policy(self.spec["next_settings"], "v2", "2026-10-08")
        self.call(1, {"version": "v1", "starts": self.day, "reason": "rollback"})
        self.assertEqual(self.call(13, self.query())["total"], 0)

    def test_outdated_search_token_cannot_issue_freight_proof(self):
        self.populate()
        [candidate] = self.call(13, self.query())["results"]
        self.approve(2, config=self.spec["control"] | {"slots": 16}, begins=self.day)
        request = self.query(token=candidate["token"], key=self.key, client="ops", client_ref="r01")
        self.assertEqual(self.rejects(409, 16, request), "candidate_stale")

    def test_withdrawal_removes_all_materialized_facets(self):
        self.populate()
        self.call(0, {"version": "v2", "settings": self.spec["next_settings"]})
        self.submit(2, active=False)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("select count(*) from facet_index").fetchone()[0], 0)
            self.assertFalse(tenders.hydrate(tenders.get_head(db, "primary", self.key))["active"])
