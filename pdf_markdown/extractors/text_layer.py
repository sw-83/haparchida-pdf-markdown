# SPDX-License-Identifier: AGPL-3.0-only
"""
Pages with a text layer: text, table, mixed-raster, mixed-diagram
-----------------------------------------------------------------
The text comes from the PDF itself (no OCR), block by block in the order the PDF
stores it, which keeps columns together. Tables, raster images and simple vector
diagrams are found, saved, and put back at their place in the reading order:

  - a table goes in as a Markdown table (plus CSV, see `tables.py`); its words
    are not repeated as running text;
  - a raster image goes in as a linked asset with its caption and, if wanted,
    the text OCR finds inside it;
  - a diagram goes in as a PNG of its area, and the text-layer lines inside it
    are listed under it instead of in the running text.

Tables and figures sit in the body as placeholders such as `[[TABLE p3-1]]`
until the end, so an optional LLM pass only ever sees the running text.

The lines are read by `lines.py`: hidden text (see `hidden.py`, listed apart
at the end of the page), the text drawn inside form fields (listed in the
"Form fields" section, see `forms.py`) and running headers and footers are
left out of the running text and of the coverage source; right-to-left and
vertical text is put in reading order; headings and footnotes are marked.

Slides and posters (see `layouts.py`). A poster's blocks are read in XY-cut
order (banners, then column by column), and a preview of the sheet is linked.
A slide page is written slide by slide ("### Slide N: <title>", bullets as
list items); on a notes page the text outside the slide goes under "#### Notes",
and on notes and handout pages no vector diagrams are cut out (the frames
and note lines would be taken for diagrams).
"""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

from .. import layouts as lay
from ..assets import register_asset
from ..core import clean_extracted_text, page_text
from ..figures import FIGURE_CAPTION_RE, collect_diagrams, collect_images
from ..flowchart import build as build_flowchart
from ..forms import widget_boxes
from ..hidden import find_hidden, hidden_keys
from ..ocr import ocr_figure_text, tesseract_available
from ..tables import extract_tables, find_aligned_tables, find_caption
from .common import PageContext, PageResult
from .lines import Block, Line, _union, read_page

Box = Tuple[float, float, float, float]


def _center_in(box: Sequence[float], area: Sequence[float], pad: float = 0.0) -> bool:
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    return (area[0] - pad) <= cx <= (area[2] + pad) and (area[1] - pad) <= cy <= (area[3] + pad)


def _x_overlap(a: Sequence[float], b: Sequence[float]) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > 1.0


def assemble(blocks: List[Tuple[Box, str]], elements: List[Tuple[Box, str]], prefer_after: bool = False) -> str:
    """Interleave text blocks (in reading order) with elements (tables, figures) by position.

    An element goes before the first block below it in the same column; if there
    is none, after the last block above it in that column. With `prefer_after`
    (blocks in XY-cut order, where the next block below may be in another column
    or a footer) the element goes after the last block above it first.
    """
    items = [(i, 0, 0.0, text) for i, (_bb, text) in enumerate(blocks)]
    for ebox, marker in elements:
        before = next(
            (i for i, (bb, _t) in enumerate(blocks) if _x_overlap(bb, ebox) and bb[1] >= ebox[3] - 2.0), None
        )
        after = None
        for i, (bb, _t) in enumerate(blocks):
            if _x_overlap(bb, ebox) and bb[3] <= ebox[1] + 2.0:
                after = i
        if before is not None and not (prefer_after and after is not None):
            items.append((before, -1, ebox[1], marker))
            continue
        items.append((after if after is not None else len(blocks), 1, ebox[1], marker))
    items.sort(key=lambda it: (it[0], it[1], it[2]))
    return "\n\n".join(it[3] for it in items if it[3].strip())


def _frame_of(box: Sequence[float], frames: Sequence[Box]) -> int:
    return next((k for k, f in enumerate(frames) if _center_in(box, f)), -1)


def _is_list_line(line: str) -> bool:
    return line.lstrip().startswith("- ")


