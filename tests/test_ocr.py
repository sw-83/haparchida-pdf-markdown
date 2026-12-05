# SPDX-License-Identifier: AGPL-3.0-only
"""OCR preparation: resolution bands, orientation, deskew, tiles, language."""

import io
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import glyphs, scanprep
from pdf_markdown.converter import convert_many
from pdf_markdown.core import get_ocr_lang, parse_frontmatter
from pdf_markdown.ocr import tesseract_available

HAS_TESSERACT = tesseract_available()


def installed(lang: str) -> bool:
    return HAS_TESSERACT and lang in get_ocr_lang(lang).split("+")


class ScanPrepUnitTests(unittest.TestCase):
    def test_effective_dpi(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open(str(fixtures.make_scan_at_dpi(Path(tmp) / "s.pdf", 200)))
            self.assertAlmostEqual(scanprep.effective_dpi(doc[0]), 200, delta=2)
            doc.close()

    def test_no_image_no_dpi(self):
        doc = pymupdf.open()
        page = doc.new_page()
        self.assertIsNone(scanprep.effective_dpi(page))

    def _image(self, angle):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open(str(fixtures.make_scan_at_dpi(Path(tmp) / "s.pdf", 300, angle=angle)))
            img = Image.open(io.BytesIO(doc[0].get_pixmap(dpi=300).tobytes("png"))).convert("L")
            doc.close()
        return img

    def test_deskew_angle(self):
        self.assertAlmostEqual(scanprep.deskew_angle(self._image(3.0)), -3.0, delta=0.6)
        self.assertEqual(scanprep.deskew_angle(self._image(0.0)), 0.0)

    def test_tiles_stay_under_the_limit(self):
        rect = pymupdf.Rect(0, 0, 2384, 3370)  # A0
        tiles = scanprep.tile_boxes(rect, 300, 4000)
        self.assertGreater(len(tiles), 1)
        for t in tiles:
            self.assertLessEqual(t.width * 300 / 72, 4000 + 1)
            self.assertLessEqual(t.height * 300 / 72, 4000 + 1)
        self.assertAlmostEqual(sum(t.get_area() for t in tiles), rect.get_area(), delta=1)
        self.assertEqual(scanprep.tile_boxes(pymupdf.Rect(0, 0, 595, 842), 300, 4000), [pymupdf.Rect(0, 0, 595, 842)])

    def test_language_of_latin_text(self):
        langs = ["eng", "deu", "fra", "spa", "ita", "nld"]
        self.assertEqual(scanprep.detect_language("Die Prufung der Unterlagen ist fur das Buro wichtig und nicht neu.", langs), "deu")
        self.assertEqual(scanprep.detect_language("Les plans de la façade sont dans le dossier et une copie est pour le client.", langs), "fra")
        self.assertIsNone(scanprep.detect_language("The plans of the facade are in the folder and a copy is for the client.", langs))
        self.assertIsNone(scanprep.detect_language("Die Prufung der Unterlagen ist fur das Buro wichtig.", ["eng"]))  # not installed

    def test_script_packs(self):
        langs = ["eng", "kor", "kor_vert", "jpn", "chi_sim", "ara"]
        self.assertEqual(scanprep.script_langs("Hangul", langs), ["kor"])
        self.assertEqual(scanprep.script_langs("Japanese", langs), ["jpn"])
        self.assertEqual(scanprep.script_langs("HanS", langs), ["chi_sim"])
        self.assertEqual(scanprep.script_langs("Arabic", langs), ["ara"])
        self.assertEqual(scanprep.script_langs("Latin", langs), [])
        self.assertEqual(scanprep.script_langs("Hebrew", langs), [])  # not installed
        self.assertEqual(scanprep.vertical_pack("kor", langs), "kor_vert")
        self.assertIsNone(scanprep.vertical_pack("jpn", langs))


class GlyphVoteTests(unittest.TestCase):
    """The glyph dictionary: each glyph shape (or font glyph) takes the letter most OCR readings gave it."""

    KEYS = {"Gebäude": "G e b AE u d e", "Gebaude": "G e b AE u d e", "Wärme": "W AE r m e", "Häuser": "H AE u s e r"}

    def pairs(self, words):
        return [(w, self.KEYS[w].split()) for w in words]

    def test_the_majority_reading_rewrites_the_minority(self):
        pairs = self.pairs(["Gebäude", "Wärme", "Häuser", "Gebaude"])
        found = glyphs.vote(pairs)
        self.assertEqual(found["AE"], "ä")
        self.assertEqual(glyphs.respell("Gebaude", self.KEYS["Gebaude"].split(), found), "Gebäude")

    def test_too_few_readings_change_nothing(self):
        found = glyphs.vote(self.pairs(["Gebäude", "Gebaude"]))  # 2 readings: below the minimum of 3
        self.assertNotIn("AE", found)
        self.assertEqual(glyphs.respell("Gebaude", self.KEYS["Gebaude"].split(), found), "Gebaude")

    def test_a_split_vote_changes_nothing(self):
        found = glyphs.vote(self.pairs(["Gebäude", "Wärme", "Gebaude", "Gebaude"]))  # 2 of 4 = 50 %
        self.assertNotIn("AE", found)

    def test_two_letters_with_one_shape_are_left_alone(self):
        """Capital I and small l are one shape in many sans-serif fonts; OCR tells them apart by
        context, so a shape read both ways again and again is not respelled."""
        pairs = [("lot", ["IL", "o", "t"])] * 10 + [("In", ["IL", "n"])] * 4
        self.assertNotIn("IL", glyphs.vote(pairs))
        rare = [("lot", ["IL", "o", "t"])] * 60 + [("Iot", ["IL", "o", "t"])]  # a single misreading
        self.assertEqual(glyphs.vote(rare)["IL"], "l")

    def test_a_word_whose_glyphs_do_not_match_is_left_alone(self):
        found = glyphs.vote(self.pairs(["Gebäude", "Wärme", "Häuser"]))
        self.assertEqual(glyphs.respell("Gebaude", ["G", "e"], found), "Gebaude")


@unittest.skipUnless(HAS_TESSERACT, "Tesseract is not installed")
class GlyphPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_outlined_text_pdf(inp / "outlined.pdf")
        fixtures.make_broken_font_map_pdf(inp / "broken.pdf")
        fixtures.make_broken_font_map_pdf(inp / "noise.pdf", noise=True)
        cls.inp, cls.out = inp, root / "out"
        with fixtures.quiet():
            convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def page_record(self, slug):
        return json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))["pages"][0]

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def test_outlined_glyphs_pair_with_the_ocr_words(self):
        page = self.page_record("outlined")
        self.assertEqual(page["type"], "outlined-text")
        self.assertGreaterEqual(page["ocr_prep"]["glyph_dictionary"]["words"], 0.9)
        self.assertIn(fixtures.OUTLINED_TEXT, self.note("outlined"))

    def test_broken_font_map_is_decoded_from_the_text_layer(self):
        for slug in ("broken", "noise"):
            page = self.page_record(slug)
            self.assertEqual(page["type"], "garbled", slug)
            self.assertGreaterEqual(page["ocr_prep"]["decoded"], 0.9, slug)
            body = self.note(slug)
            self.assertIn("Broken font map decoded", body)
            for line in [fixtures.BROKEN_MAP_HEADING] + fixtures.BROKEN_MAP_LINES:
                self.assertIn(line, body, slug)
            self.assertNotIn("\ufffd", body)

    def test_decoding_is_refused_when_it_disagrees_with_ocr(self):
        doc = pymupdf.open(self.inp / "broken.pdf")
        wrong = scanprep.read_page(doc[0], state={}, scanned=False)
        for item in wrong.ocr.items:  # OCR that reads every word differently
            item.text = "x" * len(item.text)
        self.assertIsNone(glyphs.decode_garbled(doc[0], wrong.ocr, wrong.image, scanprep.OCR_DPI / 72))


