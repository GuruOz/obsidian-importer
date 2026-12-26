import { fetchMeta } from "./api.js";
import { escapeHtml } from "./markdown.js";
import { LS_KEYS, MOBILE_MQ, formatRetrievalMode, state } from "./state.js";
import { hideCitePopover, initCitationsGlobalListeners } from "./ui/citations.js";
import { focusComposer, renderScopeBar, setFolderScope, updateContextBadge } from "./ui/composer.js";
import { closeNoteDrawer, initDrawer } from "./ui/drawer.js";
import { closePalette, initPalette, isPaletteOpen, openPalette } from "./ui/palette.js";
import { closeMobileSidebar, initSidebar, refreshSidebar, syncSidebarBackdrop } from "./ui/sidebar.js";
import { initTheme, toggleTheme } from "./ui/theme.js";
import {
  closeExportMenu,
  hydrateInitialSession,
  initChatView,
  maybeScroll,
  newChat,
  stopCurrent,
  switchSession,
} from "./views/chat.js";
import * as logsView from "./views/logs.js";
import * as obsidianView from "./views/obsidian.js";
import * as settingsView from "./views/settings.js";
import * as simulatorView from "./views/simulator.js";

function renderVaultPills() {
  const vaultPill = document.getElementById("vault-pill");
  const emptyPill = document.getElementById("empty-status-pill");
  const modeLabel = formatRetrievalMode(state.retrievalMode);
  const parts = [escapeHtml(state.vaultName)];
  if (typeof state.metaNotes === "number") {
    parts.push(`${state.metaNotes.toLocaleString()} notes`);
  }
  if (modeLabel) parts.push(escapeHtml(modeLabel));
  const html = '<span class="vault-dot"></span>' + parts.join(" · ");
  if (vaultPill) vaultPill.innerHTML = html;
  if (emptyPill) emptyPill.innerHTML = html;
}

function loadMeta() {
  fetchMeta()
    .then((d) => {
      state.vaultName = d.vault_name || state.vaultName;
      state.metaNotes = typeof d.notes === "number" ? d.notes : null;
      state.metaChunks = typeof d.chunks === "number" ? d.chunks : null;
      state.folders = Array.isArray(d.folders) ? d.folders : [];
      state.retrieval = d.retrieval || null;
      state.retrievalMode = d.retrieval && d.retrieval.mode ? d.retrieval.mode : null;

      const emptyTitle = document.getElementById("empty-title");
      if (emptyTitle) emptyTitle.textContent = `Ask ${state.vaultName} anything`;

      if (state.metaNotes != null) {
        updateContextBadge(state.metaNotes, state.metaChunks, state.retrievalMode);
      }
      renderVaultPills();
      renderScopeBar();
    })
    .catch(() => {});
}

function switchView(viewId) {
  if (state.activeView === viewId) return;
  const prev = state.activeView;
  state.activeView = viewId;

  // Pause background polling timers when leaving their tab
  if (prev === "view-settings") settingsView.onDeactivate();
  if (prev === "view-logs") logsView.onDeactivate();

  document.querySelectorAll(".tab").forEach((x) => {
    x.classList.toggle("active", x.dataset.view === viewId);
  });
  document.querySelectorAll(".view").forEach((v) => {
    v.classList.toggle("active", v.id === viewId);
  });

  const isChat = viewId === "view-chat";
  document.getElementById("new-chat").style.display = isChat ? "" : "none";
  document.getElementById("export-wrap").style.display = isChat ? "" : "none";
  document.getElementById("sb-toggle").style.display = isChat ? "" : "none";

  const sidebar = document.getElementById("sidebar");
  if (!isChat) {
    hideCitePopover();
    closeExportMenu();
    closeNoteDrawer();
    sidebar.classList.add("collapsed");
    syncSidebarBackdrop();
  } else if (localStorage.getItem(LS_KEYS.sidebar) !== "0" && !MOBILE_MQ.matches) {
    sidebar.classList.remove("collapsed");
    syncSidebarBackdrop();
  }

  if (viewId === "view-chat") {
    maybeScroll();
  } else if (viewId === "view-settings") {
    settingsView.onActivate();
  } else if (viewId === "view-logs") {
    logsView.onActivate();
  } else if (viewId === "view-obsidian") {
    obsidianView.onActivate();
  }
}

function isEditableTarget(el) {
  if (!el) return false;
  const tag = (el.tagName || "").toUpperCase();
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

function initKeyboardShortcuts() {
  document.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key.toLowerCase();

    if (mod && key === "k") {
      e.preventDefault();
      if (isPaletteOpen()) closePalette();
      else openPalette();
      return;
    }

    if (mod && e.shiftKey && key === "o") {
      e.preventDefault();
      switchView("view-chat");
      if (!state.busy) newChat();
      return;
    }

    if (e.key === "/" && !mod && !e.altKey && !isEditableTarget(document.activeElement)) {
      if (state.activeView === "view-chat" && !isPaletteOpen()) {
        e.preventDefault();
        focusComposer();
      }
      return;
    }

    if (e.key === "Escape") {
      if (closePalette()) { e.preventDefault(); return; }
      if (hideCitePopover()) { e.preventDefault(); return; }
      if (closeExportMenu()) { e.preventDefault(); return; }
      if (closeNoteDrawer()) { e.preventDefault(); return; }
      if (state.busy && stopCurrent()) { e.preventDefault(); return; }
      closeMobileSidebar();
    }
  });
}

function bootstrap() {
  initTheme();
  initCitationsGlobalListeners();
  initDrawer();
  initSidebar({
    onSwitch: (id) => switchSession(id),
    onNewChat: () => newChat(),
  });
  initPalette({
    onNewChat: () => {
      switchView("view-chat");
      if (!state.busy) newChat();
    },
    onToggleTheme: () => toggleTheme(),
    onSwitchView: (v) => switchView(v),
    onSwitchSession: (id) => switchSession(id),
    onSetFolder: (prefix) => setFolderScope(prefix),
  });
  initChatView();
  settingsView.initSettingsView();
  logsView.initLogsView();
  simulatorView.initSimulatorView();

  document.getElementById("new-chat").addEventListener("click", newChat);
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => switchView(t.dataset.view));
  });

  initKeyboardShortcuts();
  loadMeta();
  refreshSidebar();
  hydrateInitialSession();
}

bootstrap();
