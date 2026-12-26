#!/usr/bin/env python3
"""Optional semantic (embedding) search layer over the vault, fused with the BM25
lexical index via RRF and optionally re-scored with a cross-encoder reranker
(scripts/reranker.py).

Supports Voyage AI (`voyage-4-large`, 1024 dims, `input_type="document"` on sync
and `input_type="query"` on search) as well as any OpenAI-compatible embedding
endpoint (Ollama `nomic-embed-text`, OpenAI, OpenRouter). Off by default when
EMBED_BASE_URL / EMBED_MODEL are unset.

Strict isolation: `SemanticIndex.load()` filters out any excluded/raw path in
memory and `SemanticIndex.sync()` purges excluded rows from SQLite, preventing
stale raw-archive vectors from ever leaking into chat search.
"""
import hashlib
import os
import sqlite3
import struct
import sys
import threading
import time

try:
    import requests
except ImportError:  # Allows tests on bare stdlib to inject http_post / client mocks.
    requests = None

import lexical_index
import reranker

EMBED_BASE_URL = os.environ.get("EMBED_BASE_URL", "").strip()
EMBED_MODEL = os.environ.get("EMBED_MODEL", "").strip()
EMBED_API_KEY = os.environ.get("EMBED_API_KEY", "").strip()
SEMANTIC_DB = os.environ.get("SEMANTIC_DB", "/data/semantic_index.db")

_EMBED_BATCH = 64
_EMBED_MAX_BATCH_CHARS = 160_000  # Safe margin under Voyage AI's 120K-token/request cap
_RRF_K = 60                       # Reciprocal Rank Fusion constant
_FUSE_DEPTH = 50                  # How deep each ranked list feeds the fusion
_CHUNK_SCHEMA_V = "v2"
_RETRYABLE_STATUS = frozenset({429, 502, 503, 504})
_MAX_RETRIES = 3
_VACUUM_STALE_THRESHOLD = 100


def get_embed_base_url():
    return os.environ.get("EMBED_BASE_URL", "").strip()


def get_embed_model():
    return os.environ.get("EMBED_MODEL", "").strip()


def get_embed_api_key():
    return os.environ.get("EMBED_API_KEY", "").strip()


def is_voyage_endpoint(base_url=None, model=None):
    url = (get_embed_base_url() if base_url is None else base_url).lower()
    mdl = (get_embed_model() if model is None else model).lower()
    return "voyageai.com" in url or mdl.startswith("voyage-")


def get_embed_dimensions(base_url=None, model=None):
    raw = os.environ.get("EMBED_DIMENSIONS", "").strip()
    if raw:
        try:
            d = int(raw)
            return d if d > 0 else None
        except ValueError:
            pass
    mdl = (get_embed_model() if model is None else model).lower()
    if is_voyage_endpoint(base_url, model) and (mdl.startswith("voyage-4") or mdl.startswith("voyage-3-large")):
        return 1024
    return None


def get_min_score():
    try:
        return float(os.environ.get("SEMANTIC_MIN_SCORE", "0.25") or "0.25")
    except ValueError:
        return 0.25


def get_embed_timeout():
    try:
        return max(1.0, float(os.environ.get("EMBED_TIMEOUT", "30") or "30"))
    except ValueError:
        return 30.0


def embeddings_enabled():
    return bool(get_embed_base_url() and get_embed_model())


def _log(msg):
    print(f"[semantic] {msg}", file=sys.stderr, flush=True)


def _chunk_hash(chunk):
    """Stable identity for a contextualized v2 chunk: schema + path + heading + index_text."""
    h = hashlib.sha1()
    h.update(_CHUNK_SCHEMA_V.encode("utf-8"))
    h.update(b"\x00")
    h.update(chunk.path.encode("utf-8", "ignore"))
    h.update(b"\x00")
    h.update((chunk.heading or "").encode("utf-8", "ignore"))
    h.update(b"\x00")
    h.update((chunk.index_text or chunk.text).encode("utf-8", "ignore"))
    return h.hexdigest()


