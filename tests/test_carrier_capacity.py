from service.domain import carrier_capacity
from tests.business_support import RoutedCase


class AvailabilityControls(RoutedCase):
    def test_live_snapshot_uses_effective_date(self):
        self.submit()
        self.approve()
        self.approve(2, config=self.spec["block"], begins="2026-10-10")
        with self.app.storage.connection() as db:
            past = carrier_capacity.snapshot(db, "primary", self.key, self.day)
            now = carrier_capacity.snapshot(db, "primary", self.key, "2026-10-10")
        self.assertEqual((past["control_version"], now["control_version"]), (1, 2))
        self.assertNotEqual(past["control_digest"], now["control_digest"])

    def test_reports_missing_control_without_guessing(self):
        self.submit()
        result = self.call(12, {"day": self.day, "keys": [self.key, self.key, "OTHER"]})
        self.assertEqual(result["missing"], ["OTHER", self.key])
        self.assertEqual(len(result["controls"]), 2)

    def test_cannot_approve_unknown_source(self):
        code = self.rejects(404, 9, {"key": self.key, "version": 1,
                                    "starts": self.day, "config": self.spec["control"]})
        self.assertEqual(code, "source_unknown")

    def test_control_versions_and_activation_dates_increase(self):
        self.submit()
        self.approve(2)
        for version, day in ((1, "2026-10-03"), (3, "2026-10-02")):
            with self.subTest(version=version):
                code = self.rejects(409, 9, {"key": self.key, "version": version,
                                            "starts": day, "config": self.spec["block"]})
                self.assertEqual(code, "control_out_of_order")

    def test_control_reuse_with_mutation_is_rejected(self):
        self.submit()
        self.approve()
        code = self.rejects(409, 9, {"key": self.key, "version": 1,
                                    "starts": "2026-10-02", "config": self.spec["block"]})
        self.assertEqual(code, "control_immutable")

    def test_repeated_version_keeps_single_history_record(self):
        self.submit()
        first, again = self.approve(), self.approve()
        self.assertEqual(first, again)
        entries = self.call(11, {"key": self.key})["control_history"]
        self.assertEqual([entry["version"] for entry in entries], [1])
