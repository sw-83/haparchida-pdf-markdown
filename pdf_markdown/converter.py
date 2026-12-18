# SPDX-License-Identifier: AGPL-3.0-only
"""
PDF -> Markdown conversion
--------------------------
For every PDF:
  1. classify each page (see `classifier.PAGE_TYPES`);
  2. extract it: text layer, OCR, or a notice (and preview) for pages that are not converted;
  3. join tables that run over a page break, write each table as CSV and check it;
  4. check each text-layer page against the PDF's own text (coverage);
  5. optionally correct pages with a local LLM (checked, see `correction.py`);
  6. add the page extras (form fields, XFA form data, hidden text listed apart);
  7. put tables, figures and annotations in place, add the block IDs and citation
     links (see `linkage.py`) and write

    <output>/<doc_slug>/<doc_slug>.md
    <output>/<doc_slug>/<doc_slug>.json              (the document record)
    <output>/<doc_slug>/<doc_slug>.chunks.jsonl      (the note cut into chunks)
    <output>/<doc_slug>/<doc_slug>_annotations.md   (only if the PDF has annotations)
    <output>/<doc_slug>/assets/...                   (images, deduplicated by SHA-256)
    <output>/<doc_slug>/tables/...                   (one CSV per table)

After the run the folder layer links the documents of the output folder
(`<output>/_library/`, see `library.py`).

An incremental cache (`<output>/.pdf_markdown_cache.json`, keyed by document
folder, SHA-256 and mode) skips unchanged PDFs. The output never contains absolute
paths: sources are named relative to the input folder that was given.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import pymupdf

from . import __version__
from .annotations import (
    collect_annotations,
    count_annotations,
    inline_annotations,
    page_annotation_block,
    write_annotation_note,
)
from .assets import reset_registry
from .classifier import TEXT_LAYER_TYPES, classify_page_from_profile, profile_page
from .layouts import SLIDE_KINDS
from .layouts import analyze as analyze_layout
from .core import (
    dump_frontmatter,
    log_event,
    sanitize_doc_stem,
    set_log_file,
    set_ocr_lang,
    sha256_file,
    write_if_changed,
)
from . import clauses, forms
from . import hidden as hidden_text
from .correction import describe_figures, run_corrections
from . import core
from .coverage import Coverage, compact, coverage_callout, drawn_letters, page_coverage
from .extractors import ENGINES, get_extractor
from .extractors.common import Options, PageContext, PageResult, page_header
from .linkage import (
    DOC_SCHEMA,
    ItemIndex,
    build_items_and_chunks,
    doc_id_of,
    link_citations,
    note_citations,
    page_records,
    plain_text,
    write_exports,
)
from .identifiers import document_identifiers
from .library import LIBRARY_MODES, build_library
from .related import Embedder
from .llm import get_llm_handler
from .lookup import SERVICES as LOOKUP_SERVICES
from .lookup import Lookup
from .metadata import merge as merge_metadata
from .metadata import read_pdf_metadata
from .references import find_references, without_references
from .sidecar import SidecarIndex, as_layer, load_sidecars
from .structure import analyze as analyze_structure
from .tables import check_table, clear_old_csvs, join_continued_tables, join_side_by_side_tables, write_csv

CACHE_NAME = ".pdf_markdown_cache.json"
LOOKUP_CACHE_NAME = ".pdf_markdown_lookup.json"
LOG_NAME = "_pdf_markdown.log"
CACHE_VERSION = 3
LLM_PAGE_MODES = ("auto", "all")
IMAGE_TEXT_MODES = ("auto", "ocr", "off")
OCR_LOW_CONFIDENCE = 70.0


@dataclass
class Target:
    pdf: Path
    rel: str  # shown in the output: relative to the input folder, or just the file name
    prefix: str  # slug prefix built from sub-folders ("" for top level)


# -- Discovery -----------------------------------------------------------------
def discover_targets(
    inputs: Sequence[str | Path], output_dir: Optional[Path] = None, inside: Optional[Sequence[Path]] = None,
) -> Tuple[List[Target], List[str]]:
    """Expand files and folders (recursively) into PDF targets. Returns (targets, problems).

    `inside`: the only folders a file may lie in, also one reached through a symbolic link (for the MCP server)."""
    targets: List[Target] = []
    problems: List[str] = []
    out_resolved = output_dir.resolve() if output_dir else None
    seen: Set[Path] = set()

    for raw in inputs:
        in_path = Path(raw).expanduser().resolve()
        if in_path.is_file() and in_path.suffix.lower() == ".pdf":
            if in_path not in seen:
                seen.add(in_path)
                targets.append(Target(in_path, in_path.name, ""))
        elif in_path.is_dir():
            for sub in sorted(in_path.rglob("*")):
                if not sub.is_file() or sub.suffix.lower() != ".pdf":
                    continue
                rel_parts = sub.relative_to(in_path).parts
                if any(part.startswith(".") for part in rel_parts):
                    continue
                if out_resolved and (sub == out_resolved or out_resolved in sub.parents):
                    continue
                if sub in seen:
                    continue
                if inside is not None and not any(root in sub.resolve().parents for root in inside):
                    problems.append(f"Left out, a link to a file outside the allowed folders: {sub.relative_to(in_path).as_posix()}")
                    continue
                seen.add(sub)
                rel_parent = sub.parent.relative_to(in_path).as_posix()
                prefix = "" if rel_parent == "." else rel_parent.replace("/", "_")
                targets.append(Target(sub, sub.relative_to(in_path).as_posix(), prefix))
        else:
            problems.append(f"Not found or not a PDF: {raw}")
    return targets, problems


# -- Cache ---------------------------------------------------------------------
def load_cache(output_dir: Path) -> Dict[str, Any]:
    cache_file = output_dir / CACHE_NAME
    if cache_file.is_file():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == CACHE_VERSION:
                data.setdefault("documents", {})
                return data
        except Exception:
            pass
    return {"version": CACHE_VERSION, "documents": {}}


def save_cache(output_dir: Path, cache: Dict[str, Any]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    with open(output_dir / CACHE_NAME, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(cache, indent=2, ensure_ascii=False) + "\n")


def _has_hidden_text(record: Path) -> bool:
    """Up to version 0.9.1 hidden text could stand in a table, and some visible text was taken for hidden: convert again."""
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        return bool(data["document"]["hidden_text_pages"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


# -- One document --------------------------------------------------------------
def extract_pdf_create_date(doc: pymupdf.Document, pdf_path: Path) -> str:
    raw_date = (doc.metadata or {}).get("creationDate", "") or ""
    m = re.search(r"D:(\d{4})(\d{2})(\d{2})", raw_date)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    try:
        return datetime.fromtimestamp(pdf_path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return datetime.now().strftime("%Y-%m-%d")


def mode_label(options: Options, llm_label: str, llm_pages: str = "auto", lookup: str = "off") -> str:
    """Everything that changes the output, for the cache."""
    label = f"{options.label()}/llm={llm_label}"
    label += f"/pages={llm_pages}" if llm_label != "off" else ""
    return label + (f"/lookup={lookup}" if lookup != "off" else "")


# Bibliographic fields in the front matter (the abstract stays in the JSON record). The work type
# ("article-journal", "report", ...) is written as `work_type`, because `type` names the note type.
_BIBLIO_KEYS = {
    "authors": "authors", "date": "date", "year": "year", "doi": "doi", "isbn": "isbn", "container": "container",
    "publisher": "publisher", "keywords": "keywords", "subject": "subject", "work_type": "type",
    "citekey": "citekey", "language": "language", "url": "url",
}
_KNOWN_FIELDS = set(_BIBLIO_KEYS.values()) | {"title", "abstract"}
# Front-matter keys written by the converter; a sidecar column with one of these names gets a `meta_` prefix
RESERVED_KEYS = {
    "title", "type", "doc_id", "doc_type", "page_types", "source_pdf", "source_rel_path", "source_sha256", "pages",
    "page_breakdown", "engine", "llm", "llm_pages", "tables", "table_warnings", "coverage_warnings",
    "ocr_low_confidence", "out_of_scope_pages", "not_converted_pages", "annotations", "annotations_unplaced",
    "hidden_text_pages", "form_fields", "xfa_fields", "signature_fields", "signed_fields", "pdf_versions",
    "low_resolution_pages", "actualtext_ignored_pages", "layout",
    "llm_corrected_pages", "llm_rejected_pages", "created", "updated", "converter", "tags", "aliases",
    "related_notes", "identifiers", "metadata_sources", "abstract", *_BIBLIO_KEYS,
}


def metadata_front_matter(meta: Dict[str, Any], sources: Dict[str, str], own_ids: List[Any]) -> Dict[str, Any]:
    """Bibliographic fields, extra sidecar fields, own identifiers and the source of each field."""
    fm: Dict[str, Any] = {}
    for key, field_name in _BIBLIO_KEYS.items():
        if meta.get(field_name) not in (None, "", []):
            fm[key] = meta[field_name]
    for key, value in meta.items():
        if key not in _KNOWN_FIELDS:
            fm[key if key not in RESERVED_KEYS else f"meta_{key}"] = value
    fm["identifiers"] = [str(i) for i in own_ids]
    fm["metadata_sources"] = [f"{k}: {v}" for k, v in sources.items() if k != "abstract"]
    return fm


def open_plumber(pdf_path: Path, options: Options, data: Optional[bytes] = None) -> Any:
    """pdfplumber document for the default engine's tables (None for alt, or if pdfplumber fails).
    `data`: the PDF as bytes (the copy with its pages turned upright, see `upright_pages`)."""
    if options.engine != "default":
        return None
    try:
        import pdfplumber

        return pdfplumber.open(io.BytesIO(data)) if data is not None else pdfplumber.open(str(pdf_path))
    except Exception:
        return None  # PyMuPDF's table finder is used instead


def upright_pages(doc: pymupdf.Document) -> Dict[int, int]:
    """Turn rotated pages (/Rotate 90, 180, 270) upright in memory, so every position is read in
    the page as it is displayed (print-to-PDF tools store landscape pages as rotated portrait
    pages). The file is not changed. Returns {0-based page: rotation it had}.

    Call it after the annotations are collected: MuPDF cannot move markup annotations."""
    turned: Dict[int, int] = {}
    for page in doc:
        if page.rotation:
            rotation = page.rotation
            try:
                with _quiet_mupdf():
                    page.remove_rotation()
                turned[page.number] = rotation
            except Exception:
                pass  # the page is read as stored
    return turned


@contextlib.contextmanager
def _quiet_mupdf():
    """MuPDF reports each markup annotation it cannot move; those were read before."""
    shown = pymupdf.TOOLS.mupdf_display_errors()
    pymupdf.TOOLS.mupdf_display_errors(False)
    try:
        yield
    finally:
        pymupdf.TOOLS.mupdf_display_errors(shown)


def extract_pages(
    doc: pymupdf.Document,
    page_types: List[str],
    target_dir: Path,
    doc_slug: str,
    options: Options,
    plumber_pdf: Any = None,
    pages: Optional[Sequence[int]] = None,
    structure: Any = None,
    layout: Any = None,
) -> List[PageResult]:
    """Run the extractor of each page (all pages, or the 0-based `pages`)."""
    results = []
    state: Dict[str, Any] = {}  # shared by the pages of this document (the OCR language found)
    for pno in pages if pages is not None else range(len(doc)):
        page_layout = layout.pages.get(pno) if layout is not None else None
        ctx = PageContext(doc, pno, page_types[pno], str(target_dir), doc_slug, options, plumber_pdf, structure,
                          page_layout, state)
        result = get_extractor(page_types[pno]).extract_page(ctx)
        result.actualtext_ignored = core.actualtext_ignored(doc[pno])
        if result.page_type in TEXT_LAYER_TYPES and not result.out_of_scope:
            result.drawn_letters = drawn_letters(doc[pno], [h.bbox for h in result.hidden])
        results.append(result)
    return results


def finish_tables(doc: pymupdf.Document, results: List[PageResult], target_dir: Path, doc_slug: str) -> Tuple[int, List[int]]:
    """Join tables across page breaks, write CSVs and check them. Returns (tables, pages with warnings)."""
    by_page = {r.page_num: r.tables for r in results if r.tables}
    join_side_by_side_tables(by_page)
    join_continued_tables(by_page, {pno: doc[pno].rect.height for pno in by_page})
    tables_dir = target_dir / "tables"
    clear_old_csvs(tables_dir, doc_slug)
    count, warn_pages = 0, []
    for result in results:
        for table in result.tables:
            if table.joined_into is not None:
                continue
            count += 1
            write_csv(table, tables_dir, doc_slug)
            if check_table(table):
                warn_pages.append(result.page_num + 1)
    return count, sorted(set(warn_pages))


def add_page_extras(doc: pymupdf.Document, results: List[PageResult]) -> Dict[str, Any]:
    """Form-field sections, XFA form data (page 1) and hidden-text callouts, after each page's own
    appendix. Returns the document facts: versions, signatures, form fields, XFA data."""
    facts: Dict[str, Any] = {"versions": max(1, int(getattr(doc, "version_count", 1) or 1))}
    has_fields = bool(doc.is_form_pdf)
    facts["signature_fields"], facts["signed_fields"] = forms.signature_info(doc) if has_fields else (0, 0)
    xfa_pairs = forms.xfa_data(doc) if forms.has_xfa(doc) else []
    for result in results:
        if has_fields:
            result.form_fields = forms.page_fields(doc[result.page_num])
            if result.form_fields:
                result.appendix.append(forms.form_section(result.form_fields, result.page_num))
    # XFA data repeats the AcroForm values of a hybrid form: list it for dynamic XFA, or when no field is listed
    if xfa_pairs and (any(r.page_type == "xfa-form" for r in results) or not any(r.form_fields for r in results)):
        results[0].xfa_fields = xfa_pairs
        results[0].appendix.append(forms.xfa_section(xfa_pairs))
    for result in results:
        if result.hidden:
            result.appendix.append(hidden_text.callout(result.hidden, result.page_num))
    facts["form_fields"] = sum(len(r.form_fields) for r in results)
    facts["xfa_fields"] = len(results[0].xfa_fields) if results else 0
    return facts


def _grouped_reasons(pages: List[Tuple[int, str]]) -> str:
    """[(3, 'x'), (4, 'x'), (7, 'y')] -> 'page(s) 3, 4: x; page(s) 7: y'."""
    order: Dict[str, List[int]] = {}
    for page, reason in pages:
        order.setdefault(reason, []).append(page)
    return "; ".join(f"page(s) {_pages_text(nums)}: {reason}" for reason, nums in order.items())


def check_coverage(results: List[PageResult]) -> None:
    """Compare each text-layer page with the PDF text layer as read and with the letters the page
    draws (sets result.coverage)."""
    for result in results:
        if result.out_of_scope or not (result.source_text or result.drawn_letters):
            continue
        output = result.coverage_text()
        cov = page_coverage(result.source_text, output) if result.source_text else Coverage()
        cov.drawn, cov.written = result.drawn_letters, len(compact(output))
        result.coverage = cov


def render_page(result: PageResult, annots: Optional[List[Any]] = None, index: Optional[ItemIndex] = None,
                label: str = "") -> str:
    """The Markdown section of one page."""
    body = result.render_body()
    if annots:
        body = inline_annotations(body, annots)
    if index:
        body, _ids = link_citations(body, index)
    parts = [page_header(result.page_num, result.page_type, llm_corrected=result.llm_used, label=label,
                         direction=result.direction, actualtext_ignored=result.actualtext_ignored)]
    parts += result.notices
    if result.coverage is not None and not result.coverage.ok:
        parts.append(coverage_callout(result.coverage))
    if body.strip():
        parts.append(body)
    parts += result.appendix
    if annots:
        block = page_annotation_block(annots)
        if block:
            parts.append(block)
    return "\n\n".join(parts) + "\n\n---\n"


def _pages_text(pages: List[int]) -> str:
    """[1, 2, 3, 5, 7, 8] -> '1–3, 5, 7, 8' (runs of three or more pages shortened)."""
    runs: List[List[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    parts: List[str] = []
    for run in runs:
        parts += [f"{run[0]}–{run[-1]}"] if len(run) >= 3 else [str(p) for p in run]
    return ", ".join(parts)


def _free_slug(slug: str, file_hash: str, source_id: str, documents: Dict[str, Any], used: Set[str]) -> str:
    """The folder name for a PDF: never the folder of another PDF, also when only upper and lower case differ.

    `source_id` stands for the path of the PDF. A file keeps the name it got in an earlier run; a newer
    version of the same file replaces its own output.
    """
    numbered = f"{slug}_{file_hash[:6]}"
    for name, entry in documents.items():
        same_name = name.casefold() == slug.casefold() or name.casefold().startswith(slug.casefold() + "_")
        if entry.get("source_id") == source_id and same_name and name.casefold() not in used:
            return name
    if slug.casefold() in used:
        return numbered
    for name, entry in documents.items():
        other_file = entry.get("source_id") not in (None, source_id) and entry.get("sha256") != file_hash
        if name.casefold() == slug.casefold() and other_file:
            return numbered
    return slug


def convert_pdf(
    target: Target,
    output_dir: Path,
    *,
    options: Optional[Options] = None,
    llm: Any = None,
    llm_label: str = "off",
    llm_pages: str = "auto",
    force: bool = False,
    cache: Optional[Dict[str, Any]] = None,
    used_slugs: Optional[Set[str]] = None,
    sidecars: Optional[SidecarIndex] = None,
    lookup: Optional[Lookup] = None,
) -> Tuple[str, Path, str]:
    """Convert one PDF. Returns (status, markdown_path, message).

    status is 'converted', 'cached' or 'skipped'. Errors are raised to the caller.
    """
    options = options or Options()
    pdf_path = target.pdf
    file_hash = sha256_file(pdf_path)
    source_id = hashlib.sha256(str(pdf_path.resolve()).encode("utf-8")).hexdigest()[:12]
    doc_slug = _free_slug(
        sanitize_doc_stem(pdf_path.stem, prefix=target.prefix), file_hash, source_id,
        (cache or {}).get("documents", {}), used_slugs or set(),
    )
    if used_slugs is not None:
        used_slugs.add(doc_slug.casefold())
    target_dir = output_dir / doc_slug
    final_md_path = target_dir / f"{doc_slug}.md"

    # The server check runs once per run (the handler caches it), so it costs nothing here
    use_llm = llm is not None and llm.check_server()
    effective_llm = llm_label if use_llm else "off"
    lookup_label = lookup.service if lookup is not None else "off"
    requested_mode = mode_label(options, llm_label, llm_pages, lookup_label)
    effective_mode = mode_label(options, effective_llm, llm_pages, lookup_label)
    if cache is not None and not force and final_md_path.is_file():
        prev = cache.get("documents", {}).get(doc_slug, {})
        prev_mode = prev.get("effective_mode", prev.get("mode"))
        # Skip when the note already has the requested mode, or when this run cannot do better
        # (e.g. an LLM run that fell back to plain extraction is redone once the server is up)
        early = sidecars.match(sha=file_hash, filename=pdf_path.name, doi=prev.get("doi", "")) if sidecars else None
        same_sidecar = prev.get("sidecar", "") == (early or {}).get("_hash", "")
        if prev.get("sha256") == file_hash and prev_mode in (requested_mode, effective_mode) and same_sidecar:
            older = "source_id" not in prev      # cache of version 0.9.1 or older
            if not (older and _has_hidden_text(target_dir / f"{doc_slug}.json")):
                if older:
                    prev["source_id"] = source_id
                    save_cache(output_dir, cache)
                return "cached", final_md_path, f"unchanged since last run ({doc_slug})"

    doc = pymupdf.open(str(pdf_path))
    plumber_pdf = None
    try:
        if doc.needs_pass:
            return "skipped", final_md_path, "password-protected PDF (not converted)"
        total_pages = len(doc)
        if total_pages == 0:
            return "skipped", final_md_path, "empty PDF (0 pages)"

        reset_registry()
        target_dir.mkdir(parents=True, exist_ok=True)
        create_date = extract_pdf_create_date(doc, pdf_path)
        labels = [doc[pno].get_label() or str(pno + 1) for pno in range(total_pages)]
        link_uris = [
            {"page": pno + 1, "uri": link["uri"]}
            for pno in range(total_pages)
            for link in doc[pno].get_links()
            if link.get("kind") == pymupdf.LINK_URI and link.get("uri")
        ]
        annotations = collect_annotations(doc, target_dir, doc_slug, save_attachments=options.save_attachments)
        rotated = upright_pages(doc)  # after the annotations: positions as displayed from here on
        page_types = [
            classify_page_from_profile(profile_page(doc, pno), use_llm=use_llm, llm=llm) for pno in range(total_pages)
        ]
        content_types = list(page_types)
        layout = analyze_layout(doc, page_types)  # slide decks and posters
        for pno, page_layout in layout.pages.items():
            if page_layout.kind in SLIDE_KINDS:
                page_types[pno] = "slide"
        type_counts = Counter(page_types)
        breakdown = ", ".join(f"{t}: {n}" for t, n in type_counts.most_common())
        doc_type = page_types[0] if len(type_counts) == 1 else "multiple"
        log_event(f"Converting '{target.rel}' ({total_pages}p, {breakdown}, {effective_mode}) -> {doc_slug}")

        plumber_pdf = open_plumber(pdf_path, options, doc.tobytes() if rotated else None)
        structure = analyze_structure(doc, page_types, plumber_pdf)
        structure.keep_running = options.keep_running_text
        results = extract_pages(doc, page_types, target_dir, doc_slug, options, plumber_pdf, structure=structure,
                                layout=layout)
        facts = add_page_extras(doc, results)
        title_skip = forms.widget_boxes(doc[0]) + [h.bbox for h in results[0].hidden]
        pdf_layers = read_pdf_metadata(doc, skip_boxes=title_skip)
        n_tables, table_warnings = finish_tables(doc, results, target_dir, doc_slug)
        check_coverage(results)
        if use_llm:
            sent = run_corrections(llm, doc, results, mode=llm_pages)
            if sent:
                log_event(f"  LLM correction on page(s) {_pages_text(sent)} of '{target.rel}'")
            if options.describe_images:
                asked = sum(1 for r in results for f in r.figures if f.kind in ("image", "diagram") and f.png)
                described = describe_figures(llm, results)
                if asked:
                    rejected = sum(1 for r in results for f in r.figures
                                   if (f.description or "").startswith("> [!WARNING]"))
                    note = ""
                    if not described and not rejected:
                        note = " (no answer from the model; --describe-images needs a model that reads images)"
                    log_event(f"  Figure descriptions: {described} of {asked} figure(s) in '{target.rel}'"
                              f"{f', {rejected} not used' if rejected else ''}{note}")
            check_coverage(results)  # again, on the corrected text
    finally:
        doc.close()
        if plumber_pdf is not None:
            plumber_pdf.close()

    clause_tree = clauses.apply(results, doc_slug)  # after the LLM step, so the model never sees the markup
    index = ItemIndex(
        [t for r in results for t in r.tables if t.joined_into is None],
        [f for r in results for f in r.figures if f.kind != "page-image"],
    )
    note_citations(results, index)
    page_markdowns = [render_page(r, annotations.get(r.page_num), index, labels[r.page_num]) for r in results]
    doc_id = doc_id_of(file_hash)
    n_annots, n_unplaced = count_annotations(annotations)
    # Metadata: sidecar > lookup > XMP > PDF Info > first page > file name
    page_texts = ["" if r.out_of_scope else plain_text(r.body) for r in results]
    refs = find_references(page_texts)
    xmp = dict(pdf_layers).get("xmp", {})
    text_title = dict(pdf_layers).get("text", {}).get("title", "")
    own_ids, mentions = document_identifiers(
        page_texts,
        title=xmp.get("title") or text_title,
        known_doi=xmp.get("doi", ""),
        own_texts=without_references(page_texts),
        link_uris=[u["uri"] for u in link_uris],
    )
    own_doi = next((i.value for i in own_ids if i.kind == "doi"), "")
    own_isbn = next((i.value for i in own_ids if i.kind == "isbn"), "")
    matched = sidecars.match(sha=file_hash, filename=pdf_path.name, doi=own_doi) if sidecars else None
    looked = lookup.fetch(own_doi) if lookup is not None and own_doi else {}
    meta, meta_sources = merge_metadata(
        [("sidecar", as_layer(matched)), ("lookup", looked)]
        + list(pdf_layers)
        + [("identifiers", {"doi": own_doi, "isbn": own_isbn}), ("file name", {"title": pdf_path.stem.replace("_", " ")})]
    )
    title = " ".join(str(meta.get("title") or pdf_path.stem.replace("_", " ")).split())
    annot_file = write_annotation_note(annotations, target_dir, doc_slug, pdf_path.name, title)
    old_annot = target_dir / f"{doc_slug}_annotations.md"
    if annot_file is None and old_annot.is_file():
        old_annot.unlink()  # the PDF no longer has annotations

    not_converted = [(r.page_num + 1, r.not_converted or "not converted") for r in results if r.out_of_scope]
    not_converted_pages = [page for page, _reason in not_converted]
    hidden_pages = [r.page_num + 1 for r in results if r.hidden]
    form_pages = [r.page_num + 1 for r in results if r.form_fields]
    searchable = [r.page_num + 1 for r in results if r.page_type == "searchable-scan"]
    low_resolution = [r.page_num + 1 for r in results if r.low_resolution]
    actualtext_pages = [r.page_num + 1 for r in results if r.actualtext_ignored]
    coverage_warnings = [r.page_num + 1 for r in results if r.coverage is not None and not r.coverage.ok]
    ocr_low = [
        r.page_num + 1 for r in results if r.ocr_confidence is not None and r.ocr_confidence < OCR_LOW_CONFIDENCE
    ]
    llm_corrected = [r.page_num + 1 for r in results if r.llm_used]
    llm_rejected = [r.page_num + 1 for r in results if r.llm_rejected]
    if llm_rejected:
        log_event(f"  LLM output not used on page(s) {_pages_text(llm_rejected)} of '{target.rel}'")

    tags = ["pdf_markdown"] + [f"pdf_markdown/{t}" for t in type_counts]
    frontmatter = dump_frontmatter(
        {
            "title": title,
            "type": "pdf_markdown",
            "doc_id": doc_id,
            "doc_type": doc_type,
            "page_types": page_types,
            "source_pdf": pdf_path.name,
            "source_rel_path": target.rel,
            "source_sha256": file_hash,
            "pages": total_pages,
            "page_breakdown": breakdown,
            "engine": options.engine,
            "llm": effective_llm,
            "llm_pages": llm_pages if use_llm else None,
            "tables": n_tables or None,
            "table_warnings": table_warnings,
            "coverage_warnings": coverage_warnings,
            "ocr_low_confidence": ocr_low,
            "not_converted_pages": not_converted_pages,
            "low_resolution_pages": low_resolution,
            "actualtext_ignored_pages": actualtext_pages,
            "hidden_text_pages": hidden_pages,
            "form_fields": facts["form_fields"] or None,
            "xfa_fields": facts["xfa_fields"] or None,
            "signature_fields": facts["signature_fields"] or None,
            "signed_fields": facts["signed_fields"] or None,
            "pdf_versions": facts["versions"] if facts["versions"] > 1 else None,
            "layout": layout.kind if layout.kind != "document" else None,
            "annotations": n_annots or None,
            "annotations_unplaced": n_unplaced or None,
            "llm_corrected_pages": llm_corrected,
            "llm_rejected_pages": llm_rejected,
            "created": create_date,
            "updated": datetime.now().strftime("%Y-%m-%d"),
            "converter": f"pdf_markdown {__version__}",
            **metadata_front_matter(meta, meta_sources, own_ids),
            "tags": list(dict.fromkeys(tags)),
            "aliases": list(dict.fromkeys([pdf_path.stem, doc_slug.replace("_", " ")])),
            "related_notes": [f"[[{annot_file.stem}]]"] if annot_file else [],
        }
    )

    header = [
        frontmatter.rstrip(),
        "",
        f"# {title}",
        "",
        "> [!NOTE] Conversion summary",
        f"> - **Source PDF:** `{target.rel}` ({total_pages} page{'s' if total_pages != 1 else ''})",
        f"> - **Page types:** {breakdown} · **Engine:** `{options.engine}` · **LLM:** `{effective_llm}`",
        f"> - **PDF creation date:** `{create_date}`",
    ]
    if layout.summary():
        header.append(f"> - **Layout:** {layout.summary()}")
    if own_ids:
        header.append("> - **Identifiers:** " + ", ".join(f"`{i}`" for i in own_ids))
    if n_tables:
        line = f"> - **Tables:** {n_tables} (also as CSV in `tables/`)"
        if table_warnings:
            line += f"; check the tables on page(s) {_pages_text(table_warnings)}"
        header.append(line)
    if facts["versions"] > 1:
        header.append(
            f"> - **Saved versions:** This PDF holds {facts['versions']} saved versions; only the last version was converted."
        )
    if facts["signature_fields"]:
        header.append(
            f"> - **Signatures:** {facts['signature_fields']} signature field(s), {facts['signed_fields']} signed. "
            "Signatures are not converted and not checked."
        )
    if not_converted:
        header.append(f"> - **Not converted:** {_grouped_reasons(not_converted)} (see the notice on each page)")
    if searchable:
        header.append(
            f"> - **Searchable scans:** page(s) {_pages_text(searchable)}: the older OCR text layer was not used; "
            "the pages were read by OCR again"
        )
    if low_resolution:
        header.append(
            f"> - **Low resolution:** page(s) {_pages_text(low_resolution)}: scans below 300 dpi "
            "(OCR may misread small print; see the warning on each page)"
        )
    if actualtext_pages:
        header.append(
            f"> - **Empty replacement text ignored:** page(s) {_pages_text(actualtext_pages)}: the PDF's tags "
            "replace the drawn text with empty /ActualText, so these pages were read without the tags"
        )
    if facts["form_fields"]:
        header.append(
            f"> - **Form fields:** {facts['form_fields']}, listed under \"Form fields\" on page(s) {_pages_text(form_pages)}"
        )
    if facts["xfa_fields"]:
        header.append(f"> - **XFA form data:** {facts['xfa_fields']} value(s), listed under \"Form data (XFA)\" on page 1")
    if hidden_pages:
        header.append(
            f"> - **Hidden text:** page(s) {_pages_text(hidden_pages)}: listed apart in a CAUTION callout at the end "
            "of the page; not part of the converted text, the chunks or the LLM input"
        )
    if coverage_warnings:
        header.append(f"> - **Possible missing text:** page(s) {_pages_text(coverage_warnings)} (see the warnings)")
    if ocr_low:
        header.append(f"> - **Low OCR confidence:** page(s) {_pages_text(ocr_low)}")
    if llm_corrected:
        header.append(f"> - **Corrected by the local LLM (checked):** page(s) {_pages_text(llm_corrected)}")
    if llm_rejected:
        header.append(
            f"> - **LLM output not used on pages:** {_pages_text(llm_rejected)} (plain extraction kept; see the warnings)"
        )
    if annot_file:
        line = f"> - **Annotations:** {n_annots} · [[{annot_file.stem}]]"
        if n_unplaced:
            line += f" ({n_unplaced} marked passage(s) not found in the text; listed at their page)"
        header.append(line)
    header.append("")
    write_if_changed(final_md_path, "\n".join(header) + "\n" + "\n".join(page_markdowns))
    items, chunks = build_items_and_chunks(doc_id, doc_slug, results, annotations, labels)
    record = {
        "schema": DOC_SCHEMA,
        "doc_id": doc_id,
        "slug": doc_slug,
        "title": title,
        "source": {
            "file": pdf_path.name,
            "rel_path": target.rel,
            "sha256": file_hash,
            "pages": total_pages,
            "created": create_date,
        },
        "converter": f"pdf_markdown {__version__}",
        "updated": datetime.now().strftime("%Y-%m-%d"),
        "note": final_md_path.name,
        "annotations_note": annot_file.name if annot_file else None,
        "text_sha256": _text_hash(chunks),
        "metadata": meta,
        "metadata_sources": meta_sources,
        "identifiers": [i.as_dict() for i in own_ids],
        "mentions": [i.as_dict() for i in mentions],
        "references": refs,
        "links": link_uris,
        "document": {
            "versions": facts["versions"],
            "signature_fields": facts["signature_fields"],
            "signed_fields": facts["signed_fields"],
            "form_fields": facts["form_fields"],
            "xfa_fields": facts["xfa_fields"],
            "not_converted_pages": [{"page": page, "reason": reason} for page, reason in not_converted],
            "low_resolution_pages": low_resolution,
            "actualtext_ignored_pages": actualtext_pages,
            "hidden_text_pages": hidden_pages,
        },
        "layout": layout.kind,
        "heading_source": structure.heading_source or None,
        "outline": structure.outline,
        "running_text": structure.running_text,
        "running_text_kept": options.keep_running_text,
        "clauses": clause_tree,
        "pages": page_records(results, labels, content_types, rotated),
        "items": items,
    }
    write_exports(target_dir, doc_slug, record, chunks)

    if cache is not None:
        cache.setdefault("documents", {})[doc_slug] = {
            "sha256": file_hash,
            "mode": requested_mode,
            "effective_mode": effective_mode,
            "sidecar": (matched or {}).get("_hash", ""),
            "doi": own_doi,
            "source": target.rel,
            "source_id": source_id,
            "doc_type": doc_type,
            "pages": total_pages,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        save_cache(output_dir, cache)

    msg = f"{total_pages} page{'s' if total_pages != 1 else ''} ({breakdown})"
    extras = []
    if n_tables:
        extras.append(f"{n_tables} table(s)")
    if not_converted:
        extras.append(f"{len(not_converted)} page(s) not converted")
    if hidden_pages:
        extras.append(f"hidden text on {len(hidden_pages)} page(s)")
    if coverage_warnings:
        extras.append(f"possible missing text on {len(coverage_warnings)} page(s)")
    if llm_corrected:
        extras.append(f"LLM-corrected {len(llm_corrected)} page(s)")
    if llm_rejected:
        extras.append(f"LLM output not used on {len(llm_rejected)} page(s)")
    return "converted", final_md_path, msg + ("; " + ", ".join(extras) if extras else "")


def _text_hash(chunks: Sequence[Dict[str, Any]]) -> str:
    """SHA-256 of the document's words (text and table chunks), to find copies with the same text."""
    words = " ".join(w for c in chunks if c["kind"] in ("text", "table") for w in re.findall(r"\w+", c["text"].lower()))
    return hashlib.sha256(words.encode("utf-8")).hexdigest() if words else ""


