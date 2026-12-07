import base64
import re
import tempfile
import unittest
from pathlib import Path

import fitz

from app.database import initialize_database, set_request_db_path
from app.services.address_book_pdf_service import (
    _build_year_calendar_page,
    _calendar_outside_back_blank_count,
    _sunday_first_weeks,
    _text_width,
    build_address_book_pdf,
)
from app.services.field_list_service import get_address_book_settings, save_address_book_settings


_LAYOUT = {
    "book_title": "Calendar Book",
    "trim_width_in": 3.5,
    "trim_height_in": 5.5,
    "margin_left_in": 0.14,
    "margin_right_in": 0.14,
    "margin_top_in": 0.14,
    "margin_bottom_in": 0.14,
    "base_font_size_pt": 7,
    "title_font_size_pt": 12,
    "toc_font_size_pt": 9,
    "line_height": 1.2,
    "font_family": "Times New Roman",
}

_POCKET_LAYOUT = {
    **_LAYOUT,
    "trim_width_in": 2.91,
    "trim_height_in": 4.85,
    "margin_left_in": 0.0,
    "margin_right_in": 0.0,
    "margin_top_in": 0.14,
    "margin_bottom_in": 0.0,
}

_FIELDS = [
    {
        "name": "Field A",
        "meetings": [
            {
                "name": "Meeting One",
                "contacts": [
                    {
                        "name": "SMITH, Ada",
                        "given_name": "Ada",
                        "family_name": "Smith",
                        "phones": [{"value": "704-555-0100", "type": "Home"}],
                    }
                ],
            }
        ],
    }
]


def _page_texts(pdf: bytes) -> list[str]:
    document = fitz.open(stream=pdf, filetype="pdf")
    try:
        return [page.get_text() for page in document]
    finally:
        document.close()


def _is_year_calendar(text: str, year: int) -> bool:
    return str(year) in text and "January" in text and "December" in text


def _span_is_bold(span: dict) -> bool:
    flags = int(span.get("flags") or 0)
    font = str(span.get("font") or "").lower()
    return bool(flags & 16) or "bold" in font


def _toc_calendar_entries_are_bold(pdf: bytes) -> bool:
    document = fitz.open(stream=pdf, filetype="pdf")
    try:
        found = {"2026 Calendar": False, "2027 Calendar": False, "2026 dots": False, "2027 dots": False}
        for page in document:
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    spans = line.get("spans") or []
                    texts = [str(span.get("text") or "") for span in spans]
                    joined = "".join(texts)
                    for label in ("2026 Calendar", "2027 Calendar"):
                        if label not in joined:
                            continue
                        label_spans = [span for span in spans if label in str(span.get("text") or "")]
                        dot_spans = [span for span in spans if "." in str(span.get("text") or "")]
                        if label_spans and all(_span_is_bold(span) for span in label_spans):
                            found[label] = True
                        if dot_spans and all(_span_is_bold(span) for span in dot_spans):
                            found[f"{label[:4]} dots"] = True
        return all(found.values())
    finally:
        document.close()


def _build(**kwargs) -> bytes:
    settings = {"meeting_page_mode": "one_meeting", "include_bible_study_union_info": 0}
    layout = kwargs.pop("layout", _LAYOUT)
    return build_address_book_pdf(
        fields=_FIELDS,
        meeting_preview_sections=[],
        settings=settings,
        layout=layout,
        print_order_mode="alphabetical",
        print_order_json="",
        calendar_year=2026,
        **kwargs,
    )


class CalendarPageTests(unittest.TestCase):
    def test_january_2027_starts_on_friday(self) -> None:
        weeks = _sunday_first_weeks(2027, 1)
        self.assertEqual(weeks[0][5], 1)
        self.assertEqual(weeks[0][6], 2)
        self.assertEqual(weeks[-1][0], 31)

    def test_calendar_stays_inside_a_pocket_page(self) -> None:
        width = 2.91 * 72.0
        height = 4.85 * 72.0
        page = _build_year_calendar_page(
            2026,
            page_width=width,
            page_height=height,
            margin_left=6.0,
            margin_right=6.0,
            margin_top=10.0,
            margin_bottom=6.0,
            font_family="Times New Roman",
        )
        self.assertEqual(page.width, width)
        self.assertEqual(page.height, height)
        for fill in page.fills:
            self.assertGreaterEqual(fill.x, -0.2)
            self.assertGreaterEqual(fill.y, -0.2)
            self.assertLessEqual(fill.x + fill.width, width + 0.2)
            self.assertLessEqual(fill.y + fill.height, height + 0.2)
        for line in page.lines:
            text_width = _text_width(line.text, line.size, "Times New Roman", bold=line.bold)
            self.assertGreaterEqual(line.x, 0)
            self.assertGreaterEqual(line.y, 0)
            self.assertLessEqual(line.x + text_width, width + 0.6)
            self.assertLessEqual(line.y + line.size, height + 0.6)
        months = [line.text for line in page.lines if line.text in {
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November", "December",
        }]
        self.assertEqual(len(months), 12)

    def test_blank_count_puts_next_year_on_the_outside_back(self) -> None:
        self.assertEqual(_calendar_outside_back_blank_count(6), 0)
        self.assertEqual(_calendar_outside_back_blank_count(7), 7)
        self.assertEqual((7 + 7 + 2) % 8, 0)


class CalendarPlacementTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def test_before_toc_follows_the_workers_list(self) -> None:
        source = fitz.open()
        source.new_page(width=180, height=280)
        workers = base64.b64encode(source.tobytes()).decode("ascii")
        source.close()
        pdf = _build(
            include_calendar=True,
            calendar_placement="before_toc",
            include_insert_file=True,
            insert_file_data=workers,
            insert_file_mime="application/pdf",
        )
        texts = _page_texts(pdf)
        self.assertFalse(_is_year_calendar(texts[0], 2026))
        self.assertTrue(_is_year_calendar(texts[1], 2026))
        self.assertTrue(_is_year_calendar(texts[2], 2027))
        self.assertNotIn(" - Page ", texts[1])
        self.assertNotIn(" - Page ", texts[2])
        contents_at = next(index for index, text in enumerate(texts) if "Calendar Book" in text)
        self.assertGreater(contents_at, 2)
        self.assertNotIn("2027", texts[contents_at])
        document = fitz.open(stream=pdf, filetype="pdf")
        try:
            self.assertAlmostEqual(document[1].rect.width, 3.5 * 72.0, places=1)
            self.assertAlmostEqual(document[1].rect.height, 5.5 * 72.0, places=1)
        finally:
            document.close()

    def test_after_index_puts_next_year_last(self) -> None:
        pdf = _build(include_calendar=True, calendar_placement="after_index")
        texts = _page_texts(pdf)
        self.assertTrue(_is_year_calendar(texts[-2], 2026))
        self.assertTrue(_is_year_calendar(texts[-1], 2027))
        current_page = re.search(r"2026 - Page (\d+)", texts[-2])
        next_page = re.search(r"2027 - Page (\d+)", texts[-1])
        self.assertIsNotNone(current_page)
        self.assertIsNotNone(next_page)
        self.assertEqual(int(next_page.group(1)), int(current_page.group(1)) + 1)
        contents = next(text for text in texts if "Calendar Book" in text)
        self.assertIn("2026 Calendar", contents)
        self.assertIn("2027 Calendar", contents)
        self.assertTrue(_toc_calendar_entries_are_bold(pdf))
        self.assertIn(current_page.group(1), contents)
        self.assertIn(next_page.group(1), contents)
        contents_at = texts.index(contents)
        self.assertLess(contents_at, len(texts) - 2)

    def test_stapled_book_puts_next_year_on_the_outer_sheet(self) -> None:
        pdf = _build(
            include_calendar=True,
            calendar_placement="after_index",
            paper_book_binding="stapled_folded",
            paper_book_cut_marks=False,
        )
        document = fitz.open(stream=pdf, filetype="pdf")
        try:
            self.assertAlmostEqual(document[0].rect.width, 8.5 * 72.0, places=1)
            front = document[0].get_text()
            back = document[1].get_text()
        finally:
            document.close()
        self.assertIn("2027", front)
        self.assertIn("2026", back)

    def test_unchecked_calendar_adds_no_calendar_pages(self) -> None:
        plain = _page_texts(_build())
        with_calendar = _page_texts(_build(include_calendar=True, calendar_placement="before_toc"))
        self.assertEqual(len(with_calendar), len(plain) + 2)
        self.assertFalse(any(_is_year_calendar(text, 2026) for text in plain))


class CalendarChoicePersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        set_request_db_path(Path(self._tempdir.name) / "app.sqlite3")
        initialize_database()

    def tearDown(self) -> None:
        set_request_db_path(None)
        self._tempdir.cleanup()

    def test_calendar_choices_default_off_and_before_toc(self) -> None:
        settings = get_address_book_settings()
        self.assertEqual(int(settings["include_calendar"]), 0)
        self.assertEqual(settings["calendar_placement"], "before_toc")

    def test_last_calendar_choices_are_restored(self) -> None:
        save_address_book_settings({"include_calendar": "1", "calendar_placement": "after_index"})
        saved = get_address_book_settings()
        self.assertEqual(int(saved["include_calendar"]), 1)
        self.assertEqual(saved["calendar_placement"], "after_index")

        save_address_book_settings({"include_calendar": "0"})
        kept = get_address_book_settings()
        self.assertEqual(int(kept["include_calendar"]), 0)
        self.assertEqual(kept["calendar_placement"], "after_index")

    def test_invalid_placement_keeps_the_previous_choice(self) -> None:
        save_address_book_settings({"include_calendar": "1", "calendar_placement": "after_index"})
        save_address_book_settings({"calendar_placement": "beside"})
        settings = get_address_book_settings()
        self.assertEqual(settings["calendar_placement"], "after_index")

    def test_print_remembers_calendar_when_other_settings_are_not_saved(self) -> None:
        from app.routes.address_book import _address_book_pdf_print_settings

        class _Form(dict):
            def get(self, key, default=None):
                return super().get(key, default)

        _address_book_pdf_print_settings(
            _Form({"include_calendar": "1", "calendar_placement": "after_index"}),
            persist=False,
        )
        saved = get_address_book_settings()
        self.assertEqual(int(saved["include_calendar"]), 1)
        self.assertEqual(saved["calendar_placement"], "after_index")

    def test_page_restores_saved_calendar_choices(self) -> None:
        html = Path("app/templates/address_book/pdf.html").read_text()
        js = Path("app/static/js/address_book_pdf.js").read_text()
        self.assertIn("address_book_settings.include_calendar", html)
        self.assertIn('address_book_settings.calendar_placement == "after_index"', html)
        self.assertIn("/address-book/pdf/calendar", js)
