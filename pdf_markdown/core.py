# SPDX-License-Identifier: AGPL-3.0-only
"""
Shared helpers
--------------
Text sanitizing for extracted PDF text, font-corruption detection, Tesseract OCR
discovery, a small standard-library YAML front-matter reader/writer (no PyYAML),
SHA-256 helpers and an optional run log.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# -- 1. Text sanitizing & font-corruption detection ----------------------------
# Illegal ASCII control characters in Markdown/XML (keeps \t, \n and \r)
_CTRL_BULLET_RE = re.compile(r"(?m)^(\s*)\x01\s*")
_CTRL_INLINE_BULLET_RE = re.compile(r"\x01\s*")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Runs of U+FFFD are usually broken table-of-contents dot leaders
_FFFD_LEADER_RE = re.compile(r"\ufffd{3,}")
_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")
_INLINE_CTRL_RE = re.compile(r"(?m)(?<!^)(?<!\s)[\x00-\x08\x0b\x0c\x0e-\x1f\x7f](?=\S)")
INLINE_CTRL_SHARE = 0.03  # control bytes between letters: a font map that fell back to glyph codes
ODD_CHAR_SHARE = 0.3  # unassigned, private-use or noncharacter code points among the letters


def _odd_char(ch: str) -> bool:
    """Unassigned, private-use or noncharacter code points, and the historic scripts of plane 1
    (Linear B to Cuneiform, U+10000-U+1CFFF), where a map shifted out of range lands."""
    import unicodedata

    code = ord(ch)
    return (
        unicodedata.category(ch) in ("Cn", "Co", "Cs")
        or (code & 0xFFFE) == 0xFFFE
        or 0x10000 <= code < 0x1D000
    )
# Invisible characters that are sometimes used as hidden text watermarks.
# Zero-width (non-)joiners are kept: they carry meaning in several scripts and emoji.
_INVISIBLE_RE = re.compile("[\u200b\u2060\ufeff]")
_LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
    "\u00a0": " ",
})

_ACTUALTEXT_CACHE: Dict[Tuple[int, str, int, int], bool] = {}


def _needs_ignore_actualtext(page: Any) -> bool:
    """Detect pages where PyMuPDF 1.27+ silently suppresses real glyphs because
    the PDF structure tree carries malformed empty ``/ActualText ()`` attributes."""
    try:
        import pymupdf
    except Exception:
        return False
    ign = getattr(pymupdf, "TEXT_IGNORE_ACTUALTEXT", 0)
    if not ign:
        return False
    doc = getattr(page, "parent", None)
    doc_name = getattr(doc, "name", "") or ""
    cache_key: Optional[Tuple[int, str, int, int]] = None
    if doc_name:
        cache_key = (id(doc), doc_name, getattr(page, "number", -1), getattr(doc, "page_count", 0))
        cached = _ACTUALTEXT_CACHE.get(cache_key)
        if cached is not None:
            return cached
    try:
        default_len = len((page.get_text("text") or "").strip())
        ign_len = len((page.get_text("text", flags=pymupdf.TEXTFLAGS_TEXT | ign) or "").strip())
        needed = ign_len >= max(default_len + 40, int(default_len * 1.5))
    except Exception:
        needed = False
    if cache_key is not None:
        if len(_ACTUALTEXT_CACHE) >= 2048:
            _ACTUALTEXT_CACHE.clear()
        _ACTUALTEXT_CACHE[cache_key] = needed
    return needed


def actualtext_ignored(page: Any) -> bool:
    """True when `page_text` reads this page with its /ActualText replacement text switched off
    (empty tags hid the drawn text); the note and the JSON record say so."""
    return _needs_ignore_actualtext(page)


def page_text(page: Any, option: str = "text", *, flags: Optional[int] = None, **kwargs: Any) -> Any:
    """Read text from a PyMuPDF page, adding ``TEXT_IGNORE_ACTUALTEXT`` only when
    malformed empty ``/ActualText ()`` structure tags suppress real content."""
    if _needs_ignore_actualtext(page):
        import pymupdf

        ign = getattr(pymupdf, "TEXT_IGNORE_ACTUALTEXT", 0)
        if flags is None:
            defaults = {
                "text": pymupdf.TEXTFLAGS_TEXT,
                "blocks": pymupdf.TEXTFLAGS_BLOCKS,
                "words": pymupdf.TEXTFLAGS_WORDS,
                "dict": pymupdf.TEXTFLAGS_DICT,
                "rawdict": pymupdf.TEXTFLAGS_RAWDICT,
            }
            flags = defaults.get(option, pymupdf.TEXTFLAGS_TEXT)
        flags |= ign
    if flags is None:
        return page.get_text(option, **kwargs)
    return page.get_text(option, flags=flags, **kwargs)


def detect_text_corruption(text: str) -> Dict[str, Any]:
    """Inspect extracted PDF text for CID tokens, replacement characters and raw control bytes."""
    if not text:
        return {
            "cid_count": 0,
            "fffd_leader_chars": 0,
            "fffd_isolated_count": 0,
            "ctrl_count": 0,
            "total_artifacts": 0,
            "garble_ratio": 0.0,
            "odd_count": 0,
            "inline_ctrl_count": 0,
            "needs_ocr_fallback": False,
        }
    cid_count = len(_CID_TOKEN_RE.findall(text))
    leader_matches = _FFFD_LEADER_RE.findall(text)
    fffd_leader_chars = sum(len(m) for m in leader_matches)
    total_fffd = text.count("\ufffd")
    fffd_isolated = max(0, total_fffd - fffd_leader_chars)
    ctrl_count = len(_CTRL_CHARS_RE.findall(text))
    total_artifacts = cid_count + total_fffd + ctrl_count
    # A real font-map failure shows as CID tokens or isolated replacement glyphs (not TOC leaders)
    severe_glyphs = cid_count * 4 + fffd_isolated
    garble_ratio = severe_glyphs / max(len(text), 1)
    # A map that fell back to glyph codes: shifted letters with control bytes as word spaces
    # ("4JUF\x01SFQPSU"), or code points nobody assigned (a map shifted out of range)
    inline_ctrl = len(_INLINE_CTRL_RE.findall(text))
    letters = [ch for ch in text if not ch.isspace()]
    odd = sum(1 for ch in letters if _odd_char(ch))
    return {
        "cid_count": cid_count,
        "fffd_leader_chars": fffd_leader_chars,
        "fffd_isolated_count": fffd_isolated,
        "ctrl_count": ctrl_count,
        "total_artifacts": total_artifacts,
        "garble_ratio": round(garble_ratio, 4),
        "odd_count": odd,
        "inline_ctrl_count": inline_ctrl,
        "needs_ocr_fallback": (cid_count >= 10 and garble_ratio > 0.015) or garble_ratio > 0.04
        or (inline_ctrl >= 10 and inline_ctrl > INLINE_CTRL_SHARE * len(letters))
        or (odd >= 20 and odd > ODD_CHAR_SHARE * len(letters)),
    }


def clean_extracted_text(text: str) -> str:
    """Sanitize PDF text: normalize ligatures, turn \\x01 bullets into list items, strip
    control bytes, collapse broken \\ufffd{3,} TOC leaders, rejoin soft hyphens and drop
    invisible zero-width characters."""
    if not text:
        return ""
    cleaned = text.translate(_LIGATURE_MAP)
    cleaned = _CTRL_BULLET_RE.sub(r"\1- ", cleaned)
    cleaned = _CTRL_INLINE_BULLET_RE.sub("• ", cleaned)
    cleaned = _CTRL_CHARS_RE.sub("", cleaned)
    cleaned = _FFFD_LEADER_RE.sub(" ... ", cleaned)
    # Rejoin soft-hyphenated line wraps while keeping real hyphens intact
    cleaned = re.sub(r"\u00ad\s*\n\s*", "", cleaned)
    cleaned = cleaned.replace("\u00ad", "")
    cleaned = _INVISIBLE_RE.sub("", cleaned)
    # Collapse excessive blank lines
    cleaned = re.sub(r"\n{4,}", "\n\n\n", cleaned)
    return cleaned


# -- 2. Tesseract OCR discovery ------------------------------------------------
_TESSERACT_CONFIGURED: Optional[str] = None
_AVAILABLE_LANGS: Optional[List[str]] = None
_OCR_LANG = "auto"  # English, plus a language found on the page (see scanprep.py)
_WARNED_OCR_LANGS: set = set()


def configure_tesseract() -> Optional[str]:
    """Locate the tesseract binary: $TESSERACT_CMD, PATH, Homebrew/MacPorts and Windows default paths."""
    global _TESSERACT_CONFIGURED
    if _TESSERACT_CONFIGURED is not None:
        return _TESSERACT_CONFIGURED or None

    candidates = [
        os.environ.get("TESSERACT_CMD", ""),
        shutil.which("tesseract") or "",
        "/opt/homebrew/bin/tesseract",
        "/usr/local/bin/tesseract",
        "/opt/local/bin/tesseract",
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    found = ""
    for cand in candidates:
        if cand and Path(cand).is_file():
            found = str(Path(cand))
            break

    _TESSERACT_CONFIGURED = found
    if found:
        try:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = found
        except ImportError:
            pass
    return found or None


def set_ocr_lang(lang: str) -> None:
    """Set the Tesseract language string for this run: 'auto' (default: English plus a language
    found on the page, see `scanprep.py`) or an explicit one such as 'eng' or 'deu+eng'."""
    global _OCR_LANG
    _OCR_LANG = (lang or "auto").strip() or "auto"


def requested_ocr_lang() -> str:
    """The language string set with set_ocr_lang(), before checking what Tesseract has installed."""
    return _OCR_LANG


def installed_ocr_langs() -> List[str]:
    """The Tesseract language data installed on this computer ([] without Tesseract)."""
    if not configure_tesseract():
        return []
    get_ocr_lang("eng")  # fills the list once
    return list(_AVAILABLE_LANGS or [])


def get_ocr_lang(preferred: Optional[str] = None) -> str:
    """Return the preferred Tesseract languages that are installed, else a safe fallback."""
    global _AVAILABLE_LANGS
    wanted_str = preferred or _OCR_LANG
    if wanted_str == "auto":
        wanted_str = "eng"
    tess = configure_tesseract()
    if not tess:
        return "eng"
    if _AVAILABLE_LANGS is None:
        try:
            proc = subprocess.run(
                [tess, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            lines = [ln.strip() for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
            _AVAILABLE_LANGS = [ln for ln in lines if not ln.lower().startswith("list of available")]
        except Exception:
            _AVAILABLE_LANGS = ["eng"]

    wanted = [p for p in wanted_str.split("+") if p]
    usable = [p for p in wanted if p in (_AVAILABLE_LANGS or [])]
    if usable:
        result = "+".join(usable)
    else:
        result = "eng" if "eng" in (_AVAILABLE_LANGS or []) else ((_AVAILABLE_LANGS or ["eng"])[0])
    missing = [p for p in wanted if p not in usable and p != "osd"]
    if missing and wanted_str not in _WARNED_OCR_LANGS:
        # Warn once per language string, not once per page
        _WARNED_OCR_LANGS.add(wanted_str)
        log_event(f"[warn] Tesseract language(s) not installed: {'+'.join(missing)} (using '{result}')")
    return result


# -- 3. Standard-library YAML front matter (no PyYAML dependency) --------------
def parse_frontmatter(markdown_text: str) -> Tuple[Dict[str, Any], str]:
    """Parse simple YAML front matter (scalars and `- item` / `[a, b]` lists)."""
    if not markdown_text.startswith("---"):
        return {}, markdown_text
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)", markdown_text, flags=re.DOTALL)
    if not m:
        return {}, markdown_text
    raw_yaml, body = m.group(1), m.group(2)

    data: Dict[str, Any] = {}
    current_list_key: Optional[str] = None

    def _parse_scalar(val: str) -> Any:
        v = val.strip()
        if not v or v.lower() in ("null", "~", "none"):
            return None
        if v.lower() == "true":
            return True
        if v.lower() == "false":
            return False
        if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
            return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            if not inner:
                return []
            parts = [p.strip() for p in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", inner)]
            return [_parse_scalar(p) for p in parts if p]
        if re.fullmatch(r"-?\d+", v):
            return int(v)
        if re.fullmatch(r"-?\d+\.\d+", v):
            return float(v)
        return v

    for line in raw_yaml.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        list_m = re.match(r"^\s*-\s+(.*)$", line)
        if list_m and current_list_key:
            data.setdefault(current_list_key, []).append(_parse_scalar(list_m.group(1)))
            continue
        kv_m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", line)
        if kv_m:
            key, rest = kv_m.group(1), kv_m.group(2)
            if rest.strip() == "":
                data[key] = []
                current_list_key = key
            else:
                data[key] = _parse_scalar(rest)
                current_list_key = None
    return data, body


def _yaml_quote(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    s = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{s}"'


def dump_frontmatter(meta: Dict[str, Any]) -> str:
    """Serialize a metadata dict into YAML front matter (Obsidian-compatible)."""
    lines = ["---"]
    for key, val in meta.items():
        if val is None:
            continue
        if isinstance(val, list):
            if not val:
                continue
            lines.append(f"{key}:")
            for item in val:
                if item is not None:
                    lines.append(f"  - {_yaml_quote(item)}")
        elif isinstance(val, dict):
            lines.append(f"{key}: {_yaml_quote(json.dumps(val, ensure_ascii=False))}")
        else:
            lines.append(f"{key}: {_yaml_quote(val)}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines)


# -- 4. File helpers -----------------------------------------------------------
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_if_changed(path: Path, content: str) -> bool:
    """Write UTF-8 text (LF line endings) only when the content actually differs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except Exception:
            pass
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    return True


