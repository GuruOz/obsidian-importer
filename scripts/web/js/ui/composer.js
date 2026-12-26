import { ICONS } from "../icons.js";
import {
  LS_KEYS,
  clearActiveFilters,
  computeDatePreset,
  formatRetrievalMode,
  state,
} from "../state.js";

const DATE_PRESETS = [
  { id: "all", label: "All time" },
  { id: "7d", label: "Last 7d" },
  { id: "30d", label: "Last 30d" },
  { id: "year", label: "This year" },
];

export function autosizeInput() {
  const input = document.getElementById("input");
  if (!input) return;
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 190) + "px";
}

export function updateContextBadge(notes, chunks, mode) {
  const ctxBadge = document.getElementById("ctx-badge");
  if (!ctxBadge) return;
  if (notes == null) {
    ctxBadge.textContent = "";
    return;
  }
  if (mode) state.retrievalMode = mode;
  const modeLabel = formatRetrievalMode(state.retrievalMode);
  const parts = [`${notes.toLocaleString()} notes`];
  if (chunks != null) parts[0] += ` (${chunks.toLocaleString()} chunks)`;
  if (modeLabel) parts.push(modeLabel);
  ctxBadge.textContent = parts.join(" · ");
}

export function renderScopeBar() {
  const bar = document.getElementById("scope-bar");
  if (!bar) return;
  bar.innerHTML = "";

  // Folder filter chips (populated dynamically from /api/meta — never hardcoded)
  const folderGroup = document.createElement("div");
  folderGroup.className = "scope-group";

  const allFolderBtn = document.createElement("button");
  allFolderBtn.type = "button";
  allFolderBtn.className = "scope-chip" + (!state.activeFilters.path_prefix ? " active" : "");
  allFolderBtn.textContent = "All folders";
  allFolderBtn.addEventListener("click", () => {
    state.activeFilters.path_prefix = null;
    renderScopeBar();
  });
  folderGroup.appendChild(allFolderBtn);

  for (const f of state.folders || []) {
    const prefix = f.name + "/";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "scope-chip" + (state.activeFilters.path_prefix === prefix ? " active" : "");
    btn.title = `${f.name} (${f.count} notes)`;
    const nameSpan = document.createElement("span");
    nameSpan.textContent = f.name;
    const cntSpan = document.createElement("span");
    cntSpan.className = "scope-cnt";
    cntSpan.textContent = String(f.count);
    btn.append(nameSpan, cntSpan);
    btn.addEventListener("click", () => {
      state.activeFilters.path_prefix = state.activeFilters.path_prefix === prefix ? null : prefix;
      renderScopeBar();
    });
    folderGroup.appendChild(btn);
  }
  bar.appendChild(folderGroup);

  const sep = document.createElement("span");
  sep.className = "scope-sep";
  bar.appendChild(sep);

  // Date preset chips
  const dateGroup = document.createElement("div");
  dateGroup.className = "scope-group";
  for (const p of DATE_PRESETS) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "scope-chip" + (state.activeFilters.date_preset === p.id ? " active" : "");
    btn.textContent = p.label;
    btn.addEventListener("click", () => {
      state.activeFilters.date_preset = p.id;
      const range = computeDatePreset(p.id);
      state.activeFilters.date_from = range.date_from;
      state.activeFilters.date_to = range.date_to;
      renderScopeBar();
    });
    dateGroup.appendChild(btn);
  }
  bar.appendChild(dateGroup);

  if (state.activeFilters.path_prefix || state.activeFilters.date_preset !== "all") {
    const clr = document.createElement("button");
    clr.type = "button";
    clr.className = "scope-clear";
    clr.textContent = "Clear";
    clr.addEventListener("click", () => {
      clearActiveFilters();
      renderScopeBar();
    });
    bar.appendChild(clr);
  }
}

export function setFolderScope(prefix) {
  state.activeFilters.path_prefix = prefix || null;
  renderScopeBar();
}

export function setBusyUI(isBusy) {
  state.busy = isBusy;
  const sendBtn = document.getElementById("send");
  const input = document.getElementById("input");
  if (!sendBtn || !input) return;
  if (isBusy) {
    sendBtn.innerHTML = ICONS.stop;
    sendBtn.classList.add("stop");
    sendBtn.title = "Stop generating (Esc)";
    input.disabled = true;
  } else {
    state.stopping = false;
    sendBtn.innerHTML = ICONS.send;
    sendBtn.classList.remove("stop");
    sendBtn.title = "Send message";
    input.disabled = false;
  }
}

export function focusComposer() {
  const input = document.getElementById("input");
  if (input && !input.disabled) input.focus();
}

export function initComposer({ onSend, onStop }) {
  const form = document.getElementById("form");
  const input = document.getElementById("input");
  const effortSel = document.getElementById("effort");

  effortSel.value = localStorage.getItem(LS_KEYS.effort) || "default";
  if (!effortSel.value) effortSel.value = "default";
  effortSel.addEventListener("change", () => {
    localStorage.setItem(LS_KEYS.effort, effortSel.value);
  });

  input.addEventListener("input", autosizeInput);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!state.busy && input.value.trim()) form.requestSubmit();
    }
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.busy) {
      onStop();
      return;
    }
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    autosizeInput();
    onSend(text);
  });

  renderScopeBar();
}
