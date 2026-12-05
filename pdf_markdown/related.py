# SPDX-License-Identifier: AGPL-3.0-only
"""
Related documents (optional, local embeddings)
----------------------------------------------
With `--related`, the folder layer also links documents with similar content.
The first 20 text chunks of each document (`<slug>.chunks.jsonl`) are embedded
by a local embedding server, the document vector is their mean, and two
documents whose vectors have a cosine similarity of 0.80 or more (`--related-min`)
get a `related` link. Each document keeps at most its 5 closest links. The right
bar depends on the model: some models score every pair of documents on one
subject above 0.80, so raise it when nearly every document is linked.

Servers (`--embed`, loopback addresses only, like the LLM back ends):
  lmstudio  LM Studio, http://127.0.0.1:1234/v1, `/v1/embeddings`
  ollama    Ollama, http://127.0.0.1:11434, `/api/embed`
  openai    any OpenAI-compatible local server, `--embed-url` required

Without `--embed-model` the first model whose name contains "embed" is used.
Document vectors are cached in `_library/.vectors.json` by model and by the
hash of the document's chunks, so unchanged documents are never embedded
again. When the server cannot be reached, the related links are skipped and
the rest of the folder layer is written as usual. Nothing leaves the machine.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .llm.guard import api_key_headers, http_get_json, http_post_json, require_loopback

EMBED_BACKENDS = ("lmstudio", "ollama", "openai")
DEFAULT_URLS = {"lmstudio": "http://127.0.0.1:1234/v1", "ollama": "http://127.0.0.1:11434", "openai": ""}
RELATED_MIN = 0.80
RELATED_MAX = 5
CHUNKS_PER_DOC = 20
BATCH = 16
VECTOR_CACHE = ".vectors.json"
TIMEOUT = 120.0


class EmbeddingError(RuntimeError):
    """The embedding server could not be used (not reachable, no model, a bad answer)."""


class Embedder:
    def __init__(self, backend: str, base_url: Optional[str] = None, model: Optional[str] = None):
        if backend not in EMBED_BACKENDS:
            raise ValueError(f"Unknown --embed '{backend}' (choose from {', '.join(EMBED_BACKENDS)})")
        url = (base_url or DEFAULT_URLS[backend]).rstrip("/")
        if not url:
            raise ValueError("--embed openai needs --embed-url (for example http://127.0.0.1:8080/v1)")
        require_loopback(url)  # fails closed before any request
        self.backend, self.base_url, self._model = backend, url, model or None
        self._headers = api_key_headers()

    @property
    def model(self) -> str:
        if self._model is None:
            self._model = self._pick_model()
        return self._model

    def _pick_model(self) -> str:
        try:
            if self.backend == "ollama":
                names = [m.get("name", "") for m in http_get_json(f"{self.base_url}/api/tags", 5.0, self._headers).get("models", [])]
            else:
                names = [m.get("id", "") for m in http_get_json(f"{self.base_url}/models", 5.0, self._headers).get("data", [])]
        except Exception as exc:  # not reachable
            raise EmbeddingError(f"embedding server not reachable at {self.base_url} ({type(exc).__name__})") from exc
        found = next((n for n in names if "embed" in n.lower()), None)
        if not found:
            raise EmbeddingError(f"no embedding model at {self.base_url}; load one or pass --embed-model")
        return found

    def embed(self, texts: Sequence[str]) -> List[List[float]]:
        out: List[List[float]] = []
        for start in range(0, len(texts), BATCH):
            part = list(texts[start:start + BATCH])
            try:
                if self.backend == "ollama":
                    data = http_post_json(f"{self.base_url}/api/embed", {"model": self.model, "input": part}, TIMEOUT, self._headers)
                    vectors = data.get("embeddings") or []
                else:
                    data = http_post_json(f"{self.base_url}/embeddings", {"model": self.model, "input": part}, TIMEOUT, self._headers)
                    vectors = [d["embedding"] for d in sorted(data.get("data") or [], key=lambda d: d.get("index", 0))]
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError(f"embedding request failed at {self.base_url} ({type(exc).__name__})") from exc
            if len(vectors) != len(part):
                raise EmbeddingError("the embedding server returned a wrong number of vectors")
            out.extend([float(x) for x in v] for v in vectors)
        return out


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _mean(vectors: Sequence[Sequence[float]]) -> List[float]:
    n = len(vectors)
    return [sum(v[i] for v in vectors) / n for i in range(len(vectors[0]))]


def _text_chunks(out_dir: Path, slug: str) -> List[str]:
    path = out_dir / slug / f"{slug}.chunks.jsonl"
    texts: List[str] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                chunk = json.loads(line)
                if chunk.get("kind") == "text" and chunk.get("text", "").strip():
                    texts.append(chunk["text"])
                if len(texts) >= CHUNKS_PER_DOC:
                    break
    except (OSError, ValueError):
        return []
    return texts


def document_vectors(out_dir: Path, slugs: Sequence[str], embedder: Embedder, cache_path: Path) -> Dict[str, List[float]]:
    """The vector of each document (mean of its first text chunks), from the cache when unchanged."""
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    model = embedder.model
    entries: Dict[str, Any] = cache.get(model, {}) if isinstance(cache.get(model), dict) else {}
    vectors: Dict[str, List[float]] = {}
    kept: Dict[str, Any] = {}
    for slug in slugs:
        texts = _text_chunks(out_dir, slug)
        if not texts:
            continue
        key = hashlib.sha256("\n\x00".join(texts).encode("utf-8")).hexdigest()
        hit = entries.get(slug)
        if isinstance(hit, dict) and hit.get("hash") == key and hit.get("vector"):
            vector = hit["vector"]
        else:
            vector = [round(x, 6) for x in _mean(embedder.embed(texts))]
        vectors[slug] = vector
        kept[slug] = {"hash": key, "vector": vector}
    cache[model] = kept
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    return vectors


def related_edges(vectors: Dict[str, Sequence[float]], model: str, min_sim: float = RELATED_MIN,
                  max_per_doc: int = RELATED_MAX) -> List[Any]:
    """'related' links between documents with similar vectors: the closest pairs first, each
    document in at most `max_per_doc` links. The order of the input does not matter."""
    from .library import Edge

    slugs = sorted(vectors)
    pairs = []
    for i, a in enumerate(slugs):
        for b in slugs[i + 1:]:
            sim = _cosine(vectors[a], vectors[b])
            if sim >= min_sim:
                pairs.append((-round(sim, 6), a, b))
    count: Dict[str, int] = {}
    edges = []
    for neg, a, b in sorted(pairs):
        if count.get(a, 0) >= max_per_doc or count.get(b, 0) >= max_per_doc:
            continue
        count[a], count[b] = count.get(a, 0) + 1, count.get(b, 0) + 1
        edges.append(Edge(a, b, "related", f"cosine {-neg:.2f} ({model})"))
    return edges
