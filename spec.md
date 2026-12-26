# Project Specification & Architectural Blueprint

This document serves as the absolute source of truth for the `obsidian-importer` project. Any LLM picking up this repository should read this document first to understand the system architecture, constraints, and filing logic.

## 1. System Overview
The goal of this project is to run a **fully automated, headless, nightly pipeline** that ingests daily Microsoft Copilot summary emails (digests), extracts the structured knowledge, and uses an autonomous LLM agent to logically file that knowledge into a local Obsidian vault (`Galaxy Brain`). 

The system runs completely unattended inside Docker Compose services (`copilot-digest-pipeline` with `supercronic`, `copilot-digest-obsidian`, `copilot-digest-whatsapp-bridge`, and `copilot-digest-vault-qa`).

## 2. Key Components & File Structure
*   **`.env` / `docker-compose.yml`**: Defines the environment variables and container mounts. The pipeline container binds the local data directory to `/work` and an isolated Docker volume (`obsidian_only_vault`) to `/vault`. A standalone Obsidian container provides GUI access to this isolated vault via VNC (port 3000).
*   **`scripts/run-ingest.sh`** (+ thin wrapper **`scripts/run-digest.sh`**): Generic multi-source ingestion orchestrator (`digest`, `personal`, `telegram`, `whatsapp`), serialized on `/work/ingest.lock`.
    *   Re-reads live `.env` at run start (`scripts/env_refresh.sh`) so dashboard saves take effect without container recreates.
    *   Takes incremental `rsync` snapshots of the vault before any operations (for safety).
    *   Runs the source fetcher (`fetch_digest.py`, `fetch_inbox.py`, `fetch_telegram.py`, `fetch_whatsapp.py`), stages markdown + `pending_ids.txt`, and builds `/work/staging/.../vault_index.txt`.
    *   Invokes the LLM Agent (`custom_agent_loop.py`) to triage and file entries.
    *   On live runs (`DRY_RUN=0` / `<SOURCE>_DRY_RUN=0`), archives raw batches (`Raw Digests/`, `Raw Email/`, `Raw Chats/`), appends a wikilinked `Filing Log.md` entry, runs `verify_filing.py`, and commits the ledger/watermark only on success.
*   **`bridge/`** (`copilot-digest-whatsapp-bridge`): Always-on Node/Baileys linked-device bridge that passively records WhatsApp messages under `data/whatsapp/` for nightly filing.
*   **`scripts/run-stitch.sh`** + **`prompt_stitch.txt` / `prompt_stitch_dry_run.txt`**: Nightly cross-source correlation pass over notes touched in the last 24h (cross-links related notes; proposes duplicate merges to `data/staging/stitch/proposed.md` without applying merges).
*   **`scripts/custom_agent_loop.py`**: A custom, standalone Python tool-calling harness. It interfaces with any OpenAI-compatible API (e.g., DeepSeek, OpenRouter, Ollama) via the `openai` SDK, exposing file-system tools so the LLM can explore the vault and write files. Its `run_loop()` is reused by the other agents below.
*   **`scripts/vault_qa.py`**: Shared read-only Q&A logic (vault index, system prompt, tool/handler filtering, and configurable `VAULT_QA_EXCLUDE_DIRS` folder exclusions) used by both `ask_vault.py` and `vault_web.py` — never exposes write/edit tools.
*   **`scripts/ask_vault.py`** (+ `./ask.sh` host wrapper): One-shot CLI Q&A over the vault, built on `vault_qa.py`.
*   **`scripts/lexical_index.py`** + **`scripts/semantic_index.py`**: In-memory BM25 lexical search over chunked vault text (`rank_bm25`, recency-weighted and raw-archive-demoted) plus optional SQLite-cached embedding search fused via Reciprocal Rank Fusion (`EMBED_BASE_URL` / `EMBED_MODEL`), exposed as `search_relevant`. Respects `VAULT_QA_EXCLUDE_DIRS` in chat.
*   **`scripts/vault_web.py`** (+ `scripts/web/index.html`): Persistent NotebookLM-style chat web UI over `vault_qa.py`, served via Flask/waitress. Multi-turn per-session history, Server-Sent-Events progress streaming, `obsidian://` source citation links. Runs as its own `vault-qa` Compose service on port 8420.
*   **`scripts/run-weekly.sh`** + **`prompt_weekly_rollup.txt`**: Sunday-evening cron job that synthesizes the week's daily notes into a create-only "Weekly Review YYYY-Wnn" note. Skips when `DRY_RUN=1`.
*   **`scripts/filing_report.py`**: Parses an agent run log's final `finish` JSON into a one-line summary for ntfy and appends a wikilinked audit line to `Raw Digests/Filing Log.md` in the vault.
*   **`prompt_template.txt` & `prompt_dry_run.txt`**: The system instructions fed to the LLM agent. These contain strict behavioral rules for how data should be interpreted and filed.

