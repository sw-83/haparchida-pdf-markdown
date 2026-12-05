# SPDX-License-Identifier: AGPL-3.0-only
"""
Output audit and cleanup
------------------------
Checks an output folder written by `convert`:
  - empty or failed extractions and leftover OCR error placeholders;
  - Markdown image links whose asset file is missing;
  - byte-identical duplicate assets and assets no note links to;
  - links to table CSVs or saved attachments whose file is missing;
  - several document folders made from the same source PDF (same SHA-256);
  - the JSON record and the chunk file of each note (present and parseable),
    and the folder layer (`_library/`: every link points to a document);
  - warnings recorded in the front matter (report only, the notes are complete
    as far as the converter could tell): tables that may be incomplete, pages
    with possible missing text, pages with low OCR confidence, pages that were
    not converted (and why), scans below 300 dpi, pages with hidden text, and
    pages where the local LLM's text failed the check.

`--fix` removes unreferenced byte-duplicate assets and moves superseded document
folders into `<output>/_Archive_Old/` (nothing else is deleted). Use `--dry-run`
to preview.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .core import parse_frontmatter, sha256_file
from .library import LIBRARY_DIR, check_library

ARCHIVE_DIR_NAME = "_Archive_Old"
ASSET_REF_RE = re.compile(r"!\[[^\]]*\]\((assets/[^)]+)\)")
FILE_REF_RE = re.compile(r"\]\(((?:tables|attachments)/[^)]+)\)")
# Front-matter page lists reported per folder: (field, report key, printed label)
PAGE_WARNINGS = (
    ("table_warnings", "table_warnings", "Pages with a table that may be incomplete"),
    ("coverage_warnings", "coverage_warnings", "Pages with possible missing text"),
    ("ocr_low_confidence", "ocr_low_confidence", "Pages with low OCR confidence"),
    ("not_converted_pages", "not_converted", "Pages not converted (the note says why on each page)"),
    ("low_resolution_pages", "low_resolution", "Scanned pages below 300 dpi (OCR may misread small print)"),
    ("hidden_text_pages", "hidden_text", "Pages with hidden text (listed apart; check it)"),
    ("llm_rejected_pages", "llm_rejected", "Pages where the LLM output was not used (plain text kept)"),
)


def _record_problem(folder: Path, slug: str) -> str:
    """'' if `<slug>.json` and `<slug>.chunks.jsonl` exist and parse, else what is wrong."""
    record = folder / f"{slug}.json"
    chunks = folder / f"{slug}.chunks.jsonl"
    for path in (record, chunks):
        if not path.is_file():
            return f"{path.name} is missing (converted by an older version? convert again with --force)"
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not str(data.get("schema", "")).startswith("pdf_markdown.document/"):
            return f"{record.name} is not a pdf_markdown document record"
    except (OSError, ValueError) as exc:
        return f"{record.name} cannot be read ({exc})"
    try:
        for n, line in enumerate(chunks.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                json.loads(line)
    except (OSError, ValueError) as exc:
        return f"{chunks.name} line {n} cannot be read ({exc})"
    return ""


def scan_outputs(base_dir: Path) -> Dict[str, Any]:
    """Audit every document folder inside `base_dir`."""
    report: Dict[str, Any] = {
        "base_dir": base_dir,
        "exists": base_dir.is_dir(),
        "total_folders": 0,
        "healthy_docs": [],
        "failed_extractions": [],
        "missing_assets": [],
        "duplicate_assets": [],
        "orphaned_assets": [],
        "duplicate_outcomes": {},
        "record_problems": [],
        **{key: [] for _field, key, _label in PAGE_WARNINGS},
    }
    if not base_dir.is_dir():
        return report

    by_source: Dict[str, List[Tuple[float, Path]]] = defaultdict(list)

    for entry in sorted(base_dir.iterdir()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        report["total_folders"] += 1

        md_files = [f for f in sorted(entry.glob("*.md")) if not f.name.endswith("_annotations.md")]
        if not md_files:
            report["failed_extractions"].append((entry.name, "no Markdown file found"))
            continue

        primary_md = entry / f"{entry.name}.md"
        if not primary_md.is_file():
            primary_md = md_files[0]
        raw_text = primary_md.read_text(encoding="utf-8", errors="replace")
        fm, body = parse_frontmatter(raw_text)

        source_key = str(fm.get("source_sha256") or fm.get("source_rel_path") or fm.get("source_pdf") or entry.name)
        by_source[source_key].append((primary_md.stat().st_mtime, entry))

        for field, key, _label in PAGE_WARNINGS:
            pages = fm.get(field)
            if pages:
                report[key].append((entry.name, pages if isinstance(pages, list) else [pages]))

        clean_body = body.strip()
        if len(clean_body) < 80:
            report["failed_extractions"].append((entry.name, f"body too short ({len(clean_body)} characters)"))
            continue
        if "*(Tesseract binary not found" in clean_body or "*(Tesseract OCR error:" in clean_body:
            report["failed_extractions"].append((entry.name, "contains an OCR error placeholder"))

        referenced_assets = set()
        for md_file in md_files:
            text = raw_text if md_file == primary_md else md_file.read_text(encoding="utf-8", errors="replace")
            referenced_assets.update(Path(rel).name for rel in ASSET_REF_RE.findall(text))
        assets_dir = entry / "assets"
        existing_assets = {f.name: f for f in assets_dir.iterdir() if f.is_file()} if assets_dir.is_dir() else {}

        for ref_name in sorted(referenced_assets):
            if ref_name not in existing_assets:
                report["missing_assets"].append((entry.name, f"assets/{ref_name}"))
        for rel in sorted(set(FILE_REF_RE.findall(raw_text))):
            if not (entry / rel).is_file():
                report["missing_assets"].append((entry.name, rel))

        hashes: Dict[str, Path] = {}
        duplicates_here = set()
        # Linked assets first, so an unlinked copy is always the one marked as duplicate
        ordered = sorted(existing_assets.items(), key=lambda kv: (kv[0] not in referenced_assets, kv[0]))
        for fname, fpath in ordered:
            digest = sha256_file(fpath)
            if digest in hashes and fname not in referenced_assets:
                report["duplicate_assets"].append((entry.name, fpath, hashes[digest].name))
                duplicates_here.add(fpath)
            else:
                hashes.setdefault(digest, fpath)
            if fname not in referenced_assets and fpath not in duplicates_here:
                report["orphaned_assets"].append((entry.name, fpath))

        problem = _record_problem(entry, primary_md.stem)
        if problem:
            report["record_problems"].append((entry.name, problem))

        report["healthy_docs"].append(
            {
                "folder": entry.name,
                "doc_type": fm.get("doc_type", "unknown"),
                "pages": fm.get("pages", "?"),
                "assets": len(existing_assets),
                "mode": f"{fm.get('engine', 'unknown')}/llm={fm.get('llm', 'unknown')}",
            }
        )

    lib_problem = check_library(base_dir)
    if lib_problem:
        report["record_problems"].append((LIBRARY_DIR, lib_problem))

    for src, versions in by_source.items():
        if len(versions) > 1:
            versions.sort(key=lambda x: -x[0])  # newest first
            report["duplicate_outcomes"][src] = [v[1] for v in versions]

    return report


def print_report(report: Dict[str, Any]) -> None:
    print("=" * 74)
    print(f"PDF TO MARKDOWN - OUTPUT AUDIT ({report['base_dir'].name}/)")
    print("=" * 74)
    if not report["exists"]:
        print(f"Output folder does not exist: {report['base_dir']}")
        return

    print(f"- Document folders: {report['total_folders']} ({len(report['healthy_docs'])} with content)")
    for d in report["healthy_docs"]:
        print(f"    [ok] {d['folder']} | type={d['doc_type']} | pages={d['pages']} | assets={d['assets']} | {d['mode']}")

    print(f"- Failed or incomplete extractions: {len(report['failed_extractions'])}")
    for folder, reason in report["failed_extractions"]:
        print(f"    [!] {folder}: {reason}")

    print(f"- Missing linked files (assets, tables, attachments): {len(report['missing_assets'])}")
    for folder, rel in report["missing_assets"]:
        print(f"    [!] {folder}: missing {rel}")

    print(f"- Unlinked byte-duplicate assets: {len(report['duplicate_assets'])}")
    for folder, fpath, orig in report["duplicate_assets"]:
        print(f"    [~] {folder}/assets/{fpath.name} (identical to {orig})")

    print(f"- Unlinked assets (kept, report only): {len(report['orphaned_assets'])}")
    for folder, fpath in report["orphaned_assets"]:
        print(f"    [~] {folder}/assets/{fpath.name}")

    for _field, key, label in PAGE_WARNINGS:
        n_pages = sum(len(pages) for _folder, pages in report[key])
        print(f"- {label}: {n_pages}")
        for folder, pages in report[key]:
            print(f"    [i] {folder}: page(s) {', '.join(map(str, pages))}")

    print(f"- Broken or missing JSON / chunk files: {len(report['record_problems'])}")
    for folder, problem in report["record_problems"]:
        print(f"    [!] {folder}: {problem}")

    print(f"- Several folders from the same source PDF: {len(report['duplicate_outcomes'])}")
    for _src, dirs in report["duplicate_outcomes"].items():
        olds = ", ".join(d.name for d in dirs[1:])
        print(f"    [~] keep {dirs[0].name}, archive {olds}")

    if report["failed_extractions"]:
        print("\nTo retry: python -m pdf_markdown convert <your PDFs> -o <this folder> --force")
    print("=" * 74)


def apply_fixes(report: Dict[str, Any], dry_run: bool = False) -> Dict[str, int]:
    """Remove unlinked byte-duplicate assets and archive superseded document folders.
    With dry_run, nothing changes and the counts say what would be done."""
    stats = {"removed_duplicate_assets": 0, "archived_folders": 0}
    base_dir: Path = report["base_dir"]
    archive_dir = base_dir / ARCHIVE_DIR_NAME

    for folder, fpath, orig in report.get("duplicate_assets", []):
        if dry_run:
            print(f"  [dry-run] would remove {folder}/assets/{fpath.name} (identical to {orig})")
            continue
        try:
            fpath.unlink()
            stats["removed_duplicate_assets"] += 1
        except OSError:
            pass

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for _src, dirs in report.get("duplicate_outcomes", {}).items():
        for old_dir in dirs[1:]:
            dest = archive_dir / f"{old_dir.name}_{stamp}"
            if dry_run:
                print(f"  [dry-run] would move {old_dir.name}/ -> {ARCHIVE_DIR_NAME}/{dest.name}/")
                stats["archived_folders"] += 1  # counted as "would archive"
                continue
            archive_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old_dir), str(dest))
            stats["archived_folders"] += 1

    if dry_run:
        stats["removed_duplicate_assets"] = len(report.get("duplicate_assets", []))
        print(
            f"Would remove {stats['removed_duplicate_assets']} duplicate asset(s) and "
            f"archive {stats['archived_folders']} folder(s); nothing was changed."
        )
    else:
        print(
            f"Removed {stats['removed_duplicate_assets']} duplicate asset(s); "
            f"archived {stats['archived_folders']} folder(s)."
        )
    return stats
