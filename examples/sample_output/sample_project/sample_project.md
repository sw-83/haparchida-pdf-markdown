---
title: "Example Building"
type: "pdf_markdown"
doc_id: "37ce87d6e140"
doc_type: "multiple"
page_types:
  - "table"
  - "mixed-diagram"
  - "vector-drawing"
source_pdf: "sample_project.pdf"
source_rel_path: "sample_project.pdf"
source_sha256: "37ce87d6e1400c9f9959e767b064eb7b614d5f1d15debdb289f746ddf80ff5fb"
pages: 3
page_breakdown: "table: 1, mixed-diagram: 1, vector-drawing: 1"
engine: "default"
llm: "off"
tables: 1
not_converted_pages:
  - 3
annotations: 2
created: "2026-01-15"
updated: "2026-12-05"
converter: "pdf_markdown 0.9.0"
metadata_sources:
  - "title: pdf info"
tags:
  - "pdf_markdown"
  - "pdf_markdown/table"
  - "pdf_markdown/mixed-diagram"
  - "pdf_markdown/vector-drawing"
aliases:
  - "sample_project"
  - "sample project"
related_notes:
  - "[[sample_project_annotations]]"
---

# Example Building

> [!NOTE] Conversion summary
> - **Source PDF:** `sample_project.pdf` (3 pages)
> - **Page types:** table: 1, mixed-diagram: 1, vector-drawing: 1 · **Engine:** `default` · **LLM:** `off`
> - **PDF creation date:** `2026-01-15`
> - **Tables:** 1 (also as CSV in `tables/`)
> - **Not converted:** page(s) 3: complex vector drawing (out of scope) (see the notice on each page)
> - **Annotations:** 2 · [[sample_project_annotations]]

## Page 1

*(Page type: `table`)*

### Example Building - Room Schedule

This sample lists the rooms of a small example building. The ==total floor area must be confirmed==[^p1-1] before the design review. All names and values are invented.

### Table 1.1

| Room | Use | Area (m2) |
| --- | --- | --- |
| 0.01 | Entrance | 12.4 |
| 0.02 | Office | 24.5 |
| 0.03 | Meeting | 32.0 |
| 0.04 | Storage | 8.6 |

^p1-t1

*CSV: [sample_project_p01_t1.csv](tables/sample_project_p01_t1.csv)*

[^p1-1]: **Highlight** · yellow `#FFFF00` · Example Reviewer — Check against the area calculation. — ↳ Reply (Second Reviewer): Confirmed with the area calculation.

---

## Page 2

*(Page type: `mixed-diagram`)*

### Review Process

Each design stage passes three steps before it is released. The flowchart below shows the
order of the steps.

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

A stage that fails the check goes back to the draft step.

---

## Page 3

*(Page type: `vector-drawing`)*

> [!NOTE] Complex vector drawing: not converted (out of scope)
> This page is a technical drawing (for example a building plan or a CAD sheet). This tool does not convert such drawings: labels, dimensions, title block and line work are not extracted. A preview image is included. See "Not converted, and why" in the README.

![Preview of page 3](assets/sample_project_p3_preview.png)

---
