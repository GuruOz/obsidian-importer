import {
  fetchIngestStatus,
  fetchLedger,
  fetchSettingFile,
  fetchSettingsList,
  fetchTelegramChats,
  fetchTelegramStatus,
  fetchWhatsAppChats,
  fetchWhatsAppStatus,
  postTelegram,
  removeLedgerEntries,
  repairWhatsApp,
  restartSystem,
  saveSettingFile,
  startIngest,
  stopIngest,
} from "../api.js";
import { escapeHtml } from "../markdown.js";

let currentSettingFile = null;
let scheduleState = null;
let ingestPollTimer = null;
let waPollTimer = null;
let ingestSource = "personal";
let ingestLastStatus = {};
let dryDefaults = {};

const FILE_LABELS = {
  crontab: "Schedule file (crontab)",
  "prompt_template.txt": "Prompt: work digest — live",
  "prompt_dry_run.txt": "Prompt: work digest — dry run",
  "prompt_personal_email.txt": "Prompt: personal email — live",
  "prompt_personal_email_dry_run.txt": "Prompt: personal email — dry run",
  "prompt_telegram.txt": "Prompt: Telegram — live",
  "prompt_telegram_dry_run.txt": "Prompt: Telegram — dry run",
  "prompt_whatsapp.txt": "Prompt: WhatsApp — live",
  "prompt_whatsapp_dry_run.txt": "Prompt: WhatsApp — dry run",
  "prompt_stitch.txt": "Prompt: Stitch — live",
  "prompt_stitch_dry_run.txt": "Prompt: Stitch — dry run",
  "prompt_vault_profile.txt": "Prompt: vault profiler",
  "prompt_weekly_rollup.txt": "Prompt: weekly review",
  "data/staging/proposed.md": "Work digest proposal",
  "data/staging/personal/proposed.md": "Personal email proposal",
  "data/staging/telegram/proposed.md": "Telegram proposal",
  "data/staging/whatsapp/proposed.md": "WhatsApp proposal",
  "data/staging/stitch/proposed.md": "Stitch proposal",
};

const CATEGORIES = [
  { name: "Work Digest", blurb: "The nightly job that reads your Microsoft 365 Copilot work-summary email and files it into the vault." },
  { name: "Personal Email", blurb: "The nightly triage of your inbox: the agent skips noise (newsletters, OTPs, receipts) and files what matters. Use the Run Email Ingestion action on the left to run it on demand." },
  { name: "Telegram", blurb: "Nightly filing of your Telegram chats via a user session (Telethon). Get an API ID/hash from my.telegram.org, then log in on the Connections page. Include/exclude chats by name; copy exact names from the discovered-chats list." },
  { name: "WhatsApp", blurb: "Nightly filing of your WhatsApp chats. An always-on bridge (Baileys) captures messages after you pair your phone on the Connections page. Include/exclude chats by name. Note: WhatsApp doesn't officially support third-party clients — see the README caveat." },
  { name: "Stitch", blurb: "Nightly cross-source correlation (05:30 SGT): finds notes filed by different sources that cover the same story and links them. Starts report-only — review a few days of staging/stitch/proposed.md before turning on live links." },
  { name: "Schedule", blurb: "When the automatic jobs run. Times are in the pipeline container's timezone (Asia/Singapore by default). Schedule changes take effect after a restart — you'll be offered one when you save." },
  { name: "AI Model", blurb: "Which AI reads and files your email. Any OpenAI-compatible service works — pick a preset or fill the fields manually. A local Ollama server is free and keeps your email on your own machine." },
  { name: "Notifications", blurb: "Get a phone notification after each run via the free ntfy app. Pick any hard-to-guess topic name, subscribe to the same topic in the app, done. Leave blank to disable." },
  { name: "Microsoft Account", blurb: "How the pipeline signs in to read your mailbox (read-only access). Usually set once during setup and never touched again." },
  { name: "Chat Assistant", blurb: "The “ask your vault” chat on this page's Chat tab." },
  { name: "Safety & Backups", blurb: "A full vault snapshot is taken before every run, so mistakes are always recoverable." },
  { name: "Advanced", blurb: "Container-internal paths and plumbing. You almost never need to change these — they must match docker-compose.yml if you do." },
];

const LLM_PRESETS = [
  { name: "Ollama (local, free)", base: "http://host.docker.internal:11434/v1", model: "", modelHint: "e.g. qwen2.5:14b — must be pulled with `ollama pull` first" },
  { name: "DeepSeek", base: "https://api.deepseek.com", model: "deepseek-v4-flash" },
  { name: "OpenRouter", base: "https://openrouter.ai/api/v1", model: "", modelHint: "e.g. deepseek/deepseek-v4-flash" },
];

const CRON_JOBS = [
  { id: "digest", match: "run-digest.sh", label: "Work digest", desc: "Fetches and files the nightly Copilot digest.", weekly: false },
  { id: "personal", match: "run-ingest.sh personal", label: "Personal email triage", desc: "Triage-and-file pass over the inbox.", weekly: false },
  { id: "telegram", match: "run-ingest.sh telegram", label: "Telegram chats", desc: "Files the day's Telegram messages.", weekly: false },
  { id: "whatsapp", match: "run-ingest.sh whatsapp", label: "WhatsApp chats", desc: "Files the day's WhatsApp messages.", weekly: false },
  { id: "stitch", match: "run-stitch.sh", label: "Stitch pass", desc: "Cross-source correlation of the previous night's filings.", weekly: false },
  { id: "weekly", match: "run-weekly.sh", label: "Weekly review note", desc: "Writes the week's rollup note.", weekly: true },
];
const DOW_NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

