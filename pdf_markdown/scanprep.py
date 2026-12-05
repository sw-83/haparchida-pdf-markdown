# SPDX-License-Identifier: AGPL-3.0-only
"""
Preparing pages for OCR
-----------------------
Resolution (scanned pages). The effective resolution is the pixel size of the
page image divided by the size it is shown at, in inches:

  below 150 dpi   not converted: too coarse for reliable OCR (the reason is
                  written and the page image is kept)
  150 to 299 dpi  read by OCR (rendered at 300 dpi) with a low-resolution warning
  300 dpi         recommended; more for print smaller than 8 pt

Orientation and script. Tesseract's orientation and script detection (the
`osd` data, when installed) turns a page scanned sideways or upside down, and
names its script. With the default OCR language (`auto`), a non-Latin script
adds its language pack when it is installed (Hangul `kor`, Japanese `jpn`,
Han `chi_sim`/`chi_tra`, Arabic `ara`, Hebrew `heb`, Cyrillic `rus`, Greek
`ell` and others). For Chinese, Japanese and Korean the vertical pack (`*_vert`)
is tried as well, and the reading with the higher confidence is kept.

Language of Latin-script pages. With `auto`, the first reading is checked for
common words of the installed languages (German, French, Spanish, Italian,
Dutch, Portuguese, Polish, Czech, Swedish, Danish, Finnish). If the page is
clearly in another language than English, it is read again with that pack
added (`eng+deu`) and the better reading is kept. The next pages of the
document start with it. An explicit `--ocr-lang` is used as given.

Deskew. A page tilted by up to 5 degrees is straightened. The angle whose row
profile (the image squeezed to 1 pixel width) shows the strongest contrast
between text lines and gaps wins. This needs Pillow only.

Tiles. A page whose rendering at 300 dpi would be larger than 4,000 px on a
side (posters, plans) is read in tiles of at most 4,000 px. The tiles are cut
at the whitest row or column near each cut and read row by row.
"""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pymupdf
from PIL import Image

from .core import get_ocr_lang, installed_ocr_langs, requested_ocr_lang
from .ocr import OCRResult, ocr_image, tesseract_available

MIN_DPI = 150
GOOD_DPI = 300
OCR_DPI = 300
MAX_TILE_PX = 4000
MAX_SKEW = 5.0
SKEW_STEP = 0.5
SKEW_MIN = 0.5  # smaller tilts are left alone
SKEW_GAIN = 1.1  # the straightened profile must be this much sharper
OSD_MIN_CONFIDENCE = 1.5
LANG_MIN_SHARE = 0.08
LANG_MIN_WORDS = 30  # a reading this long decides the language for the next pages

SCRIPT_PACKS = {
    "Hangul": ["kor"], "Korean": ["kor"], "Japanese": ["jpn"], "Katakana": ["jpn"], "Hiragana": ["jpn"],
    "Han": ["chi_sim"], "HanS": ["chi_sim"], "HanT": ["chi_tra"], "Arabic": ["ara"], "Hebrew": ["heb"],
    "Cyrillic": ["rus"], "Greek": ["ell"], "Devanagari": ["hin"], "Thai": ["tha"], "Armenian": ["hye"],
    "Georgian": ["kat"], "Bengali": ["ben"], "Tamil": ["tam"],
}
CJK = ("kor", "jpn", "chi_sim", "chi_tra")

_STOPWORDS = {
    "eng": "the and of to is that for with are this from was not have will which their be by",
    "deu": "der die das und ist nicht mit von den dem des auf für fur ein eine einer werden wird sich auch oder als bei nach zur zum über uber",
    "fra": "le la les des et est une dans pour pas que qui sur au aux du ce par avec sont",
    "spa": "el los las del y es una en por para con que no se al su como más mas",
    "ita": "il lo gli della delle e è che per non una con sono del al nel come",
    "nld": "de het een en van is dat niet met voor op zijn wordt aan bij ook",
    "por": "o os as da do das dos e é que não nao para com uma em por se",
    "pol": "i w na z się sie nie jest do że ze to o jak dla przez",
    "ces": "a v na se je že ze to s z do pro jako by",
    "swe": "och att det som är ar en på pa för for med av den till inte",
    "dan": "og at det som er en på pa for med af den til ikke",
    "fin": "ja on ei se että etta kun mutta tai joka ovat",
}


