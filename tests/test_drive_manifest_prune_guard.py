import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from app.services import google_sync_service as gss
from app.services.google_sync_service import (
    _drive_manifest_has_foreign_id_space,
    _drive_manifest_should_preserve_local_contacts,
)


class DriveManifestPruneGuardTests(unittest.TestCase):
    def test_keeps_local_when_drive_is_empty(self) -> None:
        self.assertTrue(_drive_manifest_should_preserve_local_contacts(730, 0))

    def test_keeps_local_when_drive_is_much_smaller(self) -> None:
        self.assertTrue(_drive_manifest_should_preserve_local_contacts(730, 10))

    def test_allows_normal_deletes_on_similar_sized_lists(self) -> None:
        self.assertFalse(_drive_manifest_should_preserve_local_contacts(730, 720))

    def test_does_not_guard_tiny_local_sets(self) -> None:
        self.assertFalse(_drive_manifest_should_preserve_local_contacts(10, 4))

    def test_does_not_guard_when_local_is_empty(self) -> None:
        self.assertFalse(_drive_manifest_should_preserve_local_contacts(0, 10))

    def test_keeps_local_when_drive_ids_do_not_overlap(self) -> None:
        local_ids = set(range(1, 31))
        remote_ids = set(range(9000, 9079))
        self.assertTrue(_drive_manifest_has_foreign_id_space(local_ids, remote_ids))

    def test_allows_import_when_drive_ids_overlap(self) -> None:
        local_ids = set(range(1, 31))
        remote_ids = set(range(20, 50))
        self.assertFalse(_drive_manifest_has_foreign_id_space(local_ids, remote_ids))

    def test_foreign_id_guard_ignores_tiny_local_sets(self) -> None:
        self.assertFalse(_drive_manifest_has_foreign_id_space({1, 2, 3}, {9000, 9001}))


