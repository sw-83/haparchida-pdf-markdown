# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from pdf_markdown.coverage import COVERAGE_MARKER, coverage_callout, page_coverage

SOURCE = (
    "The building has three floors with a total area of 1,250 m2.\n"
    "Energy demand was reduced by 35% between 2019 and 2024, mainly through\n"
    "insulation of the roof and new windows on the north facade."
)


class CoverageTests(unittest.TestCase):
    def test_same_text_is_complete(self):
        cov = page_coverage(SOURCE, SOURCE)
        self.assertTrue(cov.ok)
        self.assertEqual((cov.value_recall, cov.word_recall), (1.0, 1.0))

    def test_reflow_and_word_splits_are_not_losses(self):
        output = SOURCE.replace("\n", " ").replace("1,250 m2", "1,250m2").replace("insulation", "insu-\nlation")
        self.assertTrue(page_coverage(SOURCE, output).ok)

    def test_lost_values_are_reported(self):
        output = SOURCE.replace("35%", "").replace("1,250", "")
        cov = page_coverage(SOURCE, output)
        self.assertFalse(cov.ok)
        self.assertEqual(sorted(cov.missing_values), ["1,250", "35%"])
        callout = coverage_callout(cov)
        self.assertTrue(callout.startswith(COVERAGE_MARKER))
        self.assertIn("`35%`", callout)

    def test_one_lost_value_alone_is_tolerated(self):
        self.assertTrue(page_coverage(SOURCE, SOURCE.replace("2019", "")).ok)

    def test_lost_sentence_is_reported(self):
        output = SOURCE.split("Energy")[0]
        cov = page_coverage(SOURCE, output)
        self.assertFalse(cov.ok)
        self.assertIn("insulation", cov.missing_words)

    def test_empty_source(self):
        self.assertTrue(page_coverage("", "anything").ok)


if __name__ == "__main__":
    unittest.main()
