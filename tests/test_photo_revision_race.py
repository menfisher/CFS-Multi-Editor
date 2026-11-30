"""A photo uploaded on the phone must survive a higher edit count on the other copy."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import get_connection, initialize_database, set_request_db_path, set_request_uploads_dir
from app.services import google_sync_service as gss

PHOTO_PATH = "/static/uploads/contact_photos/contact_11593_photo.jpg"
PHONE_PHOTO_BYTES = b"\xff\xd8\xff phone photo"


class PhotoRevisionRaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        set_request_db_path(root / "app.sqlite3")
        set_request_uploads_dir(root / "uploads")
        initialize_database()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO contacts (
                  id, family_name, given_name, google_contact_id, shared_drive_revision,
                  photo, photo_drive_file_id, photo_sync_revision
                ) VALUES (11593, 'Foster', 'Katie', 'people/c1', 4,
                          'https://lh3.googleusercontent.com/old=s100', '', 0)
                """
            )
            conn.commit()

    def tearDown(self) -> None:
        set_request_db_path(None)
        set_request_uploads_dir(None)
        self._tmpdir.cleanup()

    def _give_local_phone_photo(self, *, needs_export: int = 0, drive_id: str = "drive-photo") -> None:
        gss.get_contact_photo_storage_dir().mkdir(parents=True, exist_ok=True)
        (gss.get_contact_photo_storage_dir() / "contact_11593_photo.jpg").write_bytes(PHONE_PHOTO_BYTES)
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE contacts
                SET photo = ?, photo_drive_file_id = ?, photo_sync_revision = 1, photo_needs_export = ?
                WHERE id = 11593
                """,
                (PHOTO_PATH, drive_id, needs_export),
            )
            conn.commit()

    def _row(self) -> dict:
        with get_connection() as conn:
            return dict(conn.execute("SELECT * FROM contacts WHERE id = 11593").fetchone())

    def test_manifest_entries_carry_photo_revision(self) -> None:
        self._give_local_phone_photo()
        with get_connection() as conn:
            payload = gss._shared_contacts_manifest_payload(conn)
        entry = next(item for item in payload["contacts"] if item["id"] == 11593)
        self.assertEqual(entry["photo_sync_revision"], 1)
        self.assertEqual(entry["photo_drive_file_id"], "drive-photo")

    def test_local_photo_newer_uses_photo_revision_not_contact_revision(self) -> None:
        self._give_local_phone_photo()
        local = self._row()
        self.assertTrue(gss._local_photo_is_newer_than_remote(local, {"photo_sync_revision": 0}))
        self.assertFalse(gss._local_photo_is_newer_than_remote(local, {"photo_sync_revision": 1}))

    def test_pending_unsent_photo_counts_as_newer(self) -> None:
        self._give_local_phone_photo(needs_export=1, drive_id="")
        self.assertTrue(gss._local_photo_is_newer_than_remote(self._row(), {"photo_sync_revision": 0}))

    def test_apply_app_fields_keeps_newer_local_photo_and_queues_export(self) -> None:
        self._give_local_phone_photo()
        local = self._row()
        remote = {"google_contact_id": "people/c1", "photo": "https://lh3/x", "photo_sync_revision": 0}
        self.assertTrue(gss._shared_contact_app_fields_stale(local, remote, 4))
        self.assertTrue(gss._apply_shared_contact_app_fields(local, remote, 5, access_token="t"))
        row = self._row()
        self.assertEqual(row["photo"], PHOTO_PATH)
        self.assertEqual(row["photo_drive_file_id"], "drive-photo")
        self.assertEqual(row["photo_sync_revision"], 1)
        self.assertEqual(row["photo_needs_export"], 1)
        self.assertEqual(row["shared_drive_needs_export"], 1)
        self.assertEqual(row["shared_drive_revision"], 6)

    def test_apply_app_fields_does_not_replace_newer_local_photo_with_older_drive_photo(self) -> None:
        self._give_local_phone_photo()
        local = self._row()
        remote = {
            "google_contact_id": "people/c1",
            "photo": "/static/uploads/contact_photos/old.jpg",
            "photo_drive_file_id": "old-drive",
            "photo_sync_revision": 0,
        }
        with patch.object(gss, "_drive_load_file_content") as download:
            gss._apply_shared_contact_app_fields(local, remote, 5, access_token="t")
        download.assert_not_called()
        self.assertEqual(self._row()["photo_drive_file_id"], "drive-photo")

    def test_merge_keeps_newer_local_photo_when_drive_record_has_older_photo(self) -> None:
        self._give_local_phone_photo()
        with get_connection() as conn:
            payload = gss._build_shared_contact_record_payload(conn, 11593)
            payload["contact"].update(
                {
                    "shared_drive_revision": 5,
                    "photo": "https://lh3.googleusercontent.com/old=s100",
                    "photo_drive_file_id": "",
                    "photo_sync_revision": 0,
                }
            )
            gss._merge_shared_contact_record_from_drive(conn, payload)
            conn.commit()
        row = self._row()
        self.assertEqual(row["photo"], PHOTO_PATH)
        self.assertEqual(row["photo_drive_file_id"], "drive-photo")
        self.assertEqual(row["photo_needs_export"], 1)
        self.assertEqual(row["shared_drive_needs_export"], 1)
        self.assertEqual(row["shared_drive_revision"], 6)

    def test_photo_ahead_items_only_for_higher_photo_revision_without_pending_export(self) -> None:
        remote = [{"id": 11593, "photo_sync_revision": 2, "photo_drive_file_id": "drive-new"}]
        with get_connection() as conn:
            self.assertEqual(len(gss._drive_photo_ahead_manifest_items(conn, remote, skip_ids=set())), 1)
            self.assertEqual(gss._drive_photo_ahead_manifest_items(conn, remote, skip_ids={11593}), [])
            conn.execute("UPDATE contacts SET photo_needs_export = 1 WHERE id = 11593")
            conn.commit()
            self.assertEqual(gss._drive_photo_ahead_manifest_items(conn, remote, skip_ids=set()), [])

    def test_adopt_drive_photo_ahead_takes_only_the_photo(self) -> None:
        item = {"id": 11593, "file_name": "contact_11593.json", "photo_sync_revision": 1, "photo_drive_file_id": "drive-photo"}
        record = {
            "contact": {
                "google_contact_id": "people/c1",
                "family_name": "Changed Elsewhere",
                "photo": PHOTO_PATH,
                "photo_drive_file_id": "drive-photo",
                "photo_sync_revision": 1,
            }
        }
        with (
            patch.object(gss, "_drive_children_by_name", return_value={"contact_11593.json": {"id": "rec1"}}),
            patch.object(gss, "_drive_load_json_file_content", return_value=record),
            patch.object(gss, "_drive_load_file_content", return_value=PHONE_PHOTO_BYTES),
        ):
            adopted = gss._adopt_drive_photos_ahead("t", {"contact_records_folder_id": "f"}, [item])
        self.assertEqual(adopted, 1)
        row = self._row()
        self.assertEqual(row["photo"], PHOTO_PATH)
        self.assertEqual(row["photo_drive_file_id"], "drive-photo")
        self.assertEqual(row["photo_sync_revision"], 1)
        self.assertEqual(row["photo_needs_export"], 0)
        self.assertEqual(row["family_name"], "Foster")
        self.assertEqual(row["shared_drive_revision"], 4)
        self.assertEqual((gss.get_contact_photo_storage_dir() / "contact_11593_photo.jpg").read_bytes(), PHONE_PHOTO_BYTES)

    def test_adopt_skips_photo_with_mismatched_google_contact(self) -> None:
        item = {"id": 11593, "file_name": "contact_11593.json", "photo_sync_revision": 1, "photo_drive_file_id": "d"}
        record = {
            "contact": {
                "google_contact_id": "people/other",
                "photo": PHOTO_PATH,
                "photo_drive_file_id": "d",
                "photo_sync_revision": 1,
            }
        }
        with (
            patch.object(gss, "_drive_children_by_name", return_value={"contact_11593.json": {"id": "rec1"}}),
            patch.object(gss, "_drive_load_json_file_content", return_value=record),
            patch.object(gss, "_drive_load_file_content", return_value=b"x"),
        ):
            adopted = gss._adopt_drive_photos_ahead("t", {"contact_records_folder_id": "f"}, [item])
        self.assertEqual(adopted, 0)
        self.assertEqual(self._row()["photo_drive_file_id"], "")


if __name__ == "__main__":
    unittest.main()
