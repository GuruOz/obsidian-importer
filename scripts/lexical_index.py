"""BM25 lexical search over the vault's markdown text plus the canonical
exclusion policy, header-aware contextual chunking, and metadata/content-date
extraction shared across chat, semantic search, ingestion, and defrag.

Ranking is BM25 relevance multiplied by a freshness factor based on each
chunk's parsed *content date* (falling back to file mtime only when undated):
each chunk's score decays exponentially with age, halving every
VAULT_QA_RECENCY_HALFLIFE_DAYS, but never below VAULT_QA_RECENCY_FLOOR of the
raw score.
"""
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime

try:
    from rank_bm25 import BM25Okapi
except ImportError:  # Allows non-search callers (e.g. defrag, isolation checks) on bare stdlib.
    BM25Okapi = None

from tzutil import APP_TZ

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_HEADING_LINE_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_H1_RE = re.compile(r"(?m)^#\s+(.+?)\s*$")
_BOLD_DATE_RE = re.compile(r"(?m)^\*\*Date:\s*(.+?)\*\*", re.IGNORECASE)
_KW_LINE_RE = re.compile(r"(?m)^#{1,6}\s*keywords:\s*(.+)$", re.IGNORECASE)
_INLINE_TAG_RE = re.compile(r"(?<!\w)#([A-Za-z][A-Za-z0-9_/-]*)")
_HEX_COLOR_RE = re.compile(r"^[0-9a-f]{3}$|^[0-9a-f]{6}$", re.IGNORECASE)
_DAILY_FILENAME_RE = re.compile(r"^((?:19|20)\d{2}-\d{2}-\d{2})\b")
_ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2}-\d{2}-\d{2})\b")
_ISO_YM_RE = re.compile(r"\b((?:19|20)\d{2}-\d{2})\b")
_DMY_MONTH_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_CORRECTION_DATE_RE = re.compile(
    r"\*\*Correction\s*\(((?:19|20)\d{2}-\d{2}-\d{2})\):\*\*",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "did", "do", "does", "for", "from", "had", "has", "have", "he",
    "her", "his", "if", "in", "into", "is", "it", "its", "me", "my", "no",
    "not", "of", "on", "or", "our", "out", "s", "she", "so", "t", "than",
    "that", "the", "their", "them", "then", "there", "these", "they", "this",
    "to", "up", "was", "we", "were", "what", "when", "where", "which", "while",
    "who", "will", "with", "would", "you", "your",
})

_TARGET_CHUNK_WORDS = 350
_MAX_CHUNK_WORDS = 420
_CHUNK_OVERLAP_WORDS = 60
_TINY_MERGE_WORDS = 35
_SNIPPET_CHARS = 900
_RRF_K = 60
_MULTI_QUERY_DEPTH = 50
_MAX_QUERIES = 4

RECENCY_HALFLIFE_DAYS = float(os.environ.get("VAULT_QA_RECENCY_HALFLIFE_DAYS", "90"))
RECENCY_FLOOR = float(os.environ.get("VAULT_QA_RECENCY_FLOOR", "0.5"))
BM25_MIN_SCORE = float(os.environ.get("VAULT_QA_BM25_MIN_SCORE", "0.5"))

# Canonical exclusion policy.
# BUILTIN_EXCLUDE_DIRS never hold indexable/searchable notes anywhere.
# RAW_ARCHIVE_DIRS and EXCLUDED_FILENAMES hold unprocessed ingestion dumps and
# pipeline audit logs; they are strictly excluded from chat, semantic search,
# and default vault indexing (superseding the old RAW_ARCHIVE_DEMOTE heuristic).
BUILTIN_EXCLUDE_DIRS = ("Attachments", "smart-chats")
RAW_ARCHIVE_DIRS = ("Raw Digests", "Raw Email", "Raw Chats")
EXCLUDED_FILENAMES = ("filing log.md",)
CHAT_EXCLUDED_FILENAMES = ("filing_rules.md",)
CHAT_BUILTIN_EXCLUDE_DIRS = BUILTIN_EXCLUDE_DIRS + RAW_ARCHIVE_DIRS

