# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown.classifier import PAGE_TYPES, classify_page, classify_page_from_profile


class FakeLLM:
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def check_server(self):
        return True

    def classify_text_and_layout(self, text_sample, image_count, vector_count, table_count=0):
        self.calls += 1
        return self.answer


class ClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._tmp.name)
        cls.pdfs = fixtures.build_all(cls.dir)
        cls.pdfs["garbled"] = fixtures.make_garbled_pdf(cls.dir / "garbled.pdf")
        cls.pdfs["diagram"] = fixtures.make_diagram_pdf(cls.dir / "diagram.pdf")
        cls.pdfs["outlined"] = fixtures.make_outlined_text_pdf(cls.dir / "outlined.pdf")
        cls.pdfs["complex_table"] = fixtures.make_complex_table_pdf(cls.dir / "complex_table.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def page_type(self, name, page=0):
        with fixtures.quiet():
            return classify_page(str(self.pdfs[name]), page)

    def vector_page(self, name, width, height, lines):
        path = self.dir / name
        doc = pymupdf.open()
        page = doc.new_page(width=width, height=height)
        for i in range(lines):
            page.draw_line((50 + i, 100), (50 + i, 300), width=0.2)
        doc.save(str(path))
        doc.close()
        return path

    def test_text(self):
        self.assertEqual(self.page_type("annotated"), "text")

    def test_table(self):
        self.assertEqual(self.page_type("text_table"), "table")
        self.assertEqual(self.page_type("complex_table", 1), "table")

    def test_mixed_raster(self):
        self.assertEqual(self.page_type("figure", 0), "mixed-raster")
        self.assertEqual(self.page_type("figure", 1), "mixed-raster")

    def test_mixed_diagram(self):
        self.assertEqual(self.page_type("diagram"), "mixed-diagram")

    def test_scan(self):
        self.assertEqual(self.page_type("scan"), "scan")

    def test_outlined_text(self):
        self.assertEqual(self.page_type("outlined"), "outlined-text")

    def test_garbled_font(self):
        self.assertEqual(self.page_type("garbled"), "garbled")

    def test_broken_font_maps(self):
        for noise in (False, True):
            path = fixtures.make_broken_font_map_pdf(self.dir / f"broken_{noise}.pdf", noise=noise)
            with fixtures.quiet():
                self.assertEqual(classify_page(str(path), 0), "garbled", noise)

    def test_complex_drawing_is_out_of_scope(self):
        self.assertEqual(self.page_type("drawing"), "vector-drawing")

    def test_vectors_without_text_on_a4_are_kept_as_a_diagram(self):
        self.assertEqual(classify_page(str(self.vector_page("a4.pdf", 595, 842, 260)), 0), "mixed-diagram")

    def test_vectors_on_a_large_sheet_are_a_drawing(self):
        self.assertEqual(classify_page(str(self.vector_page("a1.pdf", 2384, 1684, 260)), 0), "vector-drawing")

    def test_every_type_is_known(self):
        self.assertEqual(
            set(PAGE_TYPES),
            {"text", "table", "mixed-raster", "mixed-diagram", "scan", "searchable-scan", "outlined-text", "garbled",
             "vector-drawing", "handwriting", "xfa-form", "slide", "poster"},
        )


class GreyZoneTests(unittest.TestCase):
    BASE = {
        "text_len": 150,
        "text_sample": "short page",
        "num_images": 1,
        "image_coverage": 0.6,
        "num_vectors": 0,
        "fill_share": 0.0,
        "stroke_share": 0.0,
        "glyph_share": 0.0,
        "table_count": 0,
        "table_share": 0.0,
        "diagram_count": 0,
        "prose_chars": 0,
        "is_oversized_sheet": False,
        "avg_block_chars": 50.0,
        "corruption": {"needs_ocr_fallback": False},
    }

    def classify(self, llm=None, **changes):
        return classify_page_from_profile(dict(self.BASE, **changes), use_llm=llm is not None, llm=llm)

    def test_picture_page_without_llm(self):
        self.assertEqual(self.classify(), "mixed-raster")
        self.assertEqual(self.classify(image_coverage=0.9, text_len=100), "scan")

    def test_llm_decides_scan_or_picture(self):
        llm = FakeLLM(2)
        self.assertEqual(self.classify(llm), "scan")
        self.assertEqual(llm.calls, 1)
        self.assertEqual(self.classify(FakeLLM(1)), "mixed-raster")

    def test_unusable_or_unexpected_answer_falls_back(self):
        self.assertEqual(self.classify(FakeLLM(None)), "mixed-raster")
        self.assertEqual(self.classify(FakeLLM(3)), "mixed-raster")  # "drawing" is not a choice here

    def test_drawing_grey_zone(self):
        zone = dict(num_images=0, image_coverage=0.0, num_vectors=1200, stroke_share=0.9, diagram_count=1, text_len=500)
        self.assertEqual(self.classify(**zone), "mixed-diagram")  # safe default keeps the text
        self.assertEqual(self.classify(FakeLLM(3), **zone), "vector-drawing")

    def test_clear_pages_never_ask_the_llm(self):
        llm = FakeLLM(2)
        self.assertEqual(self.classify(llm, num_images=0, image_coverage=0.0, text_len=500), "text")
        self.assertEqual(llm.calls, 0)


if __name__ == "__main__":
    unittest.main()
