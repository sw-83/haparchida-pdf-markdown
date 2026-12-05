# SPDX-License-Identifier: AGPL-3.0-only
"""
Coverage self-check
-------------------
Compares what was written for a page with the PDF's own text layer, so text that
got lost on the way (a table cell, a text box, a caption) is noticed instead of
silently missing.

Both sides are split into value tokens (numbers, dates, units; see `llm_check`)
and words of three or more letters. A token counts as missing only if it is
neither among the written tokens nor anywhere in the written text with spaces
and punctuation removed, so different line breaks or word splits are not
reported as losses.

The text layer as read can itself be incomplete (empty /ActualText tags, see
`core.page_text`, or a font that maps glyphs to nothing). So the check also
counts the letters and digits the page draws, glyph by glyph from PyMuPDF's
text trace, which does not use the tags: a page is flagged when the note holds
less than 40 % of them (at least 100 drawn). Text that the converter lists
apart on purpose (hidden text) is not counted.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, List, Sequence, Tuple

from .llm_check import value_tokens, word_tokens

# A page is flagged when recall drops below these shares AND enough tokens are missing
VALUE_RECALL_MIN = 0.99
WORD_RECALL_MIN = 0.97
MIN_MISSING_VALUES = 2
MIN_MISSING_WORDS = 3
SHOW_MAX = 8
DRAWN_MIN_LETTERS = 100  # letters and digits a page must draw before the count is compared
DRAWN_MIN_SHARE = 0.4  # the note must hold at least this share of them

COVERAGE_MARKER = "> [!WARNING] Possible missing text"

_NON_ALNUM_RE = re.compile(r"[\W_]+")


def compact(text: str) -> str:
    """Lower-case letters and digits only (NFKC-normalised), for substring rescue."""
    return _NON_ALNUM_RE.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def _missing(src: Counter, out: Counter, compact_out: str) -> List[str]:
    found_nowhere = []
    for token in (src - out).elements():
        key = compact(token)
        if key and key not in compact_out:
            found_nowhere.append(token)
    return found_nowhere


def missing_tokens(source: str, output: str) -> Tuple[List[str], List[str], int, int]:
    """Values and words of `source` that are not in `output`, plus the source totals."""
    src_vals, src_words = value_tokens(source), word_tokens(source)
    compact_out = compact(output)
    lost_vals = _missing(src_vals, value_tokens(output), compact_out)
    lost_words = _missing(src_words, word_tokens(output), compact_out)
    return lost_vals, lost_words, sum(src_vals.values()), sum(src_words.values())


@dataclass
class Coverage:
    values_total: int = 0
    words_total: int = 0
    missing_values: List[str] = field(default_factory=list)
    missing_words: List[str] = field(default_factory=list)
    drawn: int = 0  # letters and digits the page draws (glyph trace)
    written: int = 0  # letters and digits of the written page

    @property
    def short(self) -> bool:
        """The note holds far fewer letters than the page draws."""
        return self.drawn >= DRAWN_MIN_LETTERS and self.written < DRAWN_MIN_SHARE * self.drawn

    @property
    def value_recall(self) -> float:
        return 1.0 - len(self.missing_values) / self.values_total if self.values_total else 1.0

    @property
    def word_recall(self) -> float:
        return 1.0 - len(self.missing_words) / self.words_total if self.words_total else 1.0

    @property
    def ok(self) -> bool:
        values_low = self.value_recall < VALUE_RECALL_MIN and len(self.missing_values) >= MIN_MISSING_VALUES
        words_low = self.word_recall < WORD_RECALL_MIN and len(self.missing_words) >= MIN_MISSING_WORDS
        return not (values_low or words_low or self.short)


def page_coverage(source: str, output: str) -> Coverage:
    """Coverage of the PDF text layer `source` by the written page `output`."""
    lost_vals, lost_words, n_vals, n_words = missing_tokens(source, output)
    return Coverage(n_vals, n_words, lost_vals, lost_words)


def drawn_letters(page: Any, skip_boxes: Sequence[Sequence[float]] = ()) -> int:
    """Letters and digits the page draws, from the glyph trace (independent of the text reading
    and of /ActualText tags). Invisible text (render mode 3, opacity 0) and glyphs whose centre
    lies in `skip_boxes` (text listed apart, such as hidden text) are not counted."""
    try:
        trace = page.get_texttrace()
    except Exception:
        return 0
    count = 0
    for span in trace:
        if span.get("type") == 3 or span.get("opacity", 1.0) == 0:
            continue
        for char in span.get("chars", ()):
            code, box = char[0], char[3]
            if code is None or code < 0 or not chr(code).isalnum():
                continue
            cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
            if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in skip_boxes):
                continue
            count += 1
    return count


def _show(items: List[str]) -> str:
    unique = list(dict.fromkeys(items))
    shown = ", ".join(f"`{t.replace('`', chr(39))}`" for t in unique[:SHOW_MAX])
    return shown + (f" … (+{len(unique) - SHOW_MAX} more)" if len(unique) > SHOW_MAX else "")


def coverage_callout(cov: Coverage) -> str:
    """Warning shown at the top of a page whose output misses text from the PDF text layer."""
    lines = [COVERAGE_MARKER]
    if cov.short:
        lines.append(
            f"> The page draws {cov.drawn} letters and digits, but this note holds only {cov.written}: "
            "text may be missing from the text layer as read. Check the page in the PDF."
        )
    parts = []
    if cov.missing_values:
        parts.append(f"values: {_show(cov.missing_values)}")
    if cov.missing_words:
        parts.append(f"words: {_show(cov.missing_words)}")
    if parts:
        recall = f"{cov.value_recall:.0%} of values and {cov.word_recall:.0%} of words found"
        lines.append(
            f"> The PDF text layer of this page has text that is not in this note ({recall}). "
            f"Missing {'; '.join(parts)}. Check the page in the PDF."
        )
    return "\n".join(lines)
