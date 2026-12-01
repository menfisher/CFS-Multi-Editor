import tempfile
import unittest
from pathlib import Path

from app.database import get_connection, initialize_database, set_request_db_path
from app.services.contact_service import delete_contact_assignment_option
from app.services.meeting_v2_service import (
    create_meeting_v2_section,
    get_meeting_v2_filter_options,
    list_meeting_v2_sections,
)


class MeetingDataListTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO contacts (family_name, given_name, fields_text, meetings_text)
                VALUES (?, ?, ?, ?)
                """,
                ("Adams", "Vera", "Richmond", "Midlothian"),
            )
            conn.commit()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def test_contact_field_and_meeting_show_without_typed_cells(self) -> None:
        sections = list_meeting_v2_sections()
        self.assertEqual(
            [(section["field_name"], section["meeting_name"], int(section["cell_count"])) for section in sections],
            [("Richmond", "Midlothian", 0)],
        )
        filters = get_meeting_v2_filter_options()
        self.assertIn("Richmond", filters["fields"])
        self.assertIn("Midlothian", filters["meetings"])
        again = list_meeting_v2_sections()
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["id"], sections[0]["id"])

    def test_deleting_contact_meeting_removes_meetingdata_section_with_content(self) -> None:
        section_id = create_meeting_v2_section("Richmond", "Pine Grove")
        with get_connection() as conn:
            row_id = conn.execute(
                "SELECT id FROM meeting_section_rows_v2 WHERE section_id = ? ORDER BY row_order LIMIT 1",
                (section_id,),
            ).fetchone()["id"]
            conn.execute(
                "INSERT INTO meeting_row_cells_v2 (row_id, col_start, text_value) VALUES (?, 1, ?)",
                (row_id, "Jan/Jul: DS1 & PG"),
            )
            conn.execute(
                "INSERT INTO contact_assignment_options (kind, value) VALUES ('meeting', 'Pine Grove')"
            )
            conn.commit()

        delete_contact_assignment_option("meeting", "Pine Grove")

        sections = list_meeting_v2_sections()
        self.assertEqual(
            [(section["field_name"], section["meeting_name"]) for section in sections],
            [("Richmond", "Midlothian")],
        )
        self.assertNotIn("Pine Grove", get_meeting_v2_filter_options()["meetings"])