const envSchema = {
  DIGEST_FROM: { label: "Sender address", category: "Work Digest", type: "text", default: "", desc: "Only email from this address is treated as a work digest." },
  DIGEST_SUBJECT_PATTERN: { label: "Subject filter (optional)", category: "Work Digest", type: "text", default: "", desc: "Only subjects matching this pattern count. Leave blank to accept any subject from the sender." },
  DIGEST_NOTE_SUBJECT_PATTERN: { label: "Ad-hoc note subject filter", category: "Work Digest", type: "text", default: "obsidian note", desc: "Emails from the same sender whose subject matches this are filed as free-form work notes (daily journal + topic notes) instead of being parsed as a daily summary. Route them into the same mail folder. Blank disables ad-hoc notes." },
  DIGEST_FOLDER: { label: "Mail folder", category: "Work Digest", type: "text", default: "Inbox/CopilotDigest", desc: "The Outlook folder the digest lands in. Use \"Inbox\" if you don't have a rule moving digests into a folder." },
  DRY_RUN: { label: "Dry run — propose only", category: "Work Digest", type: "toggle", default: "1", desc: "When on, the digest job writes its filing plan to a proposal (see Review Proposals on the left) instead of changing the vault. Turn off to file for real. Governs only the work digest — every other source has its own dry-run switch. Saving applies from the next run — no restart needed." },
  DIGEST_MAX_LOOPS: { label: "Agent step budget (loops)", category: "Work Digest", type: "number", default: "60", desc: "Max tool-calling turns the filing agent gets. Real digests regularly exhaust 30 (the run then shows as \"unreported\" in the Filing Log), so 60 is the recommended working value. More loops = more tokens, but only when used." },

  PERSONAL_MAIL_DRY_RUN: { label: "Dry run — propose only", category: "Personal Email", type: "toggle", default: "1", desc: "Independent of the work digest's dry run, so one can go live while the other still proposes. Dry runs leave no trace — nothing is marked as processed. Saving applies from the next run — no restart needed." },
  PERSONAL_MAIL_MAX_LOOPS: { label: "Agent step budget (loops)", category: "Personal Email", type: "number", default: "30", desc: "Max tool-calling turns the triage/filing agent gets per pass. More loops = more tokens." },
  PERSONAL_MAIL_FOLDER: { label: "Mail folder", category: "Personal Email", type: "text", default: "Inbox", desc: "The folder to triage. Nested folders are written \"Parent/Child\"." },
  PERSONAL_MAIL_MAX_PER_RUN: { label: "Max emails per run", category: "Personal Email", type: "number", default: "25", desc: "A backlog drains at this pace per nightly run. The Run Email Ingestion action can drain a whole backlog at once." },
  PERSONAL_MAIL_LOOKBACK_DAYS: { label: "Lookback (days)", category: "Personal Email", type: "number", default: "0", desc: "How far before setup to backfill. 0 = only mail arriving after setup. Raising it backfills older mail; already-processed email is never re-filed." },

  TELEGRAM_API_ID: { label: "API ID", category: "Telegram", type: "text", default: "", desc: "From https://my.telegram.org → API development tools. Required to connect." },
  TELEGRAM_API_HASH: { label: "API hash", category: "Telegram", type: "password", default: "", desc: "The API hash paired with the API ID above. Treated as a secret." },
  TELEGRAM_DRY_RUN: { label: "Dry run — propose only", category: "Telegram", type: "toggle", default: "1", desc: "When on, Telegram filing writes a proposal instead of changing the vault. Independent of the other sources (the Work Digest dry-run switch does not apply here). Saving applies from the next run — no restart needed." },
  TELEGRAM_INCLUDE_CHATS: { label: "Include chats", category: "Telegram", type: "text", default: "", desc: "Comma-separated chat titles, @usernames, or numeric ids. A non-empty list is an allowlist (only these are filed; named chats override the type toggles below). Copy exact names from the Connections page." },
  TELEGRAM_EXCLUDE_CHATS: { label: "Exclude chats", category: "Telegram", type: "text", default: "", desc: "Comma-separated titles / @usernames / ids to always skip." },
  TELEGRAM_INCLUDE_GROUPS: { label: "Include groups", category: "Telegram", type: "toggle", default: "1", desc: "File messages from group chats (one-to-one chats are always included)." },
  TELEGRAM_INCLUDE_CHANNELS: { label: "Include channels", category: "Telegram", type: "toggle", default: "0", desc: "File broadcast-channel posts. Usually noise — off by default." },
  TELEGRAM_INCLUDE_BOTS: { label: "Include bots", category: "Telegram", type: "toggle", default: "0", desc: "File chats with bots. Usually noise — off by default." },
  TELEGRAM_MAX_PER_RUN: { label: "Max messages per run", category: "Telegram", type: "number", default: "500", desc: "A backlog drains at this pace per run/pass." },
  TELEGRAM_MAX_LOOPS: { label: "Agent step budget (loops)", category: "Telegram", type: "number", default: "60", desc: "Max tool-calling turns the filing agent gets per pass. More loops = more tokens." },
  TELEGRAM_LOOKBACK_DAYS: { label: "Lookback (days)", category: "Telegram", type: "number", default: "0", desc: "How far back the FIRST run starts. 0 = only messages arriving after setup. For a full history import, use the Run Ingestion action with a start date (or set a start date below)." },
  TELEGRAM_LLM_BASE_URL: { label: "Base URL", category: "Telegram", type: "text", default: "", subhead: "Telegram AI override (optional)", desc: "Point Telegram filing at a different (even local) model — chat volume is the quota driver, so a cheaper model here saves the most. Blank uses the main AI Model." },
  TELEGRAM_LLM_API_KEY: { label: "API key", category: "Telegram", type: "password", default: "" },
  TELEGRAM_LLM_MODEL: { label: "Model name", category: "Telegram", type: "text", default: "" },

  WHATSAPP_DRY_RUN: { label: "Dry run — propose only", category: "WhatsApp", type: "toggle", default: "1", desc: "When on, WhatsApp filing writes a proposal instead of changing the vault. Independent of the other sources (the Work Digest dry-run switch does not apply here). Saving applies from the next run — no restart needed." },
  WHATSAPP_SYNC_FULL_HISTORY: { label: "Sync full history on pair", category: "WhatsApp", type: "toggle", default: "1", desc: "Ask WhatsApp to send the linked device your full history when you pair. Keep your phone online during the initial sync. Read by the bridge — applies after `docker compose up -d` on the host." },
  WHATSAPP_INCLUDE_CHATS: { label: "Include chats", category: "WhatsApp", type: "text", default: "", desc: "Comma-separated chat names or JIDs. A non-empty list is an allowlist. Copy exact names from the Connections page." },
  WHATSAPP_EXCLUDE_CHATS: { label: "Exclude chats", category: "WhatsApp", type: "text", default: "", desc: "Comma-separated names / JIDs to always skip." },
  WHATSAPP_INCLUDE_GROUPS: { label: "Include groups", category: "WhatsApp", type: "toggle", default: "1", desc: "File messages from group chats (one-to-one chats are always included)." },
  WHATSAPP_MAX_PER_RUN: { label: "Max messages per run", category: "WhatsApp", type: "number", default: "500", desc: "A backlog drains at this pace per run/pass." },
  WHATSAPP_MAX_LOOPS: { label: "Agent step budget (loops)", category: "WhatsApp", type: "number", default: "60", desc: "Max tool-calling turns the filing agent gets per pass." },
  WHATSAPP_LOOKBACK_DAYS: { label: "Lookback (days)", category: "WhatsApp", type: "number", default: "0", desc: "How far back the FIRST run starts. 0 = only messages arriving after setup. Use a start date in Run Ingestion to backfill history the bridge has captured." },
  WHATSAPP_LLM_BASE_URL: { label: "Base URL", category: "WhatsApp", type: "text", default: "", subhead: "WhatsApp AI override (optional)", desc: "Point WhatsApp filing at a different (even local) model. Blank uses the main AI Model." },
  WHATSAPP_LLM_API_KEY: { label: "API key", category: "WhatsApp", type: "password", default: "" },
  WHATSAPP_LLM_MODEL: { label: "Model name", category: "WhatsApp", type: "text", default: "" },

  STITCH_APPLY_LINKS: { label: "Apply links live", category: "Stitch", type: "toggle", default: "0", desc: "Off = report-only: findings land in staging/stitch/proposed.md, the vault is never touched. On = the agent may append \"See also\" cross-links to related notes. Note merges are always proposal-only, in both modes." },
  STITCH_MAX_TOPICS: { label: "Notes examined per run", category: "Stitch", type: "number", default: "20", desc: "How many of last night's touched notes it examines (newest first)." },
  STITCH_MAX_LOOPS: { label: "Agent step budget (loops)", category: "Stitch", type: "number", default: "40", desc: "Max tool-calling turns the stitch agent gets per run." },

  LLM_BASE_URL: { label: "Service address (base URL)", category: "AI Model", type: "text", default: "", desc: "The AI provider's OpenAI-compatible endpoint. Use a preset above or paste your provider's URL." },
  LLM_API_KEY: { label: "API key", category: "AI Model", type: "password", default: "", desc: "From your AI provider. Leave blank for a local Ollama server — local servers don't check it." },
  LLM_MODEL: { label: "Model name", category: "AI Model", type: "text", default: "", desc: "e.g. deepseek-v4-flash — or for Ollama, a model you've pulled, like qwen2.5:14b. Note: deepseek-chat and deepseek-reasoner were retired by DeepSeek on 2026-07-24 and no longer work." },
  LLM_THINKING: { label: "Thinking mode", category: "AI Model", type: "toggle", default: "1", desc: "Let the model reason before it answers. Better filing decisions, but reasoning is billed as output — so this is the main dial on your nightly cost. Ignored by models that can't think." },
  LLM_REASONING_EFFORT: { label: "Reasoning effort", category: "AI Model", type: "select", options: ["minimal", "low", "medium", "high", "max"], default: "max", desc: "How hard to think, for the nightly filing agents. Providers have different ladders and this is mapped onto each one (DeepSeek only really distinguishes high from max). The chat has its own effort picker next to the message box." },
  PERSONAL_MAIL_LLM_BASE_URL: { label: "Base URL", category: "AI Model", type: "text", default: "", subhead: "Personal email override (optional)", desc: "Personal email can use a different AI than the work digest — e.g. keep personal mail on a local Ollama model for privacy. Leave blank to use the main model above." },
  PERSONAL_MAIL_LLM_API_KEY: { label: "API key", category: "AI Model", type: "password", default: "" },
  PERSONAL_MAIL_LLM_MODEL: { label: "Model name", category: "AI Model", type: "text", default: "" },
  VAULT_QA_LLM_BASE_URL: { label: "Base URL", category: "AI Model", type: "text", default: "", subhead: "Chat assistant override (optional)", desc: "Use a stronger model for the chat than for nightly filing — chat benefits from a bigger model, filing doesn't. Leave blank to use the main model above. Applies after `docker compose up -d` on the host (the chat service reads its settings at container creation)." },
  VAULT_QA_LLM_API_KEY: { label: "API key", category: "AI Model", type: "password", default: "" },
  VAULT_QA_LLM_MODEL: { label: "Model name", category: "AI Model", type: "text", default: "" },
  EMBED_BASE_URL: { label: "Embedding service URL", category: "AI Model", type: "text", default: "", subhead: "Semantic search (optional)", desc: "Recommended: Voyage AI (https://api.voyageai.com/v1 with voyage-4-large, 1024 dims) or local Ollama (http://host.docker.internal:11434/v1 with nomic-embed-text). Leave blank to use keyword search only." },
  EMBED_MODEL: { label: "Embedding model", category: "AI Model", type: "text", default: "", desc: "e.g. voyage-4-large (Voyage AI), nomic-embed-text (Ollama), or text-embedding-3-small (OpenAI-compatible)." },
  EMBED_API_KEY: { label: "Embedding API key", category: "AI Model", type: "password", default: "", desc: "API key for Voyage AI / OpenAI-compatible embedding service. Leave blank for local Ollama." },
  EMBED_DIMENSIONS: { label: "Embedding dimensions", category: "AI Model", type: "number", default: "1024", desc: "Output vector dimension (defaults to 1024 for Voyage AI voyage-4-large)." },
  SEMANTIC_MIN_SCORE: { label: "Semantic cosine floor (0–1)", category: "AI Model", type: "text", default: "0.25", desc: "Drop dense vector hits below this cosine similarity threshold." },
  RERANK_BASE_URL: { label: "Reranker service URL", category: "AI Model", type: "text", default: "", subhead: "Cross-encoder reranking (optional)", desc: "Defaults to https://api.voyageai.com/v1 when RERANK_MODEL starts with rerank-. Falls back cleanly to RRF on error or timeout." },
  RERANK_MODEL: { label: "Reranker model", category: "AI Model", type: "text", default: "", desc: "e.g. rerank-3 (Voyage AI). Leave blank to disable reranking." },
  RERANK_API_KEY: { label: "Reranker API key", category: "AI Model", type: "password", default: "", desc: "Leave blank to reuse EMBED_API_KEY." },
  RERANK_CANDIDATES: { label: "Rerank candidate depth", category: "AI Model", type: "number", default: "25", desc: "Number of top RRF candidates passed to the reranker." },
  RERANK_MIN_SCORE: { label: "Rerank score threshold (0–1)", category: "AI Model", type: "text", default: "0.35", desc: "Results below this score are flagged [LOW CONFIDENCE] to reduce hallucination." },
  RERANK_TIMEOUT: { label: "Rerank timeout (seconds)", category: "AI Model", type: "number", default: "15", desc: "Request timeout before falling back to RRF." },

  NTFY_TOPIC: { label: "ntfy topic", category: "Notifications", type: "text", default: "", desc: "e.g. copilot-digest-a1b2c3. Anyone who knows the topic can read your notifications, so make it unguessable." },

  GRAPH_CLIENT_ID: { label: "App (client) ID", category: "Microsoft Account", type: "text", default: "", desc: "The Application (client) ID from your Azure Entra app registration (see the README for the one-time setup)." },
  GRAPH_TENANT: { label: "Account type", category: "Microsoft Account", type: "select", options: ["consumers", "common", "organizations"], default: "consumers", desc: "\"consumers\" for personal Microsoft accounts (Hotmail / Outlook.com)." },

  VAULT_QA_MAX_TURNS: { label: "Chat memory (turns)", category: "Chat Assistant", type: "number", default: "20", desc: "How many back-and-forth turns the assistant remembers per chat." },
  VAULT_QA_EXCLUDE_DIRS: { label: "Excluded folders", category: "Chat Assistant", type: "text", default: "", desc: "Comma-separated vault folders to hide from chat (index, relevance search, grep, glob, read_file) — e.g. Learning, Templates or Learning/HTB Academy. Case-insensitive; Attachments, smart-chats, Raw Digests, Raw Email, Raw Chats, Filing Log.md, and Filing_Rules.md are always excluded. Applies immediately to new chats." },
  VAULT_QA_RECENCY_HALFLIFE_DAYS: { label: "Freshness boost half-life (days)", category: "Chat Assistant", type: "number", default: "90", desc: "Search ranks newer notes higher; a note's boost halves every this-many days." },
  VAULT_QA_RECENCY_FLOOR: { label: "Freshness floor (0–1)", category: "Chat Assistant", type: "text", default: "0.5", desc: "How far old notes can sink in search ranking. 1 disables the age penalty entirely." },

  BACKUP_RETENTION_DAYS: { label: "Keep backups for (days)", category: "Safety & Backups", type: "number", default: "14", desc: "Pre-run snapshots older than this are deleted. Snapshots are incremental — unchanged files cost no extra space." },

  VAULT_QA_PORT: { label: "Chat UI port", category: "Advanced", type: "number", default: "8420" },
  VAULT_QA_MAX_SESSIONS: { label: "Chat session cache size", category: "Advanced", type: "number", default: "50" },
  VAULT_QA_DB: { label: "Chat history database", category: "Advanced", type: "text", default: "/data/sessions.db" },
  OBSIDIAN_HEALTHCHECK_URL: { label: "Obsidian health check URL", category: "Advanced", type: "text", default: "", desc: "Only for the dockerized Obsidian (headless) deployment. Leave blank when a desktop Obsidian app syncs the vault." },
  VAULT_DIR: { label: "Vault path", category: "Advanced", type: "text", default: "/vault" },
  WORKDIR: { label: "Work directory", category: "Advanced", type: "text", default: "/work" },
  STAGING_DIR: { label: "Digest staging directory", category: "Advanced", type: "text", default: "/work/staging" },
  LOG_DIR: { label: "Log directory", category: "Advanced", type: "text", default: "/work/logs" },
  LEDGER_FILE: { label: "Digest ledger file", category: "Advanced", type: "text", default: "/work/processed_ids.txt" },
  MSAL_CACHE_FILE: { label: "Microsoft sign-in cache", category: "Advanced", type: "text", default: "/work/msal_cache.json" },
  PERSONAL_MAIL_STAGING_DIR: { label: "Personal mail staging directory", category: "Advanced", type: "text", default: "/work/staging/personal" },
  PERSONAL_MAIL_LEDGER_FILE: { label: "Personal mail ledger file", category: "Advanced", type: "text", default: "/work/personal_processed_ids.txt" },
  PERSONAL_MAIL_WATERMARK_FILE: { label: "Personal mail watermark file", category: "Advanced", type: "text", default: "/work/personal_watermark.txt" },
};

