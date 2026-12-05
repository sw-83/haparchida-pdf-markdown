# SPDX-License-Identifier: AGPL-3.0-only
"""
Linkage: stable IDs, citation links and machine-readable exports
----------------------------------------------------------------
Every converted document gets an ID (`doc_id`, the first 12 hex characters of
the PDF's SHA-256), and every table, figure, diagram and annotation an item ID
that is also an Obsidian block ID (`p3-t1`, `p3-f2`, `p3-a1`). With them:

  - text such as "Table 3" or "Fig. 2" is linked to the item it names (by the
    number in the item's caption), and each item lists the pages that cite it;
  - `<slug>.json` describes the document: source, pages, items with page,
    position, caption, section, files and citing pages;
  - `<slug>.chunks.jsonl` holds the note cut into chunks for search indexes and
    RAG: text sections, tables, figures and annotations, each with page, printed
    page label, heading path, anchor (`slug#^p3-t1`) and the checks of its page.

All of this runs after the optional LLM step, so a model never sees the IDs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .core import write_if_changed

DOC_SCHEMA = "pdf_markdown.document/1"
CHUNK_SCHEMA = "pdf_markdown.chunk/1"
CHUNK_CHARS = 1500

_NUMBER = r"(?P<num>[A-Z]?\d+(?:\.\d+)*[a-z]?)\b"
_TABLE_WORDS = r"tables?|tab\.|tabellen?|tableaux?|tablas?|tabelle"
_FIGURE_WORDS = r"figures?|figs?\.|abbildungen?|abb\.|bild(?:er)?|images?|photos?|charts?|diagrams?|schemes?|plates?"
_CAPTION_NUMBER_RE = re.compile(rf"^\s*(?:{_TABLE_WORDS}|{_FIGURE_WORDS})\s*{_NUMBER}", re.IGNORECASE)
_TABLE_REF_RE = re.compile(rf"\b(?:{_TABLE_WORDS})\s*{_NUMBER}", re.IGNORECASE)
_FIGURE_REF_RE = re.compile(rf"\b(?:{_FIGURE_WORDS})\s*{_NUMBER}", re.IGNORECASE)
# Existing links, inline code and images are left as they are
_PROTECTED_RE = re.compile(r"!?\[\[[^\]]*\]\]|!?\[[^\]]*\]\([^)]*\)|`[^`]*`|\[\^[^\]]*\]")
# Lines that are Markdown structure: headings, tables, callouts, images, block IDs, italic notes
_SKIP_LINE_RE = re.compile(r"^\s*(?:#|\||>|!\[|\^|\[\^|\*|<!--)")
_PLACEHOLDER_RE = re.compile(r"\[\[(?:TABLE|FIGURE) p\d+-\d+\]\]")
_HEADING_RE = re.compile(r"^(#{3,6})\s+(.+?)\s*$")


def doc_id_of(sha256: str) -> str:
    return (sha256 or "")[:12]


def caption_number(caption: str) -> Optional[str]:
    """'Table 3: Room areas' -> '3', 'Abb. 4a' -> '4a'; None without a numbered caption."""
    m = _CAPTION_NUMBER_RE.match(caption or "")
    return m.group("num").lower() if m else None


class ItemIndex:
    """Tables and figures by caption number; a number used twice is ambiguous and not linked."""

    def __init__(self, tables: Iterable[Any], figures: Iterable[Any]):
        self.by_key: Dict[Tuple[str, str], List[Any]] = {}
        for kind, items in (("table", tables), ("figure", figures)):
            for item in items:
                num = caption_number(getattr(item, "caption", ""))
                if num:
                    self.by_key.setdefault((kind, num), []).append(item)

    def find(self, kind: str, number: str) -> Optional[Any]:
        found = self.by_key.get((kind, number.lower()), [])
        return found[0] if len(found) == 1 else None

    def __bool__(self) -> bool:
        return bool(self.by_key)


def _link_segment(text: str, index: ItemIndex, ids: List[str]) -> str:
    def repl_for(kind: str):
        def repl(m: re.Match) -> str:
            item = index.find(kind, m.group("num"))
            if item is None:
                return m.group(0)
            ids.append(item.item_id)
            return f"[[#^{item.item_id}|{m.group(0)}]]"

        return repl

    text = _TABLE_REF_RE.sub(repl_for("table"), text)
    # Figure words never occur inside the table links just written ("[[#^p4-t1|Table 3]]")
    parts = re.split(r"(\[\[#\^[^\]]*\]\])", text)
    return "".join(p if p.startswith("[[#^") else _FIGURE_REF_RE.sub(repl_for("figure"), p) for p in parts)


def link_citations(text: str, index: Optional[ItemIndex]) -> Tuple[str, List[str]]:
    """Link 'Table 3', 'Fig. 2' ... in running text to their items. Returns (text, cited item IDs)."""
    ids: List[str] = []
    if not text or not index:
        return text, ids
    out_lines = []
    in_code = False
    for line in text.split("\n"):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            out_lines.append(line)
            continue
        if in_code or _SKIP_LINE_RE.match(line):
            out_lines.append(line)
            continue
        pieces, last = [], 0
        for m in _PROTECTED_RE.finditer(line):
            pieces.append(_link_segment(line[last:m.start()], index, ids))
            pieces.append(m.group(0))
            last = m.end()
        pieces.append(_link_segment(line[last:], index, ids))
        out_lines.append("".join(pieces))
    return "\n".join(out_lines), ids


def note_citations(results: Sequence[Any], index: ItemIndex) -> None:
    """Set `cited_on` (1-based pages) on every table and figure that the running text names."""
    by_id = {item.item_id: item for items in index.by_key.values() for item in items}
    for result in results:
        _text, ids = link_citations(result.body, index)
        for item_id in ids:
            pages = by_id[item_id].cited_on
            if result.page_num + 1 not in pages:
                pages.append(result.page_num + 1)
    for item in by_id.values():
        item.cited_on.sort()


# -- Chunks and items --------------------------------------------------------------
def plain_text(md: str) -> str:
    """Markdown of the note reduced to readable text for indexing."""
    t = re.sub(r"!?\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", md or "")
    t = re.sub(r"!?\[\[([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[\^[^\]]+\]", "", t)
    t = re.sub(r"(?m)[ \t]+\^[A-Za-z0-9-]+[ \t]*$", "", t)
    t = re.sub(r"(?m)^\^[A-Za-z0-9-]+[ \t]*$", "", t)
    t = t.replace("==", "").replace("~~", "")
    t = re.sub(r"</?u>", "", t)
    t = re.sub(r"(?m)^#{1,6}[ \t]+", "", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _split_long(text: str) -> List[str]:
    """Cut a very long paragraph at sentence ends into parts of about CHUNK_CHARS."""
    if len(text) <= CHUNK_CHARS * 2:
        return [text]
    parts, current = [], ""
    for sentence in re.split(r"(?<=[.!?;:])\s+", text):
        if current and len(current) + len(sentence) + 1 > CHUNK_CHARS:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


def _box(bbox: Sequence[float]) -> List[float]:
    return [round(float(v), 1) for v in bbox]


class _Builder:
    def __init__(self, doc_id: str, slug: str, labels: Sequence[str]):
        self.doc_id, self.slug, self.labels = doc_id, slug, labels
        self.items: List[Dict[str, Any]] = []
        self.chunks: List[Dict[str, Any]] = []
        self.stack: List[Tuple[int, str]] = []
        self.counter: Dict[int, int] = {}

    def label(self, pno: int) -> str:
        return self.labels[pno] if pno < len(self.labels) and self.labels[pno] else str(pno + 1)

    def section(self) -> List[str]:
        return [text for _level, text in self.stack]

    def anchor(self, page: int, item_id: str = "") -> str:
        if item_id:
            return f"{self.slug}#^{item_id}"
        return f"{self.slug}#{self.stack[-1][1]}" if self.stack else f"{self.slug}#Page {page}"

    def chunk(self, result: Any, kind: str, text: str, items: Sequence[str] = (), **flags: Any) -> None:
        text = text.strip()
        if not text:
            return
        page = result.page_num + 1
        n = self.counter.get(page, 0) + 1
        self.counter[page] = n
        base_flags = {
            "llm_corrected": bool(result.llm_used),
            "ocr_confidence": result.ocr_confidence,
            "coverage_ok": None if result.coverage is None else bool(result.coverage.ok),
        }
        base_flags.update(flags)
        self.chunks.append(
            {
                "schema": CHUNK_SCHEMA,
                "id": f"{self.doc_id}-p{page}-{n}",
                "doc_id": self.doc_id,
                "slug": self.slug,
                "page": page,
                "page_label": self.label(result.page_num),
                "kind": kind,
                "section": self.section(),
                "text": text,
                "anchor": self.anchor(page, items[0] if len(items) == 1 else ""),
                "items": list(items),
                "page_type": result.page_type,
                "flags": base_flags,
            }
        )

    def item(self, result: Any, record: Dict[str, Any], anchor_id: str = "") -> None:
        page = result.page_num + 1
        base = {"page": page, "page_label": self.label(result.page_num), "section": " > ".join(self.section())}
        base.update(record)
        base["anchor"] = self.anchor(page, anchor_id or record["id"])
        self.items.append(base)


def _table_parts(builder: _Builder, result: Any, table: Any) -> None:
    from .tables import table_markdown

    if table.joined_into is not None:
        return
    builder.item(
        result,
        {
            "id": table.item_id,
            "kind": "table",
            "bbox": _box(table.bbox),
            "caption": table.caption,
            "number": caption_number(table.caption),
            "files": [f"tables/{table.csv_name}"] if table.csv_name else [],
            "rows": len(table.rows),
            "columns": table.n_cols,
            "joined_pages": list(table.joined_pages),
            "side_pages": list(table.side_pages),
            "detected": table.detected,
            "warning": table.warning,
            "cited_on": list(table.cited_on),
        },
    )
    text = "\n".join(filter(None, [table.caption, table_markdown(table.rows), " ".join(table.leftovers)]))
    builder.chunk(result, "table", text, [table.item_id], table_warning=table.warning)


def _figure_parts(builder: _Builder, result: Any, fig: Any) -> None:
    if fig.kind == "page-image":
        return
    builder.item(
        result,
        {
            "id": fig.item_id,
            "kind": "diagram" if fig.kind == "diagram" else "figure",
            "bbox": _box(fig.bbox),
            "caption": fig.caption,
            "number": caption_number(fig.caption),
            "files": [f"assets/{fig.asset}"] if fig.asset else [],
            "cited_on": list(fig.cited_on),
            **({"flowchart": fig.flow.record()} if getattr(fig, "flow", None) is not None else {}),
        },
    )
    text = "\n".join(filter(None, [fig.caption, "\n".join(fig.text_inside), fig.ocr_text, fig.description]))
    builder.chunk(result, "figure", text, [fig.item_id])


def _annotation_parts(builder: _Builder, result: Any, annots: Sequence[Any]) -> None:
    for a in annots:
        item_id = annotation_id(a)
        builder.item(
            result,
            {
                "id": item_id,
                "kind": "annotation",
                "subtype": a.label,
                "bbox": _box(a.bbox),
                "author": a.author,
                "created": a.created,
                "colour": a.colour_name or a.colour_hex,
                "quote": a.quote,
                "comment": a.comment,
                "files": [f"assets/{a.image}"] if a.image else [],
                "replies": len(a.replies),
            },
        )
        head = f"{a.label}" + (f" by {a.author}" if a.author else "") + (f", {a.created}" if a.created else "")
        lines = [head]
        if a.quote:
            lines.append(f"Marked text: {a.quote}")
        if a.comment:
            lines.append(f"Comment: {a.comment}")
        for reply in a.replies:
            lines.append(f"Reply by {reply.author or 'unknown'}: {reply.comment}")
        builder.chunk(result, "annotation", "\n".join(lines), [item_id])


def _form_parts(builder: _Builder, result: Any) -> None:
    from . import forms

    if result.form_fields:
        fid = forms.form_id(result.page_num)
        boxes = [f.bbox for f in result.form_fields]
        union = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        builder.item(result, {"id": fid, "kind": "form", "subtype": "acroform", "bbox": _box(union),
                              "fields": [f.as_dict() for f in result.form_fields]})
        builder.chunk(result, "form", forms.chunk_text(result.form_fields), [fid])
    if result.xfa_fields:
        xid = forms.xfa_id()
        builder.item(result, {"id": xid, "kind": "form", "subtype": "xfa",
                              "fields": [{"name": path, "value": value} for path, value in result.xfa_fields]})
        builder.chunk(result, "form", "\n".join(f"{path}: {value}" for path, value in result.xfa_fields), [xid])


def _hidden_parts(builder: _Builder, result: Any) -> None:
    """Hidden text is recorded (kind `hidden`) but never chunked."""
    from . import hidden

    if result.hidden:
        for record in hidden.item_records(result.hidden, result.page_num):
            builder.item(result, record, anchor_id=hidden.callout_id(result.page_num))


def annotation_id(a: Any) -> str:
    """'p3-1' (the footnote ref) -> item ID 'p3-a1'."""
    page, _sep, n = (a.ref or f"p{a.page + 1}-0").partition("-")
    return f"{page}-a{n}"


def build_items_and_chunks(
    doc_id: str, slug: str, results: Sequence[Any], annotations: Dict[int, List[Any]], labels: Sequence[str]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Item records and chunks of a document, in page and reading order."""
    b = _Builder(doc_id, slug, labels)
    for result in results:
        tables = {t.placeholder: t for t in result.tables}
        figures = {f.placeholder: f for f in result.figures}
        buf: List[str] = []

        def flush() -> None:
            text = plain_text("\n\n".join(buf))
            buf.clear()
            b.chunk(result, "text", text)

        body = result.body or ""
        pos = 0
        segments: List[Tuple[str, str]] = []
        for m in _PLACEHOLDER_RE.finditer(body):
            segments.append(("text", body[pos:m.start()]))
            segments.append(("item", m.group(0)))
            pos = m.end()
        segments.append(("text", body[pos:]))
        for kind, segment in segments:
            if kind == "item":
                flush()
                if segment in tables:
                    _table_parts(b, result, tables[segment])
                elif segment in figures:
                    _figure_parts(b, result, figures[segment])
                continue
            for para in re.split(r"\n\s*\n", segment):
                para = para.strip()
                if not para or para.startswith("*(") and para.endswith(")*"):
                    continue  # notes such as "*(No text on this page)*"
                heading = _HEADING_RE.match(para.split("\n", 1)[0])
                if heading:
                    flush()
                    level = len(heading.group(1))
                    while b.stack and b.stack[-1][0] >= level:
                        b.stack.pop()
                    b.stack.append((level, plain_text(heading.group(2))))
                for part in _split_long(para):
                    if buf and sum(len(x) for x in buf) + len(part) > CHUNK_CHARS:
                        flush()
                    buf.append(part)
        flush()
        for fig in result.figures:
            if fig.placeholder not in body and fig.kind != "page-image":
                _figure_parts(b, result, fig)  # a figure the text did not place (e.g. on an OCR page)
        _form_parts(b, result)
        _hidden_parts(b, result)
        _annotation_parts(b, result, annotations.get(result.page_num, []))
    return b.items, b.chunks


