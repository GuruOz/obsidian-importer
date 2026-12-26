#!/usr/bin/env python3
"""Optional HTTP cross-encoder reranker (primary target: Voyage AI rerank-3).

Off by default when RERANK_MODEL is unset. Re-scores the top-K RRF candidates
before returning snippets to the chat agent. Never raises on API errors or
timeouts: returns None so HybridIndex degrades cleanly back to RRF ordering.

Uses `requests` (already in requirements.txt) — zero new pip dependencies.
"""
import os
import sys

try:
    import requests
except ImportError:  # Allows tests on bare stdlib to inject http_post mocks.
    requests = None

VOYAGE_DEFAULT_BASE_URL = "https://api.voyageai.com/v1"


def _log(msg):
    print(f"[rerank] {msg}", file=sys.stderr, flush=True)


def get_rerank_model():
    return os.environ.get("RERANK_MODEL", "").strip()


def get_rerank_base_url():
    explicit = os.environ.get("RERANK_BASE_URL", "").strip()
    if explicit:
        return explicit
    embed_url = os.environ.get("EMBED_BASE_URL", "").strip()
    if embed_url:
        return embed_url
    if get_rerank_model().lower().startswith("rerank-"):
        return VOYAGE_DEFAULT_BASE_URL
    return ""


def get_rerank_api_key():
    return (
        os.environ.get("RERANK_API_KEY", "").strip()
        or os.environ.get("EMBED_API_KEY", "").strip()
    )


def get_candidates():
    try:
        return max(1, int(os.environ.get("RERANK_CANDIDATES", "25") or "25"))
    except ValueError:
        return 25


def get_min_score():
    try:
        return float(os.environ.get("RERANK_MIN_SCORE", "0.35") or "0.35")
    except ValueError:
        return 0.35


def get_timeout():
    try:
        return max(1.0, float(os.environ.get("RERANK_TIMEOUT", "15") or "15"))
    except ValueError:
        return 15.0


def reranker_enabled():
    return bool(get_rerank_model() and get_rerank_base_url())


def status_dict():
    enabled = reranker_enabled()
    return {
        "enabled": enabled,
        "model": get_rerank_model() if enabled else None,
        "candidates": get_candidates(),
        "min_score": get_min_score(),
    }


def _endpoint_url(base_url):
    u = base_url.rstrip("/")
    if u.endswith("/rerank"):
        return u
    return u + "/rerank"


def _is_voyage(url, model):
    return "voyageai.com" in url.lower() or model.lower().startswith("rerank-")


def _is_cohere(url):
    return "cohere" in url.lower()


def rerank(query, documents, top_k=8, timeout=None, http_post=None):
    """Rerank `documents` against `query`.

    Returns [(original_index, relevance_score), ...] sorted descending,
    `[]` when documents is empty, or `None` on failure/timeout so callers fall
    back to RRF cleanly.
    """
    if not documents:
        return []
    model = get_rerank_model()
    base_url = get_rerank_base_url()
    if not model or not base_url:
        return None
    post = http_post or (requests.post if requests is not None else None)
    if post is None:
        _log("requests not installed; falling back to RRF")
        return None

    url = _endpoint_url(base_url)
    api_key = get_rerank_api_key()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    limit = max(1, min(int(top_k or len(documents)), len(documents)))
    payload = {
        "model": model,
        "query": query,
        "documents": list(documents),
    }
    if _is_cohere(url) and not _is_voyage(url, model):
        payload["top_n"] = limit
        payload["return_documents"] = False
    else:
        # Voyage AI native /v1/rerank schema uses top_k (not top_n) and returns
        # data[].{index, relevance_score}.
        payload["top_k"] = limit
        payload["return_documents"] = False
        payload["truncation"] = True

    req_timeout = get_timeout() if timeout is None else timeout
    try:
        resp = post(url, headers=headers, json=payload, timeout=req_timeout)
        status = getattr(resp, "status_code", 200)
        if status >= 400:
            body_preview = (getattr(resp, "text", "") or "")[:240]
            _log(f"API error HTTP {status}: {body_preview}; falling back to RRF")
            return None
        body = resp.json()
        items = body.get("data")
        if items is None:
            items = body.get("results")
        if not isinstance(items, list):
            _log("malformed rerank response (missing data/results list); falling back to RRF")
            return None
        scored = []
        n = len(documents)
        for item in items:
            if not isinstance(item, dict):
                continue
            idx = int(item["index"])
            score = float(item["relevance_score"])
            if 0 <= idx < n:
                scored.append((idx, score))
        scored.sort(key=lambda pair: -pair[1])
        return scored[:limit]
    except Exception as e:  # noqa: BLE001
        _log(f"failed ({e}); falling back to RRF")
        return None
