# SPDX-License-Identifier: AGPL-3.0-only
"""
Command-line interface
----------------------
    python -m pdf_markdown convert INPUT [INPUT ...] -o OUTPUT [options]
    python -m pdf_markdown link OUTPUT [--library notes|files] [--link-fields project,client]
                                       [--related [--embed lmstudio|ollama|openai] [--related-min 0.8]]
    python -m pdf_markdown inspect PDF [PDF ...]
    python -m pdf_markdown audit OUTPUT [--fix] [--dry-run]
    python -m pdf_markdown mcp --root FOLDER [--root FOLDER ...]   (needs the optional `mcp` package)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from . import __version__

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pdf_markdown",
        description="Convert PDFs into Markdown notes with page-type-aware extraction. Runs locally; "
        "--lookup is the only option that goes online.",
    )
    p.add_argument("--version", action="version", version=f"pdf_markdown {__version__}")
    sub = p.add_subparsers(dest="command", metavar="{convert,link,inspect,audit,mcp}")

    c = sub.add_parser("convert", help="Convert PDF files or folders into Markdown.")
    c.add_argument("inputs", nargs="+", help="PDF files and/or folders (searched recursively).")
    c.add_argument("-o", "--output", required=True, help="Output folder for the Markdown notes and assets.")
    c.add_argument(
        "--llm",
        choices=("off", "lmstudio", "ollama", "openai"),
        default="off",
        help="Optional local LLM for correction (default: off = deterministic, no network). "
        "'openai' = any OpenAI-compatible local server (llama.cpp, vLLM, LocalAI, Jan, GPT4All).",
    )
    c.add_argument(
        "--llm-url",
        default=None,
        help="Local server URL (loopback only). Default: $PDF_MARKDOWN_LLM_URL, else "
        "http://127.0.0.1:1234/v1 (LM Studio) or http://127.0.0.1:11434 (Ollama); required for 'openai'.",
    )
    c.add_argument("--llm-model", default=None, help="Model name to use (default: $PDF_MARKDOWN_LLM_MODEL or auto).")
    c.add_argument(
        "--llm-pages",
        choices=("auto", "all"),
        default="auto",
        help="Pages sent to the LLM: 'auto' = OCR pages and pages with possible missing text (default); "
        "'all' = also clean text pages.",
    )
    c.add_argument(
        "--image-text",
        choices=("auto", "ocr", "off"),
        default="auto",
        help="Read text inside raster figures with Tesseract: 'auto' = when Tesseract is installed (default).",
    )
    c.add_argument(
        "--describe-images",
        action="store_true",
        help="With --llm and a vision model: add a short, checked description to each figure.",
    )
    c.add_argument(
        "--save-attachments",
        action="store_true",
        help="Save files attached to PDF annotations into attachments/ (default: list them only).",
    )
    c.add_argument(
        "--keep-running-text",
        action="store_true",
        help="Keep running headers, footers and page numbers in the text "
        "(default: removed, and recorded once in the JSON record).",
    )
    c.add_argument(
        "--engine",
        choices=("default", "alt"),
        default="default",
        help="Extractor set: 'default' (pdfplumber / PyMuPDF / Tesseract) or 'alt' (PyMuPDF / pdfplumber / EasyOCR).",
    )
    c.add_argument(
        "--metadata",
        action="append",
        default=[],
        metavar="FILE",
        help="Sidecar metadata matched to the PDFs (repeatable): CSL-JSON (.json), BibTeX (.bib), RIS (.ris) "
        "or CSV (.csv) with one row per document. Matched by SHA-256, file name or DOI.",
    )
    c.add_argument(
        "--lookup",
        choices=("off", "crossref", "openalex"),
        default="off",
        help="Online metadata lookup by DOI (default: off). Only the DOI is sent to the chosen service, "
        "never any text. This is the only option that goes online.",
    )
    c.add_argument(
        "--library",
        choices=("notes", "files", "off"),
        default="notes",
        help="Folder layer after the run: 'notes' = _library/ catalog, nodes and edges, plus a 'Linked documents' "
        "section in each note (default); 'files' = _library/ only, notes untouched; 'off' = none.",
    )
    c.add_argument(
        "--link-fields",
        default="",
        metavar="FIELD[,FIELD]",
        help="Sidecar fields that link documents with the same value, e.g. 'project,client' (default: none).",
    )
    _related_args(c)
    c.add_argument("--ocr-lang", default="auto",
                   help="Tesseract language(s), e.g. 'eng' or 'deu+eng'. Default 'auto': English plus the pack "
                        "of the script or language found on the page, when installed.")
    c.add_argument("--force", action="store_true", help="Convert again even if the PDF and mode are unchanged.")
    c.add_argument("--dry-run", action="store_true", help="List the PDFs that would be converted; write nothing.")

    k = sub.add_parser("link", help="Rebuild the folder layer (_library/ and the notes' link sections) of an output folder.")
    k.add_argument("output", help="Output folder written by 'convert'.")
    k.add_argument("--library", choices=("notes", "files"), default="notes", help="'notes' (default) or 'files' (notes untouched).")
    k.add_argument("--link-fields", default="", metavar="FIELD[,FIELD]", help="Sidecar fields that link documents.")
    _related_args(k)

    i = sub.add_parser("inspect", help="Show the page type and layout signals of PDF pages (read-only).")
    i.add_argument("pdfs", nargs="+", help="PDF file(s).")
    i.add_argument("--max-pages", type=int, default=0, help="Only the first N pages (default: all).")

    a = sub.add_parser("audit", help="Check a conversion output folder; optionally clean it up.")
    a.add_argument("output", help="Output folder written by 'convert'.")
    a.add_argument("--fix", action="store_true", help="Remove unlinked duplicate assets and archive superseded folders.")
    a.add_argument("--dry-run", action="store_true", help="With --fix: only show what would change.")

    m = sub.add_parser("mcp", help="Run the MCP server (stdio) for MCP clients such as LM Studio or Claude Desktop.")
    m.add_argument(
        "--root",
        action="append",
        required=True,
        help="Folder the server may read PDFs from and write output to (repeat for several). Nothing outside is touched.",
    )
    return p


def _related_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--related", action="store_true",
                        help="Also link documents with similar content, from a local embedding server (off by default).")
    parser.add_argument("--embed", choices=("lmstudio", "ollama", "openai"), default="lmstudio",
                        help="Embedding server for --related (default: lmstudio). Loopback addresses only.")
    parser.add_argument("--embed-url", default=None, help="Embedding server URL (required for 'openai').")
    parser.add_argument("--embed-model", default=None,
                        help="Embedding model (default: the first model whose name contains 'embed').")
    parser.add_argument("--related-min", type=_share, default=None, metavar="0..1",
                        help="Lowest cosine similarity for a related link (default 0.80). The right value depends "
                        "on the model: raise it when nearly every document is linked.")


def _share(value: str) -> float:
    try:
        x = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value}")
    if not 0.0 < x <= 1.0:
        raise argparse.ArgumentTypeError(f"must be above 0 and at most 1: {value}")
    return x


def _fields(value: str) -> List[str]:
    return [f.strip().lower() for f in (value or "").split(",") if f.strip()]


def _cmd_link(args: argparse.Namespace) -> int:
    from .library import build_library

    out = Path(args.output).expanduser().resolve()
    if not out.is_dir():
        print(f"[error] Output folder not found: {args.output}", file=sys.stderr)
        return 2
    from .llm import LocalEndpointError
    from .related import Embedder

    try:
        embedder = Embedder(args.embed, args.embed_url, args.embed_model) if args.related else None
    except (LocalEndpointError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    stats = build_library(out, args.library, _fields(args.link_fields), embedder, args.related_min)
    print(f"Linked {stats['documents']} document(s): {stats['document_links']} link(s) between them, "
          f"{stats['notes_changed']} note(s) updated.")
    return 0


def _cmd_convert(args: argparse.Namespace) -> int:
    from .converter import convert_many
    from .llm import LocalEndpointError

    try:
        stats = convert_many(
            args.inputs,
            args.output,
            engine=args.engine,
            llm_backend=args.llm,
            llm_url=args.llm_url,
            llm_model=args.llm_model,
            ocr_lang=args.ocr_lang,
            llm_pages=args.llm_pages,
            image_text=args.image_text,
            describe_images=args.describe_images,
            save_attachments=args.save_attachments,
            keep_running_text=args.keep_running_text,
            force=args.force,
            dry_run=args.dry_run,
            metadata_files=args.metadata,
            lookup=args.lookup,
            library=args.library,
            link_fields=_fields(args.link_fields),
            related=args.related,
            embed=args.embed,
            embed_url=args.embed_url,
            embed_model=args.embed_model,
            related_min=args.related_min,
        )
    except (LocalEndpointError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    return 1 if (stats["failed"] or stats["missing_inputs"]) else 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    import pymupdf
    from .classifier import inspect_document

    status = 0
    for raw in args.pdfs:
        path = Path(raw).expanduser()
        if not path.is_file():
            print(f"[!] File not found: {raw}")
            status = 1
            continue
        doc = pymupdf.open(str(path))
        try:
            info = inspect_document(doc, args.max_pages)
            facts = [f"{info['pages_total']} pages", f"layout: {info['layout']}"]
            if info["versions"] > 1:
                facts.append(f"saved versions: {info['versions']}")
            if info["signature_fields"]:
                facts.append(f"signature fields: {info['signature_fields']} ({info['signed_fields']} signed)")
            if info["xfa"]:
                facts.append("XFA form")
            print(f"File: {path.name} ({', '.join(facts)})")
            for page in info["pages"]:
                prof = page["profile"]
                extras = [f"{key}={page[key]}" for key in ("dpi", "hidden", "direction", "actualtext") if page[key]]
                if page["form_fields"]:
                    extras.append(f"form fields={page['form_fields']}")
                print(
                    f"  Page {page['page']:02d} -> {page['type']:<15} | chars={prof['text_len']} | vectors={prof['num_vectors']} "
                    f"(fill-only {prof['fill_share']:.0%}) | images={prof['num_images']} ({prof['image_coverage']:.0%}) | "
                    f"tables={prof['table_count']} ({prof['table_share']:.0%} of text area) | diagrams={prof['diagram_count']} | "
                    f"oversized={prof['is_oversized_sheet']} | garble={prof['corruption']['garble_ratio']} | "
                    f"invisible={prof['invisible_share']:.0%} | under image={prof['under_image_share']:.0%}"
                    + "".join(f" | {e}" for e in extras)
                )
        finally:
            doc.close()
    return status


def _cmd_audit(args: argparse.Namespace) -> int:
    from .outcome_audit import apply_fixes, print_report, scan_outputs

    report = scan_outputs(Path(args.output).expanduser().resolve())
    print_report(report)
    if not report["exists"]:
        return 1
    if args.fix:
        apply_fixes(report, dry_run=args.dry_run)
    problems = len(report["failed_extractions"]) + len(report["missing_assets"]) + len(report["record_problems"])
    return 1 if problems else 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import run_server

    return run_server([Path(r) for r in args.root])


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "convert":
        return _cmd_convert(args)
    if args.command == "link":
        return _cmd_link(args)
    if args.command == "inspect":
        return _cmd_inspect(args)
    if args.command == "audit":
        return _cmd_audit(args)
    if args.command == "mcp":
        return _cmd_mcp(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
