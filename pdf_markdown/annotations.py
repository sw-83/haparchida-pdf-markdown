# SPDX-License-Identifier: AGPL-3.0-only
"""
PDF annotations: comments, markings, highlights
-----------------------------------------------
Reads every annotation a person made in a PDF viewer and keeps it with the text:

  - text markup: Highlight, Underline, Squiggly, StrikeOut (the marked passage is
    recovered from the words under the marking, or by OCR on scanned pages);
  - notes and text: Text (sticky note), FreeText, Caret (insertion mark);
  - drawings: Ink (freehand), Square, Circle, Line, Polygon, PolyLine; a cropped
    image of the marked area is saved, plus the words under it;
  - Stamp, Redact (a redaction mark that was not applied), FileAttachment.

Each annotation keeps its author, creation and modification date, colour
(hex and a colour name), subject, review state and its reply thread.
Structural entries (links, form fields, pop-up windows, print marks) are left out.

In the note, marked passages are shown in place (`==highlight==`, `~~strike~~`,
`<u>underline</u>`) with a footnote holding the comment and replies. Annotations
without a passage, and passages that could not be found in the text, are listed
at the end of their page. All annotations also go into a separate note.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pymupdf
from PIL import Image

from .assets import register_asset
from .core import clean_extracted_text, configure_tesseract, dump_frontmatter, get_ocr_lang, page_text, sanitize_doc_stem, write_if_changed

IGNORED_ANNOT_SUBTYPES = {
    "Link", "Widget", "Popup", "Watermark", "TrapNet", "PrinterMark", "3D", "Movie", "Sound",
    "Screen", "RichMedia", "Projection",
}
TEXT_MARKUP_SUBTYPES = {"Highlight", "Underline", "Squiggly", "StrikeOut"}
SHAPE_SUBTYPES = {"Ink", "Square", "Circle", "Line", "Polygon", "PolyLine"}
CROP_SUBTYPES = SHAPE_SUBTYPES | {"Stamp"}
INLINE_STYLE = {"Highlight": ("==", "=="), "StrikeOut": ("~~", "~~"), "Underline": ("<u>", "</u>"), "Squiggly": ("<u>", "</u>")}
SUBTYPE_LABEL = {
    "Text": "Note", "FreeText": "Text box", "StrikeOut": "Strike-out", "PolyLine": "Polyline",
    "FileAttachment": "Attachment", "Redact": "Redaction mark", "Caret": "Insertion mark",
}

_COLOUR_NAMES = {
    "yellow": (1.0, 0.92, 0.2), "orange": (1.0, 0.6, 0.1), "red": (0.9, 0.12, 0.12), "pink": (1.0, 0.55, 0.78),
    "purple": (0.6, 0.3, 0.8), "blue": (0.2, 0.42, 1.0), "cyan": (0.3, 0.85, 0.95), "green": (0.3, 0.82, 0.3),
    "grey": (0.6, 0.6, 0.6), "black": (0.0, 0.0, 0.0), "white": (1.0, 1.0, 1.0),
}
_PDF_DATE_RE = re.compile(r"D?:?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?")


@dataclass
class Annotation:
    page: int  # 0-based
    xref: int
    subtype: str
    author: str = ""
    created: str = ""
    modified: str = ""
    subject: str = ""
    name: str = ""  # stamp or icon name
    state: str = ""  # review state of a reply (Accepted, Rejected, ...)
    comment: str = ""
    quote: str = ""  # the marked passage (text markup)
    context: str = ""  # words under or near the annotation (no passage)
    colour_hex: str = ""
    colour_name: str = ""
    bbox: Tuple[float, float, float, float] = (0, 0, 0, 0)
    image: str = ""  # cropped image of the marked area (assets/)
    attachment: Dict[str, Any] = field(default_factory=dict)
    replies: List["Annotation"] = field(default_factory=list)
    ref: str = ""  # footnote / list id, e.g. p3-1
    placed: bool = False

    @property
    def label(self) -> str:
        return SUBTYPE_LABEL.get(self.subtype, self.subtype)


# -- Reading ---------------------------------------------------------------------
def pdf_date(raw: str) -> str:
    """'D:20260115103000+01'00'' -> '2026-01-15 10:30' (date only when there is no time)."""
    m = _PDF_DATE_RE.match((raw or "").strip())
    if not m or not m.group(1):
        return ""
    y, mo, d, h, mi = m.groups()
    text = f"{y}-{mo or '01'}-{d or '01'}"
    return f"{text} {h}:{mi or '00'}" if h else text


def colour_of(annot: pymupdf.Annot) -> Tuple[str, str]:
    """(hex, nearest colour name) of the annotation's stroke or fill colour."""
    colours = annot.colors or {}
    rgb = colours.get("stroke") or colours.get("fill") or []
    if len(rgb) == 1:
        rgb = [rgb[0]] * 3
    if len(rgb) == 4:  # CMYK
        c, m, y, k = rgb
        rgb = [(1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)]
    if len(rgb) != 3:
        return "", ""
    hex_code = "#" + "".join(f"{max(0, min(255, round(v * 255))):02X}" for v in rgb)
    name = min(_COLOUR_NAMES, key=lambda n: sum((a - b) ** 2 for a, b in zip(rgb, _COLOUR_NAMES[n])))
    return hex_code, name


