# SPDX-License-Identifier: AGPL-3.0-only
"""Page extractors. Every module exposes `extract_page(ctx: PageContext) -> PageResult`.

  text_layer   text, table, mixed-raster, mixed-diagram pages (the PDF's own text)
  ocr_page     scan, searchable-scan, outlined-text, garbled pages (OCR of the rendered page)
  drawing      pages that are not converted: vector-drawing (out of scope), handwriting
               (excluded), xfa-form (dynamic XFA); a notice, and a preview image where useful
"""

from __future__ import annotations

import importlib
from types import ModuleType

from ..classifier import NOT_CONVERTED_TYPES, OCR_TYPES, TEXT_LAYER_TYPES

ENGINES = ("default", "alt")


def get_extractor(page_type: str) -> ModuleType:
    """Return the extractor module for a page type (see classifier.PAGE_TYPES)."""
    if page_type in TEXT_LAYER_TYPES:
        name = "text_layer"
    elif page_type in OCR_TYPES:
        name = "ocr_page"
    elif page_type in NOT_CONVERTED_TYPES:
        name = "drawing"
    else:
        raise ValueError(f"Unknown page type '{page_type}'")
    return importlib.import_module(f".{name}", __name__)
