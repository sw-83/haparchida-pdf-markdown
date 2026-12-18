# Changelog

All notable changes to this project are documented in this file.

## Unreleased

## 0.9.2 (2026-12-18)

Fixes from a review. Three of them close gaps in what `SECURITY.md` promises. Documents with hidden text are converted again in the next run, so that their old output is replaced.

### Security
- Hidden text (white on white, tiny, covered) inside a ruled table no longer enters the table, its CSV file and the search chunks. It is listed apart, like other hidden text.
- MCP server: converting a folder no longer follows a symbolic link to a PDF outside the `--root` folders. The file is named in the log.
- `--llm` and `--related`: a local server that answers with a redirect is refused, so page text cannot be sent on to another computer. This applies to every redirect: if your server redirects to another path on the same computer, give that final address.

### Fixed
- Visible text is no longer taken for hidden text because a field on one side of it has the same colour, such as large grey digits above a grey row or a white title on a colour gradient. It was missing from the text and listed as hidden.
- An empty ruled table no longer gives its number to the next table on the page. Before, one of the two tables was lost.
- Tables over a page break: a data row whose values also stand in the first rows is kept. Only a repeated header is removed, also one of two rows.
- The list of running headers and footers (`running_text`) in the JSON file has the same order in every run.
- Two different PDFs never share an output folder. Before, `b/report.pdf` replaced the output of `a/report.pdf` from an earlier run, and on macOS and Windows `plan.pdf` replaced `Plan.pdf`. The second one now gets a number (`report_1a2b3c`) and keeps that name in later runs; a new version of a file still replaces its own output.

## 0.9.1 (2026-12-15)

Fixes for table search and figure descriptions, and new documentation. Outputs keep the same format.

### Added
- Zenodo DOI `10.5281/zenodo.24876463` (all versions) in `CITATION.cff` and as a badge in the README. Version 0.9.0 has the DOI `10.5281/zenodo.24876464`.
- `docs/how-it-works.md` with a flowchart of the page pipeline (classify, extract by text layer or OCR or a notice, tables, check, optional checked LLM correction, link and write, folder layer), which file to open first, and the series map; `docs/overview.svg` and `docs/overview.png`, a one-page overview picture.
- README: new section "The haparchida series" with one map of the `haparchida-*` repositories (this one highlighted) and a table of what pdf-markdown gives to and takes from each of them, including the orchestrator; the README links the new docs page.
- `docs/test-results.md`: a recorded test run on the 47 product documents of the open Duplex Apartment dataset (all options and MCP tools), linked from `docs/reference.md` and the README section "Methodology, Provenance & Privacy".
- `docs/standards-and-testing.md`: supported standards and formats, what was tested and what was not.
- README: a picture of the series analysis page with links to the folders of each repository.

### Changed
- README rewritten in the shape shared by all `haparchida-*` repositories: "What it does", "When to use it", and a table "Commands, MCP tools and skills" (task → command → MCP tool → agent-kit skill or agent), then the series map, structure, outputs, quickstart grouped by task, methodology, licence and citation. Longer reference detail moved unchanged to the new `docs/reference.md`.

### Fixed
- Table search no longer runs PyMuPDF's layout model (`find_tables(use_layout=False)` where PyMuPDF has the option). PyMuPDF 2.x installs `pymupdf_layout` itself, and its model crashed the whole process with a segmentation fault on a one-page manufacturer data sheet, so every later file of a batch was lost. Tables are now found with the same geometric finder as with PyMuPDF 1.27, whatever the PyMuPDF version. With PyMuPDF 2.x, tables may therefore be found slightly differently than with 0.9.0.
- `--describe-images` reports its result in the log (`Figure descriptions: <n> of <m> figure(s) in '<file>'`). When no figure got a description and none was rejected, the line says that the model gave no answer and that the option needs a model that reads images. Before, a text-only model ended the step without any notice.

## 0.9.0 (2026-12-05)

First public release. It passes 368 automated tests and a 62-check benchmark on synthetic PDFs with Python 3.11 and 3.13 on macOS. It was tried on 8 published documents (research papers and two slide decks, 90 pages) and a 46-page tagged author manuscript, with a real local model in LM Studio, and with two local embedding models. It has not been tested on Windows or Linux yet.