def sanitize_doc_stem(name: str, prefix: str = "") -> str:
    """Turn a PDF file stem into a safe, readable folder and note name. Characters that break
    file names, Obsidian links or Markdown link targets (`( )` included) become `_`."""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f#^\[\]()]', "_", name).strip().strip(".")
    stem = re.sub(r"\s+", "_", stem)
    stem = re.sub(r"_+", "_", stem).strip("_")
    if prefix:
        clean_prefix = re.sub(r"[^A-Za-z0-9_-]", "_", prefix).strip("_")
        if clean_prefix and not stem.lower().startswith(clean_prefix.lower()):
            stem = f"{clean_prefix}_{stem}"
    return stem[:140] or "document"


def cited_line(pages) -> str:
    """'*Cited on page [[#Page 2|2]], [[#Page 5|5]].*' for an item that the text names ('' if none)."""
    if not pages:
        return ""
    return "*Cited on page " + ", ".join(f"[[#Page {p}|{p}]]" for p in pages) + ".*"


# -- 5. Run log ----------------------------------------------------------------
_LOG_FILE: Optional[Path] = None


def set_log_file(path: Optional[Path]) -> None:
    """Also append log lines to `path` (None turns the file log off)."""
    global _LOG_FILE
    _LOG_FILE = path


def log_event(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {message}"
    print(line)
    if _LOG_FILE is None:
        return
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
