# SPDX-License-Identifier: AGPL-3.0-only
import csv
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import library
from pdf_markdown.cli import main
from pdf_markdown.converter import convert_many
from pdf_markdown.outcome_audit import scan_outputs


def rec(slug, title="", doi="", refs=(), mentions=(), sha=None, authors=(), date="", text_sha=None, **meta):
    own = [{"kind": "doi", "value": doi}] if doi else []
    own += [{"kind": "standard", "value": v} for v in meta.pop("standards", [])]
    metadata = {"title": title, **({"authors": list(authors)} if authors else {}), **({"date": date} if date else {}), **meta}
    return {
        "schema": "pdf_markdown.document/1",
        "doc_id": (sha or slug * 12)[:12],
        "slug": slug,
        "title": title,
        "text_sha256": text_sha or f"text-{slug}",
        "source": {"sha256": sha or f"sha-{slug}", "rel_path": f"{slug}.pdf", "pages": 1, "created": "2026-01-01"},
        "metadata": metadata,
        "identifiers": own,
        "mentions": [{"kind": k, "value": v} for k, v in mentions],
        "references": [{"page": 2, "text": t, "doi": d, "title": t, "year": None} for t, d in refs],
        "pages": [{"page": 1, "type": "text"}],
        "items": [],
    }


class EdgeTests(unittest.TestCase):
    def edges(self, records, fields=()):
        return {(e.source, e.target, e.type) for e in library.build_edges(records, fields)}

    def test_cites_by_reference_doi_and_by_title(self):
        a = rec("a", "Citing paper", refs=[("Doe (2019). Daylight in deep plan offices revisited again.", None), ("x", "10.1/b")])
        b = rec("b", "Something else", doi="10.1/b")
        c = rec("c", "Daylight in deep plan offices revisited again")
        edges = self.edges([a, b, c])
        self.assertIn(("a", "b", "cites"), edges)
        self.assertIn(("a", "c", "cites"), edges)

    def test_cites_by_standard_number(self):
        a = rec("a", "Report", mentions=[("standard", "DIN 4108-2")])
        s = rec("s", "Thermal protection", standards=["DIN 4108-2"])
        self.assertIn(("a", "s", "cites"), self.edges([a, s]))

    def test_uncited_reference_becomes_a_reference_node(self):
        a = rec("a", "Citing paper", refs=[("Roe (2021). Glare.", "10.9/zz")])
        nodes, edges = library.build_graph([a], [])
        self.assertIn("doi:10.9/zz", {n["id"] for n in nodes})
        self.assertIn(("a", "doi:10.9/zz", "cites"), {(e.source, e.target, e.type) for e in edges})

    def test_versions_duplicates_and_same_identifier(self):
        old = rec("old", "Daylight design guide for schools", authors=["Doe, Jane"], date="2019")
        new = rec("new", "Daylight design guide for schools", authors=["Doe, Jane"], date="2023")
        copy1 = rec("cp1", "Copy", sha="f" * 64)
        copy2 = rec("cp2", "Copy", sha="f" * 64)
        p1 = rec("p1", "Preprint", doi="10.5/same")
        p2 = rec("p2", "Published", doi="10.5/same")
        edges = library.build_edges([old, new, copy1, copy2, p1, p2], [])
        kinds = {(e.source, e.target, e.type) for e in edges}
        self.assertIn(("new", "old", "version_of"), kinds)
        self.assertEqual(sum(1 for e in edges if e.type == "duplicate"), 1)
        self.assertEqual(sum(1 for e in edges if e.type == "same_identifier"), 1)

    def test_same_title_without_author_is_not_a_version(self):
        a = rec("a", "Minutes of the site meeting", date="2024")
        b = rec("b", "Minutes of the site meeting", date="2025")
        self.assertFalse([e for e in library.build_edges([a, b], []) if e.type == "version_of"])

    def test_shared_field_links_through_a_value_node(self):
        a = rec("a", "A", project="P-7")
        b = rec("b", "B", project="p-7 ")
        c = rec("c", "C", project="P-8")
        nodes, edges = library.build_graph([a, b, c], ["project"])
        node_ids = {n["id"] for n in nodes}
        self.assertIn("project:p-7", node_ids)
        targets = {(e.source, e.target) for e in edges if e.type == "has_project"}
        self.assertIn(("a", "project:p-7"), targets)
        self.assertIn(("b", "project:p-7"), targets)


class FolderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        inp = cls.root / "in"
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), "Daylight in Deep Plan Offices", fontsize=20)
        page.insert_textbox(pymupdf.Rect(72, 120, 523, 300), "A study of daylight. " * 5, fontsize=11)
        page.insert_text((72, 760), "https://doi.org/10.1234/paper.1", fontsize=8)
        fixtures._finish(doc, inp / "paper.pdf")
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), "Office Retrofit Report", fontsize=20)
        page.insert_textbox(
            pymupdf.Rect(72, 120, 523, 500),
            "The retrofit follows earlier work [1].\n\nReferences\n[1] Doe, J. (2019). Daylight in Deep Plan Offices. "
            "Building Research. https://doi.org/10.1234/paper.1\n[2] Roe, R. (2020). Another study. Journal. https://doi.org/10.5555/another.2\n",
            fontsize=10,
        )
        fixtures._finish(doc, inp / "report.pdf")
        cls.inp = inp
        cls.out = cls.root / "out"
        with fixtures.quiet():
            convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def test_linked_documents_sections(self):
        report = self.note("report")
        self.assertIn("## Linked documents", report)
        self.assertIn("[[paper|Daylight in Deep Plan Offices]]", report)
        self.assertIn("**Cites:**", report)
        self.assertIn("**Cited by:**", self.note("paper"))
        self.assertIn("[[report|Office Retrofit Report]]", self.note("paper"))

    def test_library_files(self):
        lib = self.out / library.LIBRARY_DIR
        catalog = [json.loads(line) for line in (lib / "catalog.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted(c["slug"] for c in catalog), ["paper", "report"])
        with open(lib / "edges.csv", encoding="utf-8", newline="") as fh:
            edges = list(csv.DictReader(fh))
        self.assertTrue(any(e["type"] == "cites" and e["target"].startswith("doi:") for e in edges))
        self.assertTrue(any(e["type"] == "cites" and not e["target"].startswith("doi:") for e in edges))
        self.assertEqual(scan_outputs(self.out)["record_problems"], [])

    def test_link_command_is_idempotent_and_files_mode_leaves_notes(self):
        before = self.note("report")
        with fixtures.quiet():
            self.assertEqual(main(["link", str(self.out)]), 0)
        self.assertEqual(self.note("report"), before)
        out2 = self.root / "out_files"
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out2), library="files")
        self.assertNotIn("## Linked documents", (out2 / "report" / "report.md").read_text(encoding="utf-8"))
        self.assertTrue((out2 / library.LIBRARY_DIR / "edges.csv").is_file())

    def test_library_off(self):
        out3 = self.root / "out_off"
        with fixtures.quiet():
            convert_many([str(self.inp / "paper.pdf")], str(out3), library="off")
        self.assertFalse((out3 / library.LIBRARY_DIR).exists())

    def test_audit_finds_broken_edges(self):
        out4 = self.root / "out_broken"
        with fixtures.quiet():
            convert_many([str(self.inp)], str(out4))
        with open(out4 / library.LIBRARY_DIR / "edges.csv", "a", encoding="utf-8", newline="") as fh:
            fh.write("nowhere123456,paper,cites,test\n")
        problems = dict(scan_outputs(out4)["record_problems"])
        self.assertIn(library.LIBRARY_DIR, problems)


if __name__ == "__main__":
    unittest.main()
