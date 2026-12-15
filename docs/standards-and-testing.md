# Supported Standards and Test Coverage

This document describes how **`haparchida-pdf-markdown`** relates to European, international, and national document & AEC digitalisation standards, what has been verified through automated tests and PDF benchmarks, and what has **not** yet been tested.

"Supported" means that the tool reads, writes or checks data of this kind. It is not a claim of conformance, certification or legal compliance.

## 1. European & International Standards Supported

| Standard / Regulation | Scope in `haparchida-pdf-markdown` | Status |
| :--- | :--- | :--- |
| **ISO 32000 (PDF 1.7 / 2.0)** | Classifies every page into 13 page types (text, tables, raster images, diagrams, slides, posters, scans, searchable scans, XFA forms, outlined text, garbled text, vector drawings, handwriting) and verifies extraction against the PDF text layer and drawn glyphs. | Supported |
| **Project documents next to an ISO 19650 CDE** | Extracts specifications, reports, permits, room schedules, and standards into traceable Markdown + JSON records + RAG chunks + `_library/` citation/duplicate/version graphs read by `haparchida-aec-orchestrator`. | Supported |
| **ISO 26324 (DOI) / ISO 2108 (ISBN) / ISO 3297 (ISSN)** | Extracts standard identifiers and references, supports sidecar bibliographic metadata (CSL-JSON, BibTeX, RIS, CSV), and optional opt-in DOI lookup (`--lookup`). | Supported |
| **EU AI Act Art. 14 & Data Sovereignty** | Deterministic and offline by default; optional `--llm` correction and `--related` embeddings enforce loopback-only local servers (`127.0.0.1` / `::1` / `localhost`) and cross-check LLM output against plain text extraction (`llm_check.py`). | Design aim, no conformance claim |
| **EU GDPR & Clean Output Hygiene** | Strips absolute home paths from outputs, keeps hidden PDF text separated, and leaves complex CAD drawings to `haparchida-vectorpdf-json`. | Design aim, no conformance claim |

## 2. National Document Conventions Supported

| Jurisdiction | National Standard / Document Type | What `haparchida-pdf-markdown` reads |
| :--- | :--- | :--- |
| **Germany / DACH (DE / AT / CH)** | **DIN / VDI / SIA / ÖNORM standards**, **Baubeschreibungen**, **Raumbücher**, **Permit reports** | Recognizes standard numbers (`DIN`, `EN`, `ISO`, `VDI`, `SIA`, `ÖNORM`), multi-page joined tables (exported to CSV), German/English clause numbering, and PDF annotations (`/Annots`). |
| **Pan-European / International** | **EN / Eurocodes**, **EU Directives (EPBD, CPR)**, **Academic & Technical Reports** | Preserves clause hierarchies, tables with merged cells, Mermaid flowcharts, and cross-document citation links in `_library/`. |

## 3. What Has Been Tested (Verified)

| Area | Verification Method | Result |
| :--- | :--- | :--- |
| **13-Page-Type Classifier & Extractors** | Comprehensive unittest suite + 62-check built-in benchmark with PyMuPDF 2.2. | Verified (`370` tests, `62/62` benchmark) |
| **Body Text & Numeric Fidelity** | Measured against PyMuPDF4LLM, MarkItDown, and Docling across 8 published documents (90 pages) and a 46-page manuscript: 100.0% of words and 99.9% of numbers kept in the 8 documents (version 0.9.0, 2026-12-05; see [reference.md](reference.md)). | Verified |
| **Empty `/ActualText ()` & Drawn-Letter Coverage** | Regression tests for PyMuPDF 1.27+ empty `/ActualText` suppression and drawn-glyph self-checks. | Verified |
| **Table CSV Joins, Annotations, & `_library/` Graph** | Multi-page table joins, inline + companion annotations, DOI/citation/duplicate/version graph linking, and MCP server tools. | Verified |
| **Hub Integration (`haparchida-aec-orchestrator`)** | Records ingested via hub adapter into `registry.json` during open-building series tests (Duplex Apartment). | Verified |

## 4. What Has NOT Been Tested / Known Limitations

| Area | Status | Notes / Risk |
| :--- | :--- | :--- |
| **Complex Architectural Vector CAD Drawings** | Out of scope by design | Flagged as `vector-drawing` with preview/notice and routed to `haparchida-vectorpdf-json`. |
| **Handwritten Notes & XFA Dynamic Forms** | Excluded / notice only | Handwriting and dynamic XFA forms are detected and reported as not converted rather than guessed. |
| **Non-Latin / Right-to-Left (RTL) Complex Layouts** | Limited testing | Reading-direction detection exists, but benchmark corpora are primarily English and German. |
| **Windows & Linux Runtime Execution** | Developed & tested on macOS | Tested on macOS with Python 3.11 & 3.13; Windows/Linux OCR (`tesseract`) paths are untested. |
| **License Boundary (`AGPL-3.0-only`)** | External tool in series | Licensed `AGPL-3.0-only` (due to PyMuPDF); used by `haparchida-aec-orchestrator` strictly as an optional external CLI/MCP tool that shares no code with it. |
