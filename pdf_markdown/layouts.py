# SPDX-License-Identifier: AGPL-3.0-only
"""
Slides and posters
------------------
Slide decks. A document is a slide deck when at least 70 % of its text-layer
pages are slide pages of one of three kinds:

  - a slide: a page of slide shape (width / height 1.25 to 1.85); these pages
    must also read like slides: a median font size of at least 16 pt, or at
    most 120 words per page (a landscape report with ordinary prose is not a deck);
  - a notes page: a portrait page with one slide-shaped frame in its top half
    that holds text (the slide), and text below it (the speaker notes);
  - a handout: 2 to 9 slide-shaped frames of the same size, most of them holding text.

These pages get the page type `slide`. Each slide becomes "### Slide N: <title>".
The title is the largest text in the top 40 % of the slide, if it is at least
1.15 x the size of the other text. Bullet glyphs (•, ▪, –, and symbol-font
bullets) become Markdown list items, indented by their position. Repeated
footers and slide numbers are removed like running headers (see `structure.py`).
Speaker notes go under "#### Notes". Slides are numbered through the document,
so a handout page holds several. A slide shown only as a picture (a notes page or
handout made of images) has no text in its frame. Such a page is not split and
keeps its usual type.

Posters. A page larger than A3 (over 1.1 million pt²; A3 is 842 x 1191 pt)
with at least 150 words of prose that make at least 40 % of its text is a
`poster`. The classifier checks this before it checks for technical drawings.
Its text blocks are read in XY-cut order: title banners first, then column by
column (a row joins the rows above it while the columns go on), then footers. Headings come from font size, as on other pages.
Figures are saved as on other pages: images as embedded, diagrams at up to
2,400 px. A preview of the whole sheet (at most 2,400 px) is linked at the end of the page.
"""

from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymupdf

from .core import page_text

Box = Tuple[float, float, float, float]

SLIDE_ASPECT = (1.25, 1.85)
SLIDE_SHARE = 0.7
SLIDE_MIN_FONT = 16.0
SLIDE_MAX_WORDS = 120
FRAME_MIN_WIDTH = 0.2  # share of the page width
NOTES_MIN_WIDTH = 0.5
HANDOUT_MAX = 9
HANDOUT_MIN_AREA = 0.15  # share of the page the frames of a handout cover
HANDOUT_MIN_AREA_SLIDE = 0.3  # on a slide-shaped page (two framed boxes on a slide are not a handout)
TITLE_ZONE = 0.4
TITLE_SIZE = 1.15
POSTER_MIN_AREA = 1_100_000
POSTER_MIN_WORDS = 150
POSTER_PROSE_SHARE = 0.4
PREVIEW_DPI = 150
GAP = 8.0  # pt: the smallest whitespace that separates columns or rows (XY-cut)
SLIDE_KINDS = ("slide", "notes", "handout")
_BASE_TEXT_TYPES = ("text", "table", "mixed-raster", "mixed-diagram")
_BULLETS = "•●▪■◦○◆◇►▸‣⁃·∙➢➤✓✔❖□"
_DASHES = "-–—"


@dataclass
class PageLayout:
    kind: str  # "slide", "notes", "handout" or "poster"
    frames: List[Box]  # slide areas in reading order (the page itself for a plain slide or a poster)
    first_slide: int = 0  # number of the first slide on the page (1-based); 0 for a poster


@dataclass
class DocLayout:
    kind: str = "document"  # "document", "slides" or "poster"
    pages: Dict[int, PageLayout] = field(default_factory=dict)
    slides: int = 0  # slides in a deck, counting pages that are not split (a scanned slide)

    def summary(self) -> str:
        """One line for the conversion summary ("" for an ordinary document)."""
        if self.kind == "poster":
            return "poster (read column by column; a preview of the sheet is linked on the page)"
        if self.kind != "slides":
            return ""
        kinds = Counter(p.kind for p in self.pages.values())
        slides = self.slides
        extra = []
        if kinds.get("notes"):
            extra.append("with speaker notes")
        if kinds.get("handout"):
            extra.append("handout pages split into slides")
        return f"slides ({slides} slide{'s' if slides != 1 else ''}{'; ' + ', '.join(extra) if extra else ''})"


