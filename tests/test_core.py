# SPDX-License-Identifier: AGPL-3.0-only
import contextlib
import io
import unittest

from pdf_markdown.core import (
    clean_extracted_text,
    configure_tesseract,
    detect_text_corruption,
    dump_frontmatter,
    get_ocr_lang,
    parse_frontmatter,
    sanitize_doc_stem,
    set_ocr_lang,
)
from pdf_markdown.extractors.common import tidy_llm_markdown


class CleanTextTests(unittest.TestCase):
    def test_ligatures_and_nbsp(self):
        self.assertEqual(clean_extracted_text("\ufb01le\u00a0\ufb02ow"), "file flow")

    def test_control_bullets_become_list_items(self):
        self.assertEqual(clean_extracted_text("\x01 first\n\x01 second"), "- first\n- second")

    def test_control_bytes_removed(self):
        self.assertEqual(clean_extracted_text("a\x07b\x08c"), "abc")

    def test_toc_leaders_collapsed(self):
        self.assertEqual(clean_extracted_text("Chapter 1\ufffd\ufffd\ufffd\ufffd5"), "Chapter 1 ... 5")

    def test_soft_hyphen_rejoined(self):
        self.assertEqual(clean_extracted_text("con\u00ad\ntinue"), "continue")

    def test_invisible_characters_removed_but_joiners_kept(self):
        self.assertEqual(clean_extracted_text("a\u200bb\u2060c\ufeffd"), "abcd")
        self.assertIn("\u200d", clean_extracted_text("x\u200dy"))

    def test_blank_lines_collapsed(self):
        self.assertEqual(clean_extracted_text("a\n\n\n\n\n\nb"), "a\n\n\nb")


class CorruptionTests(unittest.TestCase):
    def test_cid_tokens_need_ocr(self):
        text = "Heading " + "".join(f"(cid:{i})" for i in range(40))
        self.assertTrue(detect_text_corruption(text)["needs_ocr_fallback"])

    def test_toc_leaders_are_not_severe(self):
        text = "Contents\n" + "\n".join(f"Chapter {i}\ufffd\ufffd\ufffd\ufffd\ufffd{i}" for i in range(20))
        result = detect_text_corruption(text)
        self.assertGreater(result["fffd_leader_chars"], 0)
        self.assertFalse(result["needs_ocr_fallback"])

    def test_unassigned_code_points_need_ocr(self):
        """A font map shifted out of range gives noncharacters and unassigned code points."""
        noise = "".join(chr(0x10030 + (i % 40)) if i % 5 else "\ufffe" for i in range(120))
        result = detect_text_corruption("Heading " + noise)
        self.assertGreater(result["odd_count"], 0)
        self.assertTrue(result["needs_ocr_fallback"])

    def test_a_few_symbol_glyphs_are_fine(self):
        """Private-use bullets from symbol fonts in ordinary text are not a broken font map."""
        text = "\n".join(f"\uf0b7 Item {i} of the list with ordinary words in it." for i in range(10))
        self.assertFalse(detect_text_corruption(text)["needs_ocr_fallback"])

    def test_clean_text(self):
        self.assertEqual(detect_text_corruption("plain text")["total_artifacts"], 0)
        self.assertFalse(detect_text_corruption("")["needs_ocr_fallback"])


class FrontmatterTests(unittest.TestCase):
    def test_round_trip(self):
        meta = {
            "title": 'Report "A": part\\1',
            "pages": 12,
            "ratio": 0.5,
            "flag": True,
            "tags": ["a", "b c"],
            "skipped": None,
            "empty": [],
        }
        text = dump_frontmatter(meta) + "\nBody\n"
        data, body = parse_frontmatter(text)
        self.assertEqual(data["title"], meta["title"])
        self.assertEqual(data["pages"], 12)
        self.assertEqual(data["ratio"], 0.5)
        self.assertIs(data["flag"], True)
        self.assertEqual(data["tags"], ["a", "b c"])
        self.assertNotIn("skipped", data)
        self.assertNotIn("empty", data)
        self.assertEqual(body.strip(), "Body")

    def test_no_frontmatter(self):
        self.assertEqual(parse_frontmatter("# Title"), ({}, "# Title"))

    def test_newlines_do_not_break_yaml(self):
        data, _ = parse_frontmatter(dump_frontmatter({"title": "two\nlines"}))
        self.assertEqual(data["title"], "two lines")


