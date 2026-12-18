# haparchida-pdf-markdown

Turns PDF reports, papers, standards, specifications and slides into clean Markdown notes, with one JSON record and search-ready chunks per document and links between the documents of a folder. It runs locally and checks every page against the PDF's own text, so lost text is flagged.

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24876463.svg)](https://doi.org/10.5281/zenodo.24876463)

> **Status: version 0.9.2 (early release).** Developed with AI assistance. It passes 385 automated tests and a 62-check benchmark on synthetic PDFs, and was tried on 8 published documents (research papers and two slide decks, 90 pages) and a 46-page tagged author manuscript, all on macOS only. Windows and Linux have not been tested yet. Please report any issues.

---

## Overview

### What it does

- **One Markdown note per PDF**, with a YAML header and one section per page, ready for [Obsidian](https://obsidian.md), plain Markdown folders and local AI tools.
- **Each page gets the right treatment.** It first decides what a page holds (text, tables, images, diagrams, slides, a poster, a scan, outlined or broken text) and then reads it in the way that suits it. Tables also go to CSV, figures to image files, and plain flowcharts to Mermaid code.
- **Nothing is lost silently.** Each page is checked against the PDF's text layer and against the letters it draws; missing numbers or words are flagged. A page that cannot be converted says why. Hidden text (for example instructions aimed at AI tools) is shown apart, never mixed in.
- **Documents can be found, cited and linked:** a record per document with its identifiers (DOI, ISBN, DIN/EN/ISO numbers), references, tables and figures; chunks for search and RAG; links between documents (duplicates, versions, citations, shared register fields) as CSV files and in the notes.
- **Optional local AI only:** a model on your own computer can correct OCR pages; its text is used only when a check finds no changed numbers and almost no changed words, otherwise the plain extraction stays. Nothing goes to the cloud; `--lookup` sends only DOIs.

### When to use it

| You have or want | Use |
|---|---|
| Reports, papers, standards, specifications, room schedules or slide decks as PDF | `convert` |
| To know first what kind of PDF a file is, page by page | `inspect` |
| A register (CSV) or a reference-manager export to attach to the PDFs, or links between documents | `convert --metadata …`, `link …` |
| An AI assistant that converts and reads the documents | the MCP server (`mcp --root …`) |
| To link the documents to CDE containers of a project | `sync` in `haparchida-aec-orchestrator` |
| Building plans and other CAD/BIM drawings | `haparchida-vectorpdf-json`: this tool marks such pages `vector-drawing` and does not convert them |
| Handwriting, or scans below 150 dpi | not this tool: these pages get a preview and a notice |

### Commands, MCP tools and skills

<!-- usage-table:start -->
| To do this | Command | MCP tool | Agent kit |
|---|---|---|---|
| See what kind of PDF a file is, page by page | `python -m pdf_markdown inspect <file.pdf>` | `inspect_pdf` | `pdf-document-conversion` (skill)<br>`pdf-document-specialist` (agent) |
| Convert PDFs to Markdown notes and JSON records | `python -m pdf_markdown convert <file-or-folder> -o <dir>` | `convert_pdf` | `pdf-document-conversion` (skill)<br>`pdf-document-specialist` (agent) |
| Preview which files would be converted | `python -m pdf_markdown convert <folder> -o <dir> --dry-run` | — | `pdf-document-conversion` (skill) |
| Correct OCR pages with a local AI model | `python -m pdf_markdown convert <folder> -o <dir> --llm lmstudio` | `check_correction`<br>`correct_page` | `pdf-document-conversion` (skill) |
| Attach register or reference-manager metadata | `python -m pdf_markdown convert <folder> -o <dir> --metadata <file>`<br>`python -m pdf_markdown link <dir> --link-fields <fields>` | — | `pdf-document-conversion` (skill) |
| Find related documents (embeddings, local) | `python -m pdf_markdown link <dir> --related --embed <server>` | — | `pdf-document-conversion` (skill) |
| Check an output folder and clean it up | `python -m pdf_markdown audit <dir>`<br>`python -m pdf_markdown audit <dir> --fix` | `audit_output` | `pdf-document-specialist` (agent) |
| Read a converted document from an assistant | `python -m pdf_markdown mcp --root <dir>` | `get_document_record`<br>`get_page_text` | `pdf-document-specialist` (agent) |
| Link reports and specifications to CDE containers | `haparchida-aec-orchestrator sync <project>` | `trace_artifact` (hub) | `orchestrator-reconcile` (skill) |

Rows that name `haparchida-aec-orchestrator`, a tool marked "(hub)" or the agent kit use the orchestrator, [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator). The agent kit (skills, agents, workflows) lives there and works with any AI assistant.
<!-- usage-table:end -->

Page types, what is not converted and why, page features, data linkage, every output field, all options, the comparison with other converters, and limits and troubleshooting: [docs/reference.md](docs/reference.md). A one-page picture ([SVG](docs/overview.svg), [PNG](docs/overview.png)) and a flowchart of the steps are in [docs/how-it-works.md](docs/how-it-works.md). Supported standards, and what was tested: [docs/standards-and-testing.md](docs/standards-and-testing.md).

### The haparchida series

<!-- series-map:start -->
`haparchida-pdf-markdown` is part of the six-repository `haparchida` AEC series (with `haparchida-dms_ecm-json` noted as an optional future external repository). They share no code: each one reads its own inputs and writes plain files (including `haparchida.card/1` cards) that the others can read. Solid lines are implemented; dashed lines mark optional future external extensions.

```mermaid
flowchart LR
    PDFMD["haparchida-pdf-markdown<br/>reports and standards"]
    VPDF["haparchida-vectorpdf-json<br/>vector drawings"]
    IFC["haparchida-ifc-json<br/>IFC models"]
    OUTLOOK["haparchida-outlook-markdown<br/>e-mails (Outlook macro)"]
    CDE["haparchida-cde-json<br/>CDE registers"]
    DMS["haparchida-dms_ecm-json<br/>optional future external repo"]
    CARDS["native cards<br/>haparchida.card/1"]
    ADAPTER["hub adapters<br/>PDF / mail / IDS / SHACL"]
    HUB["haparchida-aec-orchestrator<br/>registry, export, bench, local AI"]
    CTX("--context feedback<br/>cde, ifc, vectorpdf")
    PDFMD -- "vector-drawing pages" --> VPDF
    CDE & IFC & VPDF --> CARDS
    PDFMD & OUTLOOK --> ADAPTER
    CARDS --> HUB
    ADAPTER --> HUB
    DMS -.-> HUB
    HUB --> CTX
    classDef me fill:#dbe4ff,stroke:#3b5bdb,stroke-width:3px
    classDef dev fill:#f8f9fa,stroke:#868e96,stroke-dasharray:5 5
    classDef step fill:#ffffff,stroke:#adb5bd
    class DMS dev
    class CARDS,ADAPTER,CTX step
    class PDFMD me
```

How `haparchida-pdf-markdown` relates to the others:

| With | What flows | State |
|---|---|---|
| [`haparchida-cde-json`](https://github.com/sw-83/haparchida-cde-json) | cde-json's `--link-workspace` links pdf-markdown catalog rows (`_library/catalog.jsonl`) to containers by SHA-256 or file name | experimental (superseded by hub sync) |
| [`haparchida-vectorpdf-json`](https://github.com/sw-83/haparchida-vectorpdf-json) | pdf-markdown marks `vector-drawing` pages (`inspect`) and leaves them to vectorpdf-json; both write `_library/catalog.jsonl`, `nodes.csv` and `edges.csv`, with the same `edges.csv` columns | today |
| [`haparchida-outlook-markdown`](https://github.com/sw-83/haparchida-outlook-markdown) | attachments you save from the e-mails can be converted with pdf-markdown | today (manual) |
| [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) | the orchestrator's adapter reads the document records; its agent kit can call pdf-markdown as a separate program (no code copied) | implemented |
<!-- series-map:end -->

#### Series Architecture & 6-Repository Static Analysis Snapshot

[![haparchida AEC Series — Architecture and 6-Repository Static Analysis Snapshot](https://raw.githubusercontent.com/sw-83/haparchida-aec-orchestrator/main/docs_repository_visualisation/series_analysis_snapshot.png)](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs_repository_visualisation)

| Scope | Direct links |
|---|---|
| **All 6 repositories** | [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) · [`haparchida-cde-json`](https://github.com/sw-83/haparchida-cde-json) · [`haparchida-ifc-json`](https://github.com/sw-83/haparchida-ifc-json) · [`haparchida-vectorpdf-json`](https://github.com/sw-83/haparchida-vectorpdf-json) · [`haparchida-pdf-markdown`](https://github.com/sw-83/haparchida-pdf-markdown) · [`haparchida-outlook-markdown`](https://github.com/sw-83/haparchida-outlook-markdown) |
| **Hub main folders** | [`aec_orchestrator/contract/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/contract) · [`aec_orchestrator/sync/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/sync) · [`aec_orchestrator/adapters/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/adapters) · [`aec_orchestrator/agent_kit/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/aec_orchestrator/agent_kit) · [`docs/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs) · [`docs_repository_visualisation/`](https://github.com/sw-83/haparchida-aec-orchestrator/tree/main/docs_repository_visualisation) |

For the full interactive offline page (2D Dependency Star Map, 3D Data-Flow Layers L0–L6, and filterable repository diagnosis), download [`haparchida-aec-orchestrator`](https://github.com/sw-83/haparchida-aec-orchestrator) and open `docs_repository_visualisation/index.html` in a browser.

---

## Package Structure

```text
haparchida-pdf-markdown/
├── pdf_markdown/
│   ├── __main__.py          # Entry point for `python -m pdf_markdown`
│   ├── cli.py               # Subcommands: convert, link, inspect, audit, mcp
│   ├── converter.py         # File discovery, cache, page pipeline, one note per PDF
│   ├── classifier.py        # Page profile, the page-type rules, inspect signals
│   ├── extractors/          # text_layer, lines (reading order), ocr_page, drawing (pages not converted)
│   ├── structure.py         # Headings (tags, bookmarks, font size), running headers and footers
│   ├── clauses.py           # Numbered clauses
│   ├── direction.py         # Right-to-left and vertical text
│   ├── layouts.py           # Slide decks, notes pages, handouts, posters
│   ├── tables.py            # Tables: cells, captions, joins, tables without lines, CSV, completeness check
│   ├── figures.py           # Raster images and vector diagrams
│   ├── flowchart.py         # Flowcharts to Mermaid
│   ├── annotations.py       # All annotation types, inline marks, annotations note
│   ├── forms.py             # AcroForm fields, XFA form data, signature fields
│   ├── hidden.py            # Hidden text
│   ├── coverage.py          # Checks each page against the PDF text layer and the letters it draws
│   ├── ocr.py               # Tesseract and EasyOCR, with confidence and word boxes
│   ├── scanprep.py          # Resolution, orientation, deskew, tiles, OCR language
│   ├── glyphs.py            # Glyph dictionary for outlined and garbled pages
│   ├── correction.py        # Local LLM correction and figure descriptions
│   ├── llm_check.py         # Checks LLM text against the plain extraction
│   ├── llm/                 # LM Studio, Ollama and OpenAI-compatible clients, loopback guard
│   ├── linkage.py           # Item IDs, citation links, the JSON record and the chunks
│   ├── metadata.py          # Metadata from XMP, PDF Info, first page and file name; merging
│   ├── identifiers.py       # DOI, ISBN, ISSN, arXiv, standard numbers, URLs
│   ├── references.py        # Reference lists
│   ├── sidecar.py           # CSL-JSON, BibTeX, RIS and CSV sidecar files
│   ├── lookup.py            # Optional online lookup by DOI (Crossref, OpenAlex)
│   ├── library.py           # Folder layer: catalog, nodes, edges, "Linked documents"
│   ├── related.py           # Optional related links from local embeddings
│   ├── mcp_server.py        # Optional MCP server (stdio)
│   ├── core.py              # Text reading (empty ActualText), cleanup, front matter, Tesseract, file helpers
│   ├── assets.py            # SHA-256 asset deduplication
│   └── outcome_audit.py     # Output folder audit and cleanup
├── tests/                   # unittest suite; builds synthetic PDFs at run time
├── docs/
│   ├── how-it-works.md      # Flowchart of the steps, which file to open first, the series map
│   ├── standards-and-testing.md # Supported standards, tested and not tested
│   ├── test-results.md      # Recorded test run on the Duplex Apartment documents
│   ├── reference.md         # Details: page types, features, data linkage, output fields, options, limits
│   ├── overview.svg         # One-page overview picture (vector)
│   └── overview.png         # The same overview as a raster image
├── examples/
│   ├── make_sample_pdf.py   # Builds a synthetic three-page sample PDF
│   ├── sample_output/       # Converter output for that PDF (`--llm off`)
│   └── benchmark.py         # Scores the output for synthetic PDFs with known content
├── requirements.txt         # Python dependencies
├── requirements-mcp.txt     # Optional: the MCP Python SDK, for the MCP server
├── README.md                # This guide
├── CHANGELOG.md             # Release history
├── LICENSE                  # GNU Affero General Public License v3.0
├── SECURITY.md              # Privacy and vulnerability reporting
├── CITATION.cff             # Citation metadata
├── THIRD_PARTY_NOTICES.md   # Licenses of the libraries, programs and services used
├── .env.example             # Optional environment variables (documentation only)
├── .gitattributes           # LF line endings for text files
└── .gitignore               # Keeps PDFs, output, caches and OS files out of the repository
```

---

## Data Schema & Output Format

Each PDF gets its own folder `<output>/<doc_slug>/`:

| Output | Content |
| :--- | :--- |
| `<doc_slug>.md` | the note: YAML front matter, a conversion summary, one `## Page N` section per page |
| `<doc_slug>.json` | the document record: metadata with the source of each field, identifiers, references, every page with its type and checks, every table and figure with its position and the pages that cite it |
| `<doc_slug>.chunks.jsonl` | the note cut into sections, tables, figures, form fields and annotations, each with its heading path, page and checks |
| `<doc_slug>_annotations.md` | the annotations, only if the PDF has any |
| `tables/`, `assets/` | one CSV per table; images, diagrams and page previews |
| `<output>/_library/` | the folder layer: `catalog.jsonl`, `nodes.csv`, `edges.csv` |

The full folder layout, every front-matter field, the record and the chunks, a sample output and the benchmark are in [docs/reference.md](docs/reference.md#output-folder-layout).

---

## Quickstart & Usage

### Requirements

- **Python 3.11 or newer.** Tested with Python 3.11.18 and 3.13.11.
- **Python packages** from [`requirements.txt`](requirements.txt): PyMuPDF, pdfplumber, Pillow and pytesseract. Tested with PyMuPDF 1.27.2 and 2.2, pdfplumber 0.11.9 and 0.11.11, Pillow 12.2 and 13.0, and pytesseract 0.3.13. No other package is needed: the metadata parsers, the lookup and the embedding client use the Python standard library.
- **Tesseract OCR** (tested with 5.5.5) for scanned, outlined and garbled pages, text inside images, and highlights on scans. Its `osd` data turns sideways pages upright; the standard packages below include it. Everything else works without Tesseract; affected pages then contain a short note that it is missing.
  - macOS: `brew install tesseract`. Add `brew install tesseract-lang` for languages other than English, including the vertical CJK packs.
  - Debian/Ubuntu: `sudo apt install tesseract-ocr`, plus language packs such as `tesseract-ocr-deu`.
  - Windows: install Tesseract, for example the UB Mannheim build. The default install folders are found automatically; otherwise set the `TESSERACT_CMD` environment variable to the full path of `tesseract.exe`.
- **Optional:** `pip install easyocr` for `--engine alt` on OCR pages. It installs PyTorch, a large download. EasyOCR was not installed in the tests for this release, so only the fallback to Tesseract was tested.
- **Optional:** a local LLM server for `--llm`, and a local embedding model for `--related`: [LM Studio](https://lmstudio.ai), [Ollama](https://ollama.com) or another OpenAI-compatible server.
- **Optional:** `pip install -r requirements-mcp.txt` (the official MCP Python SDK, tested with 1.30.0) for the MCP server.

---

### 1. Install

```bash
git clone https://github.com/sw-83/haparchida-pdf-markdown.git
cd haparchida-pdf-markdown
python3 -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m unittest discover -s tests   # optional: run the test suite
```

The package is run from the repository folder with `python -m pdf_markdown`. There is no `pip install` of the package itself in this version.

### 2. Try the Sample

```bash
python examples/make_sample_pdf.py sample_project.pdf
python -m pdf_markdown convert sample_project.pdf -o sample_output
```

### 3. Convert Your PDFs

```bash
# One folder, searched recursively (hidden folders and the output folder are skipped)
python -m pdf_markdown convert ~/Documents/Reports -o ~/Notes/PDF

# Several files, OCR in German and English (default: auto)
python -m pdf_markdown convert report.pdf paper.pdf -o converted --ocr-lang deu+eng

# Show which PDFs would be converted, without writing anything
python -m pdf_markdown convert ~/Documents/Reports -o ~/Notes/PDF --dry-run

# With LM Studio (a model must already be loaded); OCR pages and flagged pages are corrected
python -m pdf_markdown convert ~/Documents/Reports -o ~/Notes/PDF --llm lmstudio

# With another OpenAI-compatible local server, e.g. the llama.cpp server
python -m pdf_markdown convert ~/Documents/Reports -o ~/Notes/PDF --llm openai --llm-url http://127.0.0.1:8080/v1
```

All options, the usual local LLM server addresses and the environment variables: [docs/reference.md](docs/reference.md#convert-options).

### 4. Link Documents

```bash
# Match a register (CSV) and a reference-manager export to the PDFs; link documents of the same project
python -m pdf_markdown convert ~/Documents/Reports -o ~/Notes/PDF --metadata register.csv --metadata library.bib --link-fields project

# Fetch published metadata for documents with a DOI (sends only the DOI to Crossref)
python -m pdf_markdown convert ~/Documents/Papers -o ~/Notes/Papers --lookup crossref

# Rebuild the folder layer of an output folder, with related links from LM Studio's embedding model
python -m pdf_markdown link ~/Notes/Papers --related --related-min 0.85

# Same, with Ollama, and without touching the notes
python -m pdf_markdown link ~/Notes/Papers --library files --related --embed ollama --embed-model nomic-embed-text
```

`link` takes `--library notes|files`, `--link-fields`, `--related`, `--embed`, `--embed-url`, `--embed-model` and `--related-min`, as described above. It prints how many documents and links it found.

### 5. Inspect and Audit

```bash
# Page type and the signals behind it, per page (read-only)
python -m pdf_markdown inspect paper.pdf --max-pages 5

# Check an output folder; then preview and apply the cleanup
python -m pdf_markdown audit ~/Notes/PDF
python -m pdf_markdown audit ~/Notes/PDF --fix --dry-run
python -m pdf_markdown audit ~/Notes/PDF --fix
```

What `inspect` prints and what `audit --fix` changes: [docs/reference.md](docs/reference.md#inspect-and-audit).

### 6. MCP Server (optional)

The MCP server lets an MCP client, such as LM Studio, Claude Desktop or another MCP host, use the converter as tools over stdio. Install the SDK first with `pip install -r requirements-mcp.txt`.

```bash
python -m pdf_markdown mcp --root ~/Documents/Reports --root ~/Notes/PDF
```

The tools are listed in the table [above](#commands-mcp-tools-and-skills) and described in [docs/reference.md](docs/reference.md#mcp-tools). Client configuration (LM Studio `mcp.json`, Claude Desktop `claude_desktop_config.json`, and other clients that use the `mcpServers` format). Use absolute paths; `PYTHONPATH` points to the repository folder because the package is not installed:

```json
{
  "mcpServers": {
    "pdf-markdown": {
      "command": "/path/to/haparchida-pdf-markdown/.venv/bin/python",
      "args": ["-m", "pdf_markdown", "mcp", "--root", "/path/to/pdfs", "--root", "/path/to/notes"],
      "env": { "PYTHONPATH": "/path/to/haparchida-pdf-markdown" }
    }
  }
}
```

On Windows, the command is `C:\\path\\to\\haparchida-pdf-markdown\\.venv\\Scripts\\python.exe`. Any other MCP client starts the same command over stdio.

### Exit Codes

| Code | Meaning |
| :--- | :--- |
| `0` | Success. |
| `1` | `convert`: at least one PDF failed or an input was not found. `inspect`: a file was not found. `audit`: failed pages, missing files or broken records were found, or the folder does not exist. |
| `2` | Invalid arguments; a refused (non-loopback) LLM or embedding URL; `link` with a folder that does not exist; or `mcp` without the MCP SDK or with a `--root` that is not a folder. |

---

---

## Methodology, Provenance & Privacy

- **How it works inside:** each page is measured (text, vector paths, images, invisible text, tables, diagrams, sheet size) and fixed rules give its type; the reading order, the self-check of every page against its text layer and the text cleanup are described in [docs/reference.md](docs/reference.md#how-pages-are-processed). With `--llm`, the model's text is used only after the [LLM Output Check](docs/reference.md#llm-output-check).
- **Local only:** the converter reads PDFs and writes files on your computer. There is no telemetry. With `--llm` or `--related`, page text and page images go only to a server on the same computer. Any other host is refused before a request is made, and proxy settings are ignored for these requests. `--lookup` is the one exception: it sends DOIs, and nothing else, to the service you choose.
- **No absolute paths in the output:** notes, records and the cache name each source by its path relative to the input folder given.
- **Personal data in PDFs:**
  - Notes contain the PDF text, and annotation notes contain the author names stored in the annotations.
  - Records contain the metadata, including author names.
  - Form sections contain the values typed into the form.

  Treat the output with the same care as the PDFs.
- **Hidden text and AI tools:** text that a reader cannot see can carry instructions aimed at AI tools ("prompt injection"). The converter keeps such text out of the converted text, the chunks and the LLM input, and shows it apart as inert code with its reason, so a person can check it.
- **Data neutrality:** the example, the benchmark and the test fixtures are synthetic. Every name and value in them is invented.
- **Test results:** a recorded run on the 47 product documents of the open Duplex Apartment dataset, with all options and the MCP tools, is in [docs/test-results.md](./docs/test-results.md).
- **AI-assisted development:** this public version (`0.9.2`) was written with AI coding assistance, based on a privately used earlier tool (see [CHANGELOG.md](CHANGELOG.md)). Before publication it was checked with automated tests, the benchmark, a real-world test on published documents, and audits for privacy, licenses and portability.

---

## License & Attribution

Licensed under the **[GNU Affero General Public License v3.0 only](LICENSE)** (`SPDX-License-Identifier: AGPL-3.0-only`).

The converter is built on PyMuPDF, which is available under the AGPL-3.0 or a commercial license from Artifex. If you share a modified version of this converter, or offer it to others over a network, the AGPL requires you to make its source code available under the same license. The licenses of the libraries and programs used, and the terms of the optional lookup services, are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). See [CHANGELOG.md](CHANGELOG.md) for the version history.

---

---

## Citation, Security & Contributing

- **Citation:** use GitHub's **Cite this repository** button (based on [`CITATION.cff`](CITATION.cff)). Archived on Zenodo: DOI [10.5281/zenodo.24876463](https://doi.org/10.5281/zenodo.24876463) (all versions; it resolves to the latest).
- **Security & privacy reporting:** see [`SECURITY.md`](SECURITY.md).
- **Issues & contributions:** bug reports and pull requests are welcome through GitHub Issues. Test reports from Windows and Linux are especially useful for `0.9.2`. Please never attach confidential PDFs; reproduce the problem with a synthetic PDF instead. Run `python -m unittest discover -s tests` and `python examples/benchmark.py` before opening a pull request.
