from service.domain import tenders
from tests.business_support import RoutedCase


class SourceAdmission(RoutedCase):
    def test_invalid_revision_does_not_replace_accepted_head(self):
        self.submit()
        malformed = self.submit(2, record=self.spec["dirty_record"])
        self.assertFalse(malformed["admitted"])
        self.assertEqual(self.call(6, {"key": self.key})["source"]["revision"], 1)

    def test_quarantine_counts_repeated_failures(self):
        for _ in range(2):
            self.submit(1, record=self.spec["dirty_record"])
        entries = self.call(8, {"key": self.key})["quarantine"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["hits"], 2)

    def test_accepts_corrected_upload_at_quarantined_revision(self):
        self.submit(2, record=self.spec["dirty_record"])
        current = self.submit(2)
        self.assertTrue(current["admitted"])
        self.assertEqual(current["source"]["revision"], 2)
        self.assertEqual(len(self.call(8, {"key": self.key})["quarantine"]), 1)

    def test_revision_replay_and_tombstone(self):
        original = self.submit()["source"]
        self.submit(2, active=False)
        replay = self.submit()
        self.assertTrue(replay["replayed_revision"])
        self.assertEqual(replay["source"], original)
        revisions = self.call(7, {"key": self.key})["revisions"]
        self.assertEqual([entry["active"] for entry in revisions], [False, True])

    def test_rejects_boolean_revision_number(self):
        with self.assertRaises(ValueError):
            tenders.revision_of(True)

    def test_revision_content_cannot_be_overwritten(self):
        self.submit()
        code = self.rejects(409, 5, {"key": self.key, "revision": 1,
                                     "data": self.spec["other_record"]})
        self.assertEqual(code, "revision_stale")

    def test_unknown_withdrawal_visible_in_quarantine(self):
        rejected = self.submit(active=False)
        self.assertFalse(rejected["admitted"])
        with self.app.storage.connection() as db:
            self.assertEqual(tenders.active_records(db, "primary"), [])