def _quads_from_annot(annot: pymupdf.Annot) -> List[pymupdf.Rect]:
    """Turn annot.vertices (4 points per quad) into rectangles; fall back to annot.rect."""
    verts = getattr(annot, "vertices", None)
    rects: List[pymupdf.Rect] = []
    if verts and len(verts) >= 4 and annot.type[1] in TEXT_MARKUP_SUBTYPES:
        for i in range(0, len(verts) - 3, 4):
            pts = verts[i : i + 4]
            xs = [p[0] if isinstance(p, (tuple, list)) else p.x for p in pts]
            ys = [p[1] if isinstance(p, (tuple, list)) else p.y for p in pts]
            rects.append(pymupdf.Rect(min(xs), min(ys), max(xs), max(ys)))
    if not rects and annot.rect:
        rects.append(pymupdf.Rect(annot.rect))
    return rects


def _ocr_area(page: pymupdf.Page, rect: pymupdf.Rect) -> str:
    if not configure_tesseract() or rect.get_area() <= 25:
        return ""
    try:
        import pytesseract

        clip = (rect + (-4, -3, 4, 3)) & page.rect
        img = Image.open(io.BytesIO(page.get_pixmap(clip=clip, dpi=300).tobytes("png")))
        return clean_extracted_text(" ".join(pytesseract.image_to_string(img, lang=get_ocr_lang()).split())).strip()
    except Exception:
        return ""


def _recover_marked_text(page: pymupdf.Page, annot: pymupdf.Annot, page_words: list) -> str:
    """The passage under a text-markup annotation, in reading order."""
    quad_rects = _quads_from_annot(annot)
    if not quad_rects:
        return ""
    if page_words:
        selected, seen_ids = [], set()
        for qr in quad_rects:
            # Narrow the box around the quad's centre line so neighbouring lines are not pulled in
            cy = (qr.y0 + qr.y1) / 2.0
            half_h = max(1.5, qr.height * 0.35)
            probe = pymupdf.Rect(qr.x0 - 1.5, cy - half_h, qr.x1 + 1.5, cy + half_h)
            for idx, w in enumerate(page_words):
                if idx not in seen_ids and pymupdf.Rect(w[:4]).intersects(probe):
                    seen_ids.add(idx)
                    selected.append((w[5], w[6], w[7], w[4]))
        if selected:
            selected.sort()
            return clean_extracted_text(" ".join(item[3] for item in selected)).strip()
        fallback = page.get_textbox(annot.rect + (-1, -1, 1, 1))
        if fallback and fallback.strip():
            return clean_extracted_text(" ".join(fallback.split())).strip()
    return _ocr_area(page, annot.rect)  # scanned page without a text layer


def _context(page: pymupdf.Page, rect: pymupdf.Rect, page_words: list, limit: int = 80) -> str:
    """Whole words under the annotation, else the words of the nearest line around it."""
    for pad in ((-1, -1, 1, 1), (-60, -14, 60, 14)):
        probe = (rect + pad) & page.rect
        hits = sorted((w[5], w[6], w[7], w[4]) for w in page_words if pymupdf.Rect(w[:4]).intersects(probe))
        if hits:
            text = " ".join(h[3] for h in hits)
            return text[:limit] + ("…" if len(text) > limit else "")
    return ""


