# SPDX-License-Identifier: AGPL-3.0-only
"""
Check of local-LLM output against the plain extraction
------------------------------------------------------
A local model may change or invent text (for example `m2` -> `m²`, or a sentence
that is not in the PDF). Before LLM text replaces the extracted text of a page,
it is compared with that extracted text:

  - values: every token that contains a digit or a unit/currency symbol
    (`24.5`, `m2`, `m²`, `15.01.2026`, `1:100`, `20%`) must stay exactly the same,
    with nothing lost and nothing added;
  - words (pages with a real text layer only): the LLM text may not add or drop
    more than a few words (more than 2, or more than 2% of the words, fails).

On OCR pages, typical OCR confusions are forgiven: O/o and l/I inside numbers, and
words that OCR read with digits in them (`k6nnen` -> `können`), see `_misread_words`.

If the check fails, the plain extraction is kept and a warning callout that starts
with `LLM_REJECTED_MARKER` names what changed. Standard library only.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import List

LLM_REJECTED_MARKER = "> [!WARNING] LLM output not used"

# Unit, currency and math symbols that make a token a "value" even without a digit
_VALUE_SYMBOLS = set("²³¹°%‰€$£¥±×≤≥µ")
# Punctuation stripped from both ends of a token (inner characters such as `.` `:` `-` `/` stay)
_EDGE_PUNCT = ".,;:!?()[]{}\"'*_`<>«»„“”‘’"
# `### Table 1.2` headings are inserted by this converter, not taken from the PDF
_OWN_HEADING_RE = re.compile(r"(?mi)^\s*#{1,6}\s*Table\s+\d+\.\d+\s*$")
# Markdown structure that a model may add or renumber: list markers and heading hashes
_LINE_MARKUP_RE = re.compile(r"(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|\d{1,3}[.)]\s+|>\s*)+")
_HYPHEN_BREAK_RE = re.compile(r"(\w)-[ \t]*\n[ \t]*(\w)")
_WORD_RE = re.compile(r"[^\W\d_]{3,}")
_OCR_DIGIT_MAP = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1"})
# Hyphen and minus look-alikes that a model may write for `-`
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2212": "-"})
# Digits that OCR reads for letters: 0 for o/ö, 1 for l/i, 5 for s, 6 for ö/b, 8 for B
_LETTER_LIKE_DIGITS = set("01568")
_LETTER_WORD_RE = re.compile(r"[^\W\d_]{3,}")

WORD_LIMIT_MIN = 2
WORD_LIMIT_SHARE = 0.02
SHOW_MAX = 8


def _prepare(text: str) -> str:
    text = _OWN_HEADING_RE.sub("", text or "")
    text = _HYPHEN_BREAK_RE.sub(r"\1\2", text)
    return _LINE_MARKUP_RE.sub("", text)


def value_tokens(text: str, ocr: bool = False) -> Counter:
    """Tokens that carry a number, date, unit or currency, counted."""
    tokens: Counter = Counter()
    for raw in _prepare(text).replace("\\|", " ").replace("|", " ").split():
        tok = raw.strip(_EDGE_PUNCT).translate(_DASHES)
        if not tok:
            continue
        has_digit = any(ch.isdigit() for ch in tok)
        if not has_digit and not any(ch in _VALUE_SYMBOLS for ch in tok):
            continue
        if ocr and has_digit:
            # Typical OCR confusions inside numbers: O/o for 0, l/I for 1
            tok = tok.translate(_OCR_DIGIT_MAP)
        tokens[tok] += 1
    return tokens


def word_tokens(text: str) -> Counter:
    """Letter-only words of 3+ letters, casefolded, with line-end hyphens joined."""
    return Counter(w.casefold() for w in _WORD_RE.findall(_prepare(text)))


@dataclass
class LLMCheck:
    ok: bool
    lost: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    new_words: List[str] = field(default_factory=list)
    lost_words: List[str] = field(default_factory=list)


def _expand(counter: Counter) -> List[str]:
    return [tok for tok, n in counter.items() for _ in range(n)]


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _misread_words(lost: List[str], source: str, output: str) -> List[str]:
    """OCR pages: drop from `lost` the "values" that are words OCR read with digits in them.

    A lost token such as `k6nnen` counts as a misread word when it has at least 2 letters,
    its digits are all letter look-alikes (0 1 5 6 8), and the model's text has one more
    of a close real word (`können`): edit distance at most the number of digits, and not
    shorter than the token minus (digits - 1). When every digit sits inside the word, one
    more edit and one character less are allowed, because OCR often reads one letter as
    two characters (`k6dnnen`, `k6énnen` -> `können`). `Win10` -> `Win`, `DIN5` -> `DIN`
    or `Covid19` -> `Covid` therefore still count as lost values.
    """
    src_words = Counter(w.casefold() for w in _LETTER_WORD_RE.findall(source))
    spare = Counter(w.casefold() for w in _LETTER_WORD_RE.findall(output)) - src_words
    kept: List[str] = []
    for tok in lost:
        digits = [ch for ch in tok if ch.isdigit()]
        letters = sum(ch.isalpha() for ch in tok)
        match = None
        if digits and letters >= 2 and set(digits) <= _LETTER_LIKE_DIGITS and all(ch.isalnum() or ch == "-" for ch in tok):
            low = tok.casefold()
            inside = not tok[0].isdigit() and not tok[-1].isdigit()
            slack = 1 if inside else 0
            for word in spare:
                if spare[word] <= 0 or len(word) < len(tok) - (len(digits) - 1) - slack:
                    continue
                if _edit_distance(low, word.translate(_OCR_DIGIT_MAP)) <= len(digits) + slack:
                    match = word
                    break
        if match:
            spare[match] -= 1
        else:
            kept.append(tok)
    return kept


def check_llm_text(
    source: str,
    output: str,
    *,
    ocr: bool = False,
    words: bool = False,
    allow_lost: bool = False,
    reference: str = "",
) -> LLMCheck:
    """Compare LLM `output` with the plain `source` extraction.

    ocr:        source is an OCR draft (digit confusions O/o->0, l/I->1 are forgiven,
                and words read with digits in them may be corrected)
    words:      also check added/dropped words (pages with a real text layer)
    allow_lost: the output is a summary (figure description): only added values fail
    reference:  more text from the same PDF page (its text layer). Values and words
                that appear there may be added, so the model can restore text that the
                extraction missed, but nothing that is not on the page.
    """
    src_vals, out_vals = value_tokens(source, ocr), value_tokens(output, ocr)
    allowed_vals = src_vals | value_tokens(reference, ocr) if reference else src_vals
    lost = [] if allow_lost else _expand(src_vals - out_vals)
    if ocr and lost:
        lost = _misread_words(lost, source, output)
    added = _expand(out_vals - allowed_vals)
    ok = not lost and not added

    new_words: List[str] = []
    lost_words: List[str] = []
    if words:
        src_words, out_words = word_tokens(source), word_tokens(output)
        allowed_words = src_words | word_tokens(reference) if reference else src_words
        limit = max(WORD_LIMIT_MIN, int(WORD_LIMIT_SHARE * sum(src_words.values())))
        extra, missing = out_words - allowed_words, src_words - out_words
        if sum(extra.values()) > limit:
            new_words = list(extra)
        if sum(missing.values()) > limit:
            lost_words = list(missing)
        ok = ok and not new_words and not lost_words
    return LLMCheck(ok, lost, added, new_words, lost_words)


def _show(items: List[str]) -> str:
    shown = ", ".join(f"`{t.replace('`', chr(39))}`" for t in items[:SHOW_MAX])
    return shown + (f" … (+{len(items) - SHOW_MAX} more)" if len(items) > SHOW_MAX else "")


def rejection_callout(result: LLMCheck, subject: str = "page") -> str:
    """Warning callout that explains why LLM output was not used."""
    parts = []
    if result.lost:
        parts.append(f"lost: {_show(result.lost)}")
    if result.added:
        parts.append(f"added: {_show(result.added)}")
    if result.new_words:
        parts.append(f"new words: {_show(result.new_words)}")
    if result.lost_words:
        parts.append(f"dropped words: {_show(result.lost_words)}")
    detail = "; ".join(parts)
    if subject == "figure":
        reason = f"The figure description from the local LLM named values that are not in the figure ({detail}), so it is not shown."
    else:
        reason = f"The local LLM changed this page ({detail}), so the plain extraction is shown."
    return f"{LLM_REJECTED_MARKER}\n> {reason}"


def use_checked_llm_text(source: str, refined: str | None, *, ocr: bool = False, words: bool = False) -> str:
    """Return `refined` if it passes the check, else the warning callout plus the plain `source`."""
    if not refined:
        return source
    result = check_llm_text(source, refined, ocr=ocr, words=words)
    if result.ok:
        return refined
    callout = rejection_callout(result)
    return f"{callout}\n\n{source}" if source else callout
