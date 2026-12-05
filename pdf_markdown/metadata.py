# SPDX-License-Identifier: AGPL-3.0-only
"""
Document metadata
-----------------
Collects title, authors, keywords and identifiers from several sources and
merges them field by field; the first source that has a value wins:

  1. sidecar file (`--metadata`: CSL-JSON, BibTeX, RIS or CSV, see `sidecar.py`)
  2. online lookup (`--lookup`, only the DOI is sent, see `lookup.py`)
  3. XMP metadata embedded in the PDF
  4. the PDF Info dictionary
  5. the first page: the largest line in its top half, as the title
  6. the file name

Titles such as "Microsoft Word - report.docx", "untitled" or "Slide 1" are
skipped. `metadata_sources` records where each field came from.
XMP is parsed with the standard library; XMP with a DOCTYPE or ENTITY
declaration is refused (no entity expansion).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from .core import page_text
from .identifiers import normalize_doi

FIELDS = (
    "title", "authors", "date", "year", "container", "publisher", "doi", "isbn",
    "url", "keywords", "subject", "type", "citekey", "language", "abstract",
)
_JUNK_TITLE_RE = re.compile(
    r"(?i)^(?:microsoft\s+(?:word|powerpoint|excel)\b|untitled|unbenannt|ohne\s+titel|document\d*$|dokument\d*$"
    r"|slide\s*\d+|folie\s*\d+|title$|titel$|\d+$|page\s*\d+$)|\.(?:docx?|pptx?|xlsx?|indd|dwg|dxf|pdf|odt|rtf|tex|qxp)$"
)
_DC = "{http://purl.org/dc/elements/1.1/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"


def usable_title(title: str) -> bool:
    t = " ".join((title or "").split())
    return len(t) >= 3 and not _JUNK_TITLE_RE.search(t)


def split_authors(value: str) -> List[str]:
    """'Doe, J.; Roe, R.' or 'Jane Doe and Richard Roe' -> a list of names."""
    v = " ".join((value or "").split())
    if not v:
        return []
    if ";" in v:
        parts = v.split(";")
    elif re.search(r"\s(?:and|und|&)\s", v):
        parts = re.split(r",?\s(?:and|und|&)\s|,\s(?=[A-ZÄÖÜ][a-zäöüß]+\s[A-ZÄÖÜ])", v)
    else:
        parts = [v]
    return [p.strip(" ,") for p in parts if p.strip(" ,")]


def split_keywords(value: Any) -> List[str]:
    if isinstance(value, list):
        items = [str(v) for v in value]
    else:
        items = re.split(r"[;,]", str(value or ""))
    return list(dict.fromkeys(i.strip() for i in items if i.strip()))


def _li_texts(elem: ET.Element) -> List[str]:
    items = [li.text.strip() for li in elem.iter(f"{_RDF}li") if li.text and li.text.strip()]
    if not items and elem.text and elem.text.strip():
        items = [elem.text.strip()]
    return items


def parse_xmp(xml: str) -> Dict[str, Any]:
    """Title, authors, keywords, abstract and DOI from an XMP packet ({} if unusable)."""
    if not xml or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", xml, re.IGNORECASE):
        return {}
    try:
        root = ET.fromstring(xml.strip().lstrip("\ufeff"))
    except ET.ParseError:
        return {}
    meta: Dict[str, Any] = {}
    for elem in root.iter():
        tag = elem.tag if isinstance(elem.tag, str) else ""
        if tag == f"{_DC}title" and "title" not in meta:
            texts = _li_texts(elem)
            if texts and usable_title(texts[0]):
                meta["title"] = texts[0]
        elif tag == f"{_DC}creator" and "authors" not in meta:
            names = _li_texts(elem)
            if names:
                meta["authors"] = names
        elif tag == f"{_DC}subject" and "keywords" not in meta:
            meta["keywords"] = split_keywords(_li_texts(elem))
        elif tag == f"{_DC}description" and "abstract" not in meta:
            texts = _li_texts(elem)
            if texts:
                meta["abstract"] = texts[0]
        elif tag.endswith("}doi") and "doi" not in meta and elem.text:
            meta["doi"] = normalize_doi(elem.text)
        elif tag == f"{_DC}identifier" and "doi" not in meta:
            doi = normalize_doi(" ".join(_li_texts(elem)))
            if doi:
                meta["doi"] = doi
        for key, value in elem.attrib.items():
            if key.endswith("}doi") and "doi" not in meta:
                meta["doi"] = normalize_doi(value)
    return {k: v for k, v in meta.items() if v}


def info_metadata(info: Dict[str, Any]) -> Dict[str, Any]:
    """Title, authors, subject and keywords from the PDF Info dictionary."""
    info = info or {}
    meta: Dict[str, Any] = {}
    title = " ".join(str(info.get("title") or "").split())
    if usable_title(title):
        meta["title"] = title
    authors = split_authors(str(info.get("author") or ""))
    if authors:
        meta["authors"] = authors
    subject = " ".join(str(info.get("subject") or "").split())
    if subject:
        meta["subject"] = subject
    keywords = split_keywords(info.get("keywords") or "")
    if keywords:
        meta["keywords"] = keywords
    return meta


def _inside(bbox: Sequence[float], boxes: Sequence[Sequence[float]]) -> bool:
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    return any(b[0] - 1 <= cx <= b[2] + 1 and b[1] - 1 <= cy <= b[3] + 1 for b in boxes)


TITLE_MARKER_SIZE = 0.7  # smaller spans in a title line (footnote markers) are left out


def first_page_title(page: Any, skip_boxes: Iterable[Sequence[float]] = ()) -> str:
    """The largest line in the top half of the page, if clearly larger than the body text, with
    the lines right below it in the same size and weight (a title on several lines).

    Lines inside `skip_boxes` (form fields, hidden text) are not considered."""
    skip = [tuple(b) for b in skip_boxes]
    try:
        blocks = page_text(page, "dict").get("blocks", [])
    except Exception:
        return ""
    lines = []
    sizes: List[float] = []
    for b in blocks:
        for ln in b.get("lines", []):
            spans = [s for s in ln.get("spans", []) if s.get("text", "").strip() and not _inside(s["bbox"], skip)]
            if not spans:
                continue
            size = max(s.get("size", 0) for s in spans)
            main = [s for s in spans if s.get("size", 0) >= size * TITLE_MARKER_SIZE]  # without footnote markers
            text = "".join(s.get("text", "") for s in main).strip()
            bold = all((s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower() for s in main)
            sizes.extend(s.get("size", 0) for s in spans for _ in range(max(1, len(s.get("text", "").split()))))
            lines.append((ln["bbox"][1], ln["bbox"][3], size, text, bool(bold)))
    if not lines or not sizes:
        return ""
    body = sorted(sizes)[len(sizes) // 2]
    top = page.rect.height / 2
    biggest = max((ln[2] for ln in lines if ln[0] < top), default=0)
    if biggest < body * 1.15:
        return ""
    # The first line of the largest size, and the lines right below it in the same size and weight
    ordered = sorted(ln for ln in lines if ln[0] < top)
    start = next(i for i, ln in enumerate(ordered) if ln[2] >= biggest - 0.5)
    picked = [ordered[start]]
    for ln in ordered[start + 1:]:
        if ln[2] < biggest - 0.5 or ln[4] != picked[0][4] or ln[0] - picked[-1][1] > ln[2]:
            break
        picked.append(ln)
    title = " ".join(" ".join(ln[3] for ln in picked).split())
    return title if usable_title(title) and 2 <= len(title.split()) <= 30 else ""


def read_pdf_metadata(doc: Any, skip_boxes: Iterable[Sequence[float]] = ()) -> List[Tuple[str, Dict[str, Any]]]:
    """Metadata layers found in the PDF itself: XMP, the Info dictionary, the first page
    (without the text in `skip_boxes` of page 1: form fields and hidden text)."""
    layers: List[Tuple[str, Dict[str, Any]]] = []
    try:
        layers.append(("xmp", parse_xmp(doc.get_xml_metadata() or "")))
    except Exception:
        layers.append(("xmp", {}))
    layers.append(("pdf info", info_metadata(doc.metadata or {})))
    layers.append(("text", {"title": first_page_title(doc[0], skip_boxes)} if len(doc) else {}))
    return layers


def merge(layers: Sequence[Tuple[str, Dict[str, Any]]]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Merge metadata layers (highest priority first). Returns (metadata, field -> source)."""
    meta: Dict[str, Any] = {}
    sources: Dict[str, str] = {}
    for source, layer in layers:
        for key, value in (layer or {}).items():
            if key.startswith("_") or key in meta or value in (None, "", [], {}):
                continue
            meta[key] = value
            sources[key] = source
    return meta, sources