def _iter_batches(texts, max_items=_EMBED_BATCH, max_chars=_EMBED_MAX_BATCH_CHARS):
    batch = []
    chars = 0
    for text in texts:
        t = text if isinstance(text, str) else str(text)
        tlen = len(t)
        if batch and (len(batch) >= max_items or chars + tlen > max_chars):
            yield batch
            batch = []
            chars = 0
        batch.append(t)
        chars += tlen
    if batch:
        yield batch


def _embeddings_url(base_url):
    u = base_url.rstrip("/")
    if u.endswith("/embeddings"):
        return u
    return u + "/embeddings"


def _post_embeddings_batch(batch, input_type, base_url, model, api_key, dims, http_post=None, timeout=None):
    post = http_post or (requests.post if requests is not None else None)
    if post is None:
        raise RuntimeError("requests is required for HTTP embeddings")

    url = _embeddings_url(base_url)
    headers = {"Content-Type": "application/json"}
    token = api_key or "ollama"
    headers["Authorization"] = f"Bearer {token}"

    payload = {"model": model, "input": batch}
    if is_voyage_endpoint(base_url, model):
        payload["input_type"] = input_type
        payload["truncation"] = True
        if dims is not None:
            payload["output_dimension"] = dims
    elif dims is not None:
        payload["dimensions"] = dims

    req_timeout = get_embed_timeout() if timeout is None else timeout
    last_err = None
    for attempt in range(_MAX_RETRIES + 1):
        try:
            resp = post(url, headers=headers, json=payload, timeout=req_timeout)
            status = getattr(resp, "status_code", 200)
            if status in _RETRYABLE_STATUS and attempt < _MAX_RETRIES:
                backoff = min(8.0, 0.5 * (2 ** attempt))
                _log(f"HTTP {status} from embedding endpoint; retrying in {backoff:.1f}s")
                time.sleep(backoff)
                continue
            if status >= 400:
                detail = (getattr(resp, "text", "") or "")[:240]
                raise RuntimeError(f"Embedding API HTTP {status}: {detail}")
            body = resp.json()
            data = body.get("data")
            if not isinstance(data, list) or len(data) != len(batch):
                raise RuntimeError(
                    f"Embedding API returned {len(data) if isinstance(data, list) else 'invalid'} "
                    f"vector(s) for batch of {len(batch)}"
                )
            ordered = sorted(
                enumerate(data),
                key=lambda pair: pair[1].get("index", pair[0]) if isinstance(pair[1], dict) else pair[0],
            )
            return [item["embedding"] for _, item in ordered]
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < _MAX_RETRIES and any(tok in str(e).lower() for tok in ("timeout", "connection", "temporarily")):
                backoff = min(8.0, 0.5 * (2 ** attempt))
                _log(f"transient embedding error ({e}); retrying in {backoff:.1f}s")
                time.sleep(backoff)
                continue
            raise
    raise RuntimeError(f"Embedding failed after retries: {last_err}")


def embed_texts(texts, input_type="document", client=None, http_post=None, timeout=None):
    """Embed a list of strings -> list of list[float].

    When `client` is passed (OpenAI SDK or mock), delegates via
    `client.embeddings.create(...)` for backward compatibility. Otherwise uses
    direct HTTP POST (`requests`) with full Voyage AI `input_type` and
    `output_dimension` support plus batch char capping and retry/backoff.
    """
    if not texts:
        return []
    base_url = get_embed_base_url()
    model = get_embed_model()
    api_key = get_embed_api_key()
    dims = get_embed_dimensions(base_url, model)
    voyage = is_voyage_endpoint(base_url, model)

    out = []
    for batch in _iter_batches(texts):
        if client is not None:
            kwargs = {"model": model, "input": batch}
            if voyage:
                extra = {"input_type": input_type, "truncation": True}
                if dims is not None:
                    extra["output_dimension"] = dims
                kwargs["extra_body"] = extra
            elif dims is not None:
                kwargs["dimensions"] = dims
            resp = client.embeddings.create(**kwargs)
            items = list(resp.data)
            items.sort(key=lambda d: getattr(d, "index", 0) or 0)
            out.extend([d.embedding for d in items])
        else:
            out.extend(_post_embeddings_batch(
                batch, input_type=input_type, base_url=base_url,
                model=model, api_key=api_key, dims=dims,
                http_post=http_post, timeout=timeout,
            ))
    return out