_BUILTIN_EXCLUDE_LOWER = frozenset(d.casefold() for d in BUILTIN_EXCLUDE_DIRS)
_RAW_ARCHIVE_LOWER = frozenset(d.casefold() for d in RAW_ARCHIVE_DIRS)
_EXCLUDED_FILENAMES_LOWER = frozenset(f.casefold() for f in EXCLUDED_FILENAMES)


def _norm_rel(path):
    p = str(path or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.lstrip("/")


def parse_exclude_dirs(raw):
    """Parse a comma-separated string (or iterable) of vault-relative folder
    paths into a sorted tuple of normalized lowercase paths (e.g.
    'Learning, Learning/HTB Academy/' -> ('learning', 'learning/htb academy'))."""
    if not raw:
        return ()
    items = raw.split(",") if isinstance(raw, str) else raw
    out = set()
    for item in items:
        if not isinstance(item, str):
            continue
        norm = _norm_rel(item).strip("/")
        if norm:
            out.add(norm.casefold())
    return tuple(sorted(out))


def is_raw_archive(path):
    """True if path sits inside a raw ingestion archive dir or is Filing Log.md."""
    norm = _norm_rel(path)
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if parts[0].casefold() in _RAW_ARCHIVE_LOWER:
        return True
    if parts[-1].casefold() in _EXCLUDED_FILENAMES_LOWER:
        return True
    return False


def is_excluded_path(rel_path, exclude_dirs=(), exclude_raw=True, exclude_filenames=()):
    """Canonical exclusion gate for vault-relative paths (files or directories).

    Rejects:
      - any dot-prefixed path segment (.obsidian, .trash, .git, ...)
      - BUILTIN_EXCLUDE_DIRS (Attachments, smart-chats)
      - RAW_ARCHIVE_DIRS and EXCLUDED_FILENAMES when exclude_raw=True
      - any basename matching exclude_filenames (e.g. chat-only Filing_Rules.md)
      - any exact path or ancestor directory matching exclude_dirs
    """
    norm = _norm_rel(rel_path).strip("/")
    if not norm:
        return False
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return False
    if any(p.startswith(".") for p in parts):
        return True
    if parts[0].casefold() in _BUILTIN_EXCLUDE_LOWER:
        return True
    if exclude_raw and is_raw_archive(norm):
        return True
    if exclude_filenames:
        extra_files = {str(f).strip().casefold() for f in exclude_filenames if str(f).strip()}
        if parts[-1].casefold() in extra_files:
            return True
    excluded = exclude_dirs if isinstance(exclude_dirs, (set, frozenset)) else set(parse_exclude_dirs(exclude_dirs))
    if excluded:
        acc = ""
        for p in parts:
            acc = f"{acc}/{p}" if acc else p
            if acc.casefold() in excluded:
                return True
    return False


def walk_vault_md(vault_dir, exclude_dirs=(), exclude_raw=True, exclude_filenames=()):
    """Walk vault_dir yielding (rel_path, abs_path) for every markdown note,
    pruning excluded directories and skipping excluded filenames via the
    canonical is_excluded_path() gate."""
    excluded = set(parse_exclude_dirs(exclude_dirs))
    extra_files = frozenset(str(f).strip().casefold() for f in (exclude_filenames or ()) if str(f).strip())
    for root, dirs, files in os.walk(vault_dir):
        rel_root = os.path.relpath(root, vault_dir)
        rel_root = "" if rel_root == "." else rel_root.replace("\\", "/")
        kept = []
        for d in sorted(dirs):
            rel_dir = f"{rel_root}/{d}" if rel_root else d
            if is_excluded_path(rel_dir, exclude_dirs=excluded, exclude_raw=exclude_raw):
                continue
            kept.append(d)
        dirs[:] = kept
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            rel_path = f"{rel_root}/{f}" if rel_root else f
            if is_excluded_path(
                rel_path, exclude_dirs=excluded, exclude_raw=exclude_raw,
                exclude_filenames=extra_files,
            ):
                continue
            yield rel_path, os.path.join(root, f)


# Canonical schema for the search_relevant tool. Lives here (not in vault_qa) so
# the ingestion agent, the CLI, and the chat server all expose the identical tool;
# vault_qa re-exports it for backwards compatibility.
SEARCH_RELEVANT_TOOL = {
    "type": "function",
    "function": {
        "name": "search_relevant",
        "description": (
            "Relevance search over chunked vault text (BM25 lexical, plus semantic "
            "embeddings and cross-encoder reranking when configured). Use for thematic "
            "or paraphrased questions where you don't know the exact wording. Use "
            "grep_search for exact identifiers (ticket numbers, exact names). Supply "
            "`queries` (2-3 alternate phrasings/sub-questions) to fuse multiple searches "
            "in a single call. Optionally filter by folder (`path_prefix`), keyword/tag "
            "(`tag`), or note/entry content date (`date_from`/`date_to`, YYYY-MM-DD)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Primary search query."},
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional 2-3 alternate phrasings or sub-questions fused in one call.",
                },
                "top_k": {"type": "integer", "description": "Number of chunks to return (default 8)."},
                "path_prefix": {"type": "string", "description": "Only return hits whose path starts with this (e.g. 'Work/CDLP/')."},
                "tag": {"type": "string", "description": "Only return hits carrying this tag/keyword/entity (case-insensitive)."},
                "date_from": {"type": "string", "description": "Only notes/entries dated on/after this date (YYYY-MM-DD)."},
                "date_to": {"type": "string", "description": "Only notes/entries dated on/before this date (YYYY-MM-DD)."},
            },
            "required": ["query"],
        },
    },
}


