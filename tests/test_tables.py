# SPDX-License-Identifier: AGPL-3.0-only
import csv
import json
import tempfile
import unittest
from pathlib import Path

import pdfplumber
import pymupdf

import fixtures
from pdf_markdown.converter import convert_many
from pdf_markdown.tables import (
    TableResult,
    _csv_safe,
    check_table,
    extract_tables,
    fill_spanned_cells,
    find_aligned_tables,
    find_pymupdf_tables,
    is_repeated_header,
    join_continued_tables,
    join_side_by_side_tables,
    render_table,
    table_markdown,
    write_csv,
)


class LayoutModelTests(unittest.TestCase):
    def test_table_search_skips_the_layout_model(self):
        """PyMuPDF 2.x brings pymupdf_layout, whose model crashed the process on a real data sheet."""
        import inspect

        import pymupdf.table as table_module

        with tempfile.TemporaryDirectory() as tmp:
            path = fixtures.make_text_table_pdf(Path(tmp) / "table.pdf")
            doc = pymupdf.open(path)
            page = doc[0]
            seen = {}
            original = page.find_tables

            def spy(**kwargs):
                seen.update(kwargs)
                return original(**kwargs)

            page.find_tables = spy
            tabs = find_pymupdf_tables(page)
            doc.close()
        if "use_layout" in inspect.signature(table_module.find_tables).parameters:
            self.assertIs(seen.get("use_layout"), False)
        else:
            self.assertNotIn("use_layout", seen)
        self.assertGreaterEqual(len(tabs.tables), 1)


class FillTests(unittest.TestCase):
    def test_column_span_is_filled_from_the_left(self):
        grid = [["Group A", None, "Total"], ["x1", "y1", "5"]]
        cells = [
            [(50, 50, 250, 70), None, (250, 50, 350, 70)],
            [(50, 70, 150, 90), (150, 70, 250, 90), (250, 70, 350, 90)],
        ]
        self.assertEqual(fill_spanned_cells(grid, cells), [["Group A", "Group A", "Total"], ["x1", "y1", "5"]])

    def test_row_span_is_filled_from_above(self):
        grid = [["Room", "Area"], [None, "Net"]]
        cells = [[(0, 0, 50, 40), (50, 0, 100, 20)], [None, (50, 20, 100, 40)]]
        self.assertEqual(fill_spanned_cells(grid, cells), [["Room", "Area"], ["Room", "Net"]])


class OutputTests(unittest.TestCase):
    def test_markdown_drops_empty_columns_and_escapes_pipes(self):
        md = table_markdown([["A", "", "B"], ["1|2", "", "x"]])
        self.assertEqual(md, "| A | B |\n| --- | --- |\n| 1\\|2 | x |")

    def test_empty_table(self):
        self.assertEqual(table_markdown([["", ""]]), "")

    def test_csv_keeps_numbers_but_not_formulas(self):
        self.assertEqual(_csv_safe("-12.5"), "-12.5")
        self.assertEqual(_csv_safe("+3%"), "+3%")
        self.assertEqual(_csv_safe("=SUM(A1:A3)"), "'=SUM(A1:A3)")
        self.assertEqual(_csv_safe("-x"), "'-x")
        self.assertEqual(_csv_safe("@cmd"), "'@cmd")

    def test_csv_is_utf8_with_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = TableResult(0, 1, (0, 0, 1, 1), [["Raum", "Fläche (m²)"], ["Büro", "24,5"]])
            name = write_csv(t, Path(tmp), "doc")
            raw = (Path(tmp) / name).read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            with open(Path(tmp) / name, encoding="utf-8-sig", newline="") as fh:
                self.assertEqual(list(csv.reader(fh)), [["Raum", "Fläche (m²)"], ["Büro", "24,5"]])

    def test_warning_names_missing_values(self):
        t = TableResult(0, 1, (0, 0, 1, 1), [["A", "B"], ["1.5", "2.5"]], area_text="A B 1.5 2.5 7.25")
        self.assertEqual(check_table(t), ["7.25"])
        self.assertIn("Table may be incomplete", render_table(t))
        self.assertIn("`7.25`", render_table(t))