class SmallerDriveManifestImportTests(unittest.TestCase):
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
              photo TEXT NOT NULL DEFAULT '',
              photo_drive_file_id TEXT NOT NULL DEFAULT '',
              photo_sync_revision INTEGER NOT NULL DEFAULT 0,
              shared_drive_revision INTEGER NOT NULL DEFAULT 0,
              shared_drive_needs_export INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE google_sync_state (
              id INTEGER PRIMARY KEY CHECK (id = 1),
              contacts_sync_revision INTEGER NOT NULL DEFAULT 0,
              pending_upload_count INTEGER NOT NULL DEFAULT 0,
              needs_upload_reminder INTEGER NOT NULL DEFAULT 0,
              needs_drive_export INTEGER NOT NULL DEFAULT 0,
              last_sync_error TEXT NOT NULL DEFAULT '',
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO google_sync_state (id, contacts_sync_revision) VALUES (1, 4);
            """
        )
        for contact_id in range(1, 31):
            self.conn.execute(
                """
                INSERT INTO contacts (id, family_name, given_name, shared_drive_revision)
                VALUES (?, ?, ?, 1)
                """,
                (contact_id, f"Family{contact_id}", f"Given{contact_id}"),
            )
        self.conn.commit()

        @contextmanager
        def fake_get_connection():
            yield self.conn

        self.connection_patcher = patch.object(gss, "get_connection", fake_get_connection)
        self.connection_patcher.start()

    def tearDown(self) -> None:
        self.connection_patcher.stop()
        self.conn.close()

    def test_import_does_not_delete_local_contacts_when_drive_list_is_tiny(self) -> None:
        manifest = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": contact_id,
                    "family_name": f"Family{contact_id}",
                    "given_name": f"Given{contact_id}",
                    "shared_drive_revision": 1,
                    "file_name": f"contact_{contact_id}.json",
                }
                for contact_id in range(1, 6)
            ],
            "assignment_options": [],
        }

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_drive_load_json_file_content", return_value=manifest),
            patch.object(gss, "_delete_local_contact_record") as delete_local,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        delete_local.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 30)

    def test_import_skips_tiny_backup_restore(self) -> None:
        payload = {
            "tables": {
                "contacts": [{"id": 1, "family_name": "Only", "given_name": "Ten"}],
            }
        }
        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_drive_load_json_file_content", return_value=payload),
            patch(
                "app.services.backup_service.restore_contacts_backup_payload",
                return_value={},
            ) as restore,
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
            )

        self.assertTrue(result)
        restore.assert_not_called()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 30)

    def test_import_does_not_delete_local_contacts_when_drive_ids_do_not_overlap(self) -> None:
        manifest = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 9000 + contact_id,
                    "family_name": f"Other{contact_id}",
                    "given_name": "Drive",
                    "shared_drive_revision": 6,
                    "file_name": f"contact_{9000 + contact_id}.json",
                }
                for contact_id in range(1, 26)
            ],
            "assignment_options": [],
        }

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_drive_load_json_file_content", return_value=manifest),
            patch.object(gss, "_delete_local_contact_record") as delete_local,
            patch.object(gss, "_store_local_sync_revisions") as store_revisions,
            patch.object(gss, "_drive_children_by_name") as list_files,
            patch.object(gss, "_merge_shared_contact_record_from_drive") as merge_record,
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        delete_local.assert_not_called()
        list_files.assert_not_called()
        merge_record.assert_not_called()
        store_revisions.assert_called_once_with(contacts_sync_revision=5)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0], 30)

    def test_empty_local_restores_full_backup_even_when_revisions_match(self) -> None:
        self.conn.execute("DELETE FROM contacts")
        self.conn.commit()
        v2_manifest = {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": 99,
                    "family_name": "Leftover",
                    "given_name": "Card",
                    "shared_drive_revision": 6,
                    "file_name": "contact_99.json",
                }
            ],
        }
        full_backup = {
            "tables": {
                "contacts": [{"id": 1, "family_name": "Restored", "given_name": "One"}],
            }
        }

        def load_file(_token, file_id):
            if file_id == "full":
                return full_backup
            return v2_manifest

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 5}},
            ),
            patch.object(gss, "_drive_load_json_file_content", side_effect=load_file),
            patch(
                "app.services.backup_service.restore_contacts_backup_payload",
                return_value={"contacts": 1},
            ) as restore,
            patch.object(gss, "_store_local_sync_revisions") as store_revisions,
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={
                    "contacts_current_file_id": "current",
                    "contacts_full_file_id": "full",
                },
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        restore.assert_called_once_with(full_backup, restore_files=False)
        store_revisions.assert_called_once_with(contacts_sync_revision=5)

    def _overlapping_manifest_omitting(self, omitted_ids: set[int]) -> dict:
        return {
            "format": "contactsfreeshare.shared_contacts.v2",
            "contacts": [
                {
                    "id": contact_id,
                    "family_name": f"Family{contact_id}",
                    "given_name": f"Given{contact_id}",
                    "shared_drive_revision": 1,
                    "file_name": f"contact_{contact_id}.json",
                }
                for contact_id in range(1, 31)
                if contact_id not in omitted_ids
            ],
            "assignment_options": [],
        }

    def test_editor_follows_drive_deletes_for_omitted_contacts(self) -> None:
        omitted = {29, 30}
        manifest = self._overlapping_manifest_omitting(omitted)
        marked_ids: list[int] = []

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
            patch.object(gss, "_drive_load_json_file_content", return_value=manifest),
            patch.object(gss, "_delete_local_contact_record") as delete_local,
            patch.object(gss, "mark_contact_for_drive_export", side_effect=marked_ids.append),
            patch.object(gss, "mark_contacts_manifest_for_drive_export") as mark_manifest,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "collapse_stale_identity_duplicate_contacts", return_value=[]),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        self.assertEqual(
            [call.args[1] for call in delete_local.call_args_list],
            [29, 30],
        )
        self.assertEqual(marked_ids, [])
        mark_manifest.assert_not_called()

    def test_non_editor_still_adopts_small_drive_deletes(self) -> None:
        omitted = {29, 30}
        manifest = self._overlapping_manifest_omitting(omitted)

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=False),
            patch.object(gss, "_drive_load_json_file_content", return_value=manifest),
            patch.object(gss, "_delete_local_contact_record") as delete_local,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "collapse_stale_identity_duplicate_contacts", return_value=[]),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        self.assertEqual(
            [call.args[1] for call in delete_local.call_args_list],
            [29, 30],
        )

    def test_does_not_delete_contacts_that_drive_still_lists_under_new_ids(self) -> None:
        self.conn.execute(
            "UPDATE contacts SET family_name = ?, given_name = ? WHERE id = 29",
            ("Bible", "Keith"),
        )
        self.conn.execute(
            "UPDATE contacts SET family_name = ?, given_name = ? WHERE id = 30",
            ("Scarborough", "Matt"),
        )
        self.conn.commit()
        manifest = self._overlapping_manifest_omitting({29, 30})
        manifest["contacts"].extend(
            [
                {
                    "id": 9001,
                    "family_name": "Bible",
                    "given_name": "Keith",
                    "shared_drive_revision": 1,
                    "file_name": "contact_9001.json",
                },
                {
                    "id": 9002,
                    "family_name": "Scarborough",
                    "given_name": "Matt",
                    "shared_drive_revision": 1,
                    "file_name": "contact_9002.json",
                },
            ]
        )

        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=False),
            patch.object(gss, "_drive_load_json_file_content", return_value=manifest),
            patch.object(gss, "_delete_local_contact_record") as delete_local,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "collapse_stale_identity_duplicate_contacts", return_value=[]),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
        ):
            result = gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )

        self.assertTrue(result)
        delete_local.assert_not_called()
        remaining = {
            int(row["id"])
            for row in self.conn.execute("SELECT id FROM contacts").fetchall()
        }
        self.assertIn(29, remaining)
        self.assertIn(30, remaining)
        self.assertNotIn(9001, remaining)
        self.assertNotIn(9002, remaining)


class DriveRenumberedIdDeltaTests(unittest.TestCase):
    def test_matches_bible_and_scarborough_across_id_spaces(self) -> None:
        local_name_by_id = {
            29: ("keith", "bible"),
            30: ("matt", "scarborough"),
            1: ("jane", "doe"),
        }
        remote = [
            {"id": 1, "given_name": "Jane", "family_name": "Doe"},
            {"id": 9001, "given_name": "Keith", "family_name": "Bible"},
            {"id": 9002, "given_name": "Matt", "family_name": "Scarborough"},
        ]
        keep, drop = gss._drive_renumbered_id_delta(local_name_by_id, remote)
        self.assertEqual(keep, {29, 30})
        self.assertEqual(drop, {9001, 9002})

    def test_true_delete_is_not_treated_as_renumbered(self) -> None:
        local_name_by_id = {29: ("keith", "bible"), 30: ("matt", "scarborough")}
        remote = [{"id": 1, "given_name": "Jane", "family_name": "Doe"}]
        keep, drop = gss._drive_renumbered_id_delta(local_name_by_id, remote)
        self.assertEqual(keep, set())
        self.assertEqual(drop, set())


class EditorLockDuringSigninTests(unittest.TestCase):
    def test_editor_lock_counts_during_signin_sync(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "access_role": "editor",
                "editor_mode": "edit",
                "editor_session_id": "session-1",
                "editor_lock_expires_at": "2099-01-01T00:00:00+00:00",
                "signin_sync_in_progress": 1,
            },
        }
        with patch.object(gss, "get_google_sync_summary", return_value=summary):
            self.assertTrue(gss._this_copy_holds_editor_lock())
            self.assertFalse(gss.is_editing_allowed())
            self.assertTrue(gss._keep_drive_ids_not_in_local_for_incremental_export())

    def test_pending_editor_does_not_hold_lock(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "access_role": "editor",
                "editor_mode": "no_edit",
                "pending_editor_name": "Pat",
                "signin_sync_in_progress": 1,
            },
        }
        with patch.object(gss, "get_google_sync_summary", return_value=summary):
            self.assertFalse(gss._this_copy_holds_editor_lock())
            self.assertTrue(gss._keep_drive_ids_not_in_local_for_incremental_export())


if __name__ == "__main__":
    unittest.main()