def _state(doc: pymupdf.Document, xref: int) -> str:
    try:
        kind, value = doc.xref_get_key(xref, "State")
        return value.lstrip("/").strip("()") if kind in ("name", "string") else ""
    except Exception:
        return ""


def _safe_file_name(name: str) -> str:
    stem, dot, ext = (name or "attachment").rpartition(".")
    if not dot:
        stem, ext = ext, ""
    clean = sanitize_doc_stem(stem)[:80] or "attachment"
    clean_ext = re.sub(r"[^A-Za-z0-9]", "", ext)[:10]
    return f"{clean}.{clean_ext}" if clean_ext else clean


def collect_annotations(
    doc: pymupdf.Document,
    output_dir: str | Path,
    asset_prefix: str,
    save_attachments: bool = False,
) -> Dict[int, List[Annotation]]:
    """User annotations per page (0-based), replies nested under the annotation they answer."""
    by_page: Dict[int, List[Annotation]] = {}
    output_dir = str(output_dir)
    for pno in range(len(doc)):
        page = doc[pno]
        raw = list(page.annots() or [])
        if not raw:
            continue
        page_words: Optional[list] = None
        items: Dict[int, Annotation] = {}
        parents: Dict[int, int] = {}
        order: List[int] = []
        for annot in raw:
            subtype = annot.type[1] if annot.type and len(annot.type) > 1 else "Unknown"
            if subtype in IGNORED_ANNOT_SUBTYPES:
                continue
            info = annot.info or {}
            item = Annotation(
                page=pno,
                xref=annot.xref,
                subtype=subtype,
                author=(info.get("title") or "").strip(),
                created=pdf_date(info.get("creationDate") or ""),
                modified=pdf_date(info.get("modDate") or ""),
                subject=(info.get("subject") or "").strip(),
                name=(info.get("name") or "").strip(),
                state=_state(doc, annot.xref),
                comment=clean_extracted_text((info.get("content") or "").strip()).strip(),
                bbox=tuple(round(v, 1) for v in annot.rect),
            )
            item.colour_hex, item.colour_name = colour_of(annot)
            if page_words is None:
                page_words = page_text(page, "words")
            if subtype in TEXT_MARKUP_SUBTYPES:
                item.quote = _recover_marked_text(page, annot, page_words)
            elif subtype != "FreeText":
                item.context = _context(page, annot.rect, page_words)
            if subtype in CROP_SUBTYPES and annot.rect.get_area() > 4:
                try:
                    clip = (annot.rect + (-6, -6, 6, 6)) & page.rect
                    png = page.get_pixmap(clip=clip, dpi=120).tobytes("png")
                    item.image = register_asset(png, output_dir, f"{asset_prefix}_p{pno + 1}_annot{len(order) + 1}.png")
                except Exception:
                    pass
            if subtype == "FileAttachment":
                item.attachment = _attachment(annot, output_dir, asset_prefix, pno, save_attachments)
            if subtype == "Stamp" and item.comment == item.name:
                item.comment = ""  # the stamp text repeats its name
            items[annot.xref] = item
            order.append(annot.xref)
            irt = getattr(annot, "irt_xref", 0) or 0
            if irt:
                parents[annot.xref] = irt

        top: List[Annotation] = []
        for xref in order:
            parent = parents.get(xref)
            if parent in items:
                items[parent].replies.append(items[xref])
            else:
                top.append(items[xref])
        for n, item in enumerate(top, 1):
            item.ref = f"p{pno + 1}-{n}"
        if top:
            by_page[pno] = top
    return by_page


def _attachment(annot: pymupdf.Annot, output_dir: str, asset_prefix: str, pno: int, save: bool) -> Dict[str, Any]:
    try:
        meta = annot.file_info or {}
    except Exception:
        meta = {}
    info = {"name": meta.get("filename") or "attachment", "size": meta.get("size") or meta.get("length") or 0,
            "description": meta.get("description") or "", "saved_as": ""}
    if save:
        try:
            data = annot.get_file()
            folder = Path(output_dir) / "attachments"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{asset_prefix}_p{pno + 1}_{_safe_file_name(info['name'])}"
            target.write_bytes(data)
            info["saved_as"] = f"attachments/{target.name}"
        except Exception:
            pass
    return info


