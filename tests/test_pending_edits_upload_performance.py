import sqlite3
import unittest
from unittest.mock import patch

from app.services.google_sync_service import (
    _drive_manifest_membership_delta,
    _patch_shared_contacts_manifest,
    _patch_uploaded_contacts_into_existing_manifest,
    _replace_shared_contacts_manifest_from_local,
)


class PendingEditsUploadPerformanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE contacts (
              id INTEGER PRIMARY KEY,
              shared_drive_revision INTEGER NOT NULL DEFAULT 0,
              status TEXT,
              family_name TEXT,
              given_name TEXT
            );
            CREATE TABLE contact_assignment_options (
              id INTEGER PRIMARY KEY,
              kind TEXT,
              value TEXT
            );
            INSERT INTO contacts (id, shared_drive_revision, family_name, given_name, status)
            VALUES (1, 3, 'Smith', 'John', ''), (2, 1, 'Doe', 'Jane', '');
            """
        )

    def tearDown(self) -> None:
        self.conn.close()

    def test_patch_shared_contacts_manifest_updates_only_changed_contacts(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 1,
                    "shared_drive_revision": 2,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_1.json",
                },
                {
                    "id": 2,
                    "shared_drive_revision": 1,
                    "status": "",
                    "family_name": "Doe",
                    "given_name": "Jane",
                    "file_name": "contact_2.json",
                },
            ],
        }

        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value=None,
        ):
            patched = _patch_shared_contacts_manifest(existing, self.conn, [1])

        self.assertEqual(len(patched["contacts"]), 2)
        self.assertEqual(patched["contacts"][0]["shared_drive_revision"], 3)
        self.assertEqual(patched["contacts"][1]["shared_drive_revision"], 1)

    def test_replace_drops_drive_ids_that_are_not_in_cfs(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 1,
                    "shared_drive_revision": 3,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_1.json",
                },
                {
                    "id": 9000,
                    "shared_drive_revision": 6,
                    "status": "",
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "file_name": "contact_9000.json",
                },
            ],
        }

        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value=None,
        ):
            replaced = _replace_shared_contacts_manifest_from_local(
                self.conn,
                existing_manifest=existing,
                refreshed_contact_ids=[1],
            )

        ids = [item["id"] for item in replaced["contacts"]]
        self.assertEqual(ids, [1, 2])
        self.assertNotIn(9000, ids)

    def test_replace_keeps_drive_ids_this_copy_does_not_have(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 1,
                    "shared_drive_revision": 3,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_1.json",
                },
                {
                    "id": 9000,
                    "shared_drive_revision": 6,
                    "status": "",
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "file_name": "contact_9000.json",
                },
            ],
        }

        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value=None,
        ):
            replaced = _replace_shared_contacts_manifest_from_local(
                self.conn,
                existing_manifest=existing,
                refreshed_contact_ids=[1],
                keep_drive_ids_not_in_local=True,
            )

        ids = [item["id"] for item in replaced["contacts"]]
        self.assertEqual(ids, [1, 2, 9000])

    def test_incremental_patch_updates_one_drive_entry_without_dropping_others(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 1,
                    "shared_drive_revision": 2,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_1.json",
                },
                {
                    "id": 9000,
                    "shared_drive_revision": 6,
                    "status": "",
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "file_name": "contact_9000.json",
                },
            ],
        }
        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value={"content_digest": "abc"},
        ):
            patched = _patch_uploaded_contacts_into_existing_manifest(
                self.conn,
                existing,
                [1],
                drop_drive_ids_not_in_local=False,
            )
        by_id = {item["id"]: item for item in patched["contacts"]}
        self.assertEqual(set(by_id), {1, 9000})
        self.assertEqual(by_id[1]["shared_drive_revision"], 3)
        self.assertEqual(by_id[9000]["family_name"], "Leftover")

    def test_incremental_patch_drops_same_name_leftover_but_keeps_other_extras(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 1,
                    "shared_drive_revision": 2,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_1.json",
                },
                {
                    "id": 9000,
                    "shared_drive_revision": 6,
                    "status": "",
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "file_name": "contact_9000.json",
                },
                {
                    "id": 9001,
                    "shared_drive_revision": 1,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_9001.json",
                },
            ],
        }
        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value={"content_digest": "abc"},
        ):
            patched = _patch_uploaded_contacts_into_existing_manifest(
                self.conn,
                existing,
                [1],
                drop_drive_ids_not_in_local=False,
            )
        by_id = {item["id"]: item for item in patched["contacts"]}
        self.assertEqual(set(by_id), {1, 9000})
        self.assertNotIn(9001, by_id)

    def test_phone_patch_keeps_desktop_id_when_phone_holds_old_id_for_same_person(self) -> None:
        """Phone has the old ID; the desktop's renumbered card on Drive must survive."""
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {"id": 1, "shared_drive_revision": 2, "status": "", "family_name": "Smith",
                 "given_name": "John", "file_name": "contact_1.json"},
                {"id": 9001, "shared_drive_revision": 1, "status": "", "family_name": "Smith",
                 "given_name": "John", "file_name": "contact_9001.json"},
            ],
        }
        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value={"content_digest": "abc"},
        ):
            patched = _patch_uploaded_contacts_into_existing_manifest(
                self.conn,
                existing,
                [1],
                drop_drive_ids_not_in_local=False,
                drop_same_name_leftovers=False,
            )
            replaced = _replace_shared_contacts_manifest_from_local(
                self.conn,
                existing_manifest=existing,
                refreshed_contact_ids=[1],
                keep_drive_ids_not_in_local=True,
                drop_same_name_leftovers=False,
            )
        self.assertEqual({item["id"] for item in patched["contacts"]}, {1, 9001})
        self.assertIn(9001, {item["id"] for item in replaced["contacts"]})

    def test_only_desktop_editor_may_drop_same_name_leftovers(self) -> None:
        from app.services import google_sync_service as gss

        with patch.object(gss, "_is_mobile_data_root", return_value=True):
            self.assertFalse(gss._may_drop_same_name_drive_leftovers())
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=False),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=False),
        ):
            self.assertFalse(gss._may_drop_same_name_drive_leftovers())
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=False),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
        ):
            self.assertTrue(gss._may_drop_same_name_drive_leftovers())

    def test_keep_local_manifest_drops_same_name_drive_leftover(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 9001,
                    "shared_drive_revision": 1,
                    "status": "",
                    "family_name": "Smith",
                    "given_name": "John",
                    "file_name": "contact_9001.json",
                },
                {
                    "id": 9000,
                    "shared_drive_revision": 6,
                    "status": "",
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "file_name": "contact_9000.json",
                },
            ],
        }
        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value=None,
        ):
            replaced = _replace_shared_contacts_manifest_from_local(
                self.conn,
                existing_manifest=existing,
                keep_drive_ids_not_in_local=True,
            )
        ids = [item["id"] for item in replaced["contacts"]]
        self.assertEqual(ids, [1, 2, 9000])
        self.assertNotIn(9001, ids)

    def test_incremental_patch_can_drop_drive_ids_not_in_local(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {"id": 1, "file_name": "contact_1.json"},
                {"id": 9000, "file_name": "contact_9000.json"},
            ],
        }
        with patch(
            "app.services.google_sync_service._build_shared_contact_record_payload",
            return_value=None,
        ):
            patched = _patch_uploaded_contacts_into_existing_manifest(
                self.conn,
                existing,
                [1],
                drop_drive_ids_not_in_local=True,
            )
        self.assertEqual([item["id"] for item in patched["contacts"]], [1])

    def test_membership_delta_finds_missing_and_leftover_ids(self) -> None:
        existing = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {"id": 9000, "file_name": "contact_9000.json"},
                {"id": 1, "file_name": "contact_1.json"},
            ],
        }
        missing, leftovers = _drive_manifest_membership_delta(self.conn, existing)
        self.assertEqual(missing, [2])
        self.assertEqual(leftovers, [9000])


if __name__ == "__main__":
    unittest.main()
