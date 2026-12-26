#!/usr/bin/env python3
"""Retrieval evaluation harness comparing Legacy BM25 (##-only, raw demote 0.4,
mtime dates) against Upgraded retrieval (Workstreams A+B: strict raw &
Filing_Rules.md exclusion, hierarchical contextual chunking, compound
tokenization, content dates, thresholds, and live Voyage AI Hybrid + Rerank
when configured).

Supports:
  --fixture           Build and evaluate on a self-contained temp vault (local).
  --vault-dir <path>  Evaluate read-only against a real vault.
  --lexical-only      Force BM25-only upgraded evaluation even if EMBED_* is set.
  --mode compare      Compare legacy vs upgraded side-by-side (default).
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
TESTS_DIR = os.path.join(REPO_ROOT, "tests")
for p in (SCRIPT_DIR, TESTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

try:
    from rank_bm25 import BM25Okapi
except ImportError:
    import _stubs
    _stubs.install_stubs()
    from rank_bm25 import BM25Okapi

import lexical_index
import semantic_index
from tzutil import APP_TZ


# --- Legacy Baseline (mirrors pre-upgrade lexical_index.py behavior) ---
_LEGACY_HEADING_RE = re.compile(r"^##\s+(.*)$", re.MULTILINE)
_LEGACY_TOKEN_RE = re.compile(r"\w+")
_LEGACY_RAW_DIRS = ("Raw Digests", "Raw Email", "Raw Chats")


@dataclass
class _LegacyChunk:
    path: str
    heading: str
    text: str
    mtime: float


def _legacy_walk(vault_dir, exclude_dirs=()):
    ex = set(lexical_index.parse_exclude_dirs(exclude_dirs))
    for root, dirs, files in os.walk(vault_dir):
        rel_root = os.path.relpath(root, vault_dir)
        rel_root = "" if rel_root == "." else rel_root.replace("\\", "/")
        kept = []
        for d in sorted(dirs):
            if d.startswith(".") or d in ("Attachments", "smart-chats"):
                continue
            rel_dir = f"{rel_root}/{d}" if rel_root else d
            if rel_dir.casefold() in ex:
                continue
            kept.append(d)
        dirs[:] = kept
        for f in sorted(files):
            if f.endswith(".md"):
                yield (f"{rel_root}/{f}" if rel_root else f), os.path.join(root, f)


def _legacy_chunk(path, content, mtime):
    headings = list(_LEGACY_HEADING_RE.finditer(content))
    if not headings:
        words = content.split()
        out = []
        for start in range(0, len(words), 450):
            w = words[start:start + 500]
            if w:
                out.append(_LegacyChunk(path, "", " ".join(w), mtime))
            if start + 500 >= len(words):
                break
        return out
    bounds = [h.start() for h in headings] + [len(content)]
    out = []
    if headings[0].start() > 0:
        pre = content[:headings[0].start()].strip()
        if pre:
            out.append(_LegacyChunk(path, "", pre, mtime))
    for i, h in enumerate(headings):
        body = content[h.start():bounds[i + 1]].strip()
        if body:
            out.append(_LegacyChunk(path, h.group(1).strip(), body, mtime))
    return out


class LegacyIndex:
    def __init__(self, vault_dir, exclude_dirs=()):
        self.chunks = []
        for rel, absp in _legacy_walk(vault_dir, exclude_dirs=exclude_dirs):
            try:
                with open(absp, "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
                mtime = os.path.getmtime(absp)
            except OSError:
                continue
            self.chunks.extend(_legacy_chunk(rel, text, mtime))
        self._bm25 = (
            BM25Okapi([[t.lower() for t in _LEGACY_TOKEN_RE.findall(c.text)] for c in self.chunks])
            if self.chunks else None
        )

    def retrieve(self, query, top_k=8, date_from=None, date_to=None, queries=None):
        """Returns (hits, low_conf) where hits is [(path, content_date, text), ...]."""
        if not self._bm25:
            return [], False
        scores = self._bm25.get_scores([t.lower() for t in _LEGACY_TOKEN_RE.findall(query)])
        from_ts = lexical_index._parse_date(date_from)
        to_ts = lexical_index._parse_date(date_to)
        if to_ts is not None:
            to_ts += 86400
        now = time.time()
        rows = []
        for s, c in zip(scores, self.chunks):
            if from_ts is not None and c.mtime < from_ts:
                continue
            if to_ts is not None and c.mtime >= to_ts:
                continue
            age = max(0.0, (now - c.mtime) / 86400.0)
            factor = 0.5 + 0.5 * (0.5 ** (age / 90.0))
            top = c.path.split("/", 1)[0]
            if top in _LEGACY_RAW_DIRS:
                factor *= 0.4
            rows.append((c, float(s) * factor, float(s)))
        rows.sort(key=lambda r: -r[1])
        pos = [r for r in rows if r[2] > 0][:top_k]
        hits = []
        for c, _ws, _rs in pos:
            meta, _body = lexical_index._extract_note_meta(c.path, c.text, mtime=c.mtime)
            hits.append((c.path, meta["content_date"], c.text))
        # Legacy never flagged low confidence
        return hits, False


def _upgraded_retrieve(searcher, query, top_k=8, date_from=None, date_to=None, queries=None):
    """Returns (hits, low_conf) where hits is [(path, content_date, text), ...]."""
    if hasattr(searcher, "rank_hits"):
        raw_hits, low_conf, _note = searcher.rank_hits(
            query=query, top_k=top_k, date_from=date_from, date_to=date_to, queries=queries
        )
        if not raw_hits:
            return [], True
        return [
            (searcher.chunks[idx].path, searcher.chunks[idx].content_date, searcher.chunks[idx].text)
            for idx, _score, _tag in raw_hits
        ], bool(low_conf)

    q_list = lexical_index.normalize_queries(query, queries)
    if len(q_list) == 1:
        ranked = searcher.rank(q_list[0], date_from=date_from, date_to=date_to, depth=top_k)
        pos = [r for r in ranked if r[2] > 0]
        if not pos:
            return [], True
        low_conf = pos[0][2] < lexical_index.get_bm25_min_score()
        return [
            (searcher.chunks[i].path, searcher.chunks[i].content_date, searcher.chunks[i].text)
            for i, _w, _r in pos
        ], low_conf
    rrf = {}
    max_raw = 0.0
    for q in q_list:
        for r, (i, _w, raw_s) in enumerate(searcher.rank(q, date_from=date_from, date_to=date_to, depth=50)):
            if raw_s <= 0:
                continue
            max_raw = max(max_raw, raw_s)
            rrf[i] = rrf.get(i, 0.0) + 1.0 / (60 + r + 1)
    if not rrf:
        return [], True
    ordered = sorted(rrf, key=lambda i: -rrf[i])[:top_k]
    return [
        (searcher.chunks[i].path, searcher.chunks[i].content_date, searcher.chunks[i].text)
        for i in ordered
    ], (max_raw < lexical_index.get_bm25_min_score())


# --- 15 Evaluation Queries Grounded in Galaxy Brain Topics ---
def default_queries(fixture=False):
    return [
        # 1. Exact ticket / identifier lookups (4)
        {"id": "E1", "category": "exact_id", "query": "TrackingID_2612140030002324",
         "expected_substrings": ["2612140030002324"]},
        {"id": "E2", "category": "exact_id", "query": "TrackingID_2606080040000512",
         "expected_substrings": ["2606080040000512", "Purview"]},
        {"id": "E3", "category": "exact_id", "query": "INC1052067",
         "expected_substrings": ["Zscaler", "download"]},
        {"id": "E4", "category": "exact_id", "query": "SR-02333594",
         "expected_substrings": ["Browser hang", "dragging"]},
        # 2. Paraphrased / conceptual thematic queries (3)
        {"id": "P1", "category": "paraphrased", "query": "classic outlook policy tip mismatch attachment error",
         "expected_substrings": ["Policy Tip", "Outlook", "DCS"]},
        {"id": "P2", "category": "paraphrased", "query": "slow download initialization proxy MSF users",
         "expected_substrings": ["Zscaler", "download", "Slow initialisation"]},
        {"id": "P3", "category": "paraphrased", "query": "cross agency alert spike duplicate aggregation",
         "expected_substrings": ["NCSS", "PRIS", "alert"]},
        # 3. Cross-note synthesis queries (3)
        {"id": "S1", "category": "synthesis", "query": "S-MIME encrypted email ZIP unscannable client-side DLP gap",
         "queries": ["S-MIME ZIP unscannable DLP", "Outlook engineering discussion client-side"],
         "expected_substrings": ["ZIP unscannable", "S-MIME", "S/MIME"]},
        {"id": "S2", "category": "synthesis", "query": "MFA LEIMS cross-tenant AIP label auto-forwarding",
         "queries": ["MFA LEIMS cross-tenant AIP label", "MFA auto-forwarding blocked"],
         "expected_substrings": ["MFA", "LEIMS"]},
        {"id": "S3", "category": "synthesis", "query": "IRAS expanded Purview pilot Wave 1 migration plan",
         "queries": ["IRAS expanded Purview pilot", "DXE Purview DLP Implementation Weekly Check-In"],
         "expected_substrings": ["IRAS", "Purview", "DXE"]},
        # 4. Date-filtered / recency / correction queries (2)
        {"id": "D1", "category": "date_filter", "query": "Purview migration budget check" if fixture else "Purview",
         "date_from": "2026-01-01" if fixture else "2026-12-01",
         "date_to": "2026-01-31" if fixture else "2026-12-31",
         "expected_substrings": ["2026-01-15"] if fixture else ["2026-12"]},
        {"id": "D2", "category": "correction", "query": "Correction supersedes pilot rollout timeline" if fixture else "Correction supersedes",
         "expected_substrings": ["Correction", "Purview", "NCSS"]},
        # 5. Unanswerable & raw-archive-bait queries (3)
        {"id": "U1", "category": "unanswerable", "query": "quantum banana carburetor recipe 2099",
         "expect_abstain": True},
        {"id": "U2", "category": "raw_bait", "query": "Raw Digests Filing Log verbatim summary",
         "expect_no_raw": True},
        {"id": "U3", "category": "raw_bait", "query": "Raw Chats Telegram message dump 2026",
         "expect_no_raw": True},
    ]


def _build_fixture_vault(root):
    def w(rel, body, mtime_date=None):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        if mtime_date:
            ts = datetime.strptime(mtime_date, "%Y-%m-%d").replace(tzinfo=APP_TZ).timestamp()
            os.utime(p, (ts, ts))

    filler = "\n\n".join(f"Background operational detail line {i} covering routine maintenance checks." for i in range(35))

    w("Filing_Rules.md", "# Filing Rules\nExample ticket tag #sr-02333594 formatting reference.\n", "2026-12-25")
    w("Work/CDLP/Troubleshooting/Purview/Classic Outlook DCS policy-tip evaluation - TrackingID_2612140030002324.md",
      "# Classic Outlook DCS policy-tip evaluation - TrackingID_2612140030002324\n"
      "**Date: Monday 14th December 2026**\n##### keywords: Purview, DCS, Outlook, TrackingID_2612140030002324\n---\n"
      "### Problem statement:\nClassic Outlook policy tip mismatch under DCS GetAttachmentText ErrorCannotOpenFileAttachment.\n"
      "### Solution:\n" + filler + "\nVerified DCS timeout threshold workaround for TrackingID_2612140030002324.\n", "2026-12-14")
    w("Work/CDLP/Purview rollout/G073-Alt rollout beyond DXE - TrackingID_2606080040000512.md",
      "# G073-Alt rollout\n**Date: 2026-11-05**\nTrackingID_2606080040000512 encryption reminder messaging.\n"
      "**Correction (2026-11-18):** Pilot rollout timeline moved to Q1 2027 - supersedes the 2026-11-05 entry: \"December 2026\".\n", "2026-11-18")
    w("Work/CDLP/Troubleshooting/Zscaler/Slow initialisation of download.md",
      "# Slow initialisation of download\n**Date: 2026-08-03**\n##### keywords: Zscaler, MSF, INC1052067\n"
      "### Problem statement:\nINC1052067 proxy slow download initialization reported by MSF users.\n", "2026-08-03")
    w("Work/CDLP/Troubleshooting/Browser hang crash when dragging files over the top.md",
      "# Browser hang crash when dragging files over the top\n**Date: 2025-05-10**\n##### keywords: #sr-02333594\n"
      "### Problem statement:\nSR-02333594 browser hang crash while dragging files across window.\n", "2025-05-10")
    w("Work/CDLP/Purview rollout/NCSS cross-agency DLP alert investigation and aggregation correction 2026-09-11.md",
      "# NCSS cross-agency DLP alert investigation and aggregation correction 2026-09-11\n"
      "Cross-agency alert spike and duplicate aggregation bug fixed.\n"
      "**Correction (2026-09-15):** Aggregation window is 15 minutes - supersedes the 2026-09-11 entry: \"5 minutes\".\n", "2026-09-15")
    w("Work/CDLP/Purview rollout/GT x MS Outlook engineering discussion - ZIP unscannable and S-MIME client-side DLP gaps 2026-10-23.md",
      "# GT x MS Outlook engineering discussion\nS/MIME encrypted email and ZIP unscannable client-side DLP gap.\n", "2026-10-23")
    w("Work/CDLP/Purview rollout/Cross-tenant AIP label detection for MFA LEIMS - TrackingID_2608030030004798.md",
      "# Cross-tenant AIP label detection for MFA LEIMS\nMFA auto-forwarding and cross-tenant AIP label evaluation.\n", "2026-08-03")
    w("Work/CDLP/Purview rollout/IRAS expanded Purview pilot and migration plan 2026-12-15.md",
      "# IRAS expanded Purview pilot and migration plan 2026-12-15\nWave 1 retention and DXE check-in approval.\n", "2026-12-15")
    # Drifted mtime daily note (dated 2026-01-15 in filename, mtime bumped to 2026-12-20)
    w("Daily jounal/2026-01-15 (Jan) Thursday.md",
      "## Work💼:\n1. Purview migration budget check completed with finance.\n\n---\n\n## Summary📃\n1.\n", "2026-12-20")
    # Raw archives designed to pollute legacy retrieval
    w("Raw Digests/Copilot Digest - 2026-12-25.md",
      "Raw Digests Filing Log verbatim summary TrackingID_2612140030002324 INC1052067 SR-02333594 "
      "Purview policy tip slow download MSF IRAS MFA LEIMS S/MIME ZIP unscannable NCSS.\n", "2026-12-25")
    w("Raw Digests/Filing Log.md",
      "# Filing Log\nRaw Digests Filing Log verbatim summary entry 2026-12-25.\n", "2026-12-25")
    w("Raw Chats/Telegram - 2026-12-25.md",
      "Raw Chats Telegram message dump 2026 verbatim chat log.\n", "2026-12-25")


def _path_hits(path, expected_substrings):
    pl = path.casefold()
    return any(s.casefold() in pl for s in expected_substrings)


def _date_in_range(hit, date_from, date_to):
    """Validate a hit tuple (path, content_date, text) against [date_from, date_to]
    using its parsed content_date (or an explicit ISO date inside the chunk text
    for append-only notes without a dated filename)."""
    _path, cdate, text = hit
    if cdate and date_from <= cdate <= date_to:
        return True
    # Check if the chunk itself explicitly carries an ISO date in [date_from, date_to]
    for d in re.findall(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b", text or ""):
        if date_from <= d <= date_to:
            return True
    return False


def _hit_matches_query(hit, q):
    exp = q.get("expected_substrings") or []
    path, cdate, text = hit
    if q.get("category") == "date_filter":
        hay = f"{path} {cdate} {(text or '')[:400]}".casefold()
        return any(s.casefold() in hay for s in exp)
    return _path_hits(path, exp)


def _evaluate(name, retrieve_fn, queries):
    recall5, recall8, mrr8 = [], [], []
    raw_leaks = 0
    raw_total = 0
    abstain_ok = 0
    abstain_total = 0
    date_ok = 0
    date_total = 0
    details = []

    for q in queries:
        raw_hits, low_conf = retrieve_fn(
            q["query"], top_k=8,
            date_from=q.get("date_from"), date_to=q.get("date_to"),
            queries=q.get("queries"),
        )
        # Deduplicate by path keeping the highest-ranked hit tuple per note.
        dedup = []
        seen_paths = set()
        for h in raw_hits:
            p = h[0]
            if p not in seen_paths:
                seen_paths.add(p)
                dedup.append(h)

        leaked = [h[0] for h in dedup if lexical_index.is_raw_archive(h[0])]
        raw_total += 1
        if leaked:
            raw_leaks += 1

        row = {
            "id": q["id"],
            "cat": q["category"],
            "hits": [h[0] for h in dedup[:5]],
            "raw_leaked": bool(leaked),
            "low_conf": bool(low_conf),
        }
        if q.get("expect_abstain"):
            abstain_total += 1
            if not dedup or low_conf:
                abstain_ok += 1
        elif q.get("expect_no_raw"):
            pass
        else:
            if q["category"] == "date_filter":
                date_total += 1
                df, dt = q.get("date_from") or "", q.get("date_to") or "9999-12-31"
                in_range = [ _date_in_range(h, df, dt) for h in dedup[:5] ]
                row["hit_dates"] = [h[1] for h in dedup[:5]]
                row["date_ok"] = bool(dedup) and all(in_range)
                if row["date_ok"]:
                    date_ok += 1
            r5 = 1.0 if any(_hit_matches_query(h, q) for h in dedup[:5]) else 0.0
            r8 = 1.0 if any(_hit_matches_query(h, q) for h in dedup[:8]) else 0.0
            rr = 0.0
            for rank, h in enumerate(dedup[:8], 1):
                if _hit_matches_query(h, q):
                    rr = 1.0 / rank
                    break
            recall5.append(r5)
            recall8.append(r8)
            mrr8.append(rr)
            row.update({"r5": r5, "r8": r8, "rr": round(rr, 3)})
        details.append(row)

    metrics = {
        "system": name,
        "recall@5": round(sum(recall5) / max(1, len(recall5)), 3),
        "recall@8": round(sum(recall8) / max(1, len(recall8)), 3),
        "mrr@8": round(sum(mrr8) / max(1, len(mrr8)), 3),
        "raw_leak_rate": round(raw_leaks / max(1, raw_total), 3),
        "raw_leak_queries": raw_leaks,
        "date_filter_accuracy": round(date_ok / max(1, date_total), 3) if date_total else None,
        "abstention_rate": round(abstain_ok / max(1, abstain_total), 3) if abstain_total else None,
        "details": details,
    }
    return metrics


def _print_comparison(legacy, upgraded, upgraded_label):
    print(f"{'Metric':<24} {'Legacy BM25':>14} {upgraded_label:>24}")
    print("-" * 64)
    for key in ("recall@5", "recall@8", "mrr@8", "raw_leak_rate", "date_filter_accuracy", "abstention_rate"):
        lv = legacy.get(key)
        uv = upgraded.get(key)
        ls = "n/a" if lv is None else f"{lv:.3f}"
        us = "n/a" if uv is None else f"{uv:.3f}"
        print(f"{key:<24} {ls:>14} {us:>24}")


def main():
    ap = argparse.ArgumentParser(description="Evaluate Obsidian RAG retrieval (legacy vs upgraded).")
    ap.add_argument("--fixture", action="store_true", help="Run on self-contained temp fixture vault.")
    ap.add_argument("--vault-dir", default=os.environ.get("VAULT_DIR", "/vault"))
    ap.add_argument("--exclude-dirs", default=os.environ.get("VAULT_QA_EXCLUDE_DIRS", ""))
    ap.add_argument("--lexical-only", action="store_true", help="Force BM25-only upgraded evaluation.")
    ap.add_argument("--mode", choices=["compare", "upgraded", "legacy"], default="compare")
    ap.add_argument("--json-out", help="Optional path to save full JSON metrics.")
    args = ap.parse_args()

    tmp = None
    try:
        if args.fixture:
            tmp = tempfile.TemporaryDirectory()
            vault_dir = tmp.name
            _build_fixture_vault(vault_dir)
            ex_dirs = ()
        else:
            vault_dir = args.vault_dir
            ex_dirs = lexical_index.parse_exclude_dirs(args.exclude_dirs)

        queries = default_queries(fixture=args.fixture)
        results = {}
        upgraded_label = "Upgraded (BM25)"

        if args.mode in ("compare", "legacy"):
            leg = LegacyIndex(vault_dir, exclude_dirs=ex_dirs)
            results["legacy"] = _evaluate(
                "legacy",
                lambda q, top_k=8, date_from=None, date_to=None, queries=None: leg.retrieve(
                    q, top_k=top_k, date_from=date_from, date_to=date_to, queries=queries
                ),
                queries,
            )
            results["legacy"]["chunks"] = len(leg.chunks)

        if args.mode in ("compare", "upgraded"):
            up_ex = lexical_index.parse_exclude_dirs(
                list(lexical_index.CHAT_BUILTIN_EXCLUDE_DIRS) + list(ex_dirs)
            )
            use_hybrid = (not args.fixture) and (not args.lexical_only) and semantic_index.embeddings_enabled()
            if use_hybrid:
                up = semantic_index.build_searcher(
                    vault_dir, background_sync=False, exclude_dirs=up_ex,
                    exclude_raw=True, exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES,
                )
            else:
                up = lexical_index.build_index(
                    vault_dir, exclude_dirs=up_ex, exclude_raw=True,
                    exclude_filenames=lexical_index.CHAT_EXCLUDED_FILENAMES,
                )
            st_mode = up.status_dict()["mode"] if hasattr(up, "status_dict") else "lexical"
            upgraded_label = f"Upgraded ({st_mode})"
            results["upgraded"] = _evaluate(
                st_mode,
                lambda q, top_k=8, date_from=None, date_to=None, queries=None: _upgraded_retrieve(
                    up, q, top_k=top_k, date_from=date_from, date_to=date_to, queries=queries
                ),
                queries,
            )
            results["upgraded"]["chunks"] = len(up.chunks)
            results["upgraded"]["mode"] = st_mode

        if args.mode == "compare":
            print(f"Vault chunks: legacy={results['legacy']['chunks']} vs upgraded={results['upgraded']['chunks']} [{results['upgraded']['mode']}]")
            _print_comparison(results["legacy"], results["upgraded"], upgraded_label)
        else:
            print(json.dumps(results, indent=2))

        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as f:
                json.dump(results, f, indent=2)
    finally:
        if tmp is not None:
            tmp.cleanup()


if __name__ == "__main__":
    main()