# -- Writing -----------------------------------------------------------------------
def _meta(item: Annotation) -> str:
    bits = [f"**{item.label}**"]
    if item.colour_name:
        bits.append(f"{item.colour_name} `{item.colour_hex}`")
    if item.author:
        bits.append(item.author)
    if item.created or item.modified:
        bits.append(item.created or item.modified)
    if item.name and item.subtype == "Stamp":
        bits.append(f"“{item.name}”")
    if item.state:
        bits.append(f"state: {item.state}")
    return " · ".join(bits)


def _reply_line(reply: Annotation) -> str:
    who = " · ".join(b for b in (reply.author, reply.created or reply.modified, f"state: {reply.state}" if reply.state else "") if b)
    return f"↳ Reply ({who}): {reply.comment}" if reply.comment else f"↳ Reply ({who})"


def _attachment_text(att: Dict[str, Any]) -> str:
    size = f", {att['size']} bytes" if att.get("size") else ""
    desc = f" — {att['description']}" if att.get("description") else ""
    if att.get("saved_as"):
        return f"[{att['name']}]({att['saved_as']}){size}{desc}"
    return f"`{att['name']}`{size}{desc} (not saved; use `--save-attachments`)"


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def footnote(item: Annotation) -> str:
    parts = [_meta(item)]
    if item.comment:
        parts.append(_one_line(item.comment))
    parts += [_one_line(_reply_line(r)) for r in item.replies]
    return f"[^{item.ref}]: " + " — ".join(parts)


def _phrase_pattern(quote: str) -> Optional[re.Pattern]:
    """Regex for the quote in the page text: any whitespace between words (a new paragraph
    may start with a heading mark, as in LLM-corrected pages), and words may be split by a
    hyphen at a line end."""
    words = quote.split()
    if not words:
        return None
    soft = r"(?:-[ \t]*\n[ \t]*)?"
    parts = [soft.join(re.escape(ch) for ch in w) for w in words]
    try:
        return re.compile(r"(?:\s*\n[ \t]*#{1,6}[ \t]+|\s+)".join(parts))
    except re.error:
        return None


_LINE_END_HYPHEN = re.compile(r"-[ \t]*\n[ \t]*")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n\s*")
_HEADING_PREFIX = re.compile(r"#{1,6} ")
# Lines that are Markdown structure (table row, callout, image, placeholder, code, HTML, list item):
# a mark that runs into one of them would break it, so such a passage is not marked in the text.
_STRUCTURE_LINE = re.compile(r"\s*(?:[|>!<`]|\[\[|[-*+] |\d+[.)] )")
_LINE_NUMBER = re.compile(r"\d{1,4}")


def _marked_passage(found: str, left: str, right: str, ref: str, join_hyphens: bool) -> Optional[str]:
    """`found` with marks around each paragraph piece and the footnote reference after the
    last one; None when the passage runs into a table, callout, list or similar block."""
    pieces = _PARAGRAPH_BREAK.split(found)
    out: List[str] = []
    last = -1
    for i, piece in enumerate(pieces):
        lines = piece.split("\n")
        if any(_STRUCTURE_LINE.match(line) for line in (lines if i else lines[1:])):
            return None
        prefix = ""
        heading = _HEADING_PREFIX.match(piece) if i else None
        if heading:
            prefix, piece = heading.group(0), piece[heading.end():]
        text = " ".join(_LINE_END_HYPHEN.sub("" if join_hyphens else "-", piece).split())
        if not text or (len(pieces) > 1 and _LINE_NUMBER.fullmatch(text)):
            out.append(prefix + text)  # empty, or a margin line number of a line-numbered manuscript
            continue
        out.append(f"{prefix}{left}{text}{right}")
        last = len(out) - 1
    if last < 0:
        return None
    out[last] += f"[^{ref}]"
    return "\n\n".join(out)


def _find_quote(body: str, quote: str) -> Tuple[Optional[re.Match], str]:
    """The quote in `body`; else the quote without margin line numbers at its start or end
    (a line-numbered manuscript: the highlight box takes in the number of its last line)."""
    words = quote.split()
    candidates = [quote]
    while words and _LINE_NUMBER.fullmatch(words[-1]):
        words.pop()
    while words and _LINE_NUMBER.fullmatch(words[0]):
        words.pop(0)
    if words and len(words) < len(quote.split()):
        candidates.append(" ".join(words))
    for text in candidates:
        pattern = _phrase_pattern(text)
        match = pattern.search(body) if pattern else None
        if match:
            return match, text
    return None, quote