@unittest.skipUnless(HAS_TESSERACT, "Tesseract is not installed")
class ReadPageTests(unittest.TestCase):
    def test_rendered_vector_pages_are_not_turned_or_straightened(self):
        """Outlined or garbled pages are rendered from vectors: never skewed or turned, so the
        orientation check runs once per document (for the script) and the deskew search not at all."""
        doc = pymupdf.open()
        for _ in range(3):
            doc.new_page().insert_text((72, 100), "The plans of the facade are in the folder.", fontsize=14)
        calls = {"orientation": 0, "straighten": 0}
        real_orientation, real_straighten = scanprep.orientation, scanprep.straighten

        def counting_orientation(img):
            calls["orientation"] += 1
            return real_orientation(img)

        def counting_straighten(img):
            calls["straighten"] += 1
            return real_straighten(img)

        scanprep.orientation, scanprep.straighten = counting_orientation, counting_straighten
        try:
            state = {}
            readings = [scanprep.read_page(doc[i], state=state, scanned=False) for i in range(3)]
        finally:
            scanprep.orientation, scanprep.straighten = real_orientation, real_straighten
        self.assertEqual(calls, {"orientation": 1, "straighten": 0})
        self.assertTrue(all("facade" in r.ocr.text for r in readings))
        self.assertTrue(all(r.rotation == 0 and r.skew == [] for r in readings))


