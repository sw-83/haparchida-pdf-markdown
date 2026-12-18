# SPDX-License-Identifier: AGPL-3.0-only
"""
Document structure (one pass over the document before the pages are extracted)
------------------------------------------------------------------------------
Headings. The best source the document has is used, for the whole document:

  1. tags: a tagged PDF's structure tree (H1-H6), read with pdfplumber;
  2. bookmarks: the outline (`doc.get_toc()`), if most entries match a line on their page;
  3. font size: a line at least 1.2 x the body size, at most 12 words, and bold
     (or at least 1.5 x the body size), that does not start in lower case or end
     like a sentence; the larger the size, the higher the level. A heading set on
     several lines (same size and weight, up to 30 words) is one heading. A size
     that holds more than 15 % of the text is body text, not a heading size.

Level 1 of a source becomes `###` (the note uses `#` for its title and `##` per
page), down to `######`. `heading_source` in the JSON record names the source.

Running headers and footers. A line in the top or bottom 8 % of the page (the
bottom 20 % in a slide deck) that repeats (digits normalised, so "Page 3 of 10" matches "Page 4 of 10") on at
least 3 pages and 40 % of the text pages is removed from the text and from the
coverage source. Each is recorded once in the JSON record (`running_text`).
With `--keep-running-text` (`keep_running`) the lines stay in the text, and
`running_text_kept` in the JSON record says so.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pymupdf

from .core import page_text

TOP_ZONE = 0.08
BOTTOM_ZONE = 0.92
SLIDE_BOTTOM_ZONE = 0.8  # slides put footers and slide numbers higher than pages do (titles stay out of it)
RUNNING_MIN_PAGES = 3
RUNNING_SHARE = 0.4
HEADING_SIZE = 1.2
HEADING_SIZE_PLAIN = 1.5  # not bold
HEADING_MAX_WORDS = 12
HEADING_MAX_SHARE = 0.15  # a size that holds more of the text than this is body text, not a heading size
BOOKMARK_MATCH_SHARE = 0.5
_ROMAN_RE = re.compile(r"^[ivxlcdm]+$")
_TEXT_TYPES = ("text", "table", "mixed-raster", "mixed-diagram", "poster", "slide")


def norm_running(text: str) -> str:
    """Key of a header or footer line: case and digits ignored, page numbers equal."""
    t = " ".join((text or "").casefold().split())
    t = re.sub(r"\d+", "#", t)
    t = t.strip(" -–—|·•.:/")
    if _ROMAN_RE.match(t):
        t = "#"
    return t


def norm_heading(text: str) -> str:
    return " ".join(re.sub(r"[\s.:;,]+$", "", (text or "").casefold()).split())


@dataclass
class Line:
    bbox: Tuple[float, float, float, float]
    text: str
    size: float
    bold: bool


def page_lines(page: pymupdf.Page) -> List[Line]:
    out = []
    for b in page_text(page, "dict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", []):
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in ln["spans"])
            size = max(s["size"] for s in spans)
            bold = all((s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower() for s in spans)
            out.append(Line(tuple(ln["bbox"]), text, size, bool(bold)))
    return out


@dataclass
class DocStructure:
    body_size: float = 0.0
    heading_source: str = ""  # "tags", "bookmarks", "font size" or ""
    font_levels: Dict[float, int] = field(default_factory=dict)  # rounded size -> Markdown level
    marked: Dict[int, List[Tuple[int, str]]] = field(default_factory=dict)  # page -> [(level, heading text)]
    running: Dict[str, Set[str]] = field(default_factory=dict)  # "top"/"bottom" -> keys
    running_text: List[Dict[str, Any]] = field(default_factory=list)
    outline: List[Dict[str, Any]] = field(default_factory=list)
    top_zone: float = TOP_ZONE
    bottom_zone: float = BOTTOM_ZONE
    keep_running: bool = False  # --keep-running-text: running lines stay in the text (see extractors/lines.py)

    # -- running headers and footers
    def zone(self, bbox: Sequence[float], height: float) -> str:
        if bbox[3] <= height * self.top_zone:
            return "top"
        if bbox[1] >= height * self.bottom_zone:
            return "bottom"
        return ""

    def is_running(self, bbox: Sequence[float], height: float, text: str) -> bool:
        zone = self.zone(bbox, height)
        return bool(zone) and norm_running(text) in self.running.get(zone, set())

    # -- headings
    def font_heading(self, text: str, size: float, bold: bool) -> Optional[int]:
        if not self.body_size or not _heading_like(text):
            return None
        if size >= self.body_size * HEADING_SIZE and (bold or size >= self.body_size * HEADING_SIZE_PLAIN):
            return self.font_levels.get(_size_key(size))  # only the heading sizes the document analysis kept
        return None

    def match(self, page_num: int, text: str) -> Optional[Tuple[int, str]]:
        """(level, full heading text) of a tagged or bookmarked heading that `text` is (the start of)."""
        t = norm_heading(text)
        if len(t) < 2:
            return None
        for level, head in self.marked.get(page_num, []):
            if t == head or (len(t) >= 8 and head.startswith(t) and len(t) >= 0.4 * len(head)):
                return level, head
        return None

    def heading(self, page_num: int, text: str, size: float, bold: bool) -> Optional[Tuple[int, str]]:
        if self.heading_source in ("tags", "bookmarks"):
            return self.match(page_num, text)
        if self.heading_source == "font size":
            level = self.font_heading(text, size, bold)
            return (level, "") if level else None
        return None


def _size_key(size: float) -> float:
    return round(size * 2) / 2


def _heading_like(text: str) -> bool:
    """A short line with a letter that does not read like a sentence or its continuation."""
    t = text.strip()
    words = t.split()
    if not 1 <= len(words) <= HEADING_MAX_WORDS or not re.search(r"[^\W\d_]", t):
        return False
    if t[0].islower():
        return False  # the continuation of a paragraph
    return not re.search(r"[.,;]$", t) or bool(re.fullmatch(r"[\dA-Z]{1,3}(?:\.[\dA-Z]{1,3})*\.", t))


def _tagged_headings(doc: pymupdf.Document, plumber_pdf: Any) -> Dict[int, List[Tuple[int, str]]]:
    """Page -> [(Markdown level, heading text)] from the structure tree (H1-H6, H)."""
    try:
        if doc.xref_get_key(doc.pdf_catalog(), "StructTreeRoot")[0] == "null" or plumber_pdf is None:
            return {}
        tree = plumber_pdf.structure_tree
    except Exception:
        return {}
    wanted: Dict[int, List[Tuple[int, List[int]]]] = {}

    def walk(elems: Sequence[Dict[str, Any]], page: Optional[int], depth: int) -> None:
        for e in elems or []:
            p = e.get("page_number", page)
            kind = str(e.get("type", ""))
            m = re.fullmatch(r"H([1-6])?", kind)
            if m and p is not None and e.get("mcids"):
                level = int(m.group(1)) if m.group(1) else min(depth + 1, 6)
                wanted.setdefault(int(p) - 1, []).append((min(2 + level, 6), list(e["mcids"])))
            walk(e.get("children", []), p, depth + (1 if kind in ("Sect", "Part", "Div") else 0))

    try:
        walk(tree, None, 0)
    except Exception:
        return {}
    out: Dict[int, List[Tuple[int, str]]] = {}
    for pno, heads in wanted.items():
        if not 0 <= pno < len(plumber_pdf.pages):
            continue
        page = plumber_pdf.pages[pno]
        try:
            by_mcid: Dict[int, List[str]] = {}
            for ch in page.chars:
                if ch.get("mcid") is not None:
                    by_mcid.setdefault(ch["mcid"], []).append(ch.get("text", ""))
        except Exception:
            by_mcid = {}
        finally:
            if hasattr(page, "close"):
                page.close()
        for level, mcids in heads:
            text = norm_heading("".join("".join(by_mcid.get(m, [])) for m in mcids))
            if text:
                out.setdefault(pno, []).append((level, text))
    return out


def analyze(doc: pymupdf.Document, page_types: Sequence[str], plumber_pdf: Any = None) -> DocStructure:
    s = DocStructure()
    text_pages = [p for p in range(len(doc)) if page_types[p] in _TEXT_TYPES]
    lines_by_page: Dict[int, List[Line]] = {p: page_lines(doc[p]) for p in text_pages}

    # Body size: the size most characters have
    sizes: Counter = Counter()
    for lines in lines_by_page.values():
        for ln in lines:
            sizes[_size_key(ln.size)] += len(ln.text.strip())
    s.body_size = sizes.most_common(1)[0][0] if sizes else 0.0

    # Running headers and footers (a deeper footer zone in a slide deck)
    if text_pages and 2 * sum(1 for p in text_pages if page_types[p] == "slide") >= len(text_pages):
        s.bottom_zone = SLIDE_BOTTOM_ZONE
    seen: Dict[Tuple[str, str], int] = Counter()
    example: Dict[Tuple[str, str], str] = {}
    for p, lines in lines_by_page.items():
        height = doc[p].rect.height
        keys = set()
        for ln in lines:
            zone = s.zone(ln.bbox, height)
            key = norm_running(ln.text)
            if zone and key:
                keys.add((zone, key))
                example.setdefault((zone, key), " ".join(ln.text.split()))
        for k in sorted(keys):      # a fixed order, so that two runs write the same file
            seen[k] += 1
    need = max(RUNNING_MIN_PAGES, math.ceil(RUNNING_SHARE * len(text_pages)))
    for (zone, key), count in sorted(seen.items(), key=lambda kv: (kv[0][0] != "top", -kv[1])):
        if count >= need:
            s.running.setdefault(zone, set()).add(key)
            s.running_text.append({"zone": zone, "text": example[(zone, key)], "pattern": key, "pages": count})

    # Outline (bookmarks)
    try:
        toc = doc.get_toc(simple=True)
    except Exception:
        toc = []
    s.outline = [{"level": lvl, "title": title, "page": page} for lvl, title, page in toc if page >= 1]

    # Heading source: tags, else bookmarks that match lines, else font size
    tagged = _tagged_headings(doc, plumber_pdf)
    if tagged:
        s.heading_source, s.marked = "tags", tagged
        return s
    marked: Dict[int, List[Tuple[int, str]]] = {}
    for entry in s.outline:
        marked.setdefault(entry["page"] - 1, []).append((min(2 + entry["level"], 6), norm_heading(entry["title"])))
    if marked:
        probe = DocStructure(marked=marked)
        hits = sum(
            1 for p, heads in marked.items() for _lvl, head in heads
            if any(probe.match(p, ln.text) and probe.match(p, ln.text)[1] == head for ln in lines_by_page.get(p, []))
        )
        if hits >= BOOKMARK_MATCH_SHARE * sum(len(h) for h in marked.values()):
            s.heading_source, s.marked = "bookmarks", marked
            return s
    if s.body_size:
        total = sum(sizes.values()) or 1
        heading_sizes = sorted(
            {_size_key(ln.size) for p, lines in lines_by_page.items() for ln in lines
             if ln.size >= s.body_size * HEADING_SIZE and _heading_like(ln.text)
             and (ln.bold or ln.size >= s.body_size * HEADING_SIZE_PLAIN)
             and not s.is_running(ln.bbox, doc[p].rect.height, ln.text)
             and sizes[_size_key(ln.size)] <= HEADING_MAX_SHARE * total},
            reverse=True,
        )
        if heading_sizes:
            s.heading_source = "font size"
            s.font_levels = {size: min(3 + i, 6) for i, size in enumerate(heading_sizes)}
    return s