def get_recency_halflife_days():
    try:
        return max(1.0, float(os.environ.get("VAULT_QA_RECENCY_HALFLIFE_DAYS", str(RECENCY_HALFLIFE_DAYS))))
    except ValueError:
        return RECENCY_HALFLIFE_DAYS


def get_recency_floor():
    try:
        return min(1.0, max(0.0, float(os.environ.get("VAULT_QA_RECENCY_FLOOR", str(RECENCY_FLOOR)))))
    except ValueError:
        return RECENCY_FLOOR


def get_bm25_min_score():
    try:
        return max(0.0, float(os.environ.get("VAULT_QA_BM25_MIN_SCORE", str(BM25_MIN_SCORE))))
    except ValueError:
        return BM25_MIN_SCORE


def _parse_date(s):
    """YYYY-MM-DD -> unix seconds (Singapore midnight), or None if unparseable."""
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d").replace(tzinfo=APP_TZ).timestamp()
    except (ValueError, OverflowError):
        return None


def _valid_iso_date(s):
    return s if _parse_date(s) is not None else None


def _extract_date_from_text(text):
    """Parse an ISO YYYY-MM-DD date from freeform date strings like
    'Thursday 9th January 2025', '2026-07-03 (Jul)', or '09 Jul 2026'."""
    if not text:
        return None
    m = _ISO_DATE_RE.search(text)
    if m:
        return _valid_iso_date(m.group(1))
    m = _DMY_MONTH_RE.search(text)
    if m:
        day, mon, year = int(m.group(1)), m.group(2)[:3].lower(), int(m.group(3))
        month = _MONTHS.get(mon)
        if month:
            iso = f"{year:04d}-{month:02d}-{day:02d}"
            return _valid_iso_date(iso)
    return None


def _unquote(val):
    v = val.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        return v[1:-1].strip()
    return v


def _parse_scalar(val):
    v = val.strip()
    if not v:
        return ""
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",") if _unquote(part)]
    return _unquote(v)


def _parse_frontmatter(content):
    """Pure-stdlib parser for minimal YAML frontmatter at byte 0.

    Returns (meta_dict, body_without_frontmatter). Supports scalars, booleans,
    inline [a, b] lists, and multi-line '- item' lists. Non-frontmatter text
    starting with '---' is returned untouched.
    """
    if not content.startswith("---"):
        return {}, content
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, content
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return {}, content

    meta = {}
    current_list_key = None
    saw_kv = False
    for raw_line in lines[1:end_idx]:
        line = raw_line.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            item = _unquote(stripped[2:])
            if item:
                meta[current_list_key].append(item)
            continue
        if ":" not in line:
            # Does not look like YAML frontmatter; abort without stripping content.
            if not saw_kv:
                return {}, content
            continue
        key, val = line.split(":", 1)
        key = key.strip().lower()
        if not key or not re.match(r"^[a-z0-9_-]+$", key):
            if not saw_kv:
                return {}, content
            continue
        saw_kv = True
        if not val.strip():
            meta[key] = []
            current_list_key = key
        else:
            parsed = _parse_scalar(val)
            meta[key] = parsed
            current_list_key = key if isinstance(parsed, list) else None

    if not saw_kv:
        return {}, content
    body = "".join(lines[end_idx + 1:])
    return meta, body


