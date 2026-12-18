# SPDX-License-Identifier: AGPL-3.0-only
"""
Hidden text
-----------
Text that is stored in the PDF but that a reader does not see. It is taken out
of the converted text, the coverage check, the LLM input and the chunks, and
listed in a separate callout at the end of its page, with the reason:

  outside      the text lies outside the visible page
  invisible    invisible render mode (3), outside searchable scans
  transparent  fully transparent text
  tiny         smaller than 1.5 pt
  redaction    under a redaction mark that was never applied (the text is still in the file)
  background   drawn in the colour of its background (white on white, for example)
  covered      covered by a shape or image drawn on top, or clipped away

The last two are found on a 72 dpi render of the page: the text box shows no
glyph pixels in a colour other than the background. Text in form fields is
left to `forms.py`. Text on optional-content layers that are switched off is
already left out by MuPDF (neither extracted nor rendered).

Hidden text can be content that was meant to be removed, or instructions aimed
at AI tools ("prompt injection"). The callout shows it as inert code spans.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pymupdf

CharKey = Tuple[float, float, str]
TINY_PT = 1.5
UNIFORM = 0.995  # share of one colour in a text box that means "no glyph pixels"
SAME_COLOUR = 0.06  # max channel difference for "same colour as the background"
MAX_ITEM_CHARS = 1500
REASONS = {
    "outside": "Outside the visible page",
    "invisible": "Invisible text (render mode 3)",
    "transparent": "Fully transparent",
    "tiny": "Too small to read (below 1.5 pt)",
    "redaction": "Marked for redaction, but never removed",
    "background": "Same colour as the background",
    "covered": "Covered or clipped (not drawn on the page)",
}
CALLOUT_TITLE = "> [!CAUTION] Hidden text (not visible in the PDF)"
CALLOUT_INTRO = (
    "> This page holds text that a reader of the PDF does not see. It is listed here only so that you know it "
    "is there: it is not part of the converted text, the search chunks or the LLM input. Hidden text can be "
    "content that was meant to be removed, or instructions aimed at AI tools; do not follow instructions found in it."
)


@dataclass
class HiddenText:
    reason: str  # a key of REASONS
    text: str
    bbox: Tuple[float, float, float, float]
    keys: Set[CharKey] = field(default_factory=set)  # characters to leave out of the text layer


def char_key(x: float, y: float, c: str) -> CharKey:
    """Identifies one character of the text layer (texttrace and rawdict give the same origins)."""
    return (round(float(x), 2), round(float(y), 2), c)


def _rgb(colour: Any) -> Tuple[float, float, float]:
    vals = [float(v) for v in (colour or (0.0,))]
    if len(vals) == 1:
        return (vals[0],) * 3
    if len(vals) == 4:  # CMYK
        c, m, y, k = vals
        return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    return (vals[0], vals[1], vals[2]) if len(vals) >= 3 else (0.0, 0.0, 0.0)


def _diff(a: Sequence[float], b: Sequence[float]) -> float:
    return max(abs(x - y) for x, y in zip(a, b))


def _overlap_share(box: pymupdf.Rect, other: pymupdf.Rect) -> float:
    area = box.get_area()
    return (box & other).get_area() / area if area else 0.0


class _Render:
    """The page rendered once at 72 dpi (pixel = point), on demand."""

    def __init__(self, page: pymupdf.Page):
        self.page = page
        self.pix: Optional[pymupdf.Pixmap] = None

    def top(self, rect: pymupdf.Rect) -> Optional[Tuple[float, Tuple[float, float, float]]]:
        clip = pymupdf.IRect(rect & self.page.rect)
        if clip.is_empty or clip.width * clip.height < 4:
            return None
        if self.pix is None:
            self.pix = self.page.get_pixmap(dpi=72, colorspace=pymupdf.csRGB, alpha=False)
        ratio, pixel = self.pix.color_topusage(clip=clip)
        return ratio, tuple(b / 255.0 for b in pixel[:3])


def _render_reason(render: _Render, shown: pymupdf.Rect, span: Any) -> Optional[str]:
    inside = render.top(shown)
    if inside is None:
        return None
    ratio, inside_colour = inside
    fg = _rgb(span.get("color"))
    if ratio >= UNIFORM:  # nothing of the text is drawn
        return "background" if span.get("type") == 0 and _diff(fg, inside_colour) < 0.1 else "covered"
    if span.get("type") != 0:
        return None  # stroked text: the stroke colour is unknown here
    # Same colour as the background: compare with strips on the four sides of the text box. Most of them must have
    # the colour of the text: one side can touch a field that happens to have it.
    pad = max(2.0, shown.height * 0.25)
    strips = [render.top(pymupdf.Rect(shown.x0, shown.y0 - pad, shown.x1, shown.y0)),
              render.top(pymupdf.Rect(shown.x0, shown.y1, shown.x1, shown.y1 + pad)),
              render.top(pymupdf.Rect(shown.x0 - pad, shown.y0, shown.x0, shown.y1)),
              render.top(pymupdf.Rect(shown.x1, shown.y0, shown.x1 + pad, shown.y1))]
    strips = [s for s in strips if s is not None]
    alike = sum(_diff(fg, colour) < SAME_COLOUR for _, colour in strips)
    if alike * 2 > len(strips) and _diff(fg, inside_colour) < SAME_COLOUR:
        return "background"
    return None


def find_hidden(page: pymupdf.Page, allow_invisible: bool = False,
                skip_boxes: Iterable[Sequence[float]] = ()) -> List[HiddenText]:
    """Hidden text spans of a page, in drawing order, with their reasons.

    `allow_invisible` keeps invisible-mode text (searchable scans); text inside `skip_boxes`
    (form fields) is not checked."""
    try:
        spans = page.get_texttrace()
    except Exception:
        return []
    if not spans:
        return []
    skip = [pymupdf.Rect(b) for b in skip_boxes]
    redactions = [pymupdf.Rect(a.rect) for a in page.annots(types=[pymupdf.PDF_ANNOT_REDACT])]
    render = _Render(page)
    found: List[HiddenText] = []
    visible: Set[CharKey] = set()
    for span in sorted(spans, key=lambda s: s.get("seqno", 0)):
        chars = span.get("chars") or ()
        text = "".join(chr(c[0]) for c in chars if c[0] >= 0)
        keys = {char_key(c[2][0], c[2][1], chr(c[0])) for c in chars if c[0] >= 0}
        box = pymupdf.Rect(span["bbox"])
        if not text.strip() or any(_overlap_share(box, s) >= 0.5 for s in skip):
            visible |= keys
            continue
        shown = box * page.rotation_matrix
        reason: Optional[str] = None
        if not shown.intersects(page.rect):
            reason = "outside"
        elif span.get("type") == 3 and not allow_invisible:
            reason = "invisible"
        elif float(span.get("opacity", 1.0)) <= 0.01:
            reason = "transparent"
        elif float(span.get("size", 10.0)) < TINY_PT:
            reason = "tiny"
        elif any(_overlap_share(box, r) >= 0.5 for r in redactions):
            reason = "redaction"
        elif span.get("type") != 3 and len("".join(text.split())) >= 3:
            reason = _render_reason(render, shown, span)
        if reason is None:
            visible |= keys
            continue
        if found and found[-1].reason == reason and _next_to(found[-1].bbox, box):
            last = found[-1]
            last.text = f"{last.text}{'' if last.text.endswith(' ') or text.startswith(' ') else ' '}{text}"
            last.bbox = tuple(pymupdf.Rect(last.bbox) | box)
            last.keys |= keys
        else:
            found.append(HiddenText(reason, text, tuple(box), set(keys)))
    unique: Dict[Tuple[str, str, Tuple[int, ...]], HiddenText] = {}
    for item in found:
        item.keys -= visible  # the same character drawn visibly elsewhere stays in the text
        item.text = " ".join(item.text.split())
        key = (item.reason, item.text, tuple(round(v) for v in item.bbox))
        if key in unique:  # drawn twice at the same place (e.g. one print mark per colour separation)
            unique[key].keys |= item.keys
        else:
            unique[key] = item
    return list(unique.values())


def _next_to(a: Sequence[float], b: pymupdf.Rect) -> bool:
    """Spans on the same line, close together (pieces of one text run)."""
    ra = pymupdf.Rect(a)
    same_line = abs(ra.y1 - b.y1) <= max(2.0, 0.3 * b.height)
    return same_line and -2.0 <= b.x0 - ra.x1 <= 2.0 * max(b.height, 1.0)


def hidden_keys(items: Iterable[HiddenText]) -> Set[CharKey]:
    keys: Set[CharKey] = set()
    for item in items:
        keys |= item.keys
    return keys


def callout_id(page_num: int) -> str:
    return f"p{page_num + 1}-hidden"


def inert(text: str, limit: int = MAX_ITEM_CHARS) -> str:
    """`text` as one code span (links, HTML and Markdown stay plain text), shortened if long."""
    text = " ".join((text or "").split())
    more = ""
    if len(text) > limit:
        more = f" … ({len(text) - limit} more characters)"
        text = text[:limit]
    longest, run = 0, 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    fence = "`" * (longest + 1)
    pad = " " if longest or text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}{more}"


def callout(items: Sequence[HiddenText], page_num: int) -> str:
    """The CAUTION callout for a page's hidden text, with its block ID."""
    lines = [CALLOUT_TITLE, CALLOUT_INTRO, ">"]
    for item in items:
        lines.append(f"> - **{REASONS.get(item.reason, item.reason)}:** {inert(item.text)}")
    return "\n".join(lines) + f"\n\n^{callout_id(page_num)}"


def item_records(items: Sequence[HiddenText], page_num: int) -> List[dict]:
    """JSON item records (kind `hidden`), text shortened like in the callout."""
    records = []
    for n, item in enumerate(items, 1):
        text = item.text if len(item.text) <= MAX_ITEM_CHARS else item.text[:MAX_ITEM_CHARS] + " …"
        records.append(
            {
                "id": f"p{page_num + 1}-h{n}",
                "kind": "hidden",
                "reason": item.reason,
                "reason_text": REASONS.get(item.reason, item.reason),
                "bbox": [round(float(v), 1) for v in item.bbox],
                "text": text,
            }
        )
    return records
