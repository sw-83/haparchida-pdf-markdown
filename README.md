# PDF to Markdown

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24876463.svg)](https://doi.org/10.5281/zenodo.24876463)

A local command-line converter that turns PDF files into clean Markdown notes, and into data that search, RAG and graph tools can link. Each PDF becomes one note with a YAML front-matter header and one section per page, plus a JSON record and a chunk file. A catalog links all the converted documents of a folder to each other.

For every page the converter first decides what the page holds: text, tables, images, diagrams, slides, a poster, a scan, or outlined or broken text. It then uses an extraction method that suits it. Tables also go to CSV, figures to image files and flowcharts to Mermaid code, and every table and figure can be traced to its place in the PDF and to the pages that cite it. Each page is checked against the PDF's own text so that lost text is flagged. A page that cannot be converted says why.

Built for [Obsidian](https://obsidian.md), plain Markdown folders and local AI workflows, with a focus on architecture and engineering documents such as reports, papers, standards, specifications and room schedules. Complex vector drawings such as building plans are out of scope (see [Not Converted, and Why](#not-converted-and-why)).

> **Status: version 0.9.0 (early release).** Developed with AI assistance. It passes 368 automated tests and a 62-check benchmark on synthetic PDFs, and was tried on 8 published documents (research papers and two slide decks, 90 pages) and a 46-page tagged author manuscript, all on macOS only. Windows and Linux have not been tested yet. Please report any issues.

---

## Overview

### What Sets It Apart: Data Linkage

Most converters stop at the text. This one also writes what you need to find, cite and connect documents later, without tying you to one reference manager or one AI tool:

- **A record per document.** Each document gets an ID and a JSON record. The record holds:
  - the metadata, with the source of each field;
  - identifiers: DOI, ISBN, ISSN, arXiv and standard numbers such as DIN, EN or ISO;
  - the reference list;
  - every page, with its type and checks;
  - every table, figure, diagram, form, annotation and clause, with its page, position and the pages that cite it.
- **Chunks ready for search and RAG.** `<slug>.chunks.jsonl` cuts the note into sections, tables, figures, form fields and annotations. Each chunk carries its heading path, page, printed page label, a link back into the note and the checks of its page.
- **Links between documents.** After each run, the documents in the output folder are linked by deterministic rules: duplicates, shared identifiers, citations, versions and shared register fields. Similar content can be added through a local embedding model. Each link has a type and a reason. The links are written as CSV node and edge lists for graph tools, and as a "Linked documents" section in each note.
- **Metadata from any source.** Exports of reference managers (CSL-JSON, BibTeX, RIS) and any document register (CSV) are matched to the PDFs. An optional lookup by DOI fetches the published metadata.

**Why it is kept lightweight:**
- **Plain files.** The records, chunks and links are JSON, JSONL and CSV files next to the notes, so you need no database, vector store or server. You can read them, keep them under version control and load them into any tool.
- **No model, no GPU.** The links come from fixed rules, written with the Python standard library, and no model is downloaded. Only the optional `--related` links use a local embedding model.
- **Explainable and repeatable.** Every link says why it exists (`doi 10.1234/example`, `same title and first author`), and the same folder always gives the same links. You can check each link by hand before you rely on it.

This lets you answer questions like these without a search engine:
- Which documents in the folder mention DIN 18599, and which of them cite each other?
- Where does this value come from? Its table's block ID leads to the page, the position on the page and the pages that cite it.
- Which of two report files is the newer version, and why?

See [Data Linkage](#data-linkage) for the details, and [Compared with Other Open-Source Converters](#compared-with-other-open-source-converters) for measured results.

### Supported PDF Types

Every page gets one of 13 page types and is handled to suit it.

| Page type | Recognised by | What you get |
| :--- | :--- | :--- |
| `text` | A text layer with mostly prose | Text in reading order, with headings, footnotes, numbered clauses and form fields (see [Page Features](#page-features)). |
| `table` | Tables cover at least 35 % of the text area | Text, plus each table as a Markdown table and as a CSV file. |
| `mixed-raster` | Text with raster images: photos, scanned figures, charts stored as images | Text, plus each image as a file in its place, with its caption and the text inside the image (OCR). |
| `mixed-diagram` | Text with simple vector diagrams: flowcharts, charts, schemes | Text, plus each diagram as a PNG image with its own labels. A flowchart is also written as Mermaid code. |
| `slide` | A slide deck, decided for the whole document: at least 70 % of the text-layer pages are slides, notes pages or handouts. Slides are pages of slide shape (width ÷ height 1.25–1.85) with a median font of at least 16 pt or at most 120 words | One `### Slide N: <title>` section per slide, bullets as lists, speaker notes under `#### Notes`. Repeated footers and slide numbers are removed. Handouts are split into their slides. |
| `poster` | A sheet larger than A3 with at least 150 words of prose, making up at least 40 % of its text | Text read column by column (title banner first, footers last), figures as files, and a preview of the whole sheet. |
| `scan` | A page image without a usable text layer | OCR text (Tesseract) with a confidence score, and the page image. The page is first checked for resolution, turned upright, straightened, and read with the language of its script. |
| `searchable-scan` | A page image covering at least 80 % of the page, with a text layer of which at least 80 % is invisible or lies under the image: a scan with an older OCR layer | The old layer is **not used**. The page is read by OCR again, as a scan, and a notice says so. |
| `outlined-text` | Letters drawn as vector shapes (at least 300 paths, 90 % of them glyph-sized), with no text layer | OCR text, respelled with a glyph dictionary built from the page's own letter shapes. |
| `garbled` | A text layer with a broken font map: replacement characters, control bytes, unassigned code points | The text layer decoded with a glyph dictionary when the result can be checked, otherwise OCR text. |
| `vector-drawing` | Many vector paths and little prose: building plans, CAD/BIM sheets | **Not converted (out of scope):** a preview image and a notice. |
| `handwriting` | Pen strokes without a text layer | **Not converted (excluded):** a preview image and a notice. |
| `xfa-form` | A dynamic XFA form: the page holds only a viewer's "Please wait…" placeholder | **Not converted:** a notice, and the XFA form data listed. |

`--engine alt` uses PyMuPDF's table finder instead of pdfplumber's (each cell takes the words whose centre lies inside it), and EasyOCR instead of Tesseract. Text comes from PyMuPDF in both engines.

Some PDFs store landscape pages as rotated portrait pages; print-to-PDF tools often do this. Such pages are turned upright in memory before they are read. The file is not changed.

### Not Converted, and Why

Nothing is dropped without notice. A page that is not converted keeps a notice that names the reason, plus a preview where that helps. Its number goes into `not_converted_pages`, and the reason into the conversion summary and the JSON record.

| What | How it is recognised | What the note holds | Why |
| :--- | :--- | :--- | :--- |
| **Complex vector drawings** (`vector-drawing`) | At least 2,000 vector paths (200 on a large sheet), mostly stroked, with little prose | A preview image and a notice | Out of scope. Labels, dimensions, title blocks and line work need a tool made for drawings; a separate tool for architectural drawings is planned. Simple diagrams on text pages are converted (`mixed-diagram`). |
| **Handwriting and calligraphy** (`handwriting`) | Fewer than 50 characters of text; at least 20 vector paths, 60 % of them stroked; at least 60 curve segments, making up 60 % of all segments | A preview image and a notice | Excluded. Tesseract cannot read handwriting reliably, and wrong text is worse than none. |
| **Handwriting on a scan** | Cannot be told apart from print reliably. A page that OCR reads very badly (confidence below 40) gets a warning | OCR text, the page image and the warning | The warning says the page may hold handwriting, which is not supported, or may be a very poor scan. |
| **Dynamic XFA forms** (`xfa-form`) | The page holds only the "Please wait…" placeholder | A notice. The form data stored in the file is listed as "Form data (XFA)" | Adobe Acrobat or Reader builds these pages when the file is opened. The page itself holds nothing else to convert. |
| **Scans below 150 dpi** | The effective resolution of the page image: its pixels divided by the size it is shown at, in inches | A notice with the resolution, and the page image | OCR at this resolution gives wrong text. Scan again at 300 dpi or more. Scans of 150 to 299 dpi are read, with a warning (`low_resolution_pages`). |
| **The old text layer of a searchable scan** | Invisible text, or text drawn under the page image | The page read by OCR again, with a notice | An old OCR layer may be wrong and cannot be checked against anything, so it is never copied. |
| **Hidden text** | Text a reader cannot see (see [Page Features](#page-features)) | A separate `CAUTION` callout at the end of the page, with the reason for each item | It is not part of the visible document. It can be content that was meant to be removed, or instructions aimed at AI tools. It is kept out of the text, the chunks, the LLM input and the self-check. |
| **Signatures** | Signature fields | Listed as "signature field (not converted)", with the counts in the summary | A signature is not text. This tool neither converts nor verifies signatures. |
| **Older saved versions** | The PDF holds several saved versions (incremental updates) | A line in the summary, and `pdf_versions` | Only the last version is converted: the one a PDF viewer shows. |
| **3D models and GeoPDF data** | Not detected | The page as it is shown in 2D | Not a target of this tool. |
| **Text on switched-off layers** | Optional-content layers that are turned off | Nothing | It is not visible. MuPDF leaves it out. |

### Page Features

Besides its type, a page can have features that are found on any page type and kept in the note:

- **Headings** come from the best source the document has, used for the whole document:
  1. the tag tree of a tagged PDF (H1–H6);
  2. otherwise the bookmarks, if most of them match a line on their page;
  3. otherwise font size: a line at least 1.2 × the body size, at most 12 words and bold (or at least 1.5 × the body size).

  Level 1 becomes `###`, down to `######`, because the note uses `#` for its title and `##` per page. `heading_source` in the JSON record names the source.
- **Running headers and footers** are removed from the text and recorded once in the JSON record. These are lines in the top or bottom 8 % of the page that repeat on at least 3 pages and 40 % of the text pages; digits are ignored, so "Page 3 of 10" and "Page 4 of 10" match. With `--keep-running-text` they stay in the text where they are printed (headers first, footers last), and `running_text_kept` in the JSON record says so.
- **Printed page labels** (roman numerals, "A-3") appear in the page line, e.g. ``*(Page type: `text` · printed page iv)*``. The heading stays `## Page N`, so links keep working.
- **Footnotes:** a superscript marker in the text, together with a small-print note at the foot of the page with the same marker, becomes `[^fn-p3-1]`. This happens only when both are found.
- **Numbered clauses** in standards, contracts, laws and specifications become headings by depth, with the number exactly as printed. Patterns: `5`, `5.2`, `5.2.1`, `§ 12`, `Art. 3`, `Annex A`, `A.1`.
  - `5` becomes `###`, `5.2` becomes `####`.
  - The clause tree goes into the JSON record.
  - A set is used only when at least three clauses follow on plausibly (5.2 → 5.3, 5.2 → 5.2.1, 5.2.1 → 6), and when it is more than a plain one-level list.
  - Tables of contents are skipped.
- **Reading direction:**
  - Right-to-left lines (Arabic, Hebrew) are put into reading order.
  - Vertical Chinese, Japanese or Korean text is put into horizontal lines, from the right-hand column to the left.
  - The page line says so. This is a simplified bidi pass, not the full Unicode algorithm.
- **Form fields** (AcroForm) are listed after the page text under `### Form fields`, with label, value and type.
  - Checkboxes show yes/no, a radio group shows the chosen option, and empty fields show "(empty)".
  - The values printed inside the fields are taken out of the running text, so each value appears once.
  - XFA form data is listed as "Form data (XFA)".
- **Hidden text** is listed apart in a `> [!CAUTION] Hidden text (not visible in the PDF)` callout, as inert code, each item with its reason:
  - outside the page;
  - invisible render mode;
  - fully transparent;
  - smaller than 1.5 pt;
  - under a redaction mark that was never applied;
  - drawn in the colour of its background;
  - covered by a shape drawn on top.

  The last two are found on a 72 dpi rendering of the page.
- **Empty replacement text (ActualText):** a tagged PDF can give a passage replacement text (`/ActualText`), which a reader takes instead of the drawn letters, for example to spell out a ligature. Some PDF writers set it to an empty string, so a reader that follows the tags gets a blank page.
  - When reading the page without the tags gives at least 40 more characters, and at least 1.5 times as many, the page is read without them.
  - The page line says "empty replacement text (ActualText) ignored", and the page goes into `actualtext_ignored_pages`.
  - Real replacement text is kept.
- **Annotations** (PDF layers): highlights, underlines, strike-outs, squiggly lines, notes, text boxes, ink, shapes (square, circle, line, polygon), stamps, insertion marks, redaction marks and file attachments.
  - For each one the note gives its author, date, colour, comment and reply thread.
  - Marked passages are shown in the text (`==highlight==`, `~~strike-out~~`, `<u>underline</u>`) with a footnote.
  - The other annotations are listed at the end of the page, ink and shapes with a cropped image. All of them also go into a separate annotations note.
  - Attached files are listed, and saved only with `--save-attachments`.

The conversion summary at the top of the note also states facts about the whole document: saved versions, signatures, the layout (slides or poster), its own identifiers, and pages with searchable scans, low resolution, form fields, hidden text or empty replacement text.

### Further Features

- **Deterministic by default:** without `--llm`, `--related` and `--lookup` the converter makes no network calls, and the same PDF gives the same Markdown.
- **Tables:**
  - Each table also goes to a CSV file (UTF-8 with BOM, so Excel opens it cleanly).
  - A caption such as `Table 2: Room areas` becomes the table heading.
  - Merged cells are filled.
  - Cell shading drawn inside the grid, and double borders, can add thin extra columns or rows. A column or row narrower than 8 pt with no word in it is dropped, unless a cell's text would be lost with it.
  - Text turned by 90° in a cell, such as a column header written bottom to top, is read in its reading order.
  - Text inside the table area that is in no cell is kept below the table.
  - Each table is checked against the PDF text in its area. A table gets a warning when values are missing from its cells, or when neighbouring columns repeat in every row: then extra lines may have split its cells, or a chart was read as a table.
  - **Tables without ruling lines** are found where at least 3 lines line up in at least 3 columns with short cells, or 2 × 2 right next to a "Table N" caption. Prose set in columns is never taken as a table, and a table of contents is not a table.
  - **Tables over two pages:** a table that runs over a page break is joined into one table, without the repeated header row. A wide table printed side by side on two pages (the same rows at the same height) is joined into one table.
- **Flowcharts to Mermaid:** a vector diagram whose boxes hold text and whose lines join the boxes is also written as a Mermaid `flowchart` under its image.
  - Nodes are rectangles, rounded boxes, diamonds (decisions) and ellipses.
  - Arrowheads give the direction, and text next to a line becomes its label.
  - The code is written only when every text line of the diagram is used and at most 20 % of the line ends are loose. Otherwise the diagram keeps its image and its labels. Charts get no Mermaid code.
- **Raster images** are saved as stored (a JPEG stays a JPEG), with transparency kept and CMYK converted to RGB. The figure caption is used as alt text. Text inside an image is read with OCR (`--image-text`). An image that appears several times is stored once.
- **OCR preparation:** each scanned page is prepared before it is read.
  - Its resolution is checked (see [Not Converted, and Why](#not-converted-and-why)).
  - It is turned upright by Tesseract's orientation detection, and straightened by up to 5°.
  - Very large pages are read in tiles of at most 4,000 px.
  - With the default `--ocr-lang auto`, it is read with the language pack of its script (Korean, Japanese, Chinese, Arabic, Hebrew, Cyrillic, Greek and others; for vertical CJK the `*_vert` pack is tried too), or of its language, found from common words (German, French, Spanish, Italian, Dutch, Portuguese, Polish, Czech, Swedish, Danish, Finnish), when that pack is installed.
- **Glyph dictionary:** outlined and garbled pages are drawn from the PDF's own glyphs, so every copy of a letter looks the same, and the OCR readings of all copies can be pooled.
  - Outlined words are respelled by the reading most copies of a glyph got: "Gebaude" becomes "Gebäude" when that "ä" was read correctly elsewhere.
  - A garbled text layer is decoded and keeps its lines and blocks. This is done only when the dictionary knows at least 90 % of its glyphs and the result agrees with the OCR text.
- **Self-check:** every page with a text layer is compared with that text layer, and with the letters and digits the page actually draws, counted glyph by glyph. So text that is lost while the text layer is read is caught too, not only text lost later. A page where numbers or words are missing gets a `Possible missing text` warning, and OCR pages with a low confidence are listed. All warnings also go into the front matter and the [audit](#5-inspect-and-audit).
- **Optional local LLM:** `--llm lmstudio`, `--llm ollama` or `--llm openai` corrects pages with a model on your own computer. `openai` means any OpenAI-compatible server, such as llama.cpp, vLLM, LocalAI, Jan or GPT4All.
  - By default the model only gets the pages that need it: OCR pages and pages with a self-check warning.
  - Tables and figures are never sent to the model.
  - Before the model's text is used, it is checked against the plain extraction (see [LLM Output Check](#llm-output-check)), and corrected pages are marked.
  - Only loopback addresses are accepted (`127.0.0.1`, `localhost`, `::1`).
- **MCP server:** `python -m pdf_markdown mcp` lets MCP clients such as LM Studio or Claude Desktop use the converter as tools. These include a tool that returns a document's record and links, and one that checks a correction made by the client's own model (see [MCP Server](#6-mcp-server-optional)).
- **Incremental runs:** a cache in the output folder skips PDFs that have not changed since the last run.
- **Output audit:** `audit` checks an output folder:
  - failed pages, missing files, duplicate assets and outdated folders;
  - broken JSON records, chunk files or links;
  - it lists every page with a warning, and can clean up.

### Compared with Cloud AI Services

Cloud AI services (chat assistants that read an uploaded PDF) and this converter solve different problems. A cloud model reads the page and writes the text anew. This converter copies the text that is in the PDF, checks that nothing was lost, and writes the data needed to link documents.

| | This converter | Cloud AI service |
| :--- | :--- | :--- |
| **Where the data goes** | Stays on your computer. With `--llm` or `--related`, page text and images go only to a server on the same computer. `--lookup` sends only DOIs, to Crossref or OpenAlex. | Uploaded to the provider's servers. Office documents, client data or unpublished work may not be allowed there. |
| **Faithfulness** | Copies the PDF's text layer. Each page is checked against it, and missing text is flagged. | Writes the text anew. A model can change numbers or units, shorten or skip passages, or add text, and the output does not show where. |
| **Repeatability** | The same PDF gives the same Markdown every time. | Results can differ between runs and between model versions. |
| **Structure** | Tables also as CSV; annotations with author, date, colour and replies; images as files in their original quality; one section per page, with front matter. Every table and figure can be traced to its page, position and citing pages. | Usually text only. Annotations, the original image files and page references are often lost. |
| **Data linkage** | An ID, a JSON record and search-ready chunks per document. Links between documents (citations, versions, duplicates, shared identifiers, optionally similar content) as CSV files and in the notes. | Answers questions about the uploaded files. The links stay inside the conversation. |
| **Hidden content** | Hidden text is shown apart with a warning. It is never mixed into the text or sent to a model. | A model may read hidden text as part of the document, including instructions planted for AI tools. |
| **Size and volume** | Every page of every PDF in a folder, in batches, with an incremental cache. No cost per page. | Limits on file size, pages and answer length per request; long documents may be cut or summarized. Costs or quotas per use. |
| **Offline and stable** | Works without internet. The behaviour changes only with a new version of this tool. | Needs an account and internet. Models and terms of use can change. |
| **Hard scans and handwriting** | Tesseract OCR with a resolution check, orientation, deskew and language detection: good on clean scans, weak on poor ones. Scans below 150 dpi and handwriting are not converted. | Vision models usually read poor scans and handwriting much better. |
| **Complex layouts** | Tables without ruling lines are found when their words line up in columns; nested tables are not rebuilt. Plain flowcharts become Mermaid code. Formulas come out as plain text. | Often handles borderless or nested tables and complex diagrams, and can write formulas as LaTeX. |
| **Understanding** | Extracts only. Charts and drawings become images with their labels. | Can explain charts, describe drawings, summarize, translate and answer questions. |
| **Setup** | Python, the packages and Tesseract. | None: upload and ask. |

**Use both:** let this converter make the faithful copy and the links, and use an AI model on top of them for interpretation, where the document may be shared. The MCP tool `check_correction` lets any model correct a page and then checks that no numbers or words were changed. If the MCP client uses a cloud model, the page text goes to that provider.

### Compared with Other Open-Source Converters

Measured on 2026-12-05 on the development Mac (Apple silicon, macOS, Python 3.11), with every tool at its default settings and Tesseract 5.5.5 installed: [PyMuPDF4LLM](https://pypi.org/project/pymupdf4llm/) 2.2, [MarkItDown](https://pypi.org/project/markitdown/) 0.1.10, [Docling](https://pypi.org/project/docling/) 2.156.0 and this converter (with PyMuPDF 2.2). Only the Markdown text was compared. The records, chunks, CSV files and links of this converter are not counted, because the other tools do not write them.

**Real documents.** These are the 8 published documents (research papers and two slide decks, 90 pages) and the 46-page tagged author manuscript. They cannot be shared, for copyright reasons.

| | This converter | PyMuPDF4LLM | MarkItDown | Docling |
| :--- | ---: | ---: | ---: | ---: |
| Words kept, body text | **100.0 %** | 99.5 % | 91.2 % | 96.9 % |
| Numbers kept, body text | **99.9 %** | 99.5 % | 96.9 % | 88.7 % |
| Weakest single document (words) | **99.7 %** | 96.5 % | 53.9 % | 37.9 % |
| Words kept, all text (default) | 98.6 % | **99.6 %** | 91.3 % | 95.4 % |
| Words kept, all text, with `--keep-running-text` | **99.96 %** | – | – | – |
| Manuscript: words / numbers kept, body text | 100.0 / 99.8 % | 99.9 / 99.9 % | 100.0 / 100.0 % | 99.8 / 99.6 % |
| Seconds per page (8 documents) | 0.67 | 0.43 | **0.37** | 1.87 |
| Install size | 330 MB + Tesseract 33 MB | 280 MB | **230 MB** | 1.4 GB + 1.1 GB of models |

- **What is counted:** the reference is the set of words and numbers that two independent readers both find on the page: pdfplumber, and PyMuPDF with empty replacement text ignored. One of the 8 documents is a scan without a text layer, so it is left out of the word counts.
- **Body text** leaves out the running headers, footers and page numbers that repeat on most pages. **All text** counts them too.
- **Why all text is 98.6 % by default and 99.96 % with `--keep-running-text`:** the difference is almost only these repeated lines: the journal name, the authors' short names, the DOI, slide footers and page numbers. By default this converter removes them on purpose, because they would repeat on every page of the note and in every chunk, and records them once in the JSON record instead. Docling also leaves most of them out. PyMuPDF4LLM keeps them, so it is ahead in *all text* and behind in *body text*.
  - By default, 342 of the 24,435 reference words are missing, and 333 of them are in the repeated lines.
  - With `--keep-running-text` the lines stay in the text, so only the other 9 words are missing. Most of these 9 are in the note in another form (with a hyphen, or with a footnote link). Numbers rise from 95.2 % to 99.95 %, because page numbers and DOIs are in those lines.
  - Body text and the special cases below give the same results in both modes.
- **Where the others are ahead:** PyMuPDF4LLM and MarkItDown are faster. This converter's time also includes writing the images, CSV files, records, chunks and the folder catalog. With PyMuPDF 2.2, PyMuPDF itself installs PyMuPDF4LLM and its layout module, so this converter is not smaller than PyMuPDF4LLM. On the manuscript, page 20 is a full-page image below 150 dpi, so this converter does not convert it.
- **All four tools** kept the text behind the manuscript's empty `/ActualText` tags.

**Special cases.** The synthetic PDFs of the [benchmark](#benchmark) have known content. They were written to test this converter's features, so it is expected to pass them. The table shows which cases the other tools also cover; it is not an overall ranking. The cases that all four tools got fully right are not listed: plain text, three kinds of tables (simple, over a page break, without ruling lines), text behind empty `/ActualText` tags, and a poster's column order.

| Case | This converter | PyMuPDF4LLM | MarkItDown | Docling |
| :--- | :---: | :---: | :---: | :---: |
| Matrix with shaded cells and turned headers: rows as printed | 4/4 | 4/4 | 0/4 | 3/4 |
| Annotation comment and reply text | 2/2 | 0/2 | 0/2 | 0/2 |
| Form field value / dynamic XFA form data | 1/1 · 3/3 | 0/1 · 0/3 | 0/1 · 0/3 | 1/1 · 0/3 |
| Scan, words read | 6/6 | 6/6 | 0/6 | 6/6 |
| Sideways and skewed scan, words read | 33/33 | 0/33 | 0/33 | 0/33 |
| German scan, words with umlauts | 10/10 | 0/10 | 0/10 | 10/10 |
| Outlined text (letters drawn as shapes) | 79/79 | 79/79 | 0/79 | 79/79 |
| Broken font map, words decoded | 52/52 | 0/52 | 0/52 | 0/52 |
| Text inside a raster image | 3/3 | 3/3 | 2/3 | 3/3 |
| Flowchart labels (vector diagram) | 4/4 | 4/4 | 4/4 | 0/4 |
| Vertical (CJK) / right-to-left text in reading order | yes · yes | no · no | no · no | no · no |
| Hidden text mixed into the main text (fewer is better) | **0/5** | 2/5 | 5/5 | 5/5 |
| Faulty old OCR layer of a searchable scan copied | **no** | yes | yes | yes |

**Not measured:**
- Formulas, reading order on complex multi-column pages, nested tables and picture classification, where Docling's layout models are designed to be strong.
- Other settings of the other tools, such as their OCR options.
- Windows and Linux.

---

## Data Linkage

### 1. Per Document: IDs, Anchors and Exports

- **`doc_id`** is the first 12 hex characters of the PDF's SHA-256. A changed PDF gets a new ID; the version rules of the [folder layer](#5-folder-layer-_library-and-link) link the two files.
- **Item IDs** are also Obsidian block IDs, so `[[note#^p3-t1]]` links to the item:

  | ID | Item |
  | :--- | :--- |
  | `p3-t1` | the first table on page 3 |
  | `p3-f2` | the second figure or diagram on page 3 |
  | `p3-form` | the form fields of page 3 (`p1-xfa` for the XFA form data) |
  | `p3-a1` | the first annotation on page 3 |
  | `p3-hidden` | the hidden-text callout of page 3 |
  | `fn-p3-1` | the first footnote on page 3 |
  | `c-5-2-1` | clause 5.2.1 (the anchor is its heading) |

- **Citation links:**
  - Words such as "Table 3", "Tab. 3", "Fig. 2", "Figure 2a", "Abb. 4" or "Tabelle 1" (English and German caption words, and some French and Spanish ones) are linked to the item whose caption has that number: `[[#^p4-t1|Table 3]]`.
  - Each item lists the pages that cite it: `*Cited on page 2, 5.*`
  - Text inside tables, headings, callouts, code and existing links is left alone.
- **Files of each document:**
  - `<slug>.json` is the document record (see [Data Schema](#the-document-record-slugjson)).
  - `<slug>.chunks.jsonl` holds the chunks: text sections cut at headings and clauses (and long sections at paragraphs, at about 1,500 characters), tables, figures (caption, inner text and Mermaid code), form fields and annotations. Hidden text is never chunked.

All of this is added after the optional LLM step, so a model never sees or changes the IDs.

### 2. Metadata, Identifiers and References

Title, authors, date, keywords and identifiers are collected from several sources and merged field by field. The first source that has a value wins:

1. a sidecar file (`--metadata`, see below);
2. the online lookup (`--lookup`, off by default);
3. the XMP metadata embedded in the PDF (`dc:title`, `dc:creator`, `dc:subject`, `prism:doi`);
4. the PDF Info dictionary;
5. the first page: its largest line in the top half, as the title;
6. the identifiers found in the text (DOI, ISBN);
7. the file name.

Titles such as "Microsoft Word - report.docx", "untitled" or "Slide 1" are skipped. `metadata_sources` in the front matter records where each field came from, e.g. `title: pdf info`. XMP with a DOCTYPE or ENTITY declaration is refused.

**Identifiers**, all found offline:
- DOI;
- ISBN-10 and ISBN-13, and ISSN, each checked with its checksum;
- arXiv IDs;
- standard numbers: DIN, EN, ISO, IEC, VDI, VDE, ASTM, BS, ANSI, NFPA, ASHRAE, ÖNORM and SIA, with part and year;
- URLs.

The document's own identifiers (its DOI on the first pages, the ISBN on a book's imprint page, a standard's number on its cover) are told apart from the ones it only mentions (cited DOIs, referenced standards).

**References:** a section headed References, Bibliography, Literatur, Literaturverzeichnis, Quellen, Works Cited (and similar) is split into entries. Numbered lists (`[1]`, `1.`) are split by number, other lists by blank lines or by lines that start with an author name. Each entry keeps its full text, plus the DOI, the year and a best guess of the title when they can be found. This is best effort.

### 3. Sidecar Metadata (`--metadata FILE`)

Metadata kept outside the PDF is matched to each converted file. The option can be repeated.

| Format | Typical source |
| :--- | :--- |
| CSL-JSON (`.json`) | Zotero, Mendeley, Citavi, JabRef and most reference managers |
| BibTeX (`.bib`) | Zotero (with Better BibTeX), JabRef, Citavi, EndNote |
| RIS (`.ris`) | EndNote, Citavi, Zotero, library databases |
| CSV (`.csv`) | Any register with one row per document, e.g. an office document list |

- **Matching, first hit wins:** by SHA-256 (a CSV column `sha256`); else by file name (the `file` field of BibTeX, the `L1`/`L2`/`L4`/`LK`/`UR` lines of RIS, a CSV column `file`); else by DOI.
- **Fields:**
  - title, authors (as "Family, Given"), date and year, container (journal or book), publisher, DOI, ISBN, URL, keywords, type and citekey go into the front matter;
  - the abstract goes into the JSON record only.
- **Extra CSV columns** become front-matter fields of their own, e.g. `project` or `client`. A column whose name is already used by the converter gets the prefix `meta_`.
- **Changes:** a changed sidecar record converts that PDF again.

```csv
file,title,project,client
site_report_03.pdf,Site report 3: facade works,P-207,Example Ltd
fire_concept.pdf,Fire safety concept,P-207,Example Ltd
```

Nothing is sent anywhere. This replaces tool-specific links (such as a link to one reference manager's notes) with formats that every reference manager and spreadsheet can export.

### 4. Online Lookup (`--lookup crossref|openalex`, off by default)

This is the only feature of the converter that goes online, and only when you ask for it. For a document whose DOI was found, it asks Crossref (`api.crossref.org`) or OpenAlex (`api.openalex.org`) for the published metadata: title, authors, date, journal, publisher, type and subjects.

- **What is sent:** only the DOI (`/works/<doi>`), never any text of the PDF. An optional contact e-mail for the service's "polite pool" is read from `PDF_MARKDOWN_LOOKUP_EMAIL`; nothing else is added.
- **Caching:** answers, including "not found", are cached in `<output>/.pdf_markdown_lookup.json`, so each DOI is asked once.
- **Failures:** the timeout is 10 seconds. Network errors are logged, and the conversion goes on without the lookup.
- **Scope:** the MCP server never looks anything up.

### 5. Folder Layer (`_library/` and `link`)

After every `convert`, the records of all documents in the output folder are read and linked, including documents from earlier runs (but not those in `_Archive_Old/`). `python -m pdf_markdown link OUTPUT` rebuilds the folder layer on its own, for example after you change `--link-fields`.

Every link has a type and a reason, and every rule is deterministic:

| Type | Rule | Example reason |
| :--- | :--- | :--- |
| `duplicate` | The same PDF file (SHA-256), or the same text | `same PDF file` |
| `same_identifier` | The same DOI, ISBN, arXiv ID or standard number in two different files | `doi 10.1234/example` |
| `cites` | A document cites another document in the folder. The match is one of: a reference DOI, a mentioned DOI or a mentioned standard number that is the other document's own; a reference title that matches the other document's title (at least 5 words, similarity 0.92 or more). A cited DOI that is not in the folder becomes a `reference` node | `reference DOI 10.1234/example`, `mentions DIN 4108-2` |
| `version_of` | Newer → older. Two different files with the same title (at least 4 words) and either the same first author or the same sidecar ID; ordered by date | `same title and first author; 2026-03-01 after 2025-11-14` |
| `has_<field>` | A document → the value of a sidecar field named with `--link-fields`, as a value node such as `project:p-207`. Documents with the same value meet at that node | `project = P-207` |
| `related` | Optional (`--related`): similar content by local embeddings | `cosine 0.87 (nomic-embed-text)` |

Files in `<output>/_library/`:

| File | Content |
| :--- | :--- |
| `catalog.jsonl` | One line per document: slug, doc_id, title, authors, year, DOI, identifiers, source, SHA-256, pages, page types, paths of the note, record and chunks, number of items and references |
| `nodes.csv` | `id, kind, label, doc_id, year, note`: documents, cited DOIs that were not converted (kind `reference`), and field values |
| `edges.csv` | `source, target, type, reason` |
| `.vectors.json` | Only with `--related`: cached document vectors |

**In the notes:** with `--library notes` (the default), each note gets a "Linked documents" section at its end, between `<!-- pdf_markdown:links -->` markers. The section lists wikilinks grouped by link type (Cites, Cited by, Older version, Newer version, Duplicate, Same identifier, Related), and is rewritten only when it changes. `--library files` writes `_library/` only and leaves the notes untouched; `--library off` skips the folder layer.

### 6. Related Documents (`--related`, optional)

`--related` also links documents with similar content, through a local embedding server:

- **Method:**
  - The first 20 text chunks of each document are embedded, and the document vector is their mean.
  - Two documents with a cosine similarity of at least `--related-min` (default 0.80) get a `related` link.
  - Each document keeps at most its 5 closest links.
- **Servers** (`--embed`, loopback addresses only):

  | `--embed` | Server | Endpoint |
  | :--- | :--- | :--- |
  | `lmstudio` (default) | LM Studio, `http://127.0.0.1:1234/v1` | `/v1/embeddings` |
  | `ollama` | Ollama, `http://127.0.0.1:11434` | `/api/embed` |
  | `openai` | Any OpenAI-compatible local server; `--embed-url` is required | `/embeddings` |

- **Model:** without `--embed-model`, the first model whose name contains "embed" is used.
- **Choosing the bar:** the right value of `--related-min` depends on the model. In a test on 2026-12-04 with the 8 real documents (all from one field), one model (EmbeddingGemma) scored the median pair of documents 0.85, so 24 of 28 pairs passed 0.80. Another model (nomic-embed-text v1.5) scored the median pair 0.75, so 10 of 28 passed. Look at the reasons in `edges.csv`, and raise the bar when nearly every document is linked.
- **Cache:** vectors are cached in `_library/.vectors.json` by model and by a hash of the document's chunks, so unchanged documents are not embedded again.
- **Failures:** if the server cannot be reached, the related links are skipped with a line in the log (`Related links skipped: …`). The rest of the folder layer is written as usual.

### 7. Using the Output

- **Obsidian:**
  - Block IDs, citation links and the "Linked documents" sections work as normal links. The graph view shows the links between documents.
  - The front-matter fields can be queried with Dataview or Bases.
- **Search indexes and RAG:**
  - Index `*.chunks.jsonl`: one JSON object per line, with `text`, `section`, `page`, `page_label` and `anchor`, which points back to the place in the note.
  - The `flags` let you down-rank or skip chunks from OCR pages, LLM-corrected pages or pages with a warning.
- **Graph tools:** `nodes.csv` and `edges.csv` are plain node and edge lists. Graph tools that import CSV can read them, as can a few lines of Python with a graph library.

```python
import json
from pathlib import Path

for path in Path("converted").glob("*/*.chunks.jsonl"):
    for line in path.open(encoding="utf-8"):
        chunk = json.loads(line)
        print(chunk["anchor"], chunk["page"], " > ".join(chunk["section"]), len(chunk["text"]))
```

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

### Output Folder Layout

```text
<output>/
├── <doc_slug>/
│   ├── <doc_slug>.md                # The converted note
│   ├── <doc_slug>.json              # The document record
│   ├── <doc_slug>.chunks.jsonl      # The note cut into chunks
│   ├── <doc_slug>_annotations.md    # Only if the PDF has annotations
│   ├── tables/                      # One CSV per table, e.g. <doc_slug>_p03_t1.csv
│   ├── assets/                      # Images, e.g. <doc_slug>_p3_img1.jpeg, <doc_slug>_p2_diagram1.png,
│   │                                #   <doc_slug>_p4_page.png, <doc_slug>_p5_preview.png, <doc_slug>_p1_annot2.png
│   └── attachments/                 # Only with --save-attachments: files attached to annotations
├── _library/                        # Folder layer: catalog.jsonl, nodes.csv, edges.csv (.vectors.json with --related)
├── .pdf_markdown_cache.json         # Incremental cache: SHA-256 and mode per document
├── .pdf_markdown_lookup.json        # Only with --lookup: cached answers per DOI
├── _pdf_markdown.log                # Run log
└── _Archive_Old/                    # Only after `audit --fix`: superseded document folders
```

`<doc_slug>` is the PDF file name with spaces and unsafe characters replaced by `_` (characters such as `/ \ : # ^ [ ] ( )`), at most 140 characters long.
- A PDF found in a sub-folder gets the sub-folder path as a prefix: `site/2026/plan.pdf` becomes `site_2026_plan`.
- If two PDFs in one run end up with the same slug, the second one gets the first six characters of its SHA-256 as a suffix.

---

## Data Schema & Output Format

Every note is UTF-8 Markdown with LF line endings and a YAML front-matter block. Strings are written in double quotes with escapes, so colons, quotes or `#` in file names cannot break the YAML. Empty fields are left out.

### Front Matter of `<doc_slug>.md`

| Field | Type | Description |
| :--- | :--- | :--- |
| `title` | `string` | From the [metadata](#2-metadata-identifiers-and-references); the file name (with `_` shown as spaces) if no source has a title. |
| `type` | `string` | Always `pdf_markdown`. |
| `doc_id` | `string` | The first 12 hex characters of `source_sha256`. |
| `doc_type` | `string` | The page type if all pages have the same type, otherwise `multiple`. |
| `page_types` | `string[]` | The type of each page, in page order. |
| `source_pdf` | `string` | PDF file name. |
| `source_rel_path` | `string` | Path relative to the input folder given on the command line. Never an absolute path. |
| `source_sha256` | `string` | SHA-256 of the PDF file. |
| `pages` | `integer` | Number of pages. |
| `page_breakdown` | `string` | Pages per type, e.g. `table: 1, mixed-diagram: 1, vector-drawing: 1`. |
| `engine` | `string` | `default` or `alt`. |
| `llm` | `string` | The LLM back end actually used: `off`, `lmstudio`, `ollama` or `openai`. It is `off` if the server could not be reached. |
| `llm_pages` | `string` | `auto` or `all` (see `--llm-pages`). Only with `--llm`. |
| `tables` | `integer` | Number of tables (a joined table counts once). |
| `table_warnings` | `integer[]` | Pages with a table that may be incomplete, or whose neighbouring columns repeat in every row. |
| `coverage_warnings` | `integer[]` | Pages where text of the PDF text layer is missing from the note, or that draw far more letters and digits than the note holds. |
| `ocr_low_confidence` | `integer[]` | OCR pages with a mean Tesseract confidence below 70 (of 100). |
| `not_converted_pages` | `integer[]` | Pages that were not converted; the reasons are in the summary and on each page (see [Not Converted, and Why](#not-converted-and-why)). |
| `low_resolution_pages` | `integer[]` | Scanned pages of 150 to 299 dpi, read with a warning. |
| `actualtext_ignored_pages` | `integer[]` | Pages read without their tags' replacement text, because empty `/ActualText` hid the drawn text (see [Page Features](#page-features)). |
| `hidden_text_pages` | `integer[]` | Pages with hidden text, listed apart. |
| `form_fields`, `xfa_fields` | `integer` | Number of AcroForm fields, and of XFA form values. |
| `signature_fields`, `signed_fields` | `integer` | Number of signature fields, and how many of them are signed. Signatures are not converted or checked. |
| `pdf_versions` | `integer` | Saved versions in the PDF, if more than one; only the last one was converted. |
| `layout` | `string` | `slides` or `poster`, when the document is one. |
| `annotations` | `integer` | Number of annotations, replies included. |
| `annotations_unplaced` | `integer` | Text markings whose passage was not found in the page text; they are listed at the end of the page. |
| `llm_corrected_pages` | `integer[]` | Pages whose text was corrected by the LLM and passed the [LLM Output Check](#llm-output-check). |
| `llm_rejected_pages` | `integer[]` | Pages where the LLM text failed the check and the plain extraction was kept. |
| `created` | `string` | PDF creation date (`YYYY-MM-DD`) from the PDF metadata, otherwise the file's modification date. |
| `updated` | `string` | Date of this conversion. |
| `converter` | `string` | Tool name and version, e.g. `pdf_markdown 0.9.0`. |
| `authors`, `date`, `year`, `doi`, `isbn`, `container`, `publisher`, `keywords`, `subject`, `work_type`, `citekey`, `language`, `url` | various | Bibliographic fields, when a source has them. `work_type` is the kind of work (`article-journal`, `report`, …), because `type` names the note type. |
| `identifiers` | `string[]` | The document's own identifiers, e.g. `doi:10.1234/example`, `isbn:9783161484100`. |
| `metadata_sources` | `string[]` | Where each metadata field came from, e.g. `title: sidecar`, `doi: identifiers`. |
| *sidecar fields* | various | Extra CSV columns, e.g. `project`; a name the converter already uses gets the prefix `meta_`. |
| `tags` | `string[]` | `pdf_markdown`, plus `pdf_markdown/<page type>` for each page type found. |
| `aliases` | `string[]` | The file name without its extension, and the slug with spaces, so Obsidian finds the note under both. |
| `related_notes` | `string[]` | `[[<doc_slug>_annotations]]` if an annotations note exists. |

### Note Body

The body starts with `# <title>` and a `> [!NOTE] Conversion summary` callout. The callout lists the page types, tables, document facts (versions, signatures, layout, identifiers), pages that were not converted with the reasons, warnings and annotations.

Then comes one `## Page N` section per page, each opened by ``*(Page type: `table`)*`` and closed by `---`. The page line also notes a printed page label, a reading direction that was changed, empty replacement text that was ignored, and a correction by the LLM: ``*(Page type: `scan` · corrected by the local LLM (checked))*``.

- **Tables** are GitHub-Flavored Markdown tables under `### <caption>` (or `### Table <page>.<n>` without a caption).
  - Each table is followed by its block ID (`^p3-t1`), the pages that cite it, and a link to the CSV file.
  - Pipes inside cells are escaped, and empty columns are dropped.
  - A joined table appears once; the other page says where its rows went.
  - Text in the table area outside the cells follows as `> Text in the table area outside the cells: …`.
  - A table with values that are in the PDF but not in its cells gets `> [!WARNING] Table may be incomplete`, with the missing values. The same callout names neighbouring columns that repeat in every row.
- **Images and diagrams** are embedded with relative links into `assets/`, with the caption as alt text and in italics below, and with their block ID (`^p2-f1`).
  - Text inside them follows in a collapsed `> [!note]- Text in Figure 3` callout: the text layer of a diagram, or `(OCR)` for a raster image.
  - A flowchart gets `*Flowchart read from the vector drawing:*` and a `mermaid` code block in place of that callout.
- **Slides** are `### Slide N: <title>` sections; speaker notes follow under `#### Notes`.
- **Form fields** follow the page text under `### Form fields` (block `^p3-form`), XFA form data under `### Form data (XFA)`.
- **OCR pages** carry the page image in a collapsed `> [!note]- Page image (page N, OCR confidence NN)` callout. They can also carry notices:
  - `> [!NOTE] Searchable scan: older OCR layer not used`;
  - `> [!WARNING] Low resolution (NNN dpi)`;
  - `> [!NOTE] Broken font map decoded`;
  - `> [!WARNING] Very low OCR confidence (NN)`.
- **Pages that are not converted** show a notice and, for drawings and handwriting, a preview image:
  - `> [!NOTE] Complex vector drawing: not converted (out of scope)`;
  - `> [!NOTE] Handwriting: not converted (excluded)`;
  - `> [!NOTE] Dynamic XFA form: not converted`;
  - `> [!WARNING] Resolution too low: not converted (NNN dpi)`.
- **Hidden text** goes into a `> [!CAUTION] Hidden text (not visible in the PDF)` callout at the end of its page (block `^p3-hidden`).
- **Self-check:** a page with missing text starts with `> [!WARNING] Possible missing text`. It names up to 8 missing values or words, or says how many letters and digits the page draws and how few the note holds.
- **Annotations:** text markings are marked in the text with a footnote such as `[^p3-1]` (type, colour, author, date, comment, replies). Other annotations, and markings whose passage was not found, are listed in a collapsed `> [!note]- Annotations on this page` callout.
- **LLM:** a page whose LLM text failed the check starts with `> [!WARNING] LLM output not used`, which names the changed values or words, followed by the plain extraction.
- **Linked documents:** with `--library notes`, a `## Linked documents` section at the end lists the links to other documents of the folder.
- Pages with nothing to extract get a short note in italics, e.g. `*(Empty text layer on page)*`.

The annotations note (`type: "pdf_annotations"`) has the fields `title`, `source_pdf`, `annotation_count`, `updated`, `tags` (`pdf_markdown/annotations`) and `related_notes` (`[[<doc_slug>]]`). Its body lists the annotations by page with all their fields, the marked passage as a quote, and the replies.

### The Document Record (`<slug>.json`)

| Field | Content |
| :--- | :--- |
| `schema` | `pdf_markdown.document/1` |
| `doc_id`, `slug`, `title` | As in the front matter. |
| `source` | `file`, `rel_path`, `sha256`, `pages`, `created`. |
| `converter`, `updated` | Tool version and conversion date. |
| `note`, `annotations_note` | File names of the notes. |
| `text_sha256` | Hash of the normalized text, for the `duplicate` rule. |
| `metadata`, `metadata_sources` | All metadata fields (the abstract included), and the source of each. |
| `identifiers`, `mentions` | Own identifiers and mentioned ones, each `{kind, value}`. |
| `references` | Reference entries: `text`, `doi`, `year`, `title`. |
| `links` | Web links from link annotations: `{page, uri}`. |
| `document` | `versions`, `signature_fields`, `signed_fields`, `form_fields`, `xfa_fields`, `not_converted_pages` (`{page, reason}`), `low_resolution_pages`, `actualtext_ignored_pages`, `hidden_text_pages`. |
| `layout`, `heading_source`, `outline` | `document`, `slides` or `poster`; where the headings came from; the bookmarks. |
| `running_text` | The running headers and footers that were found (removed from the text unless `--keep-running-text` is used). |
| `running_text_kept` | `true` when they were kept in the text (`--keep-running-text`). |
| `clauses` | The clause tree: `id`, `number`, `title`, `page`, `parent`, `anchor`. |
| `pages` | One entry per page: `page`, `label`, `type`, `content` (the type before a page became a `slide`), `rotation`, `dpi`, `ocr_lang`, `ocr_prep` (turned, deskewed, tiles, glyph dictionary, decoded), `status` and `reason`, `llm_corrected`, `llm_rejected`, `coverage_ok`, `ocr_confidence`, `hidden_text`, `form_fields`, `footnotes`, `direction`, `actualtext_ignored`. |
| `items` | One entry per table, figure, diagram, form, annotation and hidden-text item: `id`, `kind`, `page`, `page_label`, `section` (the heading path), `bbox` (in pt, origin top left), `caption`, `number`, `files`, `cited_on`, `anchor` (`slug#^p3-t1`), plus kind-specific fields: for tables `rows`, `columns`, `joined_pages`, `side_pages`, `detected` (`ruled` or `aligned-text`) and `warning`; for flowcharts the nodes and edges; for hidden text the `reason`. |

### The Chunks (`<slug>.chunks.jsonl`)

One JSON object per line:

| Field | Content |
| :--- | :--- |
| `schema` | `pdf_markdown.chunk/1` |
| `id` | `<doc_id>-p<page>-<n>` |
| `doc_id`, `slug` | The document. |
| `page`, `page_label` | Page number and printed page label. |
| `kind` | `text`, `table`, `figure`, `form` or `annotation`. |
| `section` | The heading path, e.g. `["4 Requirements", "4.1 General"]`. |
| `text` | The chunk text (Markdown). |
| `anchor` | Link target in the note: `slug#^p3-t1` or `slug#<heading>`. |
| `items` | IDs of the items in the chunk. |
| `page_type` | The page's type. |
| `flags` | `llm_corrected`, `ocr_confidence`, `coverage_ok`, and `table_warning` for tables. |

### Synthetic Sample Output

[`examples/make_sample_pdf.py`](examples/make_sample_pdf.py) builds a three-page PDF with invented content:
1. a room schedule with a reviewer highlight and a reply (`table`);
2. a text with a simple flowchart (`mixed-diagram`);
3. an A3 floor plan (`vector-drawing`, out of scope).

Its converted note is [`examples/sample_output/sample_project/sample_project.md`](examples/sample_output/sample_project/sample_project.md) (shortened here). The record, the chunks and the folder layer are next to it.

The example was made with PyMuPDF 1.27.2. Other PyMuPDF versions write slightly different PDF bytes, so `source_sha256`, `doc_id` and the `updated` date will differ.

````markdown
---
title: "Example Building"
type: "pdf_markdown"
doc_id: "37ce87d6e140"
doc_type: "multiple"
page_types:
  - "table"
  - "mixed-diagram"
  - "vector-drawing"
...
tables: 1
not_converted_pages:
  - 3
annotations: 2
...
metadata_sources:
  - "title: pdf info"
...
---

## Page 1

*(Page type: `table`)*

### Example Building - Room Schedule

This sample lists the rooms of a small example building. The ==total floor area must be confirmed==[^p1-1] before the design review. All names and values are invented.

### Table 1.1

| Room | Use | Area (m2) |
| --- | --- | --- |
| 0.01 | Entrance | 12.4 |

^p1-t1

*CSV: [sample_project_p01_t1.csv](tables/sample_project_p01_t1.csv)*

## Page 2

*(Page type: `mixed-diagram`)*

![Figure 1: Review steps of a design stage](assets/sample_project_p2_diagram1.png) ^p2-f1

*Figure 1: Review steps of a design stage*

*Flowchart read from the vector drawing:*

```mermaid
flowchart LR
    n1["Draft"]
    n2["Check"]
    n3["Release"]
    n1 --> n2
    n2 --> n3
```

## Page 3

*(Page type: `vector-drawing`)*

> [!NOTE] Complex vector drawing: not converted (out of scope)
````

### Benchmark

[`examples/benchmark.py`](examples/benchmark.py) builds synthetic PDFs with known content (35 PDFs, 47 pages), converts them and scores the result in 62 checks:
- page types;
- text, also behind empty `/ActualText` tags;
- tables: cells, the page-break join, merged cells, captions, the value outside the cells, a table without lines, a table printed side by side, shaded cells with turned headers;
- annotations: all types, replies, inline marks;
- raster images: captions, transparency, text in the image;
- diagrams and flowcharts: the image, the labels, Mermaid nodes, edges and the decision diamond;
- OCR: outlined text, scans at 100, 150, 200 and 300 dpi, a sideways and skewed scan, a German scan, a searchable scan, a broken font map;
- slides (deck, notes pages, handout) and a poster;
- safety: hidden text, form fields, signatures, a dynamic XFA form, handwriting, saved versions;
- structure: numbered clauses, running headers, footnotes, vertical and right-to-left text;
- linkage: block IDs and the folder catalog;
- the out-of-scope drawing;
- false warnings and the audit.

```bash
python examples/benchmark.py                    # exit code 1 if a check fails
python examples/benchmark.py --engine alt --json results.json
```

Checks that need Tesseract, one of its language packs (`osd`, `deu`) or a system font are skipped when it is missing. The benchmark shows that each step works on clean, known input. It is not a measure of accuracy on real-world PDFs.

---

## Requirements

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

## Quickstart & Usage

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

| Option | Default | Description |
| :--- | :--- | :--- |
| `-o`, `--output` | required | Output folder for notes, records, tables, assets, cache and log. |
| `--llm` | `off` | `off`, `lmstudio`, `ollama` or `openai` (any OpenAI-compatible local server). |
| `--llm-url` | see description | Server URL, loopback only. Default: `$PDF_MARKDOWN_LLM_URL`, otherwise `http://127.0.0.1:1234/v1` (LM Studio) or `http://127.0.0.1:11434` (Ollama). `openai` has no default: give the URL here or in `$PDF_MARKDOWN_LLM_URL`. |
| `--llm-model` | auto | Model name. Default: `$PDF_MARKDOWN_LLM_MODEL`, otherwise picked from the server's models. |
| `--llm-pages` | `auto` | `auto`: only OCR pages and pages with a self-check warning go to the LLM. `all`: every page with text. |
| `--image-text` | `auto` | Read text inside raster images with Tesseract: `auto` (when Tesseract is installed), `ocr` or `off`. |
| `--describe-images` | off | With `--llm` and a vision model: add a short, checked description to each figure. |
| `--save-attachments` | off | Save files attached to annotations in `attachments/`. By default they are only listed, because an attachment can be any file. |
| `--keep-running-text` | off | Keep running headers, footers and page numbers in the text. By default they are removed, because they repeat on every page of the note and in every chunk, and recorded once in the JSON record. |
| `--engine` | `default` | `default` or `alt` (see [Overview](#supported-pdf-types)). |
| `--ocr-lang` | `auto` | Tesseract language codes, e.g. `deu+eng`. `auto`: English plus the pack of the script or language found on the page, when it is installed. Languages that are not installed are left out, with a warning. |
| `--metadata FILE` | none | Sidecar metadata (CSL-JSON, BibTeX, RIS or CSV); repeatable. See [Sidecar Metadata](#3-sidecar-metadata---metadata-file). |
| `--lookup` | `off` | `crossref` or `openalex`: fetch metadata by DOI online. The only option that goes online; only the DOI is sent. |
| `--library` | `notes` | Folder layer after the run: `notes` (`_library/` plus a "Linked documents" section in each note), `files` (`_library/` only) or `off`. |
| `--link-fields` | none | Sidecar fields that link documents with the same value, e.g. `project,client`. |
| `--related` | off | Also link documents with similar content, through a local embedding server. |
| `--embed` | `lmstudio` | Embedding server for `--related`: `lmstudio`, `ollama` or `openai`. |
| `--embed-url` | see description | Embedding server URL, loopback only. Default: the server's usual local address; required for `openai`. |
| `--embed-model` | auto | Embedding model. Default: the first model whose name contains "embed". |
| `--related-min` | `0.80` | Lowest cosine similarity for a `related` link (above 0, at most 1). |
| `--force` | off | Convert again even if the PDF and the mode are unchanged. |
| `--dry-run` | off | List the PDFs that would be converted; write nothing. |

**LLM servers.** Usual local addresses for `--llm openai --llm-url …`:

| Server | Address |
| :--- | :--- |
| llama.cpp server | `http://127.0.0.1:8080/v1` |
| vLLM | `http://127.0.0.1:8000/v1` |
| LocalAI | `http://127.0.0.1:8080/v1` |
| Jan | `http://127.0.0.1:1337/v1` |
| GPT4All | `http://127.0.0.1:4891/v1` |

LM Studio and Ollama have their own back ends (`--llm lmstudio`, `--llm ollama`). A server that needs an API key gets it from the environment variable `PDF_MARKDOWN_LLM_API_KEY`. The key is sent only to the local LLM and embedding servers, and is never written or logged.

The optional environment variables are described in [`.env.example`](.env.example): `PDF_MARKDOWN_LLM_URL`, `PDF_MARKDOWN_LLM_MODEL`, `PDF_MARKDOWN_LLM_API_KEY`, `PDF_MARKDOWN_LOOKUP_EMAIL` and `TESSERACT_CMD`. The converter does not load that file; set the variables in your shell if you need them.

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

**`inspect`** prints, per page:
- the page type;
- the measured values behind it: text, vector paths, images, tables, diagrams, garbled text, and the share of invisible text or text under an image;
- the scan resolution, hidden-text spans, form fields, the reading direction and ignored empty replacement text (`actualtext=ignored`), when present.

Per file it also prints the layout (document, slides, poster), saved versions, signature fields and XFA.

**`audit --fix`** changes little, and deletes almost nothing:
- It deletes only asset files that no note links to and that are byte-identical to another asset.
- It moves superseded document folders (older folders made from the same PDF) to `_Archive_Old/`; it does not delete them.

**The audit** also checks:
- that every linked image, CSV and attachment exists;
- that each note's JSON record and chunk file parse;
- that every link in `_library/` points to a document.

It lists the pages from the front-matter warning fields: incomplete tables, possible missing text, low OCR confidence, pages not converted, scans below 300 dpi, hidden text, and pages where the LLM output was not used. These lists are for information: the exit code changes only for failed pages, missing files and broken records.

### 6. MCP Server (optional)

The MCP server lets an MCP client, such as LM Studio, Claude Desktop or another MCP host, use the converter as tools over stdio. Install the SDK first with `pip install -r requirements-mcp.txt`.

```bash
python -m pdf_markdown mcp --root ~/Documents/Reports --root ~/Notes/PDF
```

| Tool | What it does |
| :--- | :--- |
| `inspect_pdf` | Page types and the signals behind them (read-only). |
| `convert_pdf` | Converts a PDF or a folder into notes and rebuilds the folder layer (writes files). Options: `llm`, `llm_url`, `llm_model`, `llm_pages`, `ocr_lang`, `force`; everything else as the `convert` defaults. |
| `audit_output` | Checks an output folder (read-only). |
| `get_document_record` | The JSON record of one converted document, with its links to the other documents of the folder (read-only). |
| `get_page_text` | The plain extraction of one page, with tables as `[[TABLE p3-1]]` placeholders and the page's checks. |
| `check_correction` | Checks a corrected page text against the extraction. A client's own model can correct a page; use its text only if `ok` is true. |
| `correct_page` | Corrects one page with a local LLM server and returns the checked result; nothing is written. |

Every path must lie inside one of the `--root` folders, after symbolic links are resolved; anything else is refused. LLM servers must be on the same computer, as in the CLI. The MCP server never looks metadata up online.

Client configuration (LM Studio `mcp.json`, Claude Desktop `claude_desktop_config.json`, and other clients that use the `mcpServers` format). Use absolute paths; `PYTHONPATH` points to the repository folder because the package is not installed:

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

## Methodology, Provenance & Privacy

- **How pages are typed:** the classifier measures each page:
  - the amount of selectable text and of prose;
  - the vector paths: their number, and the share that are filled, stroked, curved or glyph-sized;
  - the images and the share of the page they cover;
  - invisible text, and text drawn under an image;
  - the area covered by tables, and the number of diagram clusters;
  - the sheet size;
  - signs of garbled text.

  Fixed rules turn these values into a page type. A second pass over the whole document finds slide decks and posters. The rules for pages that are not converted are strict, because a page wrongly typed as a drawing would lose its text; a wrong choice between the other types still keeps the text. Only pages in two narrow grey zones (simple diagram or drawing; scan or picture page) go to the LLM, and only when `--llm` is on and a model is loaded. `inspect` prints the measured values.
- **Reading order:**
  - Text blocks keep PyMuPDF's order. Tables and images are placed before the first text block below them in the same column.
  - Posters are read in XY-cut order: title banners first, then column by column, then footers.
  - Right-to-left and vertical lines are put into reading order.
- **Self-check (coverage):** after the conversion, the numbers and words of each page's PDF text layer are looked up in the page's Markdown, after ligatures, soft hyphens and line-end hyphens have been normalized.
  - Text that was removed on purpose is left out of the comparison: running headers and footers (unless kept with `--keep-running-text`), and hidden text.
  - A page is flagged when less than 99 % of the values (and at least 2 values) or less than 97 % of the words (and at least 3 words) are found.
  - A second, independent count does not rely on the text layer as read: the letters and digits the page draws are counted from its glyphs (invisible text and hidden text left out). A page that draws at least 100 of them is flagged when the note holds fewer than 40 % as many. This catches text that the reading itself loses, for example behind empty `/ActualText` tags.
  - On 8 published documents (90 pages, without the LLM, 2026-12-05), no page was flagged. The run took about 65 seconds on the development Mac.
- **Text cleanup:** extracted text is normalized. Ligatures are split, soft hyphens and broken words are joined, control and zero-width characters are removed, and dot leaders in tables of contents are shortened.
- **Local only:** the converter reads PDFs and writes files on your computer. There is no telemetry. With `--llm` or `--related`, page text and page images go only to a server on the same computer. Any other host is refused before a request is made, and proxy settings are ignored for these requests. `--lookup` is the one exception: it sends DOIs, and nothing else, to the service you choose.
- **No absolute paths in the output:** notes, records and the cache name each source by its path relative to the input folder given.
- **Personal data in PDFs:**
  - Notes contain the PDF text, and annotation notes contain the author names stored in the annotations.
  - Records contain the metadata, including author names.
  - Form sections contain the values typed into the form.

  Treat the output with the same care as the PDFs.
- **Hidden text and AI tools:** text that a reader cannot see can carry instructions aimed at AI tools ("prompt injection"). The converter keeps such text out of the converted text, the chunks and the LLM input, and shows it apart as inert code with its reason, so a person can check it.
- **Data neutrality:** the example, the benchmark and the test fixtures are synthetic. Every name and value in them is invented.
- **AI-assisted development:** this public version (`0.9.0`) was written with AI coding assistance, based on a privately used earlier tool (see [CHANGELOG.md](CHANGELOG.md)). Before publication it was checked with automated tests, the benchmark, a real-world test on published documents, and audits for privacy, licenses and portability.

### LLM Output Check

With `--llm`, the model's text is compared with the plain extraction of the same page before it is used:

| Page type | What the LLM does | What is checked |
| :--- | :--- | :--- |
| `text`, `table`, `mixed-raster`, `mixed-diagram`, `slide`, `poster`, and `garbled` pages whose text layer was decoded (only flagged pages, or all with `--llm-pages all`) | Cleans up the extracted text. Tables and figures stay out: the model sees placeholders such as `[[TABLE p3-1]]`. | **Values:** every token that contains a digit, a unit or a currency symbol must appear exactly as often as in the extraction (`24.5`, `m2`, `m²`, `15.01.2026`, `1:100`, `20%`). **Words:** at most 2 words may be added or dropped, or 2 % of the words if that is more. **Placeholders** must come back unchanged. On a page flagged by the self-check, values and words may be added only if they are in the page's PDF text layer. Lost text can be restored, but nothing new can be invented. |
| `scan`, `searchable-scan`, `outlined-text`, `garbled` (read by OCR) | Corrects the OCR text; a vision model also reads the page image. | Values only. Typical OCR confusions inside numbers are forgiven (`O` → `0`, `l`/`I` → `1`). So are words that OCR read with digits in them (`k6nnen` → `können`): such a token may be replaced by one close word if its digits are letter look-alikes (`0 1 5 6 8`). Correcting words is the purpose here, so words are not checked. |
| Figures (`--describe-images`) | Writes a short description of a figure (vision model). | The description may leave values out, but every value it names must be in the caption or in the text inside the figure. |
| Pages that are not converted | Nothing; these pages are not sent. | — |

If the check fails:
- the plain extraction is kept;
- the page gets a warning callout;
- its number goes into `llm_rejected_pages`;
- a figure description that fails is replaced by a warning.

Line breaks, joined hyphens, Markdown markup, list numbers and headings do not count as changes. On an OCR page without a usable OCR draft (for example, Tesseract is missing), LLM text that contains values is not used, because there is nothing to compare it with.

The check is strict on purpose: a harmless change such as `m2` → `m²` also counts. It cannot see text that was reworded with the same words and values, a changed word order, or word changes on OCR pages.

---

## Limits & Troubleshooting

- **Complex vector drawings are out of scope.** Building plans, engineering and CAD/BIM sheets and maps (type `vector-drawing`) are not converted: the note has only a preview image and a notice, with no labels, dimensions, title block or line work. A separate tool for architectural drawings is planned. **Simple vector diagrams** inside a text page, such as flowcharts, bar charts or schemes (`mixed-diagram`), are converted: as a PNG image, with their text kept as text, and plain flowcharts also as Mermaid.
- **Not extracted:**
  - files embedded in the document itself (outside annotations);
  - the structure of formulas (they come out as plain text);
  - 3D models and GeoPDF map data;
  - handwriting, which is not read.
- **Text in text boxes and stamps** that a PDF draws on the page appears in the page text as well as in the annotation list, because it is part of the page's text layer.
- **The LLM can change or add text.** In a test with a 20-billion-parameter text model in LM Studio, the model changed `m2` to `m²` and, in one run, added a sentence that was not in the PDF. With the [LLM Output Check](#llm-output-check), that page kept its plain extraction and was marked. The check does not catch every change (see there). Use `--llm off` (the default) when the exact text matters.
- **LLM back ends:**
  - LM Studio was tested with a real model, through `--llm lmstudio` and through `--llm openai`. Ollama and the other OpenAI-compatible servers were tested only against a mock server.
  - With `--llm lmstudio`, the converter picks only from models that are already loaded, so a run does not load a model by itself (unless `--llm-model` names one that is not loaded).
  - With `--llm openai`, the model is picked from the server's model list. A server that lists models it has not loaded (LM Studio with just-in-time loading) could start loading one, so set `--llm-model` there.
  - Image-based OCR correction and `--describe-images` need a vision model; with a text-only model, OCR pages are corrected from their text alone.
- **Embedding servers:** `--related` was tested with two embedding models in LM Studio, and against a mock server for Ollama and the OpenAI-compatible back end. The right `--related-min` depends on the model (see [Related Documents](#6-related-documents---related-optional)).
- **Classification is heuristic.** Unusual layouts can get the wrong type, and slide and poster detection are rules too. Use `inspect` to see why, and `--engine alt` or `--llm` as alternatives.
- **Tables:**
  - Tables without ruling lines are found only where their words line up in columns. Tables with long text cells, nested tables and tables whose columns do not line up stay in the text.
  - A chart can contain text that a table finder reads as a table. On real papers, such pages were typed `mixed-diagram` and the chart's values kept in its text.
  - The completeness check sees values that are missing from a table, and columns that repeat in every row. It does not see a value that ended up in the wrong cell.
- **Flowcharts:**
  - Mermaid code is written only for plain flowcharts (see [Further Features](#further-features)).
  - Curved connectors, connectors that pass behind boxes, and text outside the boxes and lines lead to the image and labels only.
- **Line-numbered manuscripts** (review copies with numbered lines) come out with one paragraph per line, and the margin line numbers as lines of their own; highlights are still placed in the text. Their reference lists may be split into too few entries.
- **A page that is one large image**, such as a full-page chart in a manuscript, is typed `scan`. Below 150 dpi it is not converted, and its text stays in the page image.
- **OCR quality** depends on the scan resolution and on the installed Tesseract data:
  - 300 dpi is recommended, more for print smaller than 8 pt;
  - the `osd` data is needed to turn sideways pages;
  - language packs are needed for other languages and scripts.

  The confidence score helps to find weak pages.
- **Right-to-left and vertical text** were tested on synthetic pages only. The right-to-left pass is a simplified bidi pass, not the full Unicode algorithm.
- **Metadata, references and citation links are best effort.**
  - A reference list is found only under a known heading.
  - Titles of references are guesses.
  - `cites` links need a DOI, a standard number or a near-identical title.
  - The first-page title rule can pick a wrong line on unusual title pages. A sidecar file or `--lookup` gives better titles.
- **Encrypted PDFs** that need a password are skipped and reported. Damaged PDFs are logged, counted as failed, and the batch goes on.
- **The cache** (`.pdf_markdown_cache.json`) compares the SHA-256 of the PDF and the mode:
  - the mode is made of `--engine`, `--llm`, `--llm-pages`, `--image-text`, `--describe-images`, `--save-attachments`, `--keep-running-text`, `--ocr-lang` (when not `auto`), `--lookup`, and the matched sidecar record;
  - the folder layer (`--library`, `--link-fields`, `--related`) is rebuilt after every run and does not affect the cache;
  - an LLM run that fell back to plain extraction because the server was offline is redone once the server is reachable.

  Use `--force` to convert everything again.

| Symptom | Cause & Fix |
| :--- | :--- |
| `*(Tesseract was not found on this computer ...)*` in a note | Install Tesseract, or set `TESSERACT_CMD` to its full path. |
| `[warn]` about OCR languages | The language pack is missing. Install it, or change `--ocr-lang`. |
| Sideways scans stay sideways | Tesseract's `osd` data is missing. Install it with your Tesseract package. |
| `> [!WARNING] Resolution too low: not converted` | The scan has less than 150 dpi. Scan the page again at 300 dpi. |
| `> [!WARNING] Low resolution` | 150 to 299 dpi: check the text against the page image, or scan again. |
| `... is not reachable ... converting without the LLM` | Start the local server and load a model, or check `--llm-url`. |
| `[error] Refused LLM endpoint ...` | `--llm-url` or `--embed-url` points to another computer. Only `127.0.0.1`, `localhost` or `::1` are allowed. |
| `--llm openai needs --llm-url` | Give the server URL, e.g. `--llm-url http://127.0.0.1:8080/v1`. |
| `Related links skipped: ...` in the log | The embedding server is not running, has no embedding model, or the model name is wrong. Load an embedding model, or set `--embed-model`. |
| Nearly every document has `related` links | The bar is too low for this model. Raise `--related-min`, e.g. to 0.85 or 0.9. |
| `[lookup] ... not reachable` in the log | No internet connection, or the service is down. The conversion went on without the lookup. |
| A sidecar row is not used | It matched no PDF. Check the SHA-256, the `file` name or the DOI. |
| `The MCP server needs the MCP Python SDK` | `pip install -r requirements-mcp.txt`. |
| `Path is outside the allowed folders` (MCP) | Start the server with a `--root` that contains the PDF and the output folder. |
| `> [!WARNING] Possible missing text` on a page | Compare the page with the PDF; the warning names the missing values or words. `--llm` can restore them from the text layer. |
| A PDF is always "unchanged" | The cache found the same PDF and mode. Use `--force`. |

---

## License & Attribution

Licensed under the **[GNU Affero General Public License v3.0 only](LICENSE)** (`SPDX-License-Identifier: AGPL-3.0-only`).

The converter is built on PyMuPDF, which is available under the AGPL-3.0 or a commercial license from Artifex. If you share a modified version of this converter, or offer it to others over a network, the AGPL requires you to make its source code available under the same license. The licenses of the libraries and programs used, and the terms of the optional lookup services, are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). See [CHANGELOG.md](CHANGELOG.md) for the version history.

---

## Citation, Security & Contributing

- **Citation:** use GitHub's **Cite this repository** button (based on [`CITATION.cff`](CITATION.cff)). Archived on Zenodo: DOI [10.5281/zenodo.24876463](https://doi.org/10.5281/zenodo.24876463) (all versions; it resolves to the latest).
- **Security & privacy reporting:** see [`SECURITY.md`](SECURITY.md).
- **Issues & contributions:** bug reports and pull requests are welcome through GitHub Issues. Test reports from Windows and Linux are especially useful for `0.9.0`. Please never attach confidential PDFs; reproduce the problem with a synthetic PDF instead. Run `python -m unittest discover -s tests` and `python examples/benchmark.py` before opening a pull request.
