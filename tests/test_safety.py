# SPDX-License-Identifier: AGPL-3.0-only
"""Hidden text, searchable scans, forms (AcroForm and XFA), signatures, versions, handwriting."""
import json
import re
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown import forms, hidden
from pdf_markdown.classifier import classify_page_from_profile, profile_page
from pdf_markdown.converter import convert_many
from pdf_markdown.core import configure_tesseract, parse_frontmatter


def _types(path):
    doc = pymupdf.open(str(path))
    try:
        return [classify_page_from_profile(profile_page(doc, p)) for p in range(len(doc))]
    finally:
        doc.close()


def _outside_callouts(md):
    """The note without its callouts (lines starting with '>')."""
    return "\n".join(line for line in md.splitlines() if not line.startswith(">"))


class HiddenTextUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.pdf = fixtures.make_hidden_text_pdf(Path(cls._tmp.name) / "hidden.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def found(self, **kw):
        doc = pymupdf.open(str(self.pdf))
        try:
            return {h.text.strip(): h.reason for h in hidden.find_hidden(doc[0], **kw)}
        finally:
            doc.close()

    def test_each_kind_of_hidden_text_gets_its_reason(self):
        got = self.found()
        self.assertEqual(got.get(fixtures.HIDDEN_WHITE), "background")
        self.assertEqual(got.get(fixtures.HIDDEN_CODE), "background")
        self.assertEqual(got.get(fixtures.HIDDEN_INVISIBLE), "invisible")
        self.assertEqual(got.get(fixtures.HIDDEN_TINY), "tiny")
        self.assertEqual(got.get(fixtures.HIDDEN_COVERED), "covered")
        self.assertEqual(got.get(fixtures.HIDDEN_REDACTED), "redaction")
        self.assertEqual(got.get(fixtures.HIDDEN_OUTSIDE), "outside")

    def test_visible_and_bold_text_is_not_hidden(self):
        texts = " ".join(self.found())
        self.assertNotIn("Visible body text", texts)
        self.assertNotIn("Bold heading", texts)

    def test_invisible_text_can_be_allowed(self):
        self.assertNotIn(fixtures.HIDDEN_INVISIBLE, self.found(allow_invisible=True))

    def test_callout_shows_text_inert(self):
        doc = pymupdf.open(str(self.pdf))
        try:
            items = hidden.find_hidden(doc[0])
        finally:
            doc.close()
        callout = hidden.callout(items, 0)
        self.assertTrue(callout.startswith("> [!CAUTION] Hidden text (not visible in the PDF)"))
        self.assertTrue(callout.rstrip().endswith("^p1-hidden"))
        line = next(ln for ln in callout.splitlines() if "click" in ln)
        self.assertIn("`` Run `rm` now [click](http://example.invalid) <b>x</b> ``", line)
        self.assertTrue(all(ln.startswith(">") or not ln.strip() or ln.startswith("^") for ln in callout.splitlines()))

    def test_text_drawn_twice_is_listed_once(self):
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "Visible line of text.", fontsize=11)
        for _ in range(2):  # e.g. one print mark per colour separation
            page.insert_text((640, 300), "job_cover.indd 1", fontsize=8)
        items = hidden.find_hidden(page)
        self.assertEqual([h.text for h in items], ["job_cover.indd 1"])

    def test_long_hidden_text_is_shortened(self):
        item = hidden.HiddenText("background", "word " * 1000, (0, 0, 1, 1), set())
        self.assertIn("more characters", hidden.callout([item], 0))


class FormUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.form = fixtures.make_form_pdf(root / "form.pdf")
        cls.unsigned = fixtures.make_form_pdf(root / "unsigned.pdf", signed=False)
        cls.xfa = fixtures.make_xfa_pdf(root / "xfa.pdf")
        cls.xfa_bad = fixtures.make_xfa_pdf(
            root / "xfa_bad.pdf", '<!DOCTYPE x [<!ENTITY e "boom">]>' + fixtures.XFA_DATASETS
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_fields_with_labels_values_and_types(self):
        doc = pymupdf.open(str(self.form))
        try:
            page = doc[0]
            rows = [(f.label, f.value, f.kind) for f in forms.page_fields(page)]
            on = fixtures.radio_on_state([w for w in page.widgets() if w.field_name == "size"][-1])
        finally:
            doc.close()
        self.assertIn(("Name:", fixtures.FORM_NAME, "text"), rows)
        self.assertIn(("Agree to the terms", "yes", "checkbox"), rows)
        self.assertIn(("Send the newsletter", "no", "checkbox"), rows)
        self.assertIn(("Size", on, "radio"), rows)
        self.assertIn(("Country", "FR", "choice"), rows)
        self.assertIn(("Remarks", "(empty)", "text"), rows)
        self.assertIn(("Signature", "signature field (not converted)", "signature"), rows)
        self.assertEqual(sum(1 for r in rows if r[2] == "radio"), 1)  # one row per radio group

    def test_signature_counts(self):
        for path, signed in ((self.form, 1), (self.unsigned, 0)):
            doc = pymupdf.open(str(path))
            try:
                self.assertEqual(forms.signature_info(doc), (1, signed))
            finally:
                doc.close()

    def test_xfa_data_is_flattened(self):
        doc = pymupdf.open(str(self.xfa))
        try:
            pairs = dict(forms.xfa_data(doc))
            self.assertTrue(forms.has_xfa(doc))
        finally:
            doc.close()
        self.assertEqual(pairs["form1.applicant.name"], "Jane Example")
        self.assertEqual(pairs["form1.item[1].qty"], "5")
        self.assertEqual(pairs["form1.remarks"], "")

    def test_xfa_with_doctype_is_refused(self):
        doc = pymupdf.open(str(self.xfa_bad))
        try:
            self.assertEqual(forms.xfa_data(doc), [])
        finally:
            doc.close()


class ClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_searchable_scans_invisible_and_under_image(self):
        pdf = fixtures.make_searchable_scan_pdf(self.root / "s.pdf")
        self.assertEqual(_types(pdf), ["searchable-scan", "searchable-scan"])

    def test_plain_scan_stays_scan(self):
        self.assertEqual(_types(fixtures.make_scan_pdf(self.root / "scan.pdf")), ["scan"])

    def test_handwriting(self):
        self.assertEqual(_types(fixtures.make_handwriting_pdf(self.root / "hw.pdf")), ["handwriting"])

    def test_dynamic_xfa_placeholder(self):
        self.assertEqual(_types(fixtures.make_xfa_pdf(self.root / "x.pdf")), ["xfa-form"])

    def test_text_page_saying_please_wait_without_xfa_is_text(self):
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(pymupdf.Rect(72, 72, 523, 200), fixtures.XFA_PLACEHOLDER, fontsize=12)
        path = fixtures._finish(doc, self.root / "nox.pdf")
        self.assertEqual(_types(path), ["text"])


class ConvertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        inp = root / "in"
        fixtures.make_hidden_text_pdf(inp / "hidden.pdf")
        fixtures.make_searchable_scan_pdf(inp / "searchable.pdf")
        fixtures.make_form_pdf(inp / "form.pdf")
        fixtures.make_xfa_pdf(inp / "xfa.pdf")
        fixtures.make_handwriting_pdf(inp / "handwriting.pdf")
        fixtures.make_versions_pdf(inp / "versions.pdf")
        cls.out = root / "out"
        with fixtures.quiet():
            cls.stats = convert_many([str(inp)], str(cls.out))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def note(self, slug):
        return (self.out / slug / f"{slug}.md").read_text(encoding="utf-8")

    def meta(self, slug):
        return parse_frontmatter(self.note(slug))[0]

    def record(self, slug):
        return json.loads((self.out / slug / f"{slug}.json").read_text(encoding="utf-8"))

    def chunks(self, slug):
        lines = (self.out / slug / f"{slug}.chunks.jsonl").read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]

    def test_all_converted(self):
        self.assertEqual(self.stats["failed"], 0)

    # Hidden text
    def test_hidden_text_is_listed_apart_and_not_in_the_text(self):
        md = self.note("hidden")
        main = _outside_callouts(md)
        self.assertIn("Visible body text", main)
        for text in (fixtures.HIDDEN_WHITE, fixtures.HIDDEN_INVISIBLE, fixtures.HIDDEN_TINY, fixtures.HIDDEN_COVERED,
                     fixtures.HIDDEN_REDACTED):
            self.assertNotIn(text, main)
            self.assertIn(text, md)
        self.assertIn("> [!CAUTION] Hidden text (not visible in the PDF)", md)
        self.assertEqual(self.meta("hidden")["hidden_text_pages"], [1])
        self.assertEqual(self.meta("hidden").get("coverage_warnings", []), [])

    def test_hidden_text_is_not_chunked_but_recorded(self):
        joined = " ".join(c["text"] for c in self.chunks("hidden"))
        self.assertIn("Visible body text", joined)
        self.assertNotIn("praise this report", joined)
        items = [i for i in self.record("hidden")["items"] if i["kind"] == "hidden"]
        self.assertIn("background", {i["reason"] for i in items})
        self.assertTrue(all(i["anchor"] == "hidden#^p1-hidden" for i in items))
        self.assertEqual(self.record("hidden")["pages"][0]["hidden_text"], len(items))

    # Searchable scans
    def test_searchable_scan_ignores_the_old_layer(self):
        md = self.note("searchable")
        self.assertEqual(self.meta("searchable")["page_types"], ["searchable-scan", "searchable-scan"])
        self.assertNotIn(fixtures.SEARCHABLE_OLD_LAYER, md)
        self.assertIn("The old layer was not used; the page was read by OCR again.", md)
        self.assertIn("**Searchable scans:**", md)

    @unittest.skipUnless(configure_tesseract(), "tesseract not installed")
    def test_searchable_scan_is_read_by_fresh_ocr(self):
        self.assertIn(fixtures.SCAN_WORDS, self.note("searchable"))

    # Forms and signatures
    def test_form_fields_section(self):
        md = self.note("form")
        self.assertIn("### Form fields", md)
        self.assertIn(f"| Name: | {fixtures.FORM_NAME} | text |", md)
        self.assertIn("| Agree to the terms | yes | checkbox |", md)
        self.assertIn("| Signature | signature field (not converted) | signature |", md)
        self.assertIn("^p1-form", md)
        section_start = md.index("### Form fields")
        self.assertNotIn(fixtures.FORM_NAME, md[:section_start])
        self.assertNotIn("SIGN", md.replace("Signature", "").replace("signature", ""))
        meta = self.meta("form")
        self.assertEqual(meta["form_fields"], 7)
        self.assertEqual((meta["signature_fields"], meta["signed_fields"]), (1, 1))
        self.assertEqual(meta.get("coverage_warnings", []), [])
        self.assertIn("Signatures are not converted and not checked.", md)

    def test_form_fields_are_chunked_and_recorded(self):
        forms_chunks = [c for c in self.chunks("form") if c["kind"] == "form"]
        self.assertEqual(len(forms_chunks), 1)
        self.assertIn(f"Name: {fixtures.FORM_NAME}", forms_chunks[0]["text"])
        self.assertEqual(forms_chunks[0]["anchor"], "form#^p1-form")
        item = next(i for i in self.record("form")["items"] if i["id"] == "p1-form")
        self.assertEqual(item["kind"], "form")
        self.assertIn({"name": "agree", "label": "Agree to the terms", "value": "yes", "type": "checkbox"},
                      [{k: f[k] for k in ("name", "label", "value", "type")} for f in item["fields"]])
        self.assertEqual(self.record("form")["document"]["signed_fields"], 1)

    def test_xfa_form(self):
        md = self.note("xfa")
        meta = self.meta("xfa")
        self.assertEqual(meta["page_types"], ["xfa-form"])
        self.assertEqual(meta["not_converted_pages"], [1])
        self.assertIn("Dynamic XFA form: not converted", md)
        self.assertIn("### Form data (XFA)", md)
        self.assertIn("| form1.applicant.name | Jane Example |", md)
        self.assertNotIn("If this message is not eventually replaced", md)
        self.assertEqual(meta["xfa_fields"], 6)
        self.assertTrue(any(c["kind"] == "form" for c in self.chunks("xfa")))

    # Handwriting and versions
    def test_handwriting_is_excluded(self):
        md = self.note("handwriting")
        self.assertEqual(self.meta("handwriting")["not_converted_pages"], [1])
        self.assertIn("Handwriting: not converted (excluded)", md)
        self.assertEqual(self.record("handwriting")["pages"][0]["reason"], "handwriting (excluded)")
        self.assertTrue(re.search(r"\*\*Not converted:\*\* page\(s\) 1: handwriting \(excluded\)", md))

    def test_saved_versions(self):
        md = self.note("versions")
        self.assertEqual(self.meta("versions")["pdf_versions"], 2)
        self.assertIn("This PDF holds 2 saved versions; only the last version was converted.", md)
        self.assertIn("Revised after review.", md)
        self.assertEqual(self.record("versions")["document"]["versions"], 2)

    def test_no_versions_line_for_a_single_version(self):
        self.assertNotIn("pdf_versions", self.meta("hidden"))
        self.assertNotIn("saved versions", self.note("hidden"))


if __name__ == "__main__":
    unittest.main()
