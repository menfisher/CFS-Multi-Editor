from __future__ import annotations

import unittest

from mobile.web_templates import templates


class _Url:
    def __init__(self, path: str) -> None:
        self.path = path


class _Request:
    def __init__(self, path: str) -> None:
        self.url = _Url(path)


class MobileContactCountLabelTests(unittest.TestCase):
    def _nav(self, *, path: str, contact_count: int | None, pending: bool) -> str:
        return templates.env.get_template("includes/mobile_bottom_nav.html").render(
            request=_Request(path),
            show_pending_edits_nav=pending,
            contact_count=contact_count,
            multi_editor_enabled=True,
            sync_needs_attention=False,
        )

    def test_pending_editor_nav_shows_contact_count(self) -> None:
        page = self._nav(path="/m/pending-edits", contact_count=731, pending=True)
        self.assertIn("Contacts - 731", page)

    def test_nav_omits_count_when_database_is_not_ready(self) -> None:
        page = self._nav(path="/m/contacts/", contact_count=None, pending=False)
        self.assertIn(">Contacts</a>", page)
        self.assertNotIn("Contacts -", page)


if __name__ == "__main__":
    unittest.main()
