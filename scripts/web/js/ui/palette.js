import { fetchSessions } from "../api.js";
import { ICONS } from "../icons.js";
import { state } from "../state.js";

let _handlers = {};
let _items = [];
let _selectedIdx = 0;
let _searchTimer = null;

function backdropEl() {
  return document.getElementById("cmd-palette-backdrop");
}
function inputEl() {
  return document.getElementById("palette-input");
}
function listEl() {
  return document.getElementById("palette-list");
}

export function isPaletteOpen() {
  const bd = backdropEl();
  return Boolean(bd && !bd.hidden);
}

export function closePalette() {
  const bd = backdropEl();
  if (!bd || bd.hidden) return false;
  bd.hidden = true;
  return true;
}

export async function openPalette() {
  const bd = backdropEl();
  const inp = inputEl();
  if (!bd || !inp) return;
  bd.hidden = false;
  inp.value = "";
  _selectedIdx = 0;
  inp.focus();
  await renderPaletteItems("");
}

function syncSelection() {
  const list = listEl();
  if (!list) return;
  const buttons = [...list.querySelectorAll(".palette-item")];
  buttons.forEach((b, i) => {
    const active = i === _selectedIdx;
    b.classList.toggle("selected", active);
    if (active) b.scrollIntoView({ block: "nearest" });
  });
}

async function renderPaletteItems(query) {
  const list = listEl();
  if (!list) return;
  const q = query.trim();
  const ql = q.toLowerCase();

  let sessions = [];
  try {
    sessions = ((await fetchSessions(q || undefined)).sessions || []).slice(0, q ? 12 : 6);
  } catch {}
  if (inputEl().value.trim() !== q) return;

  const actions = [
    { group: "Actions", icon: ICONS.plus, label: "New chat", meta: "⇧⌘O", run: () => _handlers.onNewChat?.() },
    { group: "Actions", icon: ICONS.theme, label: "Toggle light / dark theme", meta: "Theme", run: () => _handlers.onToggleTheme?.() },
    { group: "Navigate", icon: ICONS.chat, label: "Go to Chat", meta: "Tab", run: () => _handlers.onSwitchView?.("view-chat") },
    { group: "Navigate", icon: ICONS.settings, label: "Go to Settings", meta: "Tab", run: () => _handlers.onSwitchView?.("view-settings") },
    { group: "Navigate", icon: ICONS.terminal, label: "Go to Logs", meta: "Tab", run: () => _handlers.onSwitchView?.("view-logs") },
    { group: "Navigate", icon: ICONS.flask, label: "Go to Simulator", meta: "Tab", run: () => _handlers.onSwitchView?.("view-simulator") },
    { group: "Navigate", icon: ICONS.layers, label: "Go to Obsidian", meta: "Tab", run: () => _handlers.onSwitchView?.("view-obsidian") },
  ];

  for (const f of (state.folders || []).slice(0, 8)) {
    actions.push({
      group: "Filter by Folder",
      icon: ICONS.folder,
      label: `Scope to ${f.name}`,
      meta: `${f.count} notes`,
      run: () => {
        _handlers.onSwitchView?.("view-chat");
        _handlers.onSetFolder?.(f.name + "/");
      },
    });
  }

  const matchedActions = ql ? actions.filter((a) => a.label.toLowerCase().includes(ql) || a.group.toLowerCase().includes(ql)) : actions;

  _items = [];
  list.innerHTML = "";

  const appendGroup = (title, rows) => {
    if (!rows.length) return;
    const h = document.createElement("div");
    h.className = "palette-group";
    h.textContent = title;
    list.appendChild(h);
    for (const r of rows) {
      const idx = _items.length;
      _items.push(r);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "palette-item";
      btn.dataset.idx = String(idx);
      const iconWrap = document.createElement("span");
      iconWrap.innerHTML = r.icon;
      const lbl = document.createElement("span");
      lbl.className = "palette-item-label";
      lbl.textContent = r.label;
      btn.append(iconWrap.firstChild || document.createTextNode(""), lbl);
      if (r.meta) {
        const meta = document.createElement("span");
        meta.className = "palette-meta";
        meta.textContent = r.meta;
        btn.appendChild(meta);
      }
      btn.addEventListener("click", () => {
        closePalette();
        r.run();
      });
      list.appendChild(btn);
    }
  };

  if (sessions.length) {
    appendGroup(
      q ? "Matching Chats" : "Recent Chats",
      sessions.map((s) => ({
        icon: s.pinned ? ICONS.pin : ICONS.chat,
        label: s.title || "New chat",
        meta: s.turns ? `${s.turns} turn${s.turns === 1 ? "" : "s"}` : "",
        run: () => {
          _handlers.onSwitchView?.("view-chat");
          _handlers.onSwitchSession?.(s.id);
        },
      })),
    );
  }

  for (const grp of ["Actions", "Navigate", "Filter by Folder"]) {
    appendGroup(grp, matchedActions.filter((a) => a.group === grp));
  }

  if (!_items.length) {
    const empty = document.createElement("div");
    empty.className = "palette-empty";
    empty.textContent = `No matches for “${q}”`;
    list.appendChild(empty);
  } else {
    _selectedIdx = 0;
    syncSelection();
  }
}

export function initPalette(handlers) {
  _handlers = handlers || {};
  const bd = backdropEl();
  const inp = inputEl();
  const trigger = document.getElementById("palette-trigger");
  if (!bd || !inp) return;

  if (trigger) trigger.addEventListener("click", openPalette);

  bd.addEventListener("click", (e) => {
    if (e.target === bd) closePalette();
  });

  inp.addEventListener("input", () => {
    clearTimeout(_searchTimer);
    _searchTimer = setTimeout(() => renderPaletteItems(inp.value), 120);
  });

  inp.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      if (_items.length) {
        _selectedIdx = (_selectedIdx + 1) % _items.length;
        syncSelection();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      if (_items.length) {
        _selectedIdx = (_selectedIdx - 1 + _items.length) % _items.length;
        syncSelection();
      }
    } else if (e.key === "Enter") {
      e.preventDefault();
      const chosen = _items[_selectedIdx];
      if (chosen) {
        closePalette();
        chosen.run();
      }
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      closePalette();
    }
  });
}