def _pack(vec):
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack(blob):
    return struct.unpack(f"<{len(blob) // 4}f", blob)


class SemanticIndex:
    """SQLite-backed store of chunk embeddings, with masked cosine search.
    Thread-safe for the single writer (vault-qa) plus concurrent readers."""

    def __init__(self, db_path=None):
        self.db_path = db_path or os.environ.get("SEMANTIC_DB", SEMANTIC_DB)
        self._lock = threading.Lock()
        self.ready = False
        self.syncing = False
        self.last_error = None
        self._hashes = []
        self._paths = []
        self._matrix = None   # np.ndarray (n, dim), L2-normalized
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self._init_db()

    def _connect(self):
        con = sqlite3.connect(self.db_path, check_same_thread=False)
        con.execute("PRAGMA journal_mode=WAL")
        return con

    def _init_db(self):
        with self._connect() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS vecs "
                "(hash TEXT PRIMARY KEY, path TEXT, mtime REAL, vec BLOB)"
            )
            con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")

    def _get_meta(self, con, key):
        row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _target_meta(self):
        base_url = get_embed_base_url()
        model = get_embed_model()
        dims = get_embed_dimensions(base_url, model)
        return model, _CHUNK_SCHEMA_V, ("" if dims is None else str(dims))

    def count(self):
        with self._connect() as con:
            return con.execute("SELECT COUNT(*) FROM vecs").fetchone()[0]

    def excluded_count(self, exclude_dirs=(), exclude_raw=True,
                       exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES):
        with self._connect() as con:
            rows = con.execute("SELECT path FROM vecs").fetchall()
        return sum(
            1 for (p,) in rows
            if lexical_index.is_excluded_path(
                p or "", exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                exclude_filenames=exclude_filenames,
            )
        )

    def needs_sync(self, chunks):
        """True if persisted vectors don't cover this exact chunk set for the
        current model, schema version, and output dimension."""
        model, schema_v, dims_s = self._target_meta()
        want = {_chunk_hash(c) for c in chunks}
        with self._connect() as con:
            if self._get_meta(con, "model") != model:
                return True
            if self._get_meta(con, "schema_v") != schema_v:
                return True
            if (self._get_meta(con, "dimensions") or "") != dims_s:
                return True
            have = {r[0] for r in con.execute("SELECT hash FROM vecs")}
        return want != have

    def prune_excluded(self, exclude_dirs=(), exclude_raw=True,
                       exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES):
        """Delete any persisted rows whose path matches canonical exclusions."""
        with self._lock:
            with self._connect() as con:
                rows = con.execute("SELECT hash, path FROM vecs").fetchall()
                bad = [
                    (h,) for h, p in rows
                    if lexical_index.is_excluded_path(
                        p or "", exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                        exclude_filenames=exclude_filenames,
                    )
                ]
                if bad:
                    con.executemany("DELETE FROM vecs WHERE hash=?", bad)
                    con.commit()
                    if len(bad) > _VACUUM_STALE_THRESHOLD:
                        con.execute("VACUUM")
                return len(bad)

    def sync(self, chunks, client=None, http_post=None, exclude_dirs=(), exclude_raw=True,
             exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES):
        """Bring the DB in line with `chunks`: embed missing ones with
        input_type='document', drop stale and excluded rows. Wipes and rebuilds
        if model, schema_v, or dimensions changed."""
        model, schema_v, dims_s = self._target_meta()
        with self._lock:
            self.syncing = True
            self.last_error = None
            try:
                by_hash = {}
                for c in chunks:
                    if lexical_index.is_excluded_path(
                        c.path, exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                        exclude_filenames=exclude_filenames,
                    ):
                        continue
                    by_hash.setdefault(_chunk_hash(c), c)
                with self._connect() as con:
                    meta_changed = (
                        self._get_meta(con, "model") != model
                        or self._get_meta(con, "schema_v") != schema_v
                        or (self._get_meta(con, "dimensions") or "") != dims_s
                    )
                    if meta_changed:
                        con.execute("DELETE FROM vecs")
                        con.execute("INSERT OR REPLACE INTO meta VALUES ('model', ?)", (model,))
                        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema_v', ?)", (schema_v,))
                        con.execute("INSERT OR REPLACE INTO meta VALUES ('dimensions', ?)", (dims_s,))
                        _log(f"index metadata set to model={model!r} schema={schema_v} dims={dims_s or 'default'}; rebuilding")
                    rows = con.execute("SELECT hash, path FROM vecs").fetchall()
                    have = {h for h, _p in rows}
                    want = set(by_hash)
                    excluded_hashes = {
                        h for h, p in rows
                        if lexical_index.is_excluded_path(
                            p or "", exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                            exclude_filenames=exclude_filenames,
                        )
                    }
                    stale = (have - want) | excluded_hashes
                    missing = [h for h in by_hash if h not in have]
                    if stale:
                        con.executemany("DELETE FROM vecs WHERE hash=?", [(h,) for h in stale])
                    if missing:
                        _log(f"embedding {len(missing)} new/changed chunk(s)...")
                        for batch_h in _iter_batches(missing, max_items=_EMBED_BATCH, max_chars=10**9):
                            texts = [by_hash[h].index_text or by_hash[h].text for h in batch_h]
                            vecs = embed_texts(texts, input_type="document", client=client, http_post=http_post)
                            con.executemany(
                                "INSERT OR REPLACE INTO vecs VALUES (?,?,?,?)",
                                [(h, by_hash[h].path, by_hash[h].mtime, _pack(v))
                                 for h, v in zip(batch_h, vecs)],
                            )
                            con.commit()
                    con.commit()
                    if len(stale) > _VACUUM_STALE_THRESHOLD:
                        try:
                            con.execute("VACUUM")
                        except Exception as ve:  # noqa: BLE001
                            _log(f"vacuum skipped: {ve}")
                _log(f"sync complete ({len(want)} chunks indexed, {len(missing)} embedded, {len(stale)} pruned)")
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)
                _log(f"sync failed ({e}); semantic search stays on whatever was cached")
                return
            finally:
                self.syncing = False
        self.load(exclude_dirs=exclude_dirs, exclude_raw=exclude_raw, exclude_filenames=exclude_filenames)

    def load(self, exclude_dirs=(), exclude_raw=True,
             exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES):
        """Load vectors into an L2-normalized matrix, filtering out any excluded
        or raw-archive path in memory so stale rows can never leak before sync."""
        try:
            import numpy as np
            with self._connect() as con:
                rows = con.execute("SELECT hash, path, vec FROM vecs").fetchall()
            kept = [
                (h, p, v) for h, p, v in rows
                if not lexical_index.is_excluded_path(
                    p or "", exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                    exclude_filenames=exclude_filenames,
                )
            ]
            if not kept:
                self._hashes, self._paths, self._matrix, self.ready = [], [], None, False
                return
            hashes = [r[0] for r in kept]
            paths = [r[1] for r in kept]
            mat = np.array([_unpack(r[2]) for r in kept], dtype=np.float32)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            self._hashes = hashes
            self._paths = paths
            self._matrix = mat / norms
            self.ready = True
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)
            _log(f"load failed ({e})")
            self._hashes, self._paths, self._matrix, self.ready = [], [], None, False

    def rank(self, query, client=None, depth=_FUSE_DEPTH, allowed_hashes=None,
             min_score=None, http_post=None):
        """Return [(hash, cosine_score), ...] best-first for `query`.

        Applies `allowed_hashes` mask *before* top-K selection (fixes the old
        filter-after-topK bug) and drops hits below `min_score` (cosine floor).
        Embeds query with `input_type="query"`.
        """
        if not self.ready or self._matrix is None:
            return []
        floor = get_min_score() if min_score is None else min_score
        try:
            import numpy as np
            qv = embed_texts([query], input_type="query", client=client, http_post=http_post)[0]
            q = np.array(qv, dtype=np.float32)
            n = float(np.linalg.norm(q))
            if n == 0:
                return []
            sims = self._matrix @ (q / n)
            if allowed_hashes is not None:
                mask = np.array([h in allowed_hashes for h in self._hashes], dtype=bool)
                if not mask.any():
                    return []
                sims = np.where(mask, sims, -np.inf)
                valid_count = int(mask.sum())
            else:
                valid_count = len(self._hashes)
            k = min(max(1, depth), valid_count)
            idx = np.argpartition(-sims, k - 1)[:k]
            idx = idx[np.argsort(-sims[idx])]
            out = []
            for i in idx:
                score = float(sims[i])
                if score == float("-inf") or score < floor:
                    continue
                out.append((self._hashes[i], score))
            return out
        except Exception as e:  # noqa: BLE001
            _log(f"query embedding failed ({e}); falling back to lexical only")
            return []