class JoinTests(unittest.TestCase):
    def table(self, page, top, bottom, rows, caption=""):
        return TableResult(page, 1, (50, top, 500, bottom), [list(r) for r in rows], caption=caption)

    def test_repeated_header_and_two_row_header(self):
        head = [["Room", "Floor", "Area", "Area"], ["", "", "Net", "Gross"]]
        self.assertTrue(is_repeated_header(["Room", "Floor", "Net", "Gross"], head))
        self.assertFalse(is_repeated_header(["Room 1", "1", "11.5", "13.0"], head))

    def test_join_across_three_pages(self):
        a = self.table(0, 500, 800, [["H1", "H2"], ["a", "1"]])
        b = self.table(1, 40, 800, [["H1", "H2"], ["b", "2"]])
        c = self.table(2, 40, 200, [["c", "3"]])
        joins = join_continued_tables({0: [a], 1: [b], 2: [c]}, {0: 842, 1: 842, 2: 842})
        self.assertEqual(joins, 2)
        self.assertEqual(a.rows, [["H1", "H2"], ["a", "1"], ["b", "2"], ["c", "3"]])
        self.assertEqual(a.joined_pages, [2, 3])
        self.assertIs(c.joined_into, a)
        self.assertIn("joined into the table on page 1", render_table(c))

    def test_no_join_when_the_table_ends_high_or_a_new_caption_starts(self):
        a = self.table(0, 100, 400, [["H1", "H2"], ["a", "1"]])
        b = self.table(1, 40, 200, [["b", "2"]])
        self.assertEqual(join_continued_tables({0: [a], 1: [b]}, {0: 842, 1: 842}), 0)
        a2 = self.table(0, 500, 800, [["H1", "H2"]])
        b2 = self.table(1, 40, 200, [["x", "y"]], caption="Table 3: Next")
        self.assertEqual(join_continued_tables({0: [a2], 1: [b2]}, {0: 842, 1: 842}), 0)