def _as_list(val):
    if not val:
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str):
        return [p.strip() for p in val.split(",") if p.strip()]
    return [str(val).strip()]


def _extract_note_meta(path, content, mtime=0.0):
    """Extract normalized note metadata (YAML M1 + inline back-compat)."""
    fm, body = _parse_frontmatter(content)
    rag_exclude = fm.get("rag_exclude") is True
    norm_path = _norm_rel(path)
    basename = os.path.basename(norm_path)
    stem = basename[:-3] if basename.endswith(".md") else basename

    h1_match = _H1_RE.search(body)
    title = ""
    if isinstance(fm.get("title"), str) and fm["title"].strip():
        title = fm["title"].strip()
    elif h1_match:
        title = h1_match.group(1).strip()
    else:
        title = stem

    tags_seen = set()
    tags_out = []

    def _add_tag(raw):
        t = str(raw or "").strip().lstrip("#").casefold()
        if not t or _HEX_COLOR_RE.match(t) or t in tags_seen:
            return
        tags_seen.add(t)
        tags_out.append(t)

    for field in ("tags", "entities", "aliases"):
        for item in _as_list(fm.get(field)):
            _add_tag(item)
    if isinstance(fm.get("category"), str) and fm["category"].strip():
        _add_tag(fm["category"])

    for m in _KW_LINE_RE.finditer(body):
        for part in re.split(r"[,;]", m.group(1)):
            tok = part.strip()
            if tok:
                _add_tag(tok)

    # Inline #hashtags outside code fences.
    in_fence = False
    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or line.lstrip().startswith("#"):
            # Skip heading lines like '## Foo' and code blocks; catch tags on heading? Only bold/body lines.
            if not _BOLD_DATE_RE.match(line):
                continue
        for m in _INLINE_TAG_RE.finditer(line):
            _add_tag(m.group(1))

    # Content date priority:
    # 1. Daily note filename YYYY-MM-DD
    # 2. YAML updated / date / created
    # 3. **Date: ...** header line
    # 4. ISO YYYY-MM-DD or YYYY-MM in filename
    # 5. Latest ISO date in headings or **Correction (YYYY-MM-DD):**
    # 6. mtime fallback
    content_date = ""
    date_source = "mtime"

    m_daily = _DAILY_FILENAME_RE.match(basename)
    if m_daily and _valid_iso_date(m_daily.group(1)):
        content_date = m_daily.group(1)
        date_source = "filename"

    if not content_date:
        for key in ("updated", "date", "created"):
            val = fm.get(key)
            if isinstance(val, str):
                parsed = _extract_date_from_text(val)
                if parsed:
                    content_date = parsed
                    date_source = "frontmatter"
                    break

    if not content_date:
        m_bold = _BOLD_DATE_RE.search(body)
        if m_bold:
            parsed = _extract_date_from_text(m_bold.group(1))
            if parsed:
                content_date = parsed
                date_source = "header"

    if not content_date:
        m_iso = _ISO_DATE_RE.search(stem)
        if m_iso and _valid_iso_date(m_iso.group(1)):
            content_date = m_iso.group(1)
            date_source = "filename"
        else:
            m_ym = _ISO_YM_RE.search(stem)
            if m_ym and _valid_iso_date(m_ym.group(1) + "-01"):
                content_date = m_ym.group(1) + "-01"
                date_source = "filename"

    if not content_date:
        candidates = []
        for line in body.splitlines():
            if _HEADING_LINE_RE.match(line):
                candidates.extend(d for d in _ISO_DATE_RE.findall(line) if _valid_iso_date(d))
        candidates.extend(d for d in _CORRECTION_DATE_RE.findall(body) if _valid_iso_date(d))
        if candidates:
            content_date = max(candidates)
            date_source = "section"

    if not content_date and mtime and mtime > 0:
        content_date = datetime.fromtimestamp(mtime, APP_TZ).strftime("%Y-%m-%d")
        date_source = "mtime"

    content_ts = _parse_date(content_date) if content_date else (mtime or 0.0)
    if content_ts is None:
        content_ts = mtime or 0.0

    return {
        "title": title,
        "stem": stem,
        "tags": tuple(tags_out),
        "content_date": content_date,
        "content_ts": content_ts,
        "date_source": date_source,
        "rag_exclude": rag_exclude,
    }, body


