"""Unit tests for the revamped web UI backend routes & helpers:
- GET /api/note (strict containment, symlink escape, non-md refusal, exclusions)
- GET /api/meta (dynamic folders + retrieval/reranker metadata)
- Static asset Cache-Control: no-cache headers
- POST /api/chat per-turn filters (prefix-cache invariant), trace+scores, edit_turn_index concurrency guard
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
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
import lexical_index  # noqa: E402
import vault_qa  # noqa: E402


def _write(root, rel, content):
    full = os.path.join(root, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
    return full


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
        mod.store.DB_PATH = db_path
        mod.store.init()
        mod._INDEX_CACHE.update(sig=None, index=None, searcher=None)
        mod.SESSIONS.clear()
        return mod
    import vault_web
    return vault_web


def _unpack(resp):
    """Normalize stubbed jsonify/Response return values into (data, status)."""
    if isinstance(resp, tuple) and len(resp) == 2 and isinstance(resp[1], int):
        return resp[0], resp[1]
    return resp, 200


class TestNoteEndpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        self.outside = os.path.join(self.tmp.name, "staging")
        os.makedirs(self.vault)
        os.makedirs(self.outside)
        self.old_vault = cal.VAULT_DIR
        self.old_env_ex = os.environ.get("VAULT_QA_EXCLUDE_DIRS")
        os.environ["VAULT_QA_EXCLUDE_DIRS"] = "Templates,Private/Notes"

        _write(self.vault, "Work/CDLP/Purview note.md",
               "---\ntags: [purview]\n---\n# Purview Policy Tips\n\nBody text here.\n")
        _write(self.vault, "Daily jounal/2026-12-20 (Dec) Sunday.md",
               "No H1 heading here, just content.\n")
        _write(self.vault, "secret.txt", "not markdown")
        _write(self.vault, "Raw Digests/d.md", "raw digest")
        _write(self.vault, "Raw Email/e.md", "raw email")
        _write(self.vault, "Raw Chats/c.md", "raw chat")
        _write(self.vault, "Raw Digests/Filing Log.md", "log")
        _write(self.vault, "Work/Filing Log.md", "nested log")
        _write(self.vault, "Filing_Rules.md", "rules")
        _write(self.vault, "Attachments/a.md", "att")
        _write(self.vault, "smart-chats/s.md", "sc")
        _write(self.vault, ".obsidian/o.md", "obs")
        _write(self.vault, "Templates/t.md", "tmpl")
        _write(self.vault, "Private/Notes/p.md", "priv")
        self.outside_note = _write(self.outside, "digest.md", "OUTSIDE_SECRET")
        self.symlink_path = os.path.join(self.vault, "Work/escape.md")
        os.symlink(self.outside_note, self.symlink_path)

        self.vw = _import_vault_web(self.vault, os.path.join(self.tmp.name, "sessions.db"))

    def tearDown(self):
        cal.VAULT_DIR = self.old_vault
        if self.old_env_ex is None:
            os.environ.pop("VAULT_QA_EXCLUDE_DIRS", None)
        else:
            os.environ["VAULT_QA_EXCLUDE_DIRS"] = self.old_env_ex
        self.tmp.cleanup()

    def _call_note(self, path):
        with mock.patch.object(self.vw, "request", types.SimpleNamespace(args={"path": path})):
            return _unpack(self.vw.get_note())

    def test_valid_note_and_missing_md_suffix(self):
        data, code = self._call_note("Work/CDLP/Purview note.md")
        self.assertEqual(code, 200)
        self.assertEqual(data["path"], "Work/CDLP/Purview note.md")
        self.assertEqual(data["title"], "Purview Policy Tips")
        self.assertIn("Body text here.", data["content"])
        self.assertIsInstance(data["mtime"], float)

        # Without .md suffix + fallback title to filename stem
        data2, code2 = self._call_note("Daily jounal/2026-12-20 (Dec) Sunday")
        self.assertEqual(code2, 200)
        self.assertEqual(data2["path"], "Daily jounal/2026-12-20 (Dec) Sunday.md")
        self.assertEqual(data2["title"], "2026-12-20 (Dec) Sunday")

    def test_traversal_symlink_and_non_md_blocked(self):
        for bad in (
            "../staging/digest.md",
            "Work/../../staging/digest.md",
            self.outside_note,
            "Work/escape.md",
            "Work/escape",
        ):
            _data, code = self._call_note(bad)
            self.assertEqual(code, 403, f"expected 403 for {bad}, got {code}")

        _data, code = self._call_note("secret.txt")
        self.assertIn(code, (403, 404))

        _data, code = self._call_note("Work/does-not-exist.md")
        self.assertEqual(code, 404)

        _data, code = self._call_note("")
        self.assertEqual(code, 400)

    def test_all_excluded_surfaces_return_403(self):
        for forbidden in (
            "Raw Digests/d.md",
            "Raw Email/e.md",
            "Raw Chats/c.md",
            "Raw Digests/Filing Log.md",
            "Work/Filing Log.md",
            "Filing_Rules.md",
            "Attachments/a.md",
            "smart-chats/s.md",
            ".obsidian/o.md",
            "Templates/t.md",
            "Private/Notes/p.md",
        ):
            _data, code = self._call_note(forbidden)
            self.assertEqual(code, 403, f"expected 403 for {forbidden}, got {code}")


class TestMetaAndCacheHeaders(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        _write(self.vault, "Work/a.md", "# A\nwork alpha")
        _write(self.vault, "Work/b.md", "# B\nwork beta")
        _write(self.vault, "Work/c.md", "# C\nwork gamma")
        _write(self.vault, "Daily jounal/2026-12-20.md", "# D\ndaily")
        _write(self.vault, "Raw Digests/r.md", "raw")
        _write(self.vault, "Templates/t.md", "tmpl")
        self.old_vault = cal.VAULT_DIR
        self.old_env_ex = os.environ.get("VAULT_QA_EXCLUDE_DIRS")
        os.environ["VAULT_QA_EXCLUDE_DIRS"] = "Templates"
        self.vw = _import_vault_web(self.vault, os.path.join(self.tmp.name, "sessions.db"))

    def tearDown(self):
        cal.VAULT_DIR = self.old_vault
        if self.old_env_ex is None:
            os.environ.pop("VAULT_QA_EXCLUDE_DIRS", None)
        else:
            os.environ["VAULT_QA_EXCLUDE_DIRS"] = self.old_env_ex
        self.tmp.cleanup()

    def test_meta_includes_dynamic_folders_and_retrieval_info(self):
        data, code = _unpack(self.vw.meta())
        self.assertEqual(code, 200)
        self.assertEqual(data["notes"], 4)
        self.assertEqual(
            data["folders"],
            [{"name": "Work", "count": 3}, {"name": "Daily jounal", "count": 1}],
        )
        folder_names = [f["name"] for f in data["folders"]]
        self.assertNotIn("Raw Digests", folder_names)
        self.assertNotIn("Templates", folder_names)
        self.assertIn("mode", data["retrieval"])
        self.assertIn("reranker", data["retrieval"])

    def test_static_cache_control_headers(self):
        for path in ("/", "/index.html", "/css/chat.css", "/js/main.js", "/js/ui/drawer.js"):
            resp = types.SimpleNamespace(headers={})
            with mock.patch.object(self.vw, "request", types.SimpleNamespace(path=path)):
                self.vw._set_static_cache_headers(resp)
            self.assertEqual(resp.headers.get("Cache-Control"), "no-cache", f"missing no-cache on {path}")

        for path in ("/api/meta", "/icons/icon-192.png", "/manifest.webmanifest"):
            resp = types.SimpleNamespace(headers={})
            with mock.patch.object(self.vw, "request", types.SimpleNamespace(path=path)):
                self.vw._set_static_cache_headers(resp)
            self.assertNotIn("Cache-Control", resp.headers, f"unexpected no-cache on {path}")


class TestChatFiltersTraceAndEdit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = os.path.join(self.tmp.name, "vault")
        _write(self.vault, "Work/Alpha.md", "# Alpha\nPurview policy tip details for wave 1.\n")
        _write(self.vault, "Daily jounal/2026-12-20.md", "# Daily\nCoffee and errands.\n")
        _write(self.vault, "Raw Digests/secret.md", "raw secret")
        self.old_vault = cal.VAULT_DIR
        self.vw = _import_vault_web(self.vault, os.path.join(self.tmp.name, "sessions.db"))

    def tearDown(self):
        cal.VAULT_DIR = self.old_vault
        self.tmp.cleanup()

    def test_parse_search_trace_result_extracts_scores(self):
        sample = (
            "[LOW CONFIDENCE: all candidates scored below rerank threshold 0.35]\n"
            "Work/CDLP/Purview note.md (Section > Sub)  [date 2026-12-16, rerank/lexical+semantic 0.873]\n"
            "Snippet text here.\n"
            "---\n"
            "Daily jounal/2026-12-15.md (Work)  [lexical 2.41]\n"
            "More text.\n"
            "---"
        )
        parsed = self.vw._parse_search_trace_result(sample)
        self.assertTrue(parsed["low_confidence"])
        self.assertEqual(parsed["hits"], 2)
        self.assertEqual(parsed["top_scores"][0]["path"], "Work/CDLP/Purview note.md")
        self.assertAlmostEqual(parsed["top_scores"][0]["score"], 0.873)
        self.assertEqual(parsed["top_scores"][0]["method"], "rerank/lexical+semantic")
        self.assertEqual(parsed["top_scores"][1]["path"], "Daily jounal/2026-12-15.md")
        self.assertAlmostEqual(parsed["top_scores"][1]["score"], 2.41)

        empty = self.vw._parse_search_trace_result("No relevant chunks found.")
        self.assertEqual(empty, {"hits": 0, "low_confidence": False, "top_scores": []})

    def test_validate_filters_blocks_excluded_and_invalid(self):
        clean, err = self.vw._validate_filters({"path_prefix": "Work", "date_from": "2026-11-01"})
        self.assertIsNone(err)
        self.assertEqual(clean, {"path_prefix": "Work/", "date_from": "2026-11-01"})

        _c, err_ex = self.vw._validate_filters({"path_prefix": "Raw Digests/"})
        self.assertEqual(err_ex[1], 403)

        _c, err_trav = self.vw._validate_filters({"path_prefix": "../staging"})
        self.assertEqual(err_trav[1], 400)

        _c, err_date = self.vw._validate_filters({"date_from": "bad-date"})
        self.assertEqual(err_date[1], 400)

        _c, err_range = self.vw._validate_filters({"date_from": "2026-12-10", "date_to": "2026-12-01"})
        self.assertEqual(err_range[1], 400)

    def test_filters_preserve_system_prompt_and_persist_trace_with_scores(self):
        sid, session = self.vw.get_or_create_session(None)
        orig_sys = session["messages"][0]["content"]
        captured_args = {}

        def fake_run_loop(client, model, messages, tools, handlers, **kw):
            captured_args["sys"] = messages[0]["content"]
            captured_args["user"] = messages[-1]["content"]
            # Exercise wrapped search_relevant and read_file handlers
            with mock.patch.object(
                session["lexical_index"], "search",
                side_effect=lambda *a, **kw: (
                    captured_args.update(search_kw=kw) or
                    "Work/Alpha.md (Alpha)  [date 2026-12-10, rerank/hybrid 0.912]\nPurview snippet.\n---"
                ),
            ):
                handlers["search_relevant"]({"query": "purview"})
            handlers["read_file"]({"path": "Work/Alpha.md"})
            return {"answer": "Found [1].", "confidence": "high", "sources": ["Work/Alpha.md"], "citations": []}

        req_body = {
            "session_id": sid,
            "message": "Check purview",
            "filters": {"path_prefix": "Work/", "date_from": "2026-11-01"},
        }
        with mock.patch.object(self.vw.cal, "run_loop", side_effect=fake_run_loop), \
             mock.patch.object(self.vw, "request", types.SimpleNamespace(get_json=lambda **kw: req_body)):
            gen, _kw = self.vw.chat()
            frames = list(gen)

        # System prompt prefix-cache invariant preserved byte-for-byte!
        self.assertEqual(captured_args["sys"], orig_sys)
        self.assertEqual(session["messages"][0]["content"], orig_sys)
        self.assertIn("folder='Work/'", captured_args["user"])
        self.assertEqual(captured_args["search_kw"]["path_prefix"], "Work/")
        self.assertEqual(captured_args["search_kw"]["date_from"], "2026-11-01")

        # Trace persisted with top_scores
        ans = [e for e in session["transcript"] if e["type"] == "answer"][-1]
        self.assertEqual(ans["trace"]["queries_count"], 1)
        self.assertEqual(ans["trace"]["notes_read"], ["Work/Alpha.md"])
        search_step = next(s for s in ans["trace"]["steps"] if s["tool"] == "search_relevant")
        self.assertEqual(search_step["top_scores"][0]["score"], 0.912)
        self.assertTrue(any("event: answer" in f for f in frames))

    def test_edit_turn_index_truncates_safely_and_guards_concurrent_run(self):
        sid, session = self.vw.get_or_create_session(None)
        orig_sys = session["messages"][0]["content"]
        session["messages"].extend([
            {"role": "user", "content": "First Q"},
            {"role": "assistant", "content": "First A"},
            {"role": "user", "content": "Second Q"},
            {"role": "assistant", "content": "Second A"},
        ])
        session["transcript"].extend([
            {"type": "user", "text": "First Q"},
            {"type": "answer", "answer": "First A"},
            {"type": "user", "text": "Second Q"},
            {"type": "answer", "answer": "Second A"},
        ])
        session["title"] = "First Q"

        # Simulate active concurrent run -> edit_turn_index MUST return 409 without mutating!
        session["run"] = {"done": False, "lock": threading.Lock()}
        req_edit = {"session_id": sid, "message": "Edited First Q", "edit_turn_index": 0}
        with mock.patch.object(self.vw, "request", types.SimpleNamespace(get_json=lambda **kw: req_edit)):
            data, code = _unpack(self.vw.chat())
        self.assertEqual(code, 409)
        self.assertEqual(len(session["transcript"]), 4)
        self.assertEqual(session["transcript"][0]["text"], "First Q")

        # Once done, edit_turn_index=0 truncates cleanly and leaves messages[0] byte-identical
        session["run"]["done"] = True
        with mock.patch.object(
            self.vw.cal, "run_loop",
            return_value={"answer": "New A", "confidence": "high"},
        ), mock.patch.object(
            self.vw, "request", types.SimpleNamespace(get_json=lambda **kw: req_edit)
        ):
            gen, _kw = self.vw.chat()
            list(gen)

        self.assertEqual(session["messages"][0]["content"], orig_sys)
        self.assertEqual(session["title"], "Edited First Q")
        user_entries = [e["text"] for e in session["transcript"] if e["type"] == "user"]
        self.assertEqual(user_entries, ["Edited First Q"])
        ans_entries = [e["answer"] for e in session["transcript"] if e["type"] == "answer"]
        self.assertEqual(ans_entries, ["New A"])


if __name__ == "__main__":
    unittest.main()