const WINDOW_SOURCES = ["personal", "telegram", "whatsapp"];
const INGEST_TITLES = {
  personal: "Personal Email Ingestion",
  digest: "Work Digest Ingestion",
  telegram: "Telegram Ingestion",
  whatsapp: "WhatsApp Ingestion",
};
const INGEST_DESC = {
  personal: "Runs the personal-inbox triage now, instead of waiting for the nightly cron run. To backfill older mail, set a lookback (rewinds the watermark, never forward) or an explicit start/end window (ignores the watermark and leaves it untouched). Already-processed emails are never re-filed.",
  digest: "Runs the work-digest filing now, instead of waiting for the nightly cron run. Optionally backfill a specific work date.",
  telegram: "Runs Telegram chat filing now. To backfill history, set a lookback or an explicit start/end window. Already-filed messages are never re-filed. Log in first on the Connections page.",
  whatsapp: "Runs WhatsApp chat filing now, reading messages the always-on bridge has captured. Set a lookback or start/end window to backfill. Pair the phone first on the Connections page; the bridge must be connected.",
};
const DRY_KEYS = {
  digest: "DRY_RUN",
  personal: "PERSONAL_MAIL_DRY_RUN",
  telegram: "TELEGRAM_DRY_RUN",
  whatsapp: "WHATSAPP_DRY_RUN",
};

