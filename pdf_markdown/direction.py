# SPDX-License-Identifier: AGPL-3.0-only
"""
Reading direction
-----------------
Text is written in reading order, never copied in the order the PDF draws it.

Right to left (Arabic, Hebrew). MuPDF already gives each right-to-left run in
logical order, but a line that mixes scripts comes out with its runs from left
to right ("2024 PDF <hebrew>"). In a line where right-to-left letters are the
majority, the runs are put back in reading order ("<hebrew> PDF 2024"). A run
whose characters still read left to right in the file (visual storage) is
reversed. Arabic presentation forms are mapped to their base letters (NFKC).
This is a simplified bidi pass, not the full Unicode algorithm.

Vertical CJK (writing mode 1). MuPDF gives each character of a vertical column
as its own line. The characters of a column are joined top to bottom, and the
columns are read from right to left, each as one line of text.
"""

from __future__ import annotations

import unicodedata
from typing import List, Sequence, Tuple

RTL_CLASSES = ("R", "AL")
RTL_SHARE = 0.5
VERTICAL_SHARE = 0.6
_MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")


def is_rtl(ch: str) -> bool:
    return unicodedata.bidirectional(ch) in RTL_CLASSES


def has_rtl(text: str) -> bool:
    return any(is_rtl(ch) for ch in text or "")


def rtl_dominant(text: str) -> bool:
    letters = [ch for ch in text if unicodedata.bidirectional(ch) in ("L", "R", "AL")]
    return bool(letters) and sum(1 for ch in letters if is_rtl(ch)) / len(letters) >= RTL_SHARE


def _kind(ch: str) -> str:
    cls = unicodedata.bidirectional(ch)
    if cls in RTL_CLASSES:
        return "R"
    if cls == "L":
        return "L"
    if cls in ("EN", "AN"):
        return "N"  # numbers read left to right inside right-to-left text
    return ""  # neutral: joins the run it sits in


def _runs(chars: Sequence[Tuple[str, float]]) -> List[List[Tuple[str, float]]]:
    """Split into runs of one direction; neutrals between two equal runs stay inside them."""
    runs: List[List[Tuple[str, float]]] = []
    kinds: List[str] = []
    pending: List[Tuple[str, float]] = []
    for ch, x in chars:
        kind = _kind(ch)
        if not kind:
            pending.append((ch, x))
            continue
        if kinds and kinds[-1] == kind:
            runs[-1].extend(pending)
        elif pending:
            runs.append(pending)
            kinds.append("")
        pending = []
        if kinds and kinds[-1] == kind:
            runs[-1].append((ch, x))
        else:
            runs.append([(ch, x)])
            kinds.append(kind)
    if pending:
        runs.append(pending)
    return runs


def logical_line(chars: Sequence[Tuple[str, float]]) -> str:
    """The line in reading order. `chars` = (character, x of its origin) in extraction order."""
    text = "".join(ch for ch, _x in chars)
    if not rtl_dominant(text):
        return text
    runs = _runs(chars)
    fixed = []
    for run in runs:
        run_text = "".join(ch for ch, _x in run)
        xs = [x for ch, x in run if _kind(ch) == "R"]
        if xs and len(xs) > 1 and xs[-1] > xs[0]:  # a right-to-left run stored left to right
            run_text = run_text[::-1].translate(_MIRROR)
        fixed.append((min(x for _c, x in run), run_text))
    if len(fixed) > 1 and fixed[0][0] < fixed[-1][0]:  # runs from left to right: reading order is the reverse
        fixed.reverse()
    return unicodedata.normalize("NFKC", "".join(t for _x, t in fixed))


def vertical_columns(lines: Sequence[Tuple[Tuple[float, float, float, float], str]]) -> List[Tuple[Tuple[float, ...], str]]:
    """Vertical lines (one character each, as MuPDF gives them) -> columns read right to left.

    Returns (column box, column text) in reading order."""
    columns: List[List[Tuple[Tuple[float, ...], str]]] = []
    for box, text in sorted(lines, key=lambda lt: -(lt[0][0] + lt[0][2]) / 2):
        cx = (box[0] + box[2]) / 2
        width = max(box[2] - box[0], 1.0)
        for col in columns:
            cbox = col[0][0]
            if abs((cbox[0] + cbox[2]) / 2 - cx) <= 0.5 * width:
                col.append((box, text))
                break
        else:
            columns.append([(box, text)])
    out = []
    for col in columns:
        col.sort(key=lambda lt: lt[0][1])
        box = (min(b[0] for b, _t in col), min(b[1] for b, _t in col), max(b[2] for b, _t in col), max(b[3] for b, _t in col))
        out.append((box, "".join(t for _b, t in col)))
    return out
