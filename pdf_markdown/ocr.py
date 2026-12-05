# SPDX-License-Identifier: AGPL-3.0-only
"""
OCR helpers
-----------
One place for optical character recognition, used for scanned pages, pages
whose text is drawn as outlines, pages with a broken font map, text inside
raster figures and marked areas of annotations.

  - Tesseract (default): `image_to_data` gives the text with a confidence per
    word; the page text is rebuilt from its blocks, paragraphs and lines.
  - EasyOCR (`--engine alt`, optional): used when installed, else Tesseract.

Both run locally. Without an OCR program, the result is empty and says why.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Union

from PIL import Image, ImageOps

from .core import clean_extracted_text, configure_tesseract, get_ocr_lang, requested_ocr_lang

TESSERACT_MISSING = "*(Tesseract was not found on this computer; install `tesseract` for local OCR)*"

# Tesseract language codes -> EasyOCR language codes (common ones)
_TESS_TO_EASYOCR = {
    "eng": "en", "deu": "de", "fra": "fr", "spa": "es", "ita": "it", "nld": "nl", "por": "pt",
    "pol": "pl", "ces": "cs", "dan": "da", "swe": "sv", "nor": "no", "fin": "fi", "tur": "tr",
    "rus": "ru", "ukr": "uk", "jpn": "ja", "kor": "ko", "chi_sim": "ch_sim", "chi_tra": "ch_tra", "ara": "ar",
}
_EASYOCR_READERS: Dict[Tuple[str, ...], Any] = {}


@dataclass
class OCRWord:
    """One word Tesseract read: its box in image pixels and its place in the page layout."""

    text: str
    conf: float
    box: Tuple[int, int, int, int]  # left, top, width, height
    line: Tuple[int, int, int]  # block, paragraph, line


@dataclass
class OCRResult:
    text: str = ""
    confidence: Optional[float] = None  # mean word confidence 0-100, None if unknown
    words: int = 0
    error: str = ""  # Markdown placeholder when OCR could not run
    items: List[OCRWord] = field(default_factory=list, repr=False)  # Tesseract words (one image only)

    @property
    def usable(self) -> bool:
        return bool(self.text) and not self.error


def tesseract_available() -> bool:
    if not configure_tesseract():
        return False
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return True


def _prepare(png_bytes: Union[bytes, Image.Image], min_side: int = 0) -> Image.Image:
    img = png_bytes if isinstance(png_bytes, Image.Image) else Image.open(io.BytesIO(png_bytes))
    if img.mode in ("RGBA", "LA", "P"):
        background = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        background.paste(rgba, mask=rgba.split()[-1])
        img = background
    gray = ImageOps.autocontrast(img.convert("L"))
    if min_side and min(gray.size) < min_side:
        scale = min_side / max(1, min(gray.size))
        gray = gray.resize((int(gray.width * scale), int(gray.height * scale)), Image.LANCZOS)
    return gray


def _tesseract(png_bytes: Union[bytes, Image.Image], min_conf: float = -1.0, min_side: int = 0,
               lang: Optional[str] = None) -> OCRResult:
    if not tesseract_available():
        return OCRResult(error=TESSERACT_MISSING)
    import pytesseract

    try:
        data = pytesseract.image_to_data(
            _prepare(png_bytes, min_side), lang=lang or get_ocr_lang(), output_type=pytesseract.Output.DICT
        )
    except Exception as exc:  # broken image, killed process, missing language data
        return OCRResult(error=f"*(Tesseract OCR error: {exc})*")

    items: List[OCRWord] = []
    for i, word in enumerate(data.get("text", [])):
        word = (word or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if not word or conf < 0 or conf < min_conf:
            continue
        box = (data["left"][i], data["top"][i], data["width"][i], data["height"][i])
        items.append(OCRWord(word, conf, box, (data["block_num"][i], data["par_num"][i], data["line_num"][i])))
    mean = round(sum(w.conf for w in items) / len(items), 1) if items else None
    return OCRResult(text=text_from_items(items), confidence=mean, words=len(items), items=items)


def text_from_items(items: List[OCRWord]) -> str:
    """The page text from Tesseract's words: lines in paragraphs, paragraphs in blocks."""
    paragraphs: Dict[Tuple[int, int], Dict[int, List[str]]] = {}
    for w in items:
        paragraphs.setdefault(w.line[:2], {}).setdefault(w.line[2], []).append(w.text)
    blocks = []
    for key in sorted(paragraphs):
        lines = paragraphs[key]
        blocks.append("\n".join(" ".join(lines[n]) for n in sorted(lines)))
    return clean_extracted_text("\n\n".join(blocks)).strip()


def _easyocr_reader():
    wanted = [p for p in requested_ocr_lang().split("+") if p]
    langs = tuple(dict.fromkeys(_TESS_TO_EASYOCR[w] for w in wanted if w in _TESS_TO_EASYOCR)) or ("en",)
    if langs not in _EASYOCR_READERS:
        try:
            import easyocr
        except ImportError:
            return None
        _EASYOCR_READERS[langs] = easyocr.Reader(list(langs), gpu=False)
    return _EASYOCR_READERS[langs]


def _easyocr(png_bytes: Union[bytes, Image.Image]) -> Optional[OCRResult]:
    reader = _easyocr_reader()
    if reader is None:
        return None
    import numpy as np

    results = reader.readtext(np.array(_prepare(png_bytes)), detail=1, paragraph=False)
    # Rebuild lines: sort by the top edge, start a new line when a box starts below the last one
    items = sorted(((min(p[1] for p in box), min(p[0] for p in box), text, conf) for box, text, conf in results))
    lines: List[List[Tuple[float, str]]] = []
    last_top = None
    for top, left, text, _conf in items:
        if last_top is None or top - last_top > 12:
            lines.append([])
        lines[-1].append((left, text))
        last_top = top
    text = "\n".join(" ".join(t for _x, t in sorted(line)) for line in lines)
    confs = [float(c) * 100 for _b, _t, c in results]
    return OCRResult(
        text=clean_extracted_text(text).strip(),
        confidence=round(sum(confs) / len(confs), 1) if confs else None,
        words=len(results),
    )


def ocr_png(png_bytes: bytes, engine: str = "default") -> OCRResult:
    """OCR a rendered page or region. `engine='alt'` prefers EasyOCR when installed."""
    return ocr_image(png_bytes, engine=engine)


def ocr_image(image: Union[bytes, Image.Image], lang: Optional[str] = None, engine: str = "default") -> OCRResult:
    """OCR an image (PNG bytes or a Pillow image) with Tesseract languages `lang` (default: the
    run's setting). `engine='alt'` prefers EasyOCR when installed (its languages come from the run)."""
    if engine == "alt":
        result = _easyocr(image)
        if result is not None:
            return result
    return _tesseract(image, lang=lang)


def ocr_figure_text(png_bytes: bytes, min_conf: float = 70.0, min_words: int = 3) -> str:
    """Confident text inside a figure (Tesseract), or '' when there is too little of it."""
    result = _tesseract(png_bytes, min_conf=min_conf, min_side=600)
    if result.error:
        return ""
    # Count real words only (two or more letters or digits), not stray marks read from lines
    real_words = [w for w in result.text.split() if sum(ch.isalnum() for ch in w) >= 2]
    return result.text if len(real_words) >= min_words else ""
