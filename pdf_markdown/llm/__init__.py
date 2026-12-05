# SPDX-License-Identifier: AGPL-3.0-only
"""Optional local LLM back ends: LM Studio, Ollama and any OpenAI-compatible local server
(llama.cpp server, vLLM, LocalAI, Jan, GPT4All). Loopback servers only."""

from __future__ import annotations

import os
from typing import Optional

from .guard import LocalEndpointError, is_loopback_url, require_loopback

BACKENDS = ("off", "lmstudio", "ollama", "openai")


def get_llm_handler(backend: str, base_url: Optional[str] = None, model: Optional[str] = None):
    """Create the handler for `backend` ('lmstudio', 'ollama' or 'openai'); None for 'off'.

    The URL and model fall back to $PDF_MARKDOWN_LLM_URL / $PDF_MARKDOWN_LLM_MODEL,
    then to the back end's default local port ('openai' has none: the URL is
    required). Raises LocalEndpointError for any non-loopback URL and ValueError
    for a missing URL.
    """
    if backend in (None, "", "off"):
        return None
    url = base_url or os.environ.get("PDF_MARKDOWN_LLM_URL") or None
    model = model or os.environ.get("PDF_MARKDOWN_LLM_MODEL") or None
    if backend == "lmstudio":
        from .lmstudio import DEFAULT_URL, LLMHandler
    elif backend == "ollama":
        from .ollama import DEFAULT_URL, LLMHandler
    elif backend == "openai":
        from .openai_compat import DEFAULT_URL, LLMHandler
    else:
        raise ValueError(f"Unknown LLM back end '{backend}' (choose from {', '.join(BACKENDS)})")
    return LLMHandler(base_url=url or DEFAULT_URL, model=model)


__all__ = ["BACKENDS", "LocalEndpointError", "get_llm_handler", "is_loopback_url", "require_loopback"]
