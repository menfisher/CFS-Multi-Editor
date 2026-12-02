import sqlite3
import unittest

from app.services.google_sync_service import (
    _adopt_mtg_home_elder_flags_from_manifest,
    _coalesce_mtg_home_elder_flag,
    _manifest_missing_mtg_home_elder_field,
    _shared_contact_app_fields_stale,
)


class SharedContactAppFieldsStaleTests(unittest.TestCase):
    def test_missing_local_mtg_with_remote_value_is_stale(self) -> None:
        local_row = {"shared_drive_revision": 5, "mtg_home_elder_flag": "", "birthday": ""}
        remote_row = {"mtg_home_elder_flag": "1", "birthday": ""}
        self.assertTrue(_shared_contact_app_fields_stale(local_row, remote_row, 5))

    def test_matching_fields_and_revision_are_fresh(self) -> None:
        local_row = {
            "shared_drive_revision": 5,
            "mtg_home_elder_flag": "1",
            "birthday": "1990-01-01",
            "photo": "",
            "photo_drive_file_id": "",
            "photo_sync_revision": 0,
        }
        remote_row = {
            "mtg_home_elder_flag": "1",
            "birthday": "1990-01-01",
            "photo": "",
            "photo_drive_file_id": "",
            "photo_sync_revision": 0,
        }
        self.assertFalse(_shared_contact_app_fields_stale(local_row, remote_row, 5))

    def test_local_mtg_is_not_stale_when_remote_is_blank(self) -> None:
        local_row = {
            "shared_drive_revision": 5,
            "mtg_home_elder_flag": "1",
            "birthday": "",
            "photo": "",
            "photo_drive_file_id": "",
            "photo_sync_revision": 0,
        }
        remote_row = {
            "mtg_home_elder_flag": "",
            "birthday": "",
            "photo": "",
            "photo_drive_file_id": "",
            "photo_sync_revision": 0,
        }
        self.assertFalse(_shared_contact_app_fields_stale(local_row, remote_row, 5))

    def test_different_nonblank_remote_mtg_is_stale(self) -> None:
        local_row = {"shared_drive_revision": 5, "mtg_home_elder_flag": "1", "birthday": ""}
        remote_row = {"mtg_home_elder_flag": "2", "birthday": ""}
        self.assertTrue(_shared_contact_app_fields_stale(local_row, remote_row, 5))


class AdoptMtgHomeElderFlagsFromManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE contacts (
              id INTEGER PRIMARY KEY,
              family_name TEXT NOT NULL DEFAULT '',
              given_name TEXT NOT NULL DEFAULT '',
              google_contact_id TEXT NOT NULL DEFAULT '',
              mtg_home_elder_flag TEXT NOT NULL DEFAULT '',
              mtg_home_elder_cleared_at TEXT NOT NULL DEFAULT ''
            );
            INSERT INTO contacts (id, family_name, given_name, google_contact_id)
            VALUES (14682, 'Graham', 'Mark', 'people/c1');
            """
        )

    def tearDown(self) -> None:
        self.conn.close()

    def test_applies_drive_list_code_when_local_is_blank(self) -> None:
        updated = _adopt_mtg_home_elder_flags_from_manifest(
            self.conn,
            [{"id": 14682, "family_name": "Graham", "given_name": "Mark", "mtg_home_elder_flag": "1"}],
        )
        flag = self.conn.execute(
            "SELECT mtg_home_elder_flag FROM contacts WHERE id = 14682"
        ).fetchone()["mtg_home_elder_flag"]
        self.assertEqual(updated, 1)
        self.assertEqual(flag, "1")

    def test_skips_old_drive_list_entries_without_the_field(self) -> None:
        updated = _adopt_mtg_home_elder_flags_from_manifest(
            self.conn,
            [{"id": 14682, "family_name": "Graham", "given_name": "Mark"}],
        )
        flag = self.conn.execute(
            "SELECT mtg_home_elder_flag FROM contacts WHERE id = 14682"
        ).fetchone()["mtg_home_elder_flag"]
        self.assertEqual(updated, 0)
        self.assertEqual(flag, "")

    def test_keeps_local_code_when_drive_list_is_blank_without_a_clear(self) -> None:
        self.conn.execute("UPDATE contacts SET mtg_home_elder_flag = '1' WHERE id = 14682")
        updated = _adopt_mtg_home_elder_flags_from_manifest(
            self.conn,
            [{"id": 14682, "mtg_home_elder_flag": "", "mtg_home_elder_cleared_at": ""}],
        )
        flag = self.conn.execute(
            "SELECT mtg_home_elder_flag FROM contacts WHERE id = 14682"
        ).fetchone()["mtg_home_elder_flag"]
        self.assertEqual(updated, 0)
        self.assertEqual(flag, "1")

    def test_missing_field_helper_detects_old_lists(self) -> None:
        self.assertTrue(
            _manifest_missing_mtg_home_elder_field(
                {
                    "format": "contactsfreeshare.shared_contacts.v2",
                    "contacts": [{"id": 1, "family_name": "Graham", "given_name": "Mark"}],
                }
            )
        )
        self.assertFalse(
            _manifest_missing_mtg_home_elder_field(
                {
                    "format": "contactsfreeshare.shared_contacts.v2",
                    "contacts": [{"id": 1, "mtg_home_elder_flag": "1"}],
                }
            )
        )


class CoalesceMtgHomeElderFlagTests(unittest.TestCase):
    def test_blank_remote_keeps_local(self) -> None:
        self.assertEqual(_coalesce_mtg_home_elder_flag("1", ""), "1")
        self.assertEqual(_coalesce_mtg_home_elder_flag("2", None), "2")

    def test_nonblank_remote_wins(self) -> None:
        self.assertEqual(_coalesce_mtg_home_elder_flag("1", "2"), "2")
        self.assertEqual(_coalesce_mtg_home_elder_flag("", "1"), "1")

    def test_both_blank_stays_blank(self) -> None:
        self.assertEqual(_coalesce_mtg_home_elder_flag("", ""), "")


if __name__ == "__main__":
    unittest.main()
