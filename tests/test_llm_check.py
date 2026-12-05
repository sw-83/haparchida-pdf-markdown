# SPDX-License-Identifier: AGPL-3.0-only
"""Check of LLM output against the plain extraction (pure functions, no server)."""

import unittest

from pdf_markdown.llm_check import (
    LLM_REJECTED_MARKER,
    check_llm_text,
    rejection_callout,
    use_checked_llm_text,
    value_tokens,
)

PROSE = (
    "This sample lists the rooms of a small example building. The total floor\n"
    "area must be con-\nfirmed before the design review on 15.01.2026."
)
TABLE = (
    "### Table 1.1\n\n"
    "| Room | Use | Area (m2) |\n| --- | --- | --- |\n"
    "| 0.01 | Entrance | 12.4 |\n| 0.02 | Office | 24.5 |"
)
SOURCE = f"{PROSE}\n\n{TABLE}"


class ValueTokenTests(unittest.TestCase):
    def test_numbers_dates_units_and_symbols(self):
        tokens = value_tokens("Area (m2) is 24.5 m² at 20% and 1:100 on 15.01.2026, see p. 3.")
        for tok in ("m2", "24.5", "m²", "20%", "1:100", "15.01.2026", "3"):
            self.assertIn(tok, tokens, tok)
        self.assertNotIn("Area", tokens)

    def test_list_markers_and_own_table_headings_are_ignored(self):
        self.assertEqual(value_tokens("### Table 2.3\n1. first\n2) second\n- third"), {})


class CheckTests(unittest.TestCase):
    def test_identical_text_passes(self):
        self.assertTrue(check_llm_text(SOURCE, SOURCE, words=True).ok)

    def test_reflow_hyphen_join_and_markup_pass(self):
        output = (
            "## Example building\n\n"
            "This sample lists the rooms of a small example building. The total floor area must be "
            "confirmed before the design review on **15.01.2026**.\n\n"
            "| Room | Use | Area (m2) |\n|---|---|---|\n| 0.01 | Entrance | 12.4 |\n| 0.02 | Office | 24.5 |"
        )
        result = check_llm_text(SOURCE, output, words=True)
        self.assertTrue(result.ok, result)

    def test_unit_change_fails(self):
        result = check_llm_text(SOURCE, SOURCE.replace("(m2)", "(m²)"))
        self.assertFalse(result.ok)
        self.assertEqual((result.lost, result.added), (["m2"], ["m²"]))

    def test_changed_number_fails(self):
        result = check_llm_text(SOURCE, SOURCE.replace("24.5", "25.4"))
        self.assertEqual((result.ok, result.lost, result.added), (False, ["24.5"], ["25.4"]))

    def test_dropped_table_row_fails(self):
        result = check_llm_text(SOURCE, SOURCE.replace("\n| 0.02 | Office | 24.5 |", ""))
        self.assertFalse(result.ok)
        self.assertEqual(sorted(result.lost), ["0.02", "24.5"])

    def test_invented_sentence_fails_only_with_word_check(self):
        output = SOURCE + "\n\n*(All figures are illustrative and not based on actual measurements.)*"
        with_words = check_llm_text(SOURCE, output, words=True)
        self.assertFalse(with_words.ok)
        self.assertIn("illustrative", with_words.new_words)
        self.assertTrue(check_llm_text(SOURCE, output, words=False).ok)

    def test_dropped_sentence_fails_with_word_check(self):
        output = SOURCE.replace("This sample lists the rooms of a small example building. ", "")
        result = check_llm_text(SOURCE, output, words=True)
        self.assertFalse(result.ok)
        self.assertIn("sample", result.lost_words)

    def test_two_new_words_are_tolerated(self):
        self.assertTrue(check_llm_text(SOURCE, SOURCE + "\n\nFinal version.", words=True).ok)

    def test_ocr_digit_confusions(self):
        draft = "Invoice 2O26-0l-15, total 1O0 EUR"
        fixed = "Invoice 2026-01-15, total 100 EUR"
        self.assertTrue(check_llm_text(draft, fixed, ocr=True).ok)
        self.assertFalse(check_llm_text(draft, fixed, ocr=False).ok)

    def test_ocr_words_read_with_digits_may_be_corrected(self):
        draft = "Die M06be1 k6nnen im 3D-F0rmat neben dem Feuer16scher stehen, k6nnen aber auch 2 m2 haben."
        fixed = "Die Möbel können im 3D‑F0rmat neben dem Feuerlöscher stehen, können aber auch 2 m2 haben."
        self.assertTrue(check_llm_text(draft, fixed, ocr=True).ok)
        self.assertFalse(check_llm_text(draft, fixed, ocr=False).ok)  # text pages stay strict
        # one letter read as two characters, inside the word
        self.assertTrue(check_llm_text("Sie k6dnnen und k6énnen", "Sie können und können", ocr=True).ok)

    def test_real_values_next_to_letters_still_count(self):
        for draft, fixed in (
            ("Version Win10 and Covid19 data", "Version Win and Covid data"),  # digits dropped
            ("Paper DIN5 sheet", "Paper DIN sheet"),
            ("Room k6nnen 24.5 m2", "Room können 24.6 m2"),  # the real value changed
            ("Seite k6nnen 15", "Seite können"),  # a plain number is never a misread word
        ):
            self.assertFalse(check_llm_text(draft, fixed, ocr=True).ok, fixed)

    def test_summary_may_drop_values_but_not_invent_them(self):
        sheet = "- `[70%, 80%]` Project: Example Building\n- `[70%, 87%]` Sheet A-101  Scale 1:100"
        summary = "1. Drawing type: floor plan at scale 1:100\n2. Sheet A-101 of the example building"
        self.assertTrue(check_llm_text(sheet, summary, allow_lost=True).ok)
        invented = summary + "\n3. Total area about 80 m²"
        result = check_llm_text(sheet, invented, allow_lost=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.added, ["80", "m²"])


