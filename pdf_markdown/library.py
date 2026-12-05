# SPDX-License-Identifier: AGPL-3.0-only
"""
Folder layer: catalog and links between the converted documents
----------------------------------------------------------------
After every `convert` (and with `python -m pdf_markdown link OUTPUT`), the
records (`<slug>/<slug>.json`) of all documents in the output folder, from
earlier runs too, are read and linked. Every link has a type and a reason, and
every rule is deterministic:

  duplicate        same PDF file (SHA-256) or the same text
  same_identifier  the same DOI, ISBN, arXiv ID or standard number in two files
  cites            a reference DOI or title, a mentioned DOI or a mentioned
                   standard number belongs to another document of the folder
  version_of       newer -> older: the same title (4 words or more) and the same
                   first author, or the same sidecar ID, in two different files
  has_<field>      a document -> the value of a sidecar field named with
                   `--link-fields` (e.g. project:p-7), shared by documents
  related          optional (`--related`): similar content by local
                   embeddings, cosine 0.80 or more (see `related.py`)

Written into `<output>/_library/`:
  catalog.jsonl    one summary line per document
  nodes.csv        documents, cited DOIs that were not converted, field values
  edges.csv        source, target, type, reason

With `--library notes` (default) each note also gets a "Linked documents"
section between `<!-- pdf_markdown:links -->` markers, rewritten only when it
changes. `--library files` leaves the notes untouched; `--library off` skips
the folder layer.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .core import log_event, write_if_changed

LIBRARY_DIR = "_library"
LIBRARY_MODES = ("notes", "files", "off")
LINKS_START = "<!-- pdf_markdown:links -->"
LINKS_END = "<!-- /pdf_markdown:links -->"
TITLE_SIMILARITY = 0.92
MIN_VERSION_TITLE_WORDS = 4
MIN_CITED_TITLE_WORDS = 5
MAX_LISTED = 25
_SECTION_RE = re.compile(r"\n*## Linked documents\n\n" + re.escape(LINKS_START) + r".*?" + re.escape(LINKS_END) + r"\n?", re.DOTALL)

LABELS = (
    ("cites", "out", "Cites"),
    ("cites", "in", "Cited by"),
    ("version_of", "out", "Older version"),
    ("version_of", "in", "Newer version"),
    ("duplicate", "both", "Duplicate"),
    ("same_identifier", "both", "Same identifier"),
    ("related", "both", "Related (similar content)"),
)


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    type: str
    reason: str = ""


def _norm_title(title: str) -> str:
    return " ".join(re.findall(r"\w+", (title or "").lower()))


def _first_author(rec: Dict[str, Any]) -> str:
    authors = (rec.get("metadata") or {}).get("authors") or []
    first = str(authors[0]) if authors else ""
    return re.split(r"[,\s]", first.strip().lower())[0] if first else ""


def _date_key(rec: Dict[str, Any]) -> str:
    meta = rec.get("metadata") or {}
    return str(meta.get("date") or meta.get("year") or (rec.get("source") or {}).get("created") or "")


def _own(rec: Dict[str, Any], kinds: Iterable[str] = ("doi", "isbn", "arxiv", "standard")) -> List[str]:
    return [f"{i['kind']}:{str(i['value']).lower()}" for i in rec.get("identifiers", []) if i.get("kind") in kinds]


def load_records(out_dir: Path) -> List[Dict[str, Any]]:
    """Records of all document folders (not `_*` or `.*`), in folder order."""
    records = []
    if not out_dir.is_dir():
        return records
    for entry in sorted(out_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        path = entry / f"{entry.name}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and str(data.get("schema", "")).startswith("pdf_markdown.document/"):
            data.setdefault("slug", entry.name)
            records.append(data)
    return records


def build_edges(records: Sequence[Dict[str, Any]], link_fields: Sequence[str] = ()) -> List[Edge]:
    """Links between the documents (and to cited DOIs or shared field values)."""
    edges: List[Edge] = []
    seen: set = set()

    def add(source: str, target: str, kind: str, reason: str, undirected: bool = False) -> None:
        if source == target:
            return
        if undirected and source > target:
            source, target = target, source
        key = (source, target, kind)
        if key not in seen:
            seen.add(key)
            edges.append(Edge(source, target, kind, reason))

    by_sha: Dict[str, List[str]] = {}
    by_text: Dict[str, List[str]] = {}
    by_ident: Dict[str, List[str]] = {}
    by_title: Dict[str, List[Dict[str, Any]]] = {}
    for r in records:
        slug = r["slug"]
        by_sha.setdefault((r.get("source") or {}).get("sha256", ""), []).append(slug)
        if r.get("text_sha256"):
            by_text.setdefault(r["text_sha256"], []).append(slug)
        for ident in _own(r):
            by_ident.setdefault(ident, []).append(slug)
        title = _norm_title(r.get("title") or (r.get("metadata") or {}).get("title", ""))
        if title:
            by_title.setdefault(title, []).append(r)

    duplicates: set = set()
    for groups, reason in ((by_sha, "same PDF file"), (by_text, "same text")):
        for key, slugs in groups.items():
            if key and len(slugs) > 1:
                for other in slugs[1:]:
                    add(slugs[0], other, "duplicate", reason, undirected=True)
                    duplicates.add(frozenset((slugs[0], other)))
    for ident, slugs in by_ident.items():
        for i, a in enumerate(slugs):
            for b in slugs[i + 1:]:
                if frozenset((a, b)) not in duplicates:
                    add(a, b, "same_identifier", ident.replace(":", " ", 1), undirected=True)

    # cites: reference DOIs, mentioned DOIs and standard numbers, reference titles
    titled = [(r["slug"], _norm_title(r.get("title", ""))) for r in records]
    for r in records:
        slug = r["slug"]
        for ref in r.get("references", []) or []:
            doi = (ref.get("doi") or "").lower()
            targets = by_ident.get(f"doi:{doi}", []) if doi else []
            for t in targets:
                add(slug, t, "cites", f"reference DOI {doi}")
            if doi and not targets:
                add(slug, f"doi:{doi}", "cites", "reference list (not converted)")
            text = _norm_title(ref.get("text", ""))
            guess = _norm_title(ref.get("title") or "")
            for other, title in titled:
                if other == slug or len(title.split()) < MIN_CITED_TITLE_WORDS:
                    continue
                if f" {title} " in f" {text} " or (guess and SequenceMatcher(None, guess, title).ratio() >= TITLE_SIMILARITY):
                    add(slug, other, "cites", "reference title")
        for m in r.get("mentions", []) or []:
            if m.get("kind") in ("doi", "standard"):
                ident = f"{m['kind']}:{str(m['value']).lower()}"
                for t in by_ident.get(ident, []):
                    add(slug, t, "cites", f"mentions {m['value']}")

    # versions: same title and first author (or same sidecar ID) in two different files
    for title, group in by_title.items():
        if len(group) < 2 or len(title.split()) < MIN_VERSION_TITLE_WORDS:
            continue
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if frozenset((a["slug"], b["slug"])) in duplicates:
                    continue
                same_author = _first_author(a) and _first_author(a) == _first_author(b)
                key_a = (a.get("metadata") or {}).get("citekey")
                same_key = key_a and key_a == (b.get("metadata") or {}).get("citekey")
                if not (same_author or same_key):
                    continue
                newer, older = (a, b) if _date_key(a) >= _date_key(b) else (b, a)
                why = "same title and first author" if same_author else "same sidecar ID"
                add(newer["slug"], older["slug"], "version_of", f"{why}; {_date_key(newer)} after {_date_key(older)}")

    # shared sidecar fields -> value nodes
    for field_name in link_fields:
        for r in records:
            value = (r.get("metadata") or {}).get(field_name)
            if value not in (None, "", []):
                add(r["slug"], f"{field_name}:{str(value).strip().lower()}", f"has_{field_name}", f"{field_name} = {value}")
    return edges


def build_graph(records: Sequence[Dict[str, Any]], link_fields: Sequence[str] = ()) -> Tuple[List[Dict[str, Any]], List[Edge]]:
    edges = build_edges(records, link_fields)
    nodes: List[Dict[str, Any]] = []
    for r in records:
        meta = r.get("metadata") or {}
        nodes.append(
            {
                "id": r["slug"], "kind": "document", "label": r.get("title", ""), "doc_id": r.get("doc_id", ""),
                "year": str(meta.get("year") or ""), "note": f"{r['slug']}/{r['slug']}.md",
            }
        )
    known = {n["id"] for n in nodes}
    titles = {}
    for r in records:
        for ref in r.get("references", []) or []:
            if ref.get("doi"):
                titles.setdefault(f"doi:{ref['doi'].lower()}", ref.get("title") or ref.get("text", "")[:120])
    for e in edges:
        if e.target not in known:
            kind = "reference" if e.target.startswith("doi:") else "value"
            nodes.append({"id": e.target, "kind": kind, "label": titles.get(e.target, e.target.split(":", 1)[1]),
                          "doc_id": "", "year": "", "note": ""})
            known.add(e.target)
    return nodes, edges


def catalog_line(r: Dict[str, Any]) -> Dict[str, Any]:
    meta = r.get("metadata") or {}
    src = r.get("source") or {}
    types: Dict[str, int] = {}
    for page in r.get("pages", []):
        types[page.get("type", "?")] = types.get(page.get("type", "?"), 0) + 1
    return {
        "slug": r["slug"], "doc_id": r.get("doc_id"), "title": r.get("title"), "authors": meta.get("authors", []),
        "year": meta.get("year"), "doi": meta.get("doi"), "identifiers": r.get("identifiers", []),
        "source": src.get("rel_path"), "sha256": src.get("sha256"), "pages": src.get("pages"), "page_types": types,
        "note": f"{r['slug']}/{r['slug']}.md", "record": f"{r['slug']}/{r['slug']}.json",
        "chunks": f"{r['slug']}/{r['slug']}.chunks.jsonl",
        "items": len(r.get("items", [])), "references": len(r.get("references", [])),
    }


def _csv_text(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


def _wikilink(slug: str, title: str) -> str:
    label = " ".join((title or slug).replace("|", "-").replace("[", "(").replace("]", ")").split())
    return f"[[{slug}|{label}]]" if label != slug else f"[[{slug}]]"


def links_section(slug: str, edges: Sequence[Edge], titles: Dict[str, str], link_fields: Sequence[str]) -> str:
    """The 'Linked documents' section of one note ('' without links)."""
    lines: List[str] = []
    for kind, direction, label in LABELS:
        others = []
        for e in edges:
            if e.type != kind or (e.target not in titles or e.source not in titles):
                continue
            if direction in ("out", "both") and e.source == slug:
                others.append(e.target)
            elif direction in ("in", "both") and e.target == slug:
                others.append(e.source)
        others = list(dict.fromkeys(others))
        if others:
            shown = ", ".join(_wikilink(o, titles[o]) for o in others[:MAX_LISTED])
            more = f" and {len(others) - MAX_LISTED} more" if len(others) > MAX_LISTED else ""
            lines.append(f"- **{label}:** {shown}{more}")
    for field_name in link_fields:
        values = [e.target for e in edges if e.source == slug and e.type == f"has_{field_name}"]
        for value_node in values:
            peers = [e.source for e in edges if e.target == value_node and e.source != slug and e.source in titles]
            if peers:
                shown = ", ".join(_wikilink(p, titles[p]) for p in peers[:MAX_LISTED])
                more = f" and {len(peers) - MAX_LISTED} more" if len(peers) > MAX_LISTED else ""
                lines.append(f"- **Same {field_name} ({value_node.split(':', 1)[1]}):** {shown}{more}")
    if not lines:
        return ""
    return "\n\n## Linked documents\n\n" + LINKS_START + "\n" + "\n".join(lines) + "\n" + LINKS_END + "\n"


def update_note_links(note: Path, section: str) -> bool:
    """Replace (or add, or remove) the note's 'Linked documents' section. True if the note changed."""
    try:
        text = note.read_text(encoding="utf-8")
    except OSError:
        return False
    base = _SECTION_RE.sub("", text).rstrip("\n") + "\n"
    new = base.rstrip("\n") + "\n" + section if section else base
    return write_if_changed(note, new)