@dataclass
class Chunk:
    path: str            # vault-relative
    heading: str         # hierarchical breadcrumb, or ""
    text: str            # clean body for display
    mtime: float = 0.0   # note file modification time (unix); 0 = unknown
    content_date: str = ""
    content_ts: float = 0.0
    date_source: str = "mtime"
    index_text: str = ""  # contextualized text used for BM25 and embeddings
    tags: tuple = ()


def _tokenize(text, keep_stopwords=False):
    """Tokenize text preserving exact compound IDs (e.g. TrackingID_260608...)
    while also indexing split underscore/hyphen/camelCase parts so both exact
    and partial lookups match. Removes common English stopwords (falling back
    to unfiltered tokens if everything was a stopword)."""
    raw_tokens = []
    for match in _TOKEN_RE.findall(text or ""):
        low = match.lower()
        raw_tokens.append(low)
        # Split underscores into sub-tokens (e.g. TrackingID_2606080040000512)
        if "_" in match:
            for part in match.split("_"):
                if part:
                    pl = part.lower()
                    if pl != low:
                        raw_tokens.append(pl)
                    if any(c.isupper() for c in part) and any(c.islower() for c in part):
                        for cp in _CAMEL_BOUNDARY_RE.split(part):
                            if cp and cp.lower() != pl:
                                raw_tokens.append(cp.lower())
        elif any(c.isupper() for c in match) and any(c.islower() for c in match):
            parts = _CAMEL_BOUNDARY_RE.split(match)
            if len(parts) > 1:
                for cp in parts:
                    if cp and cp.lower() != low:
                        raw_tokens.append(cp.lower())
    if keep_stopwords:
        return raw_tokens
    filtered = [t for t in raw_tokens if t not in _STOPWORDS and (len(t) > 1 or t.isdigit())]
    return filtered if filtered else raw_tokens


def _has_meaningful_content(text):
    toks = _tokenize(text)
    return len(toks) >= 3


def _build_breadcrumb(stack, title, stem):
    parts = []
    title_cf = (title or "").casefold()
    stem_cf = (stem or "").casefold()
    for i, item in enumerate(stack):
        if not item:
            continue
        # Avoid repeating the note's own title/filename as the sole/leading H1 crumb.
        if i == 0 and item.casefold() in (title_cf, stem_cf):
            continue
        parts.append(item)
    return " > ".join(parts)


def _split_long_text(text, target_words=_TARGET_CHUNK_WORDS, max_words=_MAX_CHUNK_WORDS,
                     overlap_words=_CHUNK_OVERLAP_WORDS):
    """Split oversized section text along paragraph, bullet/line, then word
    boundaries with word overlap between consecutive windows."""
    words = text.split()
    if len(words) <= max_words:
        return [text]

    # Step 1: break into natural atomic blocks (paragraphs first; oversized
    # paragraphs split into single lines; oversized lines split into word slices).
    units = []
    for para in re.split(r"\n{2,}", text):
        para = para.strip()
        if not para:
            continue
        if len(para.split()) <= target_words:
            units.append((para, "\n\n"))
        else:
            for line in para.splitlines():
                line = line.strip()
                if not line:
                    continue
                lwords = line.split()
                if len(lwords) <= max_words:
                    units.append((line, "\n"))
                else:
                    step = max(1, target_words - overlap_words)
                    for start in range(0, len(lwords), step):
                        slice_w = lwords[start:start + target_words]
                        if not slice_w:
                            break
                        units.append((" ".join(slice_w), "\n"))
                        if start + target_words >= len(lwords):
                            break

    # Step 2: pack units into overlapping windows up to target_words/max_words.
    chunks = []
    buf = []
    buf_words = 0

    def _emit():
        return "\n".join(u[0] for u in buf).strip() if buf else ""

    for unit_text, sep in units:
        uw = len(unit_text.split())
        if buf and buf_words + uw > max_words:
            emitted = _emit()
            if emitted:
                chunks.append(emitted)
            # Carry trailing units up to overlap_words into the next chunk.
            overlap = []
            ow = 0
            for prev_text, prev_sep in reversed(buf):
                pw = len(prev_text.split())
                if overlap and ow + pw > overlap_words:
                    break
                if pw > overlap_words and not overlap:
                    tail = " ".join(prev_text.split()[-overlap_words:])
                    overlap.insert(0, (tail, prev_sep))
                    ow += overlap_words
                    break
                overlap.insert(0, (prev_text, prev_sep))
                ow += pw
            buf = overlap
            buf_words = ow
        buf.append((unit_text, sep))
        buf_words += uw

    final = _emit()
    if final:
        chunks.append(final)
    return chunks or [text]


