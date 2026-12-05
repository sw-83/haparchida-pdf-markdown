# SPDX-License-Identifier: AGPL-3.0-only
"""
Pages without a usable text layer: scan, searchable-scan, outlined-text, garbled
---------------------------------------------------------------------------------
The page is rendered at 300 DPI and read by OCR (Tesseract, or EasyOCR with
`--engine alt` when installed). The mean word confidence is recorded, so pages
that OCR read badly can be found later (`ocr_low_confidence`, `audit`).

The page image is kept in a collapsed callout:
  - always for `scan` and `searchable-scan` pages (the scan itself may hold pictures, stamps or
    handwriting that OCR does not capture); the image embedded in the PDF is
    saved as it is, without re-rendering, when there is one;
  - for `outlined-text` and `garbled` pages only when OCR found little text or
    had a low confidence.

A `searchable-scan` page already has an older OCR text layer. That layer is
never used (it may be wrong, and it cannot be checked); the page is read by OCR
again and a notice says so. A page that OCR reads very badly (confidence below
40) gets a notice that it may hold handwriting, which is not supported.

With a local LLM, `correction.py` can later fix OCR errors (checked: every
number, date and unit must stay the same).
Before OCR the page is prepared (see `scanprep.py`): a scan below 150 dpi is
not converted (the page image is kept and the reason written); 150 to 299 dpi
gets a low-resolution warning; the page is turned upright (orientation
detection), straightened (up to 5 degrees), read in tiles when it is very
large, and read with the language pack of its script or language.

Outlined and garbled pages are drawn from the PDF's own glyphs, so their OCR is
pooled in a glyph dictionary (see `glyphs.py`): outlined words are respelled by
the reading most copies of a glyph got, and a garbled text layer is decoded
when the dictionary knows at least 90 % of its glyphs and agrees with the OCR.
"""

from __future__ import annotations

from ..assets import register_asset
from ..figures import collect_images
from ..glyphs import decode_garbled, fix_outlined
from ..scanprep import GOOD_DPI, MIN_DPI, OCR_DPI, effective_dpi, read_page
from .common import PageContext, PageResult

LOW_CONFIDENCE = 70.0
VERY_LOW_CONFIDENCE = 40.0
SHORT_TEXT = 50
SEARCHABLE_NOTICE = (
    "> [!NOTE] Searchable scan: older OCR layer not used\n"
    "> This page is a scan with an older OCR text layer. The old layer was not used; the page was read by OCR again."
)
TOO_COARSE_NOTICE = (
    "> [!WARNING] Resolution too low: not converted ({dpi} dpi)\n"
    "> This scan has {dpi} dpi. Below {min_dpi} dpi OCR is not reliable, so the page was not converted. "
    "Scan it again at {good_dpi} dpi (more for small print); the page image is kept below."
)
DECODED_NOTICE = (
    "> [!NOTE] Broken font map decoded\n"
    "> The text layer of this page has a broken font map. Its glyphs were decoded with a dictionary built "
    "from OCR ({share:.0%} of the glyphs known) and checked against the OCR text."
)
LOW_RESOLUTION_NOTICE = (
    "> [!WARNING] Low resolution ({dpi} dpi)\n"
    "> This scan has {dpi} dpi; {good_dpi} dpi is recommended. OCR may misread small print. "
    "Check the text against the page image."
)


def _page_image(ctx: PageContext, page, conf: str = "") -> str:
    doc, pno = ctx.doc, ctx.page_num
    images = [f for f in collect_images(doc, page, pno, ctx.output_dir, ctx.asset_prefix) if f.kind == "page-image"]
    if images:
        names = [f.asset for f in images]
    else:
        preview = page.get_pixmap(dpi=150).tobytes("png")
        names = [register_asset(preview, ctx.output_dir, f"{ctx.asset_prefix}_p{pno + 1}_page.png")]
    links = "\n".join(f"> ![Page {pno + 1}](assets/{name})" for name in names)
    return f"> [!note]- Page image (page {pno + 1}{conf})\n{links}"


def extract_page(ctx: PageContext) -> PageResult:
    doc, pno = ctx.doc, ctx.page_num
    page = doc[pno]
    result = PageResult(pno, ctx.page_type)
    scanned = ctx.page_type in ("scan", "searchable-scan")

    if scanned:
        result.dpi = effective_dpi(page)
    if result.dpi is not None and result.dpi < MIN_DPI:
        result.out_of_scope = True
        result.not_converted = f"resolution below {MIN_DPI} dpi"
        result.notices.append(TOO_COARSE_NOTICE.format(dpi=result.dpi, min_dpi=MIN_DPI, good_dpi=GOOD_DPI))
        result.appendix.append(_page_image(ctx, page))
        return result
    if result.dpi is not None and result.dpi < GOOD_DPI:
        result.low_resolution = True
        result.notices.append(LOW_RESOLUTION_NOTICE.format(dpi=result.dpi, good_dpi=GOOD_DPI))

    reading = read_page(page, engine=ctx.options.engine, state=ctx.state, scanned=scanned)
    ocr = reading.ocr
    decoded = None
    glyph_info = {}
    if reading.image is not None and ctx.page_type == "outlined-text":
        ocr, glyph_info = fix_outlined(page, ocr, OCR_DPI / 72, ctx.state)
    elif reading.image is not None and ctx.page_type == "garbled":
        decoded = decode_garbled(page, ocr, reading.image, OCR_DPI / 72, ctx.state)
    result.ocr_confidence = ocr.confidence
    result.ocr_lang = reading.lang
    result.ocr_prep = {k: v for k, v in {
        "turned": reading.rotation or None,
        "deskewed": [a for a in reading.skew if a] or None,
        "tiles": reading.tiles if reading.tiles > 1 else None,
        "glyph_dictionary": glyph_info or None,
        "decoded": decoded[1] if decoded else None,
    }.items() if v}
    if ctx.page_type == "searchable-scan":
        result.notices.append(SEARCHABLE_NOTICE)
    if ocr.usable and ocr.confidence is not None and ocr.confidence < VERY_LOW_CONFIDENCE:
        result.notices.append(
            f"> [!WARNING] Very low OCR confidence ({ocr.confidence:.0f})\n"
            "> This page may hold handwriting, which is not supported, or a scan of very poor quality. "
            "Check the text against the page image."
        )
    if decoded:
        result.notices.append(DECODED_NOTICE.format(share=decoded[1]))
        result.body = decoded[0]
    elif ocr.error:
        result.body = ocr.error
        result.ocr_error = True
    else:
        result.body = ocr.text or "*(OCR found no text on this page)*"

    weak = (not ocr.usable) or len(ocr.text) < SHORT_TEXT or (ocr.confidence or 0.0) < LOW_CONFIDENCE
    if scanned or weak:
        conf = f", OCR confidence {ocr.confidence:.0f}" if ocr.confidence is not None else ""
        result.appendix.append(_page_image(ctx, page, conf))
    return result