def _stopword_sets() -> Dict[str, set]:
    """Each language's common words, without words that two languages share."""
    sets = {lang: set(words.split()) for lang, words in _STOPWORDS.items()}
    counts: Dict[str, int] = {}
    for words in sets.values():
        for w in words:
            counts[w] = counts.get(w, 0) + 1
    return {lang: {w for w in words if counts[w] == 1} for lang, words in sets.items()}


STOPWORDS = _stopword_sets()


@dataclass
class Reading:
    """The OCR of one page, with what was done to the image before."""

    ocr: OCRResult
    lang: str = ""  # the Tesseract languages used
    rotation: int = 0  # degrees the page was turned (clockwise) after orientation detection
    skew: List[float] = field(default_factory=list)  # deskew angle per image (0 = left alone)
    tiles: int = 1
    image: Optional[Image.Image] = None  # the page as read, for pages rendered from vectors in one piece


# -- resolution ------------------------------------------------------------------
def effective_dpi(page: pymupdf.Page) -> Optional[int]:
    """Resolution of the largest image on the page, if it covers at least 30 % of it (a scan)."""
    best, best_area = None, 0.0
    try:
        infos = page.get_image_info()
    except Exception:
        return None
    for info in infos:
        box = pymupdf.Rect(info["bbox"]) & page.rect
        if not box.is_empty and box.get_area() > best_area:
            best, best_area = info, box.get_area()
    if best is None or best_area < 0.3 * page.rect.get_area():
        return None
    shown = pymupdf.Rect(best["bbox"])
    w_in, h_in = max(shown.width, 1e-6) / 72, max(shown.height, 1e-6) / 72
    w_px, h_px = best.get("width", 0), best.get("height", 0)
    if not w_px or not h_px:
        return None
    if abs(w_px / h_px - h_in / w_in) < abs(w_px / h_px - w_in / h_in):
        w_in, h_in = h_in, w_in  # the image is shown turned by 90 degrees
    return int(round(min(w_px / w_in, h_px / h_in)))


# -- deskew --------------------------------------------------------------------
def _profile_score(img: Image.Image, angle: float) -> float:
    turned = img.rotate(angle, resample=Image.NEAREST, fillcolor=0) if angle else img
    rows = list(turned.resize((1, turned.height), Image.BOX).getdata())
    mean = sum(rows) / len(rows)
    return sum((v - mean) ** 2 for v in rows) / len(rows)


def deskew_angle(img: Image.Image) -> float:
    """The angle (degrees, counter-clockwise as in Pillow) that straightens a tilted page; 0 if none."""
    gray = img.convert("L")
    if gray.width > 1000:
        gray = gray.resize((1000, max(1, int(gray.height * 1000 / gray.width))), Image.BILINEAR)
    ink = gray.point(lambda v: 255 if v < 160 else 0)  # text white on black, so turning adds no ink
    base = _profile_score(ink, 0.0)
    steps = int(MAX_SKEW / SKEW_STEP)
    best, best_score = 0.0, base
    for k in range(-steps, steps + 1):
        angle = k * SKEW_STEP
        if angle:
            score = _profile_score(ink, angle)
            if score > best_score:
                best, best_score = angle, score
    if abs(best) < SKEW_MIN or best_score < SKEW_GAIN * base:
        return 0.0
    return best


def straighten(img: Image.Image) -> Tuple[Image.Image, float]:
    angle = deskew_angle(img)
    if not angle:
        return img, 0.0
    return img.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255), angle


