"""Shared read-only Q&A logic for the vault, used by both ask_vault.py (CLI) and
vault_web.py (persistent chat server). Deliberately exposes no write/edit tools
and enforces strict isolation from raw ingestion archives, Filing Log.md,
STAGING_DIR, and configured VAULT_QA_EXCLUDE_DIRS.
"""
import os
from collections import Counter
from datetime import datetime

import custom_agent_loop as cal
import lexical_index
from tzutil import APP_TZ, TZ_NAME, now_local

READONLY_TOOL_NAMES = {"read_file", "glob_search", "grep_search"}
CHAT_EXCLUDED_FILENAMES = lexical_index.CHAT_EXCLUDED_FILENAMES

# Notes modified within this many days are tagged with their date in the index,
# so the model can spot likely-relevant recent notes.
_RECENT_DAYS = 30

FINISH_TOOL = {
    "type": "function",
    "function": {
        "name": "finish",
        "description": "Call this when you have the answer (or confirmed the vault lacks it), to end the session.",
        "parameters": {
            "type": "object",
            "properties": {
                "answer": {"type": "string", "description": "The answer to the user's question, in markdown."},
                "confidence": {
                    "type": "string",
                    "enum": ["high", "medium", "low", "not_found"],
                    "description": (
                        "Evidence strength: 'high' = direct verbatim support in read note(s); "
                        "'medium' = partial or synthesized across notes; 'low' = weak/ambiguous; "
                        "'not_found' = vault lacks sufficient evidence."
                    ),
                },
                "sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Vault-relative paths of the notes the answer was drawn from (only notes actually read via read_file).",
                },
                "citations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "Vault-relative path of the cited note."},
                            "section": {"type": "string", "description": "Exact markdown heading breadcrumb where the snippet appears (e.g. 'Work💼:' or 'Solution:')."},
                            "snippet": {"type": "string", "description": "Short verbatim excerpt (<=300 chars) the fact was drawn from."},
                        },
                        "required": ["path", "snippet"],
                    },
                    "description": (
                        "Numbered by position: a [1] marker in the answer refers to "
                        "citations[0], [2] to citations[1], and so on."
                    ),
                },
                "followups": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "2-3 short follow-up questions the user might plausibly ask next.",
                },
            },
            "required": ["answer"],
        },
    },
}

# Re-exported so vault_qa callers keep working; the canonical schema lives in
# lexical_index (shared with the ingestion agent and CLI).
SEARCH_RELEVANT_TOOL = lexical_index.SEARCH_RELEVANT_TOOL


def get_exclude_dirs():
    """Normalized vault-relative folders always excluded from chat indexing and
    search: CHAT_BUILTIN_EXCLUDE_DIRS (Attachments, smart-chats, Raw Digests,
    Raw Email, Raw Chats) unioned with VAULT_QA_EXCLUDE_DIRS."""
    user_ex = lexical_index.parse_exclude_dirs(os.environ.get("VAULT_QA_EXCLUDE_DIRS", ""))
    return lexical_index.parse_exclude_dirs(list(lexical_index.CHAT_BUILTIN_EXCLUDE_DIRS) + list(user_ex))


def build_vault_index(vault_dir=None, exclude_dirs=None):
    """(path, mtime) for every clean note, strictly excluding dot-dirs,
    Attachments, smart-chats, raw archive dirs, Filing Log.md, Filing_Rules.md,
    and VAULT_QA_EXCLUDE_DIRS. Sorted by path."""
    vault_dir = vault_dir or cal.VAULT_DIR
    if exclude_dirs is None:
        exclude_dirs = get_exclude_dirs()
    entries = []
    for rel_path, abs_path in lexical_index.walk_vault_md(
        vault_dir, exclude_dirs=exclude_dirs, exclude_raw=True,
        exclude_filenames=CHAT_EXCLUDED_FILENAMES,
    ):
        try:
            mtime = os.path.getmtime(abs_path)
        except OSError:
            mtime = 0.0
        entries.append((rel_path, mtime))
    return entries