# -- bullets -------------------------------------------------------------------
def bullet(text: str) -> Optional[str]:
    """The text after a bullet glyph at the start, or None if the line is not a bullet
    ("" for the glyph alone). A dash counts only when a space follows ("-5 %" is not a bullet)."""
    t = (text or "").strip()
    if not t:
        return None
    c = t[0]
    if c in _BULLETS or 0xE000 <= ord(c) <= 0xF8FF:  # symbol-font bullets sit in the private use area
        return t[1:].strip()
    if c in _DASHES and (len(t) == 1 or t[1].isspace()):
        return t[1:].strip()
    return None


def attach_bullets(lines: List[Any]) -> List[Any]:
    """A bullet glyph set apart from its text (a line of its own) is put in front of the
    text line beside it. `lines` have `bbox`, `text` and `size`; returns the remaining lines."""
    glyphs = [ln for ln in lines if bullet(ln.text) == ""]
    if not glyphs:
        return lines
    used = set()
    for g in glyphs:
        gy = (g.bbox[1] + g.bbox[3]) / 2
        best = None
        for ln in lines:
            if ln is g or id(ln) in used or bullet(ln.text) == "":
                continue
            ly = (ln.bbox[1] + ln.bbox[3]) / 2
            if abs(ly - gy) <= 0.5 * max(ln.size, 1.0) and 0 <= ln.bbox[0] - g.bbox[2] <= 60:
                if best is None or ln.bbox[0] < best.bbox[0]:
                    best = ln
        if best is not None:
            best.text = f"{g.text.strip()} {best.text.strip()}"
            best.bbox = (g.bbox[0], min(g.bbox[1], best.bbox[1]), best.bbox[2], max(g.bbox[3], best.bbox[3]))
            used.add(id(g))
    return [ln for ln in lines if id(ln) not in used]


def bullet_levels(xs: Sequence[float], tolerance: float = 6.0) -> Dict[float, int]:
    """Indent level of each bullet x position (0 = leftmost, at most 3)."""
    levels: Dict[float, int] = {}
    anchors: List[float] = []
    for x in sorted(set(xs)):
        if not anchors or x - anchors[-1] > tolerance:
            anchors.append(x)
        levels[x] = min(len(anchors) - 1, 3)
    return levels


# -- reading order (XY-cut) ----------------------------------------------------
def _split(idx: Sequence[int], boxes: Sequence[Box], axis: int) -> List[List[int]]:
    """Groups of `idx` separated by whitespace gaps along an axis (0 = x: columns, 1 = y: rows)."""
    lo, hi = axis, axis + 2
    spans = sorted(idx, key=lambda i: boxes[i][lo])
    groups: List[List[int]] = []
    end = None
    for i in spans:
        if end is None or boxes[i][lo] - end > GAP:
            groups.append([i])
            end = boxes[i][hi]
        else:
            groups[-1].append(i)
            end = max(end, boxes[i][hi])
    return groups


def _columnar(idx: Sequence[int], boxes: Sequence[Box]) -> bool:
    return len(_split(idx, boxes, 0)) > 1


def _order(idx: List[int], boxes: Sequence[Box]) -> List[int]:
    if len(idx) <= 1:
        return list(idx)
    rows = _split(idx, boxes, 1)
    if len(rows) > 1:
        # A row joins the rows above it while all their columns go on (a longer column, aligned gaps);
        # a row that crosses a gutter (banner, footer) stands apart
        groups: List[List[int]] = []
        for row in rows:
            if groups:
                group_cols = len(_split(groups[-1], boxes, 0))
                joined_cols = len(_split(groups[-1] + row, boxes, 0))
                if (group_cols > 1 and joined_cols == group_cols) or (
                    group_cols == 1 and joined_cols == 1 and not _columnar(row, boxes)
                ):
                    groups[-1] = groups[-1] + row
                    continue
            groups.append(row)
        if len(groups) > 1:
            return [i for g in groups for i in _order(g, boxes)]
    cols = _split(idx, boxes, 0)
    if len(cols) > 1:
        return [i for col in cols for i in _order(col, boxes)]
    if len(rows) > 1:
        return [i for row in rows for i in _order(row, boxes)]
    return sorted(idx, key=lambda i: (boxes[i][1], boxes[i][0]))