function selectNavItem(el) {
  document.querySelectorAll("#settings-sidebar .settings-item").forEach((x) => x.classList.remove("active"));
  if (el) el.classList.add("active");
}

function stopBackgroundTimers() {
  clearTimeout(ingestPollTimer);
  ingestPollTimer = null;
  clearTimeout(waPollTimer);
  waPollTimer = null;
}

function makeEnvField(key, value, synthetic) {
  const schema = envSchema[key] || { label: key, type: "text", desc: "Custom setting from .env (not recognized by this page)." };
  const group = document.createElement("div");
  group.className = "form-group";
  const header = document.createElement("div");
  header.className = "form-header";
  const infoDiv = document.createElement("div");
  infoDiv.className = "form-info";
  const label = document.createElement("label");
  label.className = "form-label";
  label.textContent = schema.label;
  infoDiv.appendChild(label);
  if (schema.desc) {
    const desc = document.createElement("div");
    desc.className = "form-comment";
    desc.textContent = schema.desc;
    infoDiv.appendChild(desc);
  }
  header.appendChild(infoDiv);

  let inp;
  if (schema.type === "toggle") {
    const switchDiv = document.createElement("label");
    switchDiv.className = "switch";
    inp = document.createElement("input");
    inp.type = "checkbox";
    inp.className = "env-input";
    inp.dataset.key = key;
    inp.checked = value === "1" || value.toLowerCase() === "true";
    const slider = document.createElement("span");
    slider.className = "slider";
    switchDiv.append(inp, slider);
    header.appendChild(switchDiv);
  } else if (schema.type === "select") {
    inp = document.createElement("select");
    inp.className = "form-select env-input";
    inp.dataset.key = key;
    inp.style.width = "200px";
    schema.options.forEach((opt) => {
      const o = document.createElement("option");
      o.value = opt;
      o.textContent = opt;
      if (value === opt) o.selected = true;
      inp.appendChild(o);
    });
    header.appendChild(inp);
  } else {
    inp = document.createElement("input");
    inp.type = schema.type || "text";
    inp.className = "form-input env-input";
    inp.dataset.key = key;
    inp.value = value;
    inp.style.flex = "1";
    inp.style.maxWidth = "300px";
    inp.style.minWidth = "160px";
    header.appendChild(inp);
  }
  if (synthetic) {
    inp.dataset.synthetic = "1";
    inp.dataset.default = value;
  }
  group.appendChild(header);
  return group;
}

function parseCrontab(text) {
  const lines = text.split("\n");
  const jobs = {};
  lines.forEach((line, idx) => {
    const m = line.match(/^\s*(\d{1,2})\s+(\d{1,2})\s+(\S+)\s+(\S+)\s+(\S+)\s+(.+)$/);
    if (!m) return;
    CRON_JOBS.forEach((j) => {
      if (!jobs[j.id] && m[6].includes(j.match)) {
        jobs[j.id] = { idx, min: +m[1], hour: +m[2], dom: m[3], mon: m[4], dow: m[5], rest: m[6] };
      }
    });
  });
  return { lines, jobs };
}

function buildScheduleCard(section, cronText) {
  scheduleState = parseCrontab(cronText);
  CRON_JOBS.forEach((j) => {
    const job = scheduleState.jobs[j.id];
    const group = document.createElement("div");
    group.className = "form-group";
    const header = document.createElement("div");
    header.className = "form-header";
    const info = document.createElement("div");
    info.className = "form-info";
    const label = document.createElement("label");
    label.className = "form-label";
    label.textContent = j.label;
    info.appendChild(label);
    const desc = document.createElement("div");
    desc.className = "form-comment";
    desc.textContent = job
      ? j.desc
      : j.desc + " (couldn't read this job's schedule — edit the schedule file under Advanced instead)";
    info.appendChild(desc);
    header.appendChild(info);
    if (job) {
      const controls = document.createElement("div");
      controls.style.cssText = "display:flex; gap:8px; align-items:center; flex-shrink:0;";
      if (j.weekly) {
        const sel = document.createElement("select");
        sel.className = "form-select";
        sel.id = "sched-" + j.id + "-dow";
        sel.style.width = "130px";
        sel.style.minWidth = "130px";
        DOW_NAMES.forEach((n, i) => {
          const o = document.createElement("option");
          o.value = i;
          o.textContent = n;
          if (String(i) === String(job.dow)) o.selected = true;
          sel.appendChild(o);
        });
        controls.appendChild(sel);
      }
      const t = document.createElement("input");
      t.type = "time";
      t.className = "form-input";
      t.id = "sched-" + j.id;
      t.style.width = "120px";
      t.style.minWidth = "120px";
      t.value = String(job.hour).padStart(2, "0") + ":" + String(job.min).padStart(2, "0");
      controls.appendChild(t);
      header.appendChild(controls);
    }
    group.appendChild(header);
    section.appendChild(group);
  });
}

