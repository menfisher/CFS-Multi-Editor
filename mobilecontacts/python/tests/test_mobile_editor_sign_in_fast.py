import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import initialize_database, set_request_db_path
from app.services.google_sync_service import ensure_google_sync_records
from mobile.routes import auth as mobile_auth


class MobileEditorSignInFastTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()
        ensure_google_sync_records()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def test_editor_sign_in_does_not_wait_for_drive_lock(self) -> None:
        with (
            patch.object(mobile_auth, "_editor_secret_configured", return_value=True),
            patch.object(mobile_auth, "verify_editor_secret", return_value=True),
            patch.object(mobile_auth, "set_pending_editor_name") as set_pending,
            patch.object(mobile_auth, "save_access_session") as save_session,
            patch.object(mobile_auth, "begin_local_editor_session") as begin_local,
            patch.object(mobile_auth, "_background_complete_editor_lock") as background_lock,
            patch.object(mobile_auth, "probe_remote_editor_lock") as probe,
            patch.object(mobile_auth, "acquire_editor_lock") as acquire,
        ):
            error, blocked = mobile_auth._complete_editor_sign_in(
                "owner@example.com",
                "CV",
                "secret",
            )

        self.assertIsNone(error)
        self.assertFalse(blocked)
        set_pending.assert_called_once_with("CV")
        save_session.assert_called_once_with("editor", "CV")
        begin_local.assert_called_once_with("CV")
        background_lock.assert_called_once_with("owner@example.com", "CV")
        probe.assert_not_called()
        acquire.assert_not_called()


if __name__ == "__main__":
    unittest.main()
