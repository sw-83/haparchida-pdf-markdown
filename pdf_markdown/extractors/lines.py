# SPDX-License-Identifier: AGPL-3.0-only
"""
Reading the text lines of a text-layer page
-------------------------------------------
One pass over the PDF text layer that returns the page's blocks and lines in
reading order, ready for `text_layer.py`:

  - hidden characters (see `hidden.py`) are left out;
  - lines in form fields are left out (they go to the "Form fields" section);
  - running headers, footers and page numbers are left out (see `structure.py`).
    With `--keep-running-text` they are set aside and added back after headings and
    footnotes were found (top lines first, bottom lines last), so they never become
    a heading and never block a footnote;
  - right-to-left lines and vertical columns are put in reading order (`direction.py`);
  - headings are marked (tags, bookmarks or font size, see `structure.py`);
  - footnotes: a raised, smaller marker in the text plus a smaller line at the bottom
    of the page that starts with the same marker become `[^fn-p3-1]` and
    `[^fn-p3-1]: text`. Nothing changes unless both are found.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import AbstractSet, Any, List, Optional, Sequence, Tuple

import pymupdf

from ..core import page_text
from ..direction import VERTICAL_SHARE, has_rtl, logical_line, vertical_columns
from ..hidden import char_key
from ..structure import norm_heading

Box = Tuple[float, float, float, float]
FOOTNOTE_ZONE = 0.6  # footnotes sit below this share of the page height
FOOTNOTE_SIZE = 0.85  # footnote text is at most this share of the body size
MARKER_SIZE = 0.8  # a footnote marker is at most this share of the text size around it
_MARKER_RE = re.compile(r"^(?:\d{1,3}|[*†‡§])$")
MAX_HEADING_WORDS = 30  # a heading set on several lines


@dataclass
class Span:
    text: str
    size: float
    bbox: Box
    base: float  # baseline y of the first character (MuPDF may report a synthetic space's baseline)


@dataclass
class Line:
    bbox: Box
    text: str
    size: float = 0.0
    bold: bool = False
    spans: List[Span] = field(default_factory=list)
    heading: int = 0  # Markdown heading level (3-6), 0 = body text


@dataclass
class Block:
    bbox: Box
    lines: List[Line]
    vertical: bool = False


@dataclass
class PageLines:
    blocks: List[Block]
    direction: str = ""  # "", "rtl" or "vertical"
    footnotes: List[str] = field(default_factory=list)  # "[^fn-p3-1]: text"
    changed: bool = False  # something was left out or reordered (the coverage source is rebuilt)


def _center_in(box: Sequence[float], area: Sequence[float], pad: float = 0.0) -> bool:
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return (area[0] - pad) <= cx <= (area[2] + pad) and (area[1] - pad) <= cy <= (area[3] + pad)


def _union(boxes: Sequence[Sequence[float]]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _span_chars(span: dict, hidden: Optional[AbstractSet[Any]]) -> List[Tuple[str, float]]:
    if "chars" in span:
        return [(ch["c"], ch["origin"][0]) for ch in span["chars"]
                if not hidden or char_key(ch["origin"][0], ch["origin"][1], ch["c"]) not in hidden]
    return [(c, span["origin"][0]) for c in span.get("text", "")]


def read_page(page: pymupdf.Page, hidden: Optional[AbstractSet[Any]] = None, drop: Sequence[Box] = (),
              structure: Any = None, headings: bool = True) -> PageLines:
    """The page's text blocks and lines in reading order (see the module text).
    `headings=False` leaves headings unmarked (slides get their own titles, see `layouts.py`)."""
    rtl = has_rtl(page_text(page, "text"))
    raw = bool(hidden) or rtl  # character positions are needed
    data = page_text(page, "rawdict" if raw else "dict", flags=pymupdf.TEXTFLAGS_TEXT)
    height = page.rect.height
    out = PageLines([], changed=bool(hidden) or bool(drop))
    kept_top: List[Line] = []  # running lines kept with --keep-running-text, added back at the end
    kept_bottom: List[Line] = []
    vertical_chars = total_chars = rtl_lines = 0
    for b in data.get("blocks", []):
        if b.get("type") != 0:
            continue
        raw_lines = b.get("lines", [])
        is_vertical = bool(raw_lines) and sum(1 for ln in raw_lines if ln.get("wmode") == 1) >= VERTICAL_SHARE * len(raw_lines)
        lines: List[Line] = []
        for ln in raw_lines:
            spans, chars = [], []
            for sp in ln.get("spans", []):
                sc = _span_chars(sp, hidden if raw else None)
                text = "".join(c for c, _x in sc)
                chars += sc
                if text:
                    spans.append(Span(text, float(sp.get("size", 0.0)), tuple(sp["bbox"]), float(sp["origin"][1])))
            text = "".join(c for c, _x in chars)
            if rtl and has_rtl(text):
                ordered = logical_line(chars)
                if ordered != text:
                    text, rtl_lines = ordered, rtl_lines + 1
            if not text.strip() and not (is_vertical and text):
                continue  # in a vertical column a space is a character of its own
            box = tuple(ln["bbox"])
            if any(_center_in(box, d, pad=1.0) for d in drop):
                continue
            if structure is not None and structure.is_running(box, height, text):
                out.changed = True
                if structure.keep_running:
                    kept = Line(box, " ".join(text.split()), max((s.size for s in spans), default=0.0), spans=spans)
                    (kept_top if structure.zone(box, height) == "top" else kept_bottom).append(kept)
                continue
            size = max((s.size for s in spans if s.text.strip()), default=0.0)
            bold = bool(spans) and all(
                (sp.get("flags", 0) & 16) or "bold" in sp.get("font", "").lower()
                for sp in ln.get("spans", []) if "".join(c for c, _x in _span_chars(sp, None)).strip()
            )
            lines.append(Line(box, text, size, bold, spans))
        if not lines:
            continue
        if is_vertical:
            cols = vertical_columns([(ln.bbox, ln.text) for ln in lines])
            size = max(ln.size for ln in lines)
            lines = [Line(tuple(box), text.strip(), size) for box, text in cols if text.strip()]
            vertical_chars += sum(len(ln.text) for ln in lines)
        total_chars += sum(len(ln.text) for ln in lines)
        out.blocks.append(Block(_union([ln.bbox for ln in lines]), lines, is_vertical))

    if total_chars and vertical_chars >= 0.5 * total_chars:
        out.direction, out.changed = "vertical", True
        top = min((b.bbox[1] for b in out.blocks if b.vertical), default=0.0)
        above = [b for b in out.blocks if not b.vertical and b.bbox[3] <= top]
        rest = [b for b in out.blocks if not b.vertical and b.bbox[3] > top]
        columns = sorted((b for b in out.blocks if b.vertical), key=lambda b: -b.bbox[2])
        out.blocks = above + columns + rest
    elif rtl_lines:
        out.direction, out.changed = "rtl", True

    if structure is not None and out.direction != "vertical":
        if headings:
            _mark_headings(out.blocks, page.number, structure)
        _footnotes(out, page.number, height, structure.body_size)
    if kept_top or kept_bottom:  # plain lines where they are printed: above and below everything else
        by_pos = lambda ln: (round(ln.bbox[1]), ln.bbox[0])  # noqa: E731
        out.blocks = ([Block(ln.bbox, [ln]) for ln in sorted(kept_top, key=by_pos)] + out.blocks
                      + [Block(ln.bbox, [ln]) for ln in sorted(kept_bottom, key=by_pos)])
    return out


def _gap(line: Line) -> Span:
    """The space between two lines joined into one heading."""
    return Span(" ", line.size, (line.bbox[0], line.bbox[1], line.bbox[0], line.bbox[1]), line.bbox[1])


def _mark_headings(blocks: List[Block], page_num: int, structure: Any) -> None:
    for block in blocks:
        merged: List[Line] = []
        i = 0
        while i < len(block.lines):
            line = block.lines[i]
            found = structure.heading(page_num, line.text, line.size, line.bold)
            if not found:
                merged.append(line)
                i += 1
                continue
            level, full = found
            text, box, spans = line.text, list(line.bbox), list(line.spans)
            j = i + 1
            while j < len(block.lines):  # a heading set on two or more lines
                nxt = block.lines[j]
                joined = f"{text} {nxt.text}"
                if full:
                    ok = norm_heading(joined) == full or full.startswith(norm_heading(joined))
                else:  # same size and weight: the heading goes on
                    ok = (round(nxt.size * 2) == round(line.size * 2) and nxt.bold == line.bold
                          and len(joined.split()) <= MAX_HEADING_WORDS)
                if not ok:
                    break
                text, box = joined, list(_union([box, nxt.bbox]))
                spans += [_gap(nxt)] + nxt.spans
                j += 1
            merged.append(Line(tuple(box), " ".join(text.split()), line.size, line.bold, spans, heading=level))
            i = j
        block.lines = merged
    # A heading whose last line ends a block may go on in the next block (same size and weight, lower case)
    for k in range(len(blocks) - 1):
        last = blocks[k].lines[-1] if blocks[k].lines else None
        nxt = blocks[k + 1].lines[0] if blocks[k + 1].lines else None
        if not last or not nxt or not last.heading or nxt.heading or not nxt.text.strip()[:1].islower():
            continue
        if round(nxt.size * 2) != round(last.size * 2) or nxt.bold != last.bold:
            continue
        if nxt.bbox[1] - last.bbox[3] > last.size or len((last.text + " " + nxt.text).split()) > MAX_HEADING_WORDS:
            continue
        last.text = " ".join(f"{last.text} {nxt.text}".split())
        last.bbox = _union([last.bbox, nxt.bbox])
        last.spans = last.spans + [_gap(nxt)] + nxt.spans  # a footnote marker on the next line stays findable
        blocks[k + 1].lines.pop(0)
    blocks[:] = [b for b in blocks if b.lines]


def _footnotes(out: PageLines, page_num: int, height: float, body_size: float) -> None:
    """Pair raised markers with footnote lines at the bottom of the page (both must be found)."""
    if not body_size:
        return
    all_lines = [(bi, li, ln) for bi, b in enumerate(out.blocks) for li, ln in enumerate(b.lines)]
    body_lines = [ln for _b, _l, ln in all_lines if ln.size >= body_size * 0.95]
    lowest_body = max((ln.bbox[3] for ln in body_lines), default=0.0)
    # Definitions: small lines low on the page, below all body-size text, starting with a marker
    defs = []
    for bi, li, ln in all_lines:
        if ln.bbox[1] < height * FOOTNOTE_ZONE or ln.size > body_size * FOOTNOTE_SIZE or ln.bbox[1] < lowest_body:
            continue
        first = ln.spans[0].text.strip() if ln.spans else ""
        if _MARKER_RE.match(first) and len(ln.spans) > 1:
            marker, rest = first, "".join(s.text for s in ln.spans[1:]).strip()
        else:
            m = re.match(r"^\s*(\d{1,3})\s+(\S.*)$", ln.text)
            if not m:
                continue
            marker, rest = m.group(1), m.group(2).strip()
        if rest:
            defs.append([bi, li, marker, rest])
    if not defs:
        return
    # References: a raised, smaller marker span in a body line
    used = set()
    pairs = []
    for d in defs:
        bi_d, li_d, marker, _rest = d
        for bi, li, ln in all_lines:
            if (bi, li) in used or ln.bbox[1] >= out.blocks[bi_d].lines[li_d].bbox[1]:
                continue
            for si, sp in enumerate(ln.spans):
                if sp.text.strip() != marker:
                    continue
                others = [s for s in ln.spans if s is not sp and s.text.strip()]
                if not others:
                    continue
                ref_size = max(s.size for s in others)
                bottom = max(s.bbox[3] for s in others)  # span bottoms: MuPDF may give a gap space the marker's baseline
                if sp.size <= ref_size * MARKER_SIZE and sp.bbox[3] < bottom - 0.15 * ref_size:
                    pairs.append((d, bi, li, si))
                    used.add((bi, li))
                    break
            if pairs and pairs[-1][0] is d:
                break
    if not pairs:
        return
    remove = set()
    for (bi_d, li_d, marker, rest), bi, li, si in pairs:
        fid = f"fn-p{page_num + 1}-{marker}"
        line = out.blocks[bi].lines[li]
        span = line.spans[si]
        ref = f"[^{fid}]"
        before = "".join(s.text for s in line.spans[:si])
        after = "".join(s.text for s in line.spans[si + 1:])
        if not before.strip() and li > 0:  # the marker starts the line: it belongs to the line above
            prev = out.blocks[bi].lines[li - 1]
            prev.text = prev.text.rstrip() + ref
            line.text = after.lstrip()
        else:
            line.text = before.rstrip() + ref + after
        span.text = ref
        # The definition, with its continuation lines (small, no marker of their own)
        text = rest
        block = out.blocks[bi_d]
        remove.add((bi_d, li_d))
        for lj in range(li_d + 1, len(block.lines)):
            nxt = block.lines[lj]
            if nxt.size > body_size * FOOTNOTE_SIZE or any(d[0] == bi_d and d[1] == lj for d, *_x in pairs):
                break
            text += " " + nxt.text.strip()
            remove.add((bi_d, lj))
        out.footnotes.append(f"[^{fid}]: {' '.join(text.split())}")
    for bi, block in enumerate(out.blocks):
        block.lines = [ln for li, ln in enumerate(block.lines) if (bi, li) not in remove and ln.text.strip()]
    out.blocks = [b for b in out.blocks if b.lines]
    out.changed = True
