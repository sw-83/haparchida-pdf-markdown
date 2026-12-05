# SPDX-License-Identifier: AGPL-3.0-only
import csv
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pymupdf

import fixtures
from pdf_markdown.converter import CACHE_NAME, LOG_NAME, convert_many
from pdf_markdown.core import configure_tesseract, parse_frontmatter
from pdf_markdown.coverage import COVERAGE_MARKER
from pdf_markdown.outcome_audit import scan_outputs


def convert(inputs, out, **kwargs):
    with fixtures.quiet():
        return convert_many([str(i) for i in inputs], str(out), **kwargs)


class ConvertFolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.inp = cls.root / "input"
        cls.out = cls.root / "output"
        fixtures.build_all(cls.inp)
        cls.stats = convert([cls.inp], cls.out)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def test_all_converted(self):
        self.assertEqual(self.stats["converted"], 5)
        self.assertEqual(self.stats["failed"], 0)
        for slug in ("text_table", "figure", "plans_drawing", "scan", "annotated"):
            self.assertTrue((self.out / slug / f"{slug}.md").is_file(), slug)

    def test_front_matter(self):
        meta, body = parse_frontmatter(self.note("plans_drawing"))
        self.assertEqual(meta["doc_type"], "vector-drawing")
        self.assertEqual(meta["page_types"], ["vector-drawing"])
        self.assertEqual(meta["not_converted_pages"], [1])
        self.assertEqual(meta["source_rel_path"], "plans/drawing.pdf")
        self.assertEqual(meta["created"], "2026-01-15")
        self.assertEqual(meta["engine"], "default")
        self.assertEqual(meta["llm"], "off")
        self.assertEqual(len(meta["source_sha256"]), 64)
        self.assertIn("pdf_markdown/vector-drawing", meta["tags"])
        self.assertTrue(body.lstrip().startswith("# drawing"))

    def test_table_is_markdown_and_csv(self):
        md = self.note("text_table")
        self.assertIn("| Room | Area (m2) | Floor |", md)
        self.assertIn("| Office 2 | 18.0 | 1 |", md)
        self.assertEqual(md.count("Office 2"), 1)  # table text is not repeated as prose
        self.assertEqual(parse_frontmatter(md)[0]["tables"], 1)
        with open(self.out / "text_table" / "tables" / "text_table_p01_t1.csv", encoding="utf-8-sig", newline="") as fh:
            self.assertEqual(list(csv.reader(fh)), fixtures.TABLE_ROWS)
        self.assertIn("](tables/text_table_p01_t1.csv)", md)

    def test_repeated_figure_is_stored_once(self):
        assets = list((self.out / "figure" / "assets").iterdir())
        self.assertEqual(len(assets), 1)
        self.assertEqual(self.note("figure").count(f"(assets/{assets[0].name})"), 2)

    def test_complex_drawing_is_out_of_scope(self):
        md = self.note("plans_drawing")
        self.assertIn("Complex vector drawing: not converted (out of scope)", md)
        self.assertIn("(assets/plans_drawing_p1_preview.png)", md)
        self.assertNotIn("Scale 1:100", md)  # labels and title block are not extracted
        self.assertEqual([f.suffix for f in (self.out / "plans_drawing" / "assets").iterdir()], [".png"])

    def test_annotations_inline_and_in_their_note(self):
        annot = (self.out / "annotated" / "annotated_annotations.md").read_text(encoding="utf-8")
        self.assertIn(f"> {fixtures.HIGHLIGHT_PHRASE}", annot)
        self.assertIn(fixtures.HIGHLIGHT_COMMENT, annot)
        self.assertIn(fixtures.HIGHLIGHT_AUTHOR, annot)
        self.assertIn("[[annotated]]", annot)
        md = self.note("annotated")
        self.assertIn("[[annotated_annotations]]", md)
        self.assertIn(f"=={fixtures.HIGHLIGHT_PHRASE}==[^p1-1]", md)
        self.assertIn(f"[^p1-1]: **Highlight**", md)
        self.assertEqual(parse_frontmatter(md)[0]["annotations"], 2)

    @unittest.skipUnless(configure_tesseract(), "tesseract not installed")
    def test_scan_is_ocred(self):
        self.assertIn("SCANNED", self.note("scan").upper())

    def test_no_absolute_paths_in_output(self):
        forbidden = {str(self.root), str(self.root.resolve()), str(Path.home())}
        for f in self.out.rglob("*"):
            if f.is_file() and f.suffix in (".md", ".json", ".log", ".csv"):
                text = f.read_text(encoding="utf-8", errors="replace")
                for bad in forbidden:
                    self.assertNotIn(bad, text, f"{bad} found in {f.name}")

    def test_cache_and_log_written(self):
        self.assertTrue((self.out / CACHE_NAME).is_file())
        self.assertTrue((self.out / LOG_NAME).is_file())