### Added
- Command-line interface `python -m pdf_markdown` with the subcommands `convert`, `link`, `inspect`, `audit` and `mcp`.
- Thirteen page types, each with its own handling. `page_types` in the front matter gives the type of each page.
  - Read from the text layer: `text`, `table`, `mixed-raster`, `mixed-diagram`, `slide`, `poster`.
  - Read by OCR: `scan`, `searchable-scan`, `outlined-text`, `garbled`.
  - Not converted, with a notice that says why: `vector-drawing` (out of scope), `handwriting` (excluded), `xfa-form` (dynamic XFA).
- Data linkage:
  - a document ID (`doc_id`) and item IDs that are also Obsidian block IDs (`^p3-t1`, `^p3-f2`, `^p3-form`, `^p3-a1`, `^p3-hidden`);
  - citation links from "Table 3" or "Fig. 2" in the text to the item, and "Cited on page …" under each item;
  - a JSON record per document (`<slug>.json`): metadata with the source of each field, identifiers, references, pages, and items with page, position, caption, section, files and citing pages;
  - search- and RAG-ready chunks (`<slug>.chunks.jsonl`) with heading path, page label, anchor and the checks of their page.
- Metadata from the PDF (XMP, Info dictionary, first page) and from sidecar files (`--metadata`: CSL-JSON, BibTeX, RIS, CSV), matched by SHA-256, file name or DOI. Extra CSV columns become front-matter fields. `metadata_sources` records where each field came from.
- Identifiers found offline: DOI, ISBN and ISSN (with checksums), arXiv IDs, standard numbers (DIN, EN, ISO, IEC, VDI and others) and URLs, split into the document's own and the ones it mentions. Reference lists are split into entries with DOI, year and title.
- Optional online lookup by DOI (`--lookup crossref|openalex`, off by default): the only feature that goes online, and only the DOI is sent. Answers are cached.
- Folder layer (`_library/`: `catalog.jsonl`, `nodes.csv`, `edges.csv`), rebuilt after every run and with the `link` command.
  - Links are deterministic: `duplicate`, `same_identifier`, `cites`, `version_of`, and `has_<field>` for fields named with `--link-fields`.
  - A "Linked documents" section is added to each note (`--library notes|files|off`).
- Optional `related` links from a local embedding server (`--related`, `--embed lmstudio|ollama|openai`, `--embed-url`, `--embed-model`, `--related-min`), with a vector cache.
- Page features:
  - headings from the tag tree, the bookmarks or font size;
  - running headers and footers removed and recorded (`--keep-running-text` keeps them in the text, `running_text_kept` in the JSON record);
  - printed page labels;
  - footnotes linked to their markers;
  - numbered clauses kept as headings, with a clause tree in the record;
  - right-to-left and vertical text put into reading order;
  - rotated pages turned upright before they are read;
  - pages whose empty `/ActualText` tags hide the drawn text read without the tags, and listed (`actualtext_ignored_pages`, a note in the page line, the JSON record).
- Slides and posters: slide decks, notes pages and handouts become `### Slide N: <title>` sections with bullets and speaker notes; posters are read column by column, with a sheet preview.
- Safety and exclusion:
  - hidden text (outside the page, invisible, transparent, tiny, under an unapplied redaction, background-coloured, covered) listed apart in a `CAUTION` callout, and kept out of the text, the chunks, the LLM and the self-check (`hidden_text_pages`);
  - searchable scans read by OCR again, with the old OCR layer ignored;
  - form fields (AcroForm) listed in a `### Form fields` section, and XFA form data listed;
  - signature fields listed but not converted or checked;
  - saved versions noted, with only the last version converted (`pdf_versions`).
- OCR preparation (`scanprep.py`):
  - resolution bands: below 150 dpi not converted, 150–299 dpi read with a warning (`low_resolution_pages`), 300 dpi recommended;
  - orientation and script detection, and deskew up to 5°;
  - tiles for very large pages;
  - `--ocr-lang auto` (the new default): English plus the pack of the script or language found on the page.
