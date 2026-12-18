# SPDX-License-Identifier: AGPL-3.0-only
"""Two different PDFs never share one output folder."""
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown.converter import CACHE_NAME, convert_many


def pdf(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page()
    for line in range(12):
        page.insert_text((60, 80 + line * 16), f"{text}: an ordinary line of running text, number {line}.")
    doc.save(str(path))
    doc.close()
    return path


class OutputNames(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"

    def convert(self, *inputs):
        with fixtures.quiet():
            return convert_many([str(i) for i in inputs], str(self.out))

    def texts(self):
        return {p.parent.name: p.read_text(encoding="utf-8") for p in sorted(self.out.glob("*/*.md"))}

    def holds(self, *words):
        texts = self.texts()
        self.assertEqual(len(texts), len(words), sorted(texts))
        for word in words:
            self.assertEqual(sum(word in t for t in texts.values()), 1, word)

    def test_same_name_from_another_folder_in_a_later_run(self):
        a, b = pdf(self.root / "a/report.pdf", "Alpha"), pdf(self.root / "b/report.pdf", "Beta")
        self.convert(a)
        self.convert(b)
        self.holds("Alpha", "Beta")
        self.assertEqual(self.convert(a, b)["cached"], 2)
        self.holds("Alpha", "Beta")

    def test_a_new_version_replaces_its_own_output_only(self):
        a, b = pdf(self.root / "a/report.pdf", "Alpha"), pdf(self.root / "b/report.pdf", "Beta")
        self.convert(a)
        self.convert(b)
        pdf(b, "Gamma")
        self.convert(b)
        self.holds("Alpha", "Gamma")
        pdf(a, "Delta")
        self.convert(a)
        self.holds("Delta", "Gamma")

    def test_names_that_differ_only_in_case(self):
        a, b = pdf(self.root / "a/Plan.pdf", "Alpha"), pdf(self.root / "b/plan.pdf", "Beta")
        self.convert(a, b)
        self.holds("Alpha", "Beta")

    def test_cache_of_an_older_version_is_still_used(self):
        a = pdf(self.root / "a/report.pdf", "Alpha")
        self.convert(a)
        cache = self.out / CACHE_NAME
        data = json.loads(cache.read_text(encoding="utf-8"))
        for entry in data["documents"].values():
            del entry["source_id"]
        cache.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.convert(a)["cached"], 1)
        self.convert(pdf(self.root / "b/report.pdf", "Beta"))
        self.holds("Alpha", "Beta")


if __name__ == "__main__":
    unittest.main()
