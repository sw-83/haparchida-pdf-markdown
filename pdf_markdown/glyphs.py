# SPDX-License-Identifier: AGPL-3.0-only
"""
Glyph dictionary
----------------
Two kinds of OCR page are drawn from the PDF's own glyphs, not from a photo, so
every copy of a glyph looks exactly the same. That lets the OCR readings of all
copies be pooled:

  - outlined-text: each letter is a filled vector path. The paths inside an OCR
    word box are paired with its letters, only when there are as many paths as
    letters. Each path shape takes the letter most of its readings gave (at
    least 3 readings, 60 % agreement), and words read otherwise are respelled:
    "Gebaude" becomes "Gebäude" when that "ä" shape was read as "ä" elsewhere.
    A shape read as a second letter again and again (capital I and small l look
    the same in many fonts) is left as OCR read it, from the word's context.
  - garbled: the text layer holds the right glyphs, but its font map is broken.
    Its glyphs (font, glyph id) are paired with the OCR letters the same way,
    and the whole layer is decoded with the dictionary, keeping its lines and
    blocks. The decoding is used only when at least 90 % of the inked glyphs are
    known and its words agree with the OCR text (70 %); otherwise the OCR text
    stays.

The votes are kept for the whole document, so later pages use what earlier
pages taught.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Hashable, Iterable, List, Optional, Sequence, Tuple

import pymupdf
from PIL import Image

from .core import clean_extracted_text, page_text
from .ocr import OCRResult, OCRWord, text_from_items

MIN_VOTES = 3  # readings a glyph shape needs before it respells a word
MIN_AGREEMENT = 0.6  # share of the readings that must agree
MAX_SECOND_READING = 0.05  # a second letter read this often (3+ times) means two letters share the shape
MIN_DECODED = 0.9  # share of the inked text-layer glyphs the dictionary must know
MIN_WORD_AGREEMENT = 0.7  # share of the decoded words (3+ letters) that OCR also read
MIN_LETTER_RATIO = 0.8  # the decoded text must hold at least this share of the OCR letters
WORD_PAD = 1.0  # pt added around an OCR word box
MAX_GLYPH = 40.0  # pt: larger paths are not letters
INK_LEVEL = 128  # a pixel darker than this is ink

Counts = Dict[Hashable, Counter]


@dataclass
class Glyph:
    rect: pymupdf.Rect
    key: Hashable
    origin: Tuple[float, float] = (0.0, 0.0)


# -- voting ----------------------------------------------------------------------
def count(pairs: Iterable[Tuple[str, Sequence[Hashable]]], counts: Optional[Counts] = None) -> Counts:
    """Add the readings of paired words (word, one glyph key per letter) to `counts`."""
    counts = counts if counts is not None else defaultdict(Counter)
    for word, keys in pairs:
        if len(keys) == len(word):
            for letter, key in zip(word, keys):
                counts[key][letter] += 1
    return counts


def decide(counts: Counts, min_votes: int = MIN_VOTES, one_letter_per_key: bool = False) -> Dict[Hashable, str]:
    """The letter for each key that enough readings agree on. A shape whose second reading is
    common (capital I and small l in many fonts) is left out, unless each key is known to be
    one letter (`one_letter_per_key`: a glyph id of a font)."""
    found = {}
    for key, readings in counts.items():
        total = sum(readings.values())
        ranked = readings.most_common(2)
        letter, n = ranked[0]
        if total < min_votes or n / total < MIN_AGREEMENT:
            continue
        if not one_letter_per_key and len(ranked) > 1:
            second = ranked[1][1]
            if second >= MIN_VOTES and second / total > MAX_SECOND_READING:
                continue
        found[key] = letter
    return found


def vote(pairs: Iterable[Tuple[str, Sequence[Hashable]]], min_votes: int = MIN_VOTES) -> Dict[Hashable, str]:
    """The letter for each glyph shape that enough readings agree on."""
    return decide(count(pairs), min_votes)


def respell(word: str, keys: Sequence[Hashable], found: Dict[Hashable, str]) -> str:
    """The word with each letter replaced by its glyph's letter; unchanged if the glyphs don't pair."""
    if len(keys) != len(word):
        return word
    return "".join(found.get(key, letter) for letter, key in zip(word, keys))


# -- pairing OCR words with glyphs ---------------------------------------------------
def _word_rect(item: OCRWord, scale: float) -> pymupdf.Rect:
    left, top, width, height = item.box
    rect = pymupdf.Rect(left / scale, top / scale, (left + width) / scale, (top + height) / scale)
    return rect + (-WORD_PAD, -WORD_PAD, WORD_PAD, WORD_PAD)


def pair_words(items: Sequence[OCRWord], found: Sequence[Glyph], scale: float) -> List[Tuple[int, List[Hashable]]]:
    """(word index, glyph keys left to right) for each OCR word holding exactly one glyph per letter."""
    centers = sorted(((g.rect.y0 + g.rect.y1) / 2, (g.rect.x0 + g.rect.x1) / 2, i) for i, g in enumerate(found))
    ys = [c[0] for c in centers]
    pairs = []
    for index, item in enumerate(items):
        rect = _word_rect(item, scale)
        inside = [
            found[i] for _y, x, i in centers[bisect_left(ys, rect.y0):bisect_right(ys, rect.y1)]
            if rect.x0 <= x <= rect.x1
        ]
        if len(inside) == len(item.text):
            inside.sort(key=lambda g: (g.origin[0], g.rect.x0))
            pairs.append((index, [g.key for g in inside]))
    return pairs


# -- outlined text ---------------------------------------------------------------------
def _shape(path: Dict[str, Any]) -> Hashable:
    """The outline of a glyph path relative to its box (0.1 pt), equal for every copy of the glyph."""
    r = path["rect"]
    parts = []
    for item in path["items"]:
        points = []
        for value in item[1:]:
            if isinstance(value, pymupdf.Point):
                points.append(value)
            elif isinstance(value, pymupdf.Rect):
                points += [value.tl, value.br]
            elif isinstance(value, pymupdf.Quad):
                points += [value.ul, value.lr]
        parts.append((item[0],) + tuple((round(p.x - r.x0, 1), round(p.y - r.y0, 1)) for p in points))
    return (round(r.width, 1), round(r.height, 1), tuple(parts))


def outline_glyphs(page: pymupdf.Page) -> List[Glyph]:
    """Filled paths small enough to be letters."""
    out = []
    for path in page.get_drawings():
        r = path.get("rect")
        if path.get("fill") is None or r is None or r.is_empty or r.width > MAX_GLYPH or r.height > MAX_GLYPH:
            continue
        out.append(Glyph(pymupdf.Rect(r), _shape(path), (r.x0, r.y1)))
    return out


def fix_outlined(page: pymupdf.Page, ocr: OCRResult, scale: float,
                 state: Optional[Dict[str, Any]] = None) -> Tuple[OCRResult, Dict[str, Any]]:
    """Respell OCR words of an outlined-text page by the glyph dictionary.
    Returns the result (the same object if nothing changed) and what was done."""
    if not ocr.items or ocr.error:
        return ocr, {}
    pairs = pair_words(ocr.items, outline_glyphs(page), scale)
    if not pairs:
        return ocr, {}
    state = state if state is not None else {}
    counts = count(((ocr.items[i].text, keys) for i, keys in pairs), state.setdefault("outline_votes", defaultdict(Counter)))
    found = decide(counts)
    items = list(ocr.items)
    changed = 0
    for index, keys in pairs:
        word = respell(items[index].text, keys, found)
        if word != items[index].text:
            old = items[index]
            items[index] = OCRWord(word, old.conf, old.box, old.line)
            changed += 1
    info = {"words": round(len(pairs) / len(ocr.items), 3), "changed": changed}
    if not changed:
        return ocr, info
    return OCRResult(text_from_items(items), ocr.confidence, ocr.words, ocr.error, items), info


# -- garbled text layer ----------------------------------------------------------------
def text_glyphs(page: pymupdf.Page) -> List[Glyph]:
    """The visible glyphs of the text layer, keyed by (font, glyph id)."""
    out = []
    for span in page.get_texttrace():
        if span.get("type") == 3 or span.get("opacity", 1) == 0:  # invisible text
            continue
        font = span.get("font", "")
        for _ucs, gid, origin, bbox in span.get("chars", ()):
            out.append(Glyph(pymupdf.Rect(bbox), (font, gid), (origin[0], origin[1])))
    return out


def _has_ink(image: Optional[Image.Image], rect: pymupdf.Rect, scale: float) -> bool:
    if image is None:
        return True
    box = (int(rect.x0 * scale) + 1, int(rect.y0 * scale) + 1, int(rect.x1 * scale) - 1, int(rect.y1 * scale) - 1)
    if box[2] <= box[0] or box[3] <= box[1]:
        return False
    low = image.crop(box).convert("L").getextrema()[0]
    return low < INK_LEVEL


def _center(rect: pymupdf.Rect) -> pymupdf.Point:
    return pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)


def _origin(point: Sequence[float]) -> Tuple[float, float]:
    return (round(point[0], 1), round(point[1], 1))


def _fill_unknown(chars: List[Tuple[Optional[str], pymupdf.Rect]], items: Sequence[OCRWord], scale: float) -> str:
    """A decoded line; a word holding unknown glyphs takes the OCR word read at its place."""
    words: List[List[Tuple[Optional[str], pymupdf.Rect]]] = [[]]
    for letter, rect in chars:
        if letter is not None and letter.isspace():
            words.append([])
        else:
            words[-1].append((letter, rect))
    out = []
    for word in words:
        if not word:
            continue
        if all(letter is not None for letter, _r in word):
            out.append("".join(letter for letter, _r in word))
            continue
        area = pymupdf.Rect(word[0][1])
        for _letter, rect in word[1:]:
            area |= rect
        area += (-WORD_PAD, -WORD_PAD, WORD_PAD, WORD_PAD)
        read = [w.text for w in items if area.contains(_center(_word_rect(w, scale)))]
        out.append(" ".join(read) if read else "".join(letter or "�" for letter, _r in word))
    return " ".join(out)


def decode_garbled(page: pymupdf.Page, ocr: OCRResult, image: Optional[Image.Image], scale: float,
                   state: Optional[Dict[str, Any]] = None) -> Optional[Tuple[str, float]]:
    """The text layer decoded with the glyph dictionary, and the share of inked glyphs it knew;
    None when the dictionary knows too little or its text disagrees with the OCR text."""
    if not ocr.items or ocr.error:
        return None
    trace = text_glyphs(page)
    inked = [g for g in trace if _has_ink(image, g.rect, scale)]
    if not inked:
        return None
    pairs = pair_words(ocr.items, inked, scale)
    state = state if state is not None else {}
    counts = count(((ocr.items[i].text, keys) for i, keys in pairs), state.setdefault("font_votes", defaultdict(Counter)))
    found = decide(counts, min_votes=1, one_letter_per_key=True)  # read once = as good as the OCR there
    share = sum(1 for g in inked if g.key in found) / len(inked)
    if share < MIN_DECODED:
        return None
    inked_keys = {g.key for g in inked}
    by_origin = {_origin(g.origin): g for g in trace}

    blocks = []
    for block in page_text(page, "rawdict")["blocks"]:
        if block.get("type") != 0:
            continue
        lines = []
        for line in block["lines"]:
            chars: List[Tuple[Optional[str], pymupdf.Rect]] = []
            for span in line["spans"]:
                for c in span["chars"]:
                    glyph = by_origin.get(_origin(c["origin"]))
                    if glyph is None:  # a space MuPDF added between words
                        letter = " " if c["c"].isspace() else None
                    elif glyph.key in found:
                        letter = found[glyph.key]
                    elif glyph.key not in inked_keys:  # never inked: a space glyph
                        letter = " "
                    else:
                        letter = None
                    chars.append((letter, pymupdf.Rect(c["bbox"])))
            text = " ".join(_fill_unknown(chars, ocr.items, scale).split())
            if text:
                lines.append(text)
        if lines:
            blocks.append("\n".join(lines))
    decoded = clean_extracted_text("\n\n".join(blocks)).strip()

    words = re.findall(r"\w{3,}", decoded.lower())
    read = set(re.findall(r"\w{3,}", ocr.text.lower()))
    if not words or sum(1 for w in words if w in read) / len(words) < MIN_WORD_AGREEMENT:
        return None
    if sum(ch.isalnum() for ch in decoded) < MIN_LETTER_RATIO * sum(ch.isalnum() for ch in ocr.text):
        return None
    return decoded, round(share, 3)
