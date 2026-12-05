from service.domain import facets
from tests.business_support import RoutedCase


class PolicyChanges(RoutedCase):
    def test_reports_effective_boundary(self):
        self.set_policy()
        self.set_policy(self.spec["next_settings"], "v2", "2026-10-10")
        earlier = self.call(2, {"day": "2026-10-09"})
        later = self.call(2, {"day": "2026-10-10"})
        self.assertEqual((earlier["version"], later["version"]), ("v1", "v2"))
        self.assertNotEqual(earlier["digest"], later["digest"])

    def test_refuses_rewrite_of_published_version(self):
        self.set_policy()
        code = self.rejects(409, 0, {"version": "v1", "settings": self.spec["next_settings"]})
        self.assertEqual(code, "version_immutable")

    def test_rollback_is_another_activation(self):
        first = self.set_policy()
        self.set_policy(self.spec["next_settings"], "v2", "2026-10-10")
        rollback = self.call(1, {"version": "v1", "starts": "2026-10-11", "reason": "rollback"})
        self.assertEqual(rollback["digest"], first["digest"])
        self.assertGreater(rollback["activation"], first["activation"])
        changes = self.call(3, {"from": "2026-10-10"})["activation_history"]
        self.assertEqual([change["reason"] for change in changes], ["scheduled", "rollback"])

    def test_requires_canonical_calendar_date(self):
        for bad in ("20261009", "2026-02-30", "2026-1-02", None):
            with self.subTest(day=bad), self.assertRaises(ValueError):
                facets.day_of(bad)

    def test_channels_are_independent(self):
        self.set_policy(channel="east")
        self.assertEqual(self.call(2, {"day": self.day, "channel": "east"})["channel"], "east")
        self.assertEqual(self.rejects(409, 2, {"day": self.day}), "policy_inactive")

    def test_settings_diff_shows_changed_values(self):
        self.set_policy()
        self.set_policy(self.spec["next_settings"], "v2", "2026-10-10")
        difference = self.call(4, {"from": "v1", "to": "v2"})["changes"]
        self.assertTrue(difference)
        for field, delta in difference.items():
            self.assertNotEqual(delta["before"], delta["after"], field)

    def test_replayed_activation_trims_reason_consistently(self):
        self.call(0, {"version": "v1", "settings": self.spec["settings"]})
        cfg = {"version": "v1", "starts": "2026-10-02", "reason": " reviewed "}
        self.assertEqual(self.call(1, cfg), self.call(1, cfg))