function buildCrontabContent() {
  if (!scheduleState) return null;
  const lines = scheduleState.lines.slice();
  let changed = false;
  CRON_JOBS.forEach((j) => {
    const job = scheduleState.jobs[j.id];
    if (!job) return;
    const t = document.getElementById("sched-" + j.id);
    if (!t || !t.value) return;
    const [h, m] = t.value.split(":").map(Number);
    let dow = job.dow;
    if (j.weekly) {
      const sel = document.getElementById("sched-" + j.id + "-dow");
      if (sel) dow = sel.value;
    }
    if (m !== job.min || h !== job.hour || String(dow) !== String(job.dow)) changed = true;
    lines[job.idx] = m + " " + h + " " + job.dom + " " + job.mon + " " + dow + " " + job.rest;
  });
  return changed ? lines.join("\n") : null;
}

async function renderAllSettings() {
  stopBackgroundTimers();
  selectNavItem(document.getElementById("settings-all-item"));
  currentSettingFile = "__all__";
  scheduleState = null;
  document.getElementById("ingest-panel").style.display = "none";
  document.getElementById("connections-panel").style.display = "none";
  document.getElementById("settings-textarea").style.display = "none";
  const formDiv = document.getElementById("settings-form");
  formDiv.style.display = "flex";
  formDiv.innerHTML = "";
  document.getElementById("settings-save-row").style.display = "flex";
  const status = document.getElementById("settings-status");
  status.textContent = "Loading…";

  let envData = null;
  let cronText = null;
  try {
    const [envRes, cronRes] = await Promise.all([
      fetchSettingFile(".env"),
      fetchSettingFile("crontab"),
    ]);
    envData = envRes.data;
    if (cronRes.ok) cronText = cronRes.data.content || "";
  } catch {
    status.textContent = "Error loading settings";
    return;
  }
  if (!envData || envData.error) {
    status.textContent = "Error loading settings: " + ((envData && envData.error) || "unknown");
    return;
  }

  const envMap = new Map();
  (envData.fields || []).forEach((f) => { if (f.type === "kv") envMap.set(f.key, f.value); });

  const sections = {};
  const catList = document.getElementById("settings-cat-list");
  catList.innerHTML = "";
  CATEGORIES.forEach((cat, i) => {
    const sec = document.createElement("div");
    sec.className = "settings-section";
    sec.id = "settings-cat-" + i;
    const title = document.createElement("div");
    title.className = "settings-section-title";
    title.textContent = cat.name;
    sec.appendChild(title);
    if (cat.blurb) {
      const blurb = document.createElement("div");
      blurb.className = "settings-cat-blurb";
      blurb.textContent = cat.blurb;
      sec.appendChild(blurb);
    }
    sections[cat.name] = sec;
    formDiv.appendChild(sec);

    const nav = document.createElement("div");
    nav.className = "settings-subitem";
    nav.textContent = cat.name;
    nav.onclick = async () => {
      if (currentSettingFile !== "__all__") await renderAllSettings();
      const target = document.getElementById("settings-cat-" + i);
      if (target) target.scrollIntoView({ behavior: "smooth" });
    };
    catList.appendChild(nav);
  });

  const presetRow = document.createElement("div");
  presetRow.style.cssText = "display:flex; gap:6px; flex-wrap:wrap; margin-bottom:12px;";
  LLM_PRESETS.forEach((p) => {
    const b = document.createElement("button");
    b.className = "preset-btn";
    b.type = "button";
    b.textContent = p.name;
    b.onclick = () => {
      const base = document.querySelector('.env-input[data-key="LLM_BASE_URL"]');
      const model = document.querySelector('.env-input[data-key="LLM_MODEL"]');
      const key = document.querySelector('.env-input[data-key="LLM_API_KEY"]');
      if (base) base.value = p.base;
      if (model) {
        if (p.model) model.value = p.model;
        else model.placeholder = p.modelHint || "";
      }
      if (key) key.focus();
    };
    presetRow.appendChild(b);
  });
  sections["AI Model"].appendChild(presetRow);

  const knownKeys = new Set(Object.keys(envSchema));
  Object.keys(envSchema).forEach((key) => {
    const s = envSchema[key];
    const sec = sections[s.category] || sections["Advanced"];
    if (s.subhead) {
      const h = document.createElement("div");
      h.className = "settings-subhead";
      h.textContent = s.subhead;
      sec.appendChild(h);
    }
    const present = envMap.has(key);
    sec.appendChild(makeEnvField(key, present ? envMap.get(key) : (s.default || ""), !present));
  });
  envMap.forEach((value, key) => {
    if (!knownKeys.has(key)) sections["Advanced"].appendChild(makeEnvField(key, value, false));
  });

  if (cronText !== null) {
    buildScheduleCard(sections["Schedule"], cronText);
  } else {
    const err = document.createElement("div");
    err.className = "form-comment";
    err.textContent = "Couldn't load the schedule file — edit it under Advanced instead.";
    sections["Schedule"].appendChild(err);
  }
  status.textContent = "Ready";
}

async function loadSetting(filename, el) {
  stopBackgroundTimers();
  selectNavItem(el);
  currentSettingFile = filename;
  scheduleState = null;
  document.getElementById("ingest-panel").style.display = "none";
  document.getElementById("connections-panel").style.display = "none";
  document.getElementById("settings-form").style.display = "none";
  document.getElementById("settings-save-row").style.display = "flex";
  const status = document.getElementById("settings-status");
  const txtArea = document.getElementById("settings-textarea");
  status.textContent = "Loading…";
  try {
    const res = await fetchSettingFile(filename);
    const data = res.data;
    txtArea.style.display = "block";
    txtArea.value = data.content || "";
    status.textContent = data.error ? "Error: " + data.error : filename;
  } catch {
    status.textContent = "Error loading file";
  }
}