@unittest.skipUnless(HAS_TESSERACT, "Tesseract is not installed")
class ConvertOcrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_scan_at_dpi(inp / "dpi100.pdf", 100)
        fixtures.make_scan_at_dpi(inp / "dpi200.pdf", 200)
        fixtures.make_scan_at_dpi(inp / "dpi300.pdf", 300)
        fixtures.make_scan_at_dpi(inp / "skewed.pdf", 300, angle=3.0)
        fixtures.make_scan_at_dpi(inp / "turned.pdf", 300, turn=90)
        fixtures.make_scan_at_dpi(inp / "german.pdf", 300, text=fixtures.GERMAN_SCAN_TEXT)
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

    def test_below_150_dpi_is_not_converted(self):
        md = self.note("dpi100")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta["not_converted_pages"], [1])
        self.assertIn("resolution below 150 dpi", md)
        self.assertIn("![Page 1](assets/", md)  # the page image is kept
        self.assertEqual(self.record("dpi100")["pages"][0]["dpi"], 100)

    def test_150_to_299_dpi_gets_a_warning(self):
        md = self.note("dpi200")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta["low_resolution_pages"], [1])
        self.assertIn("Low resolution (200 dpi)", md)
        self.assertIn("contractor", md.lower())

    def test_300_dpi_is_fine(self):
        meta = parse_frontmatter(self.note("dpi300"))[0]
        self.assertNotIn("low_resolution_pages", meta)
        self.assertNotIn("not_converted_pages", meta)

    def test_skewed_scan_is_straightened(self):
        md = self.note("skewed").lower()
        for word in ("scaffolding", "contractor", "windows"):
            self.assertIn(word, md)

    @unittest.skipUnless(installed("osd"), "Tesseract's osd data is not installed")
    def test_sideways_scan_is_turned(self):
        md = self.note("turned").lower()
        for word in ("scaffolding", "contractor", "windows"):
            self.assertIn(word, md)

    @unittest.skipUnless(installed("deu"), "Tesseract's German data is not installed")
    def test_german_scan_gets_the_german_pack(self):
        md = self.note("german")
        for word in ("Änderungen", "Gebäude", "Prüfung", "Maßnahmen"):
            self.assertIn(word, md)
        self.assertEqual(self.record("german")["pages"][0]["ocr_lang"], "eng+deu")


if __name__ == "__main__":
    unittest.main()
