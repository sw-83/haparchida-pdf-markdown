# SPDX-License-Identifier: AGPL-3.0-only
"""
Page classifier (heuristics, with an optional local-LLM tie-breaker)
--------------------------------------------------------------------
Gives every PDF page one of these types:

  Pages with a usable text layer (text is read from the PDF itself):
    text            prose, maybe a small table
    table           tables take a large part of the page
    mixed-raster    text with raster images (photos, scanned figures)
    mixed-diagram   text with simple vector diagrams (flowcharts, charts)
    poster          a sheet larger than A3 that is mostly prose: read column by column
    slide           a page of a slide deck (set for the whole document by `layouts.py`,
                    after the pages are classified; the page keeps its first type as `content`)

  Pages without a usable text layer (text is read by OCR):
    scan            the page is an image of text
    searchable-scan a scan with an older OCR text layer (invisible, or drawn
                    under the image); the old layer is not used, the page is
                    read by OCR again
    outlined-text   the letters are drawn as vector shapes, no text layer
    garbled         the text layer exists but its font map is broken

  Not converted (a preview image or a notice says why):
    vector-drawing  a complex technical drawing (building plan, CAD sheet): out of scope
    handwriting     pen strokes without a text layer: excluded
    xfa-form        a dynamic XFA form; the page holds only a viewer placeholder

Without an LLM (the default) the classifier makes no network calls. With an LLM,
it is only asked about pages in two narrow grey zones (scan or picture page;
diagram or technical drawing). Its answer is used only if it is one of the
allowed choices; otherwise the safe default is kept.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import pymupdf

from .core import actualtext_ignored, detect_text_corruption, page_text
from .figures import MIN_DIAGRAM_PATHS, MIN_IMAGE_PT, MIN_IMAGE_PX, diagram_rects
from .forms import has_xfa, is_xfa_placeholder
from .layouts import POSTER_MIN_AREA, POSTER_MIN_WORDS, POSTER_PROSE_SHARE

TEXT_LAYER_TYPES = ("text", "table", "mixed-raster", "mixed-diagram", "poster", "slide")
OCR_TYPES = ("scan", "searchable-scan", "outlined-text", "garbled")
NOT_CONVERTED_TYPES = ("vector-drawing", "handwriting", "xfa-form")
OUT_OF_SCOPE_TYPES = NOT_CONVERTED_TYPES  # older name
PAGE_TYPES = TEXT_LAYER_TYPES + OCR_TYPES + NOT_CONVERTED_TYPES

# Thresholds (A4 is about 595 x 842 pt; A3 and larger sheets are >= 880k pt^2)
MIN_TEXT_CHARS = 50
OUTLINE_MIN_PATHS = 300
OUTLINE_MIN_SHARE = 0.9
GLYPH_MAX_W, GLYPH_MAX_H = 40.0, 20.0
TABLE_AREA_SHARE = 0.35
PROSE_BLOCK_CHARS = 60
DRAWING_MAX_PROSE = 400
DRAWING_MIN_PATHS = 2000
DRAWING_MIN_PATHS_LARGE_SHEET = 200
DRAWING_STROKE_SHARE = 0.6
SEARCHABLE_IMAGE_SHARE = 0.8  # page share of the scan image
SEARCHABLE_TEXT_SHARE = 0.8  # share of the characters that are invisible or under the image
HANDWRITING_MIN_PATHS = 20
HANDWRITING_MIN_CURVES = 60
HANDWRITING_SHARE = 0.6  # stroked paths, and curve segments among all segments


def _old_ocr_layer(page: pymupdf.Page, image_boxes: List[Tuple[float, ...]]) -> Tuple[float, float]:
    """(invisible share, under-image share) of the page's characters (an older OCR layer)."""
    try:
        spans = page.get_texttrace()
        log = page.get_bboxlog()
    except Exception:
        return 0.0, 0.0
    total = invisible = under = 0
    big = [(i, pymupdf.Rect(r)) for i, (kind, r) in enumerate(log)
           if kind == "fill-image" and any(pymupdf.Rect(r).intersects(pymupdf.Rect(b)) for b in image_boxes)]
    for span in spans:
        n = sum(1 for c in span.get("chars", ()) if c[0] > 32)
        if not n:
            continue
        total += n
        if span.get("type") == 3:
            invisible += n
            continue
        box = pymupdf.Rect(span["bbox"])
        centre = (box.tl + box.br) / 2
        if any(i > span.get("seqno", -1) and r.contains(centre) for i, r in big):
            under += n
    return (invisible / total, under / total) if total else (0.0, 0.0)


