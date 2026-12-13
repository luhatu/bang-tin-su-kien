"""Step D: Batch multilingual embeddings via Gemini API with startup probe, fallback model, and cache support."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any

from pipeline.store import redact_secrets

try:
    import requests  # type: ignore
except ImportError:  # pragma: no cover
    requests = None


def round_vector(vec: list[float], decimals: int = 4) -> list[float]:
    return [round(float(x), decimals) for x in vec]


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    if requests is not None:
        resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {redact_secrets(resp.text[:300])}")
        return resp.json()
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get_json(url: str, headers: dict[str, str], timeout: int) -> dict[str, Any]:
    if requests is not None:
        resp = requests.get(url, headers=headers, timeout=timeout)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {redact_secrets(resp.text[:300])}")
        return resp.json()
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def probe_embedding_model(
    settings: dict[str, Any],
    api_key: str | None = None,
    probe_fn: Any = None,
) -> tuple[str | None, list[str]]:
    """
    Verify configured embedding model is accessible (via lightweight embedContent probe)
    before running batch embedding; falls back to embedding_fallback if primary is unavailable.
    """
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key:
        return None, ["Missing GEMINI_API_KEY for embedding probe"]

    models_cfg = settings.get("models", {})
    primary = models_cfg.get("embedding", "gemini-embedding-2")
    fallback = models_cfg.get("embedding_fallback", "gemini-embedding-001")
    candidates = [m for m in (primary, fallback) if m]
    base = settings.get("endpoints", {}).get("gemini_base", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    timeout = min(15, int(settings.get("request_timeout_seconds", 15)))
    dims = int(settings.get("embedding_dimensions", 512))

    warnings: list[str] = []
    for idx, model in enumerate(candidates):
        try:
            if probe_fn is not None:
                probe_fn(model)
            else:
                url = f"{base}/models/{model}:embedContent"
                headers = {"Content-Type": "application/json", "x-goog-api-key": key}
                body = {
                    "model": f"models/{model}",
                    "content": {"parts": [{"text": "ping"}]},
                    "outputDimensionality": dims,
                }
                res = _post_json(url, headers, body, timeout)
                vals = res.get("embedding", {}).get("values")
                if not vals:
                    raise RuntimeError("Empty embedding values on startup probe")
            if idx > 0:
                warnings.append(f"Primary embedding model '{primary}' unavailable; switched to fallback '{model}'")
            return model, warnings
        except Exception as exc:
            warnings.append(redact_secrets(f"Embedding probe failed for '{model}': {exc}"))
    return None, warnings


def embed_texts_gemini(
    texts: list[str],
    settings: dict[str, Any],
    api_key: str | None = None,
    model_override: str | None = None,
) -> list[list[float]]:
    """Call Gemini batchEmbedContents REST endpoint with taskType=CLUSTERING and Matryoshka truncation."""
    if not texts:
        return []
    key = (api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")).strip()
    if not key:
        raise RuntimeError("Missing GEMINI_API_KEY for embeddings")

    model = model_override or settings.get("models", {}).get("embedding", "gemini-embedding-2")
    base = settings.get("endpoints", {}).get("gemini_base", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    dims = int(settings.get("embedding_dimensions", 512))
    task_type = settings.get("embedding_task_type", "CLUSTERING")
    batch_size = max(1, int(settings.get("embedding_batch_size", 32)))
    timeout = int(settings.get("llm_timeout_seconds", 45))
    max_retries = int(settings.get("max_retries_per_provider", 2))

    url = f"{base}/models/{model}:batchEmbedContents"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
    }

    all_vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        chunk = texts[start : start + batch_size]
        body = {
            "requests": [
                {
                    "model": f"models/{model}",
                    "content": {"parts": [{"text": t[:2500]}]},
                    "taskType": task_type,
                    "outputDimensionality": dims,
                }
                for t in chunk
            ]
        }
        last_err: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                res = _post_json(url, headers, body, timeout)
                embs = res.get("embeddings") or []
                if len(embs) != len(chunk):
                    raise RuntimeError(f"Expected {len(chunk)} embeddings, got {len(embs)}")
                for item in embs:
                    vals = item.get("values") or []
                    if not vals:
                        raise RuntimeError("Empty embedding vector returned")
                    all_vectors.append(round_vector(vals))
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                if attempt < max_retries:
                    time.sleep(1.5 * (2**attempt))
        if last_err is not None:
            raise RuntimeError(redact_secrets(f"Gemini embedding error ({model}): {last_err}"))

    return all_vectors


def attach_embeddings(
    articles: list[dict[str, Any]],
    seen_articles: dict[str, Any],
    settings: dict[str, Any],
    embed_fn: Any = None,
    model_override: str | None = None,
) -> str:
    """Attach embeddings from cache or Gemini API. Returns clustering_quality: 'semantic' or 'degraded'."""
    if not articles:
        return "semantic"

    to_embed_indices: list[int] = []
    to_embed_texts: list[str] = []

    for idx, art in enumerate(articles):
        cached = seen_articles.get(art["url_hash"])
        if isinstance(cached, dict) and isinstance(cached.get("embedding"), list) and cached["embedding"]:
            art["embedding"] = cached["embedding"]
        else:
            to_embed_indices.append(idx)
            snippet = f"{art['title']}\n{art.get('summary', '')[:600]}".strip()
            to_embed_texts.append(snippet)

    if not to_embed_texts:
        return "semantic"

    fn = embed_fn or (lambda txts, st: embed_texts_gemini(txts, st, model_override=model_override))
    try:
        vectors = fn(to_embed_texts, settings)
        if len(vectors) != len(to_embed_indices):
            raise RuntimeError("Embedding count mismatch")
        for idx, vec in zip(to_embed_indices, vectors):
            articles[idx]["embedding"] = vec
        return "semantic"
    except Exception:
        for idx in to_embed_indices:
            articles[idx]["embedding"] = None
        return "degraded"
