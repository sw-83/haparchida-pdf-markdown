# SPDX-License-Identifier: AGPL-3.0-only
"""Empty /ActualText tags (text that PyMuPDF would read as nothing) and the independent
self-check that counts the letters a page draws."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

import fixtures
from pdf_markdown import core
from pdf_markdown.cli import main as cli_main
from pdf_markdown.converter import convert_many
from pdf_markdown.core import parse_frontmatter
from pdf_markdown.coverage import COVERAGE_MARKER, drawn_letters


class ActualTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.empty = fixtures.make_empty_actualtext_pdf(root / "in" / "empty_tags.pdf")
        cls.valid = fixtures.make_valid_actualtext_pdf(root / "in" / "valid_tags.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            convert_many([str(root / "in")], str(cls.out), library="off")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def record(self, slug):
        return json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))

    def test_the_fixture_hides_its_text_from_a_default_read(self):
        doc = pymupdf.open(str(self.empty))
        try:
            self.assertEqual(doc[0].get_text().strip(), "")
            self.assertIn(fixtures.ACTUALTEXT_LINES[0], core.page_text(doc[0], "text"))
        finally:
            doc.close()

    def test_text_behind_empty_tags_is_converted(self):
        note = self.note("empty_tags")
        for line in fixtures.ACTUALTEXT_LINES:
            self.assertIn(line, note)
        self.assertNotIn("No text on this page", note)

    def test_the_note_and_the_record_say_the_tags_were_ignored(self):
        note = self.note("empty_tags")
        meta, _body = parse_frontmatter(note)
        self.assertEqual(meta.get("actualtext_ignored_pages"), [1])
        self.assertIn("empty replacement text (ActualText) ignored", note)
        self.assertIs(self.record("empty_tags")["pages"][0]["actualtext_ignored"], True)

    def test_real_replacement_text_is_kept(self):
        note = self.note("valid_tags")
        self.assertIn(fixtures.ACTUALTEXT_LONG, " ".join(note.split()))  # MuPDF keeps a space twice
        meta, _body = parse_frontmatter(note)
        self.assertNotIn("actualtext_ignored_pages", meta)
        self.assertIsNone(self.record("valid_tags")["pages"][0]["actualtext_ignored"])


class DrawnLetterCheckTests(unittest.TestCase):
    """The self-check counts the letters the page draws (glyph by glyph), so text lost by the
    text reading itself is reported, not only text lost after it."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.pdf = fixtures.make_empty_actualtext_pdf(cls.root / "in" / "empty_tags.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_drawn_letters_ignore_the_tags(self):
        doc = pymupdf.open(str(self.pdf))
        try:
            expected = sum(ch.isalnum() for line in fixtures.ACTUALTEXT_LINES for ch in line)
            self.assertEqual(drawn_letters(doc[0]), expected)
        finally:
            doc.close()

    def test_a_blind_text_reading_is_reported(self):
        out = self.root / "blind"
        with mock.patch.object(core, "_needs_ignore_actualtext", return_value=False), fixtures.quiet():
            convert_many([str(self.pdf)], str(out), library="off")
        note = (out / "empty_tags" / "empty_tags.md").read_text(encoding="utf-8")
        meta, _body = parse_frontmatter(note)
        self.assertEqual(meta.get("coverage_warnings"), [1])
        self.assertIn(COVERAGE_MARKER, note)
        self.assertIn("letters and digits", note)

    def test_a_complete_page_is_not_reported(self):
        out = self.root / "fixed"
        with fixtures.quiet():
            convert_many([str(self.pdf)], str(out), library="off")
        note = (out / "empty_tags" / "empty_tags.md").read_text(encoding="utf-8")
        self.assertNotIn(COVERAGE_MARKER, note)


class InspectActualTextTests(unittest.TestCase):
    def test_inspect_shows_ignored_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_empty_actualtext_pdf(Path(tmp) / "empty_tags.pdf")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli_main(["inspect", str(pdf)])
        self.assertEqual(code, 0)
        self.assertIn("actualtext=ignored", buf.getvalue())


class PageListTests(unittest.TestCase):
    def test_runs_of_three_or_more_pages_are_shortened(self):
        from pdf_markdown.converter import _pages_text
        self.assertEqual(_pages_text([1, 2, 3, 5, 7, 8]), "1–3, 5, 7, 8")
        self.assertEqual(_pages_text(list(range(1, 47))), "1–46")
        self.assertEqual(_pages_text([4]), "4")


if __name__ == "__main__":
    unittest.main()