def xy_order(boxes: Sequence[Sequence[float]]) -> List[int]:
    """Reading order of text boxes: full-width rows top to bottom, columns left to right,
    each column top to bottom (recursive XY-cut)."""
    clean = [tuple(float(v) for v in b[:4]) for b in boxes]
    return _order(list(range(len(clean))), clean)


# -- slide frames --------------------------------------------------------------
def _center_in(box: Sequence[float], area: Sequence[float]) -> bool:
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return area[0] <= cx <= area[2] and area[1] <= cy <= area[3]


def _is_rect_path(d: Dict[str, Any]) -> bool:
    items = d.get("items") or []
    kinds = [it[0] for it in items]
    if len(items) == 1 and kinds[0] in ("re", "qu"):
        return True
    if 3 <= len(items) <= 4 and all(k == "l" for k in kinds):
        r = d["rect"]
        pts = [p for it in items for p in it[1:3]]
        return all(min(abs(p.x - r.x0), abs(p.x - r.x1)) < 1 or min(abs(p.y - r.y0), abs(p.y - r.y1)) < 1 for p in pts)
    return False


def _reading_rows(frames: List[Box]) -> List[Box]:
    rows: List[List[Box]] = []
    for f in sorted(frames, key=lambda b: (b[1], b[0])):
        if rows and f[1] < rows[-1][0][3] and f[3] > rows[-1][0][1]:  # overlaps the row vertically
            rows[-1].append(f)
        else:
            rows.append([f])
    return [f for row in rows for f in sorted(row, key=lambda b: b[0])]


def slide_frames(page: pymupdf.Page) -> List[Box]:
    """Slide-shaped rectangles and pictures on the page (outermost only), in reading order."""
    pw = page.rect.width
    candidates = []
    try:
        candidates += [d["rect"] for d in page.get_drawings() if _is_rect_path(d)]
        candidates += [pymupdf.Rect(info["bbox"]) for info in page.get_image_info()]
    except Exception:
        return []
    frames: List[Box] = []
    for r in candidates:
        if r.height <= 0 or r.width < FRAME_MIN_WIDTH * pw or r.width > 0.98 * pw:
            continue
        if not SLIDE_ASPECT[0] <= r.width / r.height <= SLIDE_ASPECT[1]:
            continue
        box = tuple(round(v, 1) for v in r)
        if any(max(abs(a - b) for a, b in zip(box, f)) <= 2 for f in frames):
            continue  # the same frame drawn twice (fill and stroke)
        frames.append(box)
    outer = [f for f in frames if not any(
        g is not f and g[0] <= f[0] + 1 and g[1] <= f[1] + 1 and g[2] >= f[2] - 1 and g[3] >= f[3] - 1 for g in frames
    )]
    return _reading_rows(outer)


def _text_lines(page: pymupdf.Page) -> List[Tuple[Box, int, float]]:
    """(box, words, font size) of each text line."""
    out = []
    for b in page_text(page, "dict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", []):
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if spans:
                words = sum(len(s["text"].split()) for s in spans)
                out.append((tuple(ln["bbox"]), words, max(s["size"] for s in spans)))
    return out


def page_kind(page: pymupdf.Page) -> Optional[Tuple[str, List[Box]]]:
    """("slide" | "notes" | "handout", slide frames) for a slide-like page, else None."""
    rect = page.rect
    slide_shaped = bool(rect.height) and SLIDE_ASPECT[0] <= rect.width / rect.height <= SLIDE_ASPECT[1]
    lines = _text_lines(page)
    frames = slide_frames(page)
    with_text = [f for f in frames if any(_center_in(ln[0], f) for ln in lines)]
    if 2 <= len(frames) <= HANDOUT_MAX and 2 * len(with_text) >= len(frames):
        widths = [f[2] - f[0] for f in frames]
        area = sum((f[2] - f[0]) * (f[3] - f[1]) for f in frames)
        need = HANDOUT_MIN_AREA_SLIDE if slide_shaped else HANDOUT_MIN_AREA
        if max(widths) <= 1.1 * min(widths) and area >= need * rect.width * rect.height:
            return "handout", frames
    if rect.height > rect.width and len(frames) == 1 and with_text:
        f = frames[0]
        below = any(ln[0][1] >= f[3] for ln in lines)
        if f[2] - f[0] >= NOTES_MIN_WIDTH * rect.width and (f[1] + f[3]) / 2 < rect.height / 2 and below:
            return "notes", frames
    if slide_shaped:
        return "slide", [tuple(rect)]
    return None


