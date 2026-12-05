# SPDX-License-Identifier: AGPL-3.0-only
"""
Numbered clauses
----------------
Standards, contracts, laws and specifications are organised in numbered
clauses ("5", "5.2", "5.2.1", "§ 12", "Art. 3", "Annex A", "A.1"). This pass
finds those clause lines in the final page text (after the optional LLM step)
and keeps the structure:

  - the number is kept exactly as printed;
  - the line becomes a heading of level min(2 + depth, 6) ("5" -> ###, "5.2" -> ####);
  - the clause tree (number, title, page, parent) goes into the JSON record,
    each clause with the ID `c-5-2-1` and an anchor to its heading.

A line counts as a clause only if it starts a paragraph (or follows a finished
sentence), has at most 15 words and a title that starts with a letter (not a
unit such as "m" or "kg"), and its number follows plausibly on the clause
before it: the next sibling (5.2 -> 5.3), the first child (5.2 -> 5.2.1) or
the next clause of a parent (5.2.1 -> 5.3 or 6). Lines in tables, callouts,
code and lists are left alone.

Table-of-contents entries (four or more clause lines on a page that end with a
page number) are skipped. The whole set is used only if at least three clauses are found and the set is
more than a plain one-level list: some clause has a sub-number (5.2), or the
document uses §, Art. or Annex numbering. Otherwise nothing is changed.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_WORDS = 15
MIN_CLAUSES = 3
WINDOW = 200  # candidates looked back on when chaining clause numbers
TOC_MIN_ENTRIES = 4
_TOC_ENTRY_RE = re.compile(r"(?:\s|\.{2,}|…)\s*\d{1,4}$")
_UNITS = {
    "m", "cm", "mm", "km", "m2", "m²", "m3", "m³", "kg", "g", "t", "kn", "n", "kpa", "mpa", "pa", "w", "kw", "kwh",
    "v", "a", "h", "min", "s", "%", "°c", "k", "l", "db", "lx", "x", "bis", "to", "und", "and", "or", "oder",
}
_CLAUSE_RE = re.compile(
    r"^(?P<hashes>#{3,6}\s+)?(?P<num>"
    r"§\s*\d{1,4}[a-z]?"
    r"|(?:Art\.|Artikel|Article)\s*\d{1,4}[a-z]?"
    r"|(?:Annex|Anhang|Anlage|Appendix)\s+[A-Z0-9]{1,3}"
    r"|[A-Z](?:\.\d{1,3}){1,5}"
    r"|\d{1,2}(?:\.\d{1,3}){0,5}"
    r")(?P<dot>\.?)\s+(?P<title>\S.*?)\s*$"
)
_SKIP_RE = re.compile(r"^\s*(?:\||>|```|~~~|!\[|\[\[(?:TABLE|FIGURE)\b|[-*+]\s|\d+\)\s|\^)")
_PLACEHOLDER_RE = re.compile(r"^\s*\[\[(?:TABLE|FIGURE)\s[^\]]+\]\]\s*$")


def _parts(num: str) -> Tuple[str, Tuple[int, ...]]:
    """('numeric'|'letter'|'section'|'article'|'annex', number parts)."""
    if num.startswith("§"):
        return "section", (int(re.sub(r"\D", "", num.split()[-1] if " " in num else num[1:]) or 0),)
    if num.lower().startswith(("art", "artikel")):
        return "article", (int(re.findall(r"\d+", num)[0]),)
    if num.split()[0] in ("Annex", "Anhang", "Anlage", "Appendix"):
        label = num.split()[-1]
        return "annex", ((ord(label[0]) - 64) if label[0].isalpha() else int(re.findall(r"\d+", label)[0]),)
    if num[0].isalpha():
        head, *rest = num.split(".")
        return "letter", (ord(head) - 64,) + tuple(int(p) for p in rest)
    return "numeric", tuple(int(p) for p in num.split("."))


def _follows(prev: Optional[Tuple[str, Tuple[int, ...]]], cur: Tuple[str, Tuple[int, ...]]) -> bool:
    if prev is None:
        return True
    pk, pp = prev
    ck, cp = cur
    if ck in ("section", "article", "annex"):
        return ck != pk or cp[0] >= pp[0]
    if ck != pk:  # numbered clauses followed by an annex sub-clause (A.1), or back
        return cp[-1] == 1 or len(cp) == 1
    if cp == pp + (1,):  # first child
        return True
    for k in range(len(pp), 0, -1):  # next sibling, or the next clause of a parent
        if cp == pp[: k - 1] + (pp[k - 1] + 1,):
            return True
    return False


def _longest_chain(found: List[Tuple[int, int, int, Dict[str, Any]]]) -> List[Tuple[int, int, int, Dict[str, Any]]]:
    """The longest run of candidates in which each number follows plausibly on the one before
    (stray numbered lines drop out). Looks back over the last WINDOW candidates."""
    keys = [(c["kind"], c["parts"]) for *_pos, c in found]
    best = [1] * len(found)
    back: List[Optional[int]] = [None] * len(found)
    for i in range(len(found)):
        for j in range(max(0, i - WINDOW), i):
            if best[j] + 1 > best[i] and _follows(keys[j], keys[i]):
                best[i], back[i] = best[j] + 1, j
    if not found:
        return []
    end = max(range(len(found)), key=lambda k: (best[k], -k))
    chain = []
    cur: Optional[int] = end
    while cur is not None:
        chain.append(found[cur])
        cur = back[cur]
    return chain[::-1]


def _clause_id(num: str) -> str:
    kind, _parts_ = _parts(num)
    digits = re.findall(r"[A-Za-z]+|\d+", num)
    if kind == "section":
        return "c-s" + "".join(re.findall(r"\d+[a-z]?", num))
    if kind == "article":
        return "c-art" + "".join(re.findall(r"\d+[a-z]?", num))
    if kind == "annex":
        return "c-annex-" + num.split()[-1].lower()
    return "c-" + "-".join(d.lower() for d in digits)


def _candidate(line: str) -> Optional[Dict[str, Any]]:
    if _SKIP_RE.match(line):
        return None
    m = _CLAUSE_RE.match(line.strip())
    if not m:
        return None
    num, title = m.group("num"), m.group("title")
    words = (num + " " + title).split()
    first = title.split()[0].lower().strip(".,;:()")
    if len(words) > MAX_WORDS or not title[0].isalpha() or first in _UNITS:
        return None
    kind, parts = _parts(num)
    if kind == "numeric" and m.group("dot") and len(parts) == 1 and len(words) <= 3:
        pass  # "1. Concrete": still a candidate; a plain list is rejected as a whole set
    return {"number": num, "title": title.rstrip(), "kind": kind, "parts": parts,
            "depth": len(parts) if kind in ("numeric", "letter") else 1,
            "text": f"{num}{m.group('dot')} {title}".strip()}


def _paragraphs(text: str) -> List[List[str]]:
    return [p.split("\n") for p in re.split(r"\n\s*\n", text)]


def apply_to_texts(texts: Sequence[str], slug: str = "", pages: Optional[Sequence[int]] = None
                   ) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Find the clauses in page texts (in order). Returns (new texts, clause tree)."""
    found = []  # (text index, paragraph index, line index, candidate)
    for ti, text in enumerate(texts):
        in_code = False
        for pi, para in enumerate(_paragraphs(text)):
            for li, line in enumerate(para):
                if line.strip().startswith(("```", "~~~")):
                    in_code = not in_code
                if in_code:
                    continue
                if li > 0 and not re.search(r"[.;!?]\s*$", para[li - 1]):
                    continue  # inside a paragraph, after an unfinished sentence
                cand = _candidate(line)
                if cand is not None:
                    found.append((ti, pi, li, cand))
    # A table of contents: several clause lines on one page that end with a page number
    toc_pages = {ti for ti in range(len(texts))
                 if sum(1 for t, *_x, c in found if t == ti and _TOC_ENTRY_RE.search(c["title"])) >= TOC_MIN_ENTRIES}
    found = [f for f in found if not (f[0] in toc_pages and _TOC_ENTRY_RE.search(f[3]["title"]))]
    found = _longest_chain(found)
    cands = [c for *_pos, c in found]
    if len(cands) < MIN_CLAUSES or not any(c["depth"] >= 2 or c["kind"] in ("section", "article", "annex") for c in cands):
        return list(texts), []

    # Rewrite: each clause line becomes its own heading paragraph
    by_text: Dict[int, Dict[Tuple[int, int], Dict[str, Any]]] = {}
    for ti, pi, li, cand in found:
        by_text.setdefault(ti, {})[(pi, li)] = cand
    out = []
    for ti, text in enumerate(texts):
        marks = by_text.get(ti)
        if not marks:
            out.append(text)
            continue
        new_paras = []
        for pi, para in enumerate(_paragraphs(text)):
            current: List[str] = []
            for li, line in enumerate(para):
                cand = marks.get((pi, li))
                if cand is None:
                    current.append(line)
                    continue
                if current:
                    new_paras.append("\n".join(current))
                    current = []
                new_paras.append("#" * min(2 + cand["depth"], 6) + " " + cand["text"])
            if current:
                new_paras.append("\n".join(current))
        out.append("\n\n".join(new_paras))

    tree: List[Dict[str, Any]] = []
    stack: List[Dict[str, Any]] = []
    for ti, _pi, _li, cand in found:
        while stack and stack[-1]["depth"] >= cand["depth"]:
            stack.pop()
        cid = _clause_id(cand["number"])
        entry = {
            "id": cid,
            "number": cand["number"],
            "title": cand["title"],
            "page": (pages[ti] if pages is not None else ti + 1),
            "depth": cand["depth"],
            "parent": stack[-1]["id"] if stack else None,
            "anchor": f"{slug}#{cand['text']}" if slug else f"#{cand['text']}",
        }
        tree.append(entry)
        stack.append(entry)
    return out, tree


def apply(results: Sequence[Any], slug: str) -> List[Dict[str, Any]]:
    """Clause pass over the page results (bodies changed in place). Returns the clause tree."""
    pages = [r for r in results if not r.out_of_scope]
    bodies, tree = apply_to_texts([r.body or "" for r in pages], slug, [r.page_num + 1 for r in pages])
    for r, body in zip(pages, bodies):
        r.body = body
    return tree
