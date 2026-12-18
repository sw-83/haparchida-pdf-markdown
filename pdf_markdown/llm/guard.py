# SPDX-License-Identifier: AGPL-3.0-only
"""
Local-only endpoint guard
-------------------------
The converter only talks to an LLM server on this machine (loopback address).
Any other host is refused before a single byte is sent, so document text never
leaves the computer through this tool. Requests also bypass HTTP(S)_PROXY
environment variables, so they cannot be routed through a proxy, and a server
that answers with a redirect is refused.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import urllib.request
from typing import Dict, Optional
from urllib.parse import urlparse


class LocalEndpointError(PermissionError):
    """Raised when an LLM endpoint is not on the local loopback interface."""


def is_loopback_url(url: str) -> bool:
    """True if `url` points to localhost / 127.0.0.0/8 / ::1."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_loopback(url: str) -> None:
    """Fail closed unless `url` is a loopback http(s) endpoint."""
    if not is_loopback_url(url):
        raise LocalEndpointError(
            f"Refused LLM endpoint '{url}': only local loopback servers "
            "(localhost, 127.0.0.1, ::1) are allowed."
        )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A local server that answers with another address could send page text off this computer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LocalEndpointError(f"Refused: the LLM server at '{req.full_url}' answers with a redirect. Give its final address.")


# Opener without proxy handlers: local requests never go through environment proxies, and no redirect is followed.
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def http_get_json(url: str, timeout: float, headers: Optional[Dict[str, str]] = None) -> dict:
    require_loopback(url)
    req = urllib.request.Request(url, headers=dict(headers or {}), method="GET")
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url: str, payload: dict, timeout: float, headers: Optional[Dict[str, str]] = None) -> dict:
    require_loopback(url)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


CLASSIFY_SYSTEM_PROMPT = (
    "You are a document classification assistant. Classify the PDF page into ONE digit:\n"
    "1 = a page with real, selectable text (it may contain pictures, charts or simple diagrams)\n"
    "2 = a scanned page: the text is part of an image\n"
    "3 = a complex technical drawing (building plan, section, CAD or engineering sheet)\n"
    "Respond ONLY with a single digit: 1, 2 or 3."
)


def classify_prompt(text_sample: str, image_count: int, vector_count: int, table_count: int) -> str:
    return (
        f"Page metrics: images={image_count}, vector_paths={vector_count}, tables={table_count}\n"
        f"Text sample (first 500 chars):\n{text_sample[:500]}\n\nClassification (1-3):"
    )


def first_choice_digit(answer: str, allowed: str = "123") -> int | None:
    """The first allowed digit in the model's answer, or None."""
    for char in answer or "":
        if char in allowed:
            return int(char)
    return None


def api_key_headers() -> Dict[str, str]:
    """Authorization header for local servers started with an API key ($PDF_MARKDOWN_LLM_API_KEY)."""
    key = os.environ.get("PDF_MARKDOWN_LLM_API_KEY", "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def data_uri(image: bytes | str) -> str:
    """A data URI for image bytes (PNG or JPEG) or an existing base64 string / data URI."""
    if isinstance(image, str):
        return image if image.startswith("data:") else f"data:image/png;base64,{image}"
    mime = "image/jpeg" if image[:2] == b"\xff\xd8" else "image/png"
    return f"data:{mime};base64,{base64.b64encode(image).decode('ascii')}"
