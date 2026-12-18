# SPDX-License-Identifier: AGPL-3.0-only
"""
MCP server (optional)
---------------------
Lets MCP clients (LM Studio, Claude Desktop, other MCP hosts) use the converter as
tools over stdio:

    python -m pdf_markdown mcp --root /path/to/pdfs --root /path/to/notes

Tools:
  inspect_pdf       page types and layout signals (read-only)
  convert_pdf       convert a PDF or a folder into Markdown notes (writes files)
  audit_output      check an output folder (read-only)
  get_document_record  the JSON record of one converted document and its links
                    to the other documents of the folder (read-only)
  get_page_text     plain extraction of one page, with its type and checks
  check_correction  check a corrected page text against the extraction
                    (lets the client's own model do the correction, safely)
  correct_page      correct one page with a local LLM server; nothing is written

Safety: every path must lie inside one of the `--root` folders (after resolving
symbolic links); anything else is refused. LLM servers must be on this computer
(loopback), as everywhere in this tool. The server never looks metadata up
online (`--lookup` is a CLI option only). Needs the official MCP Python SDK:
`pip install "mcp>=1.27,<2"` (see requirements-mcp.txt).
"""

from __future__ import annotations

import contextlib
import io
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

INSTALL_HINT = 'The MCP server needs the MCP Python SDK: pip install "mcp>=1.27,<2"'
MAX_LOG_CHARS = 6000

INSTRUCTIONS = (
    "Local PDF to Markdown converter. Everything runs on this computer. Paths must lie inside the folders "
    "the server was started with. To correct a page with your own model: call get_page_text, correct the "
    "text without changing numbers, dates, units or placeholders such as [[TABLE p3-1]], then call "
    "check_correction with the original and your corrected text, and use your text only if ok is true. "
    "After convert_pdf, get_document_record returns a document's metadata, identifiers, items and its links "
    "to the other documents of the output folder. The server never looks anything up online. "
    "Complex vector drawings (building plans, CAD sheets) are out of scope and not converted."
)


class PathNotAllowed(PermissionError):
    pass


def resolve_inside(raw: str, roots: List[Path]) -> Path:
    """Resolve `raw` and refuse it unless it lies inside one of `roots`."""
    path = Path(raw).expanduser().resolve()
    for root in roots:
        if path == root or root in path.parents:
            return path
    raise PathNotAllowed(f"Path is outside the allowed folders: {raw}")


