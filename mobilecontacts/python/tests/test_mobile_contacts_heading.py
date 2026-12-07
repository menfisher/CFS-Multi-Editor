from __future__ import annotations

import unittest
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "mobile" / "templates"


class MobileContactsHeadingTests(unittest.TestCase):
    def test_list_heading_shows_contact_count_like_desktop(self) -> None:
        html = (TEMPLATES_DIR / "contacts" / "list.html").read_text()
        self.assertIn("<h1>Contacts - {{ contacts|length }}</h1>", html)
        self.assertIn("<title>Contacts - {{ contacts|length }}</title>", html)


if __name__ == "__main__":
    unittest.main()