def _format_index_text(path, title, heading, content_date, tags, text):
    header_parts = [f"Path: {path}"]
    if title:
        header_parts.append(f"Title: {title}")
    if heading:
        header_parts.append(f"Section: {heading}")
    if content_date:
        header_parts.append(f"Date: {content_date}")
    if tags:
        header_parts.append(f"Tags: {', '.join(tags[:16])}")
    return f"[{' | '.join(header_parts)}]\n{text}"


def _refine_chunk_date(heading, body, note_date, note_ts, note_source):
    """If a chunk heading or **Correction (YYYY-MM-DD):** line has a newer ISO
    date than the note header, promote it as this chunk's content_date."""
    candidates = [d for d in _ISO_DATE_RE.findall(heading or "") if _valid_iso_date(d)]
    candidates.extend(d for d in _CORRECTION_DATE_RE.findall(body or "") if _valid_iso_date(d))
    if not candidates:
        return note_date, note_ts, note_source
    newest = max(candidates)
    if note_source == "mtime" or not note_date or newest > note_date:
        ts = _parse_date(newest)
        if ts is not None:
            return newest, ts, "section"
    return note_date, note_ts, note_source


def _chunk_note(path, content, mtime=0.0):
    """Hierarchical header-aware contextual chunking over #, ##, ### headings.

    - Parses and strips optional YAML frontmatter (skips notes with rag_exclude: true)
    - Ignores '#' lines inside fenced code blocks
    - Drops empty/skeleton sections (<3 meaningful tokens)
    - Merges tiny adjacent sub-chunks (<35 words) under the same H2 parent
    - Splits sections >420 words along paragraph/line/word boundaries with overlap
    - Prepends contextual metadata header into Chunk.index_text (keeping Chunk.text clean)
    """
    meta, body = _extract_note_meta(path, content, mtime=mtime)
    if meta["rag_exclude"]:
        return []
    if not body.strip():
        return []

    # Parse into raw sections: (h1, h2, h3, breadcrumb, section_text)
    raw_sections = []
    stack = ["", "", ""]
    cur_lines = []
    cur_breadcrumb = ""
    cur_parent_h2 = ""
    in_fence = False

    def _flush():
        text = "\n".join(cur_lines).strip()
        if text:
            raw_sections.append((cur_parent_h2, cur_breadcrumb, text))

    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            cur_lines.append(line)
            continue
        if not in_fence:
            m = _HEADING_LINE_RE.match(line)
            if m:
                _flush()
                level = len(m.group(1))
                htext = m.group(2).strip()
                stack[level - 1] = htext
                for j in range(level, 3):
                    stack[j] = ""
                cur_breadcrumb = _build_breadcrumb(stack, meta["title"], meta["stem"])
                cur_parent_h2 = stack[1]
                cur_lines = [line]
                continue
        cur_lines.append(line)
    _flush()

    # Drop empty/template-skeleton sections (e.g. "## Summary📃\n1.").
    # Wait: keep sections that carry a substantive heading (>3 words) only if body has content.
    nonempty = [(p, b, t) for p, b, t in raw_sections if _has_meaningful_content(t)]
    if not nonempty:
        return []

    # Merge tiny adjacent sub-chunks (< _TINY_MERGE_WORDS) sharing the same H2 parent.
    merged = []
    for parent_h2, crumb, text in nonempty:
        wc = len(text.split())
        if (merged
                and merged[-1][0] == parent_h2
                and (wc < _TINY_MERGE_WORDS or len(merged[-1][2].split()) < _TINY_MERGE_WORDS)
                and len(merged[-1][2].split()) + wc <= _MAX_CHUNK_WORDS):
            prev_p, prev_b, prev_t = merged[-1]
            new_b = prev_b or crumb
            merged[-1] = (prev_p, new_b, prev_t + "\n\n" + text)
        else:
            merged.append((parent_h2, crumb, text))

    chunks = []
    for _parent_h2, crumb, text in merged:
        c_date, c_ts, c_src = _refine_chunk_date(
            crumb, text, meta["content_date"], meta["content_ts"], meta["date_source"]
        )
        for part in _split_long_text(text):
            index_text = _format_index_text(
                path, meta["title"], crumb, c_date, meta["tags"], part
            )
            chunks.append(Chunk(
                path=path,
                heading=crumb,
                text=part,
                mtime=mtime,
                content_date=c_date,
                content_ts=c_ts,
                date_source=c_src,
                index_text=index_text,
                tags=meta["tags"],
            ))
    return chunks


