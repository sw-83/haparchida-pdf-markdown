# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for the bugs found in the review before release 0.9.2. All documents are invented."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import pymupdf

import fixtures
from pdf_markdown.converter import CACHE_NAME, convert_many, discover_targets
from pdf_markdown.hidden import find_hidden
from pdf_markdown.llm.guard import LocalEndpointError, http_get_json, http_post_json
from pdf_markdown.tables import TableResult, join_continued_tables

SECRET = "SECRETPRICE"
ROWS = [["Room", "Use", "Area"], ["1.01", "Office", "21.20"], ["1.02", "Store", "8.40"], ["1.03", "Hall", "40.00"]]


def grid(page, rows, top=240, cell=(150, 30), left=72):
    """A ruled table; returns the left text position of each cell."""
    width, height = cell
    for r in range(len(rows) + 1):
        page.draw_line((left, top + r * height), (left + width * len(rows[0]), top + r * height))
    for c in range(len(rows[0]) + 1):
        page.draw_line((left + c * width, top), (left + c * width, top + height * len(rows)))
    spots = {}
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            spots[r, c] = (left + c * width + 6, top + r * height + 13)
            if text:
                page.insert_text(spots[r, c], text, fontsize=9)
    return spots


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def pdf(self, name, draw):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = pymupdf.open()
        page = doc.new_page(width=595, height=842)
        page.insert_textbox(pymupdf.Rect(72, 72, 523, 200), fixtures.PARAGRAPH, fontsize=11)
        draw(page)
        doc.save(str(path))
        doc.close()
        return path

    def convert(self, path, **options):
        out = self.root / f"out_{len(list(self.root.glob('out_*')))}"
        with fixtures.quiet():
            convert_many([str(path)], str(out), **options)
        return out


class HiddenTextInTables(Case):
    def both_engines(self, draw, check):
        path = self.pdf("doc.pdf", draw)
        for engine in ("default", "alt"):
            with self.subTest(engine=engine):
                out = self.convert(path, engine=engine)
                note = next(out.glob("doc/doc.md")).read_text(encoding="utf-8")
                tables = "\n".join(p.read_text(encoding="utf-8-sig") for p in out.glob("doc/**/*.csv"))
                chunks = "\n".join(p.read_text(encoding="utf-8") for p in out.glob("**/*chunks*.jsonl"))
                check(note, tables, chunks)

    def test_white_text_in_a_cell(self):
        def draw(page):
            spots = grid(page, ROWS)
            page.insert_text((spots[1, 1][0] + 50, spots[1, 1][1]), SECRET, fontsize=9, color=(1, 1, 1))
            page.insert_text((spots[2, 1][0], spots[2, 1][1] + 12), f"{SECRET} 99", fontsize=9, color=(1, 1, 1))

        def check(note, tables, chunks):
            self.assertNotIn(SECRET, tables)
            self.assertNotIn(SECRET, chunks)
            self.assertNotIn("99", tables)
            self.assertIn("Office", tables)
            self.assertIn("Store", tables)
            table = "\n".join(line for line in note.splitlines() if line.startswith("|"))
            self.assertNotIn(SECRET, table)
            self.assertIn("40.00", table)
            self.assertEqual(note.count(SECRET), 2)          # listed apart, once per place
            self.assertNotIn("Table check", note)

        self.both_engines(draw, check)

    def test_an_output_of_an_earlier_version_is_written_again(self):
        for hidden, expected in ((True, "converted"), (False, "cached")):
            with self.subTest(hidden=hidden):
                def draw(page):
                    spots = grid(page, ROWS)
                    if hidden:
                        page.insert_text((spots[1, 1][0] + 50, spots[1, 1][1]), SECRET, fontsize=9, color=(1, 1, 1))

                path, out = self.pdf(f"doc{hidden}.pdf", draw), self.root / f"o{hidden}"
                for step in range(2):
                    with fixtures.quiet():
                        stats = convert_many([str(path)], str(out))
                    cache = out / CACHE_NAME
                    data = json.loads(cache.read_text(encoding="utf-8"))
                    for entry in data["documents"].values():
                        entry.pop("source_id")               # as version 0.9.1 wrote it
                    cache.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(stats[expected], 1)

    def test_tables_without_hidden_text_are_read_as_before(self):
        self.both_engines(lambda page: grid(page, ROWS), lambda note, tables, chunks: self.assertIn("1.02,Store,8.40", tables))


class VisibleNextToItsOwnColour(Case):
    """Text is hidden when it has the colour of what surrounds it, not of something on one side."""

    def found(self, draw):
        doc = pymupdf.open(str(self.pdf("page.pdf", draw)))
        try:
            return [h.text for h in find_hidden(doc[0])]
        finally:
            doc.close()

    def test_visible_text_stays(self):
        grey, white = (0.82, 0.83, 0.83), (1, 1, 1)

        def heavy_signs_above_a_grey_field(page):       # the signs fill most of their box, like large bold digits
            page.draw_rect((60, 372, 260, 440), color=grey, fill=grey)
            page.insert_text((74, 358), "nnn", fontsize=56, fontname="zadb", color=grey)

        def title_on_a_gradient(page):                  # no single green covers as much of the box as the white letters
            for x in range(595):
                green = (0.1 + x / 1500, 0.4 + x / 2000, 0.2 + x / 1800)
                page.draw_rect((x, 302, x + 1, 360), color=green, fill=green, width=0)
            page.insert_text((74, 326), "Lighting Panelboards", fontsize=26, color=white)

        self.assertEqual(self.found(heavy_signs_above_a_grey_field), [])
        self.assertEqual(self.found(title_on_a_gradient), [])

    def test_white_text_next_to_a_dark_bar_is_still_found(self):
        def draw(page):
            page.draw_rect((0, 330, 595, 360), color=(0, 0, 0), fill=(0, 0, 0))
            page.insert_text((74, 324), SECRET, fontsize=12, color=(1, 1, 1))
            page.draw_line((70, 320), (170, 320))

        self.assertEqual(self.found(draw), [SECRET])