def _slide_prose(blocks: List[Block], frame: Box, tables, diagrams, used, levels: Dict[float, int],
                 skip: set) -> List[Tuple[Box, str]]:
    """Text of the blocks of one slide frame in XY-cut order; bullets become list items, and
    neighbouring list blocks one list."""
    prose: List[Tuple[Box, str]] = []
    for i in lay.xy_order([b.bbox for b in blocks]):
        block = blocks[i]
        if block.bbox in used:
            continue
        texts: List[str] = []
        for line in block.lines:
            if id(line) in skip or any(_center_in(line.bbox, t.bbox, pad=1.0) for t in tables):
                continue
            target = next((d for d in diagrams if _center_in(line.bbox, d.bbox, pad=2.0)), None)
            if target is not None:
                target.text_inside.append(" ".join(clean_extracted_text(line.text).split()))
                target.text_boxes.append((line.bbox, target.text_inside[-1]))
                continue
            rest = lay.bullet(line.text)
            if rest is None:
                texts.append(" ".join(clean_extracted_text(line.text).split()))
            elif rest:
                texts.append("  " * levels.get(line.bbox[0], 0) + "- " + " ".join(clean_extracted_text(rest).split()))
        text = "\n".join(t for t in texts if t.strip())
        if not text:
            continue
        if prose and _is_list_line(prose[-1][1].splitlines()[-1]) and _is_list_line(text.splitlines()[0]):
            prose[-1] = (_union([prose[-1][0], block.bbox]), prose[-1][1] + "\n" + text)
        else:
            prose.append((block.bbox, text))
    return prose


def _slide_body(blocks: List[Block], layout, tables, diagrams, used, elements, body_size: float = 0.0) -> str:
    """The page written slide by slide (see the module text)."""
    frames = list(layout.frames)
    parts: Dict[int, List[Block]] = {}
    for block in blocks:  # a block that spans two frames is split between them
        groups: Dict[int, List[Line]] = {}
        for line in block.lines:
            groups.setdefault(_frame_of(line.bbox, frames), []).append(line)
        for k, lines in groups.items():
            parts.setdefault(k, []).append(Block(_union([ln.bbox for ln in lines]), lines, block.vertical))
    sections: List[str] = []
    for k in list(range(len(frames))) + [-1]:
        fblocks = parts.get(k, [])
        lines = [ln for b in fblocks for ln in b.lines]
        kept = {id(ln) for ln in lay.attach_bullets(lines)}  # a glyph set apart joins its text line
        skip = {id(ln) for ln in lines if id(ln) not in kept}
        frame = frames[k] if k >= 0 else None
        title = lay.slide_title([ln for ln in lines if id(ln) in kept], frame, body_size) if frame else []
        skip |= {id(ln) for ln in title}
        levels = lay.bullet_levels([ln.bbox[0] for ln in lines if id(ln) in kept and lay.bullet(ln.text)])
        prose = _slide_prose(fblocks, frame or (0, 0, 0, 0), tables, diagrams, used, levels, skip)
        body = assemble(prose, [(eb, m) for eb, m in elements if _frame_of(eb, frames) == k], prefer_after=True)
        if frame is not None:
            heading = f"### Slide {layout.first_slide + k}"
            if title:
                heading += ": " + " ".join(clean_extracted_text(" ".join(ln.text for ln in title)).split())
            sections.append(heading + ("\n\n" + body if body.strip() else ""))
        elif body.strip():
            sections.append(("#### Notes\n\n" if layout.kind == "notes" else "") + body)
    return "\n\n".join(sections)