class StemTests(unittest.TestCase):
    def test_unsafe_characters(self):
        self.assertEqual(sanitize_doc_stem('My Report: v2 #final'), "My_Report_v2_final")
        self.assertEqual(sanitize_doc_stem("a/b\\c[d]^e"), "a_b_c_d_e")
        self.assertEqual(sanitize_doc_stem("report (final)"), "report_final")  # parentheses break link targets
        self.assertEqual(sanitize_doc_stem("table(v2)"), "table_v2")

    def test_prefix(self):
        self.assertEqual(sanitize_doc_stem("plan", prefix="site/2026"), "site_2026_plan")
        self.assertEqual(sanitize_doc_stem("site_2026_plan", prefix="site_2026"), "site_2026_plan")

    def test_empty_and_long(self):
        self.assertEqual(sanitize_doc_stem("..."), "document")
        self.assertEqual(len(sanitize_doc_stem("x" * 300)), 140)


class LlmOutputTests(unittest.TestCase):
    def test_headings_demoted_and_rules_trimmed(self):
        raw = "---\n# Title\n\n## Table 1\n\n### Kept\n\nText #hashtag\n\n---\n\n"
        self.assertEqual(tidy_llm_markdown(raw), "### Title\n\n### Table 1\n\n### Kept\n\nText #hashtag")

    def test_code_fence_around_the_page_is_removed(self):
        self.assertEqual(tidy_llm_markdown("```markdown\nPage text 24.5\n```"), "Page text 24.5")

    def test_empty_output(self):
        self.assertEqual(tidy_llm_markdown("\n---\n"), "")


class OcrLangTests(unittest.TestCase):
    def tearDown(self):
        set_ocr_lang("eng")

    def test_unknown_language_falls_back_with_one_warning(self):
        set_ocr_lang("zzz+eng")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(get_ocr_lang(), "eng")
            self.assertEqual(get_ocr_lang(), "eng")
        self.assertEqual(buf.getvalue().count("not installed: zzz"), 1)


class PageTextActualTextTests(unittest.TestCase):
    def test_recovers_text_when_empty_actualtext_suppresses_default_extraction(self):
        import pymupdf
        from pdf_markdown.core import page_text

        class _FakeDoc:
            name = ""
            page_count = 1

        class _BrokenActualTextPage:
            parent = _FakeDoc()
            number = 0

            def get_text(self, option="text", flags=None, **kwargs):
                ign = getattr(pymupdf, "TEXT_IGNORE_ACTUALTEXT", 0)
                if flags is not None and ign and (flags & ign):
                    if option == "words":
                        return [(0, 0, 10, 10, "Recovered", 0, 0, 0)]
                    return "Recovered native paragraph text that was hidden by empty ActualText attributes."
                if option == "words":
                    return [(0, 0, 5, 5, "2", 0, 0, 0)]
                return "2"

        p = _BrokenActualTextPage()
        self.assertIn("Recovered native paragraph", page_text(p, "text"))
        self.assertEqual(page_text(p, "words")[0][4], "Recovered")

    def test_preserves_default_extraction_when_actualtext_is_valid(self):
        from pdf_markdown.core import page_text

        class _FakeDoc:
            name = ""
            page_count = 1

        class _HealthyPage:
            parent = _FakeDoc()
            number = 0
            seen_flags = []

            def get_text(self, option="text", flags=None, **kwargs):
                self.seen_flags.append(flags)
                return "Normal tagged paragraph with valid ActualText ligatures and symbols."

        p = _HealthyPage()
        out = page_text(p, "text")
        self.assertIn("Normal tagged paragraph", out)
        self.assertIsNone(p.seen_flags[-1])


if __name__ == "__main__":
    unittest.main()
