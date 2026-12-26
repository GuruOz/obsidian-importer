// Shared client-side state and utility helpers
export const LS_KEYS = {
  theme: "vault_qa_theme",
  sessionId: "vault_qa_session_id",
  effort: "vault_qa_effort",
  sidebar: "vault_qa_sidebar",
};

export const state = {
  sessionId: localStorage.getItem(LS_KEYS.sessionId) || null,
  vaultName: "vault",
  metaNotes: null,
  metaChunks: null,
  folders: [],
  retrieval: null,
  retrievalMode: null,
  activeFilters: {
    path_prefix: null,
    date_preset: "all",
    date_from: null,
    date_to: null,
  },
  busy: false,
  stopping: false,
  lastPayload: null,
  activeView: "view-chat",
  drawerOpen: false,
  currentNotePath: null,
  drawerHistory: [],
  noteCache: new Map(),
  viewCache: new Map(),
  msgStore: [],
  citeStore: [],
  searchQuery: "",
};

export const MOBILE_MQ = window.matchMedia("(max-width: 720px)");
export const TABLET_MQ = window.matchMedia("(max-width: 1023px)");

export function obsidianUri(vaultName, relPath) {
  const clean = String(relPath || "").replace(/\.md$/i, "");
  return `obsidian://open?vault=${encodeURIComponent(vaultName || state.vaultName)}&file=${encodeURIComponent(clean)}`;
}

export function formatRetrievalMode(mode) {
  if (mode === "hybrid+rerank") return "Hybrid + Rerank";
  if (mode === "hybrid") return "Hybrid";
  if (mode === "lexical+rerank") return "Lexical + Rerank";
  if (mode === "lexical") return "Lexical";
  return "";
}

function toIsoDate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function computeDatePreset(preset) {
  const now = new Date();
  if (preset === "7d") {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6);
    return { date_from: toIsoDate(start), date_to: null };
  }
  if (preset === "30d") {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 29);
    return { date_from: toIsoDate(start), date_to: null };
  }
  if (preset === "year") {
    return { date_from: `${now.getFullYear()}-01-01`, date_to: null };
  }
  return { date_from: null, date_to: null };
}

export function getActiveFiltersPayload() {
  const f = {};
  if (state.activeFilters.path_prefix) f.path_prefix = state.activeFilters.path_prefix;
  if (state.activeFilters.date_from) f.date_from = state.activeFilters.date_from;
  if (state.activeFilters.date_to) f.date_to = state.activeFilters.date_to;
  return Object.keys(f).length ? f : null;
}

export function clearActiveFilters() {
  state.activeFilters.path_prefix = null;
  state.activeFilters.date_preset = "all";
  state.activeFilters.date_from = null;
  state.activeFilters.date_to = null;
}

export function copyText(t) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(t).then(() => true, () => fallbackCopy(t));
  }
  return Promise.resolve(fallbackCopy(t));
}

function fallbackCopy(t) {
  const ta = document.createElement("textarea");
  ta.value = t;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) {}
  ta.remove();
  return ok;
}

export function formatRelativeDate(epochSec) {
  if (!epochSec) return "";
  try {
    return new Date(epochSec * 1000).toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return "";
  }
}

export function baseName(relPath) {
  const clean = String(relPath || "").replace(/\\/g, "/");
  const last = clean.split("/").pop() || clean;
  return last.replace(/\.md$/i, "");
}
