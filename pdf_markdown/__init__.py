# SPDX-License-Identifier: AGPL-3.0-only
"""PDF to Markdown: page-typed PDF-to-Markdown conversion for local workflows.

Each page gets one of 13 types (text, table, mixed-raster, mixed-diagram, slide, poster,
scan, searchable-scan, outlined-text, garbled; vector-drawing, handwriting and xfa-form
are not converted, with a notice that says why) and a matching extractor. Tables also go
to CSV, flowcharts to Mermaid, PDF annotations are kept, hidden text is listed apart, and
every page with a text layer is checked against it.

For data linkage, every document gets a JSON record (metadata, identifiers, references,
pages and traceable items) and search-ready chunks, and the documents of an output folder
are linked to each other (`_library/`).

An optional local LLM server (LM Studio, Ollama or any OpenAI-compatible server on the
same machine) can correct pages, and a local embedding server can add `related` links.
Nothing is sent elsewhere, except the DOI with the opt-in `--lookup`.
"""

__version__ = "0.9.0"

try:  # PyMuPDF 1.27 prints a hint about an optional add-on to stdout on the first table
    # search; stdout carries the MCP protocol in server mode, so switch the hint off
    import pymupdf as _pymupdf

    getattr(_pymupdf, "no_recommend_layout", lambda: None)()
    del _pymupdf
except ImportError:  # pragma: no cover - the CLI reports the missing dependency
    pass
