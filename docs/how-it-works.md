# How haparchida-pdf-markdown works

This page explains what happens between a PDF and the files that `python3 -m pdf_markdown convert` writes, and how the converter relates to the other `haparchida-*` repositories. The picture is the quick overview; the full reference is the [README](../README.md).

![Overview of haparchida-pdf-markdown: each page of a PDF is classified, extracted from the text layer, by OCR or replaced by a notice, tables go to CSV and flowcharts to Mermaid, every page is checked against the PDF text layer, an optional local LLM correction is checked, and the note, JSON record and chunks are written; a folder catalog links the documents.](overview.svg)

Vector version: [overview.svg](overview.svg). Raster version: [overview.png](overview.png) (2400 × 1710 pixels).

> **Reading the picture:** solid blue steps always run, and dashed steps need a flag.

---

## 1. The steps in order

```mermaid
flowchart TD
    A["PDF file or folder"] --> C{"unchanged since the last run?<br/>(cache; --force converts again)"}
    C -- yes --> S["skipped"]
    C -- no --> P["1 Classify each page<br/>13 page types"]
    P --> X{"How is the page read?"}
    X -- "text layer" --> T["2 Extract from the text layer"]
    X -- "scan, outlined or garbled text" --> O["2 Extract by OCR"]
    X -- "vector drawing, handwriting,<br/>dynamic XFA form" --> N["notice that says why<br/>the page is not converted"]
    T --> TB["3 Tables to CSV, figures to images,<br/>flowcharts to Mermaid"]
    O --> TB
    TB --> K["4 Check the page against<br/>the PDF text layer"]
    K --> L{"--llm?"}
    L -- yes --> LL["5 Local LLM correction<br/>loopback only, checked"]
    L -- no --> W["6 Link and write<br/>note, JSON record, chunks"]
    LL --> W
    N --> W
    W --> LIB["7 Folder layer _library/"]
```

1. **Classify each page.** Every page gets one of 13 page types (for example text, table, slide, poster, scan, outlined text or vector drawing). `python3 -m pdf_markdown inspect <file.pdf>` shows the types without converting.
2. **Extract.** Text pages are read from the text layer. Scans and outlined or garbled text are read by OCR (Tesseract). Pages that are not converted get a notice with the reason, so nothing disappears silently.
3. **Tables, figures, flowcharts.** Tables that run over a page break are joined and written as CSV; figures become image files (deduplicated by SHA-256); flowcharts become Mermaid code.
4. **Check each page.** Every text-layer page is compared with the PDF's own text and the letters it draws.
5. **Local LLM correction (optional, `--llm`).** A model on your own computer can correct pages. Only loopback servers are accepted, and the answer is checked against the plain extraction.
6. **Link and write.** Item IDs, citation links, metadata (from the PDF or a sidecar file given with `--metadata`), identifiers such as DOI, ISBN and standard numbers, and reference lists go into the note (`<doc_slug>.md`), the JSON record (`<doc_slug>.json`) and the chunks (`<doc_slug>.chunks.jsonl`).
7. **Folder layer.** `_library/` links all documents of the output folder (duplicates, citations, versions, shared identifiers); `--related` adds similar-content links from a local embedding server.

---

## 2. Which file to open first

| You want | Open |
|---|---|
| The readable note | `<doc_slug>/<doc_slug>.md` |
| The structured record (metadata, identifiers, items) | `<doc_slug>/<doc_slug>.json` |
| Data for search and RAG | `<doc_slug>/<doc_slug>.chunks.jsonl` |
| How the documents of a folder link | `_library/catalog.jsonl`, `nodes.csv`, `edges.csv` |

The full description of every option and output is in the [README](../README.md).

---

## 3. How it fits the haparchida series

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
