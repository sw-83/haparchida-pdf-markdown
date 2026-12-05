# SPDX-License-Identifier: AGPL-3.0-only
"""Slides (plain decks, notes pages, handouts) and posters."""

import json
import re
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import layouts
from pdf_markdown.converter import convert_many
from pdf_markdown.core import parse_frontmatter


class BulletTests(unittest.TestCase):
    def test_bullet_glyphs(self):
        self.assertEqual(layouts.bullet("• First point"), "First point")
        self.assertEqual(layouts.bullet("· First point"), "First point")  # base-14 fonts draw • as ·
        self.assertEqual(layouts.bullet(" Wingdings bullet"), "Wingdings bullet")
        self.assertEqual(layouts.bullet("– a detail"), "a detail")
        self.assertEqual(layouts.bullet("- a detail"), "a detail")
        self.assertEqual(layouts.bullet("•"), "")  # the glyph alone (its text is a line of its own)

    def test_not_bullets(self):
        self.assertIsNone(layouts.bullet("-5 % less energy"))
        self.assertIsNone(layouts.bullet("Normal text"))
        self.assertIsNone(layouts.bullet(""))


class SlideTitleTests(unittest.TestCase):
    @staticmethod
    def line(box, text, size):
        from pdf_markdown.extractors.lines import Line

        return Line(box, text, size)

    def test_glyph_set_apart_is_joined_to_its_text(self):
        glyph = self.line((80, 218, 86, 246), "·", 20.0)
        text = self.line((110, 218, 211, 246), "Bullet apart", 20.0)
        kept = layouts.attach_bullets([glyph, text])
        self.assertEqual([(ln.text, ln.bbox[0]) for ln in kept], [("· Bullet apart", 80)])

    def test_title_is_the_largest_text_on_top(self):
        frame = (0, 0, 960, 540)
        lines = [self.line((60, 50, 500, 90), "Results of the", 32.0), self.line((60, 92, 500, 130), "Survey", 32.0),
                 self.line((80, 160, 400, 185), "· First point", 20.0), self.line((80, 200, 400, 225), "Plain text", 20.0)]
        self.assertEqual([ln.text for ln in layouts.slide_title(lines, frame)], ["Results of the", "Survey"])

    def test_title_close_to_the_body_size(self):
        frame = (0, 0, 842, 595)
        lines = [self.line((51, 97, 463, 115), "STUDIENDESIGN: ABLAUF DER BEFRAGUNG", 18.36),
                 self.line((51, 176, 783, 192), "Der vorliegende Bericht ist das Ergebnis einer Befragung", 15.8),
                 self.line((51, 197, 615, 213), "politischen Themen, an der sich die Kammern beteiligten", 15.8)]
        self.assertEqual([ln.text for ln in layouts.slide_title(lines, frame)], ["STUDIENDESIGN: ABLAUF DER BEFRAGUNG"])

    def test_divider_slide_title_on_two_lines(self):
        frame = (0, 0, 842, 595)
        lines = [self.line((228, 229, 700, 256), "BEDEUTUNG VON DIN-NORMEN FÜR DIE", 28.1),
                 self.line((264, 260, 543, 288), "TÄGLICHE ARBEIT", 28.1)]
        self.assertEqual([ln.text for ln in layouts.slide_title(lines, frame, body_size=16.0)],
                         ["BEDEUTUNG VON DIN-NORMEN FÜR DIE", "TÄGLICHE ARBEIT"])
        self.assertEqual(layouts.slide_title(lines, frame, body_size=28.0), [])  # as large as the body text

    def test_slide_footer_higher_than_a_page_footer_is_running_text(self):
        from pdf_markdown.structure import analyze

        doc = pymupdf.open()
        for n in range(1, 5):
            page = doc.new_page(width=842, height=595)
            page.insert_text((51, 110), f"Slide title {n}", fontsize=18)
            page.insert_text((51, 200), f"Body text of slide {n} with some words.", fontsize=16)
            page.insert_text((100, 508), "Survey 2025 / Report", fontsize=8)  # at 85 % of the height
        s = analyze(doc, ["slide"] * 4)
        self.assertIn("survey # / report", {r["pattern"] for r in s.running_text})
        self.assertNotIn("slide title #", {r["pattern"] for r in s.running_text})

    def test_no_title_when_nothing_stands_out(self):
        frame = (0, 0, 960, 540)
        lines = [self.line((60, 50, 500, 75), "Same size text", 20.0), self.line((60, 90, 500, 115), "More text", 20.0)]
        self.assertEqual(layouts.slide_title(lines, frame), [])
        self.assertEqual([ln.text for ln in layouts.slide_title(lines[:1], frame)], ["Same size text"])  # a divider slide