class HybridIndex:
    """Drop-in for LexicalIndex (exposes .chunks, .search, .status_dict) that
    fuses BM25 and semantic rankings via Reciprocal Rank Fusion and optionally
    reranks top candidates with Voyage AI rerank-3."""

    def __init__(self, lex, sem):
        self.lex = lex
        self.sem = sem
        self.chunks = lex.chunks
        self._hash_to_idx = {_chunk_hash(c): i for i, c in enumerate(lex.chunks)}

    def status_dict(self):
        rr_status = reranker.status_dict()
        sem_ready = bool(self.sem.ready)
        if sem_ready and rr_status["enabled"]:
            mode = "hybrid+rerank"
        elif sem_ready:
            mode = "hybrid"
        elif rr_status["enabled"]:
            mode = "lexical+rerank"
        else:
            mode = "lexical"
        return {
            "mode": mode,
            "chunks": len(self.chunks),
            "embeddings": {
                "enabled": embeddings_enabled(),
                "model": get_embed_model() or None,
                "dimensions": get_embed_dimensions(),
                "indexed": len(self.sem._hashes),
                "ready": sem_ready,
                "syncing": bool(getattr(self.sem, "syncing", False)),
                "min_score": get_min_score(),
            },
            "reranker": rr_status,
        }

    def rank_hits(self, query="", top_k=8, path_prefix=None, tag=None, date_from=None,
                  date_to=None, queries=None, rerank_fn=None):
        """Run hybrid RRF (+ optional reranker) and return (hits, low_conf, header_note).
        `hits` is [(chunk_idx, score_label, tag_label), ...]. Shared by search() and eval_rag.py."""
        q_list = lexical_index.normalize_queries(query, queries)
        if not q_list:
            return [], True, "No relevant chunks found (empty query)."
        primary_query = q_list[0]
        k = max(1, int(top_k or 8))
        has_filter = bool(path_prefix or tag or date_from or date_to)

        allowed = self.lex.filter_mask(
            path_prefix=path_prefix, tag=tag, date_from=date_from, date_to=date_to
        )
        allowed_hashes = None
        if allowed is not None:
            allowed_hashes = {_chunk_hash(self.chunks[i]) for i in allowed}
            if not allowed_hashes:
                return [], True, "No relevant chunks found matching the given filter."

        found_by = {}
        rrf = {}
        max_bm25 = 0.0
        any_sem = False

        def add(idx, rank, label):
            if allowed is not None and idx not in allowed:
                return
            rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (_RRF_K + rank + 1)
            found_by.setdefault(idx, set()).add(label)

        for q in q_list:
            lex_order = self.lex.rank(
                q, path_prefix=path_prefix, tag=tag,
                date_from=date_from, date_to=date_to, depth=_FUSE_DEPTH,
            )
            for rank, (idx, _w, raw_s) in enumerate(lex_order):
                if raw_s <= 0:
                    continue
                if raw_s > max_bm25:
                    max_bm25 = raw_s
                add(idx, rank, "lexical")

            sem_hits = self.sem.rank(q, depth=_FUSE_DEPTH, allowed_hashes=allowed_hashes)
            if sem_hits:
                any_sem = True
                for rank, (h, _score) in enumerate(sem_hits):
                    idx = self._hash_to_idx.get(h)
                    if idx is not None:
                        add(idx, rank, "semantic")

        if not rrf:
            note = " matching the given filter" if has_filter else ""
            return [], True, f"No relevant chunks found{note}."

        cand_k = max(k, reranker.get_candidates())
        cand_idxs = sorted(rrf, key=lambda i: -rrf[i])[:cand_k]

        rr_call = rerank_fn if rerank_fn is not None else (
            reranker.rerank if reranker.reranker_enabled() else None
        )
        if rr_call is not None and cand_idxs:
            docs = [self.chunks[i].index_text or self.chunks[i].text for i in cand_idxs]
            reranked = rr_call(primary_query, docs, top_k=k)
            if reranked is not None:
                min_rr = reranker.get_min_score()
                passing = [(cand_idxs[pos], score) for pos, score in reranked if score >= min_rr]
                if passing:
                    hits = [
                        (idx, f"{score:.3f}", f"rerank/{'+'.join(sorted(found_by[idx]))}")
                        for idx, score in passing[:k]
                    ]
                    return hits, False, ""
                # All candidates fell below reranker threshold: surface top-3 clearly flagged.
                weak = [(cand_idxs[pos], score) for pos, score in reranked[:min(3, k)]]
                header_note = (
                    f"[LOW CONFIDENCE: all candidates scored below rerank threshold {min_rr:.2f}; "
                    "do not extrapolate or invent facts. Try alternate queries/grep_search, or "
                    "report not found.]"
                )
                hits = [
                    (idx, f"{score:.3f} (below relevance threshold)", "+".join(sorted(found_by[idx])))
                    for idx, score in weak
                ]
                return hits, True, header_note
            # Reranker failed/timed out -> clean fallback to RRF
            tag_suffix = "+rerank-fallback"
        else:
            tag_suffix = ""

        top_idxs = cand_idxs[:k]
        low_conf = (not any_sem and max_bm25 < lexical_index.get_bm25_min_score())
        header_note = (
            "[LOW CONFIDENCE: no chunks exceeded relevance threshold; "
            "do not extrapolate without verifying via read_file or alternate queries.]"
            if low_conf else ""
        )
        hits = [
            (idx, f"{rrf[idx]:.4f}", "+".join(sorted(found_by[idx])) + tag_suffix)
            for idx in top_idxs
        ]
        return hits, low_conf, header_note

    def search(self, query="", top_k=8, path_prefix=None, tag=None, date_from=None,
               date_to=None, queries=None, rerank_fn=None):
        try:
            hits, _low_conf, header_note = self.rank_hits(
                query=query, top_k=top_k, path_prefix=path_prefix, tag=tag,
                date_from=date_from, date_to=date_to, queries=queries, rerank_fn=rerank_fn,
            )
            if not hits:
                return header_note
            return self.lex.format_hits(hits, header_note=header_note)
        except Exception as e:  # noqa: BLE001
            try:
                return self.lex.search(
                    query, top_k=top_k, path_prefix=path_prefix, tag=tag,
                    date_from=date_from, date_to=date_to, queries=queries,
                )
            except Exception:
                return f"Error in search_relevant: {e}"