# -- tiles ---------------------------------------------------------------------
def _cuts(length: float, n: int, profile: Optional[Sequence[float]], px_per_pt: float) -> List[float]:
    step = length / n
    cuts = [0.0]
    for k in range(1, n):
        target = k * step
        pos = target
        if profile:
            lo = max(0, int((target - 0.05 * step) * px_per_pt))
            hi = min(len(profile) - 1, int((target + 0.05 * step) * px_per_pt))
            if hi > lo:
                pos = max(range(lo, hi + 1), key=lambda i: profile[i]) / px_per_pt
        cuts.append(pos)
    cuts.append(length)
    return cuts


def tile_boxes(rect: pymupdf.Rect, dpi: int, max_px: int, overview: Optional[Image.Image] = None) -> List[pymupdf.Rect]:
    """Tiles of the page that render at `dpi` to at most `max_px` on a side, row by row.
    With an `overview` image of the page, each cut moves to the whitest row or column near it."""
    max_pt = max_px * 72 / dpi
    if rect.width <= max_pt and rect.height <= max_pt:
        return [pymupdf.Rect(rect)]
    nx = math.ceil(rect.width / (0.9 * max_pt))  # 10 % slack for moving a cut to whitespace
    ny = math.ceil(rect.height / (0.9 * max_pt))
    cols = rows = None
    scale = 0.0
    if overview is not None:
        gray = overview.convert("L")
        scale = gray.width / rect.width
        cols = list(gray.resize((gray.width, 1), Image.BOX).getdata())
        rows = list(gray.resize((1, gray.height), Image.BOX).getdata())
    xs = _cuts(rect.width, nx, cols, scale)
    ys = _cuts(rect.height, ny, rows, scale)
    return [pymupdf.Rect(rect.x0 + xs[i], rect.y0 + ys[j], rect.x0 + xs[i + 1], rect.y0 + ys[j + 1])
            for j in range(ny) for i in range(nx)]


# -- orientation, script, language ---------------------------------------------
def script_langs(script: str, installed: Sequence[str]) -> List[str]:
    return [lang for lang in SCRIPT_PACKS.get(script, []) if lang in installed]


def vertical_pack(lang: str, installed: Sequence[str]) -> Optional[str]:
    vert = f"{lang}_vert"
    return vert if lang in CJK and vert in installed else None


def detect_language(text: str, installed: Sequence[str]) -> Optional[str]:
    """An installed Latin-script language other than English that the text is clearly in, else None."""
    tokens = re.findall(r"[^\W\d_]+", (text or "").lower())
    if len(tokens) < 8:
        return None
    share = {lang: sum(1 for t in tokens if t in words) / len(tokens) for lang, words in STOPWORDS.items()}
    candidates = [lang for lang in share if lang != "eng" and lang in installed]
    if not candidates:
        return None
    best = max(candidates, key=lambda lang: share[lang])
    return best if share[best] >= LANG_MIN_SHARE and share[best] > share["eng"] else None


def orientation(img: Image.Image) -> Tuple[int, str]:
    """(degrees to turn clockwise, script) from Tesseract's OSD; (0, "") when unsure or not installed."""
    if not tesseract_available() or "osd" not in installed_ocr_langs():
        return 0, ""
    import pytesseract

    try:
        out = pytesseract.image_to_osd(img)
    except Exception:  # too little text, or no osd data
        return 0, ""
    fields = dict(re.findall(r"^([A-Za-z ]+):\s*(\S+)", out, flags=re.M))
    try:
        rotate = int(fields.get("Rotate", "0"))
        confident = float(fields.get("Orientation confidence", "0")) >= OSD_MIN_CONFIDENCE
        script_ok = float(fields.get("Script confidence", "0")) >= OSD_MIN_CONFIDENCE
    except ValueError:
        return 0, ""
    return (rotate % 360 if confident else 0), (fields.get("Script", "") if script_ok else "")


# -- reading a page ------------------------------------------------------------
def render(page: pymupdf.Page, dpi: int, clip: Optional[pymupdf.Rect] = None) -> Image.Image:
    pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csGRAY)
    return Image.open(io.BytesIO(pix.tobytes("png")))