def page_records(results: Sequence[Any], labels: Sequence[str],
                 content_types: Optional[Sequence[str]] = None,
                 rotated: Optional[Dict[int, int]] = None) -> List[Dict[str, Any]]:
    """One record per page. `content` is the page's type before the layout pass made it a `slide`;
    `rotation` the /Rotate value of a page that was turned upright (positions are as displayed)."""
    pages = []
    for r in results:
        reason = r.not_converted or ("not converted" if r.out_of_scope else "")
        content = content_types[r.page_num] if content_types is not None and r.page_num < len(content_types) else None
        pages.append(
            {
                "page": r.page_num + 1,
                "label": labels[r.page_num] if r.page_num < len(labels) else str(r.page_num + 1),
                "type": r.page_type,
                "content": content if content and content != r.page_type else None,
                "rotation": (rotated or {}).get(r.page_num) or None,
                "dpi": getattr(r, "dpi", None),
                "ocr_lang": getattr(r, "ocr_lang", "") or None,
                "ocr_prep": getattr(r, "ocr_prep", {}) or None,
                "status": "not converted" if reason else "converted",
                "reason": reason or None,
                "llm_corrected": bool(r.llm_used),
                "llm_rejected": bool(r.llm_rejected),
                "coverage_ok": None if r.coverage is None else bool(r.coverage.ok),
                "ocr_confidence": r.ocr_confidence,
                "hidden_text": len(r.hidden),
                "form_fields": len(r.form_fields),
                "footnotes": r.footnotes,
                "direction": r.direction or None,
                "actualtext_ignored": True if getattr(r, "actualtext_ignored", False) else None,
            }
        )
    return pages


def write_exports(target_dir: Path, slug: str, record: Dict[str, Any], chunks: Sequence[Dict[str, Any]]) -> None:
    """Write `<slug>.json` and `<slug>.chunks.jsonl` (UTF-8, LF), only when they changed."""
    write_if_changed(target_dir / f"{slug}.json", json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    lines = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks)
    write_if_changed(target_dir / f"{slug}.chunks.jsonl", lines)
