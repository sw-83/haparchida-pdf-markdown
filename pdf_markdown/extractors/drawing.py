# SPDX-License-Identifier: AGPL-3.0-only
"""
Pages that are not converted
----------------------------
  vector-drawing  Technical drawings such as building plans, sections, CAD or
                  engineering sheets are out of scope. Their labels, dimensions,
                  title block and line work are not extracted, and no SVG is
                  written. Simple vector diagrams (flowcharts, charts) are not
                  affected: they are kept as images on `mixed-diagram` pages.
  handwriting     Pen strokes without a text layer. Handwriting and calligraphy
                  are excluded: they are not read.
  xfa-form        A dynamic XFA form. Its pages are built by Adobe Acrobat or
                  Reader when the file is opened; the page itself holds only a
                  placeholder message. The XFA form data is listed on page 1.

Each page gets a notice; drawings and handwriting also get a preview image. The
page numbers are listed in `not_converted_pages`, with the reason in the
summary and in the JSON record, so nothing is missing silently.
"""

from __future__ import annotations

from ..assets import register_asset
from ..figures import capped_dpi
from .common import PageContext, PageResult

PREVIEW_DPI = 110

OUT_OF_SCOPE_NOTICE = (
    "> [!NOTE] Complex vector drawing: not converted (out of scope)\n"
    "> This page is a technical drawing (for example a building plan or a CAD sheet). "
    "This tool does not convert such drawings: labels, dimensions, title block and line work "
    "are not extracted. A preview image is included. See \"Not converted, and why\" in the README."
)
HANDWRITING_NOTICE = (
    "> [!NOTE] Handwriting: not converted (excluded)\n"
    "> This page holds handwriting or hand-drawn strokes and no text layer. Handwriting and calligraphy "
    "are excluded from conversion: they are not read. A preview image is included. "
    "See \"Not converted, and why\" in the README."
)
XFA_NOTICE = (
    "> [!NOTE] Dynamic XFA form: not converted\n"
    "> This page is a dynamic XFA form. Its layout is built by Adobe Acrobat or Reader when the file is "
    "opened, so the page itself holds only a placeholder message. The form data stored in the file, if any, "
    "is listed under \"Form data (XFA)\" on page 1."
)
REASONS = {
    "vector-drawing": "complex vector drawing (out of scope)",
    "handwriting": "handwriting (excluded)",
    "xfa-form": "dynamic XFA form",
}
_NOTICES = {"vector-drawing": OUT_OF_SCOPE_NOTICE, "handwriting": HANDWRITING_NOTICE, "xfa-form": XFA_NOTICE}


def extract_page(ctx: PageContext) -> PageResult:
    page = ctx.doc[ctx.page_num]
    result = PageResult(ctx.page_num, ctx.page_type, out_of_scope=True, not_converted=REASONS[ctx.page_type])
    result.notices.append(_NOTICES[ctx.page_type])
    if ctx.page_type != "xfa-form":  # the XFA placeholder page shows nothing worth keeping
        png = page.get_pixmap(dpi=capped_dpi(page.rect, PREVIEW_DPI)).tobytes("png")
        name = register_asset(png, ctx.output_dir, f"{ctx.asset_prefix}_p{ctx.page_num + 1}_preview.png")
        result.appendix.append(f"![Preview of page {ctx.page_num + 1}](assets/{name})")
    return result
