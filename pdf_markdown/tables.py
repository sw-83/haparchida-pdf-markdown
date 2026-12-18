# SPDX-License-Identifier: AGPL-3.0-only
"""
Tables
------
Finds ruled tables on a page with a text layer (pdfplumber with the default
engine, PyMuPDF with `--engine alt`), and tables drawn without lines where the
words line up in columns, and keeps everything the table area holds:

  - spanned (merged) cells are filled with the text of the cell that covers them;
  - grid columns and rows narrower than 8 pt with no word centred in them are dropped:
    they come from cell shading inset from the grid or from double borders, and
    would repeat a value or add empty columns;
  - text turned by 90 degrees in a cell (a column header written bottom to top)
    is read in its reading order;
  - words inside the table area that sit in no cell are kept below the table,
    so nothing in the table area is dropped without notice;
  - a caption such as "Table 3: Room areas" next to the table becomes its heading;
  - a table that runs over a page break is joined with its continuation, and a
    wide table printed side by side on two pages (same rows at the same
    height, row labels repeated) is joined into one;
  - every table is also written as a CSV file (UTF-8 with BOM, opens in Excel);
  - a completeness check compares the values and words in the table area of the
    PDF with the cells and the kept words, and warns when something is missing
    or when two neighbouring columns repeat in every row (a cell split by lines).

Tables without lines ("aligned-text") are taken only where at least 3 lines
line up in at least 3 columns with short cells (or 2 x 2 right under or over a
"Table N" caption). A column of long text at the edge of such a run is prose
beside the table (a page column) and is left out; prose set in columns is
never a table.
"""

from __future__ import annotations

import csv
import inspect
import itertools
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import AbstractSet, Any, Dict, List, Optional, Sequence, Set, Tuple

import pymupdf

from .core import actualtext_ignored, cited_line, clean_extracted_text, page_text
from .coverage import missing_tokens
from .hidden import char_key

Box = Tuple[float, float, float, float]

CAPTION_RE = re.compile(r"^\s*(?:table|tab\.|tabelle|tableau|tabla|tabella)\s*[A-Z]?[\dIVX]+", re.IGNORECASE)
TABLE_WARNING_MARKER = "> [!WARNING] Table may be incomplete"

# A table continues on the next page when it ends low on one page and the next starts high
CONTINUE_BOTTOM = 0.75
CONTINUE_TOP = 0.25
CAPTION_GAP_ABOVE = 40.0
CAPTION_GAP_BELOW = 30.0

SLIVER = 8.0  # pt: a grid column or row this narrow with no word centred in it is an artefact

# Tables without lines
ALIGN_MIN_ROWS = 3  # rows with at least ALIGN_MIN_COLS filled cells
ALIGN_MIN_COLS = 3
ALIGN_GAP = 0.6  # x word height: the least gap between two table columns
ALIGN_MIN_GAP = 5.0  # pt
ALIGN_LINE_GAP = 2.5  # x line height: the most space between two table rows
ALIGN_CELL_WORDS = 3  # median words of a cell
ALIGN_PROSE_WORDS = 6  # median words of a cell in a column of prose
ALIGN_SECTION_WORDS = 8  # most words of a section line inside a table ("Ground floor")
_LEADER_RE = re.compile(r"^[.·…_\-–]{3,}$")
_INT_RE = re.compile(r"^\d{1,4}$")

# Tables printed side by side
SIDE_ROW_TOLERANCE = 2.0  # pt between the row tops of the two halves
SIDE_LABEL_SHARE = 0.8  # share of the row labels the second half repeats


@dataclass
class TableResult:
    page: int  # 0-based page index
    index: int  # 1-based index on the page
    bbox: Box
    rows: List[List[str]]
    caption: str = ""
    caption_bbox: Optional[Box] = None
    leftovers: List[str] = field(default_factory=list)
    area_text: str = ""  # all words of the table area in reading order (for the check)
    joined_pages: List[int] = field(default_factory=list)  # 1-based pages whose rows were joined in
    joined_into: Optional["TableResult"] = None  # set on a continuation part
    csv_name: str = ""
    missing: List[str] = field(default_factory=list)
    cited_on: List[int] = field(default_factory=list)  # 1-based pages whose text names this table
    row_tops: List[float] = field(default_factory=list)  # top of each row (pt), parallel to rows
    detected: str = "ruled"  # "ruled" or "aligned-text" (no lines)
    side_pages: List[int] = field(default_factory=list)  # 1-based pages whose columns were joined in
    joined_as: str = ""  # on a continuation part: "rows" or "columns"
    repeats: List[Tuple[int, int]] = field(default_factory=list)  # 1-based neighbouring columns equal in every row

    @property
    def warning(self) -> bool:
        """The completeness check found missing text or repeated columns."""
        return bool(self.missing or self.repeats)

    @property
    def item_id(self) -> str:
        """Stable ID and Obsidian block ID, e.g. p3-t1."""
        return f"p{self.page + 1}-t{self.index}"

    @property
    def label(self) -> str:
        return f"{self.page + 1}.{self.index}"

    @property
    def placeholder(self) -> str:
        return f"[[TABLE p{self.page + 1}-{self.index}]]"

    @property
    def n_cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)


# -- Finding tables ----------------------------------------------------------------
def _center_in(box: Sequence[float], area: Sequence[float], pad: float = 0.0) -> bool:
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return (area[0] - pad) <= cx <= (area[2] + pad) and (area[1] - pad) <= cy <= (area[3] + pad)