class XYCutTests(unittest.TestCase):
    def test_banner_columns_footer(self):
        boxes = {
            "banner": (50, 50, 950, 100),
            "c1a": (50, 150, 300, 300), "c1b": (50, 320, 300, 500),
            "c2a": (350, 150, 600, 300), "c2b": (350, 320, 600, 500),
            "c3": (650, 150, 950, 500),
            "footer": (50, 550, 950, 580),
        }
        stored = ["c3", "c2b", "banner", "footer", "c1b", "c2a", "c1a"]
        order = layouts.xy_order([boxes[k] for k in stored])
        self.assertEqual([stored[i] for i in order], ["banner", "c1a", "c1b", "c2a", "c2b", "c3", "footer"])

    def test_title_narrower_than_the_columns(self):
        boxes = {
            "title": (80, 83, 1080, 182), "authors": (80, 206, 781, 250),
            "h1": (80, 377, 347, 432), "t1": (80, 460, 559, 777),
            "h2": (602, 377, 778, 432), "t2": (602, 460, 1081, 812),
            "h3": (1124, 377, 1302, 432), "t3": (1124, 460, 1598, 847),
            "footer": (80, 2274, 700, 2307),
        }
        stored = ["h3", "t3", "title", "authors", "h1", "t1", "h2", "t2", "footer"]
        order = layouts.xy_order([boxes[k] for k in stored])
        self.assertEqual([stored[i] for i in order], ["title", "authors", "h1", "t1", "h2", "t2", "h3", "t3", "footer"])

    def test_longer_first_column(self):
        boxes = {"a1": (50, 100, 300, 300), "a2": (350, 100, 600, 300), "b1": (50, 330, 300, 500)}
        stored = ["b1", "a2", "a1"]
        order = layouts.xy_order([boxes[k] for k in stored])
        self.assertEqual([stored[i] for i in order], ["a1", "b1", "a2"])

    def test_one_column_is_top_to_bottom(self):
        boxes = [(50, 300, 500, 320), (50, 100, 500, 120), (50, 200, 300, 220)]
        self.assertEqual(layouts.xy_order(boxes), [1, 2, 0])