- Glyph dictionary (`glyphs.py`): OCR readings pooled over every copy of a glyph, to respell outlined text and to decode text layers with broken font maps.
- Tables (`tables.py`, shared by both engines):
  - a CSV file per table (UTF-8 with BOM, with a guard against spreadsheet formulas);
  - captions as table headings;
  - merged cells filled;
  - tables that run over a page break joined, without the repeated header;
  - wide tables printed side by side on two pages joined;
  - tables without ruling lines found where words line up in columns;
  - text in the table area outside every cell kept;
  - thin grid columns and rows from cell shading or double borders dropped, and text turned by 90° in a cell read in its reading order;
  - a completeness check per table (`table_warnings`): values missing from the cells, and neighbouring columns that repeat in every row.
- Annotations:
  - all common types, including ink, shapes, stamps, insertion marks, redaction marks and file attachments;
  - for each one: author, dates, colour, state and reply threads;
  - marked passages shown in the text (`==…==`, `~~…~~`, `<u>…</u>`) with footnotes, also across paragraphs;
  - cropped images of ink and shapes;
  - `--save-attachments` to save attached files.
- Raster images:
  - placed in reading order and saved as stored, with transparency kept and CMYK converted;
  - captions used as alt text;
  - text inside images read with OCR (`--image-text`);
  - optional checked descriptions from a local vision model (`--describe-images`).
- Simple vector diagrams (flowcharts, charts) saved as PNG images, with their text listed under them. Plain flowcharts are also written as Mermaid code (`flowchart.py`).
- Outlined text (letters drawn as vector shapes) read with OCR. OCR pages get a mean confidence score (`ocr_low_confidence`).
- Self-check: every page with a text layer is compared with that text layer, and a page with missing values or words gets a warning (`coverage_warnings`). A second count compares the letters and digits the page draws (from its glyphs) with the note, so text lost while the text layer is read is flagged too.
- `--llm off|lmstudio|ollama|openai`:
  - `openai` covers OpenAI-compatible local servers such as the llama.cpp server, vLLM, LocalAI, Jan and GPT4All;
  - optional `PDF_MARKDOWN_LLM_API_KEY`;
  - `--llm-model`, plus `PDF_MARKDOWN_LLM_URL` / `PDF_MARKDOWN_LLM_MODEL`.
  - The default is `off`: deterministic, with no network calls.
- `--llm-pages auto|all`: by default only OCR pages and pages with a self-check warning go to the LLM. Tables and figures are never sent; the model sees placeholders that must come back unchanged. Corrected pages are marked (`llm_corrected_pages`).
- Loopback-only guard for the LLM: any URL other than `127.0.0.1`, `localhost` or `::1` is refused before any request or output, and proxy environment variables are ignored for LLM requests.
- LLM output check (`llm_check.py`): before LLM text replaces the extracted text of a page, every number, date and unit must match. On pages with a text layer, at most a few words may be added or dropped; on a flagged page, text may be restored only from the PDF text layer. On OCR pages, typical OCR confusions are forgiven. Otherwise the plain extraction is kept, the page gets a warning callout, its number is recorded in `llm_rejected_pages`, and `audit` lists it. A figure description that names values not in the figure is not shown.
- Optional MCP server (`python -m pdf_markdown mcp --root …`, official MCP Python SDK, `requirements-mcp.txt`):
  - tools to inspect, convert and audit, and to get a document's record and links;
  - tools to get a page's text and check a correction made by the client's own model, or correct a page with a local server;
  - every path must lie inside the given root folders.