def fill_spanned_cells(grid: List[List[Optional[str]]], row_cells: List[List[Optional[Box]]]) -> List[List[str]]:
    """Fill `None` grid positions (parts of a merged cell) with the covering cell's text.

    `row_cells[r][c]` is the cell box at row r, column c, or None where a merged
    cell from the left or from above covers the position.
    """
    owners: List[Tuple[Box, str]] = []
    for r, row in enumerate(row_cells):
        for c, box in enumerate(row):
            if box is not None and r < len(grid) and c < len(grid[r]):
                owners.append((tuple(box), grid[r][c] or ""))

    def narrowest(boxes: List[Box], axis: int) -> Optional[Tuple[float, float]]:
        if not boxes:
            return None
        lo, hi = (0, 2) if axis == 0 else (1, 3)
        b = min(boxes, key=lambda bx: bx[hi] - bx[lo])
        return b[lo], b[hi]

    filled: List[List[str]] = []
    for r, row in enumerate(grid):
        out_row: List[str] = []
        for c, value in enumerate(row):
            if value is not None or r >= len(row_cells):
                out_row.append(value or "")
                continue
            col = narrowest([rc[c] for rc in row_cells if c < len(rc) and rc[c] is not None], 0)
            line = narrowest([b for b in row_cells[r] if b is not None], 1)
            text = ""
            if col and line:
                cx, cy = (col[0] + col[1]) / 2.0, (line[0] + line[1]) / 2.0
                for box, owner_text in owners:
                    if box[0] - 0.5 <= cx <= box[2] + 0.5 and box[1] - 0.5 <= cy <= box[3] + 0.5:
                        text = owner_text
                        break
            out_row.append(text)
        filled.append(out_row)
    return filled


def _shown_chars(span: Dict[str, Any], hidden: AbstractSet[Any]) -> List[Dict[str, Any]]:
    return [ch for ch in span.get("chars", []) if char_key(ch["origin"][0], ch["origin"][1], ch["c"]) not in hidden]


def visible_words(page: pymupdf.Page, hidden: AbstractSet[Any]) -> List[Tuple[Any, ...]]:
    """The page's words without hidden characters, in the form of PyMuPDF's "words"."""
    words: List[Tuple[Any, ...]] = []
    for b, block in enumerate(page_text(page, "rawdict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", [])):
        for ln, line in enumerate(block.get("lines", [])):
            count, run = 0, []
            for ch in [ch for span in line.get("spans", []) for ch in _shown_chars(span, hidden)] + [{"c": " "}]:
                if not ch["c"].isspace():
                    run.append(ch)
                elif run:
                    boxes = [c["bbox"] for c in run]
                    words.append((min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes),
                                  "".join(c["c"] for c in run), b, ln, count))
                    count, run = count + 1, []
    return words


def _without_hidden(page: pymupdf.Page, plumber_page: Any, hidden: AbstractSet[Any]) -> Any:
    """The pdfplumber page without the hidden characters. Both libraries read the same origin of a character,
    but round it differently, so a small distance is allowed."""
    spots: Dict[str, List[Tuple[float, float]]] = {}
    for x, y, c in hidden:
        spots.setdefault(c, []).append((x, y))
    height = page.rect.height

    def shown(obj: Dict[str, Any]) -> bool:
        if obj.get("object_type") != "char":
            return True
        x, y = obj["matrix"][4], height - obj["matrix"][5]
        return not any(abs(x - a) < 0.1 and abs(y - b) < 0.1 for c in obj["text"] for a, b in spots.get(c, ()))

    return plumber_page.filter(shown)


def _turned_lines(page: pymupdf.Page, hidden: AbstractSet[Any] = frozenset()) -> List[Tuple[Box, str, bool]]:
    """Text lines of the page as (box, text, turned); empty when no line is turned by 90 degrees."""
    lines: List[Tuple[Box, str, bool]] = []
    for block in page_text(page, "rawdict" if hidden else "dict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", []):
        for line in block.get("lines", []):
            if hidden:
                text = "".join(ch["c"] for span in line.get("spans", []) for ch in _shown_chars(span, hidden))
            else:
                text = "".join(span.get("text", "") for span in line.get("spans", []))
            if text.strip():
                dx, dy = line.get("dir", (1.0, 0.0))
                lines.append((tuple(line["bbox"]), text, abs(dx) < 0.5 and abs(dy) > 0.5))
    return lines if any(turned for _b, _t, turned in lines) else []


def cells_from_words(grid: List[List[Optional[str]]], row_cells: List[List[Optional[Box]]],
                      words: Sequence[Sequence[Any]]) -> List[List[Optional[str]]]:
    """Cell text from the page's words, for the PyMuPDF engine: PyMuPDF's table reader reads the
    text on its own, so empty /ActualText tags (see `core.page_text`) leave its cells empty, and
    PyMuPDF 1.27 puts a low glyph such as "_" on a line of its own. Merged positions stay None."""
    out = [list(row) for row in grid]
    for r, row in enumerate(row_cells):
        for c, box in enumerate(row):
            if box is None or r >= len(out) or c >= len(out[r]) or out[r][c] is None:
                continue
            inside = sorted((w for w in words if _center_in(w[:4], box)), key=lambda w: (w[5], w[6], w[7]))
            out[r][c] = " ".join(str(w[4]) for w in inside)
    return out


