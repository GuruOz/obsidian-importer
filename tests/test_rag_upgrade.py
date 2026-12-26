"""Comprehensive unit & integration tests for Workstreams A, B, and C.
Runnable locally on dev-workspace with stdlib `python3 -m unittest discover -s tests -v`.
"""
import importlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for p in (TESTS_DIR, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import _stubs  # noqa: E402
_stubs.install_stubs()

import custom_agent_loop as cal  # noqa: E402
import defrag_vault  # noqa: E402
import eval_rag  # noqa: E402
import lexical_index  # noqa: E402
import reranker  # noqa: E402
import semantic_index  # noqa: E402
import vault_qa  # noqa: E402
from tzutil import APP_TZ  # noqa: E402


def _write(root, rel, content, mtime=None):
    full = os.path.join(root, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
    if mtime is not None:
        os.utime(full, (mtime, mtime))
    return full


def _fake_resp(status_code=200, payload=None, text=""):
    return types.SimpleNamespace(
        status_code=status_code,
        text=text or json.dumps(payload or {}),
        json=lambda: payload,
    )


def _import_vault_web(vault_dir, db_path):
    os.environ["VAULT_DIR"] = vault_dir
    os.environ["LLM_BASE_URL"] = "https://example.invalid/v1"
    os.environ["LLM_MODEL"] = "test-model"
    os.environ["LLM_API_KEY"] = "test-key"
    os.environ["VAULT_QA_DB"] = db_path
    cal.VAULT_DIR = os.path.normpath(vault_dir)
    if "vault_web" in sys.modules:
        mod = sys.modules["vault_web"]
        mod.cal.VAULT_DIR = os.path.normpath(vault_dir)
        mod._INDEX_CACHE.update(sig=None, index=None, searcher=None)
        return mod
    import vault_web
    return vault_web


class TestStrictIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        self.staging = os.path.join(self.tmp.name, "staging")
        os.makedirs(self.vault)
        os.makedirs(self.staging)
        self.old_vault = cal.VAULT_DIR
        self.old_staging = cal.STAGING_DIR
        self.old_env_ex = os.environ.get("VAULT_QA_EXCLUDE_DIRS")
        cal.VAULT_DIR = self.vault
        cal.STAGING_DIR = self.staging
        os.environ["VAULT_QA_EXCLUDE_DIRS"] = "Templates,Learning/HTB academy modules"

        # Clean notes
        _write(self.vault, "Work/CDLP/Purview note.md",
               "# Purview note\n**Date: 2026-11-10**\nTrackingID_2612140030002324 policy tip secret alpha.\n")
        _write(self.vault, "Daily jounal/2026-11-10 (Nov) Tuesday.md",
               "## Work💼:\n1. Discussed [[Purview note]] with Joe TAN.\n")

        # Raw & forbidden surfaces
        _write(self.vault, "Raw Digests/Copilot Digest - 2026-11-10.md",
               "RAW_LEAK_TOKEN_DIGEST TrackingID_2612140030002324 raw dump.")
        _write(self.vault, "Raw Digests/Filing Log.md",
               "RAW_LEAK_TOKEN_FILING_LOG_ROOT")
        _write(self.vault, "Raw Email/Personal Mail - 2026-11-10.md",
               "RAW_LEAK_TOKEN_EMAIL raw body.")
        _write(self.vault, "Raw Email/Filing Log.md",
               "RAW_LEAK_TOKEN_EMAIL_LOG")
        _write(self.vault, "Raw Chats/Telegram - 2026-11-10.md",
               "RAW_LEAK_TOKEN_CHAT telegram dump.")
        _write(self.vault, "Raw Chats/Filing Log.md",
               "RAW_LEAK_TOKEN_CHAT_LOG")
        _write(self.vault, "Work/Filing Log.md",
               "RAW_LEAK_TOKEN_NESTED_FILING_LOG")
        _write(self.vault, "Attachments/ignored.md", "ATTACHMENT_TOKEN")
        _write(self.vault, "smart-chats/chat.md", "SMART_CHAT_TOKEN")
        _write(self.vault, ".obsidian/hidden.md", "HIDDEN_TOKEN")
        _write(self.vault, "Templates/note.md", "TEMPLATE_TOKEN")
        _write(self.vault, "Learning/HTB academy modules/box.md", "HTB_TOKEN")
        _write(self.vault, "Filing_Rules.md",
               "# Filing Rules\nFILING_RULES_ONLY_TOKEN example tag #sr-02333594.\n")
        _write(self.staging, "digest.md", "STAGING_SECRET_TOKEN")

    def tearDown(self):
        cal.VAULT_DIR = self.old_vault
        cal.STAGING_DIR = self.old_staging
        if self.old_env_ex is None:
            os.environ.pop("VAULT_QA_EXCLUDE_DIRS", None)
        else:
            os.environ["VAULT_QA_EXCLUDE_DIRS"] = self.old_env_ex
        self.tmp.cleanup()

    def test_canonical_predicates(self):
        self.assertTrue(lexical_index.is_raw_archive("Raw Digests/a.md"))
        self.assertTrue(lexical_index.is_raw_archive("raw email/a.md"))
        self.assertTrue(lexical_index.is_raw_archive("Raw Chats\\Telegram - 2026-11-10.md"))
        self.assertTrue(lexical_index.is_raw_archive("Work/Filing Log.md"))
        self.assertTrue(lexical_index.is_raw_archive("Filing Log.md"))
        self.assertFalse(lexical_index.is_raw_archive("Work/CDLP/Purview note.md"))
        self.assertTrue(lexical_index.is_excluded_path("Learning/HTB academy modules/box.md",
                                                       exclude_dirs="learning/htb academy modules"))
        self.assertTrue(lexical_index.is_excluded_path("Raw Digests/x.md", exclude_raw=True))
        self.assertFalse(lexical_index.is_excluded_path("Raw Digests/x.md", exclude_raw=False))
        self.assertFalse(hasattr(lexical_index, "RAW_ARCHIVE_DEMOTE"))

    def test_zero_leak_across_all_chat_surfaces(self):
        ex = vault_qa.get_exclude_dirs()
        index = vault_qa.build_vault_index(vault_dir=self.vault, exclude_dirs=ex)
        paths = [p for p, _ in index]
        self.assertEqual(
            paths,
            ["Daily jounal/2026-11-10 (Nov) Tuesday.md", "Work/CDLP/Purview note.md"],
        )

        # System prompt index section (after "Vault index") must contain zero raw/excluded entries.
        sys_prompt = vault_qa.build_system_prompt(index, lexical_index=object())
        idx_pos = sys_prompt.index("Vault index (2 notes):")
        ts_pos = sys_prompt.index("Current date/time:")
        index_section = sys_prompt[idx_pos:ts_pos]
        for bad in ("Raw Digests", "Raw Email", "Raw Chats", "Filing Log.md", "Filing_Rules.md", "Templates/note.md", "HTB academy"):
            self.assertNotIn(bad, index_section)
        # Prefix cache invariant: timestamp MUST come after vault index.
        self.assertLess(idx_pos, ts_pos)

        # Lexical BM25 (chat excludes Filing_Rules.md too)
        lex = lexical_index.build_index(
            self.vault, exclude_dirs=ex, exclude_raw=True,
            exclude_filenames=vault_qa.CHAT_EXCLUDED_FILENAMES,
        )
        for c in lex.chunks:
            self.assertFalse(lexical_index.is_raw_archive(c.path))
            self.assertNotEqual(c.path, "Filing_Rules.md")
        self.assertIn("No relevant chunks", lex.search("RAW_LEAK_TOKEN_DIGEST"))
        self.assertIn("No relevant chunks", lex.search("RAW_LEAK_TOKEN_NESTED_FILING_LOG"))
        self.assertIn("No relevant chunks", lex.search("FILING_RULES_ONLY_TOKEN"))

        # glob_search & grep_search via chat handlers
        handlers = vault_qa.build_handlers(lexical_index=lex, exclude_dirs=ex)
        glob_out = handlers["glob_search"]({"pattern": "*.md"})
        for bad in ("RAW", "Raw ", "Filing Log", "Filing_Rules", "Templates", "HTB", "smart-chats", "Attachments"):
            self.assertNotIn(bad, glob_out)
        for tok in ("RAW_LEAK_TOKEN_DIGEST", "RAW_LEAK_TOKEN_EMAIL", "RAW_LEAK_TOKEN_CHAT",
                    "RAW_LEAK_TOKEN_NESTED_FILING_LOG", "FILING_RULES_ONLY_TOKEN", "TEMPLATE_TOKEN", "HTB_TOKEN"):
            self.assertEqual(handlers["grep_search"]({"query": tok}), "No matches found.")

        # read_file guard blocks raw, Filing Log, Filing_Rules, excluded dirs, traversal, and STAGING_DIR
        for forbidden in (
            "Raw Digests/Copilot Digest - 2026-11-10.md",
            "Raw Email/Filing Log.md",
            "Work/Filing Log.md",
            "Filing_Rules.md",
            "Templates/note.md",
            "../staging/digest.md",
            os.path.join(self.staging, "digest.md"),
        ):
            res = handlers["read_file"]({"path": forbidden})
            self.assertTrue(res.startswith("Error: Access denied"), f"expected denial for {forbidden}, got {res}")

        # Semantic DB load filters stale raw + Filing_Rules vectors in memory & sync purges them
        db_path = os.path.join(self.tmp.name, "sem.db")
        sem = semantic_index.SemanticIndex(db_path=db_path)
        vec_blob = semantic_index._pack([1.0, 0.0, 0.0, 0.0])
        with sem._connect() as con:
            con.execute("INSERT INTO meta VALUES ('model', 'voyage-4-large')")
            con.execute("INSERT INTO meta VALUES ('schema_v', ?)", (semantic_index._CHUNK_SCHEMA_V,))
            con.execute("INSERT INTO meta VALUES ('dimensions', '4')")
            con.execute("INSERT INTO vecs VALUES ('h_raw', 'Raw Digests/Copilot Digest - 2026-11-10.md', 1.0, ?)", (vec_blob,))
            con.execute("INSERT INTO vecs VALUES ('h_log', 'Work/Filing Log.md', 1.0, ?)", (vec_blob,))
            con.execute("INSERT INTO vecs VALUES ('h_rules', 'Filing_Rules.md', 1.0, ?)", (vec_blob,))
            con.execute("INSERT INTO vecs VALUES ('h_ok', 'Work/CDLP/Purview note.md', 1.0, ?)", (vec_blob,))
            con.commit()
        sem.load(exclude_dirs=ex, exclude_raw=True)
        self.assertEqual(sem._hashes, ["h_ok"])
        removed = sem.prune_excluded(exclude_dirs=ex, exclude_raw=True)
        self.assertEqual(removed, 3)
        self.assertEqual(sem.count(), 1)

        # Citation verification rejects raw + Filing_Rules paths even if file exists on disk
        vw = _import_vault_web(self.vault, os.path.join(self.tmp.name, "sessions.db"))
        for bad_path, bad_snip in (
            ("Raw Digests/Copilot Digest - 2026-11-10.md", "RAW_LEAK_TOKEN_DIGEST"),
            ("Filing_Rules.md", "FILING_RULES_ONLY_TOKEN"),
        ):
            cites = [{"path": bad_path, "snippet": bad_snip}]
            vw._verify_citations(cites, read_files=set(), exclude_dirs=ex)
            self.assertFalse(cites[0]["verified"])
            self.assertTrue(cites[0].get("excluded"))

    def test_filing_rules_remains_accessible_to_pipeline(self):
        # Ingestion/filing agents keep default exclude_filenames=() so Filing_Rules.md works.
        self.assertIn("FILING_RULES_ONLY_TOKEN", cal.read_file("Filing_Rules.md"))
        self.assertIn("Filing_Rules.md", cal.glob_search("Filing_Rules.md"))
        self.assertIn("Filing_Rules.md", cal.grep_search("FILING_RULES_ONLY_TOKEN"))
        pipe_lex = lexical_index.build_index(self.vault, exclude_raw=True)
        self.assertTrue(any(c.path == "Filing_Rules.md" for c in pipe_lex.chunks))

    def test_eval_date_filter_accepts_append_only_section_date(self):
        q = {"id": "D1", "category": "date_filter", "query": "Purview",
             "date_from": "2026-12-01", "date_to": "2026-12-31", "expected_substrings": ["2026-12"]}
        hit_undated_name = (
            "Work/CDLP/Purview rollout/DXE Purview DLP Implementation Weekly Check-In.md",
            "2026-12-16",
            "### 2026-12-16 check-in notes on Purview Wave 1.",
        )
        hit_old = (
            "Finance/Microsoft Purview Suite subscription renewed 2026-11-19.md",
            "2026-11-19",
            "Renewed on 2026-11-19.",
        )
        self.assertTrue(eval_rag._date_in_range(hit_undated_name, "2026-12-01", "2026-12-31"))
        self.assertTrue(eval_rag._hit_matches_query(hit_undated_name, q))
        self.assertFalse(eval_rag._date_in_range(hit_old, "2026-12-01", "2026-12-31"))

    def test_filing_prompts_keep_date_context_last(self):
        prompt_files = [
            "prompt_template.txt", "prompt_dry_run.txt",
            "prompt_personal_email.txt", "prompt_personal_email_dry_run.txt",
            "prompt_telegram.txt", "prompt_telegram_dry_run.txt",
            "prompt_whatsapp.txt", "prompt_whatsapp_dry_run.txt",
            "prompt_stitch.txt", "prompt_stitch_dry_run.txt",
        ]
        for fname in prompt_files:
            with open(os.path.join(REPO_ROOT, fname), "r", encoding="utf-8") as f:
                text = f.read().strip()
            self.assertTrue(text.endswith("{{DATE_CONTEXT}}"), f"{fname} must end with {{{{DATE_CONTEXT}}}}")


class TestChunkingAndMetadata(unittest.TestCase):
    def test_hierarchical_chunking_code_fence_and_long_split(self):
        long_paras = "\n\n".join(
            f"Paragraph {i} operational detail word " + " ".join(f"item{i}_{j}" for j in range(55))
            for i in range(10)
        )
        content = (
            "---\n"
            "created: 2026-08-01\n"
            "updated: 2026-09-15\n"
            "source: digest\n"
            "tags: [purview, dlp]\n"
            "entities:\n"
            "  - Joe TAN\n"
            "  - TrackingID_2606080040000512\n"
            "---\n"
            "# Main Topic\n\n"
            "## Summary📃\n1.\n\n"
            "## Troubleshooting\n\n"
            "### Problem statement:\n"
            "Classic Outlook policy tip failed with GetAttachmentText error.\n\n"
            "```bash\n"
            "# This is a bash comment, NOT a heading!\n"
            "## Also not a heading\n"
            "echo TrackingID_2606080040000512\n"
            "```\n\n"
            "### Long Evidence Log\n"
            + long_paras
            + "\n\n**Correction (2026-10-05):** Root cause was DCS timeout.\n"
        )
        chunks = lexical_index._chunk_note("Work/CDLP/Main Topic.md", content, mtime=100.0)
        self.assertGreater(len(chunks), 2)
        # Empty "## Summary📃\n1." skeleton must be dropped.
        self.assertFalse(any("Summary📃" in c.heading and len(c.text.split()) < 5 for c in chunks))
        # Bash comment inside code fence must NOT become a heading breadcrumb.
        self.assertFalse(any("bash comment" in c.heading.lower() for c in chunks))
        # Long section must be split below/around max chunk cap.
        for c in chunks:
            self.assertLessEqual(len(c.text.split()), lexical_index._MAX_CHUNK_WORDS + 10)
            self.assertIn("Path: Work/CDLP/Main Topic.md", c.index_text)
            self.assertIn("Title: Main Topic", c.index_text)
            self.assertIn("purview", c.tags)
            self.assertNotIn("---\ncreated:", c.text)
        # Correction date promoted on the final chunk.
        self.assertEqual(chunks[-1].content_date, "2026-10-05")
        self.assertEqual(chunks[-1].date_source, "section")

    def test_rag_exclude_frontmatter(self):
        content = "---\nrag_exclude: true\ntitle: Private\n---\n# Private\nSecret content here.\n"
        self.assertEqual(lexical_index._chunk_note("Other/Private.md", content), [])

    def test_content_date_filtering_ignores_drifted_mtime(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            old_ts = datetime(2026, 1, 15, 12, 0, tzinfo=APP_TZ).timestamp()
            new_ts = datetime(2026, 12, 20, 12, 0, tzinfo=APP_TZ).timestamp()
            # Filename says January, mtime says December (simulates Obsidian Sync drift).
            # Include unrelated notes so BM25 IDF is positive (matches real vault corpus).
            _write(tmp.name, "Daily jounal/2026-01-15 (Jan) Thursday.md",
                   "## Work💼:\n1. Reviewed Purview migration budget alpha.\n", mtime=new_ts)
            _write(tmp.name, "Daily jounal/2026-12-20 (Dec) Sunday.md",
                   "## Work💼:\n1. Reviewed Purview migration budget beta.\n", mtime=old_ts)
            _write(tmp.name, "Hobbies/Coffee.md", "# Coffee\nPour over ratio 1 to 15 light roast beans.\n")
            _write(tmp.name, "Car/Service.md", "# Car Service\nOil change tire pressure brake pad inspection.\n")
            _write(tmp.name, "Travel/Japan.md", "# Japan Trip\nShinkansen tickets Tokyo Kyoto itinerary hotel.\n")
            lex = lexical_index.build_index(tmp.name, exclude_raw=True)
            res_jan = lex.search("Purview migration budget", date_from="2026-01-01", date_to="2026-01-31")
            self.assertIn("2026-01-15", res_jan)
            self.assertNotIn("2026-12-20", res_jan)
            res_dec = lex.search("Purview migration budget", date_from="2026-12-01", date_to="2026-12-31")
            self.assertIn("2026-12-20", res_dec)
            self.assertNotIn("2026-01-15", res_dec)
        finally:
            tmp.cleanup()

    def test_compound_tokenization(self):
        toks = lexical_index._tokenize("Checking TrackingID_2606080040000512 and GetAttachmentText")
        self.assertIn("trackingid_2606080040000512", toks)
        self.assertIn("trackingid", toks)
        self.assertIn("2606080040000512", toks)
        self.assertIn("getattachmenttext", toks)
        self.assertIn("attachment", toks)


class TestVoyageEmbeddingsHybridAndRerank(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(os.environ, {
            "EMBED_BASE_URL": "https://api.voyageai.com/v1",
            "EMBED_MODEL": "voyage-4-large",
            "EMBED_API_KEY": "pa-test-secret",
            "EMBED_DIMENSIONS": "1024",
            "SEMANTIC_MIN_SCORE": "0.25",
            "RERANK_BASE_URL": "https://api.voyageai.com/v1",
            "RERANK_MODEL": "rerank-3",
            "RERANK_CANDIDATES": "25",
            "RERANK_MIN_SCORE": "0.35",
        }, clear=False)
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()

    def test_voyage_embed_payload_input_type_batching_and_retry(self):
        calls = []
        attempts = [0]

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, headers, json))
            attempts[0] += 1
            if attempts[0] == 1:
                return _fake_resp(429, text="rate limited")
            data = [{"index": i, "embedding": [1.0, 0.0, 0.0, 0.0]} for i in range(len(json["input"]))]
            return _fake_resp(200, {"data": data})

        with mock.patch("time.sleep", return_value=None):
            vecs = semantic_index.embed_texts(["doc a", "doc b"], input_type="document", http_post=fake_post)
        self.assertEqual(len(vecs), 2)
        self.assertEqual(calls[0][0], "https://api.voyageai.com/v1/embeddings")
        self.assertEqual(calls[1][2]["input_type"], "document")
        self.assertEqual(calls[1][2]["output_dimension"], 1024)
        self.assertTrue(calls[1][2]["truncation"])

        # Query mode sends input_type="query"
        calls.clear()
        semantic_index.embed_texts(["my query"], input_type="query", http_post=fake_post)
        self.assertEqual(calls[0][2]["input_type"], "query")

        # Non-Voyage endpoint omits input_type & output_dimension
        with mock.patch.dict(os.environ, {
            "EMBED_BASE_URL": "http://localhost:11434/v1",
            "EMBED_MODEL": "nomic-embed-text",
            "EMBED_DIMENSIONS": "",
        }):
            calls.clear()
            semantic_index.embed_texts(["hello"], input_type="document", http_post=fake_post)
            self.assertNotIn("input_type", calls[0][2])
            self.assertNotIn("output_dimension", calls[0][2])

    def test_voyage_rerank_and_fallback(self):
        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            return _fake_resp(200, {
                "data": [
                    {"index": 1, "relevance_score": 0.91},
                    {"index": 0, "relevance_score": 0.42},
                ]
            })

        res = reranker.rerank("policy tips", ["doc0", "doc1", "doc2"], top_k=2, http_post=fake_post)
        self.assertEqual(captured["url"], "https://api.voyageai.com/v1/rerank")
        self.assertEqual(captured["json"]["model"], "rerank-3")
        self.assertEqual(captured["json"]["top_k"], 2)
        self.assertFalse(captured["json"]["return_documents"])
        self.assertEqual(res, [(1, 0.91), (0, 0.42)])

        # Timeout/error returns None cleanly
        def boom(*a, **kw):
            raise TimeoutError("timed out")
        self.assertIsNone(reranker.rerank("q", ["d0"], top_k=1, http_post=boom))
        self.assertIsNone(reranker.rerank("q", ["d0"], top_k=1, http_post=lambda *a, **kw: _fake_resp(500, text="err")))

    def test_filter_before_topk_and_hybrid_rerank_threshold(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            chunks = [
                lexical_index.Chunk(path="Work/A.md", heading="Sec", text="unrelated noise one two three",
                                    content_date="2026-10-01", content_ts=1.0, index_text="Work A noise"),
                lexical_index.Chunk(path="Work/B.md", heading="Sec", text="target purview encryption rule note",
                                    content_date="2026-11-01", content_ts=2.0, index_text="Work B purview"),
            ]
            lex = lexical_index.LexicalIndex(chunks)
            sem = semantic_index.SemanticIndex(db_path=os.path.join(tmp.name, "sem.db"))

            # Vector for A is higher cosine than B, but mask restricts to B only!
            def fake_http(url, headers=None, json=None, timeout=None):
                vecs = []
                for t in json["input"]:
                    if "noise" in t or "Work A" in t:
                        vecs.append([1.0, 0.0])
                    elif "purview" in t or "Work B" in t:
                        vecs.append([0.6, 0.8])
                    else:
                        vecs.append([0.99, 0.14])  # query closest to A
                return _fake_resp(200, {"data": [{"index": i, "embedding": v} for i, v in enumerate(vecs)]})

            sem.sync(chunks, http_post=fake_http)
            h_b = semantic_index._chunk_hash(chunks[1])
            masked = sem.rank("query", depth=1, allowed_hashes={h_b}, min_score=0.25, http_post=fake_http)
            self.assertEqual([h for h, _ in masked], [h_b])

            hyb = semantic_index.HybridIndex(lex, sem)
            # Wrap searches in mocked sem.rank (zero network calls in unit tests).
            with mock.patch.object(sem, "rank", return_value=[(h_b, 0.72)]):
                # Low rerank scores -> [LOW CONFIDENCE] warning banner
                low_out = hyb.search("purview", rerank_fn=lambda q, docs, top_k=8: [(0, 0.05)])
                self.assertIn("[LOW CONFIDENCE", low_out)

                # Reranker returns None -> graceful RRF fallback
                fb_out = hyb.search("purview", rerank_fn=lambda q, docs, top_k=8: None)
                self.assertIn("rerank-fallback", fb_out)
                self.assertIn("Work/B.md", fb_out)
                # Multi-query mode works seamlessly
                mq_out = hyb.search("purview", queries=["encryption rule"], rerank_fn=lambda q, docs, top_k=8: [(0, 0.88)])
                self.assertIn("rerank/", mq_out)

            # Status exposes no secrets
            st = hyb.status_dict()
            self.assertEqual(st["mode"], "hybrid+rerank")
            self.assertNotIn("pa-test-secret", json.dumps(st))
        finally:
            tmp.cleanup()


class TestGroundingAndCitationVerification(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        _write(self.vault, "Work/Note.md",
               "# Note\n\n## Alpha\nThe deadline is 2026-12-30 and budget is SGD 42000 for pilot phase.\n\n"
               "## Beta\nSecond section holds OK status.\n")
        self.vw = _import_vault_web(self.vault, os.path.join(self.tmp.name, "s.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_finish_tool_schema_and_snippet_verification(self):
        props = vault_qa.FINISH_TOOL["function"]["parameters"]["properties"]
        self.assertIn("confidence", props)
        self.assertIn("section", props["citations"]["items"]["properties"])

        with open(os.path.join(self.vault, "Work/Note.md")) as f:
            content = f.read()

        # Short snippets are actually verified (no auto-pass!)
        self.assertFalse(self.vw._snippet_verified("NOPE", content))
        self.assertTrue(self.vw._snippet_verified("OK", content, section="Beta"))
        self.assertFalse(self.vw._snippet_verified("", content))

        # Ellipsis elided snippet passes in-order, fails out-of-order
        self.assertTrue(self.vw._snippet_verified("deadline is 2026-12-30 ... SGD 42000", content, section="Alpha"))
        self.assertFalse(self.vw._snippet_verified("SGD 42000 ... deadline is 2026-12-30", content))

        # Unread tracking
        cites = [{"path": "Work/Note.md", "section": "Alpha", "snippet": "budget is SGD 42000"}]
        self.vw._verify_citations(cites, read_files=set())
        self.assertTrue(cites[0]["verified"])
        self.assertTrue(cites[0]["unread"])

        cites2 = [{"path": "Work/Note.md", "section": "Alpha", "snippet": "budget is SGD 42000"}]
        self.vw._verify_citations(cites2, read_files={"work/note.md"})
        self.assertTrue(cites2[0]["verified"])
        self.assertNotIn("unread", cites2[0])


class TestDefragVault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        _write(self.vault, "Finance/M365 renewal 2026-08-16.md",
               "# M365 renewal 2026-08-16\n<!-- personal-email:m1@example -->\nRenewed SGD 18.50.\n")
        _write(self.vault, "Finance/M365 renewal 2026-09-16.md",
               "# M365 renewal 2026-09-16\n<!-- personal-email:m2@example -->\n**Correction (2026-09-17):** SGD 19.00.\n")
        _write(self.vault, "Work/Rule-One.md", "# Rule One\nTrackingID_2612140030002324 details alpha beta.\n")
        _write(self.vault, "Work/Rule_One.md", "# Rule One\nTrackingID_2612140030002324 details alpha beta extra.\n")
        _write(self.vault, "Work/Hub.md", "# Hub\nLonger hub note mentioning TrackingID_2612140030002324. " + "word " * 50)
        _write(self.vault, "Stray invoice 2026-12.md", "# Stray invoice\nPaid invoice.\n")
        _write(self.vault, "Food and Cooking/Pasta.md", "# Pasta\nBoil water.\n")
        _write(self.vault, "Other/Tiny.md", "Stub.")
        _write(self.vault, "Daily jounal/2026-09-16 (Sep) Wednesday.md",
               "## Personal 🎉:\n1. Paid [[M365 renewal 2026-09-16|Sep renewal]] and see [[Rule-One#Details]] and [[M365 renewal 2026-08-16]].\n"
               "2. Also check [[M365 renewl 2026-08-16]].\n")
        _write(self.vault, "A/HTTP.md", "HTTP A")
        _write(self.vault, "B/HTTP.md", "HTTP B")

    def tearDown(self):
        self.tmp.cleanup()

    def test_dry_run_is_readonly_and_detects_all_categories(self):
        before = sorted(os.path.relpath(os.path.join(r, f), self.vault)
                        for r, _, fs in os.walk(self.vault) for f in fs)
        report = defrag_vault.scan_vault(self.vault)
        after = sorted(os.path.relpath(os.path.join(r, f), self.vault)
                       for r, _, fs in os.walk(self.vault) for f in fs)
        self.assertEqual(before, after)

        kinds = set(report["summary"]["actions_by_kind"])
        for expected in ("recurring_series", "near_duplicates", "ticket_clusters",
                         "misplaced_notes", "orphan_and_stub_triage", "link_hygiene"):
            self.assertIn(expected, kinds)
        # All actions default to approved=False
        self.assertTrue(all(a["approved"] is False for a in report["actions"]))

    def test_apply_lossless_merge_and_link_rewrite(self):
        report = defrag_vault.scan_vault(self.vault)
        for a in report["actions"]:
            if a["kind"] in ("recurring_series", "misplaced_notes"):
                a["approved"] = True
            if a["kind"] == "near_duplicates" and a.get("subtype") == "collision":
                a["approved"] = True
        plan_path = os.path.join(self.tmp.name, "plan.json")
        backup_dir = os.path.join(self.tmp.name, "backups")
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(report, f)

        result = defrag_vault.apply_plan(
            self.vault, plan_path, backup_dir=backup_dir,
            lock_file=os.path.join(self.tmp.name, "ingest.lock"),
        )
        self.assertGreaterEqual(result["applied"], 3)
        self.assertTrue(os.path.isdir(result["backup"]))

        # Canonical log preserves idempotency markers & Correction lines losslessly
        log_path = os.path.join(self.vault, "Finance/M365 renewal log.md")
        self.assertTrue(os.path.isfile(log_path))
        with open(log_path, encoding="utf-8") as f:
            log_text = f.read()
        self.assertIn("<!-- personal-email:m1@example -->", log_text)
        self.assertIn("<!-- personal-email:m2@example -->", log_text)
        self.assertIn("**Correction (2026-09-17):** SGD 19.00.", log_text)

        # Merged source archived reversibly under backup/archived-merged/
        self.assertFalse(os.path.exists(os.path.join(self.vault, "Finance/M365 renewal 2026-08-16.md")))
        self.assertTrue(os.path.isfile(os.path.join(result["backup"], "archived-merged/Finance/M365 renewal 2026-08-16.md")))

        # Vault-wide wikilink rewrite updated plain + aliased + heading links
        with open(os.path.join(self.vault, "Daily jounal/2026-09-16 (Sep) Wednesday.md"), encoding="utf-8") as f:
            daily = f.read()
        self.assertIn("[[M365 renewal log|Sep renewal]]", daily)
        self.assertIn("[[M365 renewal log]]", daily)
        self.assertIn("[[Rule-One#Details]]", daily)

        # Stray note and overlapping folder moved cleanly
        self.assertTrue(os.path.isfile(os.path.join(self.vault, "Finance/Stray invoice 2026-12.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.vault, "Hobbies/Food and Cooking/Pasta.md")))


if __name__ == "__main__":
    unittest.main()