- `audit` lists table, coverage, OCR, not-converted, low-resolution, hidden-text and LLM warnings. It checks that linked CSV files and attachments exist, that each JSON record and chunk file parses, and that the folder layer points to existing documents.
- `inspect` shows the signals behind each page type: text, vectors, images, tables, diagrams, invisible text, scan resolution, hidden text, form fields, reading direction, ignored empty replacement text, and per file the layout, saved versions, signatures and XFA.
- `--engine default|alt` to switch between the two extractor sets, and `--ocr-lang` for the Tesseract languages, with a warning when a language is not installed.
- Incremental cache in the output folder (`.pdf_markdown_cache.json`), keyed by document, SHA-256 and mode (all output options, the lookup and the matched sidecar record), with `--force` and `--dry-run`.
- Tesseract discovery through `TESSERACT_CMD`, `PATH` and the usual install folders on macOS and Windows.
- unittest suite with synthetic PDFs, mock LM Studio, Ollama and OpenAI-compatible servers (chat and embeddings), a mocked lookup service, and an in-memory MCP client. `examples/benchmark.py` scores the output for synthetic PDFs with known content.
- Synthetic sample under `examples/` and the release files `README.md`, `LICENSE` (`AGPL-3.0-only`), `SECURITY.md`, `CITATION.cff`, `THIRD_PARTY_NOTICES.md`, `.gitignore` and `.gitattributes`.

### Changed (compared with the private test phase)
- The four private page types (`T1`–`T4`) are replaced by the thirteen page types above.
- The private tool's link to one reference manager (its notes and tags) is replaced by neutral sidecar formats that every reference manager and spreadsheet can export, and by the folder layer.
- **Complex vector drawings are out of scope.** Building plans and CAD/BIM sheets get a preview image and a notice (`not_converted_pages`). The SVG export, title-block parsing, label OCR and LLM drawing analysis of the private tool were removed; a separate tool for architectural drawings is planned.
- Rich vector graphics on text pages are no longer exported as SVG but rasterized as diagrams.
- The note title comes from the metadata; the file name stays in `aliases`.
- Rebuilt as one Python package with relative imports; no setup-specific paths, folder names or tags.
- The output names sources only by their path relative to the input folder; absolute paths are never written.
- Asset file names are based on the document slug, so Markdown links also work for PDF names that contain spaces.
- Neutral wording in prompts, headings and tags (`pdf_markdown/...`); no emoji in generated headings.
- Zero-width characters are removed by the built-in text cleanup.
- PyMuPDF is imported as `pymupdf` (the old name `fitz` gives a deprecation warning in PyMuPDF 2.x), and its stdout hint about an optional layout package is switched off.

### Fixed
- Tagged PDFs whose tags give the text an empty replacement (`/ActualText ()`), as some PDF writers do, came out as nearly empty notes: PyMuPDF takes the empty replacement instead of the drawn letters. Such pages are now read without the tags, by both engines' text and table readers.
- Table headers turned by 90° were written backwards ("c c A _ m o C"), and cell shading inside the grid split each column, so values were repeated.
- With `--engine alt` on PyMuPDF 1.27, words with an underscore were split inside a cell ("Com Acc _"); cells now take whole words.
- Long page lists in the conversion summary are shortened to ranges (`1–46`).
- Text inside a table area but outside the detected cells was dropped without a warning; it is now kept and checked.
- Pages whose letters are vector shapes were treated as drawings; they are now read with OCR.
- Annotation notes link to the document note by its actual file name.
- PDF names with parentheses gave links that the audit reported as missing files; parentheses are now replaced in folder and file names.
- `audit --fix --dry-run` now says how many folders it would archive (it said 0).
- `audit` keeps the linked copy when it finds byte-identical assets; before, the result depended on file order.
- LM Studio: only models that are already loaded are used (native `/api/v0/models` list). Before, a model that was only downloaded could be picked, which made LM Studio load it on demand, and non-chat models could be chosen.
- The cache stores the mode that was actually used. An LLM run that fell back to plain extraction is redone once the server is reachable.
- One broken PDF no longer stops a batch; it is logged and counted as failed.
- Headings in model output are demoted below the page headings, and stray horizontal rules from the model are removed.

## 0.8.0 (2026, private test phase)

Internal test versions, used privately and not published. They set up the basic workflow that 0.9.0 rewrites:
- page classification into four types (text and tables, mixed figures, scans, technical drawings), with one extractor per type;
- an optional local LLM for unclear pages, text cleanup and drawing analysis;
- SVG export and title-block extraction for vector drawings;
- asset deduplication by SHA-256;
- export of highlights and comments into a separate note;
- an audit of the output folder.