## 3. Agent Tooling Capabilities
`custom_agent_loop.py` is the sole agent harness. It grants the LLM the following JSON-schema tools:
*   `read_file(path)`: Reads content of a specified file.
*   `glob_search(pattern)`: Searches for files matching a path pattern (e.g., `*Purview*.md`).
*   `grep_search(query)`: Performs regex searches inside the content of all markdown files.
*   `write_file(path, content)`: Creates a new file or overwrites an existing one. (Restricted to `proposed.md` and `Filing_Rules.md` during Dry Runs).
*   `edit_file(path, old_string, new_string)`: Performs precise string replacements on an existing file without having to rewrite the entire document.
*   `finish(status, work_date, files_touched, entries_filed, sections)`: **REQUIRED.** The agent must call this tool to yield control back to the orchestrator script with a structured JSON payload indicating completion.

## 4. Business Logic: The Filing Rules
To ensure the Obsidian vault remains useful and organized, the LLM agent is strictly bound to the following constraints (enforced via `prompt_template.txt`):

1.  **Lossless Preservation (No Summarization):** The agent MUST NOT summarize, compress, or omit any operational details. Technical parameters, exact error messages, pending action items, and names of individuals (e.g., "Sandeep Sheshappa") must be fully retained.
2.  **Aggressive Note Granularity:** Note titles must be highly specific to the distinct issue, task, or topic.
    *   **Rule:** The agent MUST NEVER lump specific scenarios, tests, or incidents into generic umbrella notes. 
    *   **Example:** If testing a specific RNS policy tip, the agent must CREATE a new note `Work/CDLP/Testing/Purview/RNS global policy tip testing.md`, and MUST NOT append to a generic `Purview policy tips limitation.md`.
3.  **Idempotency & Context Awareness:** The agent uses `vault_index.txt` to check for existing notes. It should intelligently decide to update a highly-specific existing note if the context matches exactly, otherwise, it defaults to creating a new specific note.
4.  **Global Linking:** The agent should proactively introduce Obsidian wikilinks (`[[Concept Name]]`) to connect related entities globally across the vault (e.g., linking a support ticket to an architectural design note).
5.  **Unambiguous Dates:** All dates generated by the agent must use the unambiguous format `YYYY-MM-DD (MMM)` (e.g., `2026-07-03 (Jul)`) to ensure automated chronological sorting in Obsidian while avoiding DD/MM vs MM/DD confusion.

## 5. Deployment Lifecycle
Because the Dockerfile uses `COPY scripts/ ./scripts/`, any modifications made to the shell or python scripts on the host machine **will not take effect** in the running container until the image is rebuilt. 
*   **To apply script changes:** Run `./update.sh` — pulls, rebuilds, restarts, and verifies config/vault-path drift in one step.
*   **Dry Run Mode (`DRY_RUN=1`):** The agent operates normally but its write permissions are restricted. It can only output its final proposed markdown structure to `data/staging/proposed.md`. The vault is untouched.
*   **Production Mode (`DRY_RUN=0`):** The agent writes directly to the vault. The orchestrator handles backups and archives the raw digest.