def read_turned_cells(grid: List[List[Optional[str]]], row_cells: List[List[Optional[Box]]],
                      lines: Sequence[Tuple[Box, str, bool]]) -> List[List[Optional[str]]]:
    """A cell with text turned by 90 degrees takes PyMuPDF's lines for its text: pdfplumber reads
    turned characters top to bottom, so a label written bottom to top comes out backwards."""
    if not lines:
        return grid
    out = [list(row) for row in grid]
    for r, row in enumerate(row_cells):
        for c, box in enumerate(row):
            if box is None or r >= len(out) or c >= len(out[r]) or out[r][c] is None:
                continue
            inside = [(text, turned) for bb, text, turned in lines if _center_in(bb, box)]
            if any(turned for _t, turned in inside):
                out[r][c] = " ".join(text.strip() for text, _turned in inside)
    return out


def drop_slivers(filled: List[List[str]], grid: List[List[Optional[str]]], row_cells: List[List[Optional[Box]]],
                 words: Sequence[Sequence[Any]]) -> Tuple[List[int], List[int]]:
    """The rows and columns to keep: a grid column (row) narrower than SLIVER pt with no word
    centred in it is dropped (a word of a merged cell may cross it), unless a cell's own text
    would then be lost from its row (column)."""
    n_rows = len(filled)
    n_cols = max((len(r) for r in filled), default=0)

    def extent(axis: int, k: int) -> Optional[Tuple[float, float]]:
        if axis == 0:
            boxes = [rc[k] for rc in row_cells if k < len(rc) and rc[k] is not None]
        else:
            boxes = [b for b in (row_cells[k] if k < len(row_cells) else []) if b is not None]
        lo, hi = (0, 2) if axis == 0 else (1, 3)
        if not boxes:
            return None
        b = min(boxes, key=lambda bx: bx[hi] - bx[lo])
        return b[lo], b[hi]

    def sliver(axis: int, k: int) -> bool:
        span = extent(axis, k)
        if span is None or span[1] - span[0] >= SLIVER:
            return False
        a, b = (0, 2) if axis == 0 else (1, 3)
        return not any(span[0] <= (w[a] + w[b]) / 2.0 <= span[1] for w in words)

    def owner(r: int, c: int) -> str:
        value = grid[r][c] if r < len(grid) and c < len(grid[r]) else None
        return (value or "").strip()

    def cell(r: int, c: int) -> str:
        return filled[r][c].strip() if c < len(filled[r]) else ""

    cols = [c for c in range(n_cols) if not sliver(0, c)]
    for c in range(n_cols):  # a sliver whose own text appears nowhere else in its row stays
        if c not in cols and any(owner(r, c) and all(cell(r, k) != owner(r, c) for k in cols) for r in range(n_rows)):
            cols.append(c)
    rows = [r for r in range(n_rows) if not sliver(1, r)]
    for r in range(n_rows):
        if r not in rows and any(owner(r, c) and all(cell(k, c) != owner(r, c) for k in rows) for c in cols):
            rows.append(r)
    if len(cols) < 2 or not rows:
        return list(range(n_rows)), list(range(n_cols))
    return sorted(rows), sorted(cols)


def repeated_columns(rows: List[List[str]]) -> List[Tuple[int, int]]:
    """1-based pairs of neighbouring columns that are equal in every row (with at least two
    filled rows): a sign that extra lines split each cell, not a real table layout."""
    width = max((len(r) for r in rows), default=0)
    found = []
    for c in range(width - 1):
        pairs = [(r[c] if c < len(r) else "", r[c + 1] if c + 1 < len(r) else "") for r in rows]
        if all(a == b for a, b in pairs) and sum(1 for a, _b in pairs if a) >= 2:
            found.append((c + 1, c + 2))
    return found


def _clean_cell(value: str) -> str:
    return " ".join(clean_extracted_text(value or "").split())


def find_pymupdf_tables(page: pymupdf.Page) -> Any:
    """PyMuPDF's `find_tables`. On a page whose empty /ActualText tags hide the text (see
    `core.page_text`) the table module would read the page as blank and drop every table,
    so for the time of the call:
      - its own text flags (`pymupdf.table.FLAGS`) switch the tags off;
      - its "table without text" check gets a text page read the same way (PyMuPDF 1.27
        reads a fresh default text page there, because its module text page is never set);
      - the layout step is skipped where `find_tables` has one (PyMuPDF 2.x with
        pymupdf_layout): it reads the page blind and would stop with "no tables".

    The layout step is skipped on every page, not only there: PyMuPDF 2.x installs
    pymupdf_layout itself, and its layout model can crash the whole process (a segmentation
    fault, which no `except` catches) on some pages, for example a one-page Acrobat Web
    Capture data sheet. Without it `find_tables` uses the same geometric table finder as
    PyMuPDF 1.27, so the result no longer depends on the PyMuPDF version."""
    ignore = getattr(pymupdf, "TEXT_IGNORE_ACTUALTEXT", 0)
    try:
        import pymupdf.table as table_module
    except Exception:
        table_module = None
    kwargs: Dict[str, Any] = {}
    try:
        if table_module is not None and "use_layout" in inspect.signature(table_module.find_tables).parameters:
            kwargs["use_layout"] = False
    except (TypeError, ValueError, AttributeError):
        pass
    if not ignore or table_module is None or not hasattr(table_module, "FLAGS") or not actualtext_ignored(page):
        return page.find_tables(**kwargs)
    saved_flags = table_module.FLAGS
    has_textpage = hasattr(table_module, "TEXTPAGE")
    saved_textpage = getattr(table_module, "TEXTPAGE", None)
    table_module.FLAGS = saved_flags | ignore
    try:
        if has_textpage and page.rotation == 0:  # a turned page is re-read upright inside, so keep the default
            table_module.TEXTPAGE = page.get_textpage(flags=table_module.FLAGS)
        return page.find_tables(**kwargs)
    finally:
        table_module.FLAGS = saved_flags
        if has_textpage:
            table_module.TEXTPAGE = saved_textpage


