# SPDX-License-Identifier: AGPL-3.0-only
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import linkage
from pdf_markdown.converter import convert_many
from pdf_markdown.core import parse_frontmatter, sha256_file
from pdf_markdown.extractors.common import PageResult
from pdf_markdown.figures import Figure, render_figure
from pdf_markdown.tables import TableResult, render_table


def _table(page=3, index=1, caption="Table 3: Room areas"):
    return TableResult(page=page, index=index, bbox=(72, 300, 400, 400), rows=[["Room", "Area"], ["A", "12"]], caption=caption)


def _figure(page=1, index=1, caption="Figure 2: Site plan"):
    return Figure(page=page, index=index, kind="image", bbox=(72, 100, 300, 250), asset="x_p2_img1.png", caption=caption)


class ItemIdTests(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(_table().item_id, "p4-t1")
        self.assertEqual(_figure().item_id, "p2-f1")

    def test_caption_numbers(self):
        self.assertEqual(linkage.caption_number("Table 3: Room areas"), "3")
        self.assertEqual(linkage.caption_number("Abb. 4a Schnitt"), "4a")
        self.assertEqual(linkage.caption_number("Tabelle 2.1 Kosten"), "2.1")
        self.assertIsNone(linkage.caption_number("Room areas"))


class CitationTests(unittest.TestCase):
    def setUp(self):
        self.index = linkage.ItemIndex([_table()], [_figure()])

    def test_links_known_items(self):
        text, ids = linkage.link_citations("The areas are in Table 3 and the plan in Fig. 2.", self.index)
        self.assertIn("[[#^p4-t1|Table 3]]", text)
        self.assertIn("[[#^p2-f1|Fig. 2]]", text)
        self.assertEqual(ids, ["p4-t1", "p2-f1"])

    def test_unknown_number_unchanged(self):
        text, ids = linkage.link_citations("See Table 9.", self.index)
        self.assertEqual(text, "See Table 9.")
        self.assertEqual(ids, [])

    def test_structure_lines_and_links_untouched(self):
        src = "### Table 3: Room areas\n| Table 3 | x |\n> Table 3 in a callout\nAlready [[#^p4-t1|Table 3]] linked."
        text, ids = linkage.link_citations(src, self.index)
        self.assertEqual(text, src)
        self.assertEqual(ids, [])

    def test_ambiguous_number_not_linked(self):
        index = linkage.ItemIndex([_table(page=1), _table(page=5)], [])
        _text, ids = linkage.link_citations("See Table 3.", index)
        self.assertEqual(ids, [])


class RenderTests(unittest.TestCase):
    def test_table_block_id_and_back_link(self):
        table = _table()
        table.cited_on = [2, 5]
        md = render_table(table)
        self.assertIn("\n\n^p4-t1", md)
        self.assertIn("*Cited on page [[#Page 2|2]], [[#Page 5|5]].*", md)

    def test_figure_block_id(self):
        self.assertIn("(assets/x_p2_img1.png) ^p2-f1", render_figure(_figure()))


class ChunkTests(unittest.TestCase):
    def test_sections_items_and_text(self):
        result = PageResult(0, "table", body="### Intro\n\nFirst paragraph with ==marks==.\n\n[[TABLE p1-1]]\n\nAfter the table.")
        result.tables = [_table(page=0, caption="Table 1: Sizes")]
        items, chunks = linkage.build_items_and_chunks("abc123def456", "doc", [result], {}, ["i"])
        self.assertEqual([c["kind"] for c in chunks], ["text", "table", "text"])
        self.assertEqual(chunks[0]["section"], ["Intro"])
        self.assertEqual(chunks[0]["anchor"], "doc#Intro")
        self.assertEqual(chunks[1]["anchor"], "doc#^p1-t1")
        self.assertEqual(chunks[0]["page_label"], "i")
        self.assertNotIn("==", chunks[0]["text"])
        self.assertEqual(len({c["id"] for c in chunks}), 3)
        self.assertEqual(items[0]["id"], "p1-t1")
        self.assertEqual(items[0]["section"], "Intro")

    def test_long_section_is_split(self):
        para = "word " * 200
        result = PageResult(0, "text", body="\n\n".join([para.strip()] * 4))
        _items, chunks = linkage.build_items_and_chunks("abc123def456", "doc", [result], {}, ["1"])
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c["text"]) <= linkage.CHUNK_CHARS + 1100 for c in chunks))


class ConverterExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.pdf = root / "in" / "cited.pdf"
        doc = pymupdf.open()
        p1 = doc.new_page(width=595, height=842)
        p1.insert_textbox(pymupdf.Rect(72, 72, 523, 300), "The room areas are listed in Table 1 on the next page. " * 3, fontsize=11)
        p2 = doc.new_page(width=595, height=842)
        p2.insert_text((72, 222), "Table 1: Room areas", fontsize=10)
        fixtures.draw_table(p2, 72, 240, fixtures.TABLE_ROWS)
        fixtures._finish(doc, cls.pdf)
        fixtures.make_annotated_pdf(root / "in" / "annotated.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            convert_many([str(root / "in")], str(cls.out))
        cls.dir = cls.out / "cited"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def record(self, slug="cited"):
        return json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))

    def chunks(self, slug="cited"):
        lines = (self.out / slug / f"{slug}.chunks.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def test_note_links_citation_and_back_link(self):
        md = (self.dir / "cited.md").read_text(encoding="utf-8")
        self.assertIn("[[#^p2-t1|Table 1]]", md)
        self.assertIn("^p2-t1", md)
        self.assertIn("*Cited on page [[#Page 1|1]].*", md)
        meta, _body = parse_frontmatter(md)
        self.assertEqual(meta["doc_id"], sha256_file(self.pdf)[:12])

    def test_record(self):
        rec = self.record()
        self.assertEqual(rec["schema"], linkage.DOC_SCHEMA)
        self.assertEqual(rec["doc_id"], sha256_file(self.pdf)[:12])
        self.assertEqual([p["type"] for p in rec["pages"]], ["text", "table"])
        table = next(i for i in rec["items"] if i["id"] == "p2-t1")
        self.assertEqual(table["kind"], "table")
        self.assertEqual(table["page"], 2)
        self.assertEqual(table["files"], ["tables/cited_p02_t1.csv"])
        self.assertEqual(table["cited_on"], [1])
        self.assertEqual(len(table["bbox"]), 4)
        self.assertEqual(table["caption"], "Table 1: Room areas")

    def test_chunks(self):
        chunks = self.chunks()
        self.assertEqual({c["kind"] for c in chunks}, {"text", "table"})
        self.assertEqual({c["doc_id"] for c in chunks}, {self.record()["doc_id"]})
        self.assertEqual(len({c["id"] for c in chunks}), len(chunks))
        table = next(c for c in chunks if c["kind"] == "table")
        self.assertEqual(table["items"], ["p2-t1"])
        self.assertIn("Room areas", table["text"])

    def test_annotation_chunk(self):
        notes = [c for c in self.chunks("annotated") if c["kind"] == "annotation"]
        self.assertTrue(any(fixtures.HIGHLIGHT_COMMENT in c["text"] for c in notes))
        rec = self.record("annotated")
        self.assertTrue(any(i["kind"] == "annotation" for i in rec["items"]))


if __name__ == "__main__":
    unittest.main()