class UseCheckedTextTests(unittest.TestCase):
    def test_accepted_output_is_returned(self):
        self.assertEqual(use_checked_llm_text(SOURCE, SOURCE + " Done.", words=True), SOURCE + " Done.")

    def test_rejected_output_keeps_plain_text_with_warning(self):
        text = use_checked_llm_text(SOURCE, SOURCE.replace("24.5", "25.4"), words=True)
        self.assertTrue(text.startswith(LLM_REJECTED_MARKER))
        self.assertTrue(text.endswith(SOURCE))
        self.assertIn("lost: `24.5`; added: `25.4`", text)

    def test_empty_output_keeps_source(self):
        self.assertEqual(use_checked_llm_text(SOURCE, None), SOURCE)
        self.assertEqual(use_checked_llm_text(SOURCE, ""), SOURCE)

    def test_figure_callout_and_long_lists(self):
        result = check_llm_text("", " ".join(str(n) for n in range(1, 13)), allow_lost=True)
        callout = rejection_callout(result, subject="figure")
        self.assertTrue(callout.startswith(LLM_REJECTED_MARKER))
        self.assertIn("not in the figure", callout)
        self.assertIn("(+4 more)", callout)


class ReferenceTests(unittest.TestCase):
    """Text the extraction missed may come back from the page's text layer, but nothing else."""

    LAYER = SOURCE + "\nThe roof area is 310.5 m2 in total."  # the whole text layer of the page

    def test_restored_text_from_the_text_layer_passes(self):
        restored = SOURCE + "\n\nThe roof area is 310.5 m2 in total."
        self.assertFalse(check_llm_text(SOURCE, restored, words=True).ok)
        self.assertTrue(check_llm_text(SOURCE, restored, words=True, reference=self.LAYER).ok)

    def test_values_not_on_the_page_still_fail(self):
        invented = SOURCE + "\n\nThe roof area is 410.5 m2 in total."
        result = check_llm_text(SOURCE, invented, words=True, reference=self.LAYER)
        self.assertFalse(result.ok)
        self.assertEqual(result.added, ["410.5"])


if __name__ == "__main__":
    unittest.main()