export async function loadSettingsList() {
  try {
    const data = await fetchSettingsList();
    const list = document.getElementById("settings-list");
    list.innerHTML = "";
    data.files.filter((f) => f !== ".env").forEach((f) => {
      const el = document.createElement("div");
      el.className = "settings-item";
      el.textContent = FILE_LABELS[f] || f;
      el.dataset.file = f;
      el.onclick = () => loadSetting(f, el);
      list.appendChild(el);
    });

    const propList = document.getElementById("proposed-list");
    propList.innerHTML = "";
    (data.proposed || []).forEach((f) => {
      const el = document.createElement("div");
      el.className = "settings-item";
      el.textContent = FILE_LABELS[f] || f;
      el.dataset.file = f;
      el.onclick = () => loadSetting(f, el);
      propList.appendChild(el);
    });

    if (currentSettingFile && currentSettingFile !== "__all__") {
      const activeEl = [...document.querySelectorAll("#settings-sidebar .settings-item")].find(
        (c) => c.dataset.file === currentSettingFile,
      );
      if (activeEl) activeEl.classList.add("active");
    } else if (document.getElementById("ingest-panel").style.display !== "none") {
      pollIngestStatus();
    } else if (document.getElementById("connections-panel").style.display !== "none") {
      refreshWhatsAppStatus();
    } else {
      renderAllSettings();
    }
  } catch (e) {
    console.error(e);
  }
}

async function loadDryDefault(source) {
  try {
    const res = await fetchSettingFile(".env");
    const f = (res.data.fields || []).find((x) => x.type === "kv" && x.key === DRY_KEYS[source]);
    return !(f && String(f.value).trim() === "0");
  } catch {
    return true;
  }
}

function ledgerSelection() {
  return Array.from(document.querySelectorAll('#ledger-list input[type="checkbox"]:checked'))
    .map((cb) => cb.dataset.id);
}

function syncLedgerRemoveBtn() {
  document.getElementById("ledger-remove").disabled = ledgerSelection().length === 0;
}

function ledgerReset() {
  const list = document.getElementById("ledger-list");
  if (!list) return;
  list.innerHTML = "";
  list.style.display = "none";
  document.getElementById("ledger-status").textContent = "";
  document.getElementById("ledger-remove").disabled = true;
}

async function ledgerLoad() {
  const status = document.getElementById("ledger-status");
  const list = document.getElementById("ledger-list");
  status.textContent = "Loading…";
  try {
    const r = await fetchLedger(ingestSource, 100);
    if (r.error) { status.textContent = r.error; return; }
    list.innerHTML = "";
    (r.entries || []).slice().reverse().forEach((id) => {
      const row = document.createElement("label");
      row.style.cssText = "display:flex; gap:8px; align-items:baseline; cursor:pointer;";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.dataset.id = id;
      cb.onchange = syncLedgerRemoveBtn;
      const span = document.createElement("span");
      span.textContent = id;
      span.style.cssText = "overflow-wrap:anywhere;";
      row.append(cb, span);
      list.appendChild(row);
    });
    list.style.display = (r.entries || []).length ? "flex" : "none";
    status.textContent = r.total === 0
      ? "Ledger is empty — nothing has been processed yet."
      : `Showing ${(r.entries || []).length} of ${r.total} entries, newest first.`;
    syncLedgerRemoveBtn();
  } catch (e) {
    status.textContent = "Error: " + e.message;
  }
}

async function syncIngestSourceUI() {
  const checked = document.querySelector('input[name="ingest-source"]:checked');
  ingestSource = checked ? checked.value : "personal";
  const isWindow = WINDOW_SOURCES.includes(ingestSource);
  document.getElementById("ingest-opts-personal").style.display = isWindow ? "" : "none";
  document.getElementById("ingest-opts-digest").style.display = ingestSource === "digest" ? "" : "none";
  document.getElementById("ingest-title").textContent = INGEST_TITLES[ingestSource] || "Run Ingestion";
  document.getElementById("ingest-desc").textContent = INGEST_DESC[ingestSource];
  const dry = document.getElementById("ingest-dry-run");
  const dryComment = document.getElementById("ingest-dry-comment");
  if (!(ingestSource in dryDefaults)) {
    const src = ingestSource;
    const v = await loadDryDefault(src);
    dryDefaults[src] = v;
    if (src !== ingestSource) return;
  }
  const dryDef = dryDefaults[ingestSource];
  dry.checked = dryDef;
  const stagePath = ingestSource === "digest"
    ? "staging/proposed.md"
    : "staging/" + ingestSource + "/proposed.md";
  dryComment.textContent =
    "Propose only (" + stagePath + "), don't write to the vault. " +
    (ingestSource === "digest" ? "" : "Dry runs leave the ledger and watermark untouched; single pass only (drain has no effect). ") +
    "Defaults to this source's nightly dry-run setting from Settings" +
    (dryDef ? " (currently: dry run)." : " (currently: LIVE).");
  ledgerReset();
}

function renderIngestStatus(s) {
  ingestLastStatus = s || {};
  const statusEl = document.getElementById("ingest-status");
  const logEl = document.getElementById("ingest-log");
  const runBtn = document.getElementById("ingest-run");
  const stopBtn = document.getElementById("ingest-stop");
  const atBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
  logEl.textContent = s.log || "";
  if (atBottom) logEl.scrollTop = logEl.scrollHeight;
  runBtn.disabled = s.running;
  stopBtn.disabled = !s.running || s.stop_requested;
  const srcLabel = { digest: "work digest", personal: "personal", telegram: "Telegram", whatsapp: "WhatsApp" }[s.source] || "";
  if (s.running) {
    statusEl.textContent = s.stop_requested
      ? "Stopping " + srcLabel + "…"
      : "Running " + srcLabel + "… (pass " + Math.max(s.passes + 1, 1) + ")";
  } else if (s.finished) {
    if (s.stop_requested) statusEl.textContent = "Stopped by user after " + s.passes + " pass(es).";
    else if (s.blocked) statusEl.textContent = "Pipeline was busy (nightly run?) — nothing ingested. Try again later.";
    else statusEl.textContent = s.exit_code === 0 ? "Done: " + s.passes + " pass(es) completed." : "Failed (exit code " + s.exit_code + ") — see log.";
  } else {
    statusEl.textContent = "";
  }
}

async function pollIngestStatus() {
  clearTimeout(ingestPollTimer);
  try {
    const s = await fetchIngestStatus();
    renderIngestStatus(s);
    if (s.running && document.getElementById("ingest-panel").style.display !== "none" && document.getElementById("view-settings").classList.contains("active")) {
      ingestPollTimer = setTimeout(pollIngestStatus, 2000);
    }
  } catch (e) {
    document.getElementById("ingest-status").textContent = "Error fetching status: " + e.message;
  }
}

function showIngestPanel() {
  stopBackgroundTimers();
  selectNavItem(document.getElementById("ingest-action"));
  dryDefaults = {};
  currentSettingFile = null;
  document.getElementById("settings-textarea").style.display = "none";
  document.getElementById("settings-form").style.display = "none";
  document.getElementById("connections-panel").style.display = "none";
  document.getElementById("settings-save-row").style.display = "none";
  document.getElementById("ingest-panel").style.display = "flex";
  syncIngestSourceUI();
  pollIngestStatus();
}

function tgSetStep(step) {
  document.getElementById("tg-step-phone").style.display = step === "phone" ? "" : "none";
  document.getElementById("tg-step-code").style.display = step === "code" ? "" : "none";
  document.getElementById("tg-step-password").style.display = step === "password" ? "" : "none";
}

