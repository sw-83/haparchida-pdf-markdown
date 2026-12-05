# SPDX-License-Identifier: AGPL-3.0-only
"""
Generic OpenAI-compatible local server
--------------------------------------
For local servers that offer `/v1/models` and `/v1/chat/completions`, such as
the llama.cpp server, vLLM, LocalAI, Jan and GPT4All. The URL is required
(`--llm openai --llm-url http://127.0.0.1:8080/v1`) and must be a loopback
address. A server started with an API key gets it from
`$PDF_MARKDOWN_LLM_API_KEY`; the key is sent only to that local server and is
never written or logged.

Images go as OpenAI `image_url` data URIs. Whether a model reads images is
guessed from its name; with `--llm-model` the given model is used for all tasks,
and a text-only model that rejects an image request simply returns nothing (OCR
pages are then corrected from their text alone). The model is picked from the
server's `/v1/models` list; a server that lists models it has not loaded (LM Studio
with just-in-time loading) could start loading one, so use `--llm lmstudio` there,
or set `--llm-model`.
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

DEFAULT_URL = ""  # no default: the port differs from server to server

# Models a server may list that cannot chat (embeddings, speech, image generation)
NON_CHAT_KEYWORDS = ("embed", "rerank", "whisper", "tts", "diffusion", "vae", "unet", "text_encoder", "safety_checker")
VISION_KEYWORDS = (
    "vl", "vision", "llava", "pixtral", "moondream", "minicpm-v", "gemma-3", "gemma3", "qwen2.5-vl",
    "qwen3-vl", "internvl", "smolvlm", "granite-vision", "mistral-small-3",
)


class LLMHandler:
    name = "OpenAI-compatible server"

    def __init__(self, base_url: str, model: Optional[str] = None, timeout: float = 300.0):
        if not base_url:
            raise ValueError("--llm openai needs --llm-url (for example http://127.0.0.1:8080/v1)")
        self.base_url = base_url.rstrip("/")
        self.model_override = model or None
        self.timeout = timeout
        # Fail closed before any request: the endpoint must be local loopback
        require_loopback(self.base_url)
        self._headers = api_key_headers()
        self._checked = False
        self._available = False
        self._loaded_models: List[str] = []
        # Known only when the server says which models read images; None means "decide by name"
        self._vision_models: Optional[List[str]] = None
        # Models that answered an image request with a client error (text-only models)
        self._no_image_models: Set[str] = set()

    # -- discovery ---------------------------------------------------------------
    def _list_models(self) -> List[str]:
        data = http_get_json(f"{self.base_url}/models", timeout=2.5, headers=self._headers).get("data", [])
        return [
            m["id"] for m in data
            if isinstance(m, dict) and m.get("id") and not any(k in m["id"].lower() for k in NON_CHAT_KEYWORDS)
        ]

    def check_server(self, force: bool = False) -> bool:
        """True if the local server answers and offers at least one chat model."""
        if self._checked and not force:
            return self._available
        self._checked = True
        try:
            self._loaded_models = self._list_models()
            self._available = bool(self._loaded_models)
        except LocalEndpointError:
            raise
        except Exception:
            self._available = False
        return self._available

    def select_model(self, task: str = "refine") -> Optional[str]:
        """Pick a model for `classify`, `refine` or `vision`."""
        if self.model_override:
            return self.model_override
        if not self.check_server():
            return None
        if task == "vision":
            if self._vision_models is not None:
                return self._vision_models[0] if self._vision_models else None
            for model_id in self._loaded_models:
                if any(k in model_id.lower() for k in VISION_KEYWORDS):
                    return model_id
            return None  # text-only models reject image content
        for model_id in self._loaded_models:
            if not any(k in model_id.lower() for k in ("llava", "moondream")):
                return model_id
        return self._loaded_models[0] if self._loaded_models else None

    # -- requests ----------------------------------------------------------------
    def generate(
        self,
        prompt: str,
        system_prompt: str = "",
        task: str = "refine",
        images: Optional[List[bytes | str]] = None,
    ) -> Optional[str]:
        """One request to /chat/completions. Returns None if the server or a suitable model is missing."""
        if not self.check_server():
            return None
        effective_task = "vision" if images else task
        model_id = self.select_model(effective_task)
        if not model_id or (images and model_id in self._no_image_models):
            return None

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if images:
            parts = [{"type": "text", "text": prompt}]
            parts += [{"type": "image_url", "image_url": {"url": data_uri(img)}} for img in images]
            messages.append({"role": "user", "content": parts})
        else:
            messages.append({"role": "user", "content": prompt})

        payload = {
            "model": model_id,
            "messages": messages,
            "temperature": 0.1 if effective_task == "classify" else 0.2,
            "max_tokens": 120 if effective_task == "classify" else 4096,
            "stream": False,
        }
        try:
            data = http_post_json(f"{self.base_url}/chat/completions", payload, timeout=self.timeout, headers=self._headers)
            choices = data.get("choices", [])
            if choices:
                return (choices[0].get("message", {}).get("content") or "").strip()
        except LocalEndpointError:
            raise
        except Exception as exc:
            if images and isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500:
                # The model does not take images: ask once, then use text-only requests
                self._no_image_models.add(model_id)
                print(f"  [LLM] {model_id} does not accept images; OCR pages are corrected from their text.")
            else:
                print(f"  [LLM warning] {self.name} ({model_id}) request failed: {type(exc).__name__}")
        return None

    def classify_text_and_layout(self, text_sample: str, image_count: int, vector_count: int, table_count: int = 0) -> Optional[int]:
        """Tie-breaker for grey-zone pages: 1 text page, 2 scanned page, 3 technical drawing (or None)."""
        res = self.generate(
            classify_prompt(text_sample, image_count, vector_count, table_count),
            system_prompt=CLASSIFY_SYSTEM_PROMPT,
            task="classify",
        )
        return first_choice_digit(res) if res else None
