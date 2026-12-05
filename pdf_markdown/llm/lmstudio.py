# SPDX-License-Identifier: AGPL-3.0-only
"""
LM Studio handler
-----------------
LM Studio offers the OpenAI-compatible API (default http://127.0.0.1:1234/v1),
so requests work as in `openai_compat`. The difference is model discovery:
`/v1/models` lists every downloaded model, loaded or not, and picking an
unloaded one makes LM Studio load it on demand (possibly a very large model).
LM Studio's native `/api/v0/models` tells which models are loaded and which
read images, so it is used first.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from .guard import LocalEndpointError, http_get_json
from .openai_compat import LLMHandler as OpenAICompatHandler

DEFAULT_URL = "http://127.0.0.1:1234/v1"


class LLMHandler(OpenAICompatHandler):
    name = "LM Studio"

    def __init__(self, base_url: str = DEFAULT_URL, model: Optional[str] = None, timeout: float = 300.0):
        super().__init__(base_url or DEFAULT_URL, model=model, timeout=timeout)

    def _native_loaded_models(self) -> Optional[List[Tuple[str, str]]]:
        """Loaded chat/vision models from LM Studio's native API as (id, type), or None if unavailable."""
        root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        try:
            data = http_get_json(f"{root}/api/v0/models", timeout=2.5, headers=self._headers).get("data", [])
        except LocalEndpointError:
            raise
        except Exception:
            return None
        if not isinstance(data, list) or not any(isinstance(m, dict) and "state" in m for m in data):
            return None
        return [
            (m["id"], m.get("type", ""))
            for m in data
            if isinstance(m, dict) and m.get("id") and m.get("state") == "loaded" and m.get("type") in ("llm", "vlm")
        ]

    def check_server(self, force: bool = False) -> bool:
        """True if LM Studio answers and has at least one chat or vision model loaded."""
        if self._checked and not force:
            return self._available
        self._checked = True
        try:
            native = self._native_loaded_models()
            if native is not None:
                self._loaded_models = [mid for mid, _ in native]
                self._vision_models = [mid for mid, mtype in native if mtype == "vlm"]
            else:  # older LM Studio: fall back to /v1/models and model names
                self._loaded_models = self._list_models()
                self._vision_models = None
            self._available = bool(self._loaded_models)
        except LocalEndpointError:
            raise
        except Exception:
            self._available = False
        return self._available