async function refreshTelegramStatus() {
  const el = document.getElementById("tg-status");
  const formEl = document.getElementById("tg-login-form");
  const relogin = document.getElementById("tg-relogin");
  el.textContent = "Checking status…";
  formEl.style.display = "none";
  relogin.style.display = "none";
  try {
    const s = await fetchTelegramStatus();
    if (!s.configured) {
      el.textContent = s.error || "Set TELEGRAM_API_ID and TELEGRAM_API_HASH in the Telegram settings card first.";
      return;
    }
    if (s.authorized) {
      el.textContent = "✓ Connected as " + (s.name || "your account") + ".";
      relogin.style.display = "";
    } else {
      el.textContent = s.login_in_progress
        ? "Sign-in in progress — re-enter your phone to restart it."
        : (s.error ? "Not connected: " + s.error : "Not connected.");
      formEl.style.display = "flex";
      tgSetStep("phone");
    }
  } catch (e) {
    el.textContent = "Error: " + e.message;
  }
}

function renderChatList(el, chats, emptyMsg) {
  if (!chats || !chats.length) {
    el.innerHTML = '<div style="padding:6px; color:var(--text-muted);">' + escapeHtml(emptyMsg) + "</div>";
    return;
  }
  el.innerHTML = chats.map((c) => {
    const title = escapeHtml(c.title || "(no title)");
    const meta = escapeHtml([c.type, c.username ? "@" + c.username : null, c.id].filter(Boolean).join(" · "));
    return '<div class="chat-disc-row"><span>' + title + '</span><span class="chat-disc-meta">' + meta + "</span></div>";
  }).join("");
}

async function refreshTelegramChats() {
  const el = document.getElementById("tg-chats");
  el.innerHTML = '<div style="padding:6px; color:var(--text-muted);">Loading…</div>';
  try {
    const d = await fetchTelegramChats();
    renderChatList(el, d.chats, d.note || "No chats discovered yet.");
  } catch (e) {
    el.innerHTML = '<div style="padding:6px; color:var(--danger);">Error: ' + escapeHtml(e.message) + "</div>";
  }
}

async function refreshWhatsAppStatus() {
  const el = document.getElementById("wa-status");
  const qrWrap = document.getElementById("wa-qr-wrap");
  const repair = document.getElementById("wa-repair");
  clearTimeout(waPollTimer);
  try {
    const s = await fetchWhatsAppStatus();
    const stateName = s.state || "unknown";
    if (stateName === "connected") {
      el.textContent = "✓ Connected" + (s.me ? " as " + s.me : "") + ".";
      qrWrap.style.display = "none";
      repair.style.display = "";
    } else if (stateName === "waiting_qr") {
      el.textContent = "Waiting for you to scan the QR code…";
      document.getElementById("wa-qr").src = "/api/whatsapp/qr?t=" + Date.now();
      qrWrap.style.display = "";
      repair.style.display = "none";
    } else if (stateName === "logged_out") {
      el.textContent = "Logged out — click Re-pair to link again.";
      qrWrap.style.display = "none";
      repair.style.display = "";
    } else {
      el.textContent = "Bridge state: " + stateName + (s.error ? " (" + s.error + ")" : "");
      qrWrap.style.display = "none";
      repair.style.display = s.error ? "none" : "";
    }
  } catch (e) {
    el.textContent = "WhatsApp bridge not reachable yet (" + e.message + "). Start it with docker compose up -d whatsapp-bridge.";
    qrWrap.style.display = "none";
    repair.style.display = "none";
  }
  if (
    document.getElementById("connections-panel").style.display !== "none" &&
    document.getElementById("view-settings").classList.contains("active")
  ) {
    waPollTimer = setTimeout(refreshWhatsAppStatus, 3000);
  }
}

async function refreshWhatsAppChats() {
  const el = document.getElementById("wa-chats");
  el.innerHTML = '<div style="padding:6px; color:var(--text-muted);">Loading…</div>';
  try {
    const d = await fetchWhatsAppChats();
    const chats = (d.chats || []).map((c) => ({
      title: c.name || c.title,
      type: c.is_group ? "group" : "dm",
      id: c.jid || c.id,
    }));
    renderChatList(el, chats, d.note || "No chats discovered yet.");
  } catch {
    el.innerHTML = '<div style="padding:6px; color:var(--text-muted);">Bridge not available yet.</div>';
  }
}

function showConnectionsPanel() {
  stopBackgroundTimers();
  selectNavItem(document.getElementById("connections-action"));
  currentSettingFile = null;
  document.getElementById("settings-textarea").style.display = "none";
  document.getElementById("settings-form").style.display = "none";
  document.getElementById("ingest-panel").style.display = "none";
  document.getElementById("settings-save-row").style.display = "none";
  document.getElementById("connections-panel").style.display = "flex";
  refreshTelegramStatus();
  refreshTelegramChats();
  refreshWhatsAppStatus();
  refreshWhatsAppChats();
}

export function onActivate() {
  loadSettingsList();
}

export function onDeactivate() {
  stopBackgroundTimers();
}