def _reads_like_slides(doc: pymupdf.Document, pages: Sequence[int]) -> bool:
    words_per_page, sizes = [], []
    for p in pages:
        lines = _text_lines(doc[p])
        words_per_page.append(sum(w for _b, w, _s in lines))
        for _b, w, s in lines:
            sizes += [s] * w
    if not words_per_page:
        return False
    return (bool(sizes) and statistics.median(sizes) >= SLIDE_MIN_FONT) or statistics.median(words_per_page) <= SLIDE_MAX_WORDS


def analyze(doc: pymupdf.Document, page_types: Sequence[str]) -> DocLayout:
    """The document's layout: posters (from the classifier), or a slide deck (see the module text)."""
    out = DocLayout()
    posters = [p for p, t in enumerate(page_types) if t == "poster"]
    for p in posters:
        out.pages[p] = PageLayout("poster", [tuple(doc[p].rect)])
    if posters:
        if 2 * len(posters) >= len(doc):
            out.kind = "poster"
        return out
    text_pages = [p for p, t in enumerate(page_types) if t in _BASE_TEXT_TYPES]
    if not text_pages:
        return out
    kinds = {p: page_kind(doc[p]) for p in text_pages}
    plain = [p for p in text_pages if kinds[p] and kinds[p][0] == "slide"]
    if plain and not _reads_like_slides(doc, plain):
        for p in plain:
            kinds[p] = None
    slide_like = [p for p in text_pages if kinds[p]]
    if not slide_like or len(slide_like) < SLIDE_SHARE * len(text_pages):
        return out
    out.kind = "slides"
    number = 1
    for p in range(len(doc)):
        found = kinds.get(p)
        if found:
            out.pages[p] = PageLayout(found[0], found[1], number)
            number += len(found[1])
        else:
            number += 1  # a page that is not split (a scanned slide, say) is one slide
    out.slides = number - 1
    return out


# -- slide titles --------------------------------------------------------------
def slide_title(lines: Sequence[Any], frame: Sequence[float], body_size: float = 0.0) -> List[Any]:
    """The title lines of a slide: the top-most of the largest lines in the top 40 % of the
    frame (at least 1.15 x the size of the other text), with the lines right below it in
    the same size. A slide with text of one size only (a divider slide) is all title if that
    text is one block at least 1.15 x the deck's `body_size`, or a single line.
    `lines` have `bbox`, `text` and `size`."""
    inside = sorted((ln for ln in lines if ln.text.strip() and _center_in(ln.bbox, frame)),
                    key=lambda ln: (ln.bbox[1], ln.bbox[0]))
    top = frame[1] + TITLE_ZONE * (frame[3] - frame[1])
    candidates = [ln for ln in inside if ln.bbox[1] < top and bullet(ln.text) is None]
    if not candidates:
        return []
    biggest = max(ln.size for ln in candidates)
    others: Counter = Counter()
    for ln in inside:
        if ln.size < biggest - 0.5:
            others[round(ln.size, 1)] += len(ln.text.strip())  # exact sizes: 18.4 pt over 15.8 pt is a title
    if others and biggest < TITLE_SIZE * others.most_common(1)[0][0]:
        return []
    first = next(ln for ln in candidates if ln.size >= biggest - 0.5)
    picked = [first]
    for ln in inside[inside.index(first) + 1:]:
        if abs(ln.size - first.size) > 0.5 or ln.bbox[1] - picked[-1].bbox[3] > first.size or bullet(ln.text) is not None:
            break
        picked.append(ln)
    if not others and len(inside) > 1:  # one size only: a title only if it stands out from the deck's body text
        if not (body_size and biggest >= TITLE_SIZE * body_size and len(picked) == len(inside)):
            return []
    return picked


# -- poster preview ------------------------------------------------------------
def preview_png(page: pymupdf.Page) -> bytes:
    """The whole page as PNG, at most 2,400 px on its longer side."""
    from .figures import capped_dpi

    return page.get_pixmap(dpi=capped_dpi(page.rect, PREVIEW_DPI)).tobytes("png")
