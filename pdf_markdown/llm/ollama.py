# SPDX-License-Identifier: AGPL-3.0-only
"""
Ollama handler
--------------
Talks only to a loopback Ollama server (default http://127.0.0.1:11434) and offers
the same interface as the LM Studio handler.
"""

from __future__ import annotations

import urllib.error
from typing import List, Optional, Set

from .guard import (
    CLASSIFY_SYSTEM_PROMPT,
    LocalEndpointError,
    api_key_headers,
    classify_prompt,
    data_uri,
    first_choice_digit,
    http_get_json,
    http_post_json,
    require_loopback,
)

DEFAULT_URL = "http://127.0.0.1:11434"

PREFERRED_MODELS = {
    "classify": ("qwen2.5:7b", "qwen2.5:14b", "llama3.1:8b", "gemma3:12b"),
    "refine": ("qwen2.5:14b", "qwen2.5:7b", "llama3.1:8b", "gemma3:12b"),
    "vision": ("qwen2.5vl:7b", "qwen3-vl:8b", "llava:13b", "llava:7b", "minicpm-v", "moondream", "gemma3:12b"),
}


class LLMHandler:
    name = "Ollama"

    def __init__(self, base_url: str = DEFAULT_URL, model: Optional[str] = None, timeout: float = 300.0):
        self.base_url = base_url.rstrip("/")
        self.model_override = model or None
        self.timeout = timeout
        require_loopback(self.base_url)
        self._headers = api_key_headers()
        self._checked = False
        self._available = False
        self._installed_models: List[str] = []
        self._no_image_models: Set[str] = set()  # models that refused an image request

    def check_server(self, force: bool = False) -> bool:
        if self._checked and not force:
            return self._available
        self._checked = True
        try:
            models = [
                m.get("name", "")
                for m in http_get_json(f"{self.base_url}/api/tags", timeout=2.5, headers=self._headers).get("models", [])
                if m.get("name") and "embed" not in m.get("name", "").lower()
            ]
            self._installed_models = models
            self._available = len(models) > 0
            return self._available
        except LocalEndpointError:
            raise
        except Exception:
            pass
        self._available = False
        return False

    def select_model(self, task: str = "refine") -> Optional[str]:
        if self.model_override:
            return self.model_override
        if not self.check_server():
            return None
        prefs = PREFERRED_MODELS.get(task, PREFERRED_MODELS["refine"])
        for pref in prefs:
            for inst in self._installed_models:
                if inst == pref or inst.startswith(pref.split(":")[0]):
                    return inst
        if task == "vision":
            for inst in self._installed_models:
                if any(v in inst.lower() for v in ("vl", "llava", "moondream", "vision", "gemma3")):
                    return inst
            return None
        return self._installed_models[0] if self._installed_models else None

    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task: str = "refine",
        images: Optional[List[bytes | str]] = None,
    ) -> Optional[str]:
        if not self.check_server():
            return None

        effective_task = "vision" if images else task
        model = self.select_model(effective_task)
        if not model or (images and model in self._no_image_models):
            return None

        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.1 if effective_task == "classify" else 0.2,
                "num_ctx": 8192,
            },
        }
        if system_prompt:
            payload["system"] = system_prompt
        if images:
            # Ollama takes plain base64 strings
            payload["images"] = [data_uri(img).split(",", 1)[1] for img in images]

        try:
            data = http_post_json(f"{self.base_url}/api/generate", payload, timeout=self.timeout, headers=self._headers)
            return (data.get("response") or "").strip()
        except LocalEndpointError:
            raise
        except Exception as exc:
            if images and isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500:
                # The model does not take images: ask once, then use text-only requests
                self._no_image_models.add(model)
                print(f"  [LLM] {model} does not accept images; OCR pages are corrected from their text.")
            else:
                print(f"  [LLM warning] Ollama ({model}) request failed: {type(exc).__name__}")
        return None

    def classify_text_and_layout(
        self,
        text_sample: str,
        image_count: int,
        vector_count: int,
        table_count: int = 0,
    ) -> Optional[int]:
        res = self.generate(
            classify_prompt(text_sample, image_count, vector_count, table_count),
            system_prompt=CLASSIFY_SYSTEM_PROMPT,
            task="classify",
        )
        return first_choice_digit(res) if res else None