def _raw_tables(page: pymupdf.Page, plumber_page: Any) -> List[Tuple[Box, List[List[Optional[str]]], List[List[Optional[Box]]]]]:
    """(bbox, grid, row cell boxes) per table, from pdfplumber or PyMuPDF."""
    found = []
    if plumber_page is not None:
        for tbl in plumber_page.find_tables() or []:
            try:
                grid = tbl.extract() or []
                cells = [list(row.cells) for row in tbl.rows]
            except Exception:
                continue
            found.append((tuple(tbl.bbox), grid, cells))
        return found
    try:
        tabs = find_pymupdf_tables(page)
    except Exception:
        return found
    for tbl in getattr(tabs, "tables", []) or []:
        try:
            grid = tbl.extract() or []
            cells = [list(row.cells) for row in tbl.rows]
        except Exception:
            continue
        found.append((tuple(tbl.bbox), grid, cells))
    return found


def plumber_coordinates_match(page: pymupdf.Page, plumber_page: Any) -> bool:
    """pdfplumber and PyMuPDF share coordinates only on unrotated pages whose box starts at 0,0."""
    if plumber_page is None or page.rotation:
        return False
    x0, top, x1, bottom = plumber_page.bbox
    return abs(x0) < 0.5 and abs(top) < 0.5 and abs((x1 - x0) - page.rect.width) < 1 and abs((bottom - top) - page.rect.height) < 1


def find_caption(blocks: List[Tuple[Box, str]], bbox: Box, pattern: re.Pattern,
                 gap_above: float, gap_below: float, below_first: bool = False) -> Tuple[str, Optional[Box]]:
    """Nearest text block above or below `bbox` that starts like a caption."""
    candidates = []
    for bb, text in blocks:
        if not pattern.match(text):
            continue
        if bb[2] < bbox[0] or bb[0] > bbox[2]:  # no horizontal overlap
            continue
        above = bbox[1] - bb[3]
        below = bb[1] - bbox[3]
        if -2 <= above <= gap_above:
            candidates.append((0 if not below_first else 1, above, bb, text))
        elif -2 <= below <= gap_below:
            candidates.append((1 if not below_first else 0, below, bb, text))
    if not candidates:
        return "", None
    _rank, _dist, bb, text = min(candidates, key=lambda c: (c[0], c[1]))
    return " ".join(text.split()), bb


def extract_tables(
    page: pymupdf.Page,
    page_num: int,
    plumber_page: Any = None,
    blocks: Optional[List[Tuple[Box, str]]] = None,
    hidden: AbstractSet[Any] = frozenset(),
) -> List[TableResult]:
    """All tables of one page, with filled spans, leftover words and captions.

    `hidden` are characters nobody can see (`hidden.hidden_keys`). They are listed apart and never enter a cell.

    `plumber_page` selects pdfplumber (default engine); None uses PyMuPDF.
    `blocks` are the page's text blocks (box, text) used to find captions.
    """
    if plumber_page is not None and not plumber_coordinates_match(page, plumber_page):
        plumber_page = None  # rotated or offset page: use PyMuPDF so the coordinates agree
    if hidden and plumber_page is not None:
        plumber_page = _without_hidden(page, plumber_page, hidden)
    words = visible_words(page, hidden) if hidden else page_text(page, "words")  # x0, y0, x1, y1, word, block, line, word_no
    raw = _raw_tables(page, plumber_page)
    turned = _turned_lines(page, hidden) if raw else []
    results: List[TableResult] = []
    for idx, (bbox, grid, row_cells) in enumerate(raw, 1):
        in_area = [w for w in words if _center_in(w[:4], bbox, pad=1.0)]
        in_area.sort(key=lambda w: (w[5], w[6], w[7]))
        if plumber_page is None:
            grid = cells_from_words(grid, row_cells, in_area)
        grid = read_turned_cells(grid, row_cells, turned)
        filled = fill_spanned_cells(grid, row_cells)
        tops = [min((c[1] for c in rc if c is not None), default=-1.0) for rc in row_cells]
        keep_rows, keep_cols = drop_slivers(filled, grid, row_cells, in_area)
        filled = [[filled[r][c] for c in keep_cols if c < len(filled[r])] for r in keep_rows]
        tops = [tops[r] if r < len(tops) else -1.0 for r in keep_rows]
        kept = [([_clean_cell(v) for v in row], tops[r]) for r, row in enumerate(filled)]
        kept = [(row, top) for row, top in kept if any(row)]
        if not kept:
            continue
        rows = [row for row, _top in kept]
        cell_boxes = [b for row in row_cells for b in row if b is not None]
        leftovers = [w[4] for w in in_area if not any(_center_in(w[:4], cb, pad=0.5) for cb in cell_boxes)]
        table = TableResult(
            page=page_num,
            index=idx,
            bbox=bbox,
            rows=rows,
            leftovers=[clean_extracted_text(w) for w in leftovers],
            area_text=clean_extracted_text(" ".join(w[4] for w in in_area)),
            row_tops=[top for _row, top in kept],
        )
        if blocks:
            table.caption, table.caption_bbox = find_caption(blocks, bbox, CAPTION_RE, CAPTION_GAP_ABOVE, CAPTION_GAP_BELOW)
        results.append(table)
    return results


