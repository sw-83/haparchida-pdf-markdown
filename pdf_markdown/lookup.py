# SPDX-License-Identifier: AGPL-3.0-only
"""
Online metadata lookup (`--lookup crossref|openalex`, off by default)
---------------------------------------------------------------------
The only feature of this tool that goes online, and only when asked for. For a
document whose DOI was found, it asks Crossref or OpenAlex for the published
metadata (title, authors, date, journal, publisher, type, subjects).

  - Only the DOI is sent (`/works/<doi>`), never any text of the PDF.
  - An optional contact e-mail for the service's "polite pool" is read from
    `PDF_MARKDOWN_LOOKUP_EMAIL`; nothing else is added to the request.
  - Answers (also "not found") are cached in the output folder
    (`.pdf_markdown_lookup.json`), so each DOI is asked once.
  - Network errors are logged and the conversion continues without the lookup.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

from . import __version__
from .core import log_event

SERVICES = ("off", "crossref", "openalex")
TIMEOUT = 10
_DOI_OK = re.compile(r"^10\.\d{4,9}/\S+$")
_ENDPOINTS = {
    "crossref": "https://api.crossref.org/works/{doi}",
    "openalex": "https://api.openalex.org/works/doi:{doi}",
}


def _person(name: str) -> str:
    n = " ".join((name or "").split())
    if "," in n or " " not in n:
        return n
    first, _sep, last = n.rpartition(" ")
    return f"{last}, {first}"


def _date(parts: Any) -> str:
    try:
        nums = [int(p) for p in (parts or [[]])[0] if p is not None]
    except (TypeError, ValueError, IndexError):
        return ""
    return "-".join([f"{nums[0]:04d}"] + [f"{n:02d}" for n in nums[1:3]]) if nums else ""


def from_crossref(msg: Dict[str, Any]) -> Dict[str, Any]:
    authors = []
    for a in msg.get("author", []) or []:
        if a.get("family"):
            authors.append(f"{a['family']}, {a['given']}" if a.get("given") else a["family"])
        elif a.get("name"):
            authors.append(a["name"])
    date = ""
    for key in ("published-print", "published-online", "issued", "created"):
        date = _date((msg.get(key) or {}).get("date-parts"))
        if date:
            break
    rec = {
        "title": (msg.get("title") or [""])[0],
        "authors": authors,
        "date": date,
        "year": date[:4],
        "container": (msg.get("container-title") or [""])[0],
        "publisher": msg.get("publisher", ""),
        "doi": (msg.get("DOI") or "").lower(),
        "isbn": (msg.get("ISBN") or [""])[0],
        "url": msg.get("URL", ""),
        "keywords": list(msg.get("subject", []) or []),
        "type": msg.get("type", ""),
        "language": msg.get("language", ""),
    }
    return {k: v for k, v in rec.items() if v}


def from_openalex(work: Dict[str, Any]) -> Dict[str, Any]:
    source = ((work.get("primary_location") or {}).get("source") or {})
    rec = {
        "title": work.get("display_name") or work.get("title") or "",
        "authors": [_person((a.get("author") or {}).get("display_name", "")) for a in work.get("authorships", []) or []],
        "date": work.get("publication_date") or "",
        "year": str(work.get("publication_year") or ""),
        "container": source.get("display_name", ""),
        "publisher": source.get("host_organization_name", ""),
        "doi": re.sub(r"^https?://doi\.org/", "", work.get("doi") or "").lower(),
        "keywords": [k.get("display_name", "") for k in work.get("keywords", []) or [] if k.get("display_name")],
        "type": work.get("type", ""),
        "language": work.get("language", ""),
    }
    rec["authors"] = [a for a in rec["authors"] if a]
    return {k: v for k, v in rec.items() if v}


class Lookup:
    """Cached DOI lookup at one service. `opener` is urllib's urlopen (replaceable in tests)."""

    def __init__(self, service: str, cache_path: Path, opener: Optional[Callable[..., Any]] = None):
        if service not in SERVICES or service == "off":
            raise ValueError(f"Unknown lookup service '{service}' (choose from crossref, openalex)")
        self.service = service
        self.cache_path = Path(cache_path)
        self.opener = opener or urllib.request.urlopen
        self.email = os.environ.get("PDF_MARKDOWN_LOOKUP_EMAIL", "").strip()
        self._changed = False
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.cache: Dict[str, Dict[str, Any]] = data.get(service, {}) if isinstance(data, dict) else {}
        self._all = data if isinstance(data, dict) else {}

    def url(self, doi: str) -> str:
        url = _ENDPOINTS[self.service].format(doi=quote(doi, safe="/"))
        return url + (f"?mailto={quote(self.email)}" if self.email else "")

    def fetch(self, doi: str) -> Dict[str, Any]:
        """Normalized metadata for `doi`, or {} (invalid DOI, not found, or offline)."""
        doi = (doi or "").strip().lower()
        if not _DOI_OK.match(doi):
            return {}
        if doi in self.cache:
            return dict(self.cache[doi])
        request = urllib.request.Request(
            self.url(doi),
            headers={"User-Agent": f"pdf_markdown/{__version__} (https://github.com/sw-83/haparchida-pdf-markdown)"},
        )
        try:
            with self.opener(request, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self.cache[doi] = {}
                self._changed = True
            else:
                log_event(f"[lookup] {self.service} answered {exc.code} for a DOI; continuing without it")
            return {}
        except (OSError, ValueError) as exc:
            log_event(f"[lookup] {self.service} not reachable ({type(exc).__name__}); continuing without it")
            return {}
        rec = from_crossref(data.get("message", {})) if self.service == "crossref" else from_openalex(data)
        self.cache[doi] = rec
        self._changed = True
        return dict(rec)

    def save(self) -> None:
        if not self._changed:
            return
        self._all[self.service] = self.cache
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.cache_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(self._all, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
        self._changed = False
