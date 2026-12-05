# SPDX-License-Identifier: AGPL-3.0-only
"""Benchmark: convert synthetic PDFs with known content and score what comes back.

    python examples/benchmark.py
    python examples/benchmark.py --json results.json --keep out_folder

The test PDFs are built at run time by tests/fixtures.py (all content invented): text,
tables (merged header, a value outside the cells, a table over a page break, a table
without lines, a table printed side by side, a confusion matrix with shaded cells and turned
headers), every common annotation type with a reply,
raster figures with caption and text, diagrams and a decision flowchart, outlined text,
scans (100, 150, 200 and 300 dpi, sideways and skewed, German, with an old OCR layer), a
broken font map, a large vector drawing, slides (deck, notes pages, handout), a poster,
hidden text, form fields, a dynamic XFA form, handwriting, saved versions, numbered
clauses, running headers and footnotes, vertical and right-to-left text, and a tagged page
whose empty /ActualText tags hide its text. Each check
compares the output with what the PDF is known to contain. Checks that need OCR (or an
OCR language pack, or a system font) are skipped when it is not installed. Exit code 1
when a check fails.

The numbers show that the extraction steps work on clean, known input. They are not
a measure of accuracy on real-world PDFs; see the README for that.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import re
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import pymupdf  # noqa: E402

import fixtures  # noqa: E402  (tests/fixtures.py)
from pdf_markdown.converter import convert_many  # noqa: E402
from pdf_markdown.core import get_ocr_lang, parse_frontmatter  # noqa: E402
from pdf_markdown.ocr import tesseract_available  # noqa: E402
from pdf_markdown.outcome_audit import scan_outputs  # noqa: E402

# fixture name -> (builder, expected page type of each page)
CASES = {
    "text_table": (fixtures.make_text_table_pdf, ["table"]),
    "figure": (fixtures.make_figure_pdf, ["mixed-raster", "mixed-raster"]),
    "drawing": (fixtures.make_drawing_pdf, ["vector-drawing"]),
    "scan": (fixtures.make_scan_pdf, ["scan"]),
    "annotated": (fixtures.make_annotated_pdf, ["text"]),
    "garbled": (fixtures.make_garbled_pdf, ["garbled"]),
    "complex_table": (fixtures.make_complex_table_pdf, ["table", "table"]),
    "diagram": (fixtures.make_diagram_pdf, ["mixed-diagram"]),
    "outlined": (fixtures.make_outlined_text_pdf, ["outlined-text"]),
    "annotation_set": (fixtures.make_annotation_set_pdf, ["text"]),
    "captioned_figure": (fixtures.make_captioned_figure_pdf, ["mixed-raster"]),
    # slides and posters
    "slides": (fixtures.make_slide_deck_pdf, ["slide"] * 3),
    "notes_pages": (fixtures.make_notes_pages_pdf, ["slide"] * 3),
    "handout": (fixtures.make_handout_pdf, ["slide"] * 2),
    "poster": (fixtures.make_poster_pdf, ["poster"]),
    # scans
    "searchable_scan": (fixtures.make_searchable_scan_pdf, ["searchable-scan"] * 2),
    "scan_100dpi": (lambda p: fixtures.make_scan_at_dpi(p, 100), ["scan"]),
    "scan_200dpi": (lambda p: fixtures.make_scan_at_dpi(p, 200), ["scan"]),
    "scan_turned": (lambda p: fixtures.make_scan_at_dpi(p, 300, angle=3.0, turn=90), ["scan"]),
    "scan_german": (lambda p: fixtures.make_scan_at_dpi(p, 300, text=fixtures.GERMAN_SCAN_TEXT), ["scan"]),
    "broken_map": (fixtures.make_broken_font_map_pdf, ["garbled"]),
    # tables and flowcharts
    "borderless": (fixtures.make_borderless_table_pdf, ["text"]),
    "confusion_matrix": (fixtures.make_confusion_matrix_pdf, ["text"]),
    "side_by_side": (fixtures.make_side_by_side_table_pdf, ["table", "table"]),
    "flowchart": (fixtures.make_flowchart_pdf, ["mixed-diagram"]),
    # safety and exclusions
    "hidden": (fixtures.make_hidden_text_pdf, ["text"]),
    "form": (fixtures.make_form_pdf, ["text"]),
    "xfa": (fixtures.make_xfa_pdf, ["xfa-form"]),
    "handwriting": (fixtures.make_handwriting_pdf, ["handwriting"]),
    "versions": (fixtures.make_versions_pdf, ["table"]),
    # structure and reading direction
    "clauses": (fixtures.make_clause_pdf, ["text"]),
    "structured": (fixtures.make_structured_pdf, ["text"] * 4),
    "vertical": (fixtures.make_vertical_pdf, ["text"]),
    # tagged PDFs
    "empty_tags": (fixtures.make_empty_actualtext_pdf, ["text"]),
}
if Path(fixtures.HEBREW_FONT).is_file():  # the right-to-left fixture needs a system font (macOS)
    CASES["rtl"] = (fixtures.make_rtl_pdf, ["text"])

# annotation types in make_annotation_set_pdf, as the notes name them
ANNOTATION_LABELS = [
    "Highlight", "Underline", "Strike-out", "Squiggly", "Note", "Text box", "Ink", "Square",
    "Circle", "Line", "Polygon", "Stamp", "Insertion mark", "Attachment",
]
OUTLINED_WORDS = fixtures.OUTLINED_TEXT + " " + " ".join(
    f"Line {k + 1} of the outlined sample paragraph with words." for k in range(8)
)
GERMAN_WORDS = ["Änderungen", "Gebäude", "nötig", "Prüfung", "Maßnahmen", "Büro", "möchte", "Übergabe", "März", "früher"]
CLAUSE_HEADINGS = ["### 1 Scope", "### 2 Normative references", "### 3 Terms and definitions", "#### 3.1 Fire wall",
                   "#### 3.2 Building element", "### 4 Requirements", "#### 4.1 General"]
FLOW_EDGES = {("Start", "Check plans", ""), ("Check plans", "Complete?", ""), ("Complete?", "Issue permit", "yes"),
              ("Complete?", "Request documents", "no"), ("Request documents", "Check plans", "")}
_NODE_RE = re.compile(r'^\s*(n\d+)\W+"([^"]*)"', re.M)
_EDGE_RE = re.compile(r"^\s*(n\d+)\s+-->(?:\|([^|]*)\|)?\s+(n\d+)\s*$", re.M)


def _mermaid(body: str) -> str:
    found = re.findall(r"```mermaid\n(.*?)```", body, flags=re.S)
    return found[0] if found else ""


def _flow_edges(code: str) -> set:
    names = dict(_NODE_RE.findall(code))
    return {(names.get(a, a), names.get(b, b), label) for a, label, b in _EDGE_RE.findall(code)}


def _outside_callouts(body: str) -> str:
    return "\n".join(line for line in body.splitlines() if not line.startswith(">"))


def _in_order(body: str, words: List[str]) -> bool:
    places = [body.find(w) for w in words]
    return all(p >= 0 for p in places) and places == sorted(places)


def _installed(lang: str) -> bool:
    return tesseract_available() and lang in get_ocr_lang(lang).split("+")


@dataclass
class Check:
    category: str
    measure: str
    found: float
    expected: float
    threshold: float = 1.0  # share of `expected` that must be found
    skipped: str = ""

    @property
    def score(self) -> float:
        return self.found / self.expected if self.expected else 1.0

    @property
    def passed(self) -> bool:
        return bool(self.skipped) or self.score >= self.threshold


def _words(text: str) -> Counter:
    return Counter(w.lower() for w in re.findall(r"[A-Za-z0-9]+(?:[.,][0-9]+)?", text))


def _recall(expected_text: str, output: str) -> tuple:
    want, got = _words(expected_text), _words(output)
    return sum((want & got).values()), sum(want.values())


class Output:
    """The note, its front matter, tables and assets of one converted fixture."""

    def __init__(self, out_dir: Path, name: str):
        notes = [p for p in out_dir.rglob(f"{name}.md")]
        self.note = notes[0] if notes else None
        self.text = self.note.read_text(encoding="utf-8") if self.note else ""
        self.meta, self.body = parse_frontmatter(self.text)
        folder = self.note.parent if self.note else out_dir / "_missing"
        self.csvs = sorted((folder / "tables").glob("*.csv"))
        self.assets = sorted((folder / "assets").glob("*")) if (folder / "assets").is_dir() else []
        annots = folder / f"{name}_annotations.md"
        self.annotations = annots.read_text(encoding="utf-8") if annots.is_file() else ""

    def csv_rows(self) -> List[List[str]]:
        rows: List[List[str]] = []
        for path in self.csvs:
            with open(path, encoding="utf-8-sig", newline="") as fh:
                rows += list(csv.reader(fh))
        return rows

    def list_field(self, key: str) -> list:
        value = self.meta.get(key) or []
        return value if isinstance(value, list) else [value]


def run_benchmark(work_dir: Path, engine: str = "default") -> List[Check]:
    """Build the fixtures in `work_dir`, convert them and return the checks."""
    src, out_dir = work_dir / "pdfs", work_dir / "out"
    for name, (builder, _types) in CASES.items():
        builder(src / f"{name}.pdf")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        stats = convert_many([str(src)], str(out_dir), engine=engine, force=True)
    out = {name: Output(out_dir, name) for name in CASES}
    ocr = tesseract_available()
    no_ocr = "" if ocr else "Tesseract not installed"
    checks: List[Check] = [Check("Run", "PDFs converted", stats.get("converted", 0), len(CASES))]

    # -- page types -------------------------------------------------------------------
    right = total = 0
    for name, (_builder, types) in CASES.items():
        got = out[name].list_field("page_types")
        total += len(types)
        right += sum(1 for a, b in zip(got, types) if a == b)
    checks.append(Check("Page types", "pages with the expected type", right, total))

    # -- text -------------------------------------------------------------------------
    checks.append(Check("Text", "words of the paragraph", *_recall(fixtures.PARAGRAPH, out["text_table"].body)))
    et = out["empty_tags"]
    found = sum(1 for line in fixtures.ACTUALTEXT_LINES if line in et.body)
    noted = et.list_field("actualtext_ignored_pages") == [1]
    checks.append(Check("Text", "empty ActualText tags: lines read, pages noted", found + noted, len(fixtures.ACTUALTEXT_LINES) + 1))

    # -- tables -----------------------------------------------------------------------
    cells = {c for row in out["text_table"].csv_rows() for c in row}
    want = {c for row in fixtures.TABLE_ROWS for c in row}
    checks.append(Check("Tables", "cells of the simple table in its CSV", len(want & cells), len(want)))
    ct = out["complex_table"]
    rows = ct.csv_rows()
    cells = {c for row in rows for c in row}
    want = {c for row in fixtures.SPLIT_ROWS_P1 + fixtures.SPLIT_ROWS_P2 for c in row} | {"Total", "1-2", "880.0"}
    checks.append(Check("Tables", "cells of the 2-page table in its CSV", len(want & cells), len(want)))
    checks.append(Check("Tables", "2-page table joined into one CSV", 1 if len(ct.csvs) == 1 else 0, 1))
    checks.append(Check("Tables", "repeated header row dropped", 1 if sum(1 for r in rows if r and r[0] == "Room") == 1 else 0, 1))
    checks.append(Check("Tables", "merged header cell filled", 1 if rows and rows[0][2:4] == ["Area", "Area"] else 0, 1))
    checks.append(Check("Tables", "caption used as table heading", 1 if f"### {fixtures.TABLE_CAPTION}" in ct.body else 0, 1))
    checks.append(Check("Tables", "value outside the cells kept", 1 if fixtures.OUTSIDE_CELL_TEXT in ct.body else 0, 1))

    # -- annotations ------------------------------------------------------------------
    an = out["annotation_set"]
    found = sum(1 for label in ANNOTATION_LABELS if f"**{label}**" in an.annotations)
    checks.append(Check("Annotations", "annotation types in the annotation note", found, len(ANNOTATION_LABELS)))
    checks.append(Check("Annotations", "reply kept with its thread", 1 if fixtures.REPLY_TEXT in an.annotations else 0, 1))
    details = all(s in an.annotations for s in ("Example Reviewer", "#FFFF00", "2026-"))
    checks.append(Check("Annotations", "author, colour and date kept", 1 if details else 0, 1))
    inline = len(re.findall(r"\[\^p1-\d+\](?!:)", an.body))
    checks.append(Check("Annotations", "text markings placed in the text", inline, 4))
    # marks cover whole PDF words, so a full stop that is part of the word is inside the mark
    markers = all(m in an.body for m in ("==original windows", "~~was removed in the last review", "<u>roof insulation</u>"))
    checks.append(Check("Annotations", "highlight, strike-out, underline styles", 1 if markers else 0, 1))
    checks.append(Check("Annotations", "attachment listed (not saved)", 1 if "notes.txt" in an.annotations else 0, 1))

    # -- raster images ----------------------------------------------------------------
    cf = out["captioned_figure"]
    checks.append(Check("Raster images", "figure caption kept", 1 if fixtures.FIGURE_CAPTION in cf.body else 0, 1))
    images = [p for p in cf.assets if p.suffix.lower() in (".png", ".jpg", ".jpeg")]
    checks.append(Check("Raster images", "images saved", len(images), 2))
    alpha = any(pymupdf.Pixmap(str(p)).alpha for p in images if p.suffix.lower() == ".png")
    checks.append(Check("Raster images", "transparency (soft mask) kept", 1 if alpha else 0, 1))
    sign_found, sign_total = _recall(fixtures.FIGURE_SIGN, cf.body)
    checks.append(Check("Raster images", "text inside the image (OCR)", sign_found, sign_total, skipped=no_ocr))
    checks.append(Check("Raster images", "same image on 2 pages saved once", 1 if len(out["figure"].assets) == 1 else 0, 1))

    # -- simple vector diagram --------------------------------------------------------
    dg = out["diagram"]
    pngs = [p for p in dg.assets if "diagram" in p.name and p.suffix == ".png"]
    checks.append(Check("Vector diagram", "flowchart saved as an image", 1 if len(pngs) == 1 else 0, 1))
    checks.append(Check("Vector diagram", "words of the flowchart labels", *_recall(" ".join(fixtures.FLOW_LABELS), dg.body)))

    # -- OCR pages --------------------------------------------------------------------
    found, total = _recall(OUTLINED_WORDS, out["outlined"].body)
    checks.append(Check("OCR", "outlined text: words read", found, total, threshold=0.9, skipped=no_ocr))
    found, total = _recall(fixtures.SCAN_WORDS + " Total amount 1234", out["scan"].body)
    checks.append(Check("OCR", "scan: words read", found, total, threshold=0.9, skipped=no_ocr))

    # -- complex vector drawing (out of scope) ---------------------------------------
    dr = out["drawing"]
    notice = "Complex vector drawing: not converted (out of scope)" in dr.body
    checks.append(Check("Vector drawing", "out-of-scope notice and page listed", 1 if notice and dr.list_field("not_converted_pages") == [1] else 0, 1))
    checks.append(Check("Vector drawing", "preview image saved", 1 if any(p.suffix == ".png" for p in dr.assets) else 0, 1))

    # -- slides and posters -----------------------------------------------------------
    sl = out["slides"].body
    titled = sum(1 for i, t in enumerate(fixtures.SLIDE_TITLES, 1) if f"### Slide {i}: {t}" in sl)
    checks.append(Check("Slides", "slides titled 'Slide N: <title>'", titled, len(fixtures.SLIDE_TITLES)))
    checks.append(Check("Slides", "repeated footer removed", 1 if fixtures.SLIDE_FOOTER not in sl else 0, 1))
    checks.append(Check("Slides", "notes pages: speaker notes under 'Notes'", out["notes_pages"].body.count("#### Notes"), 3))
    ho = out["handout"].body
    checks.append(Check("Slides", "3-up handout split into slides", sum(1 for k in range(1, 7) if f"### Slide {k}: Topic {k}" in ho), 6))
    po = out["poster"].body
    poster_text = fixtures.POSTER_TITLE + " " + " ".join(f"{h} {t}" for h, t in fixtures.POSTER_SECTIONS)
    checks.append(Check("Poster", "words of the title and columns", *_recall(poster_text, po)))
    order = [fixtures.POSTER_TITLE] + [h for h, _t in fixtures.POSTER_SECTIONS]
    checks.append(Check("Poster", "columns read in order", 1 if _in_order(po, order) else 0, 1))

    # -- scans --------------------------------------------------------------------------
    s100, s200, ss = out["scan_100dpi"], out["scan_200dpi"], out["searchable_scan"]
    ok = s100.list_field("not_converted_pages") == [1] and "Resolution too low: not converted" in s100.body
    checks.append(Check("Scans", "below 150 dpi: not converted, reason written", 1 if ok else 0, 1))
    ok = s200.list_field("low_resolution_pages") == [1] and "[!WARNING] Low resolution" in s200.body
    checks.append(Check("Scans", "150-299 dpi: low-resolution warning", 1 if ok else 0, 1))
    ok = fixtures.SEARCHABLE_OLD_LAYER not in ss.body and "Searchable scan: older OCR layer not used" in ss.body
    checks.append(Check("Scans", "searchable scan: old OCR layer not used", 1 if ok else 0, 1))
    found, total = _recall(fixtures.SCAN_WORDS + " Total amount 1234", ss.body)
    checks.append(Check("Scans", "searchable scan: words read again", found, total, threshold=0.9, skipped=no_ocr))
    found, total = _recall(fixtures.SCAN_TEXT, out["scan_turned"].body)
    no_osd = "" if _installed("osd") else "Tesseract's osd data not installed"
    checks.append(Check("Scans", "sideways, skewed scan: words read", found, total, threshold=0.9, skipped=no_osd))
    found = sum(1 for w in GERMAN_WORDS if w in out["scan_german"].body)
    no_deu = "" if _installed("deu") else "Tesseract's German data not installed"
    checks.append(Check("Scans", "German scan (auto language): umlaut words", found, len(GERMAN_WORDS), threshold=0.9, skipped=no_deu))
    bm = out["broken_map"].body
    found, total = _recall(fixtures.BROKEN_MAP_HEADING + " " + " ".join(fixtures.BROKEN_MAP_LINES), bm)
    checks.append(Check("Scans", "broken font map: words decoded", found, total, threshold=0.95, skipped=no_ocr))

    # -- tables without lines, side by side; flowchart ------------------------------------
    cells = {c for row in out["borderless"].csv_rows() for c in row}
    want = {c for row in fixtures.BORDERLESS_ROWS for c in row}
    checks.append(Check("Tables", "table without lines: cells in its CSV", len(want & cells), len(want)))
    want_rows = [["Predicted (GAT)"] * 4, ["True Label"] + fixtures.CONFUSION_LABELS]
    want_rows += [[label] + values for label, values in zip(fixtures.CONFUSION_LABELS, fixtures.CONFUSION_VALUES)]
    got_rows = out["confusion_matrix"].csv_rows()
    right = sum(1 for a, b in zip(got_rows, want_rows) if a == b) if len(got_rows) == len(want_rows) else 0
    checks.append(Check("Tables", "shaded cells, turned headers: rows as printed", right, len(want_rows)))
    sb = out["side_by_side"]
    header = sb.csv_rows()[0] if sb.csv_rows() else []
    want = {c for row in (fixtures.SIDE_LEFT[0], fixtures.SIDE_RIGHT[0]) for c in row}
    ok = len(sb.csvs) == 1 and want <= set(header)
    checks.append(Check("Tables", "table printed side by side joined", 1 if ok else 0, 1))
    code = _mermaid(out["flowchart"].body)
    nodes = sum(1 for n in fixtures.FLOW_NODES if f'"{n}"' in code)
    checks.append(Check("Flowchart", "Mermaid nodes with their text", nodes, len(fixtures.FLOW_NODES)))
    checks.append(Check("Flowchart", "Mermaid edges, direction and labels", len(FLOW_EDGES & _flow_edges(code)), len(FLOW_EDGES)))
    checks.append(Check("Flowchart", "decision drawn as a diamond", 1 if '{"Complete?"}' in code else 0, 1))

    # -- safety and exclusions ------------------------------------------------------------
    hd = out["hidden"].body
    hidden = [fixtures.HIDDEN_WHITE, fixtures.HIDDEN_INVISIBLE, fixtures.HIDDEN_TINY, fixtures.HIDDEN_COVERED,
              fixtures.HIDDEN_REDACTED]
    apart = sum(1 for t in hidden if t in hd and t not in _outside_callouts(hd))
    checks.append(Check("Safety", "hidden text listed apart, not in the text", apart, len(hidden)))
    fm = out["form"]
    ok = "### Form fields" in fm.body and fixtures.FORM_NAME in fm.body.split("### Form fields", 1)[-1]
    checks.append(Check("Safety", "form fields listed with their values", 1 if ok else 0, 1))
    checks.append(Check("Safety", "signature field listed, not converted", 1 if "signature field (not converted)" in fm.body else 0, 1))
    xf = out["xfa"]
    ok = "Dynamic XFA form: not converted" in xf.body and all(v in xf.body for v in ("Jane Example", "Koeln", "1234.50"))
    checks.append(Check("Safety", "dynamic XFA form: notice and form data", 1 if ok else 0, 1))
    hw = out["handwriting"]
    ok = "Handwriting: not converted (excluded)" in hw.body and hw.list_field("not_converted_pages") == [1]
    checks.append(Check("Safety", "handwriting: excluded, with a notice", 1 if ok else 0, 1))
    vs = out["versions"]
    ok = vs.meta.get("pdf_versions") == 2 and "only the last version was converted" in vs.body
    checks.append(Check("Safety", "saved versions noted, last one converted", 1 if ok else 0, 1))

    # -- structure and reading direction --------------------------------------------------
    cl = out["clauses"].body
    checks.append(Check("Structure", "numbered clauses as headings", sum(1 for h in CLAUSE_HEADINGS if f"\n{h}\n" in cl), len(CLAUSE_HEADINGS)))
    st = out["structured"].body
    checks.append(Check("Structure", "running header removed", 1 if fixtures.RUNNING_HEADER not in st else 0, 1))
    checks.append(Check("Structure", "footnote linked to its marker", 1 if f"[^fn-p2-1]: {fixtures.FOOTNOTE_TEXT}" in st else 0, 1))
    ok = _in_order(out["vertical"].body, ["세로쓰기 문장입니다", "두번째 줄입니다"])
    checks.append(Check("Structure", "vertical text put into lines", 1 if ok else 0, 1))
    if "rtl" in out:
        checks.append(Check("Structure", "right-to-left line in reading order", 1 if fixtures.HEBREW_LINE in out["rtl"].body else 0, 1))
    else:
        checks.append(Check("Structure", "right-to-left line in reading order", 0, 1, skipped="Hebrew system font not found"))

    # -- linkage ---------------------------------------------------------------------------
    ok = "^p1-t1" in out["text_table"].body and "^p1-f1" in out["diagram"].body
    checks.append(Check("Linkage", "block IDs on tables and figures", 1 if ok else 0, 1))
    catalog = out_dir / "_library" / "catalog.jsonl"
    listed = len(catalog.read_text(encoding="utf-8").splitlines()) if catalog.is_file() else 0
    checks.append(Check("Linkage", "documents in the folder catalog", listed, len(CASES)))

    # -- self-checks ------------------------------------------------------------------
    false_alarms = sum(len(o.list_field("coverage_warnings")) + len(o.list_field("table_warnings")) for o in out.values())
    checks.append(Check("Self-check", "pages without a false warning", total_pages(out) - false_alarms, total_pages(out)))
    report = scan_outputs(out_dir)
    clean = not report["failed_extractions"] and not report["missing_assets"] and not report["record_problems"]
    checks.append(Check("Self-check", "audit: no failed page, missing file or bad record", 1 if clean else 0, 1))
    return checks


def total_pages(out: Dict[str, Output]) -> int:
    return sum(len(o.list_field("page_types")) for o in out.values())


def print_checks(checks: List[Check]) -> None:
    width = max(len(c.measure) for c in checks)
    print(f"{'Category':<15} {'Measure':<{width}}  Result")
    for c in checks:
        if c.skipped:
            result = f"skipped ({c.skipped})"
        else:
            mark = "ok" if c.passed else "FAIL"
            result = f"{c.found:g}/{c.expected:g} ({c.score:.0%}) {mark}"
        print(f"{c.category:<15} {c.measure:<{width}}  {result}")
    failed = [c for c in checks if not c.passed]
    print(f"\n{len(checks) - len(failed)} of {len(checks)} checks passed" + (f", {len(failed)} failed" if failed else ""))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--engine", default="default", choices=("default", "alt"))
    parser.add_argument("--json", help="Also write the results to this JSON file.")
    parser.add_argument("--keep", help="Keep the test PDFs and the output in this folder.")
    args = parser.parse_args(argv)
    if args.keep:
        work = Path(args.keep).expanduser().resolve()
        work.mkdir(parents=True, exist_ok=True)
        checks = run_benchmark(work, args.engine)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            checks = run_benchmark(Path(tmp), args.engine)
    print_checks(checks)
    if args.json:
        data = [dict(asdict(c), score=round(c.score, 4), passed=c.passed) for c in checks]
        Path(args.json).write_text(json.dumps(data, indent=2), encoding="utf-8")
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