def _recency_factor(ts, now):
    """Freshness multiplier in [floor, 1]: 1.0 for content dated now, halving
    toward the floor every halflife days."""
    floor = get_recency_floor()
    halflife = get_recency_halflife_days()
    if ts <= 0:
        return floor
    age_days = max(0.0, (now - ts) / 86400.0)
    decay = 0.5 ** (age_days / halflife)
    return floor + (1.0 - floor) * decay


def normalize_queries(query="", queries=None, max_queries=_MAX_QUERIES):
    """Merge primary `query` and optional `queries` list, deduped, preserving order."""
    out = []
    seen = set()
    items = []
    if query:
        items.append(query)
    if queries and isinstance(queries, (list, tuple)):
        items.extend(queries)
    for item in items:
        if not isinstance(item, str):
            continue
        q = " ".join(item.split())
        if not q:
            continue
        key = q.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(q)
        if len(out) >= max_queries:
            break
    return out


class LexicalIndex:
    def __init__(self, chunks):
        self.chunks = chunks
        if chunks:
            if BM25Okapi is None:
                raise ImportError("rank_bm25 is required for BM25 search")
            self._bm25 = BM25Okapi([_tokenize(c.index_text or c.text) for c in chunks])
        else:
            self._bm25 = None

    def filter_mask(self, path_prefix=None, tag=None, date_from=None, date_to=None):
        """Return set of allowed chunk indices, or None when no filters apply.
        Date filters compare against chunk content_ts (fallback mtime only when undated)."""
        prefix = _norm_rel(path_prefix).casefold() if path_prefix else None
        tag_q = (tag or "").strip().lstrip("#").casefold() or None
        from_ts = _parse_date(date_from)
        to_ts = _parse_date(date_to)
        if to_ts is not None:
            to_ts += 86400  # inclusive of the whole day in APP_TZ
        if not prefix and not tag_q and from_ts is None and to_ts is None:
            return None
        allowed = set()
        for i, c in enumerate(self.chunks):
            if prefix and not _norm_rel(c.path).casefold().startswith(prefix):
                continue
            if tag_q:
                tag_match = any(tag_q == t or tag_q in t for t in (c.tags or ()))
                if not tag_match:
                    if f"#{tag_q}" not in (c.index_text or c.text).casefold():
                        continue
            ts = c.content_ts if c.content_ts > 0 else c.mtime
            if from_ts is not None and (ts <= 0 or ts < from_ts):
                continue
            if to_ts is not None and (ts <= 0 or ts >= to_ts):
                continue
            allowed.add(i)
        return allowed

    def rank(self, query, path_prefix=None, tag=None, date_from=None, date_to=None, depth=None):
        """Return [(chunk_index, weighted_score, raw_bm25_score), ...] best-first."""
        if not self._bm25:
            return []
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        raw = self._bm25.get_scores(q_tokens)
        now = time.time()
        allowed = self.filter_mask(
            path_prefix=path_prefix, tag=tag, date_from=date_from, date_to=date_to
        )
        weighted = []
        for i, (s, c) in enumerate(zip(raw, self.chunks)):
            if allowed is not None and i not in allowed:
                continue
            ts = c.content_ts if c.content_ts > 0 else c.mtime
            factor = _recency_factor(ts, now)
            weighted.append((i, float(s) * factor, float(s)))
        weighted.sort(key=lambda x: -x[1])
        if depth is not None:
            weighted = weighted[:depth]
        return weighted

    def status_dict(self):
        return {
            "mode": "lexical",
            "chunks": len(self.chunks),
            "embeddings": {"enabled": False},
            "reranker": {"enabled": False},
        }

    def format_hits(self, hits, header_note=""):
        out = []
        if header_note:
            out.append(header_note)
        for idx, score_label, tag_label in hits:
            c = self.chunks[idx]
            snippet = c.text[:_SNIPPET_CHARS]
            label = c.path + (f" ({c.heading})" if c.heading else "")
            date_info = f"date {c.content_date}, " if c.content_date else ""
            out.append(f"{label}  [{date_info}{tag_label} {score_label}]\n{snippet}\n---")
        return "\n".join(out)

    def search(self, query="", top_k=8, path_prefix=None, tag=None, date_from=None,
               date_to=None, queries=None):
        """Returns a plain string (grep_search-style), never raises."""
        try:
            if not self._bm25:
                return "No relevant chunks found (vault has no indexable text)."
            q_list = normalize_queries(query, queries)
            if not q_list:
                return "No relevant chunks found (empty query)."
            k = max(1, int(top_k or 8))
            has_filter = bool(path_prefix or tag or date_from or date_to)

            if len(q_list) == 1:
                ranked = self.rank(
                    q_list[0], path_prefix=path_prefix, tag=tag,
                    date_from=date_from, date_to=date_to, depth=k
                )
                if not ranked or ranked[0][2] <= 0:
                    note = " matching the given filter" if has_filter else ""
                    return f"No relevant chunks found{note}."
                max_raw = ranked[0][2]
                header_note = ""
                if max_raw < get_bm25_min_score():
                    header_note = (
                        "[LOW CONFIDENCE: no chunks exceeded relevance threshold; "
                        "do not extrapolate without verifying via read_file or alternate queries.]"
                    )
                hits = [(idx, f"{score:.2f}", "lexical") for idx, score, raw in ranked if raw > 0]
                return self.format_hits(hits, header_note=header_note)

            # Multi-query RRF fusion over lexical rankings.
            rrf = {}
            max_raw = 0.0
            for q in q_list:
                ranked = self.rank(
                    q, path_prefix=path_prefix, tag=tag,
                    date_from=date_from, date_to=date_to, depth=_MULTI_QUERY_DEPTH
                )
                for r, (idx, _w, raw_s) in enumerate(ranked):
                    if raw_s <= 0:
                        continue
                    if raw_s > max_raw:
                        max_raw = raw_s
                    rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (_RRF_K + r + 1)
            if not rrf:
                note = " matching the given filter" if has_filter else ""
                return f"No relevant chunks found{note}."
            top_idxs = sorted(rrf, key=lambda i: -rrf[i])[:k]
            header_note = ""
            if max_raw < get_bm25_min_score():
                header_note = (
                    "[LOW CONFIDENCE: no chunks exceeded relevance threshold; "
                    "do not extrapolate without verifying via read_file or alternate queries.]"
                )
            hits = [(idx, f"{rrf[idx]:.4f}", f"lexical×{len(q_list)}") for idx in top_idxs]
            return self.format_hits(hits, header_note=header_note)
        except Exception as e:
            return f"Error in search_relevant: {e}"


def build_index(vault_dir, exclude_dirs=(), exclude_raw=True, exclude_filenames=()):
    """Walk vault_dir via canonical exclusions, chunk every note, and return a LexicalIndex."""
    chunks = []
    for rel_path, abs_path in walk_vault_md(
        vault_dir, exclude_dirs=exclude_dirs, exclude_raw=exclude_raw,
        exclude_filenames=exclude_filenames,
    ):
        try:
            with open(abs_path, "r", encoding="utf-8", errors="ignore") as fobj:
                content = fobj.read()
            mtime = os.path.getmtime(abs_path)
        except OSError:
            continue
        chunks.extend(_chunk_note(rel_path, content, mtime=mtime))
    return LexicalIndex(chunks)
