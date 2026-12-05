from service.application import Application
from service.domain import release_proofs, workflow
from tests.business_support import RoutedCase


class ReceiptLifecycle(RoutedCase):
    def test_explicit_proof_is_used_in_issued_receipt(self):
        self.populate()
        [candidate] = self.call(13, self.query())["results"]
        issued = self.issue(token=candidate["token"])
        self.assertEqual(issued["status"], "issued")
        self.assertTrue(issued["result"][self.spec["result_field"]])
        self.assertEqual(issued["result"]["versions"]["control_version"], 1)

    def test_detects_source_changed_since_search(self):
        self.populate()
        [candidate] = self.call(13, self.query())["results"]
        self.submit(2, active=False)
        payload = self.query(key=self.key, token=candidate["token"], client="client", client_ref="1")
        self.assertEqual(self.rejects(409, 16, payload), "candidate_stale")

    def test_status_revalidates_under_new_controls(self):
        self.populate()
        issued = self.issue()
        self.approve(2, config=self.spec["block"], begins="2026-10-10")
        checked = self.call(17, {"receipt": issued["receipt"], "day": "2026-10-10"})
        self.assertEqual(checked["status"], "stale")

    def test_customer_reference_cannot_be_reassigned(self):
        self.populate()
        receipt = self.issue()
        repeated = self.issue()
        self.assertEqual(receipt["receipt"], repeated["receipt"])
        payload = self.query(key=self.other, client="operator", client_ref="request-001")
        self.assertEqual(self.rejects(409, 16, payload | self.spec["delivery_option"]), "reference_conflict")

    def test_cancellation_persists_across_app_restart(self):
        self.populate()
        receipt_id = self.issue()["receipt"]
        review = self.call(18, {"receipt": receipt_id})
        self.assertEqual(review["status"], "cancelled")
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS)
        checked = self.call(17, {"receipt": receipt_id, "day": self.day})
        self.assertEqual(checked["status"], "cancelled")

    def test_receipts_are_channel_scoped(self):
        self.populate()
        receipt_id = self.issue()["receipt"]
        with self.app.storage.connection() as db:
            lookup = release_proofs.lookup(db, "primary", receipt_id)
        self.assertEqual(lookup["client"], "operator")
        self.assertEqual(self.rejects(404, 17, {"receipt": receipt_id,
                                               "day": self.day, "channel": "east"}), "receipt_unknown")