def safe_vault_read(path, offset=0, limit=None, vault_dir=None, exclude_dirs=None,
                    read_tracker=None):
    """Strict chat read_file guard: resolves *only* inside vault_dir (blocks
    STAGING_DIR and traversal), rejects any raw/excluded path via
    lexical_index.is_excluded_path(), and optionally records read paths in
    `read_tracker` for citation grounding checks."""
    vault_dir = os.path.normpath(vault_dir or cal.VAULT_DIR)
    if exclude_dirs is None:
        exclude_dirs = get_exclude_dirs()
    raw_path = str(path or "").strip()
    if not raw_path:
        return "Error reading file: empty path"
    candidate = raw_path if os.path.isabs(raw_path) else os.path.join(vault_dir, raw_path)
    resolved = os.path.normpath(candidate)
    if not (resolved == vault_dir or resolved.startswith(vault_dir + os.sep)):
        return f"Error: Access denied (outside vault): {raw_path}"
    rel_path = os.path.relpath(resolved, vault_dir).replace("\\", "/")
    if lexical_index.is_excluded_path(
        rel_path, exclude_dirs=exclude_dirs, exclude_raw=True,
        exclude_filenames=CHAT_EXCLUDED_FILENAMES,
    ):
        return f"Error: Access denied (path is excluded from chat): {rel_path}"
    try:
        with open(resolved, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception as e:
        return f"Error reading file: {e}"
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        cap = int(limit) if limit else cal.READ_FILE_MAX_CHARS
    except (TypeError, ValueError):
        cap = cal.READ_FILE_MAX_CHARS
    cap = max(1, min(cap, cal.READ_FILE_MAX_CHARS))
    total = len(content)
    window = content[offset:offset + cap]
    end = offset + len(window)
    if read_tracker is not None:
        read_tracker.add(lexical_index._norm_rel(rel_path).casefold())
    if offset > total:
        return (f"[offset {offset} is past end of file ({total} chars). "
                f"Call read_file with a smaller offset.]")
    if offset > 0 or end < total:
        return (window + f"\n\n[showing chars {offset}-{end} of {total}."
                + (f" Call read_file with offset={end} to continue.]" if end < total else "]"))
    return window


def _index_lines(index, now):
    """One line per note; notes modified within _RECENT_DAYS get a date tag."""
    cutoff = now - _RECENT_DAYS * 86400
    lines = []
    for path, mtime in index:
        if mtime and mtime >= cutoff:
            lines.append(f"{path}  [modified {datetime.fromtimestamp(mtime, APP_TZ):%Y-%m-%d}]")
        else:
            lines.append(path)
    return lines


def _folder_cheatsheet(index):
    """Top-level folder -> note count, e.g. 'Work (890), Daily jounal (784), ...'."""
    counts = Counter(
        (p.split("/", 1)[0] if "/" in p.replace("\\", "/") else "(root)")
        for p, _ in ((path.replace("\\", "/"), m) for path, m in index)
    )
    ordered = sorted(counts.items(), key=lambda kv: -kv[1])
    return ", ".join(f"{name} ({n})" for name, n in ordered)


def build_system_prompt(index, lexical_index=None):
    """The chat's system message: instructions, then the vault index, then the
    current time *last*.

    That ordering is deliberate and load-bearing for cost: prefix prompt caching
    requires the request to start with bytes identical to previous requests. Keep
    the timestamp strictly last when editing.
    """
    lexical_hint = (
        " search_relevant (supports `queries=[...]` to fuse 2-3 alternate phrasings/"
        "sub-questions in one call, plus `path_prefix`, `tag`, and content-date "
        "`date_from`/`date_to`) for thematic or paraphrased questions, and"
        if lexical_index is not None else ""
    )
    now = now_local()
    return (
        "You are a read-only research assistant for a personal Obsidian vault. "
        "Answer the user's question strictly from the vault's actual processed notes: "
        "shortlist candidate notes from the index below by title and folder, Read the "
        f"promising ones, use{lexical_hint} "
        "grep_search for exact identifiers (ticket numbers, names) that titles won't "
        "surface. Raw ingestion archives and Filing Log.md are strictly excluded and must "
        "never be requested or cited.\n"
        "Grounding & anti-hallucination rules:\n"
        "- Before citing a note you MUST read it (read_file) - never cite from the index "
        "or a search snippet alone.\n"
        "- If a search returns nothing useful or is tagged [LOW CONFIDENCE], try 2-3 "
        "alternate phrasings/synonyms and grep_search for identifiers before concluding "
        "the vault has no answer. If the vault still lacks direct supporting evidence, "
        "say plainly that you could not find this in the vault, call finish with "
        "confidence='not_found', and do NOT speculate or fabricate citations.\n"
        "- Quote specifics (dates, ticket numbers, decisions) rather than generalities; "
        "for time-sensitive facts, state the note/entry date alongside the fact. Notes "
        "are append-only, so a later entry can contradict an earlier one: check the rest "
        "of that note (and linked notes) for later entries on the same point. When "
        "entries disagree, the most recently dated one wins - answer with it, say what "
        "it superseded and when, and cite both. A line starting "
        "'**Correction (YYYY-MM-DD):**' overrides the entry it names.\n"
        "- When done, call finish with the answer, confidence, source note paths, and "
        "citations. Where the answer states a specific fact taken from a note, put a "
        "numeric marker like [1] right after it and supply a matching entry in finish's "
        "citations array (`path`, exact heading breadcrumb `section`, and exact verbatim "
        "`snippet`), numbered in order of first appearance. Also supply 2-3 short "
        "followups: natural next questions the user might ask about this vault.\n\n"
        "Vault conventions: daily notes live in 'Daily jounal/' named "
        "'YYYY-MM-DD (MMM) Weekday.md'; work notes live under 'Work/<Client>/<Function>/'. "
        "A '[modified YYYY-MM-DD]' tag on an index entry means the note was touched recently "
        "and is a likely candidate for questions about recent activity (though search_relevant "
        "date_from/date_to filters by actual note/entry content date).\n"
        f"Top-level folders (note counts): {_folder_cheatsheet(index)}\n\n"
        f"Vault index ({len(index)} notes):\n" + "\n".join(_index_lines(index, now.timestamp()))
        + f"\n\nCurrent date/time: {now:%Y-%m-%d %H:%M} ({now:%A}), timezone {TZ_NAME} "
        "(as of this session's start). Use it to resolve relative dates like "
        "\"today\", \"last week\", \"this month\"."
    )


def build_tools(lexical_index=None):
    tools = [t for t in cal.TOOLS if t["function"]["name"] in READONLY_TOOL_NAMES] + [FINISH_TOOL]
    if lexical_index is not None:
        tools.append(SEARCH_RELEVANT_TOOL)
    return tools


def build_handlers(lexical_index=None, exclude_dirs=None, read_tracker=None):
    if exclude_dirs is None:
        exclude_dirs = get_exclude_dirs()
    handlers = {
        "read_file": lambda a: safe_vault_read(
            a.get("path", ""), a.get("offset", 0), a.get("limit"),
            exclude_dirs=exclude_dirs, read_tracker=read_tracker,
        ),
        "glob_search": lambda a: cal.glob_search(
            a.get("pattern", ""), exclude_dirs=exclude_dirs, exclude_raw=True,
            exclude_filenames=CHAT_EXCLUDED_FILENAMES,
        ),
        "grep_search": lambda a: cal.grep_search(
            a.get("query", ""), exclude_dirs=exclude_dirs, exclude_raw=True,
            exclude_filenames=CHAT_EXCLUDED_FILENAMES,
        ),
    }
    if lexical_index is not None:
        handlers["search_relevant"] = lambda a: lexical_index.search(
            a.get("query", ""), top_k=a.get("top_k") or 8,
            path_prefix=a.get("path_prefix"), tag=a.get("tag"),
            date_from=a.get("date_from"), date_to=a.get("date_to"),
            queries=a.get("queries"),
        )
    return handlers
