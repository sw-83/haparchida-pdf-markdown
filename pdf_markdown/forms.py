# SPDX-License-Identifier: AGPL-3.0-only
"""
Forms: AcroForm fields, XFA form data, signature fields
-------------------------------------------------------
Form fields are listed in their own section after the page text
(`### Form fields`, block `^p3-form`), one row per field: label, value, type.
The text the PDF draws inside the fields is taken out of the running text, so
a value appears once, in the section, and not mixed into the printed text.

  - The label is the field's tooltip, else the nearest printed text to the
    left on the same line or just above, else the field name.
  - Checkboxes show yes/no, a radio group shows the chosen option (one row
    per group), empty fields show "(empty)". Buttons are read from their
    appearance state (`/AS`), which is what a PDF viewer shows.
  - Signature fields are listed as "signature field (not converted)":
    signatures are neither converted nor checked.

XFA forms keep their data in an XML packet (`datasets`). It is flattened into
path = value pairs ("Form data (XFA)"). A dynamic XFA form, whose pages hold
only a "Please wait..." placeholder, is not converted (see `classifier.py`).
XML with a DOCTYPE or ENTITY declaration is refused (no entity expansion).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

import pymupdf

from .core import clean_extracted_text, page_text

MAX_XFA_BYTES = 20 * 1024 * 1024
LABEL_LEFT_PT = 250.0
LABEL_ABOVE_PT = 30.0
SIGNATURE_VALUE = "signature field (not converted)"
EMPTY_VALUE = "(empty)"
_KINDS = {
    pymupdf.PDF_WIDGET_TYPE_TEXT: "text",
    pymupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
    pymupdf.PDF_WIDGET_TYPE_COMBOBOX: "choice",
    pymupdf.PDF_WIDGET_TYPE_LISTBOX: "choice",
    pymupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
}
_OFF = (None, False, "", "Off", "off", "OFF")
_XFA_PLACEHOLDER_RE = re.compile(
    r"(?is)if this message is not eventually replaced by the proper contents"
    r"|your pdf viewer may not be able to display this type of document"
    r"|PDF-Viewer\s+diese\s+Art\s+von\s+Dokument"
)
_PACKET_RE = re.compile(r"\(([^()]*)\)\s*(\d+)\s+\d+\s+R")


@dataclass
class FormField:
    name: str
    label: str
    value: str
    kind: str
    bbox: Tuple[float, float, float, float]

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "label": self.label, "value": self.value, "type": self.kind,
                "bbox": [round(float(v), 1) for v in self.bbox]}


def _clean(value: Any, limit: int = 2000) -> str:
    text = " ".join(clean_extracted_text(str(value or "")).split())
    return text[:limit]


def widget_boxes(page: pymupdf.Page) -> List[Tuple[float, float, float, float]]:
    """The boxes of all form fields on a page."""
    try:
        return [tuple(w.rect) for w in page.widgets()]
    except Exception:
        return []


def _label_lines(page: pymupdf.Page, boxes: Sequence[Sequence[float]]) -> List[Tuple[pymupdf.Rect, str]]:
    lines = []
    for b in page_text(page, "dict", flags=pymupdf.TEXTFLAGS_TEXT).get("blocks", []):
        for ln in b.get("lines", []):
            text = _clean("".join(s.get("text", "") for s in ln.get("spans", [])), 160)
            box = pymupdf.Rect(ln["bbox"])
            centre = (box.tl + box.br) / 2
            if text and not any(pymupdf.Rect(w).contains(centre) for w in boxes):
                lines.append((box, text))
    return lines


def _label(widget: Any, lines: Sequence[Tuple[pymupdf.Rect, str]]) -> str:
    tip = _clean(getattr(widget, "field_label", "") or "", 160)
    if tip:
        return tip
    r = pymupdf.Rect(widget.rect)
    mid = (r.y0 + r.y1) / 2
    left = [(r.x0 - box.x1, text) for box, text in lines
            if box.y0 - 3 <= mid <= box.y1 + 3 and box.x1 <= r.x0 + 2 and r.x0 - box.x1 <= LABEL_LEFT_PT]
    if left:
        return min(left)[1]
    above = [(r.y0 - box.y1, text) for box, text in lines
             if box.y1 <= r.y0 + 2 and r.y0 - box.y1 <= LABEL_ABOVE_PT and box.x0 < r.x1 and box.x1 > r.x0 - 20]
    if above:
        return min(above)[1]
    return _clean(widget.field_name, 160) or "(unnamed field)"


def _button_state(page: pymupdf.Page, widget: Any) -> Any:
    """The appearance state of a checkbox or radio button ('Off' or its on-state name), or None."""
    try:
        kind, value = page.parent.xref_get_key(widget.xref, "AS")
    except Exception:
        return None
    return value.lstrip("/") if kind == "name" else None


def page_fields(page: pymupdf.Page) -> List[FormField]:
    """The form fields of a page in stored order (one row per radio group, no push buttons)."""
    try:
        widgets = list(page.widgets())
    except Exception:
        return []
    if not widgets:
        return []
    lines = _label_lines(page, [w.rect for w in widgets])
    fields: List[FormField] = []
    radios: Dict[str, FormField] = {}
    for w in widgets:
        kind = _KINDS.get(w.field_type)
        if kind is None:
            continue  # push buttons hold no value
        name = _clean(w.field_name, 200)
        value = w.field_value
        if kind == "signature":
            text = SIGNATURE_VALUE
        elif kind == "checkbox":
            state = _button_state(page, w)
            text = "no" if (state == "Off" if state is not None else value in _OFF) else "yes"
        elif kind == "radio":
            state = _button_state(page, w)
            if state is not None:
                chosen, option = state != "Off", state
            else:
                chosen = value not in _OFF and (value is True or value == w.on_state() or value in ("Yes", "On"))
                option = w.on_state()
            if name in radios:
                if chosen:
                    radios[name].value = _clean(option) or "yes"
                continue
            text = (_clean(option) or "yes") if chosen else "(none)"
        else:
            if isinstance(value, (list, tuple)):
                value = ", ".join(str(v) for v in value)
            text = _clean(value) or EMPTY_VALUE
        field = FormField(name, _label(w, lines), text, kind, tuple(w.rect))
        if kind == "radio":
            radios[name] = field
        fields.append(field)
    return fields


def form_id(page_num: int) -> str:
    return f"p{page_num + 1}-form"


def _cell(text: str) -> str:
    return text.replace("\\", "\\\\").replace("|", "\\|")


def form_section(fields: Sequence[FormField], page_num: int) -> str:
    rows = ["### Form fields", "", "| Field | Value | Type |", "| --- | --- | --- |"]
    rows += [f"| {_cell(f.label)} | {_cell(f.value)} | {f.kind} |" for f in fields]
    return "\n".join(rows) + f"\n\n^{form_id(page_num)}"


def chunk_text(fields: Sequence[FormField]) -> str:
    return "\n".join(f"{f.label.rstrip(':').strip() or f.name}: {f.value}" for f in fields)


# -- Signatures ----------------------------------------------------------------
def signature_info(doc: pymupdf.Document) -> Tuple[int, int]:
    """(signature fields, signed signature fields). Signatures are not checked."""
    fields = signed = 0
    for page in doc:
        try:
            widgets = list(page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]))
        except Exception:
            continue
        for w in widgets:
            fields += 1
            try:
                has_value = doc.xref_get_key(w.xref, "V")[0] != "null" or doc.xref_get_key(w.xref, "Parent/V")[0] != "null"
            except Exception:
                has_value = False
            signed += int(has_value)
    return fields, signed


# -- XFA -----------------------------------------------------------------------
def _xfa_entry(doc: pymupdf.Document) -> Tuple[str, str]:
    try:
        return doc.xref_get_key(doc.pdf_catalog(), "AcroForm/XFA")
    except Exception:
        return ("null", "null")


def has_xfa(doc: pymupdf.Document) -> bool:
    return _xfa_entry(doc)[0] not in ("null", "")


def is_xfa_placeholder(text: str) -> bool:
    return bool(_XFA_PLACEHOLDER_RE.search(text or ""))


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _parse(xml: bytes) -> Any:
    if len(xml) > MAX_XFA_BYTES or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", xml, re.IGNORECASE):
        return None
    try:
        return ET.fromstring(xml)
    except ET.ParseError:
        return None


def _flatten(elem: Any, path: str, out: List[Tuple[str, str]]) -> None:
    children = [c for c in elem if isinstance(c.tag, str)]
    if not children:
        out.append((path, _clean(elem.text or "")))
        return
    counts = Counter(_local(c.tag) for c in children)
    seen: Counter = Counter()
    for child in children:
        name = _local(child.tag)
        step = f"{name}[{seen[name]}]" if counts[name] > 1 else name
        seen[name] += 1
        _flatten(child, f"{path}.{step}" if path else step, out)


def xfa_data(doc: pymupdf.Document) -> List[Tuple[str, str]]:
    """The XFA form data as (path, value) pairs, in document order ([] if none or unusable)."""
    kind, value = _xfa_entry(doc)
    if kind in ("null", ""):
        return []
    xml = None
    try:
        if kind == "array":
            packets = {name.strip(): int(xref) for name, xref in _PACKET_RE.findall(value)}
            if "datasets" in packets:
                xml = doc.xref_stream(packets["datasets"])
        elif kind == "xref":
            xml = doc.xref_stream(int(value.split()[0]))
    except Exception:
        return []
    root = _parse(xml or b"")
    if root is None:
        return []
    datasets = root if _local(root.tag) == "datasets" else next(
        (e for e in root.iter() if _local(e.tag) == "datasets"), None
    )
    data = None
    if datasets is not None:
        data = next((e for e in datasets if _local(e.tag) == "data"), None)
    if data is None:
        return []
    out: List[Tuple[str, str]] = []
    for child in data:
        if isinstance(child.tag, str):
            _flatten(child, _local(child.tag), out)
    return out


def xfa_id() -> str:
    return "p1-xfa"


def xfa_section(pairs: Sequence[Tuple[str, str]]) -> str:
    rows = ["### Form data (XFA)", "", "| Field | Value |", "| --- | --- |"]
    rows += [f"| {_cell(path)} | {_cell(value) or EMPTY_VALUE} |" for path, value in pairs]
    return "\n".join(rows) + f"\n\n^{xfa_id()}"