def profile_page(doc: pymupdf.Document, page_num: int) -> Dict[str, Any]:
    """Compute deterministic structure and font-health signals for one page."""
    page = doc[page_num]
    rect = page.rect
    page_area = max(rect.width * rect.height, 1.0)
    is_oversized_sheet = max(rect.width, rect.height) > 1050 or page_area > 880_000

    raw_text = page_text(page, "text") or ""
    stripped = raw_text.strip()
    text_len = len(stripped)
    corruption = detect_text_corruption(raw_text)

    # Raster images large enough to be content (icons and decoration are left out)
    image_boxes = []
    image_area = 0.0
    for info in page.get_image_info():
        box = pymupdf.Rect(info["bbox"]) & rect
        if box.is_empty or box.width < MIN_IMAGE_PT or box.height < MIN_IMAGE_PT:
            continue
        if info.get("width", 0) < MIN_IMAGE_PX or info.get("height", 0) < MIN_IMAGE_PX:
            continue
        image_boxes.append(tuple(box))
        image_area += box.get_area()
    image_coverage = min(1.5, image_area / page_area)

    drawings = page.get_drawings()
    num_vectors = len(drawings)
    fill_only = sum(1 for d in drawings if d.get("type") == "f")
    stroked = sum(1 for d in drawings if "s" in (d.get("type") or ""))
    glyph_sized = sum(1 for d in drawings if d["rect"].width < GLYPH_MAX_W and d["rect"].height < GLYPH_MAX_H)
    segments = curves = 0
    if text_len < MIN_TEXT_CHARS:  # pen strokes (handwriting) are curve segments
        for d in drawings:
            for item in d.get("items", ()):
                segments += 1
                curves += item[0] == "c"

    invisible_share = under_image_share = 0.0
    if text_len and image_coverage >= SEARCHABLE_IMAGE_SHARE:
        invisible_share, under_image_share = _old_ocr_layer(page, image_boxes)
    xfa_placeholder = text_len > 0 and is_xfa_placeholder(stripped) and has_xfa(doc)

    blocks = [b for b in page_text(page, "blocks") if b[6] == 0 and str(b[4]).strip()]
    avg_block_chars = (text_len / len(blocks)) if blocks else 0.0
    prose_blocks = [str(b[4]).strip() for b in blocks
                    if len(str(b[4]).strip()) >= PROSE_BLOCK_CHARS and len(str(b[4]).split()) >= 8]
    prose_chars = sum(len(t) for t in prose_blocks)
    prose_words = sum(len(t.split()) for t in prose_blocks)

    # Ruled tables (PyMuPDF), only when a modest number of lines exist
    table_boxes = []
    if 12 <= num_vectors <= 1800 and text_len >= 80:
        try:
            from .tables import find_pymupdf_tables  # here: tables imports nothing from the classifier

            table_boxes = [tuple(t.bbox) for t in find_pymupdf_tables(page).tables]
        except Exception:
            table_boxes = []
    table_area = sum(pymupdf.Rect(b).get_area() for b in table_boxes)
    text_area = 0.0
    for b in blocks:
        brect = pymupdf.Rect(b[:4])
        center = pymupdf.Point((brect.x0 + brect.x1) / 2, (brect.y0 + brect.y1) / 2)
        if not any(pymupdf.Rect(tb).contains(center) for tb in table_boxes):
            text_area += brect.get_area()
    table_share = table_area / (table_area + text_area) if table_area else 0.0

    diagram_count = 0
    if text_len >= MIN_TEXT_CHARS and MIN_DIAGRAM_PATHS <= num_vectors <= 6000:
        diagram_count = len(diagram_rects(page, drawings, table_boxes + image_boxes))

    return {
        "page_num": page_num,
        "width": round(rect.width, 1),
        "height": round(rect.height, 1),
        "is_oversized_sheet": is_oversized_sheet,
        "text_len": text_len,
        "text_sample": stripped[:600],
        "num_blocks": len(blocks),
        "avg_block_chars": round(avg_block_chars, 1),
        "prose_chars": prose_chars,
        "prose_words": prose_words,
        "num_images": len(image_boxes),
        "image_coverage": round(image_coverage, 3),
        "num_vectors": num_vectors,
        "fill_share": round(fill_only / num_vectors, 3) if num_vectors else 0.0,
        "stroke_share": round(stroked / num_vectors, 3) if num_vectors else 0.0,
        "glyph_share": round(glyph_sized / num_vectors, 3) if num_vectors else 0.0,
        "table_count": len(table_boxes),
        "table_share": round(table_share, 3),
        "diagram_count": diagram_count,
        "corruption": corruption,
        "curve_segments": curves,
        "curve_share": round(curves / segments, 3) if segments else 0.0,
        "invisible_share": round(invisible_share, 3),
        "under_image_share": round(under_image_share, 3),
        "xfa_placeholder": xfa_placeholder,
    }