class ExtractTests(unittest.TestCase):
    """The complex-table fixture: caption, merged header, value outside the cells, page break."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pdf = fixtures.make_complex_table_pdf(Path(cls._tmp.name) / "t.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def tables(self, engine):
        doc = pymupdf.open(str(self.pdf))
        plumber = pdfplumber.open(str(self.pdf)) if engine == "default" else None
        try:
            out = {}
            for pno in range(len(doc)):
                blocks = [(tuple(b[:4]), " ".join(str(b[4]).split())) for b in doc[pno].get_text("blocks")]
                out[pno] = extract_tables(doc[pno], pno, plumber.pages[pno] if plumber else None, blocks=blocks)
            return out, {p: doc[p].rect.height for p in range(len(doc))}
        finally:
            doc.close()
            if plumber:
                plumber.close()

    def check_engine(self, engine):
        by_page, heights = self.tables(engine)
        first, cont = by_page[0][0], by_page[1][0]
        self.assertEqual(first.caption, fixtures.TABLE_CAPTION)
        self.assertEqual(first.rows[0][2:], ["Area", "Area"])  # merged header filled
        # the value outside every drawn cell is kept: as a leftover word, or in a cell when the
        # table finder closes the gap itself (PyMuPDF 2.x does, 1.27 does not)
        in_cells = any(fixtures.OUTSIDE_CELL_TEXT in row for row in cont.rows)
        self.assertTrue(in_cells or fixtures.OUTSIDE_CELL_TEXT in cont.leftovers)
        if engine == "default":
            self.assertEqual(cont.leftovers, [fixtures.OUTSIDE_CELL_TEXT])
        self.assertEqual(join_continued_tables(by_page, heights), 1)
        cells = {c for row in first.rows for c in row}
        for row in fixtures.SPLIT_ROWS_P1 + fixtures.SPLIT_ROWS_P2:
            self.assertTrue(set(row) <= cells, row)
        self.assertEqual(sum(1 for r in first.rows if r[0] == "Room"), 1)  # repeated header dropped
        self.assertEqual(check_table(first), [])

    def test_default_engine(self):
        self.check_engine("default")

    def test_alt_engine(self):
        self.check_engine("alt")


if __name__ == "__main__":
    unittest.main()


class SideBySideJoinTests(unittest.TestCase):
    def table(self, page, rows, tops):
        return TableResult(page, 1, (50, tops[0], 500, tops[-1] + 20), [list(r) for r in rows], row_tops=list(tops))

    def test_same_rows_at_the_same_height_with_repeated_labels_are_joined(self):
        a = self.table(0, [["Room", "Area"], ["A", "1"], ["B", "2"]], [100, 120, 140])
        b = self.table(1, [["Room", "Doors"], ["A", "3"], ["B", "4"]], [100.5, 120, 140])
        self.assertEqual(join_side_by_side_tables({0: [a], 1: [b]}), 1)
        self.assertEqual(a.rows, [["Room", "Area", "Doors"], ["A", "1", "3"], ["B", "2", "4"]])
        self.assertEqual(a.side_pages, [2])
        self.assertIs(b.joined_into, a)
        self.assertIn("columns were joined into the table on page 1", render_table(b))

    def test_a_long_table_with_new_rows_is_not_joined_side_by_side(self):
        """A table running down two full pages has rows at the same heights, but new row labels."""
        a = self.table(0, [["Room", "Area"], ["A", "1"], ["B", "2"]], [100, 120, 140])
        b = self.table(1, [["C", "3"], ["D", "4"], ["E", "5"]], [100, 120, 140])
        self.assertEqual(join_side_by_side_tables({0: [a], 1: [b]}), 0)

    def test_different_row_heights_are_not_joined(self):
        a = self.table(0, [["Room", "Area"], ["A", "1"], ["B", "2"]], [100, 120, 140])
        b = self.table(1, [["Room", "Doors"], ["A", "3"], ["B", "4"]], [100, 130, 160])
        self.assertEqual(join_side_by_side_tables({0: [a], 1: [b]}), 0)


class AlignedTableTests(unittest.TestCase):
    """Tables drawn without lines, three-column prose, and a table split side by side."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_borderless_table_pdf(inp / "borderless.pdf")
        fixtures.make_three_column_text_pdf(inp / "columns.pdf")
        fixtures.make_side_by_side_table_pdf(inp / "side.pdf")
        fixtures.make_two_column_table_pdf(inp / "twocol.pdf")
        fixtures.make_grouped_table_pdf(inp / "grouped.pdf")
        fixtures.make_contents_pdf(inp / "contents.pdf")
        cls.inp, cls.out = inp, root / "out"
        with fixtures.quiet():
            convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def tables(self, slug):
        record = json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))
        return [i for i in record["items"] if i["kind"] == "table"]

    def test_a_table_without_lines_is_found(self):
        note = self.note("borderless")
        self.assertIn("### " + fixtures.BORDERLESS_CAPTION, note)
        self.assertIn("| " + " | ".join(fixtures.BORDERLESS_ROWS[0]) + " |", note)
        for row in fixtures.BORDERLESS_ROWS[1:]:
            self.assertIn("| " + " | ".join(row) + " |", note)
        (table,) = self.tables("borderless")
        self.assertEqual((table["detected"], table["rows"], table["columns"], table["warning"]), ("aligned-text", 5, 4, False))
        self.assertTrue((self.out / "borderless" / table["files"][0]).is_file())
        prose = [line for line in note.splitlines() if fixtures.BORDERLESS_AFTER in line]
        self.assertEqual(len(prose), 1)
        self.assertFalse(prose[0].startswith("|"))

    def test_three_columns_of_prose_are_no_table(self):
        self.assertEqual(self.tables("columns"), [])
        self.assertNotIn("| --- |", self.note("columns"))

    def test_a_table_printed_side_by_side_is_joined(self):
        note = self.note("side")
        header = fixtures.SIDE_LEFT[0] + fixtures.SIDE_RIGHT[0][1:]
        self.assertIn("| " + " | ".join(header) + " |", note)
        self.assertIn("| Archive | 12.5 | 2.6 | 0 | 0 | 2 | Paint |", note)
        self.assertIn("columns were joined into the table on page 1", note)
        (table,) = self.tables("side")
        self.assertEqual((table["columns"], table["side_pages"]), (7, [2]))

    def test_a_table_in_one_page_column_beside_prose(self):
        note = self.note("twocol")
        self.assertIn("### " + fixtures.COLUMN_TABLE_CAPTION, note)
        for row in fixtures.COLUMN_TABLE_ROWS:
            self.assertIn("| " + " | ".join(row) + " |", note)
        (table,) = self.tables("twocol")
        self.assertEqual((table["rows"], table["columns"]), (5, 4))

    def test_a_caption_block_that_runs_into_the_header_is_the_caption(self):
        """MuPDF can put the caption and the header line into one block; the caption is the part above."""
        doc = pymupdf.open(self.inp / "borderless.pdf")
        joined = ((72, 180, 523, 222), fixtures.BORDERLESS_CAPTION + " Window Room Width (mm) Height (mm)")
        below = ((72, 300, 523, 312), "Table 9: Another table")
        (table,) = find_aligned_tables(doc[0], 0, blocks=[joined, below])
        self.assertEqual(table.caption, fixtures.BORDERLESS_CAPTION)

    def test_words_around_a_ruled_table_or_figure_are_no_table(self):
        """Labels left and right of a chart (or of a table found with lines) line up, but are no table."""
        doc = pymupdf.open(self.inp / "borderless.pdf")
        self.assertEqual(find_aligned_tables(doc[0], 0, exclude=[(140, 200, 420, 300)], avoid=[(140, 200, 420, 300)],
                                             blocks=[((72, 180, 523, 192), fixtures.BORDERLESS_CAPTION)]), [])

    def test_section_lines_stay_inside_the_table(self):
        note = self.note("grouped")
        (table,) = self.tables("grouped")
        self.assertEqual((table["rows"], table["columns"], table["caption"]), (7, 4, fixtures.GROUPED_CAPTION))
        for kind, content in fixtures.GROUPED_LINES:
            expected = "| " + " | ".join(content) + " |" if kind == "row" else f"| {content} |   |   |   |"
            self.assertIn(expected, note)

    def test_a_table_of_contents_is_no_table(self):
        self.assertEqual(self.tables("contents"), [])


