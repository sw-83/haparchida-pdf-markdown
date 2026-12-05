# SPDX-License-Identifier: AGPL-3.0-only
"""
Sidecar metadata files (`--metadata FILE`)
------------------------------------------
Metadata kept outside the PDF, matched to each converted file:

  - CSL-JSON (`.json`), BibTeX (`.bib`) and RIS (`.ris`): the export formats of
    reference managers such as Zotero, Mendeley, EndNote, Citavi and JabRef;
  - CSV (`.csv`): any register with one row per document, e.g. an office
    document list. Known columns (file, sha256, doi, title, authors, date, year,
    isbn, url, keywords, type, id, container, publisher, abstract) are mapped;
    every other column becomes a field of its own (e.g. `project`).

A record matches a PDF by SHA-256, else by file name (the `file` field of BibTeX
and RIS, the `file` column of a CSV), else by DOI. Nothing is sent anywhere.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import unquote

from .identifiers import normalize_doi, normalize_isbn
from .metadata import split_authors, split_keywords

_COMBINING = {'"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303", "c": "\u0327", "=": "\u0304"}
_ACCENT_RE = re.compile(r"\{?\\([\"'`^~=]|c\s)\s*\{?([A-Za-z])\}?\}?")
_CSV_ALIASES = {
    "file": "files", "filename": "files", "file_name": "files", "pdf": "files", "path": "files",
    "sha256": "sha256", "hash": "sha256",
    "doi": "doi", "title": "title",
    "author": "authors", "authors": "authors", "creator": "authors", "creators": "authors",
    "date": "date", "year": "year", "isbn": "isbn", "url": "url",
    "keywords": "keywords", "keyword": "keywords", "tags": "keywords",
    "type": "type", "id": "citekey", "key": "citekey", "citekey": "citekey", "citation_key": "citekey",
    "container": "container", "journal": "container", "publisher": "publisher", "abstract": "abstract",
}


def _basename(value: str) -> str:
    v = unquote(value.strip())
    v = re.sub(r"^file:/*", "/", v, flags=re.IGNORECASE)
    return re.split(r"[\\/]", v)[-1].strip().lower()


def _pdf_names(value: str) -> List[str]:
    names = []
    for m in re.finditer(r"([^;{}]*?\.pdf)\b", value or "", re.IGNORECASE):
        name = _basename(m.group(1).split(":")[-1] if not re.match(r"^[A-Za-z]:\\", m.group(1)) else m.group(1))
        if name and name not in names:
            names.append(name)
    return names


def _person(name: str) -> str:
    """'Jane Doe' -> 'Doe, Jane'; 'Doe, Jane' and single names stay as they are."""
    n = " ".join(name.split())
    if "," in n or " " not in n:
        return n
    first, _sep, last = n.rpartition(" ")
    return f"{last}, {first}"


def _date_parts(value: Any) -> Dict[str, str]:
    m = re.match(r"^\s*(\d{4})(?:[-/](\d{1,2}))?(?:[-/](\d{1,2}))?", str(value or ""))
    if not m:
        return {}
    date = m.group(1) + "".join(f"-{int(p):02d}" for p in m.groups()[1:] if p)
    return {"year": m.group(1), "date": date}


def _finish(rec: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in rec.items() if v not in (None, "", [], {})}
    if "doi" in out:
        out["doi"] = normalize_doi(out["doi"]) or out["doi"]
    if "isbn" in out:
        out["isbn"] = normalize_isbn(str(out["isbn"]).split()[0]) or str(out["isbn"])
    if "date" in out and "year" not in out:
        out.update({k: v for k, v in _date_parts(out["date"]).items() if k not in out})
    if "year" in out:
        out["year"] = str(out["year"])[:4]
    raw = json.dumps(out, sort_keys=True, ensure_ascii=False)
    out["_hash"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return out


# -- CSL-JSON ------------------------------------------------------------------------
def parse_csl_json(text: str) -> List[Dict[str, Any]]:
    data = json.loads(text)
    items = data.get("items", []) if isinstance(data, dict) else data
    records = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        authors = []
        for a in it.get("author", []) or []:
            if a.get("literal"):
                authors.append(a["literal"])
            elif a.get("family"):
                authors.append(f"{a['family']}, {a['given']}" if a.get("given") else a["family"])
        rec: Dict[str, Any] = {
            "title": it.get("title"), "authors": authors, "container": it.get("container-title"),
            "publisher": it.get("publisher"), "doi": it.get("DOI"), "isbn": it.get("ISBN"), "url": it.get("URL"),
            "keywords": split_keywords(it.get("keyword", "")), "type": it.get("type"), "citekey": it.get("id"),
            "abstract": it.get("abstract"), "language": it.get("language"),
        }
        parts = ((it.get("issued") or {}).get("date-parts") or [[]])[0]
        if parts:
            rec.update(_date_parts("-".join(str(p) for p in parts)))
        records.append(_finish(rec))
    return records


# -- BibTeX --------------------------------------------------------------------------
def _latex(value: str) -> str:
    v = _ACCENT_RE.sub(lambda m: unicodedata.normalize("NFC", m.group(2) + _COMBINING[m.group(1).strip()]), value)
    v = v.replace(r"\ss", "ß").replace(r"\&", "&").replace(r"\%", "%").replace(r"\_", "_").replace("--", "–")
    v = re.sub(r"\\[a-zA-Z]+\s*", "", v)
    return " ".join(v.replace("{", "").replace("}", "").split())


def _bib_value(text: str, i: int) -> tuple:
    """Read one field value starting at text[i]; returns (raw value, next index)."""
    parts = []
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] in "{\"":
            close = "}" if text[i] == "{" else '"'
            depth, j = 0, i
            while j < len(text):
                ch = text[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                if (close == "}" and depth == 0 and j > i) or (close == '"' and ch == '"' and j > i and depth == 0):
                    break
                j += 1
            parts.append(text[i + 1:j])
            i = j + 1
        else:
            m = re.match(r"[^,#}\s]+", text[i:])
            parts.append(m.group(0) if m else "")
            i += len(m.group(0)) if m else 0
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] == "#":
            i += 1
            continue
        return "".join(parts), i
    return "".join(parts), i


def parse_bibtex(text: str) -> List[Dict[str, Any]]:
    records = []
    for m in re.finditer(r"@(\w+)\s*[{(]\s*([^,\s]+)\s*,", text):
        etype = m.group(1).lower()
        if etype in ("comment", "string", "preamble"):
            continue
        fields: Dict[str, str] = {}
        i = m.end()
        while i < len(text):
            fm = re.match(r"\s*([A-Za-z][\w-]*)\s*=", text[i:])
            if not fm:
                break
            value, i = _bib_value(text, i + fm.end())
            fields[fm.group(1).lower()] = value
            while i < len(text) and text[i] in ", \t\r\n":
                i += 1
            if i < len(text) and text[i] in "})":
                break
        authors = [_person(_latex(a)) for a in re.split(r"\s+and\s+", fields.get("author", ""), flags=re.IGNORECASE) if a.strip()]
        rec: Dict[str, Any] = {
            "title": _latex(fields.get("title", "")), "authors": authors,
            "container": _latex(fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle") or ""),
            "publisher": _latex(fields.get("publisher") or fields.get("institution") or fields.get("organization") or ""),
            "doi": fields.get("doi"), "isbn": fields.get("isbn"), "url": fields.get("url"),
            "keywords": split_keywords(_latex(fields.get("keywords", ""))), "type": etype, "citekey": m.group(2),
            "abstract": _latex(fields.get("abstract", "")), "language": fields.get("langid") or fields.get("language"),
            "files": _pdf_names(fields.get("file", "")),
        }
        rec.update(_date_parts(fields.get("date") or fields.get("year") or ""))
        if fields.get("year") and not rec.get("year"):
            rec["year"] = fields["year"]
        records.append(_finish(rec))
    return records


# -- RIS -----------------------------------------------------------------------------
def parse_ris(text: str) -> List[Dict[str, Any]]:
    records, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  -\s?(.*)$", line)
        if not m:
            continue
        tag, value = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {"type": value, "authors": [], "keywords": [], "files": []}
        elif cur is None:
            continue
        elif tag == "ER":
            records.append(_finish(cur))
            cur = None
        elif tag in ("TI", "T1") and not cur.get("title"):
            cur["title"] = value
        elif tag in ("AU", "A1"):
            cur["authors"].append(value)
        elif tag in ("PY", "Y1", "DA") and value:
            cur.update({k: v for k, v in _date_parts(value).items() if k not in cur or tag == "DA"})
        elif tag in ("JO", "JF", "T2", "BT") and not cur.get("container"):
            cur["container"] = value
        elif tag == "PB":
            cur["publisher"] = value
        elif tag == "DO":
            cur["doi"] = value
        elif tag == "SN":
            cur.setdefault("isbn", value)
        elif tag == "UR" and not value.lower().endswith(".pdf"):
            cur.setdefault("url", value)
        elif tag == "KW":
            cur["keywords"].append(value)
        elif tag in ("AB", "N2"):
            cur.setdefault("abstract", value)
        elif tag == "ID":
            cur["citekey"] = value
        if cur is not None and tag in ("L1", "L2", "L4", "LK", "UR") and value.lower().endswith(".pdf"):
            cur["files"].append(_basename(value))
    return records


# -- CSV -----------------------------------------------------------------------------
def _column(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", name.strip().lower()).strip("_")


def parse_csv(text: str) -> List[Dict[str, Any]]:
    records = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        rec: Dict[str, Any] = {"fields": {}}
        for raw_key, value in row.items():
            if raw_key is None or value is None or not str(value).strip():
                continue
            value = str(value).strip()
            key = _column(raw_key)
            target = _CSV_ALIASES.get(key)
            if target == "files":
                rec["files"] = [_basename(v) for v in re.split(r"[;|]", value) if v.strip()]
            elif target == "authors":
                rec["authors"] = [a.strip() for a in value.split(";") if a.strip()] if ";" in value else split_authors(value)
            elif target == "keywords":
                rec["keywords"] = split_keywords(value)
            elif target == "sha256":
                rec["sha256"] = value.lower()
            elif target:
                rec[target] = value
            elif key:
                rec["fields"][key] = value
        records.append(_finish(rec))
    return records


# -- Index and matching --------------------------------------------------------------
_PARSERS = {".json": parse_csl_json, ".bib": parse_bibtex, ".ris": parse_ris, ".csv": parse_csv}


class SidecarIndex:
    def __init__(self, records: Sequence[Dict[str, Any]] = ()):
        self.records = list(records)
        self.by_sha: Dict[str, Dict[str, Any]] = {}
        self.by_file: Dict[str, Dict[str, Any]] = {}
        self.by_doi: Dict[str, Dict[str, Any]] = {}
        for rec in self.records:
            if rec.get("sha256"):
                self.by_sha.setdefault(rec["sha256"], rec)
            for name in rec.get("files", []):
                self.by_file.setdefault(name.lower(), rec)
            if rec.get("doi"):
                self.by_doi.setdefault(rec["doi"].lower(), rec)

    def __len__(self) -> int:
        return len(self.records)

    def match(self, sha: str = "", filename: str = "", doi: str = "") -> Optional[Dict[str, Any]]:
        if sha and sha.lower() in self.by_sha:
            return self.by_sha[sha.lower()]
        if filename and filename.lower() in self.by_file:
            return self.by_file[filename.lower()]
        if doi and doi.lower() in self.by_doi:
            return self.by_doi[doi.lower()]
        return None


def load_sidecars(paths: Sequence[str | Path]) -> SidecarIndex:
    """Read all sidecar files. Raises ValueError for a missing, unreadable or unsupported file."""
    records: List[Dict[str, Any]] = []
    for raw in paths or []:
        path = Path(raw).expanduser()
        parser = _PARSERS.get(path.suffix.lower())
        if parser is None:
            raise ValueError(f"Unsupported metadata file '{path.name}' (use .json CSL-JSON, .bib, .ris or .csv)")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ValueError(f"Cannot read metadata file '{path}': {exc}") from exc
        try:
            records.extend(parser(text))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Cannot parse metadata file '{path.name}': {exc}") from exc
    return SidecarIndex(records)


def as_layer(record: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A matched record as a metadata layer: known fields first, then the extra CSV columns."""
    if not record:
        return {}
    layer = {k: v for k, v in record.items() if k not in ("fields", "files", "sha256") and not k.startswith("_")}
    layer.update(record.get("fields", {}))
    return layer
