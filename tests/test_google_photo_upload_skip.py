import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import get_connection, initialize_database, set_request_db_path
from app.services import google_sync_service as gss
from app.services.contact_service import (
    _build_contact_update_payload,
    _next_photo_sync_fields,
    get_contact_detail,
    update_contact,
)
from app.services.google_sync_service import ensure_google_sync_records


class GooglePhotoUploadSkipTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()
        ensure_google_sync_records()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def _insert_contact(self, **values) -> int:
        with get_connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO contacts (
                    family_name, given_name, google_contact_id, photo, photo_needs_export
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    values.get("family_name", "Doe"),
                    values.get("given_name", "Jane"),
                    values.get("google_contact_id", "people/1"),
                    values.get("photo", "/static/uploads/contact_photos/jane.jpg"),
                    int(values.get("photo_needs_export", 0)),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def _google_person(self) -> dict:
        return {
            "resourceName": "people/1",
            "etag": "etag-1",
            "metadata": {"sources": [{"type": "CONTACT", "id": "src-1", "etag": "etag-1"}]},
        }

    def _run_upsert(self, contact_id: int) -> tuple:
        person = self._google_person()
        with get_connection() as conn:
            with (
                patch.object(gss, "_fetch_google_person", return_value=person),
                patch.object(gss, "_api_json_request", return_value=person) as api_request,
                patch.object(gss, "_sync_google_contact_groups"),
                patch.object(gss, "_local_contact_photo_bytes", return_value=b"jpeg-bytes") as photo_bytes,
                patch.object(gss, "_update_google_contact_photo") as update_photo,
                patch.object(gss, "_delete_google_contact_photo") as delete_photo,
            ):
                gss._process_upsert_queue_entry(
                    conn,
                    "token",
                    {"contact_id": contact_id, "payload_json": "{}"},
                    {},
                    {},
                    group_sync_batch={},
                )
        return api_request, photo_bytes, update_photo, delete_photo

    def test_field_edit_does_not_reupload_unchanged_photo(self) -> None:
        contact_id = self._insert_contact(photo_needs_export=0)
        _api, photo_bytes, update_photo, delete_photo = self._run_upsert(contact_id)
        photo_bytes.assert_not_called()
        update_photo.assert_not_called()
        delete_photo.assert_not_called()

    def test_field_edit_does_not_delete_google_photo_when_local_photo_is_empty(self) -> None:
        contact_id = self._insert_contact(photo="", photo_needs_export=0)
        _api, photo_bytes, update_photo, delete_photo = self._run_upsert(contact_id)
        photo_bytes.assert_not_called()
        update_photo.assert_not_called()
        delete_photo.assert_not_called()

    def test_changed_photo_uploads_to_google(self) -> None:
        contact_id = self._insert_contact(photo_needs_export=1)
        _api, photo_bytes, update_photo, delete_photo = self._run_upsert(contact_id)
        photo_bytes.assert_called_once()
        update_photo.assert_called_once()
        delete_photo.assert_not_called()

    def test_cleared_photo_deletes_google_photo(self) -> None:
        contact_id = self._insert_contact(photo="", photo_needs_export=1)
        person = self._google_person()
        with get_connection() as conn:
            with (
                patch.object(gss, "_fetch_google_person", return_value=person),
                patch.object(gss, "_api_json_request", return_value=person),
                patch.object(gss, "_sync_google_contact_groups"),
                patch.object(gss, "_local_contact_photo_bytes", return_value=b""),
                patch.object(gss, "_update_google_contact_photo") as update_photo,
                patch.object(gss, "_delete_google_contact_photo") as delete_photo,
            ):
                gss._process_upsert_queue_entry(
                    conn,
                    "token",
                    {"contact_id": contact_id, "payload_json": "{}"},
                    {},
                    {},
                    group_sync_batch={},
                )
        update_photo.assert_not_called()
        delete_photo.assert_called_once()

    def test_new_google_contact_still_uploads_photo(self) -> None:
        contact_id = self._insert_contact(google_contact_id="", photo_needs_export=0)
        created = {
            "resourceName": "people/new",
            "etag": "etag-new",
            "metadata": {"sources": [{"type": "CONTACT", "id": "src-new", "etag": "etag-new"}]},
        }
        with get_connection() as conn:
            with (
                patch.object(gss, "_api_json_request", return_value=created),
                patch.object(gss, "_sync_google_contact_groups"),
                patch.object(gss, "_local_contact_photo_bytes", return_value=b"jpeg-bytes"),
                patch.object(gss, "_update_google_contact_photo") as update_photo,
                patch.object(gss, "_delete_google_contact_photo") as delete_photo,
            ):
                gss._process_upsert_queue_entry(
                    conn,
                    "token",
                    {"contact_id": contact_id, "payload_json": "{}"},
                    {},
                    {},
                )
        update_photo.assert_called_once_with("token", "people/new", b"jpeg-bytes")
        delete_photo.assert_not_called()

    def test_child_only_save_keeps_existing_photo(self) -> None:
        contact_id = self._insert_contact(photo_needs_export=0)
        contact = get_contact_detail(contact_id)
        payload = _build_contact_update_payload(contact)
        payload["photo"] = ""
        payload["relationship_type"] = ["Child"]
        payload["relationship_value"] = ["Sam"]
        self.assertTrue(update_contact(contact_id, payload, queue_google_sync=False))
        saved = get_contact_detail(contact_id)
        self.assertEqual(saved["photo"], "/static/uploads/contact_photos/jane.jpg")
        self.assertEqual(saved["relationships"][0]["relation_value"], "Sam")

    def test_google_display_url_is_not_a_photo_change(self) -> None:
        fields = _next_photo_sync_fields(
            {"photo": "https://lh3.googleusercontent.com/abc=s100", "photo_drive_file_id": "drv", "photo_sync_revision": 3, "photo_needs_export": 0},
            "https://lh3.googleusercontent.com/abc=s168",
        )
        self.assertEqual(fields["photo_needs_export"], 0)
        self.assertEqual(fields["photo_sync_revision"], 3)


if __name__ == "__main__":
    unittest.main()
