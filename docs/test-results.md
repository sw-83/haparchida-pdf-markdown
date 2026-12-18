# haparchida-pdf-markdown: test results on the documents of an open building dataset

This page records one test run of `haparchida-pdf-markdown` on the product documents that come with an openly licensed building dataset. It lists what was run, what came out, and what the run does not show. The documents and the outputs are not part of this repository.

- **Date:** 2026-12-11 and 2026-12-12
- **Version:** `haparchida-pdf-markdown` 0.9.1 (tested before the release, with the changes listed in [CHANGELOG.md](../CHANGELOG.md))
- **Repeated:** 2026-12-16 with the release code of 0.9.2; every command ended with the expected exit code. Before that, the 47 documents were converted with 0.9.1 and with 0.9.2 and compared. Seven results differ, each because of a fix listed in the [CHANGELOG](../CHANGELOG.md). The tables below are from the run with 0.9.1.
- **Environment:** macOS 27.2, Python 3.13.11, PyMuPDF 2.2 (with `pymupdf_layout`, which PyMuPDF 2.2 installs), pdfplumber 0.11.11, Pillow 13.0, pytesseract 0.3.13, Tesseract 5.5.5. EasyOCR was not installed. The LLM and embedding runs used local models served by LM Studio. Times are wall-clock times on one laptop.

## Dataset

The **Duplex Apartment** package: BSI (2020) "Duplex Apartment Test Files," buildingSMART International, CC BY 4.0, <https://github.com/buildingsmart-community/Community-Sample-Test-Files>. Its `Documents` folder holds 47 manufacturer product documents (data sheets, installation and O&M manuals, warranties): 471 pages, 44 files with a text layer and 3 that look scanned. Two of the files are byte-identical upstream. The documents are third-party material; they were used locally and unchanged, and none of them is reproduced here.

## How to repeat it

```bash
python -m pdf_markdown convert path/to/Documents -o out/main --ocr-lang eng
python -m pdf_markdown convert path/to/Documents -o out/main --ocr-lang eng     # second run: unchanged files are skipped
python -m pdf_markdown link out/main --related --embed lmstudio                 # needs a local embedding model
python -m pdf_markdown audit out/main
python -m pdf_markdown inspect path/to/a.pdf --max-pages 2
```

## Results: the full folder

| Measure | Result |
| :--- | ---: |
| Documents converted | 47 of 47, 0 failed |
| Pages | 471 |
| Time | 483 s (about 1 s per page, OCR included) |
| Tables written as CSV | 667 |
| Pages by type | table 189, text 109, mixed-diagram 94, mixed-raster 51, scan 12, vector-drawing 8, slide 4, garbled 2, outlined-text 1, searchable-scan 1 |
| Pages read by OCR | 11; confidence 74.5 to 93.9, mean 88.7; none flagged as low |
| Pages not converted, each with a notice | 13: 8 complex vector drawings (out of scope), 5 below 150 dpi |
| Pages with possible missing text | 3 |
| Pages with hidden text, listed apart | 114 |
| Library | 47 documents; 1 link from the deterministic fields, 92 links after `link --related --embed lmstudio` |
| Duplicate source | the two identical files were found; the audit proposes to keep one folder and archive the other |

A second `convert` with the same options reported "0 converted, 3 unchanged" on a three-file sample. A run with different options (for example another `--ocr-lang`) converts again, because the options are part of the cache key.

## Results: options and commands

On a sample of three documents (a two-page slide-type data sheet, a one-page scanned sheet and a two-page table sheet). Every run ended with exit code 0.

| Command or option | Result |
| :--- | :--- |
| `convert --dry-run` | lists the plan, writes nothing |
| `--force --keep-running-text` | `running_text_kept: true` in the records; these short sheets had no running headers or footers to keep |
| `--engine alt` | without EasyOCR installed, the scanned page fell back to Tesseract (confidence 93.6), as documented |
| `--image-text ocr`, `--image-text off` | text in images read by OCR, or not (3.3 s instead of 30 s) |
| `--save-attachments` | ran without error; these sheets have no embedded files, so nothing was saved |
| `--library files`, `--library off` | library files written, or not |
| `--metadata <sidecar.csv> --link-fields project,client`, then `link --library files --link-fields project` | the two files listed in the sidecar took its title, project and client (source `sidecar`); the library got a `has_project` edge for each |
| `--lookup openalex` | ran without error; these product sheets carry no DOI or reference, so no field was added |
| `--llm lmstudio --describe-images` | 27 s for one two-page document. No page needed a correction. The loaded model was text-only, so no figure got a description; this run led to the log line described below |
| `link`, `audit`, `audit --fix --dry-run`, `audit --fix` (on a copy), `inspect`, `--version` | as documented |

## Results: MCP server

`python -m pdf_markdown mcp --root <folder>` was started over stdio and each of its 7 tools was called once: `inspect_pdf`, `convert_pdf`, `audit_output`, `get_document_record`, `get_page_text`, `check_correction`, `correct_page` (17.5 s with the local model). None returned an error.

## Defects found and fixed in this run

The first run stopped after 30 of 47 documents: the process ended with a segmentation fault on a one-page data sheet made with Acrobat Web Capture, and every later file was lost. The fault was inside PyMuPDF, in the layout model (`pymupdf_layout`) that `find_tables` uses by default in PyMuPDF 2.x. Table search now calls `find_tables(use_layout=False)`, the same geometric finder as with PyMuPDF 1.27; that page then gives 9 tables. The change is covered by the automated test `test_table_search_skips_the_layout_model`; the results above are from after the fix.

A second, smaller change came from the `--describe-images` run: with a text-only model, the option made no request and wrote nothing, and nothing said so. The log now reports how many figures got a description and, when none did, that the option needs a model that reads images (test `test_log_says_why_no_figure_was_described`).

## Limits

- One dataset of product documents in English; no research papers, forms or signed PDFs in this run (the automated tests and the release notes cover those).
- One run on one machine (macOS). Windows and Linux were not tested in this run.
- EasyOCR (`--engine alt`) was not installed, so only its fallback was tested.
- LLM corrections, image descriptions and embedding links depend on the local model and are not deterministic. They are checked or marked as such in the output, but they are review aids.
