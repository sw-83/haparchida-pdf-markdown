# SPDX-License-Identifier: AGPL-3.0-only
"""Headings (tags, bookmarks, font size), running headers and footers, page labels, footnotes,
numbered clauses, reading direction (right to left, vertical)."""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

import fixtures
from pdf_markdown import clauses, direction
from pdf_markdown.converter import convert_many
from pdf_markdown.core import parse_frontmatter
from pdf_markdown.structure import norm_running


class DirectionUnitTests(unittest.TestCase):
    def test_runs_of_an_rtl_line_are_put_in_logical_order(self):
        # MuPDF gives each Hebrew run in logical order, but the runs from left to right
        chars = [(c, float(i)) for i, c in enumerate("2024 PDF ")] + [(c, 100.0 - i) for i, c in enumerate("שלום עולם")]
        self.assertEqual(direction.logical_line(chars), "שלום עולם PDF 2024")

    def test_ltr_lines_and_single_runs_are_left_alone(self):
        self.assertEqual(direction.logical_line([(c, float(i)) for i, c in enumerate("Plain text 12")]), "Plain text 12")
        rtl = [(c, 100.0 - i) for i, c in enumerate("שלום עולם")]
        self.assertEqual(direction.logical_line(rtl), "שלום עולם")

    def test_rtl_run_stored_visually_is_reversed(self):
        chars = [(c, float(i)) for i, c in enumerate("םלוע םולש")]  # x grows along a reversed run
        self.assertEqual(direction.logical_line(chars), "שלום עולם")

    def test_arabic_presentation_forms_are_normalised(self):
        chars = [(c, 50.0 - i) for i, c in enumerate("ﺳﻼﻡ")]  # presentation forms
        self.assertEqual(direction.logical_line(chars), "سلام")


class ClauseUnitTests(unittest.TestCase):
    def test_numbered_clauses_become_headings_by_depth(self):
        body = "1 Scope\nText one.\n\n2 Terms\nText two.\n\n2.1 Fire wall\nText three.\n\n2.1.1 Height\nText four."
        out, tree = clauses.apply_to_texts([body])
        text = out[0]
        self.assertIn("### 1 Scope", text)
        self.assertIn("#### 2.1 Fire wall", text)
        self.assertIn("##### 2.1.1 Height", text)
        self.assertEqual([c["number"] for c in tree], ["1", "2", "2.1", "2.1.1"])
        self.assertEqual(tree[3]["parent"], "c-2-1")
        self.assertEqual(tree[2]["id"], "c-2-1")

    def test_a_plain_numbered_list_is_not_a_clause_set(self):
        body = "Materials:\n1. Concrete\n2. Steel\n3. Timber"
        out, tree = clauses.apply_to_texts([body])
        self.assertEqual(out[0], body)
        self.assertEqual(tree, [])

    def test_numbers_out_of_order_and_units_are_skipped(self):
        body = ("1 Scope\nText.\n\n1.1 General\nText.\n\n2.5 m is the minimum width\n\n"
                "1.2 Further rules\nText.\n\n7.9 Random\nText.")
        out, tree = clauses.apply_to_texts([body])
        self.assertEqual([c["number"] for c in tree], ["1", "1.1", "1.2"])
        self.assertIn("2.5 m is the minimum width", out[0])
        self.assertNotIn("#### 7.9", out[0])

    def test_a_table_of_contents_page_is_not_a_clause_set(self):
        toc = "Contents\n\n1 Scope 3\n\n2 Terms 4\n\n2.1 Fire wall 5\n\n2.2 Building element 6\n\n3 Requirements 9"
        body = "1 Scope\nText.\n\n2 Terms\nText.\n\n2.1 Fire wall\nText."
        out, tree = clauses.apply_to_texts([toc, body])
        self.assertEqual(out[0], toc)
        self.assertEqual([(c["number"], c["page"]) for c in tree], [("1", 2), ("2", 2), ("2.1", 2)])

    def test_paragraph_signs_articles_and_annexes(self):
        body = "§ 1 Purpose\nText.\n\n§ 2 Scope\nText.\n\n§ 3 Terms\nText.\n\nAnnex A Tables\nText."
        out, tree = clauses.apply_to_texts([body])
        self.assertIn("### § 2 Scope", out[0])
        self.assertIn("### Annex A Tables", out[0])
        self.assertEqual([c["id"] for c in tree], ["c-s1", "c-s2", "c-s3", "c-annex-a"])

    def test_tables_callouts_and_placeholders_are_left_alone(self):
        body = "1 Scope\nText.\n\n| 2 Terms | x |\n\n> 3 Quoted\n\n[[TABLE p1-1]]\n\n2 Terms\nT.\n\n2.1 Sub\nT."
        out, tree = clauses.apply_to_texts([body])
        self.assertIn("| 2 Terms | x |", out[0])
        self.assertIn("> 3 Quoted", out[0])
        self.assertEqual([c["number"] for c in tree], ["1", "2", "2.1"])