def _ask_llm(prof: Dict[str, Any], llm: Any, choices: Dict[int, str]) -> Optional[str]:
    """Ask the local LLM (1 = text page, 2 = scanned page, 3 = technical drawing); None if unusable."""
    if llm is None or not llm.check_server():
        return None
    answer = llm.classify_text_and_layout(
        prof["text_sample"], prof["num_images"], prof["num_vectors"], table_count=prof["table_count"]
    )
    return choices.get(answer) if isinstance(answer, int) else None


def classify_page_from_profile(prof: Dict[str, Any], use_llm: bool = False, llm: Any = None) -> str:
    """Return the page type (one of PAGE_TYPES) for a profiled page."""
    text_len = prof["text_len"]
    n_vec = prof["num_vectors"]
    img_cov = prof["image_coverage"]
    oversized = prof["is_oversized_sheet"]
    prose = prof.get("prose_chars", 0)
    stroke_share = prof.get("stroke_share", 0.0)

    # 0. Pages whose text layer must not be used: a dynamic XFA placeholder, an older OCR layer
    if prof.get("xfa_placeholder"):
        return "xfa-form"
    if img_cov >= SEARCHABLE_IMAGE_SHARE and text_len > 0 and (
        max(prof.get("invisible_share", 0.0), prof.get("under_image_share", 0.0)) >= SEARCHABLE_TEXT_SHARE
    ):
        return "searchable-scan"

    # 1. A text layer whose font map is broken (CID codes, replacement glyphs) -> OCR
    if text_len > 40 and prof["corruption"]["needs_ocr_fallback"]:
        return "garbled"

    # 2. No usable text layer
    if text_len < MIN_TEXT_CHARS:
        if (
            n_vec >= OUTLINE_MIN_PATHS
            and prof.get("fill_share", 0.0) >= OUTLINE_MIN_SHARE
            and prof.get("glyph_share", 0.0) >= OUTLINE_MIN_SHARE
        ):
            return "outlined-text"  # letters drawn as filled shapes
        if (
            n_vec >= HANDWRITING_MIN_PATHS
            and stroke_share >= HANDWRITING_SHARE
            and prof.get("curve_segments", 0) >= HANDWRITING_MIN_CURVES
            and prof.get("curve_share", 0.0) >= HANDWRITING_SHARE
        ):
            return "handwriting"  # pen strokes: excluded
        if (oversized and n_vec >= DRAWING_MIN_PATHS_LARGE_SHEET) or n_vec >= DRAWING_MIN_PATHS:
            return "vector-drawing"
        if prof["num_images"] >= 1 or img_cov >= 0.25:
            return "scan"
        if n_vec >= 6:
            return "mixed-diagram"  # a vector picture without text: kept as an image
        return "text"

    # 3. A poster: a sheet larger than A3 that is mostly prose (before the drawing check)
    if (
        prof.get("width", 0) * prof.get("height", 0) > POSTER_MIN_AREA
        and prof.get("prose_words", 0) >= POSTER_MIN_WORDS
        and prose >= POSTER_PROSE_SHARE * text_len
    ):
        return "poster"

    # 3b. Complex technical drawing: many stroked paths and almost no running text
    if prose < DRAWING_MAX_PROSE and (
        (oversized and n_vec >= 400 and prof["avg_block_chars"] < 90)
        or (n_vec >= DRAWING_MIN_PATHS and stroke_share >= DRAWING_STROKE_SHARE and prof["avg_block_chars"] < 85)
    ):
        return "vector-drawing"
    # Grey zone: many stroked paths on a normal page; the default keeps the text (diagram)
    if use_llm and prose < DRAWING_MAX_PROSE and n_vec >= 800 and stroke_share >= DRAWING_STROKE_SHARE:
        choice = _ask_llm(prof, llm, {1: "mixed-diagram", 3: "vector-drawing"})
        if choice:
            return choice

    # 4. A big picture with little text: a scan with a stamp or caption, or a picture page
    if img_cov >= 0.5 and text_len < 300:
        if use_llm:
            choice = _ask_llm(prof, llm, {1: "mixed-raster", 2: "scan"})
            if choice:
                return choice
        if img_cov >= 0.8 and text_len < 150:
            return "scan"

    # 5. Pages with a text layer
    if prof.get("table_share", 0.0) >= TABLE_AREA_SHARE:
        return "table"
    if prof["num_images"] >= 1 and img_cov >= 0.03:
        return "mixed-raster"
    if prof.get("diagram_count", 0) >= 1:
        return "mixed-diagram"
    return "text"