def inline_annotations(body: str, items: List[Annotation]) -> str:
    """Mark the passages of text-markup annotations in `body` and add footnote references.
    A passage over several paragraphs is marked in each paragraph."""
    for item in items:
        if item.subtype not in INLINE_STYLE or not item.quote:
            continue
        match, quote = _find_quote(body, item.quote)
        if not match:
            continue
        left, right = INLINE_STYLE[item.subtype]
        found = match.group(0)
        # "re-\nnewed" -> "renewed" when that is how the quote reads (soft line-end hyphen),
        # else keep the hyphen: "well-\nknown" -> "well-known"
        join_hyphens = " ".join(_LINE_END_HYPHEN.sub("", found).split()) == " ".join(quote.split())
        marked = _marked_passage(found, left, right, item.ref, join_hyphens)
        if marked is None:
            continue
        body = f"{body[:match.start()]}{marked}{body[match.end():]}"
        item.placed = True
    return body


def page_annotation_block(items: List[Annotation]) -> str:
    """Footnotes for annotations placed in the text and a list of the others."""
    placed = [i for i in items if i.placed]
    others = [i for i in items if not i.placed]
    parts: List[str] = []
    if others:
        lines = [f"> [!note]- Annotations on this page ({len(others)})"]
        for item in others:
            line = f"> - {_meta(item)}"
            if item.quote:
                line += f": “{_one_line(item.quote)}”"
            elif item.context:
                line += f" — near “{_one_line(item.context)}”"
            if item.comment:
                line += f" — {_one_line(item.comment)}"
            if item.attachment:
                line += f" — {_attachment_text(item.attachment)}"
            lines.append(line)
            if item.image:
                lines.append(f">   ![{item.label}](assets/{item.image})")
            lines += [f">   - {_one_line(_reply_line(r))}" for r in item.replies]
        parts.append("\n".join(lines))
    if placed:
        parts.append("\n".join(footnote(i) for i in placed))
    return "\n\n".join(parts)


def count_annotations(by_page: Dict[int, List[Annotation]]) -> Tuple[int, int]:
    """(all annotations including replies, text markings that could not be placed in the text)."""
    total = sum(1 + len(i.replies) for items in by_page.values() for i in items)
    unplaced = sum(1 for items in by_page.values() for i in items if i.subtype in INLINE_STYLE and not i.placed)
    return total, unplaced


def write_annotation_note(
    by_page: Dict[int, List[Annotation]], output_dir: str | Path, doc_slug: str, source_name: str, title: str
) -> Optional[Path]:
    """Write all annotations to `<doc_slug>_annotations.md`; None when there are none."""
    if not by_page:
        return None
    total, _unplaced = count_annotations(by_page)
    note_path = Path(output_dir) / f"{doc_slug}_annotations.md"
    frontmatter = dump_frontmatter(
        {
            "title": f"Annotations: {title}",
            "type": "pdf_annotations",
            "source_pdf": source_name,
            "annotation_count": total,
            "updated": datetime.now().strftime("%Y-%m-%d"),
            "tags": ["pdf_markdown/annotations"],
            "related_notes": [f"[[{doc_slug}]]"],
        }
    )
    lines = [frontmatter.rstrip(), "", f"# PDF annotations: {title}", "", f"*{total} annotation(s), replies included.*", ""]
    for pno in sorted(by_page):
        lines += [f"## Page {pno + 1}", ""]
        for item in by_page[pno]:
            lines.append(f"- {_meta(item)} `{item.ref}`")
            if item.quote:
                lines.append(f"  > {_one_line(item.quote)}")
            elif item.context:
                lines.append(f"  - Near: “{_one_line(item.context)}”")
            if item.comment:
                lines.append(f"  - Comment: {_one_line(item.comment)}")
            if item.attachment:
                lines.append(f"  - File: {_attachment_text(item.attachment)}")
            if item.image:
                lines.append(f"  - ![{item.label}](assets/{item.image})")
            for reply in item.replies:
                lines.append(f"  - {_one_line(_reply_line(reply))}")
            lines.append("")
    write_if_changed(note_path, "\n".join(lines).rstrip() + "\n")
    return note_path