class ConfusionMatrixTests(unittest.TestCase):
    """Cell shading inset from the grid and a thick box add sliver columns; the column headers
    are turned by 90 degrees (a confusion matrix as Word draws it)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pdf = fixtures.make_confusion_matrix_pdf(Path(cls._tmp.name) / "cm.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def table(self, engine, pdf=None):
        pdf = pdf or self.pdf
        doc = pymupdf.open(str(pdf))
        plumber = pdfplumber.open(str(pdf)) if engine == "default" else None
        try:
            tables = extract_tables(doc[0], 0, plumber.pages[0] if plumber else None)
        finally:
            doc.close()
            if plumber:
                plumber.close()
        self.assertEqual(len(tables), 1)
        return tables[0]

    def check_engine(self, engine, pdf=None):
        table = self.table(engine, pdf)
        labels = fixtures.CONFUSION_LABELS
        self.assertEqual(table.rows[0], ["Predicted (GAT)"] * 4)
        self.assertEqual(table.rows[1], ["True Label"] + labels)
        for label, values, row in zip(labels, fixtures.CONFUSION_VALUES, table.rows[2:]):
            self.assertEqual(row, [label] + values)
        self.assertEqual(len(table.rows), 5)
        self.assertEqual(check_table(table), [])

    def test_default_engine(self):
        self.check_engine("default")

    def test_alt_engine(self):
        self.check_engine("alt")

    def test_both_engines_read_cells_behind_empty_actualtext(self):
        tagged = fixtures.make_confusion_matrix_pdf(Path(self._tmp.name) / "cm_tagged.pdf", empty_tags=True)
        for engine in ("default", "alt"):
            with self.subTest(engine=engine):
                self.check_engine(engine, tagged)


class RepeatedColumnTests(unittest.TestCase):
    def test_columns_equal_in_every_row_are_reported(self):
        table = TableResult(page=0, index=1, bbox=(0, 0, 100, 100),
                            rows=[["Room", "Area", "Area"], ["Office", "24", "24"], ["Hall", "31", "31"]],
                            area_text="Room Area Office 24 Hall 31")
        self.assertEqual(check_table(table), ["columns 2 and 3 repeat in every row"])
        self.assertIn("Neighbouring columns repeat in every row (columns 2 and 3)", render_table(table))

    def test_runs_of_repeated_columns_are_one_line(self):
        table = TableResult(page=0, index=1, bbox=(0, 0, 100, 100),
                            rows=[["A", "91%", "91%", "91%", "6%", "x", "x"], ["B", "83%", "83%", "83%", "14%", "y", "y"]],
                            area_text="A 91% 6% x B 83% 14% y")
        check_table(table)
        text = render_table(table)
        self.assertIn("(columns 2 to 4, 6 and 7)", text)
        self.assertEqual(text.count("repeat in every row"), 1)

    def test_a_merged_header_alone_is_not_a_repeat(self):
        table = TableResult(page=0, index=1, bbox=(0, 0, 100, 100),
                            rows=[["Room", "Area", "Area"], ["Office", "24", "2"], ["Hall", "31", "3"]],
                            area_text="Room Area Office 24 2 Hall 31 3")
        self.assertEqual(check_table(table), [])