def classify_page(pdf_path: str, page_num: int, use_llm: bool = False, llm: Any = None,
                  doc: Optional[pymupdf.Document] = None) -> str:
    """Return the page type of page `page_num` (0-based) of `pdf_path`."""
    owns_doc = doc is None
    active_doc = doc or pymupdf.open(pdf_path)
    try:
        prof = profile_page(active_doc, page_num)
        return classify_page_from_profile(prof, use_llm=use_llm, llm=llm)
    finally:
        if owns_doc:
            active_doc.close()


def inspect_document(doc: pymupdf.Document, max_pages: int = 0) -> Dict[str, Any]:
    """Page types and the signals behind them, for `inspect` and the MCP tool `inspect_pdf`
    (read-only, no LLM). `max_pages` = 0: all pages.

    Per page: the measured profile, the scan resolution (`dpi`, None without a page-size image),
    hidden-text spans, form fields, the reading direction ("", "rtl" or "vertical") and
    `actualtext` ("ignored" when empty /ActualText tags hide the drawn text, see `core.page_text`).
    Per document: saved versions, signature fields, XFA and the layout (document, slides, poster)."""
    from .extractors.lines import read_page
    from .forms import page_fields, signature_info, widget_boxes
    from .hidden import find_hidden
    from .layouts import SLIDE_KINDS, analyze
    from .scanprep import effective_dpi

    limit = len(doc) if max_pages <= 0 else min(len(doc), max_pages)
    profiles = [profile_page(doc, pno) for pno in range(limit)]
    types = [classify_page_from_profile(prof, use_llm=False) for prof in profiles]
    layout = analyze(doc, types)
    signatures, signed = signature_info(doc)
    pages = []
    for pno, (prof, ptype) in enumerate(zip(profiles, types)):
        page = doc[pno]
        page_layout = layout.pages.get(pno)
        text_layer = ptype in TEXT_LAYER_TYPES
        pages.append({
            "page": pno + 1,
            "type": "slide" if page_layout is not None and page_layout.kind in SLIDE_KINDS else ptype,
            "profile": prof,
            "dpi": effective_dpi(page),
            "hidden": len(find_hidden(page, skip_boxes=widget_boxes(page))) if text_layer else 0,
            "form_fields": len(page_fields(page)),
            "direction": read_page(page).direction if text_layer else "",
            "actualtext": "ignored" if actualtext_ignored(page) else "",
        })
    return {
        "pages_total": len(doc),
        "versions": max(1, int(getattr(doc, "version_count", 1) or 1)),
        "signature_fields": signatures,
        "signed_fields": signed,
        "xfa": has_xfa(doc),
        "layout": layout.kind,
        "pages": pages,
    }