def extract_page(ctx: PageContext) -> PageResult:
    doc, pno = ctx.doc, ctx.page_num
    page = doc[pno]
    result = PageResult(pno, ctx.page_type)
    want_image_text = ctx.options.image_text == "ocr" or (ctx.options.image_text == "auto" and tesseract_available())
    keep_png = want_image_text or ctx.options.describe_images
    layout = ctx.layout
    slides = layout is not None and layout.kind in lay.SLIDE_KINDS

    fields = widget_boxes(page)
    result.hidden = find_hidden(page, skip_boxes=fields)
    keys = hidden_keys(result.hidden)
    read = read_page(page, keys, drop=fields, structure=ctx.structure, headings=not slides)
    blocks = read.blocks
    caption_blocks = [(b.bbox, clean_extracted_text(" ".join(ln.text for ln in b.lines))) for b in blocks]

    # 1. Tables (pdfplumber for the default engine, PyMuPDF for alt)
    plumber_page = None
    if ctx.plumber_pdf is not None and pno < len(ctx.plumber_pdf.pages):
        plumber_page = ctx.plumber_pdf.pages[pno]
    try:
        tables = extract_tables(page, pno, plumber_page, blocks=caption_blocks, hidden=keys)
    finally:
        if plumber_page is not None and hasattr(plumber_page, "close"):
            plumber_page.close()  # free pdfplumber's per-page cache

    # 2. Raster images, then vector diagrams outside tables and images
    images = collect_images(doc, page, pno, ctx.output_dir, ctx.asset_prefix, keep_png=keep_png, exclude=fields)
    diagrams = [] if slides and layout.kind != "slide" else collect_diagrams(
        page,
        pno,
        ctx.output_dir,
        ctx.asset_prefix,
        exclude=[t.bbox for t in tables] + [f.bbox for f in images] + list(fields),
        start_index=len(images) + 1,
        keep_png=ctx.options.describe_images,
    )
    figures = images + diagrams

    # 2b. Tables drawn without lines, outside ruled tables, figures, form fields and hidden text
    around = [t.bbox for t in tables] + [f.bbox for f in figures if f.kind != "page-image"]
    tables += find_aligned_tables(
        page, pno, exclude=around + list(fields) + [h.bbox for h in result.hidden],
        blocks=[b for b in caption_blocks if b[0] not in {t.caption_bbox for t in tables}],
        start_index=len(tables) + 1, avoid=around, taken={t.index for t in tables},
    )

    # 3. Captions: each caption block is used once, by the nearest table or figure
    used = {t.caption_bbox for t in tables if t.caption_bbox}
    for fig in figures:
        if fig.kind == "page-image":
            continue
        free = [(bb, txt) for bb, txt in caption_blocks if bb not in used]
        fig.caption, fig.caption_bbox = find_caption(free, fig.bbox, FIGURE_CAPTION_RE, 30.0, 40.0, below_first=True)
        if fig.caption_bbox:
            used.add(fig.caption_bbox)

    # 4. Running text: drop lines inside tables (they are in the cells) and move
    #    lines inside diagrams under the diagram; caption blocks become headings/captions
    if layout is not None and not slides:  # a poster: XY-cut reading order
        blocks = [blocks[i] for i in lay.xy_order([b.bbox for b in blocks])]
    prose: List[Tuple[Box, str]] = []
    for block in blocks if not slides else []:
        if block.bbox in used:
            continue
        parts: List[str] = []
        kept: List[str] = []
        for line in block.lines:
            if any(_center_in(line.bbox, t.bbox, pad=1.0) for t in tables):
                continue
            target = next((d for d in diagrams if _center_in(line.bbox, d.bbox, pad=2.0)), None)
            if target is not None:
                target.text_inside.append(" ".join(clean_extracted_text(line.text).split()))
                target.text_boxes.append((line.bbox, target.text_inside[-1]))
                continue
            if line.heading:  # a heading is a paragraph of its own
                parts.append(clean_extracted_text("\n".join(kept)).strip())
                kept = []
                parts.append("#" * line.heading + " " + " ".join(clean_extracted_text(line.text).split()))
                continue
            kept.append(line.text)
        parts.append(clean_extracted_text("\n".join(kept)).strip())
        block_text = "\n\n".join(part for part in parts if part)
        if block_text:
            prose.append((block.bbox, block_text))

    # 5. Text inside raster images (OCR), only for real figures, not page backgrounds
    if want_image_text:
        for fig in images:
            if fig.kind == "image" and fig.png:
                fig.ocr_text = ocr_figure_text(fig.png)
            if not ctx.options.describe_images:
                fig.png = None

    elements = [(t.bbox, t.placeholder) for t in tables]
    elements += [(f.bbox, f.placeholder) for f in figures if f.kind != "page-image"]
    if slides:
        body_size = ctx.structure.body_size if ctx.structure is not None else 0.0
        result.body = _slide_body(blocks, layout, tables, diagrams, used, elements, body_size)
    else:
        result.body = assemble(prose, elements, prefer_after=layout is not None)
    for fig in diagrams:  # a diagram of boxes and connecting lines becomes a Mermaid flowchart
        fig.flow = build_flowchart(fig.paths, fig.text_boxes)
        fig.paths = []
    if layout is not None and layout.kind == "poster":
        name = register_asset(lay.preview_png(page), ctx.output_dir, f"{ctx.asset_prefix}_p{pno + 1}_preview.png")
        result.appendix.append(f"> [!note]- Poster preview (page {pno + 1})\n> ![Poster preview](assets/{name})")
    if read.footnotes:
        result.body = (result.body + "\n\n" if result.body.strip() else "") + "\n".join(read.footnotes)
    result.footnotes = len(read.footnotes)
    result.direction = read.direction
    result.tables = tables
    result.figures = figures
    for fig in figures:
        if fig.kind == "page-image":  # a full-page picture behind the text (e.g. a scan with a text layer)
            result.appendix.append(
                f"> [!note]- Page image (page {pno + 1})\n> ![Page image](assets/{fig.asset})"
            )
    if keys or fields or read.changed:  # the PDF text as read (without hidden, form-field and running text)
        source = "\n\n".join("\n".join(ln.text for ln in b.lines) for b in blocks)
        result.source_text = clean_extracted_text("\n\n".join([source] + read.footnotes))
    else:
        result.source_text = clean_extracted_text(page_text(page, "text"))
    if not result.body.strip() and not result.appendix:
        result.body = "*(No text on this page)*"
    return result