def build_library(out_dir: Path, mode: str = "notes", link_fields: Sequence[str] = (),
                  embedder: Any = None, related_min: Optional[float] = None) -> Optional[Dict[str, int]]:
    """Rebuild `_library/` (and, with mode 'notes', the notes' link sections). None with mode 'off'.
    With an `embedder` (related.Embedder) documents with similar content are linked too, from a
    cosine similarity of `related_min` (default related.RELATED_MIN)."""
    if mode not in LIBRARY_MODES:
        raise ValueError(f"Unknown --library '{mode}' (choose from {', '.join(LIBRARY_MODES)})")
    if mode == "off":
        return None
    records = load_records(out_dir)
    nodes, edges = build_graph(records, link_fields)
    lib = out_dir / LIBRARY_DIR
    lib.mkdir(parents=True, exist_ok=True)
    if embedder is not None:
        from .related import RELATED_MIN, VECTOR_CACHE, EmbeddingError, document_vectors, related_edges

        try:
            vectors = document_vectors(out_dir, [r["slug"] for r in records], embedder, lib / VECTOR_CACHE)
            edges = edges + related_edges(vectors, embedder.model,
                                          RELATED_MIN if related_min is None else related_min)
        except EmbeddingError as exc:
            log_event(f"Related links skipped: {exc}")
    write_if_changed(lib / "catalog.jsonl", "".join(json.dumps(catalog_line(r), ensure_ascii=False) + "\n" for r in records))
    write_if_changed(lib / "nodes.csv", _csv_text(("id", "kind", "label", "doc_id", "year", "note"),
                                                  ([n["id"], n["kind"], n["label"], n["doc_id"], n["year"], n["note"]] for n in nodes)))
    write_if_changed(lib / "edges.csv", _csv_text(("source", "target", "type", "reason"),
                                                  ([e.source, e.target, e.type, e.reason] for e in edges)))
    changed = 0
    if mode == "notes":
        titles = {r["slug"]: r.get("title", "") for r in records}
        for r in records:
            note = out_dir / r["slug"] / f"{r['slug']}.md"
            if update_note_links(note, links_section(r["slug"], edges, titles, link_fields)):
                changed += 1
    doc_links = sum(1 for e in edges if ":" not in e.target)  # slugs never contain ':'; DOIs and values do
    log_event(f"Library: {len(records)} document(s), {doc_links} link(s) between them, {len(edges)} edge(s) in total")
    return {"documents": len(records), "edges": len(edges), "document_links": doc_links, "notes_changed": changed}


def check_library(out_dir: Path) -> str:
    """'' if `_library/` is consistent (or absent), else what is wrong."""
    lib = out_dir / LIBRARY_DIR
    if not (lib / "edges.csv").is_file():
        return ""
    try:
        with open(lib / "nodes.csv", encoding="utf-8", newline="") as fh:
            ids = {row["id"] for row in csv.DictReader(fh)}
        with open(lib / "edges.csv", encoding="utf-8", newline="") as fh:
            bad = [row for row in csv.DictReader(fh) if row.get("source") not in ids or row.get("target") not in ids]
    except (OSError, KeyError, csv.Error) as exc:
        return f"library files cannot be read ({exc})"
    for row in bad[:1]:
        return f"edges.csv has {len(bad)} edge(s) to unknown nodes, e.g. {row.get('source')} -> {row.get('target')}; run `link` again"
    docs = {p.name for p in out_dir.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))}
    with open(lib / "nodes.csv", encoding="utf-8", newline="") as fh:
        missing = [row["id"] for row in csv.DictReader(fh) if row.get("kind") == "document" and row["id"] not in docs]
    if missing:
        return f"nodes.csv names {len(missing)} document folder(s) that do not exist, e.g. {missing[0]}; run `link` again"
    return ""