# -- Tables without lines ------------------------------------------------------------
Word = Tuple[Any, ...]  # x0, y0, x1, y1, text, block, line (as PyMuPDF's "words")


def _text_lines(words: Sequence[Word]) -> List[List[Word]]:
    """Rows of words, left to right: PyMuPDF's text lines (which keep a raised footnote marker
    with its word), joined when each line's middle lies within the other's height, so a taller
    line beside a table (prose in the next page column) never glues two table rows together."""
    by_line: Dict[Tuple[Any, Any], List[Word]] = {}
    for w in words:
        key = (w[5], w[6]) if len(w) > 6 else (id(w), 0)
        by_line.setdefault(key, []).append(w)
    rows: List[Tuple[float, float, List[Word]]] = []
    for part in sorted(by_line.values(), key=lambda ws: (min(w[1] for w in ws), min(w[0] for w in ws))):
        y0, y1 = min(w[1] for w in part), max(w[3] for w in part)
        mid = (y0 + y1) / 2
        for k in range(len(rows) - 1, max(len(rows) - 4, -1), -1):
            r0, r1, ws = rows[k]
            if r0 <= mid <= r1 and y0 <= (r0 + r1) / 2 <= y1:
                ws.extend(part)
                break
        else:
            rows.append((y0, y1, list(part)))
    rows.sort(key=lambda r: r[0])
    return [sorted(ws, key=lambda w: w[0]) for _y0, _y1, ws in rows]


