# SPDX-License-Identifier: AGPL-3.0-only
import io
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import identifiers, lookup, metadata, references, sidecar
from pdf_markdown.converter import convert_many
from pdf_markdown.core import parse_frontmatter

XMP = """<?xpacket begin='' id='W5M0MpCehiHzreSzNTczkc9d'?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">
<dc:title><rdf:Alt><rdf:li xml:lang="x-default">Daylight in Deep Plan Offices</rdf:li></rdf:Alt></dc:title>
<dc:creator><rdf:Seq><rdf:li>Doe, Jane</rdf:li><rdf:li>Roe, Richard</rdf:li></rdf:Seq></dc:creator>
<dc:subject><rdf:Bag><rdf:li>daylight</rdf:li><rdf:li>offices</rdf:li></rdf:Bag></dc:subject>
<prism:doi>10.1234/example.5678</prism:doi>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end='w'?>"""


class IdentifierTests(unittest.TestCase):
    def values(self, text, kind):
        return [i.value for i in identifiers.find_identifiers(text) if i.kind == kind]

    def test_doi_trailing_punctuation(self):
        self.assertEqual(self.values("See https://doi.org/10.1000/XYZ-123). Next.", "doi"), ["10.1000/xyz-123"])

    def test_isbn_checksums(self):
        self.assertEqual(self.values("ISBN 978-3-16-148410-0 and ISBN 978-3-16-148410-1", "isbn"), ["9783161484100"])
        self.assertEqual(self.values("ISBN 0-8044-2957-X", "isbn"), ["080442957X"])

    def test_issn_checksum(self):
        self.assertEqual(self.values("ISSN 0378-5955, ISSN 0378-5956", "issn"), ["0378-5955"])

    def test_arxiv(self):
        self.assertEqual(self.values("Preprint arXiv:2101.01234v2 [cs.CL]", "arxiv"), ["2101.01234"])

    def test_standards(self):
        found = self.values("According to DIN EN ISO 13790:2008 and DIN 4108-2 (2013), see also VDI 6011 Blatt 1.", "standard")
        self.assertIn("DIN EN ISO 13790", found)
        self.assertIn("DIN 4108-2", found)
        self.assertIn("VDI 6011", found)

    def test_url(self):
        self.assertEqual(self.values("Data at (https://example.org/data.csv).", "url"), ["https://example.org/data.csv"])

    def test_no_false_isbn_from_numbers(self):
        self.assertEqual(self.values("Phone 978 316 148 410 0 is not an ISBN.", "isbn"), [])


class ReferenceTests(unittest.TestCase):
    PAGES = [
        "Intro text citing [1] and [2].",
        "References\n[1] Doe, J. (2019). Daylight in offices. Building Research, 4, 1-10. https://doi.org/10.1234/abc.1\n"
        "[2] Roe, R. (2021). Glare metrics revisited. Lighting Journal.\n\nAppendix A\nTable of extra data 2022.",
    ]

    def test_entries(self):
        refs = references.find_references(self.PAGES)
        self.assertEqual(len(refs), 2)
        self.assertEqual(refs[0]["doi"], "10.1234/abc.1")
        self.assertEqual(refs[0]["year"], "2019")
        self.assertEqual(refs[0]["page"], 2)
        self.assertIn("Daylight in offices", refs[0]["title"])
        self.assertNotIn("Appendix", refs[1]["text"])

    def test_no_heading_no_references(self):
        self.assertEqual(references.find_references(["Just text [1] Doe 2019."]), [])


