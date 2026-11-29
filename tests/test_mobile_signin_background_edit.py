import unittest
from unittest.mock import patch

from app.services import google_sync_service as gss


class MobileSigninBackgroundEditTests(unittest.TestCase):
    def test_mobile_allows_edit_during_signin_sync(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "access_role": "editor",
                "editor_mode": "edit",
                "editor_session_id": "session-1",
                "editor_lock_expires_at": "2099-01-01T00:00:00+00:00",
                "signin_sync_in_progress": 1,
                "signin_sync_phase": "people_import",
            },
        }
        with (
            patch.object(gss, "get_google_sync_summary", return_value=summary),
            patch.object(gss, "_is_mobile_data_root", return_value=True),
        ):
            self.assertTrue(gss.is_editing_allowed())
            self.assertFalse(gss._signin_sync_blocks_editing(summary["state"]))

    def test_desktop_still_blocks_edit_during_signin_sync(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "access_role": "editor",
                "editor_mode": "edit",
                "editor_session_id": "session-1",
                "editor_lock_expires_at": "2099-01-01T00:00:00+00:00",
                "signin_sync_in_progress": 1,
                "signin_sync_phase": "contacts",
            },
        }
        with (
            patch.object(gss, "get_google_sync_summary", return_value=summary),
            patch.object(gss, "_is_mobile_data_root", return_value=False),
        ):
            self.assertFalse(gss.is_editing_allowed())
            self.assertTrue(gss._signin_sync_blocks_editing(summary["state"]))

    def test_local_editor_session_allows_edit_before_drive_lock(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "editor_lock_timeout_minutes": 60,
            },
        }
        with (
            patch.object(gss, "get_google_sync_summary", return_value=summary),
            patch.object(gss, "_set_editor_session") as set_session,
        ):
            gss.begin_local_editor_session("CV")
        kwargs = set_session.call_args.kwargs
        self.assertEqual(kwargs["mode"], "edit")
        self.assertEqual(kwargs["editor_name"], "CV")
        self.assertTrue(kwargs["session_id"])
        self.assertTrue(kwargs["expires_at"])

    def test_signin_sync_error_still_blocks_mobile_edit(self) -> None:
        summary = {
            "account": {"status": "connected"},
            "state": {
                "multi_editor_enabled": 1,
                "access_role": "editor",
                "editor_mode": "edit",
                "editor_session_id": "session-1",
                "editor_lock_expires_at": "2099-01-01T00:00:00+00:00",
                "signin_sync_in_progress": 1,
                "signin_sync_error": "Drive import failed",
            },
        }
        with (
            patch.object(gss, "get_google_sync_summary", return_value=summary),
            patch.object(gss, "_is_mobile_data_root", return_value=True),
        ):
            self.assertFalse(gss.is_editing_allowed())


if __name__ == "__main__":
    unittest.main()