def _height(line: Sequence[Word]) -> float:
    heights = sorted(w[3] - w[1] for w in line)
    return heights[len(heights) // 2]


def _gaps(line: Sequence[Word], least: float) -> List[Tuple[float, float]]:
    """Spaces of at least `least` pt between the words of a line."""
    out = []
    for a, b in zip(line, line[1:]):
        if b[0] - a[2] >= least:
            out.append((a[2], b[0]))
    return out


def _intersect(gaps: List[Tuple[float, float]], line: Sequence[Word], least: float) -> List[Tuple[float, float]]:
    """The parts of `gaps` no word of `line` covers, at least `least` pt wide."""
    out = []
    for lo, hi in gaps:
        pieces = [(lo, hi)]
        for w in line:
            pieces = [p for a, b in pieces for p in ((a, min(b, w[0])), (max(a, w[2]), b)) if p[1] - p[0] > 0]
        out += [(a, b) for a, b in pieces if b - a >= least]
    return out


def _columns(run: List[List[Word]], gaps: List[Tuple[float, float]]) -> List[List[List[Word]]]:
    """Cells: per line, per column (columns split at the gaps), the words in them."""
    cuts = sorted((a + b) / 2 for a, b in gaps)
    table = []
    for line in run:
        cells: List[List[Word]] = [[] for _ in range(len(cuts) + 1)]
        for w in line:
            mid = (w[0] + w[2]) / 2
            cells[sum(1 for c in cuts if mid > c)].append(w)
        table.append(cells)
    return table


def _median(values: List[int]) -> float:
    values = sorted(values)
    return float(values[len(values) // 2]) if values else 0.0


def _short_columns(table: List[List[List[Word]]]) -> Tuple[int, int]:
    """The column range [first, last) left after dropping columns of prose at the edges."""
    n = len(table[0]) if table else 0
    lengths = [_median([len(row[c]) for row in table if row[c]]) for c in range(n)]
    first, last = 0, n
    while first < last and lengths[first] > ALIGN_PROSE_WORDS:
        first += 1
    while last > first and lengths[last - 1] > ALIGN_PROSE_WORDS:
        last -= 1
    if any(lengths[c] > ALIGN_PROSE_WORDS for c in range(first, last)):
        return 0, 0  # prose inside: not a table
    return first, last


def _close(line: Sequence[Word], prev: Sequence[Word]) -> bool:
    return line[0][1] - max(w[3] for w in prev) <= ALIGN_LINE_GAP * _height(prev)


def _run_from(lines: List[List[Word]], i: int, min_cols: int) -> Optional[Tuple[List[List[Word]], List[Tuple[float, float]], Set[int]]]:
    """The run of neighbouring lines from line i that keep every column gap of line i (at least
    min_cols - 1 gaps): a line whose words cross a gap ends the run, unless it is a short
    section line ("Ground floor") between rows that keep the gaps. Returns the lines, the gaps
    and the indexes of the section lines."""
    seed = lines[i]
    least = max(ALIGN_MIN_GAP, ALIGN_GAP * _height(seed))
    gaps = _gaps(seed, least)
    if len(gaps) < min_cols - 1:
        return None
    run, spans = [seed], set()
    j = i + 1
    while j < len(lines):
        line, prev = lines[j], run[-1]
        if not _close(line, prev):
            break
        kept = [_intersect([gap], line, least) for gap in gaps]
        if not all(kept):
            after = lines[j + 1] if j + 1 < len(lines) else None
            section = (
                len(line) <= ALIGN_SECTION_WORDS and not CAPTION_RE.match(" ".join(w[4] for w in line))
                and after is not None and _close(after, line) and all(_intersect([gap], after, least) for gap in gaps)
            )
            if not section:
                break  # the line crosses a column gap: prose, or the next table
            spans.add(len(run))
            run.append(line)
            j += 1
            continue
        run.append(line)
        gaps = [max(pieces, key=lambda g: g[1] - g[0]) for pieces in kept]
        j += 1
    while len(run) > 1 and len(_gaps(run[-1], least)) == 0 and len(run[-1]) < 2:
        run.pop()  # a short line after the table is not a row
    return run, gaps, spans


def _overlap(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(w, 0.0) * max(h, 0.0)


def _aligned_caption(blocks: List[Tuple[Box, str]], bbox: Box, words: Sequence[Word]) -> Tuple[str, Optional[Box]]:
    """The caption above the table (preferred) or below it. A caption block that runs into the
    table (MuPDF can join the caption and the header line) gives its lines above the table."""
    candidates = []
    for bb, text in blocks:
        if not CAPTION_RE.match(text) or bb[2] < bbox[0] or bb[0] > bbox[2]:
            continue
        if bb[1] >= bbox[1] - 1:  # starts at the table top or lower: a caption below?
            below = bb[1] - bbox[3]
            if -2 <= below <= CAPTION_GAP_BELOW:
                candidates.append((1, below, bb, " ".join(text.split())))
            continue
        above = bbox[1] - bb[3]
        if above > CAPTION_GAP_ABOVE:
            continue
        if above < -2:
            part = [w for w in words if _center_in(w[:4], bb) and (w[1] + w[3]) / 2 < bbox[1]]
            text = " ".join(w[4] for line in _text_lines(part) for w in line)
        candidates.append((0, max(above, 0.0), bb, " ".join(text.split())))
    if not candidates:
        return "", None
    _rank, _dist, bb, text = min(candidates, key=lambda c: (c[0], c[1]))
    return text, bb


def _contents_list(cells: List[List[List[Word]]]) -> bool:
    """A table of contents: whole numbers rising row by row in the last column, and a column of
    longer titles."""
    cells = [row for row in cells if any(row)]
    if not cells:
        return False
    pages = [" ".join(w[4] for w in row[-1]) for row in cells if row[-1]]
    if len(pages) < ALIGN_MIN_ROWS or not all(_INT_RE.match(p) for p in pages):
        return False
    numbers = [int(p) for p in pages]
    if any(b <= a for a, b in zip(numbers, numbers[1:])):
        return False
    return any(_median([len(row[c]) for row in cells if row[c]]) >= 3 for c in range(len(cells[0]) - 1))


def _aligned_table(run: List[List[Word]], gaps: List[Tuple[float, float]], spans: Set[int], words: Sequence[Word],
                   blocks: List[Tuple[Box, str]], avoid: Sequence[Box]) -> Optional[Tuple[Box, List[List[List[Word]]], str, Optional[Box]]]:
    """(bbox, cells, caption, caption box) if the run is a table, else None. A section line
    goes whole into the first column."""
    table = _columns(run, gaps)
    first, last = _short_columns([row for r, row in enumerate(table) if r not in spans])
    cells = []
    for r, row in enumerate(table):
        if r in spans:
            whole = sorted((w for cell in row for w in cell), key=lambda w: w[0])
            cells.append([whole] + [[] for _ in range(last - first - 1)])
        else:
            cells.append(row[first:last])
    cells = [row for row in cells if any(row)]
    if spans and last - first < 2:
        return None
    if len(cells) < 2 or last - first < 2:
        return None
    flat = [w for row in cells for cell in row for w in cell]
    bbox = (min(w[0] for w in flat), min(w[1] for w in flat), max(w[2] for w in flat), max(w[3] for w in flat))
    if any(_overlap(bbox, a) > 0.1 * max(_overlap(a, a), 1.0) for a in avoid):
        return None  # words around a table with lines or a figure (labels of a chart)
    sizes = [len(cell) for row in cells for cell in row if cell]
    if _median(sizes) > ALIGN_CELL_WORDS:
        return None
    caption, caption_bbox = _aligned_caption(blocks, bbox, words)
    full = sum(1 for row in cells if sum(1 for cell in row if cell) >= ALIGN_MIN_COLS)
    if not ((last - first >= ALIGN_MIN_COLS and full >= ALIGN_MIN_ROWS) or
            (caption and sum(1 for row in cells if sum(1 for c in row if c) >= 2) >= 2)):
        return None
    return bbox, cells, caption, caption_bbox


def find_aligned_tables(
    page: pymupdf.Page,
    page_num: int,
    exclude: Sequence[Box] = (),
    blocks: Optional[List[Tuple[Box, str]]] = None,
    start_index: int = 1,
    avoid: Sequence[Box] = (),
    taken: AbstractSet[int] = frozenset(),
) -> List[TableResult]:
    """Tables drawn without lines: words lined up in columns (see the module text). Words in
    `exclude` are left out; a table may not reach over an `avoid` box (a ruled table, a figure).
    Numbers in `taken` belong to other tables of the page and are passed over."""
    words = [tuple(w[:7]) for w in page_text(page, "words")
             if not _LEADER_RE.match(w[4]) and not any(_center_in(w[:4], ex, pad=1.0) for ex in exclude)]
    lines = _text_lines(words)
    free = list(blocks or [])
    results: List[TableResult] = []
    i = 0
    while i < len(lines):
        found = _run_from(lines, i, 2)
        if found and _contents_list([row for r, row in enumerate(_columns(found[0], found[1])) if r not in found[2]]):
            i += len(found[0])  # a table of contents, also its last lines
            continue
        table = _aligned_table(found[0], found[1], found[2], words, free, avoid) if found else None
        if table is None:
            i += 1  # a later line may start a table inside this run
            continue
        i += len(found[0])
        bbox, cells, caption, caption_bbox = table
        free = [b for b in free if b[0] != caption_bbox]  # a caption names one table
        rows = [[_clean_cell(" ".join(w[4] for w in cell)) for cell in row] for row in cells]
        in_area = [w for w in words if _center_in(w[:4], bbox, pad=1.0)]
        results.append(TableResult(
            page=page_num,
            index=next(n for n in itertools.count(start_index) if n not in taken and all(n != r.index for r in results)),
            bbox=bbox,
            rows=rows,
            caption=caption,
            caption_bbox=caption_bbox,
            area_text=clean_extracted_text(" ".join(w[4] for w in in_area)),
            row_tops=[min(w[1] for cell in row for w in cell) for row in cells],
            detected="aligned-text",
        ))
    return results


# -- Across pages ------------------------------------------------------------------
def _norm(cell: str) -> str:
    return " ".join(cell.lower().split())


def is_repeated_header(row: List[str], head_rows: List[List[str]]) -> bool:
    """True if every non-empty cell of `row` appears in the same column of the header rows
    (also when the first part has a two-row header with merged cells)."""
    cells = [_norm(c) for c in row]
    if not any(cells):
        return False
    for c, value in enumerate(cells):
        if value and not any(c < len(h) and _norm(h[c]) == value for h in head_rows):
            return False
    return True


def _header_rows(rows: List[List[str]]) -> List[List[str]]:
    """The first row, and the rows below it as long as the row above has a heading across several columns."""
    count = 1
    while count < min(3, len(rows)) and any(a and _norm(a) == _norm(b) for a, b in zip(rows[count - 1], rows[count - 1][1:])):
        count += 1
    return rows[:count]


def join_continued_tables(tables_by_page: Dict[int, List[TableResult]], page_heights: Dict[int, float]) -> int:
    """Join tables that continue on the next page into the first part. Returns the number of joins."""
    joins = 0
    for pno in sorted(tables_by_page):
        here = tables_by_page.get(pno) or []
        nxt = tables_by_page.get(pno + 1) or []
        if not here or not nxt:
            continue
        last = max(here, key=lambda t: t.bbox[3])
        first = min(nxt, key=lambda t: t.bbox[1])
        if last.bbox[3] < CONTINUE_BOTTOM * page_heights.get(pno, 842):
            continue
        if first.bbox[1] > CONTINUE_TOP * page_heights.get(pno + 1, 842) or first.caption:
            continue
        if first.n_cols != last.n_cols or first.joined_into is not None:
            continue
        head = last.joined_into or last
        if head.side_pages:
            continue  # columns already joined from another page: rows would not line up
        rows = list(first.rows)  # first.rows stays as it is, for the coverage check of its page
        header = _header_rows(head.rows)
        for _row in header:
            if rows and is_repeated_header(rows[0], header):
                rows = rows[1:]  # repeated header row
        head.rows.extend(rows)
        head.leftovers.extend(first.leftovers)
        head.area_text = f"{head.area_text}\n{first.area_text}"
        head.joined_pages.append(pno + 2)
        first.joined_into = head
        first.joined_as = "rows"
        joins += 1
    return joins


def _same_rows(a: TableResult, b: TableResult) -> bool:
    if len(a.rows) != len(b.rows) or len(a.rows) < 2:
        return False
    if len(a.row_tops) != len(a.rows) or len(b.row_tops) != len(b.rows):
        return False
    return all(abs(x - y) <= SIDE_ROW_TOLERANCE for x, y in zip(a.row_tops, b.row_tops))


def join_side_by_side_tables(tables_by_page: Dict[int, List[TableResult]]) -> int:
    """Join the right half of a wide table printed on the next page into the left half:
    same number of rows at the same heights, and the row labels (first column) repeated.
    Returns the number of joins."""
    joins = 0
    for pno in sorted(tables_by_page):
        for left in tables_by_page.get(pno) or []:
            head = left.joined_into or left
            if head.joined_pages or (left.joined_into is not None and left.joined_as != "columns"):
                continue
            for right in tables_by_page.get(pno + 1) or []:
                if right.joined_into is not None or (right.caption and right.caption != head.caption):
                    continue
                if not _same_rows(left, right):
                    continue
                body = list(zip(left.rows[1:], right.rows[1:]))
                same = sum(1 for a, b in body if a and b and _norm(a[0]) and _norm(a[0]) == _norm(b[0]))
                if same < SIDE_LABEL_SHARE * len(body):
                    continue
                width = head.n_cols
                head.rows = [row + [""] * (width - len(row)) + extra[1:] for row, extra in zip(head.rows, right.rows)]
                head.leftovers.extend(right.leftovers)
                head.area_text = f"{head.area_text}\n{right.area_text}"
                head.side_pages.append(pno + 2)
                right.joined_into, right.joined_as = head, "columns"
                joins += 1
                break
    return joins


# -- Output -----------------------------------------------------------------------
def _md_cell(value: str) -> str:
    return value.replace("|", "\\|") or " "


def table_markdown(rows: List[List[str]]) -> str:
    """GitHub-flavoured Markdown table; the first row is the header. Empty columns are dropped."""
    width = max((len(r) for r in rows), default=0)
    norm = [r + [""] * (width - len(r)) for r in rows]
    keep = [c for c in range(width) if any(r[c] for r in norm)]
    if not keep:
        return ""
    norm = [[r[c] for c in keep] for r in norm]
    lines = ["| " + " | ".join(_md_cell(v) for v in norm[0]) + " |", "| " + " | ".join("---" for _ in keep) + " |"]
    lines += ["| " + " | ".join(_md_cell(v) for v in r) + " |" for r in norm[1:]]
    return "\n".join(lines)


_NUMBER_RE = re.compile(r"^[+-]?[\d.,\s]+%?$")


def _csv_safe(value: str) -> str:
    """Keep spreadsheet programs from running a cell as a formula (numbers stay unchanged)."""
    if value[:1] in ("=", "@", "\t", "\r") or (value[:1] in ("+", "-") and not _NUMBER_RE.match(value)):
        return "'" + value
    return value


def write_csv(table: TableResult, tables_dir: Path, doc_slug: str) -> str:
    """Write the table as CSV into `tables_dir`; returns the file name."""
    tables_dir.mkdir(parents=True, exist_ok=True)
    name = f"{doc_slug}_p{table.page + 1:02d}_t{table.index}.csv"
    width = table.n_cols
    with open(tables_dir / name, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        for row in table.rows:
            writer.writerow([_csv_safe(v) for v in row + [""] * (width - len(row))])
    table.csv_name = name
    return name


def clear_old_csvs(tables_dir: Path, doc_slug: str) -> None:
    """Remove CSVs of an earlier run of the same document (tables may have changed)."""
    if tables_dir.is_dir():
        for f in tables_dir.glob(f"{doc_slug}_p*_t*.csv"):
            f.unlink()


def check_table(table: TableResult) -> List[str]:
    """Values and words of the table area that are in neither the cells nor the kept words, and
    neighbouring columns that repeat in every row. Returns the problems (empty when the table is fine)."""
    written = "\n".join(" ".join(r) for r in table.rows) + "\n" + " ".join(table.leftovers)
    lost_vals, lost_words, _nv, _nw = missing_tokens(table.area_text, written)
    table.missing = lost_vals + lost_words
    table.repeats = repeated_columns(table.rows)
    return table.missing + [f"columns {a} and {b} repeat in every row" for a, b in table.repeats]


def _column_runs(pairs: Sequence[Tuple[int, int]]) -> str:
    """[(2, 3), (3, 4), (6, 7)] -> '2 to 4, 6 and 7'."""
    runs: List[List[int]] = []
    for a, b in sorted(pairs):
        if runs and runs[-1][1] == a:
            runs[-1][1] = b
        else:
            runs.append([a, b])
    return ", ".join(f"{a} and {b}" if b == a + 1 else f"{a} to {b}" for a, b in runs)


def render_table(table: TableResult) -> str:
    """Markdown for one table: heading, grid, kept words, CSV link and warning."""
    if table.joined_into is not None:
        head = table.joined_into
        what = "columns" if table.joined_as == "columns" else "rows"
        return f"*(Table {head.label} continues on this page; its {what} were joined into the table on page {head.page + 1}.)*"
    heading = f"### {table.caption}" if table.caption else f"### Table {table.label}"
    parts = [heading, "", table_markdown(table.rows), "", f"^{table.item_id}"]
    if table.cited_on:
        parts += ["", cited_line(table.cited_on)]
    if table.joined_pages:
        pages = ", ".join(str(p) for p in table.joined_pages)
        parts += ["", f"*(Rows from page(s) {pages} joined; the table runs over a page break.)*"]
    if table.side_pages:
        pages = ", ".join(str(p) for p in table.side_pages)
        parts += ["", f"*(Columns from page(s) {pages} joined; the table is printed side by side.)*"]
    if table.detected == "aligned-text":
        parts += ["", "*(Table without lines: columns found from the word positions.)*"]
    if table.leftovers:
        parts += ["", "> Text in the table area outside the cells: " + " ".join(table.leftovers)]
    if table.csv_name:
        parts += ["", f"*CSV: [{table.csv_name}](tables/{table.csv_name})*"]
    if table.warning:
        lines = [TABLE_WARNING_MARKER]
        if table.missing:
            shown = ", ".join(f"`{t}`" for t in list(dict.fromkeys(table.missing))[:8])
            lines.append(f"> Not found in the cells: {shown}. Check this table in the PDF.")
        if table.repeats:
            lines.append(f"> Neighbouring columns repeat in every row (columns {_column_runs(table.repeats)}): merged "
                         "cells may have been split by extra lines, or a chart was read as a table. "
                         "Check this table in the PDF.")
        parts += ["", "\n".join(lines)]
    return "\n".join(parts)