def extract_single_page(pdf_path: Path, page_index: int, work_dir: Path, options: Optional[Options] = None) -> PageResult:
    """Plain extraction of one page (0-based) into `work_dir`, with its tables rendered.

    Used by the MCP server: no cache, no LLM, no note is written.
    """
    options = options or Options()
    doc = pymupdf.open(str(pdf_path))
    plumber_pdf = None
    try:
        if doc.needs_pass:
            raise ValueError("password-protected PDF")
        if not 0 <= page_index < len(doc):
            raise ValueError(f"page {page_index + 1} does not exist (the PDF has {len(doc)} pages)")
        reset_registry()
        rotated = upright_pages(doc)
        page_type = classify_page_from_profile(profile_page(doc, page_index))
        types = [""] * len(doc)
        types[page_index] = page_type
        plumber_pdf = open_plumber(pdf_path, options, doc.tobytes() if rotated else None)
        result = extract_pages(doc, types, work_dir, "page", options, plumber_pdf, pages=[page_index])[0]
        for table in result.tables:
            check_table(table)
        check_coverage([result])
        return result
    finally:
        doc.close()
        if plumber_pdf is not None:
            plumber_pdf.close()


# -- Many documents ------------------------------------------------------------
def convert_many(
    inputs: Sequence[str | Path],
    output_dir: str | Path,
    *,
    engine: str = "default",
    llm_backend: str = "off",
    llm_url: Optional[str] = None,
    llm_model: Optional[str] = None,
    ocr_lang: str = "auto",
    llm_pages: str = "auto",
    image_text: str = "auto",
    describe_images: bool = False,
    save_attachments: bool = False,
    keep_running_text: bool = False,
    force: bool = False,
    dry_run: bool = False,
    metadata_files: Optional[Sequence[str | Path]] = None,
    lookup: str = "off",
    library: str = "notes",
    link_fields: Sequence[str] = (),
    related: bool = False,
    embed: str = "lmstudio",
    embed_url: Optional[str] = None,
    embed_model: Optional[str] = None,
    related_min: Optional[float] = None,
    allowed_roots: Optional[Sequence[Path]] = None,
) -> Dict[str, int]:
    """Convert every PDF found in `inputs` into `output_dir`. Returns counts per status.
    `allowed_roots`: the only folders a PDF may lie in, links followed (the MCP server sets it).
    `related` links documents with similar content through a local embedding server (`embed`), from a
    cosine similarity of `related_min` (default 0.80)."""
    if engine not in ENGINES:
        raise ValueError(f"Unknown engine '{engine}' (choose from {', '.join(ENGINES)})")
    if llm_pages not in LLM_PAGE_MODES:
        raise ValueError(f"Unknown --llm-pages '{llm_pages}' (choose from {', '.join(LLM_PAGE_MODES)})")
    if image_text not in IMAGE_TEXT_MODES:
        raise ValueError(f"Unknown --image-text '{image_text}' (choose from {', '.join(IMAGE_TEXT_MODES)})")
    if library not in LIBRARY_MODES:
        raise ValueError(f"Unknown --library '{library}' (choose from {', '.join(LIBRARY_MODES)})")
    if lookup not in LOOKUP_SERVICES:
        raise ValueError(f"Unknown --lookup '{lookup}' (choose from {', '.join(LOOKUP_SERVICES)})")
    sidecars = load_sidecars(metadata_files) if metadata_files else None
    # Fails closed (LocalEndpointError) for an embedding server that is not on this machine.
    embedder = Embedder(embed, embed_url, embed_model) if related and library != "off" else None
    options = Options(
        engine=engine, image_text=image_text, describe_images=describe_images,
        save_attachments=save_attachments, ocr_lang=(ocr_lang or "auto").strip() or "auto",
        keep_running_text=keep_running_text,
    )
    out_dir = Path(output_dir).expanduser().resolve()
    set_ocr_lang(ocr_lang)

    targets, problems = discover_targets(inputs, out_dir, inside=allowed_roots)
    for msg in problems:
        print(f"  [!] {msg}")
    stats = {"converted": 0, "cached": 0, "skipped": 0, "failed": 0, "missing_inputs": len(problems)}

    if not targets:
        print("No PDF files found in the given input(s).")
        return stats

    if dry_run:
        for t in targets:
            print(f"  [dry-run] would convert: {t.rel}")
        print(f"\nDry run: {len(targets)} PDF(s) found, nothing written.")
        return stats

    # Fails closed (LocalEndpointError) for any non-loopback URL before anything is read.
    llm = get_llm_handler(llm_backend, base_url=llm_url, model=llm_model)
    llm_label = llm_backend if llm is not None else "off"
    if llm is not None and not llm.check_server():
        print(
            f"  [i] {llm.name} is not reachable at {llm.base_url} (or has no model loaded): "
            "converting without the LLM."
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    set_log_file(out_dir / LOG_NAME)
    cache = load_cache(out_dir)
    looker = Lookup(lookup, out_dir / LOOKUP_CACHE_NAME) if lookup != "off" else None
    used_slugs: Set[str] = set()
    try:
        for t in targets:
            try:
                status, out_md, msg = convert_pdf(
                    t,
                    out_dir,
                    options=options,
                    llm=llm,
                    llm_label=llm_label,
                    llm_pages=llm_pages,
                    force=force,
                    cache=cache,
                    used_slugs=used_slugs,
                    sidecars=sidecars,
                    lookup=looker,
                )
            except Exception as exc:  # one broken PDF must not stop the batch
                stats["failed"] += 1
                log_event(f"FAILED '{t.rel}': {type(exc).__name__}: {exc}")
                continue
            stats[status] += 1
            marker = {"converted": "[ok]", "cached": "[=]", "skipped": "[skip]"}[status]
            shown = out_md.relative_to(out_dir).as_posix() if status == "converted" else t.rel
            print(f"  {marker} {shown} - {msg}")
        if library != "off":
            build_library(out_dir, library, link_fields, embedder, related_min)
    finally:
        if looker is not None:
            looker.save()
        set_log_file(None)

    print(
        f"\nDone: {stats['converted']} converted, {stats['cached']} unchanged, "
        f"{stats['skipped']} skipped, {stats['failed']} failed."
    )
    return stats
