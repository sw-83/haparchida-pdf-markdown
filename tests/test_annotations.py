# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown.annotations import (
    Annotation,
    collect_annotations,
    count_annotations,
    inline_annotations,
    page_annotation_block,
    pdf_date,
)
from pdf_markdown.assets import reset_registry


class AnnotationSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.pdf = fixtures.make_annotation_set_pdf(cls.root / "a.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def collect(self, save=False, out="out"):
        reset_registry()
        doc = pymupdf.open(str(self.pdf))
        try:
            return collect_annotations(doc, self.root / out, "a", save_attachments=save)[0]
        finally:
            doc.close()

    def by_type(self, items):
        return {i.subtype: i for i in items}

    def test_every_type_is_read(self):
        types = set(self.by_type(self.collect()))
        expected = {"Highlight", "Underline", "StrikeOut", "Squiggly", "Text", "FreeText", "Ink", "Square",
                    "Circle", "Line", "Polygon", "Stamp", "Caret", "FileAttachment"}
        self.assertEqual(types, expected)

    def test_quote_colour_author_and_reply(self):
        hl = self.by_type(self.collect())["Highlight"]
        self.assertEqual(hl.quote, "original windows.")
        self.assertEqual((hl.colour_hex, hl.colour_name), ("#FFFF00", "yellow"))
        self.assertEqual(hl.author, "Example Reviewer")
        self.assertEqual([(r.author, r.comment) for r in hl.replies], [("Second Reviewer", fixtures.REPLY_TEXT)])

    def test_reply_is_not_a_separate_entry(self):
        items = self.collect()
        self.assertEqual(sum(1 for i in items if i.comment == fixtures.REPLY_TEXT), 0)
        self.assertEqual(count_annotations({0: items})[0], len(items) + 1)

    def test_shapes_get_a_cropped_image(self):
        items = self.by_type(self.collect())
        for kind in ("Ink", "Square", "Circle", "Line", "Polygon", "Stamp"):
            self.assertTrue(items[kind].image.endswith(".png"), kind)
            self.assertTrue((self.root / "out" / "assets" / items[kind].image).is_file(), kind)

    def test_attachment_listed_and_saved_only_when_asked(self):
        att = self.by_type(self.collect())["FileAttachment"].attachment
        self.assertEqual((att["name"], att["size"], att["saved_as"]), ("notes.txt", 27, ""))
        saved = self.by_type(self.collect(save=True, out="saved"))["FileAttachment"].attachment
        self.assertEqual(saved["saved_as"], "attachments/a_p1_notes.txt")
        self.assertEqual((self.root / "saved" / saved["saved_as"]).read_bytes(), b"invented attachment content")

    def test_inline_marks_and_footnotes(self):
        items = self.collect()
        body = "The north facade keeps its original\nwindows. The roof insulation must be re-\nnewed. The stair width needs a second check."
        marked = inline_annotations(body, items)
        self.assertIn("==original windows.==[^p1-1]", marked)
        self.assertIn("<u>roof insulation</u>[^p1-2]", marked)
        self.assertIn("<u>second check.</u>", marked)
        block = page_annotation_block(items)
        self.assertIn("[^p1-1]: **Highlight** · yellow `#FFFF00` · Example Reviewer — Keep them.", block)
        self.assertIn("↳ Reply (Second Reviewer): " + fixtures.REPLY_TEXT, block)
        # the strike-out passage is not in this body: listed, and counted as not placed
        self.assertIn("**Strike-out**", block)
        self.assertEqual(count_annotations({0: items})[1], 1)


class HelperTests(unittest.TestCase):
    def test_pdf_dates(self):
        self.assertEqual(pdf_date("D:20260115103000+01'00'"), "2026-01-15 10:30")
        self.assertEqual(pdf_date("D:20260115"), "2026-01-15")
        self.assertEqual(pdf_date(""), "")

    def test_hyphenated_line_break_is_matched(self):
        item = Annotation(page=0, xref=1, subtype="Highlight", quote="renewed in phase", ref="p1-1")
        self.assertEqual(inline_annotations("must be re-\nnewed in phase two", [item]), "must be ==renewed in phase==[^p1-1] two")
        self.assertTrue(item.placed)

    def test_passage_across_paragraphs_is_marked_in_each(self):
        item = Annotation(page=0, xref=1, subtype="Highlight", quote="end. Start", ref="p1-1")
        self.assertEqual(inline_annotations("the end.\n\nStart again", [item]), "the ==end.==\n\n==Start==[^p1-1] again")
        self.assertTrue(item.placed)

    def test_line_numbered_manuscript(self):
        body = "a computer readable \n36\n\nrepresentation of the rules \n37\n\nremains open"
        item = Annotation(page=0, xref=1, subtype="Underline", quote="readable 36 representation of the rules 37", ref="p2-1")
        self.assertEqual(
            inline_annotations(body, [item]),
            "a computer <u>readable 36</u>\n\n<u>representation of the rules 37</u>[^p2-1]\n\nremains open",
        )
        # the highlight box took in the number of its last line, which comes later in the text
        item = Annotation(page=0, xref=1, subtype="Highlight", quote="design that is not compliant, 225", ref="p9-1")
        self.assertEqual(
            inline_annotations("code and design that is not compliant, is possible \n225\n\nnext", [item]),
            "code and ==design that is not compliant,==[^p9-1] is possible \n225\n\nnext",
        )
        item = Annotation(page=0, xref=1, subtype="Highlight", quote="readable 36 representation", ref="p2-1")
        self.assertEqual(
            inline_annotations("computer readable\n\n36\n\nrepresentation of", [item]),
            "computer ==readable==\n\n36\n\n==representation==[^p2-1] of",
        )

    def test_heading_is_kept_but_list_items_are_not_joined(self):
        item = Annotation(page=0, xref=1, subtype="Highlight", quote="intro. Methods We", ref="p1-1")
        self.assertEqual(
            inline_annotations("the intro.\n\n## Methods\n\nWe did", [item]),
            "the ==intro.==\n\n## ==Methods==\n\n==We==[^p1-1] did",
        )
        for body in ("see below:\n1. first step", "see below:\n\n2) first step", "see below:\n- first step"):
            quote = "below: " + body.split()[-3] + " first"
            item = Annotation(page=0, xref=1, subtype="Highlight", quote=quote, ref="p1-1")
            self.assertEqual(inline_annotations(body, [item]), body)
            self.assertFalse(item.placed)
            item2 = Annotation(page=0, xref=1, subtype="Highlight", quote="see below:", ref="p1-2")
            self.assertTrue(inline_annotations(body, [item2]).startswith("==see below:==[^p1-2]"))


if __name__ == "__main__":
    unittest.main()