class Tables(Case):
    @staticmethod
    def table(page, top, bottom, rows):
        return TableResult(page=page, index=1, bbox=(50, top, 500, bottom), rows=rows)

    def test_an_empty_ruled_table_does_not_take_the_number_of_another(self):
        def draw(page):
            grid(page, [["", "", ""], ["", "", ""]], top=180, cell=(60, 20))
            grid(page, ROWS, top=260)
            for r, row in enumerate([["Door", "Width", "Height"], ["D1", "1.01", "2.10"], ["D2", "0.88", "2.10"], ["D3", "1.26", "2.10"], ["D4", "1.51", "2.10"]]):
                for c, text in enumerate(row):
                    page.insert_text((80 + c * 150, 500 + r * 16), text, fontsize=9)

        out = self.convert(self.pdf("doc.pdf", draw))
        note = next(out.glob("doc/doc.md")).read_text(encoding="utf-8")
        for word in ("Office", "D3"):
            self.assertEqual(sum(word in line for line in note.splitlines() if line.startswith("|")), 1, word)
        files = list(out.glob("doc/**/*.csv"))
        self.assertEqual(len(files), 2)

    def test_a_data_row_is_no_repeated_header(self):
        head = self.table(0, 500, 800, [["Door", "Fire rated"], ["D1", "yes"], ["D2", "no"]])
        more = self.table(1, 40, 200, [["D1", "no"], ["D3", "yes"]])
        join_continued_tables({0: [head], 1: [more]}, {0: 842, 1: 842})
        self.assertEqual(head.rows[3:], [["D1", "no"], ["D3", "yes"]])

    def test_a_two_row_header_is_still_removed(self):
        head = self.table(0, 500, 800, [["Room", "Area", "Area"], ["Room", "net", "gross"], ["1", "10", "12"]])
        more = self.table(1, 40, 200, [["Room", "net", "gross"], ["2", "20", "22"]])
        join_continued_tables({0: [head], 1: [more]}, {0: 842, 1: 842})
        self.assertEqual(head.rows[3:], [["2", "20", "22"]])


class SameOutput(Case):
    def test_running_text_has_the_same_order_in_every_run(self):
        path = self.root / "doc.pdf"
        doc = pymupdf.open()
        for number in range(6):
            page = doc.new_page(width=595, height=842)
            for n in range(8):
                page.insert_text((40 + 65 * n, 30), f"Head{chr(65 + n)}", fontsize=8)
                page.insert_text((40 + 65 * n, 820), f"Foot{chr(65 + n)}", fontsize=8)
            page.insert_textbox(pymupdf.Rect(72, 100, 523, 400), fixtures.PARAGRAPH, fontsize=11)
        doc.save(str(path))
        code = "import sys; from pdf_markdown.converter import convert_many; convert_many([sys.argv[1]], sys.argv[2])"
        orders = set()
        for seed in range(4):
            out = self.root / f"out{seed}"
            subprocess.run([sys.executable, "-c", code, str(path), str(out)], check=True, capture_output=True, stdin=subprocess.DEVNULL,
                           env={**os.environ, "PYTHONHASHSEED": str(seed)}, cwd=Path(__file__).resolve().parent.parent)
            record = json.loads((out / "doc" / "doc.json").read_text(encoding="utf-8"))
            orders.add(json.dumps(find_key(record, "running_text")))
        self.assertEqual(len(orders), 1)
        self.assertGreater(len(json.loads(orders.pop())), 3)


def find_key(node, key):
    if isinstance(node, dict):
        if key in node:
            return node[key]
        node = list(node.values())
    for child in node if isinstance(node, list) else []:
        found = find_key(child, key)
        if found is not None:
            return found
    return None


class Folders(Case):
    def test_a_link_out_of_the_allowed_folder_is_not_followed(self):
        outside = self.pdf("private/secret.pdf", lambda page: None)
        self.pdf("shared/plan.pdf", lambda page: None)
        link = self.root / "shared" / "link.pdf"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("no symbolic links here")
        targets, problems = discover_targets([self.root / "shared"], inside=[self.root / "shared"])
        self.assertEqual([t.rel for t in targets], ["plan.pdf"])
        self.assertTrue(any("link.pdf" in p for p in problems))
        self.assertEqual(len(discover_targets([self.root / "shared"])[0]), 2)      # the command line reads what the user links


class LocalModelOnly(unittest.TestCase):
    def test_a_redirect_is_refused(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                seen.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/away":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/away")
                self.end_headers()

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/v1"
        with self.assertRaises(LocalEndpointError):
            http_get_json(url, 5)
        with self.assertRaises(LocalEndpointError):
            http_post_json(url, {"text": "page"}, 5)
        self.assertEqual(seen, ["/v1", "/v1"])


if __name__ == "__main__":
    unittest.main()
