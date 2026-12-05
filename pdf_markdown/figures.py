# SPDX-License-Identifier: AGPL-3.0-only
"""
Figures: raster images and simple vector diagrams
-------------------------------------------------
Raster images (photos, scanned figures, screenshots) are saved as they are
embedded in the PDF: JPEG and PNG unchanged, images with a transparency mask
as PNG with alpha, CMYK converted to RGB. Byte-identical images are stored once.

Simple vector diagrams (flowcharts, bar charts, schemes) are found as clusters
of vector paths and saved as a PNG of that area. The text inside a diagram is
kept as a collapsed list under the image, so it stays searchable. A flowchart
(boxes with text joined by lines) is also written as Mermaid code under the
image, in place of that list (see `flowchart.py`). Complex vector drawings such
as building plans are out of scope (see `extractors/drawing.py`).

Each figure gets a caption ("Figure 2: ...") when one sits right above or below
it, and optionally the text that OCR finds inside a raster image.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymupdf

from .assets import register_asset
from .core import cited_line

Box = Tuple[float, float, float, float]

FIGURE_CAPTION_RE = re.compile(
    r"^\s*(?:figure|fig\.|abbildung|abb\.|bild|image|photo|chart|diagram|scheme|plate)\s*[A-Z]?[\dIVX]+",
    re.IGNORECASE,
)
MIN_IMAGE_PX = 40  # smaller images are icons or decoration
MIN_IMAGE_PT = 24
PAGE_IMAGE_SHARE = 0.8  # an image this large is the page background (scan with text layer)
MIN_DIAGRAM_W, MIN_DIAGRAM_H = 60.0, 40.0
MIN_DIAGRAM_PATHS = 6
DIAGRAM_DPI = 150
MAX_RENDER_PX = 2400


@dataclass
class Figure:
    page: int  # 0-based
    index: int
    kind: str  # "image", "page-image" or "diagram"
    bbox: Box
    asset: str = ""
    caption: str = ""
    caption_bbox: Optional[Box] = None
    text_inside: List[str] = field(default_factory=list)  # text-layer lines inside a diagram
    text_boxes: List[Tuple[Box, str]] = field(default_factory=list, repr=False)  # the same lines with their boxes
    paths: List[Dict[str, Any]] = field(default_factory=list, repr=False)  # vector paths of a diagram (until read)
    flow: Any = None  # flowchart.Flow when the diagram is a flowchart
    ocr_text: str = ""  # text read by OCR inside a raster image
    description: str = ""  # optional checked description from a local vision model
    png: Optional[bytes] = field(default=None, repr=False)  # image bytes (PNG or JPEG), kept only for OCR or a description
    cited_on: List[int] = field(default_factory=list)  # 1-based pages whose text names this figure

    @property
    def item_id(self) -> str:
        """Stable ID and Obsidian block ID, e.g. p3-f2."""
        return f"p{self.page + 1}-f{self.index}"

    @property
    def label(self) -> str:
        return f"{self.page + 1}.{self.index}"

    @property
    def name(self) -> str:
        """'Figure 3' as the caption names it, else 'figure <page>.<n>'."""
        m = FIGURE_CAPTION_RE.match(self.caption or "")
        return " ".join(m.group(0).split()) if m else f"figure {self.label}"

    @property
    def placeholder(self) -> str:
        return f"[[FIGURE p{self.page + 1}-{self.index}]]"


def _overlap_share(a: pymupdf.Rect, b: pymupdf.Rect) -> float:
    inter = a & b
    return 0.0 if inter.is_empty else inter.get_area() / max(a.get_area(), 1e-6)


def capped_dpi(rect: pymupdf.Rect, dpi: int) -> int:
    longest_pt = max(rect.width, rect.height, 1.0)
    return max(36, min(dpi, int(MAX_RENDER_PX * 72 / longest_pt)))


def _image_bytes(doc: pymupdf.Document, xref: int) -> Tuple[bytes, str]:
    """The image as stored (JPEG/PNG) when possible, else converted to PNG (alpha kept, CMYK to RGB)."""
    info = doc.extract_image(xref) or {}
    smask = info.get("smask") or 0
    if info.get("image") and not smask and info.get("ext") in ("png", "jpeg", "jpg") and info.get("colorspace") in (1, 3):
        return info["image"], ("jpg" if info["ext"] == "jpeg" else info["ext"])
    pix = pymupdf.Pixmap(doc, xref)
    if pix.colorspace and pix.colorspace.n >= 4:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if smask:
        try:
            pix = pymupdf.Pixmap(pix, pymupdf.Pixmap(doc, smask))
        except Exception:
            pass  # keep the image without its mask
    return pix.tobytes("png"), "png"


def collect_images(
    doc: pymupdf.Document,
    page: pymupdf.Page,
    page_num: int,
    output_dir: str,
    asset_prefix: str,
    start_index: int = 1,
    keep_png: bool = False,
    exclude: Sequence[Box] = (),
) -> List[Figure]:
    """Raster images on the page, saved to `assets/` and ordered top to bottom.

    Images whose centre lies in a box of `exclude` (form fields, e.g. a signature image) are skipped."""
    page_rect = page.rect
    skip = [pymupdf.Rect(b) for b in exclude]
    page_area = max(page_rect.get_area(), 1.0)
    figures: List[Figure] = []
    seen: List[Tuple[int, Tuple[float, ...]]] = []
    infos = sorted(page.get_image_info(xrefs=True), key=lambda i: (i["bbox"][1], i["bbox"][0]))
    for info in infos:
        rect = pymupdf.Rect(info["bbox"]) & page_rect
        if rect.is_empty or rect.width < MIN_IMAGE_PT or rect.height < MIN_IMAGE_PT:
            continue
        if info.get("width", 0) < MIN_IMAGE_PX or info.get("height", 0) < MIN_IMAGE_PX:
            continue
        if any(b.contains((rect.tl + rect.br) / 2) for b in skip):
            continue
        xref = info.get("xref", 0)
        key = (xref, tuple(round(v) for v in rect))
        if key in seen:
            continue
        seen.append(key)
        try:
            if xref:
                data, ext = _image_bytes(doc, xref)
            else:  # inline image: render its area
                data, ext = page.get_pixmap(clip=rect, dpi=capped_dpi(rect, DIAGRAM_DPI)).tobytes("png"), "png"
        except Exception:
            continue
        index = start_index + len(figures)
        kind = "page-image" if rect.get_area() >= PAGE_IMAGE_SHARE * page_area else "image"
        name = register_asset(data, output_dir, f"{asset_prefix}_p{page_num + 1}_img{index}.{ext}")
        figures.append(
            Figure(page_num, index, kind, tuple(rect), asset=name, png=data if keep_png else None)
        )
    return figures


def diagram_rects(page: pymupdf.Page, drawings: list, exclude: Sequence[Box]) -> List[pymupdf.Rect]:
    """Areas of the page where vector paths form a diagram (not table rules or image frames)."""
    if len(drawings) < MIN_DIAGRAM_PATHS:
        return []
    try:
        clusters = page.cluster_drawings(drawings=drawings)
    except Exception:
        return []
    page_rect = page.rect
    excluded = [pymupdf.Rect(b) for b in exclude]
    centers = [pymupdf.Point((d["rect"].x0 + d["rect"].x1) / 2, (d["rect"].y0 + d["rect"].y1) / 2) for d in drawings]
    found: List[pymupdf.Rect] = []
    for rect in sorted(clusters, key=lambda r: (r.y0, r.x0)):
        rect = pymupdf.Rect(rect) & page_rect
        if rect.is_empty or rect.width < MIN_DIAGRAM_W or rect.height < MIN_DIAGRAM_H:
            continue
        if any(_overlap_share(rect, ex) > 0.5 or _overlap_share(ex, rect) > 0.5 for ex in excluded):
            continue  # table rules or a frame around a raster image
        if sum(1 for c in centers if (rect + (-0.5, -0.5, 0.5, 0.5)).contains(c)) < MIN_DIAGRAM_PATHS:
            continue  # a single box or rule, not a diagram
        found.append(rect)
    return found


def collect_diagrams(
    page: pymupdf.Page,
    page_num: int,
    output_dir: str,
    asset_prefix: str,
    exclude: Sequence[Box],
    start_index: int = 1,
    keep_png: bool = False,
) -> List[Figure]:
    """Simple vector diagrams on the page, saved as PNG of their area."""
    try:
        drawings = page.get_drawings()
    except Exception:
        return []
    figures: List[Figure] = []
    for rect in diagram_rects(page, drawings, exclude):
        clip = (rect + (-6, -6, 6, 6)) & page.rect
        try:
            data = page.get_pixmap(clip=clip, dpi=capped_dpi(clip, DIAGRAM_DPI)).tobytes("png")
        except Exception:
            continue
        index = start_index + len(figures)
        name = register_asset(data, output_dir, f"{asset_prefix}_p{page_num + 1}_diagram{index}.png")
        area = rect + (-1, -1, 1, 1)
        paths = [d for d in drawings if area.contains(d["rect"]) or area.contains(
            pymupdf.Point((d["rect"].x0 + d["rect"].x1) / 2, (d["rect"].y0 + d["rect"].y1) / 2))]
        figures.append(Figure(page_num, index, "diagram", tuple(rect), asset=name, png=data if keep_png else None,
                              paths=paths))
    return figures


def render_figure(fig: Figure) -> str:
    """Markdown for one figure: image, caption, text found inside, description."""
    alt = fig.caption or ("Page image" if fig.kind == "page-image" else f"Figure {fig.label}")
    alt = alt.replace("[", "(").replace("]", ")")
    block_id = "" if fig.kind == "page-image" else f" ^{fig.item_id}"
    parts = [f"![{alt}](assets/{fig.asset}){block_id}"]
    if fig.caption:
        parts.append(f"*{fig.caption}*")
    if fig.cited_on:
        parts.append(cited_line(fig.cited_on))
    if fig.flow is not None:
        parts.append(f"*Flowchart read from the vector drawing:*\n\n```mermaid\n{fig.flow.mermaid()}\n```")
    elif fig.text_inside:
        parts.append(f"> [!note]- Text in {fig.name}\n" + "\n".join(f"> {line}" for line in fig.text_inside))
    if fig.ocr_text:
        lines = [ln for ln in fig.ocr_text.splitlines() if ln.strip()]
        parts.append(f"> [!note]- Text in {fig.name} (OCR)\n" + "\n".join(f"> {line}" for line in lines))
    if fig.description:
        parts.append(fig.description)
    return "\n\n".join(parts)
