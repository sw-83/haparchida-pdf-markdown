# SPDX-License-Identifier: AGPL-3.0-only
"""Write a small synthetic sample PDF for trying the converter.

    python examples/make_sample_pdf.py sample_project.pdf
    python -m pdf_markdown convert sample_project.pdf -o sample_output

Page 1 (`table`): a short text, a ruled room schedule (also saved as CSV) and a
        reviewer highlight with a reply.
Page 2 (`mixed-diagram`): text with a simple vector flowchart, saved as an image
        with its labels kept as text.
Page 3 (`vector-drawing`): an A3 floor plan. Complex vector drawings are out of
        scope: the note shows a preview image and a notice only.
All content is invented.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

ROOMS = [
    ["Room", "Use", "Area (m2)"],
    ["0.01", "Entrance", "12.4"],
    ["0.02", "Office", "24.5"],
    ["0.03", "Meeting", "32.0"],
    ["0.04", "Storage", "8.6"],
]


def page_schedule(doc: pymupdf.Document) -> None:
    page = doc.new_page(width=595, height=842)  # A4
    page.insert_text((72, 90), "Example Building - Room Schedule", fontsize=16, fontname="hebo")
    page.insert_textbox(
        pymupdf.Rect(72, 110, 523, 200),
        "This sample lists the rooms of a small example building. The total floor area must be "
        "confirmed before the design review. All names and values are invented.",
        fontsize=11,
        fontname="helv",
    )
    x0, y0, col_w, row_h = 72, 220, 150, 22
    for r, row in enumerate(ROOMS):
        for c, cell in enumerate(row):
            rect = pymupdf.Rect(x0 + c * col_w, y0 + r * row_h, x0 + (c + 1) * col_w, y0 + (r + 1) * row_h)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 5, rect.y1 - 7), cell, fontsize=10, fontname="helv")

    quads = page.search_for("total floor area must be confirmed", quads=True)
    annot = page.add_highlight_annot(quads)
    annot.set_info(content="Check against the area calculation.", title="Example Reviewer")
    annot.update()
    reply = page.add_text_annot((540, 120), "Confirmed with the area calculation.")
    reply.set_info(title="Second Reviewer")
    reply.update()
    reply.set_irt_xref(annot.xref)


def page_flowchart(doc: pymupdf.Document) -> None:
    page = doc.new_page(width=595, height=842)  # A4
    page.insert_text((72, 90), "Review Process", fontsize=16, fontname="hebo")
    page.insert_textbox(
        pymupdf.Rect(72, 110, 523, 170),
        "Each design stage passes three steps before it is released. The flowchart below "
        "shows the order of the steps.",
        fontsize=11,
        fontname="helv",
    )
    steps = ["Draft", "Check", "Release"]
    for k, label in enumerate(steps):
        x = 80 + k * 160
        page.draw_rect(pymupdf.Rect(x, 200, x + 110, 250), color=(0, 0, 0.6), fill=(0.85, 0.9, 1.0), width=1.2)
        page.insert_text((x + 12, 230), label, fontsize=11, fontname="helv")
        if k < len(steps) - 1:
            page.draw_line((x + 110, 225), (x + 160, 225), color=(0, 0, 0), width=1)
            page.draw_polyline([(x + 152, 220), (x + 160, 225), (x + 152, 230)], color=(0, 0, 0), width=1)
    page.insert_text((72, 275), "Figure 1: Review steps of a design stage", fontsize=10, fontname="helv")
    page.insert_textbox(
        pymupdf.Rect(72, 300, 523, 360),
        "A stage that fails the check goes back to the draft step.",
        fontsize=11,
        fontname="helv",
    )


def page_plan(doc: pymupdf.Document) -> None:
    page = doc.new_page(width=1191, height=842)  # A3 landscape
    # walls
    page.draw_rect(pymupdf.Rect(100, 100, 760, 520), color=(0, 0, 0), width=2.5)
    for x in (300, 520):
        page.draw_line((x, 100), (x, 520), color=(0, 0, 0), width=1.5)
    page.draw_line((520, 330), (760, 330), color=(0, 0, 0), width=1.5)
    # wall hatching: many short vector paths, as in a CAD export
    for i in range(420):
        x = 100 + (i % 140) * 4.7
        y = 100 + (i // 140) * 3
        page.draw_line((x, y), (x + 3, y + 3), color=(0.35, 0.35, 0.35), width=0.3)
    # room labels and a dimension
    labels = {
        (160, 300): "0.01 Entrance",
        (160, 316): "12.4 m2",
        (370, 300): "0.02 Office",
        (370, 316): "24.5 m2",
        (590, 210): "0.03 Meeting",
        (590, 226): "32.0 m2",
        (590, 430): "0.04 Storage",
        (590, 446): "8.6 m2",
        (410, 550): "6.60",
    }
    for (x, y), text in labels.items():
        page.insert_text((x, y), text, fontsize=9, fontname="helv")
    # title block, bottom right
    page.draw_rect(pymupdf.Rect(820, 650, 1160, 810), color=(0, 0, 0), width=1)
    for k, line in enumerate(
        ["Project: Example Building", "Drawing: Ground floor plan", "Sheet A-101  Scale 1:100", "Phase: Design  Rev. A"]
    ):
        page.insert_text((835, 680 + k * 30), line, fontsize=10, fontname="helv")


def main(out: str = "sample_project.pdf") -> Path:
    doc = pymupdf.open()
    page_schedule(doc)
    page_flowchart(doc)
    page_plan(doc)
    doc.set_metadata(
        {
            "title": "Example Building",
            "author": "",
            "subject": "",
            "keywords": "",
            "creator": "",
            "producer": "",
            "creationDate": "D:20260115103000",
            "modDate": "D:20260115103000",
        }
    )
    path = Path(out)
    # no_new_id: no random file ID, so the same script always writes the same bytes
    doc.save(str(path), garbage=3, deflate=True, no_new_id=True)
    doc.close()
    print(f"Wrote {path}")
    return path


if __name__ == "__main__":
    main(*sys.argv[1:2])