class RunningTextUnitTests(unittest.TestCase):
    def test_page_numbers_normalise_to_one_key(self):
        self.assertEqual(norm_running("Page 3 of 10"), norm_running("Page 12 of 10"))
        self.assertEqual(norm_running(" - 4 - "), norm_running("-17-"))
        self.assertNotEqual(norm_running("Chapter one"), norm_running("Chapter two"))


class FontHeadingUnitTests(unittest.TestCase):
    def setUp(self):
        from pdf_markdown.structure import DocStructure

        self.s = DocStructure(body_size=10.0, heading_source="font size", font_levels={18.0: 3, 12.0: 4})

    def test_sentences_and_continuations_are_not_headings(self):
        self.assertIsNone(self.s.font_heading("Insgesamt wurden 96.171 Mitglieder eingeladen.", 12.0, True))
        self.assertIsNone(self.s.font_heading("politischen Themen, an der sich alle beteiligten", 12.0, True))
        self.assertEqual(self.s.font_heading("1. INTRODUCTION", 12.0, True), 4)
        self.assertEqual(self.s.font_heading("Results: what changed?", 18.0, True), 3)

    def test_a_size_that_is_not_a_heading_size_gives_no_heading(self):
        # 15 pt bold is large enough, but the document analysis did not keep 15 pt as a heading size
        self.assertIsNone(self.s.font_heading("Gewichtung der Daten", 15.0, True))

    def test_footnote_marker_on_a_heading_continuation_is_kept(self):
        from pdf_markdown.extractors.lines import Block, Line, PageLines, Span, _footnotes, _mark_headings

        first = Line((72, 60, 500, 80), "Learning for Code Checking - Exploring the", 16.0, True,
                     [Span("Learning for Code Checking - Exploring the", 16.0, (72, 60, 500, 80), 76.0)])
        second = Line((72, 81, 410, 101), "application of Graph Neural Networks1", 16.0, True,
                      [Span("application of Graph Neural Networks", 16.0, (72, 81, 400, 101), 97.0),
                       Span("1", 9.0, (400, 81, 406, 92), 90.0)])
        body = Line((72, 200, 500, 212), "Body text of the paper goes on here.", 10.0, False,
                    [Span("Body text of the paper goes on here.", 10.0, (72, 200, 500, 212), 210.0)])
        note = Line((72, 700, 500, 708), "1 Published as a journal paper.", 7.0, False,
                    [Span("1", 7.0, (72, 700, 76, 708), 707.0), Span(" Published as a journal paper.", 7.0, (76, 700, 500, 708), 707.0)])
        out = PageLines([Block(first.bbox, [first]), Block(second.bbox, [second]), Block(body.bbox, [body]), Block(note.bbox, [note])])
        self.s.font_levels = {16.0: 3}
        _mark_headings(out.blocks, 0, self.s)
        _footnotes(out, 0, 842.0, 10.0)
        heads = [ln.text for b in out.blocks for ln in b.lines if ln.heading]
        self.assertEqual(heads, ["Learning for Code Checking - Exploring the application of Graph Neural Networks[^fn-p1-1]"])
        self.assertEqual(out.footnotes, ["[^fn-p1-1]: Published as a journal paper."])

    def test_a_common_size_is_body_text_not_a_heading(self):
        import pymupdf
        from pdf_markdown.structure import analyze

        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        y = 60
        for _ in range(12):  # many short bold lines in 12 pt, as on a slide
            page.insert_text((72, y), "Die Angaben flossen in die Analyse ein", fontsize=12, fontname="hebo")
            y += 18
        page.insert_textbox(pymupdf.Rect(72, y + 10, 523, 800), "Body text of the page. " * 30, fontsize=10)
        self.assertEqual(analyze(doc, ["text"]).font_levels, {})

    def test_heading_continued_in_the_next_block(self):
        from pdf_markdown.extractors.lines import Block, Line, _mark_headings

        first = Line((72, 60, 500, 80), "Graph-based Learning for Code Checking - Exploring the", 16.0, True)
        second = Line((72, 81, 400, 101), "application of Graph Neural Networks", 16.0, True)
        authors = Line((72, 110, 300, 126), "Jane Example, Richard Roe", 13.0, False)  # 1.3 x body: not a heading
        blocks = [Block(first.bbox, [first]), Block(second.bbox, [second]), Block(authors.bbox, [authors])]
        s = self.s
        s.font_levels = {16.0: 3}
        _mark_headings(blocks, 0, s)
        heads = [ln.text for b in blocks for ln in b.lines if ln.heading]
        self.assertEqual(heads, ["Graph-based Learning for Code Checking - Exploring the application of Graph Neural Networks"])
        self.assertEqual([ln.text for b in blocks for ln in b.lines if not ln.heading], ["Jane Example, Richard Roe"])

    def test_long_title_on_two_lines_is_one_heading(self):
        import pymupdf
        from pdf_markdown.extractors.lines import read_page
        from pdf_markdown.structure import analyze

        title = ("Graph-based Learning for Automated Code Checking - Exploring the application "
                 "of Graph Neural Networks for design review")
        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open()
            page = doc.new_page(width=595, height=842)
            self.assertGreater(page.insert_textbox(pymupdf.Rect(72, 60, 523, 170), title, fontsize=16, fontname="hebo"), 0)
            page.insert_textbox(pymupdf.Rect(72, 190, 523, 440), "Body text of the paper. " * 40, fontsize=10)
            path = fixtures._finish(doc, Path(tmp) / "t.pdf")
            doc = pymupdf.open(str(path))
            lines = read_page(doc[0], structure=analyze(doc, ["text"]))
            heads = [ln.text for b in lines.blocks for ln in b.lines if ln.heading]
            doc.close()
        self.assertEqual(heads, [title])


class ConvertStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_structured_pdf(inp / "structured.pdf")
        fixtures.make_tagged_pdf(inp / "tagged.pdf")
        fixtures.make_clause_pdf(inp / "clauses.pdf")
        fixtures.make_vertical_pdf(inp / "vertical.pdf")
        cls.has_hebrew = os.path.isfile(fixtures.HEBREW_FONT)
        if cls.has_hebrew:
            fixtures.make_rtl_pdf(inp / "rtl.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            cls.stats = convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def record(self, slug):
        return json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))

    def test_all_converted(self):
        self.assertEqual(self.stats["failed"], 0)

    def test_running_header_and_page_numbers_are_removed_and_recorded(self):
        md = self.note("structured")
        self.assertNotIn(fixtures.RUNNING_HEADER, md)
        self.assertNotIn("Page 3 of 4", md)
        running = self.record("structured")["running_text"]
        self.assertIn(fixtures.RUNNING_HEADER, [r["text"] for r in running])
        self.assertEqual({r["zone"] for r in running}, {"top", "bottom"})
        self.assertIs(self.record("structured")["running_text_kept"], False)
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta.get("coverage_warnings", []), [])

    def test_bookmark_headings(self):
        md = self.note("structured")
        self.assertIn("\n### 1 Introduction\n", md)
        self.assertIn("\n#### 1.1 Scope of the study\n", md)
        self.assertIn("\n### 2 Method\n", md)
        rec = self.record("structured")
        self.assertEqual(rec["heading_source"], "bookmarks")
        self.assertEqual([o["title"] for o in rec["outline"]], ["1 Introduction", "1.1 Scope of the study", "2 Method"])

    def test_page_labels_in_the_page_line(self):
        md = self.note("structured")
        self.assertIn("## Page 1\n\n*(Page type: `text` · printed page i)*", md)
        self.assertIn("## Page 3\n\n*(Page type: `text` · printed page 1)*", md)
        self.assertEqual(self.record("structured")["pages"][1]["label"], "ii")

    def test_footnote_reference_and_definition(self):
        md = self.note("structured")
        self.assertIn("every minute[^fn-p2-1]", md.replace(" [^fn", "[^fn"))
        self.assertIn(f"[^fn-p2-1]: {fixtures.FOOTNOTE_TEXT}", md)
        self.assertEqual(self.record("structured")["pages"][1]["footnotes"], 1)

    def test_tagged_headings_win_over_font_size(self):
        md = self.note("tagged")
        self.assertIn("\n### Tagged Main Heading\n", md)
        self.assertIn("\n#### Small Sub Heading\n", md)
        self.assertEqual(self.record("tagged")["heading_source"], "tags")

    def test_clauses_in_a_standard(self):
        md = self.note("clauses")
        self.assertIn("\n### 1 Scope\n", md)
        self.assertIn("\n#### 3.1 Fire wall\n", md)
        self.assertIn("\n#### 4.1 General\n", md)
        self.assertNotIn("#### 2.5", md)
        self.assertNotIn("### 1. Concrete", md)
        tree = self.record("clauses")["clauses"]
        self.assertEqual([c["number"] for c in tree], ["1", "2", "3", "3.1", "3.2", "4", "4.1"])
        self.assertEqual(next(c for c in tree if c["number"] == "3.2")["parent"], "c-3")
        anchors = [c["anchor"] for c in tree]
        self.assertIn("clauses#3.1 Fire wall", anchors)

    def test_vertical_text_is_put_into_lines(self):
        md = self.note("vertical")
        self.assertIn("세로쓰기 문장입니다", md)
        self.assertIn("두번째 줄입니다", md)
        self.assertLess(md.index("세로쓰기"), md.index("두번째"))
        self.assertIn("vertical text, put into lines", md)
        self.assertEqual(self.record("vertical")["pages"][0]["direction"], "vertical")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta.get("coverage_warnings", []), [])

    def test_rtl_line_in_logical_order(self):
        if not self.has_hebrew:
            self.skipTest("Arial Hebrew not installed")
        md = self.note("rtl")
        self.assertIn(fixtures.HEBREW_LINE, md)
        self.assertIn("right-to-left text, reordered", md)
        self.assertIn("A Latin line under the Hebrew one keeps its order.", md)
        self.assertEqual(self.record("rtl")["pages"][0]["direction"], "rtl")

    def test_chunks_carry_clause_sections(self):
        lines = (self.out / "clauses" / "clauses.chunks.jsonl").read_text(encoding="utf-8").splitlines()
        sections = [json.loads(line)["section"] for line in lines]
        self.assertTrue(any(s[-1:] == ["3.1 Fire wall"] for s in sections), sections)
        self.assertTrue(any(re.match(r"^3 Terms", s[0]) for s in sections if s))


