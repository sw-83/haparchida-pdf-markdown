# SPDX-License-Identifier: AGPL-3.0-only
"""
Identifiers found in a document's text (offline)
------------------------------------------------
DOI, ISBN-10/13 and ISSN (each with its checksum), arXiv IDs, standard numbers
(DIN, EN, ISO, IEC, VDI, VDE, ASTM, BS, ANSI, NFPA, ASHRAE, ÖNORM, SIA) and URLs.

`document_identifiers` separates the document's own identifiers (its DOI on the
first pages, the ISBN of a book's imprint page, the number of a standard on its
cover) from the ones it only mentions (cited DOIs, referenced standards).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+)", re.IGNORECASE)
_ISBN_RE = re.compile(r"\bISBN(?:-1[03])?:?\s*((?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dXx])(?![\dXx])")
_ISSN_RE = re.compile(r"\bISSN:?\s*(\d{4}-?\d{3}[\dXx])\b")
_ARXIV_RE = re.compile(r"\barXiv:\s*(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", re.IGNORECASE)
_STANDARD_RE = re.compile(
    r"\b((?:DIN|ÖNORM|BS|SN)(?:\s+(?:EN|ISO|IEC|VDE|SPEC))*|EN(?:\s+(?:ISO|IEC))?|ISO(?:/IEC)?(?:/T[RS])?"
    r"|IEC|VDI|VDE|ASTM|ANSI|NFPA|ASHRAE|SIA)\s+([A-Z]?\d{2,6}(?:-\d{1,3})*)\b"
)
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_DOI_HOSTS = ("doi.org/", "dx.doi.org/")


@dataclass(frozen=True)
class Identifier:
    kind: str  # doi, isbn, issn, arxiv, standard, url
    value: str

    def as_dict(self) -> dict:
        return {"kind": self.kind, "value": self.value}

    def __str__(self) -> str:
        return f"{self.kind}:{self.value}"


def _trim(value: str) -> str:
    """Drop trailing punctuation and unbalanced closing brackets."""
    while value:
        last = value[-1]
        if last in ".,;:'\"":
            value = value[:-1]
        elif last in ")]}" and value.count({")": "(", "]": "[", "}": "{"}[last]) < value.count(last):
            value = value[:-1]
        else:
            break
    return value


def normalize_doi(value: str) -> str:
    v = (value or "").strip()
    v = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", v, flags=re.IGNORECASE)
    m = _DOI_RE.search(v)
    return _trim(m.group(1)).lower() if m else ""


def _isbn_ok(digits: str) -> bool:
    if len(digits) == 13 and digits.isdigit():
        return sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits)) % 10 == 0
    if len(digits) == 10 and digits[:9].isdigit() and (digits[9].isdigit() or digits[9] == "X"):
        total = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(digits))
        return total % 11 == 0
    return False


def normalize_isbn(value: str) -> str:
    digits = re.sub(r"[^\dXx]", "", value or "").upper()
    return digits if _isbn_ok(digits) else ""


def _issn_ok(value: str) -> bool:
    digits = value.replace("-", "").upper()
    if len(digits) != 8 or not digits[:7].isdigit():
        return False
    check = (11 - sum((8 - i) * int(d) for i, d in enumerate(digits[:7])) % 11) % 11
    return digits[7] == ("X" if check == 10 else str(check))


def find_identifiers(text: str) -> List[Identifier]:
    """All identifiers in `text`, once each, in order of first appearance."""
    found: List[Identifier] = []

    def add(kind: str, value: str) -> None:
        ident = Identifier(kind, value)
        if value and ident not in found:
            found.append(ident)

    text = text or ""
    for m in _DOI_RE.finditer(text):
        add("doi", _trim(m.group(1)).lower())
    for m in _ISBN_RE.finditer(text):
        add("isbn", normalize_isbn(m.group(1)))
    for m in _ISSN_RE.finditer(text):
        raw = m.group(1).upper()
        if _issn_ok(raw):
            add("issn", raw if "-" in raw else f"{raw[:4]}-{raw[4:]}")
    for m in _ARXIV_RE.finditer(text):
        add("arxiv", m.group(1))
    for m in _STANDARD_RE.finditer(text):
        add("standard", " ".join(f"{m.group(1)} {m.group(2)}".split()))
    for m in _URL_RE.finditer(text):
        url = _trim(m.group(0))
        if not any(host in url.lower() for host in _DOI_HOSTS):
            add("url", url)
    return found


def document_identifiers(
    page_texts: Sequence[str],
    title: str = "",
    known_doi: str = "",
    own_texts: Optional[Sequence[str]] = None,
    link_uris: Iterable[str] = (),
) -> Tuple[List[Identifier], List[Identifier]]:
    """(own identifiers, mentioned identifiers) of a document.

    Own: `known_doi` (from XMP) or the first DOI of pages 1-2; ISBN and ISSN of pages 1-4;
    arXiv IDs of page 1; a standard number in the title or in the first line of page 1.
    `own_texts` are the page texts without the reference list (default: `page_texts`).
    """
    texts = list(own_texts if own_texts is not None else page_texts)
    own: List[Identifier] = []

    def add_own(ident: Identifier) -> None:
        if ident not in own:
            own.append(ident)

    doi = normalize_doi(known_doi)
    if not doi:
        for text in texts[:2]:
            dois = [x for x in find_identifiers(text) if x.kind == "doi"]
            if dois:
                doi = dois[0].value
                break
    if doi:
        add_own(Identifier("doi", doi))
    for text in texts[:4]:
        for ident in find_identifiers(text):
            if ident.kind in ("isbn", "issn"):
                add_own(ident)
    for ident in find_identifiers(texts[0] if texts else ""):
        if ident.kind == "arxiv":
            add_own(ident)
    first_line = next((ln for ln in (texts[0] if texts else "").splitlines() if ln.strip()), "")
    for ident in find_identifiers(f"{title}\n{first_line}"):
        if ident.kind == "standard":
            add_own(ident)

    mentions: List[Identifier] = []
    for text in list(page_texts) + ["\n".join(link_uris)]:
        for ident in find_identifiers(text):
            if ident not in own and ident not in mentions:
                mentions.append(ident)
    return own, mentions
