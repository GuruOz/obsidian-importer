#!/usr/bin/env python3
"""Non-destructive Obsidian vault defragmentation audit & approved-plan runner.

Complements the nightly 24h stitch pass (run-stitch.sh) with an on-demand
whole-vault structural audit. Defaults strictly to READ-ONLY dry-run mode:
writes `report.json` and `report.md` to `--output-dir` and never touches the
vault unless BOTH `--apply` and `--plan <reviewed_plan.json>` are passed with
explicit `"approved": true` items.

Usage:
    # Read-only dry-run audit:
    python3 scripts/defrag_vault.py --vault-dir /vault --output-dir data/staging/defrag --dry-run

    # Execute only explicitly approved actions (takes full rsync backup first):
    python3 scripts/defrag_vault.py --vault-dir /vault --apply --plan data/staging/defrag/report.json \
        --backup-dir /work/backups --lock-file /work/ingest.lock --chown 1000:1000
"""
import argparse
import difflib
import fcntl
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import lexical_index
from tzutil import now_local

_WIKILINK_RE = re.compile(r"\[\[([^\]|#^]+)((?:[#^][^\]|]*)?(?:\|[^\]]*)?)\]\]")
_MDLINK_RE = re.compile(r"(\[[^\]]*\]\()([^)#?]+\.md)([^)]*\))")
_DATE_SUFFIX_RE = re.compile(r"[\s\-_]+(?:20\d{2}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)$")
_ANNUAL_YEAR_RE = re.compile(r"\b(20\d{2})\b")
_BARE_DATE_RE = re.compile(r"^\d{1,4}[\-/ ]\d{1,2}[\-/ ]\d{1,4}$")
_MONTH_WORDS = frozenset({
    "jan", "january", "feb", "february", "mar", "march", "apr", "april",
    "may", "jun", "june", "jul", "july", "aug", "august", "sep", "sept",
    "september", "oct", "october", "nov", "november", "dec", "december",
})
_CONTRACT_DATE_RE = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\d{1,2}\b", re.I)
_OPPOSITE_TERMS = [
    ("expired", "renewed"), ("open", "closed"), ("buy", "sell"),
    ("put", "call"), ("trial", "production"), ("outbound", "inbound"),
    ("e3", "business"), ("defender", "purview"), ("copilot", "teams"),
]
_TICKET_RE = re.compile(
    r"\b(?:CS\d{5,}|INC\d{5,}|CRQ\d{5,}|SR[-_ ]?\d{5,}|TrackingID[_ ]?\d{10,})\b",
    re.IGNORECASE,
)
_ATTACHMENT_EXT_RE = re.compile(r"\.[A-Za-z0-9]{2,5}$")

_OVERLAPPING_FOLDERS = [
    ("Food and Cooking", "Hobbies/Food and Cooking"),
    ("Other/Traveling", "Travel"),
]

_ROOT_ALLOWLIST = {"filing_rules.md", "readme.md", "index.md", "home.md"}

_ROOT_DEST_RULES = [
    (re.compile(r"\b(ibkr|qqq|nvda|msft|googl|qld|option|shares|trade|put|call|invoice|subscription|tax|bank)\b", re.I), "Finance/Investing"),
    (re.compile(r"\b(privacy policy|dpa|openrouter|terms of service|license)\b", re.I), "Other"),
    (re.compile(r"\b(haircut|appointment|dentist|clinic|salon|tennis|booking)\b", re.I), "Other"),
    (re.compile(r"\b(flight|hotel|itinerary|visa|trip)\b", re.I), "Travel"),
    (re.compile(r"\b(purview|dlp|epo|trellix|zscaler|trackingid|inc\d+|crq\d+)\b", re.I), "Work"),
]


