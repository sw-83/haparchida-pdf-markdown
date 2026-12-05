# SPDX-License-Identifier: AGPL-3.0-only
"""
Reference lists (best effort, offline)
--------------------------------------
Finds a section headed "References", "Bibliography", "Literatur", "Quellen",
"Works Cited" (and similar) and splits it into entries: by `[1]` / `1.`
numbering when the list is numbered, else by blank lines or by lines that
start with an author name. Each entry keeps its full text, plus the DOI, the
year and a best guess of the title when they can be found. The folder layer
uses the DOIs and titles to link documents that cite each other.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

from .identifiers import normalize_doi

_HEADING_RE = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?(?:\d+(?:\.\d+)*\.?[ \t]+)?(?:\*\*)?"
    r"(references|reference list|bibliography|literature|literature cited|works cited|literatur"
    r"|literaturverzeichnis|quellen|quellenverzeichnis|bibliographie|références|bibliografía|bibliografia)"
    r"(?:\*\*)?[ \t]*:?[ \t]*$"
)
_STOP_RE = re.compile(
    r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?(?:appendix|appendices|anhang|anlage|annex|supplementary|acknowledge?ments?|danksagung)\b"
)
_NUMBERED_RE = re.compile(r"(?m)^[ \t]*(?:\[(\d{1,3})\]|(\d{1,3})[.)])[ \t]+")
_AUTHOR_START_RE = re.compile(r"^[A-ZÄÖÜÉ][\w'’-]+,\s+[A-ZÄÖÜÉ]")
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})[a-z]?\b")
_TITLE_AFTER_YEAR_RE = re.compile(r"\(?(?:19|20)\d{2}[a-z]?\)?[.:,]\s+(.+?[^A-Z])[.?!](?:\s|$)")
_QUOTED_TITLE_RE = re.compile(r"[“\"]([^”\"]{8,200})[”\"]")


def _section_text(page_texts: Sequence[str]) -> List[tuple]:
    """(page, text) parts from the reference heading up to the next appendix-like heading."""
    parts: List[tuple] = []
    started = False
    for pno, text in enumerate(page_texts, 1):
        if not started:
            m = _HEADING_RE.search(text or "")
            if not m:
                continue
            started = True
            text = text[m.end():]
        stop = _STOP_RE.search(text or "")
        if stop:
            parts.append((pno, text[:stop.start()]))
            break
        parts.append((pno, text))
    return parts


def _split_entries(parts: List[tuple]) -> List[tuple]:
    joined = ""
    starts: List[tuple] = []  # (offset, page)
    for pno, text in parts:
        starts.append((len(joined), pno))
        joined += (text or "") + "\n"

    def page_at(offset: int) -> int:
        page = starts[0][1] if starts else 1
        for off, pno in starts:
            if off <= offset:
                page = pno
        return page

    numbered = list(_NUMBERED_RE.finditer(joined))
    entries: List[tuple] = []
    if len(numbered) >= 2:
        for i, m in enumerate(numbered):
            end = numbered[i + 1].start() if i + 1 < len(numbered) else len(joined)
            entries.append((page_at(m.start()), joined[m.end():end]))
        return entries
    offset = 0
    for block in re.split(r"\n[ \t]*\n", joined):
        lines = [ln for ln in block.split("\n") if ln.strip()]
        current: List[str] = []
        current_at = offset
        for line in lines:
            if current and _AUTHOR_START_RE.match(line.strip()) and current[-1].rstrip().endswith("."):
                entries.append((page_at(current_at), "\n".join(current)))
                current, current_at = [], offset + block.find(line)
            current.append(line)
        if current:
            entries.append((page_at(current_at), "\n".join(current)))
        offset += len(block) + 2
    return entries


def _guess_title(text: str) -> str:
    m = _QUOTED_TITLE_RE.search(text)
    if m:
        return m.group(1).strip()
    m = _TITLE_AFTER_YEAR_RE.search(text)
    return m.group(1).strip() if m else ""


def find_references(page_texts: Sequence[str]) -> List[Dict[str, Optional[str]]]:
    """Entries of the document's reference list (empty without a reference heading)."""
    parts = _section_text(page_texts)
    if not parts:
        return []
    refs = []
    for page, raw in _split_entries(parts):
        text = " ".join(raw.split())
        if len(text) < 15:
            continue
        year = _YEAR_RE.search(text)
        refs.append(
            {
                "page": page,
                "text": text,
                "doi": normalize_doi(text) or None,
                "year": year.group(1) if year else None,
                "title": _guess_title(text) or None,
            }
        )
    return refs


def without_references(page_texts: Sequence[str]) -> List[str]:
    """The page texts with the reference list cut off (for finding the document's own identifiers)."""
    out: List[str] = []
    cut = False
    for text in page_texts:
        if cut:
            out.append("")
            continue
        m = _HEADING_RE.search(text or "")
        if m:
            out.append(text[:m.start()])
            cut = True
        else:
            out.append(text or "")
    return out
