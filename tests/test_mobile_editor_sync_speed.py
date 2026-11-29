import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import get_connection, initialize_database, set_request_db_path
from app.services import google_sync_service as gss
from app.services.google_sync_service import ensure_google_sync_records


class MobileEditorSyncSpeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()
        ensure_google_sync_records()
        with get_connection() as conn:
            conn.execute(
                "UPDATE google_sync_state SET google_contacts_sync_token = ? WHERE id = 1",
                ("sync-token",),
            )
            conn.commit()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def test_one_contact_upload_does_not_wait_on_share_or_redownload(self) -> None:
        with (
            patch.object(gss, "_read_pending_upload_count", return_value=1),
            patch.object(gss, "upload_google_contacts", return_value=1) as upload,
            patch.object(gss, "_get_valid_access_token", return_value=("token", "a@b.com")),
            patch.object(gss, "_ensure_shared_drive_storage", return_value={}),
            patch.object(gss, "export_mobile_pending_shared_contacts_to_google_drive", return_value=1),
            patch.object(gss, "_schedule_share_app_contact_sync") as schedule_share,
            patch.object(gss, "sync_google_contact_changes") as download,
        ):
            upload.side_effect = lambda **kwargs: (
                kwargs["defer_share_sync_into"].update(
                    {"account_email": "a@b.com", "person_ids": ["people/1"]}
                )
                or 1
            )
            result = gss.sync_mobile_editor_contact_changes()

        self.assertEqual(result["contact_upload_count"], 1)
        self.assertEqual(result["drive_exported"], 1)
        schedule_share.assert_called_once_with("a@b.com", ["people/1"])
        download.assert_not_called()

    def test_sync_without_local_upload_still_downloads_google_changes(self) -> None:
        with (
            patch.object(gss, "_read_pending_upload_count", return_value=0),
            patch.object(gss, "upload_google_contacts") as upload,
            patch.object(
                gss,
                "sync_google_contact_changes",
                return_value={"ok": True, "changed_count": 2, "done": True},
            ) as download,
        ):
            result = gss.sync_mobile_editor_contact_changes()

        upload.assert_not_called()
        download.assert_called_once()
        self.assertEqual(result["changed_count"], 2)


if __name__ == "__main__":
    unittest.main()