class FrameTests(unittest.TestCase):
    def test_handout_frames_in_reading_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open(str(fixtures.make_handout_pdf(Path(tmp) / "h.pdf")))
            frames = layouts.slide_frames(doc[0])
            doc.close()
        self.assertEqual(len(frames), 3)
        self.assertEqual([round(f[1]) for f in frames], [80, 320, 560])

    def test_a_scanned_slide_counts_as_a_slide(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open(str(fixtures.make_slide_deck_pdf(Path(tmp) / "d.pdf")))
            layout = layouts.analyze(doc, ["scan", "text", "text"])
            doc.close()
        self.assertEqual(layout.kind, "slides")
        self.assertEqual({p: pl.first_slide for p, pl in layout.pages.items()}, {1: 2, 2: 3})
        self.assertEqual(layout.summary(), "slides (3 slides)")

    def test_a_photo_is_not_a_slide_frame_with_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = pymupdf.open(str(fixtures.make_photo_report_pdf(Path(tmp) / "p.pdf")))
            layout = layouts.analyze(doc, ["mixed-raster"] * len(doc))
            doc.close()
        self.assertEqual(layout.kind, "document")


class ConvertLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_slide_deck_pdf(inp / "deck.pdf")
        fixtures.make_notes_pages_pdf(inp / "notes.pdf")
        fixtures.make_handout_pdf(inp / "handout.pdf")
        fixtures.make_poster_pdf(inp / "poster.pdf")
        fixtures.make_landscape_report_pdf(inp / "landscape.pdf")
        fixtures.make_photo_report_pdf(inp / "photos.pdf")
        fixtures.make_rotated_deck_pdf(inp / "rotated.pdf")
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

    def test_slide_deck(self):
        md = self.note("deck")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta["layout"], "slides")
        self.assertEqual(meta["page_types"], ["slide"] * 3)
        for n, title in enumerate(fixtures.SLIDE_TITLES, 1):
            self.assertIn(f"### Slide {n}: {title}", md)
        self.assertIn("- First point of slide 2\n  - a detail under it\n- Second point", md)
        self.assertNotIn(fixtures.SLIDE_FOOTER, md)  # repeated footer and slide numbers are removed
        rec = self.record("deck")
        self.assertEqual(rec["layout"], "slides")
        self.assertEqual(rec["pages"][0]["content"], "text")  # the type the page had before the layout

    def test_rotated_pages_are_read_as_displayed(self):
        md = self.note("rotated")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta["page_types"], ["slide"] * 3)
        self.assertIn("### Slide 1: ==Project Kick-off==[^p1-1]", md)  # the highlight sits in the title
        for n, title in enumerate(fixtures.SLIDE_TITLES[1:], 2):
            self.assertIn(f"### Slide {n}: {title}", md)
        self.assertIn("- First point of slide 2\n  - a detail under it", md)
        self.assertEqual(meta["annotations"], 1)  # the highlight is read before the page is turned
        self.assertNotIn("annotations_unplaced", meta)
        self.assertEqual([p["rotation"] for p in self.record("rotated")["pages"]], [90, 90, 90])

    def test_notes_pages(self):
        md = self.note("notes")
        self.assertIn("### Slide 2: Results of the Survey", md)
        self.assertIn("#### Notes", md)
        slide, notes = md.split("## Page 2", 1)[1].split("#### Notes", 1)
        self.assertIn("- First point", slide)
        self.assertIn("Speaker notes for this slide", notes.split("## Page 3")[0])
        self.assertNotIn("Speaker notes", slide)

    def test_handout_is_split_into_slides(self):
        md = self.note("handout")
        heads = re.findall(r"^### Slide (\d+): (.+)$", md, flags=re.M)
        self.assertEqual(heads, [(str(n), f"Topic {n}") for n in range(1, 7)])
        self.assertNotIn("assets/handout_p1_diagram", md)  # slide frames and note lines are not saved as diagrams

    def test_poster_reads_column_by_column(self):
        md = self.note("poster")
        meta = parse_frontmatter(md)[0]
        self.assertEqual(meta["layout"], "poster")
        self.assertEqual(meta["page_types"], ["poster"])
        order = [md.index(s) for s in (fixtures.POSTER_TITLE, "1 Introduction", "Deep plan offices", "2 Method",
                                       "We measured", "3 Results", "Light shelves", "Example University 2026")]
        self.assertEqual(order, sorted(order))
        picture = md.index("assets/poster_p1_img")  # the picture in column 2 stays in column 2
        self.assertLess(md.index("We measured"), picture)
        self.assertLess(picture, md.index("3 Results"))
        self.assertIn("Poster preview (page 1)", md)
        preview = re.search(r"!\[Poster preview\]\(assets/([^)]+)\)", md).group(1)
        with pymupdf.open(str(self.out / "poster" / "assets" / preview)) as img:
            self.assertLessEqual(max(img[0].rect.width, img[0].rect.height), 2400)

    def test_ordinary_documents_keep_their_layout(self):
        for slug in ("landscape", "photos"):
            meta = parse_frontmatter(self.note(slug))[0]
            self.assertNotIn("layout", meta, slug)
            self.assertNotIn("slide", meta["page_types"], slug)
            self.assertEqual(self.record(slug)["layout"], "document")


if __name__ == "__main__":
    unittest.main()
