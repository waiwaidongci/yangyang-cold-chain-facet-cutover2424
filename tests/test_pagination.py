"""Page through a first search and prove downstream evidence stays anchored."""
from threading import Barrier, Thread

from tests.business_support import RoutedCase


class PageContinuation(RoutedCase):
    def seed_three(self):
        self.set_policy()
        self.submit(key="SOURCE-92", record=self.spec["other_record"] | {"pallets": 13})
        self.approve(key="SOURCE-92")
        self.submit(key="SOURCE-93", record=self.spec["record"] | {"pallets": 14})
        self.approve(key="SOURCE-93")
        self.submit()
        self.approve()

    def conduct(self, **extra):
        return self.call(13, self.query(limit=1) | extra)

    def test_first_page_offers_a_cursor_and_the_next_page_continues(self):
        self.seed_three()
        first = self.conduct()
        self.assertEqual([row["key"] for row in first["results"]], ["SOURCE-92"])
        self.assertEqual(first["total"], 3)
        self.assertIsNotNone(first["next_cursor"])
        second = self.call(13, {"cursor": first["next_cursor"]})
        self.assertEqual([row["key"] for row in second["results"]], ["SOURCE-93"])
        third = self.call(13, {"search": first["search"], "page": 3})
        self.assertEqual([row["key"] for row in third["results"]], [self.key])
        self.assertIsNone(third["next_cursor"])

    def test_new_goods_wait_for_the_next_search(self):
        self.seed_three()
        first = self.conduct()
        self.submit(key="SOURCE-95", revision=1,
                    record=self.spec["record"] | {"pallets": 20})
        self.approve(key="SOURCE-95")
        second = self.call(13, {"cursor": first["next_cursor"]})
        self.assertEqual([row["key"] for row in second["results"]], ["SOURCE-93"])
        fresh = self.conduct()
        collected = []
        page = fresh
        while True:
            collected.extend(row["key"] for row in page["results"])
            if page["next_cursor"] is None:
                break
            page = self.call(13, {"cursor": page["next_cursor"]})
        self.assertIn("SOURCE-95", collected)
        self.assertNotIn("SOURCE-95", [row["key"] for row in second["results"]])

    def test_ineligible_goods_are_skipped_and_later_goods_fill_the_page(self):
        self.seed_three()
        first = self.conduct()
        self.submit(key="SOURCE-92", revision=2, active=False)
        second = self.call(13, {"cursor": first["next_cursor"]})
        self.assertEqual([row["key"] for row in second["results"]], ["SOURCE-93"])
        third = self.call(13, {"search": first["search"], "page": 3})
        self.assertEqual([row["key"] for row in third["results"]], [self.key])

    def test_retry_marks_invalid_goods_without_changing_the_page(self):
        self.seed_three()
        first = self.conduct()
        second = self.call(13, {"cursor": first["next_cursor"]})
        before = second["results"]
        self.submit(key="SOURCE-93", revision=2, active=False)
        retry = self.call(13, {"cursor": first["next_cursor"]})
        self.assertEqual([row["key"] for row in retry["results"]],
                         [row["key"] for row in before])
        self.assertEqual([row["status"] for row in retry["results"]], ["invalid"])
        self.assertEqual(retry["results"][0]["reason"], "source_inactive")
        self.assertEqual(retry["invalid_on_page"], 1)

    def test_concurrent_same_page_uses_first_generated_page(self):
        self.seed_three()
        first = self.conduct()
        barrier = Barrier(4)
        results = []

        def pull():
            barrier.wait()
            results.append(self.app.dispatch("search-tenders", {"cursor": first["next_cursor"]})[0])

        threads = [Thread(target=pull) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 4)
        self.assertEqual({tuple(row["key"] for row in value["results"]) for value in results},
                         {("SOURCE-93",)})
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM search_page").fetchone()[0], 2)

    def test_resume_by_criteria_reuses_the_freshest_first_search(self):
        self.seed_three()
        first = self.conduct()
        second = self.call(13, self.query(page=2))
        self.assertEqual([row["key"] for row in second["results"]], ["SOURCE-93"])
        self.assertEqual(second["search"], first["search"])

    def test_resume_requires_a_matching_first_search(self):
        self.seed_three()
        self.conduct()
        other = {"day": self.day,
                 "criteria": self.spec["criteria"] | {"pallets": 13}}
        self.assertEqual(self.rejects(404, 13, other | {"page": 2}), "search_unknown")

    def test_page_belongs_to_its_own_search_channel(self):
        self.seed_three()
        first = self.conduct()
        self.assertEqual(self.rejects(404, 13, {"search": "0" * 32, "page": 2}),
                         "search_unknown")
        self.assertEqual(self.rejects(404, 13, {"cursor": first["next_cursor"],
                                                "channel": "east"}), "search_unknown")
        self.assertEqual(self.rejects(409, 13, {"search": first["search"], "page": 3}),
                         "page_out_of_order")


