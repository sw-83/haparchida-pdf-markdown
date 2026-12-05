# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

import fixtures
from pdf_markdown import __version__
from pdf_markdown.cli import main


def run(argv):
    with fixtures.quiet() as buf:
        code = main(argv)
    return code, buf.getvalue()


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.pdf = fixtures.make_text_table_pdf(cls.root / "in" / "report.pdf")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_version(self):
        with self.assertRaises(SystemExit) as ctx, fixtures.quiet() as buf:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(__version__, buf.getvalue())

    def test_no_command_prints_help(self):
        code, text = run([])
        self.assertEqual(code, 0)
        self.assertIn("convert", text)

    def test_metadata_option(self):
        register = self.root / "register.csv"
        register.write_text("file,project\nreport.pdf,P-7\n", encoding="utf-8")
        out = self.root / "out_meta"
        code, _text = run(["convert", str(self.pdf), "-o", str(out), "--metadata", str(register)])
        self.assertEqual(code, 0)
        self.assertIn('project: "P-7"', (out / "report" / "report.md").read_text(encoding="utf-8"))

    def test_bad_metadata_file_is_an_argument_error(self):
        bad = self.root / "register.txt"
        bad.write_text("x", encoding="utf-8")
        code, _text = run(["convert", str(self.pdf), "-o", str(self.root / "out_bad"), "--metadata", str(bad)])
        self.assertEqual(code, 2)

    def test_lookup_choices(self):
        with self.assertRaises(SystemExit), fixtures.quiet():
            main(["convert", str(self.pdf), "-o", str(self.root / "x"), "--lookup", "google"])

    def test_convert_inspect_audit(self):
        out = self.root / "out"
        self.assertEqual(run(["convert", str(self.root / "in"), "-o", str(out)])[0], 0)
        code, text = run(["inspect", str(self.pdf)])
        self.assertEqual(code, 0)
        self.assertIn("-> table", text)
        self.assertEqual(run(["audit", str(out)])[0], 0)

    def test_output_is_required(self):
        with self.assertRaises(SystemExit), fixtures.quiet():
            main(["convert", str(self.pdf)])

    def test_remote_llm_url_is_refused(self):
        code, _ = run(
            ["convert", str(self.pdf), "-o", str(self.root / "x"), "--llm", "lmstudio", "--llm-url", "http://203.0.113.7:1234/v1"]
        )
        self.assertEqual(code, 2)

    def test_missing_input_exit_code(self):
        self.assertEqual(run(["convert", str(self.root / "missing.pdf"), "-o", str(self.root / "y")])[0], 1)

    def test_new_options(self):
        out = self.root / "opts"
        code, _ = run(["convert", str(self.pdf), "-o", str(out), "--image-text", "off", "--save-attachments"])
        self.assertEqual(code, 0)
        with self.assertRaises(SystemExit), fixtures.quiet():
            main(["convert", str(self.pdf), "-o", str(out), "--llm-pages", "some"])

    def test_mcp_needs_a_root(self):
        with self.assertRaises(SystemExit), fixtures.quiet():
            main(["mcp"])

    def test_mcp_without_sdk_explains_the_install(self):
        try:
            import mcp  # noqa: F401
            self.skipTest("the MCP SDK is installed")
        except ImportError:
            pass
        code, text = run(["mcp", "--root", str(self.root)])
        self.assertEqual(code, 2)
        self.assertIn('pip install "mcp>=1.27,<2"', text)

    def test_audit_missing_folder(self):
        self.assertEqual(run(["audit", str(self.root / "does_not_exist")])[0], 1)


class InspectSignalTests(unittest.TestCase):
    """`inspect` shows the signals behind the newer page types and page features (read-only)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        t = Path(cls._tmp.name)
        cls.pdfs = {name: str(build(t / f"{name}.pdf")) for name, build in (
            ("form", fixtures.make_form_pdf), ("scan", fixtures.make_searchable_scan_pdf),
            ("hidden", fixtures.make_hidden_text_pdf), ("vertical", fixtures.make_vertical_pdf),
            ("versions", fixtures.make_versions_pdf), ("deck", fixtures.make_slide_deck_pdf))}

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def inspect(self, name):
        code, text = run(["inspect", self.pdfs[name]])
        self.assertEqual(code, 0)
        return text

    def test_form_fields_and_signatures(self):
        text = self.inspect("form")
        self.assertIn("signature fields: 1 (1 signed)", text)
        self.assertRegex(text, r"form fields=[1-9]")

    def test_scan_resolution_and_old_ocr_layer(self):
        text = self.inspect("scan")
        self.assertIn("-> searchable-scan", text)
        self.assertIn("dpi=150", text)

    def test_hidden_text(self):
        self.assertRegex(self.inspect("hidden"), r"hidden=[1-9]")

    def test_reading_direction(self):
        self.assertIn("direction=vertical", self.inspect("vertical"))

    def test_saved_versions(self):
        self.assertIn("saved versions: 2", self.inspect("versions"))

    def test_slide_layout(self):
        text = self.inspect("deck")
        self.assertIn("layout: slides", text)
        self.assertIn("-> slide ", text)


if __name__ == "__main__":
    unittest.main()