class MetadataTests(unittest.TestCase):
    def test_xmp(self):
        meta = metadata.parse_xmp(XMP)
        self.assertEqual(meta["title"], "Daylight in Deep Plan Offices")
        self.assertEqual(meta["authors"], ["Doe, Jane", "Roe, Richard"])
        self.assertEqual(meta["keywords"], ["daylight", "offices"])
        self.assertEqual(meta["doi"], "10.1234/example.5678")

    def test_xmp_with_entities_is_refused(self):
        bad = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
        self.assertEqual(metadata.parse_xmp(bad), {})

    def test_junk_titles(self):
        for junk in ("Microsoft Word - report_v3.docx", "untitled", "Slide 1", "plan.dwg", ""):
            self.assertFalse(metadata.usable_title(junk), junk)
        self.assertTrue(metadata.usable_title("Daylight in Deep Plan Offices"))

    def test_merge_priority_and_sources(self):
        meta, sources = metadata.merge(
            [
                ("sidecar", {"title": "From the register", "project": "P-7"}),
                ("xmp", {"title": "XMP title", "authors": ["Doe, Jane"]}),
                ("file name", {"title": "file"}),
            ]
        )
        self.assertEqual(meta["title"], "From the register")
        self.assertEqual(meta["authors"], ["Doe, Jane"])
        self.assertEqual(sources["title"], "sidecar")
        self.assertEqual(sources["authors"], "xmp")

    def test_first_page_title_stops_at_the_author_line(self):
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 80), "Graph-based Learning for Code Checking", fontsize=16, fontname="hebo")
        font = pymupdf.Font("hebo")
        tw = pymupdf.TextWriter(page.rect)
        _r, end = tw.append((72, 100), "Exploring Graph Neural Networks", font=font, fontsize=16)
        tw.append((end.x, end.y - 6), "1", font=font, fontsize=8)  # footnote marker in the title line
        tw.write_text(page)
        page.insert_text((72, 130), "Jane Example, Richard Roe", fontsize=16, fontname="helv")
        page.insert_textbox(pymupdf.Rect(72, 160, 523, 400), "Body text of the paper. " * 40, fontsize=10)
        self.assertEqual(metadata.first_page_title(page),
                         "Graph-based Learning for Code Checking Exploring Graph Neural Networks")

    def test_split_authors(self):
        self.assertEqual(metadata.split_authors("Doe, J.; Roe, R."), ["Doe, J.", "Roe, R."])
        self.assertEqual(metadata.split_authors("Jane Doe and Richard Roe"), ["Jane Doe", "Richard Roe"])


class SidecarTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_csl_json(self):
        path = self.write("lib.json", json.dumps([{
            "id": "doe2019", "type": "article-journal", "title": "Daylight", "DOI": "10.1234/ABC.1",
            "author": [{"family": "Doe", "given": "Jane"}, {"literal": "Lighting Group"}],
            "issued": {"date-parts": [[2019, 5]]}, "container-title": "Building Research", "keyword": "daylight, glare",
        }]))
        rec = sidecar.load_sidecars([path]).match(doi="10.1234/abc.1")
        self.assertEqual(rec["authors"], ["Doe, Jane", "Lighting Group"])
        self.assertEqual(rec["year"], "2019")
        self.assertEqual(rec["date"], "2019-05")
        self.assertEqual(rec["citekey"], "doe2019")
        self.assertEqual(rec["keywords"], ["daylight", "glare"])

    def test_bibtex_with_file_field(self):
        path = self.write("lib.bib", """@article{roe2021,
  title = {Glare {Metrics} Revisited},
  author = {Roe, Richard and M{\\"u}ller, Anna},
  year = 2021, journal = "Lighting Journal",
  file = {Full Text PDF:storage/ABCD/roe_glare.pdf:application/pdf}
}""")
        rec = sidecar.load_sidecars([path]).match(filename="roe_glare.pdf")
        self.assertEqual(rec["title"], "Glare Metrics Revisited")
        self.assertEqual(rec["authors"], ["Roe, Richard", "Müller, Anna"])
        self.assertEqual(rec["container"], "Lighting Journal")

    def test_ris(self):
        path = self.write("lib.ris", "TY  - RPRT\nTI  - Site Report\nAU  - Doe, Jane\nPY  - 2024///\nL1  - internal-pdf://0123456789/site%20report.pdf\nER  - \n")
        rec = sidecar.load_sidecars([path]).match(filename="site report.pdf")
        self.assertEqual(rec["title"], "Site Report")
        self.assertEqual(rec["year"], "2024")
        self.assertEqual(sidecar._basename("file:docs/site%20report.pdf"), "site report.pdf")

    def test_csv_extra_columns_and_sha(self):
        path = self.write("register.csv", "file,title,project,Document code\nplan.pdf,Ground floor plan,P-7,A-101\n")
        index = sidecar.load_sidecars([path])
        rec = index.match(filename="PLAN.pdf")
        self.assertEqual(rec["title"], "Ground floor plan")
        self.assertEqual(rec["fields"], {"project": "P-7", "document_code": "A-101"})
        self.assertIsNone(index.match(filename="other.pdf"))

    def test_unsupported_format(self):
        with self.assertRaises(ValueError):
            sidecar.load_sidecars([self.write("lib.txt", "x")])


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class LookupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self._tmp.name) / "lookup.json"
        self.urls = []

    def tearDown(self):
        self._tmp.cleanup()

    def opener(self, request, timeout=0):
        self.urls.append(request.full_url)
        body = {"message": {"title": ["Daylight"], "author": [{"family": "Doe", "given": "Jane"}],
                            "issued": {"date-parts": [[2019, 5, 2]]}, "container-title": ["Building Research"],
                            "publisher": "Example Press", "DOI": "10.1234/abc.1", "type": "journal-article"}}
        return FakeResponse(json.dumps(body).encode())

    def test_crossref_sends_only_the_doi(self):
        lk = lookup.Lookup("crossref", self.cache, opener=self.opener)
        rec = lk.fetch("10.1234/abc.1")
        self.assertEqual(rec["title"], "Daylight")
        self.assertEqual(rec["authors"], ["Doe, Jane"])
        self.assertEqual(rec["date"], "2019-05-02")
        self.assertEqual(self.urls, ["https://api.crossref.org/works/10.1234/abc.1"])
        lk.save()
        again = lookup.Lookup("crossref", self.cache, opener=self.opener)
        self.assertEqual(again.fetch("10.1234/abc.1")["title"], "Daylight")
        self.assertEqual(len(self.urls), 1)  # served from the cache

    def test_invalid_doi_is_not_sent(self):
        lk = lookup.Lookup("crossref", self.cache, opener=self.opener)
        self.assertEqual(lk.fetch("not a doi with text"), {})
        self.assertEqual(self.urls, [])

    def test_network_error_returns_nothing(self):
        def broken(request, timeout=0):
            raise OSError("offline")

        with fixtures.quiet():
            self.assertEqual(lookup.Lookup("openalex", self.cache, opener=broken).fetch("10.1234/abc.1"), {})


class ConverterMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.pdf = root / "in" / "paper_v3.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 90), "Daylight in Deep Plan Offices", fontsize=20)
        page.insert_textbox(pymupdf.Rect(72, 120, 523, 300), "This study follows DIN 4108-2 and earlier work [1]. " * 3, fontsize=11)
        page.insert_text((72, 760), "https://doi.org/10.1234/example.5678", fontsize=8)
        page2 = doc.new_page(width=595, height=842)
        page2.insert_textbox(
            pymupdf.Rect(72, 72, 523, 400),
            "References\n[1] Roe, R. (2021). Glare metrics revisited. Lighting Journal. https://doi.org/10.9999/glare.2\n",
            fontsize=10,
        )
        fixtures._finish(doc, cls.pdf)
        cls.register = root / "register.csv"
        cls.register.write_text("file,project\npaper_v3.pdf,P-7\n", encoding="utf-8")
        cls.out = root / "out"
        with fixtures.quiet():
            convert_many([str(cls.pdf)], str(cls.out), metadata_files=[str(cls.register)])
        cls.md = (cls.out / "paper_v3" / "paper_v3.md").read_text(encoding="utf-8")
        cls.rec = json.loads((cls.out / "paper_v3" / "paper_v3.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_front_matter(self):
        meta, body = parse_frontmatter(self.md)
        self.assertEqual(meta["title"], "Daylight in Deep Plan Offices")  # from the first page, not the file name
        self.assertEqual(meta["doi"], "10.1234/example.5678")
        self.assertEqual(meta["project"], "P-7")
        self.assertIn("title: text", meta["metadata_sources"])
        self.assertIn("project: sidecar", meta["metadata_sources"])
        self.assertIn("paper_v3", meta["aliases"])
        self.assertTrue(body.lstrip().startswith("# Daylight in Deep Plan Offices"))

    def test_record(self):
        kinds = {(i["kind"], i["value"]) for i in self.rec["identifiers"]}
        self.assertIn(("doi", "10.1234/example.5678"), kinds)
        mentions = {(i["kind"], i["value"]) for i in self.rec["mentions"]}
        self.assertIn(("standard", "DIN 4108-2"), mentions)
        self.assertIn(("doi", "10.9999/glare.2"), mentions)
        self.assertEqual(self.rec["references"][0]["doi"], "10.9999/glare.2")
        self.assertEqual(self.rec["metadata"]["project"], "P-7")

    def test_changed_sidecar_row_converts_again(self):
        self.register.write_text("file,project\npaper_v3.pdf,P-8\n", encoding="utf-8")
        with fixtures.quiet():
            stats = convert_many([str(self.pdf)], str(self.out), metadata_files=[str(self.register)])
        self.assertEqual(stats["converted"], 1)
        meta, _ = parse_frontmatter((self.out / "paper_v3" / "paper_v3.md").read_text(encoding="utf-8"))
        self.assertEqual(meta["project"], "P-8")
        with fixtures.quiet():
            stats = convert_many([str(self.pdf)], str(self.out), metadata_files=[str(self.register)])
        self.assertEqual(stats["cached"], 1)


if __name__ == "__main__":
    unittest.main()