class PageEvidence(RoutedCase):
    def seed(self):
        self.set_policy()
        self.submit()
        self.approve()

    def search_page(self):
        return self.call(13, self.query(limit=1))

    def sign(self, page, **extra):
        data = self.query(key=self.key, client="operator", client_ref="request-001")
        data |= {"cursor": page["cursor"], "token": page["results"][0]["token"]} | extra
        return self.call(16, data | self.spec["delivery_option"])

    def test_downstream_signs_with_the_basis_from_the_original_page(self):
        self.seed()
        page = self.search_page()
        issued = self.sign(page)
        self.assertEqual(issued["status"], "issued")
        self.assertEqual(issued["key"], self.key)
        self.assertEqual(issued["result"]["versions"]["revision"], 1)

    def test_reported_manifest_invalidates_the_old_basis(self):
        self.seed()
        page = self.search_page()
        old_token = page["results"][0]["token"]
        self.submit(2, record=self.spec["record"] | {"pallets": 16})
        request = self.query(key=self.key, client="operator", client_ref="request-002")
        request |= {"cursor": page["cursor"], "token": old_token}
        self.assertEqual(self.rejects(409, 16, request | self.spec["delivery_option"]),
                         "basis_stale")
        refreshed = self.call(13, {"cursor": page["cursor"]})
        self.assertEqual(refreshed["results"][0]["status"], "valid")
        self.assertNotEqual(refreshed["results"][0]["token"], old_token)
        request["token"] = refreshed["results"][0]["token"]
        issued = self.call(16, request | self.spec["delivery_option"])
        self.assertEqual(issued["status"], "issued")
        self.assertEqual(issued["result"]["versions"]["revision"], 2)

    def test_withdrawn_goods_leave_no_basis_to_sign(self):
        self.seed()
        page = self.search_page()
        self.submit(2, active=False)
        refreshed = self.call(13, {"cursor": page["cursor"]})
        self.assertEqual(refreshed["results"][0]["status"], "invalid")
        request = self.query(key=self.key, client="operator", client_ref="request-003")
        request |= {"cursor": page["cursor"], "token": page["results"][0]["token"]}
        self.assertEqual(self.rejects(409, 16, request | self.spec["delivery_option"]),
                         "basis_stale")

    def test_page_must_match_the_downstream_criteria(self):
        self.seed()
        page = self.search_page()
        request = self.query(key=self.key, client="operator", client_ref="request-004")
        request["criteria"] = request["criteria"] | {"pallets": 14}
        request |= {"cursor": page["cursor"], "token": page["results"][0]["token"]}
        self.assertEqual(self.rejects(409, 16, request | self.spec["delivery_option"]),
                         "page_mismatch")

    def test_receipt_status_rechecks_the_page_basis(self):
        self.seed()
        page = self.search_page()
        receipt = self.sign(page)["receipt"]
        self.submit(2, record=self.spec["record"] | {"pallets": 16})
        checked = self.call(17, {"receipt": receipt, "day": self.day})
        self.assertEqual(checked["status"], "stale")
