# SPDX-License-Identifier: AGPL-3.0-only
import shutil
import tempfile
import unittest
from pathlib import Path

import fixtures
from pdf_markdown.converter import convert_many
from pdf_markdown.outcome_audit import ARCHIVE_DIR_NAME, apply_fixes, scan_outputs


class AuditTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        fixtures.make_figure_pdf(self.root / "in" / "figure.pdf")
        fixtures.make_text_table_pdf(self.root / "in" / "text_table.pdf")
        self.out = self.root / "out"
        with fixtures.quiet():
            convert_many([str(self.root / "in")], str(self.out))

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self):
        return scan_outputs(self.out)

    def test_clean_output(self):
        report = self.scan()
        self.assertEqual(report["total_folders"], 2)
        self.assertEqual(report["failed_extractions"], [])
        self.assertEqual(report["missing_assets"], [])
        self.assertEqual(report["duplicate_assets"], [])
        self.assertEqual(report["duplicate_outcomes"], {})

    def test_records_are_valid(self):
        self.assertEqual(self.scan()["record_problems"], [])

    def test_broken_or_missing_record_is_reported(self):
        (self.out / "figure" / "figure.chunks.jsonl").write_text("{not json\n", encoding="utf-8")
        (self.out / "text_table" / "text_table.json").unlink()
        problems = dict(self.scan()["record_problems"])
        self.assertIn("figure.chunks.jsonl", problems["figure"])
        self.assertIn("text_table.json", problems["text_table"])

    def test_problems_are_found_and_fixed(self):
        assets = self.out / "figure" / "assets"
        original = next(assets.iterdir())
        shutil.copy(original, assets / "extra_copy.png")  # unlinked byte duplicate
        shutil.copytree(self.out / "text_table", self.out / "text_table_old")  # same source PDF
        (self.out / "text_table_old" / "text_table.md").rename(self.out / "text_table_old" / "text_table_old.md")

        report = self.scan()
        self.assertEqual(len(report["duplicate_assets"]), 1)
        self.assertEqual(len(report["duplicate_outcomes"]), 1)

        with fixtures.quiet() as buf:
            preview = apply_fixes(report, dry_run=True)
        self.assertEqual(preview, {"removed_duplicate_assets": 1, "archived_folders": 1})
        self.assertIn("Would remove 1 duplicate asset(s) and archive 1 folder(s); nothing was changed.", buf.getvalue())
        self.assertTrue((assets / "extra_copy.png").exists())
        self.assertFalse((self.out / ARCHIVE_DIR_NAME).exists())

        with fixtures.quiet():
            stats = apply_fixes(report)
        self.assertEqual(stats, {"removed_duplicate_assets": 1, "archived_folders": 1})
        self.assertFalse((assets / "extra_copy.png").exists())
        self.assertTrue(original.exists())
        self.assertEqual(len(list((self.out / ARCHIVE_DIR_NAME).iterdir())), 1)

        report = self.scan()
        self.assertEqual(report["duplicate_assets"], [])
        self.assertEqual(report["duplicate_outcomes"], {})

    def test_missing_asset_is_reported(self):
        for f in (self.out / "figure" / "assets").iterdir():
            f.unlink()
        report = self.scan()
        self.assertEqual(len(report["missing_assets"]), 1)

    def test_missing_csv_is_reported(self):
        (self.out / "text_table" / "tables" / "text_table_p01_t1.csv").unlink()
        self.assertEqual(self.scan()["missing_assets"], [("text_table", "tables/text_table_p01_t1.csv")])

    def test_front_matter_warnings_are_listed(self):
        note = self.out / "text_table" / "text_table.md"
        text = note.read_text(encoding="utf-8").replace(
            "pages: 1\n", "pages: 1\ntable_warnings:\n  - 1\ncoverage_warnings:\n  - 1\nocr_low_confidence:\n  - 1\n", 1
        )
        note.write_text(text, encoding="utf-8")
        report = self.scan()
        for key in ("table_warnings", "coverage_warnings", "ocr_low_confidence"):
            self.assertEqual(report[key], [("text_table", [1])], key)
        with fixtures.quiet() as buf:
            from pdf_markdown.outcome_audit import print_report

            print_report(report)
        self.assertIn("Pages with a table that may be incomplete: 1", buf.getvalue())

    def test_empty_note_is_reported(self):
        (self.out / "text_table" / "text_table.md").write_text("---\ntitle: x\n---\n\nshort\n", encoding="utf-8")
        report = self.scan()
        self.assertEqual(len(report["failed_extractions"]), 1)


if __name__ == "__main__":
    unittest.main()