def _norm_title(s):
    s = re.sub(r"[ _\-]+", " ", str(s or "").casefold())
    s = re.sub(r"[^\w ]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _base_title(rel_path):
    base = os.path.basename(rel_path)
    return base[:-3] if base.endswith(".md") else base


def _is_daily_or_weekly(rel_path):
    top = rel_path.split("/", 1)[0].casefold()
    return top in ("daily jounal", "weekly")


def _suggest_root_dest(rel_path, content):
    probe = f"{_base_title(rel_path)} {content[:400]}"
    for pattern, dest in _ROOT_DEST_RULES:
        if pattern.search(probe):
            # Avoid routing non-investing invoices straight into Investing.
            if dest == "Finance/Investing" and re.search(r"\binvoice\b", probe, re.I) and not re.search(r"\b(ibkr|qqq|option|shares|trade)\b", probe, re.I):
                return "Finance"
            return dest
    return "Other"


def _suggest_canonical_series_title(folder, stem, notes):
    clean_stem = stem.strip(" -_")
    # Title-case only if fully lowercase; otherwise preserve note stem casing from first note.
    sample = _DATE_SUFFIX_RE.sub("", _base_title(notes[0])).strip(" -_")
    base = sample if sample else clean_stem
    title = f"{base} log.md"
    return f"{folder}/{title}" if folder else title


def _read_note(abs_path):
    try:
        with open(abs_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except OSError:
        return ""


def _token_jaccard(text_a, text_b):
    ta = set(lexical_index._tokenize(text_a[:3000]))
    tb = set(lexical_index._tokenize(text_b[:3000]))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _optional_note_embeddings(semantic_db, valid_paths):
    """Load average L2-normalized note vectors from an existing SQLite vector DB."""
    if not semantic_db or not os.path.isfile(semantic_db):
        return {}
    try:
        import numpy as np
        con = sqlite3.connect(semantic_db)
        rows = con.execute("SELECT path, vec FROM vecs").fetchall()
        con.close()
    except Exception:
        return {}
    valid_set = set(valid_paths)
    by_path = defaultdict(list)
    for path, blob in rows:
        if path in valid_set and blob:
            vec = struct.unpack(f"<{len(blob) // 4}f", blob)
            by_path[path].append(vec)
    out = {}
    for p, vecs in by_path.items():
        mat = np.array(vecs, dtype=np.float32)
        mean = mat.mean(axis=0)
        norm = float(np.linalg.norm(mean))
        if norm > 0:
            out[p] = mean / norm
    return out


def _links_between(text_a, title_b, text_b, title_a):
    la = f"[[{title_b.lower()}" in text_a.lower()
    lb = f"[[{title_a.lower()}" in text_b.lower()
    return la, lb


def scan_vault(vault_dir, exclude_dirs=(), use_embeddings=False, semantic_db=None):
    """Read-only structural scan returning a structured report dict."""
    exclude = lexical_index.parse_exclude_dirs(
        list(lexical_index.CHAT_BUILTIN_EXCLUDE_DIRS) + list(lexical_index.parse_exclude_dirs(exclude_dirs))
    )
    files = list(lexical_index.walk_vault_md(vault_dir, exclude_dirs=exclude, exclude_raw=True))
    notes = {}
    word_counts = {}
    for rel, absp in files:
        text = _read_note(absp)
        notes[rel] = text
        word_counts[rel] = len(text.split())

    non_daily = sorted(r for r in notes if not _is_daily_or_weekly(r))
    by_base = defaultdict(list)
    by_rel_lower = {}
    norm_title_map = defaultdict(set)
    for rel in notes:
        base = _base_title(rel)
        by_base[base.casefold()].append(rel)
        by_rel_lower[rel.casefold()] = rel
        norm_title_map[_norm_title(base)].add(base)

    # Helper: reject fuzzy pairs that represent distinct events/tickers/months/statuses.
    def _distinct_entity_pair(t1, t2):
        toks1 = re.findall(r"[A-Za-z0-9]+", t1)
        toks2 = re.findall(r"[A-Za-z0-9]+", t2)
        s1_low = {w.casefold() for w in toks1}
        s2_low = {w.casefold() for w in toks2}
        diff1 = s1_low - s2_low
        diff2 = s2_low - s1_low
        # Different months (e.g. "July 2026" vs "June 2026")
        if (diff1 & _MONTH_WORDS) and (diff2 & _MONTH_WORDS):
            return True
        # Different option expiry tags (e.g. "Jul17" vs "Aug07")
        c1 = {w.casefold() for w in _CONTRACT_DATE_RE.findall(t1)}
        c2 = {w.casefold() for w in _CONTRACT_DATE_RE.findall(t2)}
        if c1 and c2 and c1 != c2:
            return True
        # Opposite lifecycle/product words (e.g. "expired" vs "renewed")
        for a, b in _OPPOSITE_TERMS:
            if (a in diff1 and b in diff2) or (b in diff1 and a in diff2):
                return True
        # Different uppercase tickers / alphanumeric rule IDs (e.g. MSFT vs QLD, G071 vs G072)
        def _codes(toks, diff_set):
            return {
                w for w in toks
                if w.casefold() in diff_set and (
                    (w.isupper() and 2 <= len(w) <= 6 and w.isalpha())
                    or (any(ch.isdigit() for ch in w) and any(ch.isalpha() for ch in w) and len(w) <= 10)
                )
            }
        if _codes(toks1, diff1) and _codes(toks2, diff2):
            return True
        return False

    # Link graph across clean notes.
    inbound = Counter()
    outbound = Counter()
    dangling = defaultdict(list)
    for rel, text in notes.items():
        if rel.casefold() in _ROOT_ALLOWLIST:
            continue
        seen = set()
        for m in _WIKILINK_RE.finditer(text):
            raw = m.group(1).strip()
            if not raw or raw.casefold() in seen:
                continue
            if _ATTACHMENT_EXT_RE.search(raw) and not raw.casefold().endswith(".md"):
                continue
            seen.add(raw.casefold())
            outbound[rel] += 1
            base = raw.split("/")[-1]
            target_key = base[:-3].casefold() if base.casefold().endswith(".md") else base.casefold()
            rel_key = raw.casefold() if raw.casefold().endswith(".md") else (raw + ".md").casefold()
            if target_key in by_base:
                for tgt in by_base[target_key]:
                    inbound[tgt] += 1
            elif rel_key in by_rel_lower:
                inbound[by_rel_lower[rel_key]] += 1
            else:
                dangling[raw].append(rel)

    actions = []
    next_id = [1]

    def _add(kind, proposed_action, sources, target, evidence, extra=None):
        item = {
            "id": f"D{next_id[0]:04d}",
            "kind": kind,
            "approved": False,
            "proposed_action": proposed_action,
            "sources": list(sources),
            "target": target,
            "evidence": evidence,
        }
        if extra:
            item.update(extra)
        next_id[0] += 1
        actions.append(item)

    # 1. Recurring date-suffixed note series
    series_members = set()
    by_folder = defaultdict(list)
    for r in non_daily:
        by_folder[os.path.dirname(r)].append(r)

    date_series = defaultdict(list)
    for folder, items in by_folder.items():
        for r in items:
            base = _base_title(r)
            stem = _DATE_SUFFIX_RE.sub("", base).strip(" -_")
            if stem != base and len(stem) >= 8:
                date_series[(folder, stem.casefold())].append(r)

    for (folder, stem), paths in sorted(date_series.items()):
        if len(paths) < 2:
            continue
        paths = sorted(paths)
        target = _suggest_canonical_series_title(folder, stem, paths)
        series_members.update(paths)
        _add(
            "recurring_series",
            "merge",
            paths,
            target,
            f"{len(paths)} date-suffixed notes share stem '{stem}' in '{folder or '(root)'}'.",
        )

    # 2. Near-duplicate titles & casing/separator collisions (+ optional embeddings)
    seen_pairs = set()
    for folder, items in sorted(by_folder.items()):
        # Exact case/separator collisions regardless of folder size.
        norm_buckets = defaultdict(list)
        for r in items:
            norm_buckets[_norm_title(_base_title(r))].append(r)
        for ntitle, group in norm_buckets.items():
            if len(group) > 1:
                group = sorted(group)
                keep = group[0]
                for dup in group[1:]:
                    seen_pairs.add((keep, dup))
                    _add(
                        "near_duplicates",
                        "merge",
                        [dup],
                        keep,
                        f"Normalized title collision ('{ntitle}') inside '{folder or '(root)'}'.",
                        {"subtype": "collision", "similarity": 1.0},
                    )
        # Fuzzy same-folder pairs (skip pairs already grouped in the same recurring_series
        # and skip distinct annual years like "ICT November 2026" vs "ICT November 2027").
        if len(items) <= 250:
            for i in range(len(items)):
                r1 = items[i]
                b1 = _base_title(r1)
                s1 = _DATE_SUFFIX_RE.sub("", b1).strip(" -_").casefold()
                y1 = set(_ANNUAL_YEAR_RE.findall(b1))
                for j in range(i + 1, len(items)):
                    r2 = items[j]
                    if (r1, r2) in seen_pairs or (r2, r1) in seen_pairs:
                        continue
                    if r1 in series_members and r2 in series_members:
                        b2 = _base_title(r2)
                        s2 = _DATE_SUFFIX_RE.sub("", b2).strip(" -_").casefold()
                        if s1 == s2:
                            continue
                    b2 = _base_title(r2)
                    if abs(len(b1) - len(b2)) > max(len(b1), len(b2)) * 0.4:
                        continue
                    y2 = set(_ANNUAL_YEAR_RE.findall(b2))
                    if y1 and y2 and y1 != y2:
                        continue
                    if _distinct_entity_pair(b1, b2):
                        continue
                    ratio = difflib.SequenceMatcher(None, b1.casefold(), b2.casefold()).ratio()
                    if ratio < 0.85:
                        continue
                    jacc = _token_jaccard(notes[r1], notes[r2])
                    if (ratio < 0.94 and jacc < 0.35) or jacc < 0.25:
                        continue
                    seen_pairs.add((r1, r2))
                    keep, merge_src = sorted([r1, r2], key=lambda p: (-word_counts[p], p))
                    _add(
                        "near_duplicates",
                        "merge",
                        [merge_src],
                        keep,
                        f"Title similarity {ratio:.2f}, body Jaccard {jacc:.2f} in '{folder or '(root)'}'.",
                        {"subtype": "fuzzy_title", "similarity": round(ratio, 3), "body_jaccard": round(jacc, 3)},
                    )

    if use_embeddings:
        embs = _optional_note_embeddings(semantic_db, non_daily)
        if embs:
            import numpy as np
            emb_paths = sorted(embs)
            mat = np.stack([embs[p] for p in emb_paths])
            sims = mat @ mat.T
            n = len(emb_paths)
            emb_hits = 0
            for i in range(n):
                for j in range(i + 1, n):
                    if sims[i, j] < 0.88:
                        continue
                    r1, r2 = emb_paths[i], emb_paths[j]
                    if (r1, r2) in seen_pairs or (r2, r1) in seen_pairs:
                        continue
                    seen_pairs.add((r1, r2))
                    keep, merge_src = sorted([r1, r2], key=lambda p: (-word_counts[p], p))
                    _add(
                        "near_duplicates",
                        "merge",
                        [merge_src],
                        keep,
                        f"Embedding cosine similarity {float(sims[i, j]):.3f}.",
                        {"subtype": "embedding", "similarity": round(float(sims[i, j]), 3)},
                    )
                    emb_hits += 1
                    if emb_hits >= 50:
                        break
                if emb_hits >= 50:
                    break

    # 3. Multi-note ticket/identifier clusters missing cross-links
    ticket_notes = defaultdict(set)
    for r in non_daily:
        if r.casefold() in _ROOT_ALLOWLIST:
            continue
        for tk in set(_TICKET_RE.findall(r + "\n" + notes[r])):
            norm_tk = re.sub(r"[\s_\-]+", "", tk.upper())
            ticket_notes[norm_tk].add(r)

    for norm_tk, paths_set in sorted(ticket_notes.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(paths_set) < 2:
            continue
        paths = sorted(paths_set)
        # Anchor cross-links on the longest/richest note in the cluster (or most-inbound hub).
        hub = sorted(paths, key=lambda p: (-inbound[p], -word_counts[p], p))[0]
        hub_title = _base_title(hub)
        unlinked = []
        for p in paths:
            if p == hub:
                continue
            p_title = _base_title(p)
            a_to_b, b_to_a = _links_between(notes[hub], p_title, notes[p], hub_title)
            if not (a_to_b and b_to_a):
                unlinked.append(p)
        if unlinked:
            _add(
                "ticket_clusters",
                "crosslink",
                unlinked[:10],
                hub,
                f"Identifier {norm_tk} spans {len(paths)} topic notes; {len(unlinked)} lack reciprocal link to hub.",
                {"identifier": norm_tk, "cluster_size": len(paths)},
            )

    # 4. Misplaced root-level stray notes & overlapping folders
    for r in sorted(notes):
        if "/" not in r and r.casefold() not in _ROOT_ALLOWLIST:
            dest_dir = _suggest_root_dest(r, notes[r])
            _add(
                "misplaced_notes",
                "move",
                [r],
                f"{dest_dir}/{os.path.basename(r)}",
                f"Stray note at vault root; suggested folder '{dest_dir}/'.",
                {"subtype": "root_stray"},
            )

    for src_dir, dst_dir in _OVERLAPPING_FOLDERS:
        src_prefix = src_dir.casefold() + "/"
        matches = sorted(r for r in notes if r.casefold().startswith(src_prefix))
        for r in matches:
            rel_inside = r[len(src_dir) + 1:]
            _add(
                "misplaced_notes",
                "move",
                [r],
                f"{dst_dir}/{rel_inside}",
                f"Folder '{src_dir}/' overlaps canonical '{dst_dir}/'.",
                {"subtype": "overlapping_folder"},
            )

    # 5. Orphan & stub triage (aggregated summary + actionable short stubs list)
    orphans = [r for r in non_daily if inbound[r] == 0 and outbound[r] == 0]
    zero_inbound = [r for r in non_daily if inbound[r] == 0]
    stubs = [r for r in non_daily if word_counts[r] < 40]
    orphan_by_folder = Counter(r.split("/", 1)[0] if "/" in r else "(root)" for r in orphans)
    stub_by_folder = Counter(r.split("/", 1)[0] if "/" in r else "(root)" for r in stubs)
    orphan_stubs = sorted(
        (r for r in stubs if inbound[r] == 0 and outbound[r] == 0),
        key=lambda p: (word_counts[p], p),
    )

    # Emit top 20 tiniest orphan stubs as review items; keep full counts in summary.
    for r in orphan_stubs[:20]:
        _add(
            "orphan_and_stub_triage",
            "review_stub",
            [r],
            None,
            f"Orphan stub ({word_counts[r]} words, 0 inbound, 0 outbound) — keep, link, or fold manually.",
            {"words": word_counts[r]},
        )

    # 6. Link hygiene: dangling wikilinks + duplicate basenames across folders
    all_titles = sorted(norm_title_map.keys())
    for raw_target, refs in sorted(dangling.items()):
        norm_t = _norm_title(raw_target)
        exact = sorted(norm_title_map.get(norm_t, set()))
        suggestion = None
        if len(exact) == 1:
            suggestion = exact[0]
        elif not _BARE_DATE_RE.match(norm_t) and len(norm_t) >= 12:
            close = difflib.get_close_matches(norm_t, all_titles, n=2, cutoff=0.88)
            if len(close) == 1 and len(norm_title_map[close[0]]) == 1:
                suggestion = next(iter(norm_title_map[close[0]]))
        _add(
            "link_hygiene",
            "fix_link" if suggestion else "review_dangling",
            sorted(set(refs)),
            suggestion,
            f"Dangling link '[[{raw_target}]]' referenced by {len(refs)} time(s) across {len(set(refs))} note(s).",
            {"subtype": "dangling_link", "dangling_target": raw_target},
        )

    dup_basenames = {k: sorted(v) for k, v in by_base.items() if len(v) > 1}
    for base_cf, paths in sorted(dup_basenames.items()):
        _add(
            "link_hygiene",
            "review_duplicate_basename",
            paths,
            None,
            f"Duplicate basename '{base_cf}.md' appears in {len(paths)} folders (ambiguous shortest-path wikilinks).",
            {"subtype": "duplicate_basename"},
        )

    counts_by_kind = Counter(a["kind"] for a in actions)
    return {
        "generated_at": now_local().isoformat(),
        "vault_dir": vault_dir,
        "mode": "dry_run",
        "excluded_dirs": list(exclude),
        "summary": {
            "total_clean_notes": len(notes),
            "non_daily_notes": len(non_daily),
            "total_actions": len(actions),
            "actions_by_kind": dict(sorted(counts_by_kind.items())),
            "orphans_count": len(orphans),
            "orphans_by_folder": dict(orphan_by_folder.most_common()),
            "zero_inbound_count": len(zero_inbound),
            "stubs_under_40w_count": len(stubs),
            "stubs_by_folder": dict(stub_by_folder.most_common()),
            "orphan_stubs_count": len(orphan_stubs),
            "dangling_targets_count": len(dangling),
            "duplicate_basenames_count": len(dup_basenames),
        },
        "actions": actions,
    }


def render_markdown_report(report):
    s = report["summary"]
    lines = [
        f"# Vault Defragmentation Dry-Run Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Mode:** `{report['mode']}` (no vault files were modified)",
        f"- **Clean notes scanned:** {s['total_clean_notes']} ({s['non_daily_notes']} non-daily)",
        f"- **Proposed actions:** {s['total_actions']} (all default to `approved: false` in `report.json`)",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Count |",
        "| :--- | ---: |",
        f"| Recurring date-suffixed series | {s['actions_by_kind'].get('recurring_series', 0)} |",
        f"| Near-duplicate / collision proposals | {s['actions_by_kind'].get('near_duplicates', 0)} |",
        f"| Ticket/ID clusters missing links | {s['actions_by_kind'].get('ticket_clusters', 0)} |",
        f"| Misplaced root / overlapping folder moves | {s['actions_by_kind'].get('misplaced_notes', 0)} |",
        f"| Complete orphans (0 in, 0 out) | {s['orphans_count']} |",
        f"| Zero-inbound non-daily notes | {s['zero_inbound_count']} |",
        f"| Stub notes (<40 words) | {s['stubs_under_40w_count']} ({s['orphan_stubs_count']} orphan stubs) |",
        f"| Dangling wikilink targets | {s['dangling_targets_count']} |",
        f"| Duplicate basenames across folders | {s['duplicate_basenames_count']} |",
        "",
        "## Orphans by Top-Level Folder",
        "",
        ", ".join(f"**{k}** ({v})" for k, v in s["orphans_by_folder"].items()) or "_None_",
        "",
    ]

    sections = [
        ("recurring_series", "1. Recurring Date-Suffixed Series (Consolidate to Canonical Logs)"),
        ("near_duplicates", "2. Near-Duplicates & Title Collisions"),
        ("ticket_clusters", "3. Multi-Note Ticket / Identifier Clusters (Missing Cross-Links)"),
        ("misplaced_notes", "4. Stray Root Notes & Overlapping Folders"),
        ("orphan_and_stub_triage", "5. Smallest Orphan Stubs (Top 20 for Review)"),
        ("link_hygiene", "6. Link Hygiene (Dangling Wikilinks & Duplicate Basenames)"),
    ]
    by_kind = defaultdict(list)
    for a in report["actions"]:
        by_kind[a["kind"]].append(a)

    for kind, heading in sections:
        items = by_kind.get(kind, [])
        lines.extend([f"## {heading} ({len(items)})", ""])
        if not items:
            lines.extend(["_No findings._", ""])
            continue
        for item in items[:50]:
            srcs = ", ".join(f"`{p}`" for p in item["sources"][:5])
            if len(item["sources"]) > 5:
                srcs += f" (+{len(item['sources']) - 5} more)"
            tgt = f" -> `{item['target']}`" if item.get("target") else ""
            lines.append(f"- **{item['id']}** (`{item['proposed_action']}`): {srcs}{tgt} — {item['evidence']}")
        if len(items) > 50:
            lines.append(f"- _...and {len(items) - 50} more in `report.json`._")
        lines.append("")

    lines.extend([
        "## How to Execute Approved Items Later",
        "",
        "1. Review `report.json` and change `\"approved\": false` to `\"approved\": true` ONLY on items you want applied.",
        "2. Run:",
        "   ```bash",
        "   python3 scripts/defrag_vault.py --vault-dir \"$VAULT_DIR\" --apply --plan report.json \\",
        "       --backup-dir /work/backups --lock-file /work/ingest.lock --chown 1000:1000",
        "   ```",
        "",
    ])
    return "\n".join(lines)


def _rewrite_links_vault_wide(vault_dir, title_renames, exclude_dirs=()):
    """Rewrite [[Old Title...]] and markdown .md links across all clean notes.

    title_renames maps old_title (str without .md) -> new_title (str without .md).
    Returns number of files updated.
    """
    if not title_renames:
        return 0
    # Longest titles first to prevent prefix collisions.
    pairs = sorted(title_renames.items(), key=lambda kv: -len(kv[0]))
    norm_map = {old.casefold(): new for old, new in pairs if old.casefold() != new.casefold()}
    if not norm_map:
        return 0

    updated_files = 0
    for _rel, absp in lexical_index.walk_vault_md(vault_dir, exclude_dirs=exclude_dirs, exclude_raw=True):
        orig = _read_note(absp)
        text = orig

        def _replace_wiki(m):
            target = m.group(1)
            suffix = m.group(2)
            base = target.split("/")[-1]
            key = base.casefold()
            if key in norm_map:
                new_base = norm_map[key]
                new_target = (target[:-len(base)] + new_base) if "/" in target else new_base
                return f"[[{new_target}{suffix}]]"
            return m.group(0)

        text = _WIKILINK_RE.sub(_replace_wiki, text)

        def _replace_md(m):
            prefix, url, suffix = m.group(1), m.group(2), m.group(3)
            decoded = urllib.parse.unquote(url)
            base = os.path.basename(decoded)[:-3]
            if base.casefold() in norm_map:
                new_base = norm_map[base.casefold()]
                new_decoded = decoded[:decoded.rfind(base)] + new_base + ".md"
                encoded = urllib.parse.quote(new_decoded, safe="/")
                return f"{prefix}{encoded}{suffix}"
            return m.group(0)

        text = _MDLINK_RE.sub(_replace_md, text)
        if text != orig:
            with open(absp, "w", encoding="utf-8") as f:
                f.write(text)
            updated_files += 1
    return updated_files


def _append_crosslink(abs_path, target_title, stamp):
    content = _read_note(abs_path)
    if f"[[{target_title.lower()}" in content.lower():
        return False
    line = f"See also: [[{target_title}]] <!-- defrag {stamp} -->\n"
    sep = "" if (not content or content.endswith("\n")) else "\n"
    with open(abs_path, "a", encoding="utf-8") as f:
        f.write(f"{sep}\n{line}")
    return True


def _backup_vault(vault_dir, backup_root, stamp):
    os.makedirs(backup_root, exist_ok=True)
    dest = os.path.join(backup_root, f"pre-defrag-{stamp}")
    os.makedirs(dest, exist_ok=True)
    if shutil.which("rsync"):
        subprocess.run(["rsync", "-a", f"{vault_dir}/", f"{dest}/"], check=True)
    else:
        shutil.copytree(vault_dir, dest, dirs_exist_ok=True)
    return dest


def apply_plan(vault_dir, plan_path, backup_dir=None, lock_file=None, chown_spec=None, exclude_dirs=()):
    with open(plan_path, "r", encoding="utf-8") as f:
        plan = json.load(f)
    approved = [a for a in (plan.get("actions") or []) if a.get("approved") is True]
    if not approved:
        print("No actions marked approved=true in plan; nothing to apply.")
        return {"applied": 0, "backup": None, "links_updated_files": 0}

    lock_fh = None
    try:
        if lock_file:
            os.makedirs(os.path.dirname(lock_file) or ".", exist_ok=True)
            lock_fh = open(lock_file, "a+")
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)

        stamp = now_local().strftime("%Y%m%d-%H%M%S")
        today_iso = now_local().strftime("%Y-%m-%d")
        backup_root = backup_dir or os.path.join(os.path.dirname(os.path.abspath(plan_path)), "backups")
        backup_path = _backup_vault(vault_dir, backup_root, stamp)
        archive_root = os.path.join(backup_path, "archived-merged")
        print(f"Pre-defrag backup written to: {backup_path}")

        title_renames = {}
        applied = 0
        exclude = lexical_index.parse_exclude_dirs(
            list(lexical_index.CHAT_BUILTIN_EXCLUDE_DIRS) + list(lexical_index.parse_exclude_dirs(exclude_dirs))
        )

        for action in approved:
            op = action.get("proposed_action")
            sources = action.get("sources") or []
            target = action.get("target")

            if op == "merge" and target:
                tgt_abs = os.path.join(vault_dir, target)
                os.makedirs(os.path.dirname(tgt_abs) or vault_dir, exist_ok=True)
                target_title = _base_title(target)
                if not os.path.exists(tgt_abs):
                    with open(tgt_abs, "w", encoding="utf-8") as f:
                        f.write(
                            f"---\ncreated: {today_iso}\nupdated: {today_iso}\nsource: defrag\n---\n\n"
                            f"# {target_title}\n"
                        )
                merged_any = False
                for src in sources:
                    if src == target:
                        continue
                    src_abs = os.path.join(vault_dir, src)
                    if not os.path.isfile(src_abs):
                        continue
                    src_content = _read_note(src_abs)
                    src_title = _base_title(src)
                    with open(tgt_abs, "a", encoding="utf-8") as f:
                        f.write(f"\n\n---\n\n## Merged from [[{src_title}]] ({today_iso})\n\n{src_content.rstrip()}\n")
                    # Move source reversibly to archived-merged/ outside the vault.
                    arch_dst = os.path.join(archive_root, src)
                    os.makedirs(os.path.dirname(arch_dst), exist_ok=True)
                    shutil.move(src_abs, arch_dst)
                    if src_title.casefold() != target_title.casefold():
                        title_renames[src_title] = target_title
                    merged_any = True
                if merged_any:
                    applied += 1

            elif op == "move" and target and len(sources) == 1:
                src = sources[0]
                src_abs = os.path.join(vault_dir, src)
                dst_abs = os.path.join(vault_dir, target)
                if os.path.isfile(src_abs) and src != target:
                    os.makedirs(os.path.dirname(dst_abs) or vault_dir, exist_ok=True)
                    shutil.move(src_abs, dst_abs)
                    old_t, new_t = _base_title(src), _base_title(target)
                    if old_t.casefold() != new_t.casefold():
                        title_renames[old_t] = new_t
                    applied += 1

            elif op == "crosslink" and target:
                tgt_abs = os.path.join(vault_dir, target)
                tgt_title = _base_title(target)
                if not os.path.isfile(tgt_abs):
                    continue
                touched = False
                for src in sources:
                    src_abs = os.path.join(vault_dir, src)
                    if not os.path.isfile(src_abs):
                        continue
                    src_title = _base_title(src)
                    touched |= _append_crosslink(src_abs, tgt_title, today_iso)
                    touched |= _append_crosslink(tgt_abs, src_title, today_iso)
                if touched:
                    applied += 1

            elif op == "fix_link" and target:
                old_target = action.get("dangling_target")
                if not old_target:
                    continue
                pattern = re.compile(r"\[\[" + re.escape(old_target) + r"(?=[\]|#^])")
                changed = False
                for src in sources:
                    src_abs = os.path.join(vault_dir, src)
                    if not os.path.isfile(src_abs):
                        continue
                    orig = _read_note(src_abs)
                    updated = pattern.sub(f"[[{target}", orig)
                    if updated != orig:
                        with open(src_abs, "w", encoding="utf-8") as f:
                            f.write(updated)
                        changed = True
                if changed:
                    applied += 1

        links_updated = _rewrite_links_vault_wide(vault_dir, title_renames, exclude_dirs=exclude)

        if chown_spec and os.geteuid() == 0:
            uid_s, gid_s = chown_spec.split(":", 1)
            uid, gid = int(uid_s), int(gid_s)
            for root, dirs, files in os.walk(vault_dir):
                os.chown(root, uid, gid)
                for name in dirs + files:
                    p = os.path.join(root, name)
                    try:
                        os.chown(p, uid, gid)
                    except OSError:
                        pass

        print(f"Applied {applied} action(s); updated wikilinks in {links_updated} note(s).")
        return {"applied": applied, "backup": backup_path, "links_updated_files": links_updated}
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)
                lock_fh.close()
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser(description="Non-destructive Obsidian vault defragmentation tool.")
    ap.add_argument("--vault-dir", default=os.environ.get("VAULT_DIR", "/vault"))
    ap.add_argument("--output-dir", default="data/staging/defrag")
    ap.add_argument("--exclude-dirs", default=os.environ.get("VAULT_QA_EXCLUDE_DIRS", ""))
    ap.add_argument("--dry-run", action="store_true", help="Scan read-only and emit JSON + Markdown reports (default).")
    ap.add_argument("--use-embeddings", action="store_true", help="Include SQLite embedding cosine scan if DB exists.")
    ap.add_argument("--semantic-db", default=os.environ.get("SEMANTIC_DB", "/data/semantic_index.db"))
    ap.add_argument("--apply", action="store_true", help="Execute approved items from --plan (mutates vault).")
    ap.add_argument("--plan", help="Path to reviewed report.json containing approved=true actions.")
    ap.add_argument("--backup-dir", help="Backup root directory for --apply.")
    ap.add_argument("--lock-file", help="Optional flock path (e.g. /work/ingest.lock) for --apply.")
    ap.add_argument("--chown", help="Optional uid:gid (e.g. 1000:1000) to apply after --apply.")
    ap.add_argument("--stdout-json", action="store_true", help="Print report JSON to stdout instead of writing files.")
    args = ap.parse_args()

    if args.apply:
        if not args.plan:
            ap.error("--apply requires --plan <reviewed_report.json>")
        apply_plan(
            args.vault_dir, args.plan, backup_dir=args.backup_dir,
            lock_file=args.lock_file, chown_spec=args.chown,
            exclude_dirs=args.exclude_dirs,
        )
        return

    report = scan_vault(
        args.vault_dir, exclude_dirs=args.exclude_dirs,
        use_embeddings=args.use_embeddings, semantic_db=args.semantic_db,
    )
    if args.stdout_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return

    os.makedirs(args.output_dir, exist_ok=True)
    json_path = os.path.join(args.output_dir, "report.json")
    md_path = os.path.join(args.output_dir, "report.md")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(render_markdown_report(report))
    s = report["summary"]
    print(f"Dry-run defrag complete: {s['total_clean_notes']} notes scanned, {s['total_actions']} proposals.")
    print(f"  JSON: {json_path}")
    print(f"  MD:   {md_path}")


if __name__ == "__main__":
    main()