def build_searcher(vault_dir, background_sync=True, exclude_dirs=(), exclude_raw=True,
                   exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES):
    """Build the search index for chat: LexicalIndex, wrapped in HybridIndex
    when embeddings are configured (Voyage AI or OpenAI-compatible)."""
    lex = lexical_index.build_index(
        vault_dir, exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
        exclude_filenames=exclude_filenames,
    )
    if not embeddings_enabled():
        return lex
    try:
        sem = SemanticIndex()
        if sem.needs_sync(lex.chunks):
            if background_sync:
                sem.load(exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                         exclude_filenames=exclude_filenames)
                threading.Thread(
                    target=sem.sync,
                    args=(lex.chunks,),
                    kwargs={
                        "exclude_dirs": exclude_dirs,
                        "exclude_raw": exclude_raw,
                        "exclude_filenames": exclude_filenames,
                    },
                    daemon=True,
                ).start()
            else:
                sem.sync(lex.chunks, exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                         exclude_filenames=exclude_filenames)
        else:
            sem.load(exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
                     exclude_filenames=exclude_filenames)
        return HybridIndex(lex, sem)
    except Exception as e:  # noqa: BLE001
        _log(f"semantic layer unavailable, using lexical only: {e}")
        return lex


def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Manage the semantic embedding index.")
    ap.add_argument("--sync", action="store_true", help="Embed/refresh the vault (blocking).")
    ap.add_argument("--prune", action="store_true", help="Delete excluded/raw rows from SQLite.")
    ap.add_argument("--status", action="store_true", help="Show index status.")
    ap.add_argument("--vault-dir", default=os.environ.get("VAULT_DIR", "/vault"))
    args = ap.parse_args()

    exclude_dirs = lexical_index.parse_exclude_dirs(
        list(lexical_index.CHAT_BUILTIN_EXCLUDE_DIRS)
        + list(lexical_index.parse_exclude_dirs(os.environ.get("VAULT_QA_EXCLUDE_DIRS", "")))
    )
    ex_files = lexical_index.CHAT_EXCLUDED_FILENAMES
    sem = SemanticIndex()
    if args.prune:
        removed = sem.prune_excluded(exclude_dirs=exclude_dirs, exclude_raw=True, exclude_filenames=ex_files)
        print(f"Pruned {removed} excluded/raw vector row(s) from {sem.db_path}.")
    if args.sync:
        if not embeddings_enabled():
            print("Embeddings are not configured (set EMBED_BASE_URL and EMBED_MODEL).")
            return
        lex = lexical_index.build_index(
            args.vault_dir, exclude_dirs=exclude_dirs, exclude_raw=True, exclude_filenames=ex_files
        )
        print(f"Syncing {len(lex.chunks)} chunks against {sem.db_path} "
              f"(model {get_embed_model()}, dims {get_embed_dimensions() or 'default'})...")
        sem.sync(lex.chunks, exclude_dirs=exclude_dirs, exclude_raw=True, exclude_filenames=ex_files)
    sem.load(exclude_dirs=exclude_dirs, exclude_raw=True, exclude_filenames=ex_files)
    total = sem.count()
    excl = sem.excluded_count(exclude_dirs=exclude_dirs, exclude_raw=True, exclude_filenames=ex_files)
    print(f"Semantic index: {total} vector(s) ({excl} excluded/raw), "
          f"ready={sem.ready}, db={sem.db_path}, reranker={reranker.status_dict()}")


if __name__ == "__main__":
    _cli()