def _read(images: Sequence[Image.Image], lang: str, engine: str) -> OCRResult:
    parts = [ocr_image(img, lang=lang, engine=engine) for img in images]
    errors = [p.error for p in parts if p.error]
    if errors and len(errors) == len(parts):
        return OCRResult(error=errors[0])
    confs = [(p.confidence, p.words) for p in parts if p.confidence is not None and p.words]
    words = sum(w for _c, w in confs)
    mean = round(sum(c * w for c, w in confs) / words, 1) if words else None
    return OCRResult(text="\n\n".join(p.text for p in parts if p.text), confidence=mean, words=words,
                     items=parts[0].items if len(parts) == 1 else [])


def _better(a: OCRResult, b: OCRResult) -> bool:
    """b is a better reading than a."""
    return bool(b.text) and (b.confidence or 0.0) >= (a.confidence or 0.0)


def read_page(page: pymupdf.Page, engine: str = "default", state: Optional[Dict[str, Any]] = None,
              scanned: bool = True) -> Reading:
    """OCR of a page: orientation, deskew, tiles and language as described in the module text.
    `state` is shared by the pages of one document (the language and script found on earlier pages).
    `scanned=False` is a page rendered from vectors (outlined or garbled text): it is never turned or
    skewed, so orientation detection runs once per document (for the script only) and deskew not at all."""
    state = state if state is not None else {}
    auto = requested_ocr_lang() == "auto"
    installed = installed_ocr_langs()
    base = state.get("lang") or get_ocr_lang()
    tiles = tile_boxes(page.rect, OCR_DPI, MAX_TILE_PX)
    rotation, script = 0, ""
    known_script = None if scanned else state.get("script")
    if len(tiles) == 1:
        images = [render(page, OCR_DPI)]
        if known_script is None:
            rotation, script = orientation(images[0])
        if rotation and scanned:
            images = [images[0].rotate(-rotation, expand=True, fillcolor=255)]
        rotation = rotation if scanned else 0
    else:  # a large sheet: the script from an overview, the tiles cut at whitespace
        overview = render(page, max(36, int(MAX_TILE_PX * 72 / max(page.rect.width, page.rect.height))))
        if known_script is None:
            _turn, script = orientation(overview)
        tiles = tile_boxes(page.rect, OCR_DPI, MAX_TILE_PX, overview)
        images = [render(page, OCR_DPI, clip=t) for t in tiles]
    if known_script is not None:
        script = known_script
    elif not scanned:
        state["script"] = script
    straightened = [straighten(img) for img in images] if scanned else [(img, 0.0) for img in images]
    images = [img for img, _a in straightened]
    skew = [a for _i, a in straightened] if scanned else []
    reading = Reading(OCRResult(), base, rotation, skew, len(tiles), None if scanned or len(images) > 1 else images[0])

    extra = script_langs(script, installed) if auto else []
    lang = "+".join(dict.fromkeys(base.split("+") + extra))
    result = _read(images, lang, engine)
    if extra and extra[0] in CJK:  # Chinese, Japanese, Korean: also try the vertical pack
        vert = vertical_pack(extra[0], installed)
        if vert:
            vertical_lang = "+".join(dict.fromkeys(base.split("+") + [vert]))
            other = _read(images, vertical_lang, engine)
            if _better(result, other) and (other.confidence or 0) > (result.confidence or 0):
                result, lang = other, vertical_lang
    elif auto and "lang" not in state and not result.error:
        found = detect_language(result.text, installed)
        if found and found not in lang.split("+"):
            with_pack = f"{lang}+{found}"
            other = _read(images, with_pack, engine)
            if _better(result, other):
                result, lang = other, with_pack
        if len(result.text.split()) >= LANG_MIN_WORDS:
            state["lang"] = lang  # the next pages start with it
    reading.ocr, reading.lang = result, lang
    return reading
