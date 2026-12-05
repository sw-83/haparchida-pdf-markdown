# SPDX-License-Identifier: AGPL-3.0-only
"""
Correction with a local LLM (optional)
--------------------------------------
After the plain extraction, a local model can correct pages. Which pages:

  --llm-pages auto (default): pages read by OCR (scan, outlined-text, garbled)
      and text pages whose coverage check found missing text;
  --llm-pages all: also every other page with a text layer (line wraps, reading order).

Pages with a clean text layer are left verbatim in `auto` mode: there the model
can only add risk. Tables and figures never go to the model; they stay in the
page text as placeholders (`[[TABLE p3-1]]`) that must come back unchanged.

Every answer is checked before it is used (`llm_check`): numbers, dates and units
must stay the same; on text pages only a few words may change, and words may only
be added if they are in the page's own text layer. A failed check keeps the plain
extraction and adds a warning to the page.
"""

from __future__ import annotations

import re
from typing import Any, List, Optional

import pymupdf

from .classifier import OCR_TYPES
from .extractors.common import PageResult, tidy_llm_markdown
from .figures import Figure
from .llm_check import LLMCheck, check_llm_text, rejection_callout

BEGIN, END = "BEGIN PAGE TEXT", "END PAGE TEXT"
REF_BEGIN, REF_END = "BEGIN PDF TEXT LAYER", "END PDF TEXT LAYER"
VISION_DPI = 200

# No placeholder examples here: a model copies examples into its answer. The page prompt names
# the placeholders that are really on the page (see _placeholder_rule).
SYSTEM_PROMPT = (
    "You correct text that was extracted from one PDF page. Keep the original language, wording, "
    "numbers, units and dates exactly as they are, including the decimal separator. Do not summarize, "
    "translate, explain, comment or add anything. Answer with the corrected page text in Markdown only."
)
DESCRIBE_PROMPT = (
    "Describe this figure in one to three sentences for a reader who cannot see it. Say what kind of "
    "figure it is and what it shows. Mention only numbers and labels that are visible in the figure. "
    "Answer with the description only."
)
_PLACEHOLDER_RE = re.compile(r"\[\[(?:TABLE|FIGURE) p\d+-\d+\]\]")


def _placeholder_rule(body: str) -> str:
    """The placeholders on this page, named one by one (empty when there are none)."""
    found = list(dict.fromkeys(_PLACEHOLDER_RE.findall(body)))
    if not found:
        return ""
    return (
        f" The text holds {len(found)} placeholder line(s) for tables and figures: {', '.join(found)}. "
        "Copy each of them unchanged, on its own line, at its place, and add no other placeholder."
    )


def text_page_prompt(body: str, reference: str = "") -> str:
    task = "Join broken line wraps and put the text of this page in reading order." + _placeholder_rule(body)
    if reference:
        task += (
            " Some text of the page may be missing. The PDF text layer below holds all text of the page; "
            "restore missing passages from it, at their place."
        )
    prompt = f"{task}\n\n{BEGIN}\n{body}\n{END}"
    if reference:
        prompt += f"\n\n{REF_BEGIN}\n{reference}\n{REF_END}"
    return prompt


def ocr_page_prompt(draft: str, with_image: bool) -> str:
    source = "the attached page image, with the OCR draft below as a helper" if with_image else "the OCR draft below"
    return (
        f"Reconstruct the complete text of this scanned PDF page from {source}. Fix misread characters "
        "and broken lines; keep tables as Markdown tables.\n\n"
        f"{BEGIN}\n{draft}\n{END}"
    )


def _read_by_ocr(result: PageResult) -> bool:
    """An OCR page, unless its text layer was decoded with the glyph dictionary (exact text)."""
    return result.page_type in OCR_TYPES and not result.ocr_prep.get("decoded")


def wants_correction(result: PageResult, mode: str) -> bool:
    if result.out_of_scope:
        return False
    if _read_by_ocr(result):
        return True
    if mode == "all":
        return bool(result.body.strip())
    return result.coverage is not None and not result.coverage.ok


def _accept(result: PageResult, source: str, refined: Optional[str], **check_kw: Any) -> Optional[LLMCheck]:
    """Use `refined` for the page body if it passes the check; else keep it and add a warning."""
    if not refined:
        return None
    check = check_llm_text(source, refined, **check_kw)
    expected = sorted(_PLACEHOLDER_RE.findall(source))
    returned = sorted(_PLACEHOLDER_RE.findall(refined))
    if expected != returned:
        check.ok = False
        check.lost = [p for p in expected if p not in returned] + check.lost
        check.added = [p for p in returned if p not in expected] + check.added
    if check.ok:
        result.body = refined
        result.llm_used = True
    else:
        result.notices.append(rejection_callout(check))
        result.llm_rejected = True
    return check


def render_page_png(doc: pymupdf.Document, page_num: int, dpi: int = VISION_DPI) -> bytes:
    return doc[page_num].get_pixmap(dpi=dpi).tobytes("png")


def correct_page(llm: Any, doc: pymupdf.Document, result: PageResult) -> Optional[LLMCheck]:
    """Correct one page in place (body), returning the check result or None (no answer)."""
    if _read_by_ocr(result):
        draft = "" if result.ocr_error else result.body
        answer = llm.generate(
            ocr_page_prompt(draft, with_image=True),
            system_prompt=SYSTEM_PROMPT,
            task="vision",
            images=[render_page_png(doc, result.page_num)],
        )
        if not answer and draft:  # the model cannot read images: correct the OCR text only
            answer = llm.generate(ocr_page_prompt(draft, with_image=False), system_prompt=SYSTEM_PROMPT, task="refine")
        return _accept(result, draft, tidy_llm_markdown(answer or ""), ocr=True)

    reference = result.source_text if (result.coverage is not None and not result.coverage.ok) else ""
    answer = llm.generate(text_page_prompt(result.body, reference), system_prompt=SYSTEM_PROMPT, task="refine")
    return _accept(result, result.body, tidy_llm_markdown(answer or ""), words=True, reference=reference)


def run_corrections(llm: Any, doc: pymupdf.Document, results: List[PageResult], mode: str = "auto") -> List[int]:
    """Correct the selected pages; returns the 1-based numbers of the pages that were sent."""
    sent = []
    for result in results:
        if wants_correction(result, mode):
            sent.append(result.page_num + 1)
            correct_page(llm, doc, result)
    return sent


def describe_figure(llm: Any, fig: Figure) -> Optional[str]:
    """A short description of a figure from a vision model, or a warning if it names values not in it."""
    if not fig.png:
        return None
    answer = llm.generate(DESCRIBE_PROMPT, task="vision", images=[fig.png])
    text = " ".join(tidy_llm_markdown(answer or "").split())
    if not text:
        return None
    known = "\n".join([fig.caption, fig.ocr_text] + fig.text_inside)
    check = check_llm_text(known, text, allow_lost=True)
    if check.ok:
        return f"*Description (local model, checked):* {text}"
    return rejection_callout(check, subject="figure")


def describe_figures(llm: Any, results: List[PageResult]) -> int:
    """Add checked descriptions to raster images and diagrams; returns the number described."""
    done = 0
    for result in results:
        for fig in result.figures:
            if fig.kind not in ("image", "diagram"):
                continue
            text = describe_figure(llm, fig)
            fig.png = None
            if text is None:
                continue
            fig.description = text
            if text.startswith("> [!WARNING]"):
                result.llm_rejected = True
            else:
                done += 1
    return done