export function initSettingsView() {
  document.getElementById("settings-all-item").onclick = () => renderAllSettings();
  document.getElementById("ingest-action").onclick = showIngestPanel;
  document.getElementById("connections-action").onclick = showConnectionsPanel;
  document.querySelectorAll('input[name="ingest-source"]').forEach((r) => { r.onchange = syncIngestSourceUI; });
  document.getElementById("ledger-load").onclick = ledgerLoad;

  document.getElementById("ledger-remove").onclick = async () => {
    const ids = ledgerSelection();
    if (!ids.length) return;
    const n = ids.length;
    if (!confirm(`Remove ${n} entr${n === 1 ? "y" : "ies"} from the ${ingestSource} ledger? The next ingestion run will fetch and file these again.`)) {
      return;
    }
    const status = document.getElementById("ledger-status");
    status.textContent = "Removing…";
    try {
      const res = await removeLedgerEntries(ingestSource, ids);
      if (!res.ok || res.data.error) {
        status.textContent = res.data.error || "Remove failed.";
        return;
      }
      status.textContent = `Removed ${res.data.removed} (backup: ${res.data.backup}). Reloading…`;
      await ledgerLoad();
    } catch (e) {
      status.textContent = "Error: " + e.message;
    }
  };

  document.getElementById("settings-save").onclick = async () => {
    if (!currentSettingFile) return;
    const status = document.getElementById("settings-status");
    status.textContent = "Saving…";
    try {
      let needsRestart = false;
      if (currentSettingFile === "__all__") {
        const updates = {};
        document.querySelectorAll(".env-input").forEach((inp) => {
          const val = inp.type === "checkbox" ? (inp.checked ? "1" : "0") : inp.value;
          if (inp.dataset.synthetic === "1") {
            const def = inp.dataset.default || "";
            const defNorm = inp.type === "checkbox"
              ? (def === "1" || def.toLowerCase() === "true" ? "1" : "0")
              : def;
            if (val === defNorm) return;
          }
          updates[inp.dataset.key] = val;
        });
        const res = await saveSettingFile(".env", { updates });
        if (!res.ok) throw new Error("saving settings failed");
        dryDefaults = {};

        const cronContent = buildCrontabContent();
        if (cronContent !== null) {
          const cres = await saveSettingFile("crontab", { content: cronContent });
          if (!cres.ok) throw new Error("saving schedule failed");
        }
        needsRestart = cronContent !== null;
      } else {
        const res = await saveSettingFile(currentSettingFile, {
          content: document.getElementById("settings-textarea").value,
        });
        if (!res.ok) throw new Error("saving failed");
        needsRestart = currentSettingFile === "crontab";
      }

      if (needsRestart) {
        status.textContent = "Saved!";
        setTimeout(() => { if (status.textContent === "Saved!") status.textContent = ""; }, 2000);
      } else {
        status.textContent = "Saved — changes apply on the next run automatically.";
        setTimeout(() => { if (status.textContent.startsWith("Saved")) status.textContent = "Ready"; }, 6000);
      }

      if (needsRestart && confirm("Saved. The scheduler only re-reads the schedule on restart. Restart now?")) {
        status.textContent = "Restarting…";
        const rres = await restartSystem();
        if (rres.ok) {
          status.textContent = "Restart initiated. Give it a few seconds, then refresh the page.";
        } else {
          status.textContent = rres.data.error || "Failed to restart.";
        }
      }
    } catch (e) {
      status.textContent = "Error: " + e.message;
    }
  };

  document.getElementById("ingest-run").onclick = async () => {
    const statusEl = document.getElementById("ingest-status");
    const dryRun = document.getElementById("ingest-dry-run").checked;
    const body = { dry_run: dryRun };
    let scopeText = "";
    if (WINDOW_SOURCES.includes(ingestSource)) {
      const raw = document.getElementById("ingest-lookback").value.trim();
      const startDate = document.getElementById("ingest-start").value;
      const endDate = document.getElementById("ingest-end").value;
      body.drain = document.getElementById("ingest-drain").checked;
      if (raw !== "" && (startDate || endDate)) {
        statusEl.textContent = "Use either a lookback or a start/end date window, not both.";
        return;
      }
      if (endDate && !startDate) {
        statusEl.textContent = "An end date requires a start date.";
        return;
      }
      if (startDate && endDate && endDate < startDate) {
        statusEl.textContent = "End date must not be before the start date.";
        return;
      }
      if (raw !== "") {
        const days = Number(raw);
        if (!Number.isInteger(days) || days < 0) {
          statusEl.textContent = "Lookback must be a whole number of days (or empty).";
          return;
        }
        body.lookback_days = days;
      }
      if (startDate) body.start_date = startDate;
      if (endDate) body.end_date = endDate;
      const noun = ingestSource === "personal" ? "email" : "messages";
      scopeText = body.lookback_days != null
        ? ` for the last ${body.lookback_days} day(s) of ${noun}`
        : (startDate ? ` for ${noun} from ${startDate} to ${endDate || "now"}` : "");
    } else {
      const workDate = document.getElementById("ingest-work-date").value;
      if (workDate) {
        body.work_date = workDate;
        scopeText = " for work date " + workDate;
      }
    }
    if (
      !dryRun &&
      !confirm(
        (ingestSource === "digest"
          ? "Dry run is OFF: this will file the work digest into your live vault"
          : "Dry run is OFF: this run will write notes into your live vault") +
          scopeText +
          ". A vault snapshot is taken first. Continue?",
      )
    ) {
      return;
    }
    statusEl.textContent = "Starting…";
    document.getElementById("ingest-run").disabled = true;
    try {
      const res = await startIngest(ingestSource, body);
      if (!res.ok) {
        statusEl.textContent = res.data.error || `Failed to start (HTTP ${res.status}).`;
        document.getElementById("ingest-run").disabled = false;
        return;
      }
      document.getElementById("ingest-log").textContent = "";
      pollIngestStatus();
    } catch (e) {
      statusEl.textContent = "Error: " + e.message;
      document.getElementById("ingest-run").disabled = false;
    }
  };

  document.getElementById("ingest-stop").onclick = async () => {
    const statusEl = document.getElementById("ingest-status");
    if (
      !confirm(
        "Stop the running ingestion? The current batch is aborted mid-flight; " +
          "nothing is marked as processed for an aborted batch, so those items are " +
          "picked up again by the next run. (This also stops a nightly cron run if one is active.)",
      )
    ) {
      return;
    }
    document.getElementById("ingest-stop").disabled = true;
    const stopSource = ingestLastStatus.source || ingestSource;
    try {
      const res = await stopIngest(stopSource);
      if (!res.ok) {
        statusEl.textContent = res.data.error || `Failed to stop (HTTP ${res.status}).`;
      }
      pollIngestStatus();
    } catch (e) {
      statusEl.textContent = "Error: " + e.message;
    }
  };

  document.getElementById("tg-relogin").onclick = () => {
    document.getElementById("tg-status").textContent = "Log in as a different account:";
    document.getElementById("tg-login-form").style.display = "flex";
    document.getElementById("tg-relogin").style.display = "none";
    tgSetStep("phone");
  };
  document.getElementById("tg-send-code").onclick = async () => {
    const msg = document.getElementById("tg-login-msg");
    const phone = document.getElementById("tg-phone").value.trim();
    if (!phone) { msg.textContent = "Enter your phone number."; return; }
    msg.textContent = "Sending code…";
    const r = await postTelegram("/api/telegram/login/start", { phone });
    if (r.error) { msg.textContent = r.error; return; }
    if (r.already_authorized) { msg.textContent = ""; refreshTelegramStatus(); return; }
    msg.textContent = "Code sent — check your Telegram app.";
    tgSetStep("code");
  };
  document.getElementById("tg-submit-code").onclick = async () => {
    const msg = document.getElementById("tg-login-msg");
    const code = document.getElementById("tg-code").value.trim();
    if (!code) { msg.textContent = "Enter the code."; return; }
    msg.textContent = "Verifying…";
    const r = await postTelegram("/api/telegram/login/code", { code });
    if (r.needs_password) {
      msg.textContent = "Two-step verification is on — enter your password.";
      tgSetStep("password");
      return;
    }
    if (r.error) { msg.textContent = r.error; return; }
    msg.textContent = "";
    refreshTelegramStatus();
    refreshTelegramChats();
  };
  document.getElementById("tg-submit-password").onclick = async () => {
    const msg = document.getElementById("tg-login-msg");
    const password = document.getElementById("tg-password").value;
    if (!password) { msg.textContent = "Enter your password."; return; }
    msg.textContent = "Verifying…";
    const r = await postTelegram("/api/telegram/login/password", { password });
    if (r.error) { msg.textContent = r.error; return; }
    msg.textContent = "";
    document.getElementById("tg-password").value = "";
    refreshTelegramStatus();
    refreshTelegramChats();
  };
  document.getElementById("tg-refresh-chats").onclick = refreshTelegramChats;

  document.getElementById("wa-repair").onclick = async () => {
    if (!confirm("Log out the current WhatsApp link and show a new QR to pair again?")) return;
    document.getElementById("wa-status").textContent = "Re-pairing…";
    try { await repairWhatsApp(); } catch {}
    setTimeout(refreshWhatsAppStatus, 2000);
  };
  document.getElementById("wa-refresh-chats").onclick = refreshWhatsAppChats;
}