class FeatureTests(unittest.TestCase):
    """Tables over a page break, diagrams, outlined text, every annotation type, figures."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        for name in ("complex_table", "diagram", "outlined_text", "annotation_set", "captioned_figure"):
            getattr(fixtures, f"make_{name}_pdf")(cls.root / "in" / f"{name}.pdf")
        cls.out = cls.root / "out"
        cls.stats = convert([cls.root / "in"], cls.out)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return parse_frontmatter((self.out / slug / f"{slug}.md").read_text(encoding="utf-8"))

    def test_all_converted_and_audit_is_clean(self):
        self.assertEqual((self.stats["converted"], self.stats["failed"]), (5, 0))
        report = scan_outputs(self.out)
        self.assertEqual((report["missing_assets"], report["orphaned_assets"]), ([], []))
        self.assertEqual(report["coverage_warnings"], [])

    def test_table_over_a_page_break(self):
        meta, body = self.note("complex_table")
        self.assertEqual(meta["page_types"], ["table", "table"])
        self.assertEqual(meta["tables"], 1)
        self.assertNotIn("coverage_warnings", meta)
        self.assertNotIn("table_warnings", meta)
        self.assertIn(f"### {fixtures.TABLE_CAPTION}", body)
        self.assertIn(f"> Text in the table area outside the cells: {fixtures.OUTSIDE_CELL_TEXT}", body)
        self.assertIn("continues on this page; its rows were joined into the table on page 1", body)
        csvs = list((self.out / "complex_table" / "tables").iterdir())
        self.assertEqual(len(csvs), 1)
        with open(csvs[0], encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh))
        for row in fixtures.SPLIT_ROWS_P1 + fixtures.SPLIT_ROWS_P2:
            self.assertIn(row, rows)

    def test_simple_diagram_becomes_an_image_with_its_text(self):
        """The three boxes joined by arrows are a flowchart: its text is in the Mermaid code,
        which takes the place of the collapsed text list."""
        meta, body = self.note("diagram")
        self.assertEqual(meta["page_types"], ["mixed-diagram"])
        self.assertIn("(assets/diagram_p1_diagram1.png)", body)
        self.assertIn('```mermaid\nflowchart LR\n    n1["Start"]\n    n2["Check input"]\n    n3["Finish"]', body)
        self.assertNotIn("> [!note]- Text in figure 1.1", body)
        self.assertIn("The flowchart above shows the review steps.", body)

    @unittest.skipUnless(configure_tesseract(), "tesseract not installed")
    def test_outlined_text_is_read_by_ocr(self):
        meta, body = self.note("outlined_text")
        self.assertEqual(meta["page_types"], ["outlined-text"])
        self.assertIn(fixtures.OUTLINED_TEXT, body)
        self.assertNotIn("ocr_low_confidence", meta)

    def test_every_annotation_type(self):
        meta, body = self.note("annotation_set")
        self.assertEqual(meta["annotations"], 15)  # 14 annotations + 1 reply
        self.assertIn("==original windows.==[^p1-1]", body)
        self.assertIn("~~was removed in the last review.~~", body)
        self.assertIn(fixtures.REPLY_TEXT, body)
        for label in ("**Note**", "**Text box**", "**Ink**", "**Stamp**", "**Insertion mark**", "**Attachment**"):
            self.assertIn(label, body)

    def test_figure_caption_mask_and_text(self):
        meta, body = self.note("captioned_figure")
        self.assertEqual(meta["page_types"], ["mixed-raster"])
        self.assertIn(f"![{fixtures.FIGURE_CAPTION}](assets/captioned_figure_p1_img1.png)", body)
        self.assertIn(f"*{fixtures.FIGURE_CAPTION}*", body)
        self.assertEqual(body.count(fixtures.FIGURE_CAPTION), 2)  # alt text and caption, not again as prose
        img2 = self.out / "captioned_figure" / "assets" / "captioned_figure_p1_img2.png"
        self.assertEqual(pymupdf.Pixmap(str(img2)).alpha, 1)  # soft mask kept as alpha
        if configure_tesseract():
            self.assertIn(fixtures.FIGURE_SIGN, body)
            self.assertIn("> [!note]- Text in Figure 1 (OCR)", body)  # named as in the caption


class CoverageWarningTests(unittest.TestCase):
    def test_lost_text_is_flagged_in_note_front_matter_and_audit(self):
        from pdf_markdown.extractors import text_layer

        real = text_layer.assemble

        def lossy(blocks, elements, **_kw):  # simulate an extraction that drops the first block
            return real(blocks[1:], elements)

        with tempfile.TemporaryDirectory() as tmp:
            fixtures.make_captioned_figure_pdf(Path(tmp) / "in" / "a.pdf")
            with mock.patch.object(text_layer, "assemble", lossy):
                convert([Path(tmp) / "in"], Path(tmp) / "out", image_text="off")
            meta, body = parse_frontmatter((Path(tmp) / "out" / "a" / "a.md").read_text(encoding="utf-8"))
            self.assertEqual(meta["coverage_warnings"], [1])
            self.assertIn(COVERAGE_MARKER, body)
            self.assertIn("**Possible missing text:** page(s) 1", body)
            self.assertEqual(scan_outputs(Path(tmp) / "out")["coverage_warnings"], [("a", [1])])


class CacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        fixtures.make_text_table_pdf(self.root / "in" / "a.pdf")
        fixtures.make_figure_pdf(self.root / "in" / "b.pdf")

    def tearDown(self):
        self._tmp.cleanup()

    def test_second_run_is_cached_and_force_reconverts(self):
        out = self.root / "out"
        self.assertEqual(convert([self.root / "in"], out)["converted"], 2)
        second = convert([self.root / "in"], out)
        self.assertEqual((second["converted"], second["cached"]), (0, 2))
        self.assertEqual(convert([self.root / "in"], out, force=True)["converted"], 2)

    def test_changed_mode_reconverts(self):
        out = self.root / "out"
        convert([self.root / "in"], out)
        self.assertEqual(convert([self.root / "in"], out, engine="alt")["converted"], 2)
        self.assertEqual(convert([self.root / "in"], out, engine="alt", ocr_lang="deu+eng")["converted"], 2)
        self.assertEqual(convert([self.root / "in"], out, engine="alt", ocr_lang="deu+eng")["cached"], 2)

    def test_changed_pdf_reconverts(self):
        out = self.root / "out"
        convert([self.root / "in"], out)
        fixtures.make_annotated_pdf(self.root / "in" / "a.pdf")
        stats = convert([self.root / "in"], out)
        self.assertEqual((stats["converted"], stats["cached"]), (1, 1))

    def test_dry_run_writes_nothing(self):
        out = self.root / "dry"
        stats = convert([self.root / "in"], out, dry_run=True)
        self.assertEqual(stats["converted"], 0)
        self.assertFalse(out.exists())


class EdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_same_name_from_two_folders_gets_two_outputs(self):
        a = fixtures.make_text_table_pdf(self.root / "a" / "report.pdf")
        b = fixtures.make_figure_pdf(self.root / "b" / "report.pdf")
        out = self.root / "out"
        self.assertEqual(convert([a, b], out)["converted"], 2)
        folders = sorted(p.name for p in out.iterdir() if p.is_dir() and not p.name.startswith("_"))
        self.assertEqual(len(folders), 2)
        self.assertIn("report", folders)

    def test_broken_pdf_does_not_stop_the_batch(self):
        (self.root / "in").mkdir()
        (self.root / "in" / "broken.pdf").write_bytes(b"not a pdf at all")
        fixtures.make_text_table_pdf(self.root / "in" / "ok.pdf")
        stats = convert([self.root / "in"], self.root / "out")
        self.assertEqual((stats["converted"], stats["failed"]), (1, 1))

    def test_password_protected_pdf_is_skipped(self):
        src = fixtures.make_text_table_pdf(self.root / "plain.pdf")
        locked = self.root / "in" / "locked.pdf"
        locked.parent.mkdir()
        doc = pymupdf.open(str(src))
        doc.save(str(locked), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="user", owner_pw="owner")
        doc.close()
        stats = convert([locked], self.root / "out")
        self.assertEqual((stats["skipped"], stats["converted"]), (1, 0))

    def test_hidden_folders_and_output_inside_input_are_ignored(self):
        fixtures.make_text_table_pdf(self.root / "in" / "visible.pdf")
        fixtures.make_text_table_pdf(self.root / "in" / ".hidden" / "secret.pdf")
        out = self.root / "in" / "converted"
        convert([self.root / "in"], out)
        shutil.copy(self.root / "in" / "visible.pdf", out / "copy.pdf")
        stats = convert([self.root / "in"], out)
        self.assertEqual(stats["cached"], 1)
        self.assertEqual(stats["converted"], 0)
        self.assertFalse((out / "secret").exists())

    def test_missing_input_is_reported(self):
        stats = convert([self.root / "nope.pdf"], self.root / "out")
        self.assertEqual(stats["missing_inputs"], 1)

    def test_alt_engine(self):
        fixtures.build_all(self.root / "in")
        stats = convert([self.root / "in"], self.root / "out", engine="alt")
        self.assertEqual((stats["converted"], stats["failed"]), (5, 0))
        md = (self.root / "out" / "text_table" / "text_table.md").read_text(encoding="utf-8")
        self.assertIn("| Office 1 | 24.5 | 1 |", md)


if __name__ == "__main__":
    unittest.main()