class KeepRunningTextTests(unittest.TestCase):
    """--keep-running-text: headers and footers stay in the text; headings and footnotes are found as before."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        fixtures.make_structured_pdf(root / "in" / "structured.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            cls.stats = convert_many([str(root / "in")], str(cls.out), keep_running_text=True)
        cls.md = (cls.out / "structured" / "structured.md").read_text(encoding="utf-8")
        cls.rec = json.loads((cls.out / "structured" / "structured.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def pages(self):
        return re.split(r"\n## Page \d+\n", self.md)[1:]

    def test_header_and_footer_stay_on_every_page(self):
        self.assertEqual(self.stats["failed"], 0)
        pages = self.pages()
        self.assertEqual(len(pages), 4)
        for n, text in enumerate(pages, 1):
            self.assertEqual(text.count(fixtures.RUNNING_HEADER), 1, f"page {n}")
            self.assertIn(f"Page {n} of 4", text)
        # printed where they are on the page: the header before the body text, the footer after it
        p1 = pages[0]
        self.assertLess(p1.index(fixtures.RUNNING_HEADER), p1.index("Introduction"))
        self.assertGreater(p1.index("Page 1 of 4"), p1.index("Scope of the study"))

    def test_headings_and_footnotes_unchanged(self):
        self.assertIn("\n### 1 Introduction\n", self.md)
        self.assertIn("\n#### 1.1 Scope of the study\n", self.md)
        self.assertIn("\n### 2 Method\n", self.md)
        heading_lines = [ln for ln in self.md.splitlines() if ln.startswith("#")]
        self.assertFalse([ln for ln in heading_lines if fixtures.RUNNING_HEADER in ln or " of 4" in ln])
        self.assertIn(f"[^fn-p2-1]: {fixtures.FOOTNOTE_TEXT}", self.md)
        self.assertEqual(self.rec["pages"][1]["footnotes"], 1)

    def test_recorded_as_kept_and_self_check_clean(self):
        self.assertIn(fixtures.RUNNING_HEADER, [r["text"] for r in self.rec["running_text"]])
        self.assertIs(self.rec["running_text_kept"], True)
        self.assertEqual(parse_frontmatter(self.md)[0].get("coverage_warnings", []), [])


class KeepRunningTextOptionTests(unittest.TestCase):
    def test_cache_label_changes_only_with_the_flag(self):
        from pdf_markdown.extractors.common import Options
        self.assertEqual(Options().label(), "default/img=auto")  # existing caches stay valid
        self.assertIn("keep-running", Options(keep_running_text=True).label().split("/"))

    def test_cli_flag_reaches_the_converter(self):
        from pdf_markdown.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            pdf = fixtures.make_structured_pdf(Path(tmp) / "in" / "structured.pdf")
            out = Path(tmp) / "out"
            with fixtures.quiet():
                code = main(["convert", str(pdf), "-o", str(out), "--keep-running-text", "--library", "off"])
            self.assertEqual(code, 0)
            rec = json.loads((out / "structured" / "structured.json").read_text(encoding="utf-8"))
            self.assertIs(rec["running_text_kept"], True)


if __name__ == "__main__":
    unittest.main()
