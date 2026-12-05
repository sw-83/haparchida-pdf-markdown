# SPDX-License-Identifier: AGPL-3.0-only
"""Data shared by the page extractors: options, page context and page result."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from ..core import clean_extracted_text
from ..coverage import Coverage
from ..figures import Figure, render_figure
from ..tables import TableResult, render_table


@dataclass
class Options:
    engine: str = "default"  # default: pdfplumber tables + Tesseract; alt: PyMuPDF tables + EasyOCR
    image_text: str = "auto"  # OCR of text inside raster figures: auto (if Tesseract is found), ocr, off
    describe_images: bool = False  # short figure descriptions from a local vision model (checked)
    save_attachments: bool = False  # write files attached to annotations into attachments/
    ocr_lang: str = "auto"  # Tesseract languages (set globally by set_ocr_lang; here for the cache)
    keep_running_text: bool = False  # keep running headers, footers and page numbers in the text

    def label(self) -> str:
        """Short text for the cache: options that change the output."""
        bits = [self.engine, f"img={self.image_text}"]
        if self.describe_images:
            bits.append("describe")
        if self.save_attachments:
            bits.append("attach")
        if self.ocr_lang != "auto":
            bits.append(f"ocr={self.ocr_lang}")
        if self.keep_running_text:
            bits.append("keep-running")
        return "/".join(bits)


@dataclass
class PageContext:
    doc: pymupdf.Document
    page_num: int  # 0-based
    page_type: str
    output_dir: str
    asset_prefix: str
    options: Options
    plumber_pdf: Any = None  # open pdfplumber.PDF (default engine) or None
    structure: Any = None  # structure.DocStructure of the document (headings, running headers), or None
    layout: Any = None  # layouts.PageLayout of a slide or poster page, or None
    state: Dict[str, Any] = field(default_factory=dict)  # shared by the pages of one document (OCR language)


@dataclass
class PageResult:
    page_num: int
    page_type: str
    body: str = ""  # Markdown with [[TABLE ..]] / [[FIGURE ..]] placeholders (may go to the LLM)
    tables: List[TableResult] = field(default_factory=list)
    figures: List[Figure] = field(default_factory=list)
    appendix: List[str] = field(default_factory=list)  # Markdown after the body, never sent to the LLM
    notices: List[str] = field(default_factory=list)  # callouts at the top of the page
    source_text: str = ""  # the PDF text layer, for the coverage check ("" on OCR pages)
    ocr_confidence: Optional[float] = None
    ocr_error: bool = False
    ocr_lang: str = ""  # Tesseract languages used on an OCR page
    ocr_prep: Dict[str, Any] = field(default_factory=dict)  # turned, deskewed, tiles (OCR pages)
    dpi: Optional[int] = None  # effective resolution of a scanned page
    low_resolution: bool = False  # a scan of 150-299 dpi
    out_of_scope: bool = False  # the page is not converted (see `not_converted` for the reason)
    not_converted: str = ""  # e.g. "complex vector drawing (out of scope)"
    hidden: List[Any] = field(default_factory=list)  # hidden.HiddenText items (listed apart, never in the body)
    form_fields: List[Any] = field(default_factory=list)  # forms.FormField items of the page
    xfa_fields: List[Tuple[str, str]] = field(default_factory=list)  # XFA form data (page 1 only)
    direction: str = ""  # "rtl" or "vertical" when the text was put into reading order
    actualtext_ignored: bool = False  # empty /ActualText tags hid the text; read with them switched off
    drawn_letters: int = 0  # letters and digits the page draws (glyph trace), for the self-check
    footnotes: int = 0  # footnotes found (marker and note) on the page
    coverage: Optional[Coverage] = None
    llm_used: bool = False
    llm_rejected: bool = False

    def placeholders(self) -> List[str]:
        return [t.placeholder for t in self.tables] + [f.placeholder for f in self.figures if f.kind != "page-image"]

    def coverage_text(self) -> str:
        """The written page plus rows of its tables that were joined into a table on an earlier page."""
        moved = [
            "\n".join(" ".join(row) for row in t.rows) + "\n" + " ".join(t.leftovers)
            for t in self.tables
            if t.joined_into is not None
        ]
        return "\n\n".join([self.render_body()] + moved)

    def render_body(self) -> str:
        """The body with tables and figures filled in."""
        text = self.body
        for table in self.tables:
            text = text.replace(table.placeholder, render_table(table))
        for fig in self.figures:
            text = text.replace(fig.placeholder, render_figure(fig))
        return text


_DIRECTION_NOTES = {"rtl": "right-to-left text, reordered", "vertical": "vertical text, put into lines"}


def page_header(page_num: int, page_type: str, llm_corrected: bool = False, label: str = "", direction: str = "",
                actualtext_ignored: bool = False) -> str:
    """`## Page N` and a line with the page type, the printed page label (if it differs) and notes.
    The label stays out of the heading, so links to `#Page N` keep working."""
    notes = [f"Page type: `{page_type}`"]
    if label and label != str(page_num + 1):
        notes.append(f"printed page {label}")
    if direction in _DIRECTION_NOTES:
        notes.append(_DIRECTION_NOTES[direction])
    if actualtext_ignored:
        notes.append("empty replacement text (ActualText) ignored")
    if llm_corrected:
        notes.append("corrected by the local LLM (checked)")
    return f"## Page {page_num + 1}\n\n*({' · '.join(notes)})*"


_RULE_LINE_RE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TOP_HEADING_RE = re.compile(r"(?m)^#{1,2}(?=\s)")


def tidy_llm_markdown(text: str) -> str:
    """Fit model output into a page section: sanitize it, demote `#`/`##` headings to `###`
    (the document uses `#` for its title and `##` per page) and drop leading/trailing rules."""
    cleaned = clean_extracted_text(text or "").strip()
    if cleaned.startswith("```") and cleaned.endswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)[:-3].strip()  # model wrapped the page in a code fence
    cleaned = _TOP_HEADING_RE.sub("###", cleaned)
    lines = cleaned.splitlines()
    while lines and (not lines[0].strip() or _RULE_LINE_RE.match(lines[0])):
        lines.pop(0)
    while lines and (not lines[-1].strip() or _RULE_LINE_RE.match(lines[-1])):
        lines.pop()
    return "\n".join(lines).strip()
