"""Every CFS copy follows Drive's contact IDs, matched by Google contact id."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database import get_connection, initialize_database, set_request_db_path, set_request_uploads_dir
from app.services import google_sync_service as gss


def _entry(
    contact_id: int,
    family: str,
    given: str,
    google_id: str | None = None,
    *,
    mtg_home_elder_flag: str | None = None,
) -> dict:
    item = {
        "id": contact_id,
        "shared_drive_revision": 1,
        "status": "",
        "family_name": family,
        "given_name": given,
        "file_name": f"contact_{contact_id}.json",
    }
    if google_id is not None:
        item["google_contact_id"] = google_id
    if mtg_home_elder_flag is not None:
        item["mtg_home_elder_flag"] = mtg_home_elder_flag
    return item


def _manifest(*entries: dict) -> dict:
    return {"format": "contactsfreeshare.shared_contacts.v2", "contacts": list(entries)}


class DriveIdAdoptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        set_request_db_path(root / "app.sqlite3")
        set_request_uploads_dir(root / "uploads")
        initialize_database()
        with get_connection() as conn:
            for contact_id, family, given, google_id in (
                (1, "Smith", "Jane", "people/c1"),
                (11606, "Bible", "Keith", "people/c2"),
                (11607, "Scarborough", "Matt", "people/c3"),
            ):
                conn.execute(
                    "INSERT INTO contacts (id, family_name, given_name, google_contact_id) VALUES (?, ?, ?, ?)",
                    (contact_id, family, given, google_id),
                )
            conn.execute(
                "INSERT INTO phones (contact_id, position, phone_type, phone_value) VALUES (11606, 1, 'mobile', '555-0001')"
            )
            conn.execute(
                """
                INSERT INTO contact_edit_log_entries (
                  batch_id, batch_created_at, batch_row_index, editor_initials,
                  contact_id, contact_name, label_name, original_text, edited_text
                ) VALUES ('b', '2026-01-01T00:00:00', 1, 'CV', 11606, 'Bible, Keith', 'Phone', 'a', 'b')
                """
            )
            conn.commit()

    def tearDown(self) -> None:
        set_request_db_path(None)
        set_request_uploads_dir(None)
        self._tmpdir.cleanup()

    def _ids(self) -> set[int]:
        with get_connection() as conn:
            return {int(row["id"]) for row in conn.execute("SELECT id FROM contacts")}

    def test_matches_on_google_contact_id_and_moves_children(self) -> None:
        manifest = _manifest(
            _entry(1, "Smith", "Jane", "people/c1"),
            _entry(14139, "Bible", "Keith", "people/c2"),
            _entry(14140, "Scarborough", "Matt", "people/c3"),
        )
        with patch.object(gss, "_load_shared_contact_row_from_drive") as load_record:
            mapping = gss.adopt_drive_contact_ids("t", {}, manifest)
        load_record.assert_not_called()  # exact match needs no download
        self.assertEqual(mapping, {11606: 14139, 11607: 14140})
        self.assertEqual(self._ids(), {1, 14139, 14140})
        with get_connection() as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM phones WHERE contact_id = 14139").fetchone()["n"], 1
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM phones WHERE contact_id = 11606").fetchone()["n"], 0
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS n FROM contact_edit_log_entries WHERE contact_id = 14139").fetchone()["n"],
                1,
            )

    def test_older_entries_without_google_id_match_by_name_and_verify_the_record(self) -> None:
        manifest = _manifest(_entry(14139, "Bible", "Keith"), _entry(1, "Smith", "Jane"))
        with patch.object(
            gss, "_load_shared_contact_row_from_drive", return_value={"google_contact_id": "people/c2"}
        ):
            mapping = gss.adopt_drive_contact_ids("t", {}, manifest)
        self.assertEqual(mapping, {11606: 14139})

    def test_split_google_ids_adopt_when_phones_match(self) -> None:
        manifest = _manifest(_entry(14139, "Bible", "Keith", "people/c-live"), _entry(1, "Smith", "Jane"))
        with patch.object(
            gss,
            "_load_shared_contact_row_from_drive",
            return_value={
                "google_contact_id": "people/c-live",
                "phones": [{"phone_value": "555-0001"}],
            },
        ):
            mapping = gss.adopt_drive_contact_ids("t", {}, manifest)
        self.assertEqual(mapping, {11606: 14139})
        with get_connection() as conn:
            row = conn.execute("SELECT google_contact_id FROM contacts WHERE id = 14139").fetchone()
        self.assertEqual(row["google_contact_id"], "people/c-live")

    def test_multiple_drive_ids_pick_newest_when_phones_match(self) -> None:
        manifest = _manifest(
            _entry(14139, "Bible", "Keith", "people/c-old"),
            _entry(20000, "Bible", "Keith", "people/c-live"),
            _entry(1, "Smith", "Jane", "people/c1"),
        )
        with patch.object(
            gss,
            "_load_shared_contact_row_from_drive",
            return_value={
                "google_contact_id": "people/c-live",
                "phones": [{"phone_value": "555-0001"}],
            },
        ):
            mapping = gss.adopt_drive_contact_ids("t", {}, manifest)
        self.assertEqual(mapping, {11606: 20000})

    def test_name_match_is_refused_when_record_belongs_to_a_different_google_contact(self) -> None:
        manifest = _manifest(_entry(14139, "Bible", "Keith"), _entry(1, "Smith", "Jane"))
        with patch.object(
            gss, "_load_shared_contact_row_from_drive", return_value={"google_contact_id": "people/someone-else"}
        ):
            mapping = gss.adopt_drive_contact_ids("t", {}, manifest)
        self.assertEqual(mapping, {})
        self.assertIn(11606, self._ids())

    def test_two_people_with_the_same_name_are_never_guessed(self) -> None:
        manifest = _manifest(
            _entry(14139, "Bible", "Keith"),
            _entry(14141, "Bible", "Keith"),
            _entry(1, "Smith", "Jane"),
        )
        with patch.object(gss, "_load_shared_contact_row_from_drive", return_value={"google_contact_id": "people/c2"}):
            self.assertEqual(gss.adopt_drive_contact_ids("t", {}, manifest), {})

    def test_does_not_renumber_onto_an_id_that_already_exists_locally(self) -> None:
        with get_connection() as conn:
            conn.execute("INSERT INTO contacts (id, family_name, given_name) VALUES (14139, 'Other', 'Person')")
            conn.commit()
        manifest = _manifest(
            _entry(14139, "Bible", "Keith", "people/c2"),
            _entry(1, "Smith", "Jane", "people/c1"),
        )
        self.assertEqual(gss.adopt_drive_contact_ids("t", {}, manifest), {})
        self.assertIn(11606, self._ids())

    def test_already_matching_ids_change_nothing(self) -> None:
        manifest = _manifest(
            _entry(1, "Smith", "Jane", "people/c1"),
            _entry(11606, "Bible", "Keith", "people/c2"),
            _entry(11607, "Scarborough", "Matt", "people/c3"),
        )
        self.assertEqual(gss.adopt_drive_contact_ids("t", {}, manifest), {})

    def test_allow_large_renumbers_a_foreign_id_space_and_moves_blockers(self) -> None:
        with get_connection() as conn:
            conn.execute("INSERT INTO contacts (id, family_name, given_name) VALUES (14139, 'Other', 'Person')")
            conn.commit()
        manifest = _manifest(
            _entry(14139, "Bible", "Keith", "people/c2"),
            _entry(1, "Smith", "Jane", "people/c1"),
        )
        mapping = gss.adopt_drive_contact_ids("t", {}, manifest, allow_large=True)
        self.assertEqual(mapping, {11606: 14139})
        self.assertIn(14139, self._ids())
        self.assertNotIn(11606, self._ids())
        with get_connection() as conn:
            other = conn.execute(
                "SELECT id, family_name FROM contacts WHERE family_name = 'Other'"
            ).fetchone()
        self.assertIsNotNone(other)
        self.assertNotEqual(int(other["id"]), 14139)

    def test_large_differences_look_like_a_different_id_space_and_are_left_alone(self) -> None:
        with get_connection() as conn:
            for index in range(60):
                conn.execute(
                    "INSERT INTO contacts (id, family_name, given_name, google_contact_id) VALUES (?, ?, 'X', ?)",
                    (5000 + index, f"Fam{index}", f"people/g{index}"),
                )
            conn.commit()
        manifest = _manifest(
            *[_entry(9000 + index, f"Fam{index}", "X", f"people/g{index}") for index in range(60)]
        )
        self.assertEqual(gss.adopt_drive_contact_ids("t", {}, manifest), {})

    def test_every_copy_follows_drive_ids_including_editors(self) -> None:
        with patch.object(gss, "_is_mobile_data_root", return_value=True):
            self.assertTrue(gss._should_adopt_drive_contact_ids())
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=False),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
        ):
            self.assertTrue(gss._should_adopt_drive_contact_ids())
            manifest = _manifest(
                _entry(14139, "Bible", "Keith", "people/c2"),
                _entry(1, "Smith", "Jane", "people/c1"),
            )
            self.assertEqual(gss._adopt_drive_contact_ids_if_follower("t", {}, manifest), {11606: 14139})
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=False),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=False),
        ):
            self.assertTrue(gss._should_adopt_drive_contact_ids())

    def test_manifest_entries_publish_google_contact_id(self) -> None:
        with get_connection() as conn:
            payload = gss._shared_contacts_manifest_payload(conn)
        by_id = {item["id"]: item for item in payload["contacts"]}
        self.assertEqual(by_id[11606]["google_contact_id"], "people/c2")
        self.assertIn("mtg_home_elder_flag", by_id[11606])

    def test_editor_asks_for_a_one_time_list_rewrite_only_when_entries_lack_the_field(self) -> None:
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=False),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
            patch.object(gss, "mark_contacts_manifest_for_drive_export") as mark,
        ):
            gss._request_manifest_rewrite_for_identity_field(_manifest(_entry(1, "Smith", "Jane")))
            mark.assert_called_once()
            mark.reset_mock()
            gss._request_manifest_rewrite_for_identity_field(
                _manifest(_entry(1, "Smith", "Jane", "", mtg_home_elder_flag=""))
            )
            mark.assert_not_called()
            gss._request_manifest_rewrite_for_identity_field(_manifest(_entry(1, "Smith", "Jane", "")))
            mark.assert_called_once()
        with (
            patch.object(gss, "_is_mobile_data_root", return_value=True),
            patch.object(gss, "mark_contacts_manifest_for_drive_export") as mark,
        ):
            gss._request_manifest_rewrite_for_identity_field(_manifest(_entry(1, "Smith", "Jane")))
            mark.assert_not_called()


class EditorForeignIdSpaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        root = Path(self._tmpdir.name)
        set_request_db_path(root / "app.sqlite3")
        set_request_uploads_dir(root / "uploads")
        initialize_database()
        with get_connection() as conn:
            for index in range(60):
                conn.execute(
                    """
                    INSERT INTO contacts (
                      id, family_name, given_name, google_contact_id,
                      shared_drive_needs_export, shared_drive_revision
                    )
                    VALUES (?, ?, 'X', ?, 1, 1)
                    """,
                    (100 + index, f"Fam{index}", f"people/g{index}"),
                )
            conn.commit()

    def tearDown(self) -> None:
        set_request_db_path(None)
        set_request_uploads_dir(None)
        self._tmpdir.cleanup()

    def _manifest(self) -> dict:
        return _manifest(
            *[_entry(9000 + index, f"Fam{index}", "X", f"people/g{index}") for index in range(60)]
        )

    def test_realign_follows_drive_and_clears_export_flags(self) -> None:
        mapping = gss._realign_local_ids_to_drive_if_diverged("t", {}, self._manifest())
        self.assertEqual(len(mapping), 60)
        with get_connection() as conn:
            ids = {int(row["id"]) for row in conn.execute("SELECT id FROM contacts")}
            dirty = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM contacts WHERE shared_drive_needs_export = 1"
                ).fetchone()["n"]
            )
        self.assertEqual(ids, set(range(9000, 9060)))
        self.assertEqual(dirty, 0)

    def test_editor_sign_in_does_not_queue_a_foreign_id_space_for_drive(self) -> None:
        marked_ids: list[int] = []
        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
            patch.object(gss, "_drive_load_json_file_content", return_value=self._manifest()),
            patch.object(gss, "mark_contact_for_drive_export", side_effect=marked_ids.append),
            patch.object(gss, "mark_contacts_manifest_for_drive_export") as mark_manifest,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
            patch.object(gss, "collapse_stale_identity_duplicate_contacts", return_value=[]),
        ):
            gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )
        self.assertEqual(marked_ids, [])
        mark_manifest.assert_not_called()
        with get_connection() as conn:
            ids = {int(row["id"]) for row in conn.execute("SELECT id FROM contacts")}
            dirty = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM contacts WHERE shared_drive_needs_export = 1"
                ).fetchone()["n"]
            )
        self.assertEqual(ids, set(range(9000, 9060)))
        self.assertEqual(dirty, 0)

    def test_unuploaded_local_contact_is_kept_when_drive_omits_it(self) -> None:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO contacts (
                  id, family_name, given_name, google_contact_id,
                  shared_drive_needs_export, shared_drive_bootstrapped
                ) VALUES (50, 'New', 'Person', 'people/new', 1, 0)
                """
            )
            conn.commit()
        marked_ids: list[int] = []
        with (
            patch.object(
                gss,
                "get_google_sync_summary",
                return_value={"state": {"contacts_sync_revision": 4}},
            ),
            patch.object(gss, "_this_copy_holds_editor_lock", return_value=True),
            patch.object(gss, "_drive_load_json_file_content", return_value=self._manifest()),
            patch.object(gss, "_delete_local_contact_record"),
            patch.object(gss, "mark_contact_for_drive_export", side_effect=marked_ids.append),
            patch.object(gss, "mark_contacts_manifest_for_drive_export") as mark_manifest,
            patch.object(gss, "_store_local_sync_revisions"),
            patch.object(gss, "_replace_contact_assignment_options"),
            patch.object(gss, "_import_changed_contact_photos_from_google_drive"),
            patch.object(gss, "collapse_stale_identity_duplicate_contacts", return_value=[]),
        ):
            gss.import_shared_contacts_from_google_drive(
                access_token="token",
                storage={"contacts_current_file_id": "current"},
                remote_sync_state={"contacts_sync_revision": 5},
                backfill_manifest_digests=False,
            )
        self.assertIn(50, marked_ids)
        mark_manifest.assert_called()
        with get_connection() as conn:
            remaining = {int(row["id"]) for row in conn.execute("SELECT id FROM contacts")}
        self.assertIn(50, remaining)


if __name__ == "__main__":
    unittest.main()