@contextlib.contextmanager
def _captured():
    """Collect prints of the converter (stdout belongs to the MCP protocol in stdio mode)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def _tail(text: str) -> str:
    return text if len(text) <= MAX_LOG_CHARS else "…" + text[-MAX_LOG_CHARS:]


def build_server(roots: List[Path]):
    """Create the FastMCP server for the given root folders."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:  # optional dependency
        raise RuntimeError(INSTALL_HINT) from exc

    from .classifier import OCR_TYPES, inspect_document
    from .converter import convert_many, extract_single_page
    from .correction import correct_page as llm_correct_page
    from .llm import get_llm_handler
    from .llm_check import check_llm_text
    from .outcome_audit import scan_outputs

    allowed = [Path(r).expanduser().resolve() for r in roots]
    for root in allowed:
        if not root.is_dir():
            raise ValueError(f"--root is not a folder: {root}")

    server = FastMCP("pdf-markdown", instructions=INSTRUCTIONS, log_level="WARNING")

    @server.tool()
    def inspect_pdf(path: str, max_pages: int = 0) -> Dict[str, Any]:
        """Page type and layout signals of each page of a PDF (read-only). max_pages=0 means all pages."""
        import pymupdf

        pdf = resolve_inside(path, allowed)
        with _captured():
            doc = pymupdf.open(str(pdf))
            try:
                info = inspect_document(doc, max_pages)
                pages = []
                for page in info.pop("pages"):
                    prof = page.pop("profile")
                    pages.append(
                        {
                            **page,
                            "chars": prof["text_len"],
                            "vectors": prof["num_vectors"],
                            "images": prof["num_images"],
                            "tables": prof["table_count"],
                            "diagrams": prof["diagram_count"],
                        }
                    )
                return {"file": pdf.name, **info, "pages": pages}
            finally:
                doc.close()

    @server.tool()
    def convert_pdf(
        path: str,
        output_dir: str,
        llm: str = "off",
        llm_url: Optional[str] = None,
        llm_model: Optional[str] = None,
        llm_pages: str = "auto",
        ocr_lang: str = "auto",
        force: bool = False,
    ) -> Dict[str, Any]:
        """Convert a PDF file or a folder of PDFs into Markdown notes in output_dir (writes files).
        llm: off, lmstudio, ollama or openai (local servers only)."""
        src = resolve_inside(path, allowed)
        out = resolve_inside(output_dir, allowed)
        with _captured() as buf:
            stats = convert_many(
                [str(src)], str(out), llm_backend=llm, llm_url=llm_url, llm_model=llm_model,
                llm_pages=llm_pages, ocr_lang=ocr_lang, force=force, allowed_roots=allowed,
            )
        return {"stats": stats, "output_dir": str(out), "log": _tail(buf.getvalue())}

    @server.tool()
    def audit_output(output_dir: str) -> Dict[str, Any]:
        """Check an output folder written by convert_pdf (read-only)."""
        out = resolve_inside(output_dir, allowed)
        with _captured():
            report = scan_outputs(out)
        pairs = lambda key: [{"folder": f, "pages": p} for f, p in report.get(key, [])]  # noqa: E731
        return {
            "exists": report["exists"],
            "folders": report["total_folders"],
            "failed_extractions": [{"folder": f, "reason": r} for f, r in report["failed_extractions"]],
            "missing_files": [{"folder": f, "file": r} for f, r in report["missing_assets"]],
            "table_warnings": pairs("table_warnings"),
            "coverage_warnings": pairs("coverage_warnings"),
            "ocr_low_confidence": pairs("ocr_low_confidence"),
            "not_converted": pairs("not_converted"),
            "hidden_text": pairs("hidden_text"),
            "llm_rejected": pairs("llm_rejected"),
            "record_problems": [{"folder": f, "problem": p} for f, p in report["record_problems"]],
        }

    @server.tool()
    def get_document_record(output_dir: str, slug: str) -> Dict[str, Any]:
        """The JSON record of one converted document (metadata, identifiers, pages, items, references)
        plus its links to other documents of the folder (read-only). slug = the document folder name."""
        import csv
        import json

        from .library import LIBRARY_DIR

        out = resolve_inside(output_dir, allowed)
        if not re.fullmatch(r"[^/\\:]+", slug or "") or slug.startswith((".", "_")):
            raise ValueError(f"not a document folder name: {slug!r}")
        path = resolve_inside(str(out / slug / f"{slug}.json"), allowed)
        if not path.is_file():
            raise ValueError(f"no record for '{slug}' in {out} (convert it first)")
        record = json.loads(path.read_text(encoding="utf-8"))
        links = []
        edges = out / LIBRARY_DIR / "edges.csv"
        if edges.is_file():
            with open(edges, encoding="utf-8", newline="") as fh:
                links = [row for row in csv.DictReader(fh) if slug in (row.get("source"), row.get("target"))]
        record["links"] = links
        return record

    def _page(path: str, page: int):
        pdf = resolve_inside(path, allowed)
        with tempfile.TemporaryDirectory() as tmp, _captured():
            return extract_single_page(pdf, page - 1, Path(tmp))

    def _page_info(result) -> Dict[str, Any]:
        cov = result.coverage
        return {
            "page": result.page_num + 1,
            "page_type": result.page_type,
            "not_converted": result.not_converted or None,
            "hidden_text": [{"reason": h.reason, "text": h.text[:300]} for h in result.hidden],
            "ocr_confidence": result.ocr_confidence,
            "coverage_ok": None if cov is None else cov.ok,
            "missing_from_text_layer": [] if cov is None else (cov.missing_values + cov.missing_words)[:20],
            "check_with_ocr": result.page_type in OCR_TYPES,
        }

    @server.tool()
    def get_page_text(path: str, page: int) -> Dict[str, Any]:
        """Plain extraction of one page (1-based): Markdown text with [[TABLE ..]] / [[FIGURE ..]]
        placeholders, the rendered tables, the page type and its checks. Nothing is written."""
        result = _page(path, page)
        from .tables import render_table

        info = _page_info(result)
        info["text"] = result.body
        info["tables"] = {t.placeholder: render_table(t) for t in result.tables}
        return info

    @server.tool()
    def check_correction(source: str, corrected: str, ocr: bool = False) -> Dict[str, Any]:
        """Check a corrected page text against the extracted `source` (from get_page_text).
        Use the correction only if ok is true. ocr=true for scan, outlined-text and garbled pages."""
        check = check_llm_text(source, corrected, ocr=ocr, words=not ocr)
        return {
            "ok": check.ok,
            "lost_values": check.lost,
            "added_values": check.added,
            "new_words": check.new_words,
            "dropped_words": check.lost_words,
        }

    @server.tool()
    def correct_page(
        path: str, page: int, llm: str = "lmstudio", llm_url: Optional[str] = None, llm_model: Optional[str] = None
    ) -> Dict[str, Any]:
        """Correct one page (1-based) with a local LLM server and check the result. Nothing is written."""
        import pymupdf

        handler = get_llm_handler(llm, base_url=llm_url, model=llm_model)
        if handler is None or not handler.check_server():
            return {"ok": False, "error": f"No local LLM server reachable for '{llm}'."}
        pdf = resolve_inside(path, allowed)
        result = _page(path, page)
        if result.out_of_scope:
            return {**_page_info(result), "ok": False, "error": f"Page not converted: {result.not_converted}."}
        original = result.body
        doc = pymupdf.open(str(pdf))
        try:
            with _captured():
                check = llm_correct_page(handler, doc, result)
        finally:
            doc.close()
        info = _page_info(result)
        info.update(
            {
                "ok": bool(check and check.ok),
                "original": original,
                "corrected": result.body if result.llm_used else None,
                "warnings": result.notices,
            }
        )
        return info

    return server


def run_server(roots: List[Path]) -> int:
    """Start the stdio server (blocks until the client disconnects)."""
    try:
        server = build_server(roots)
    except (RuntimeError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    server.run()
    return 0
