import {
  fetchSession,
  resumeChatStream,
  sendFeedback,
  startChatStream,
  stopChat,
} from "../api.js";
import { ICONS } from "../icons.js";
import { CODE_STORE, renderMarkdown } from "../markdown.js";
import {
  LS_KEYS,
  MOBILE_MQ,
  copyText,
  getActiveFiltersPayload,
  state,
} from "../state.js";
import { hideCitePopover } from "../ui/citations.js";
import {
  autosizeInput,
  focusComposer,
  initComposer,
  setBusyUI,
  updateContextBadge,
} from "../ui/composer.js";
import { openNoteDrawer } from "../ui/drawer.js";
import { createAssistantMessageEl, createUserMessageEl } from "../ui/messages.js";
import { markActiveSession, refreshSidebar } from "../ui/sidebar.js";
import {
  createLiveTracePill,
  createReasoningDisclosure,
  formatProgressLabel,
} from "../ui/trace.js";

let _stickToBottom = true;
let _turnCounter = 0;

function el(id) {
  return document.getElementById(id);
}

function sessKey() {
  return state.sessionId || "__new__";
}

export function syncEmptyState() {
  const log = el("log");
  const empty = el("empty-state");
  if (log && empty) empty.classList.toggle("visible", log.children.length === 0);
}

export function maybeScroll() {
  const scroller = el("log-scroller");
  if (scroller && _stickToBottom) scroller.scrollTop = scroller.scrollHeight;
}

function saveView() {
  const log = el("log");
  const scroller = el("log-scroller");
  const input = el("input");
  const ctxBadge = el("ctx-badge");
  const frag = document.createDocumentFragment();
  while (log.firstChild) frag.appendChild(log.firstChild);
  state.viewCache.set(sessKey(), {
    frag,
    scrollTop: scroller.scrollTop,
    draft: input.value,
    badge: ctxBadge.textContent,
    lastPayload: state.lastPayload,
    turnCounter: _turnCounter,
  });
}

function resetView() {
  el("log").innerHTML = "";
  el("input").value = "";
  autosizeInput();
  state.lastPayload = null;
  _turnCounter = 0;
  hideCitePopover();
  syncEmptyState();
}

function addUserMsg(text, filters = null, turnIdx = null) {
  const idx = turnIdx != null ? turnIdx : _turnCounter++;
  const node = createUserMessageEl(text, filters, idx, {
    onEditTurn: (ti, newText, origFilters) => editAndResend(ti, newText, origFilters),
  });
  el("log").appendChild(node);
  syncEmptyState();
  maybeScroll();
  return node;
}

function addAnswer(payload) {
  const log = el("log");
  log.querySelectorAll(".regen-btn").forEach((b) => b.remove());
  log.querySelectorAll(".followups").forEach((f) => f.remove());
  const node = createAssistantMessageEl(payload, {
    onOpenNote: (opts) => openNoteDrawer(opts),
  });
  log.appendChild(node);
  syncEmptyState();
  maybeScroll();
  return node;
}

function addError(text) {
  const div = document.createElement("div");
  div.className = "msg error";
  div.textContent = text;
  if (state.lastPayload) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "retry-btn";
    btn.textContent = "Retry";
    div.appendChild(btn);
  }
  el("log").appendChild(div);
  syncEmptyState();
  maybeScroll();
  return div;
}

function renderTranscript(entries) {
  _turnCounter = 0;
  for (const e of entries || []) {
    if (e.type === "user") addUserMsg(e.text || "", e.filters || null);
    else if (e.type === "answer") addAnswer(e);
  }
  syncEmptyState();
}

export async function switchSession(id) {
  if (state.busy || id === state.sessionId) return;
  saveView();
  state.sessionId = id;
  localStorage.setItem(LS_KEYS.sessionId, id);
  markActiveSession();
  const cached = state.viewCache.get(id);
  if (cached) {
    state.viewCache.delete(id);
    resetView();
    el("log").appendChild(cached.frag);
    el("input").value = cached.draft;
    autosizeInput();
    el("ctx-badge").textContent = cached.badge;
    state.lastPayload = cached.lastPayload;
    _turnCounter = cached.turnCounter || el("log").querySelectorAll(".msg-user-wrap").length;
    syncEmptyState();
    el("log-scroller").scrollTop = cached.scrollTop;
  } else {
    resetView();
    try {
      const res = await fetchSession(id);
      if (!res.ok) throw new Error("gone");
      const d = res.data;
      updateContextBadge(d.notes != null ? d.notes : state.metaNotes, d.chunks != null ? d.chunks : null);
      renderTranscript(d.transcript);
      el("log-scroller").scrollTop = el("log-scroller").scrollHeight;
      if (d.in_flight) attachToLiveSession(id);
    } catch {
      newChat();
      refreshSidebar();
      return;
    }
  }
  if (!MOBILE_MQ.matches) focusComposer();
}

export function newChat() {
  if (state.busy) return;
  if (state.sessionId) saveView();
  state.sessionId = null;
  localStorage.removeItem(LS_KEYS.sessionId);
  state.viewCache.delete("__new__");
  resetView();
  updateContextBadge(state.metaNotes, state.metaChunks);
  markActiveSession();
  focusComposer();
}

export function stopCurrent() {
  if (!state.busy || state.stopping || !state.sessionId) return false;
  state.stopping = true;
  const sendBtn = el("send");
  sendBtn.disabled = true;
  stopChat(state.sessionId)
    .catch(() => { state.stopping = false; })
    .finally(() => { sendBtn.disabled = false; });
  return true;
}

function waitUntilVisible() {
  if (!document.hidden) return Promise.resolve();
  return new Promise((resolve) => {
    const onVis = () => {
      if (!document.hidden) {
        document.removeEventListener("visibilitychange", onVis);
        resolve();
      }
    };
    document.addEventListener("visibilitychange", onVis);
  });
}

async function runChatStream(initialFetchFn, initialLabel) {
  setBusyUI(true);
  state.stopping = false;

  const log = el("log");
  let progressEl = createLiveTracePill(initialLabel);
  log.appendChild(progressEl);
  syncEmptyState();
  maybeScroll();

  let streamDiv = null;
  let streamMd = null;
  let streamBuf = "";
  let streamTimer = null;
  let reasonDiv = null;
  let reasonBody = null;
  let completed = false;
  const counts = { reads: 0, searches: 0 };

  function renderStream() {
    streamTimer = null;
    if (streamMd) {
      streamMd.innerHTML = renderMarkdown(streamBuf);
      maybeScroll();
    }
  }

  function ensureStreamBubble() {
    if (!streamDiv) {
      if (progressEl) { progressEl.remove(); progressEl = null; }
      streamDiv = document.createElement("div");
      streamDiv.className = "msg assistant streaming";
      const av = document.createElement("div");
      av.className = "ai-avatar";
      av.innerHTML = ICONS.sparkle;
      const bd = document.createElement("div");
      bd.className = "ai-body";
      streamMd = document.createElement("div");
      streamMd.className = "md ai-md";
      bd.appendChild(streamMd);
      streamDiv.append(av, bd);
      log.appendChild(streamDiv);
      syncEmptyState();
      maybeScroll();
    }
  }

  function appendReasoning(text, replace = false) {
    if (!text) return;
    if (!reasonDiv) {
      const created = createReasoningDisclosure("");
      reasonDiv = created.details;
      reasonBody = created.body;
      log.appendChild(reasonDiv);
    }
    reasonBody.textContent = replace ? text : reasonBody.textContent + text;
    if (reasonDiv.open) reasonBody.scrollTop = reasonBody.scrollHeight;
    maybeScroll();
  }

  function setProgress(text, isReconnecting = false) {
    if (progressEl) {
      progressEl.className = "progress" + (isReconnecting ? " reconnecting" : "");
      const span = progressEl.querySelector(".progress-text");
      if (span) span.textContent = text;
    } else {
      progressEl = createLiveTracePill(text, isReconnecting);
      log.appendChild(progressEl);
    }
    syncEmptyState();
    maybeScroll();
  }

  function clearStream() {
    if (streamTimer) { clearTimeout(streamTimer); streamTimer = null; }
    if (streamDiv) { streamDiv.remove(); streamDiv = null; streamMd = null; }
    if (progressEl) { progressEl.remove(); progressEl = null; }
    if (reasonDiv) { reasonDiv.remove(); reasonDiv = null; reasonBody = null; }
  }

  async function readSSE(resp) {
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) !== -1) {
        const frame = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        if (!frame || frame.startsWith(":")) continue;

        let eventType = "message";
        let data = "";
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) eventType = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trim();
        }
        if (!data) continue;
        const evt = JSON.parse(data);

        if (eventType === "session") {
          state.sessionId = evt.session_id;
          localStorage.setItem(LS_KEYS.sessionId, state.sessionId);
          if (typeof evt.notes === "number") updateContextBadge(evt.notes, evt.chunks);
        } else if (eventType === "snapshot") {
          if (Array.isArray(evt.trace)) {
            counts.reads = evt.trace.filter((t) => t.tool === "read_file").length;
            counts.searches = evt.trace.filter((t) => t.tool === "search_relevant").length;
          }
          if (evt.reasoning) appendReasoning(evt.reasoning, true);
          if (evt.delta) {
            streamBuf = evt.delta;
            ensureStreamBubble();
            renderStream();
          } else if (evt.progress) {
            setProgress(formatProgressLabel(evt.progress, counts));
          }
        } else if (eventType === "progress") {
          if (evt.tool === "read_file") counts.reads += 1;
          else if (evt.tool === "search_relevant") counts.searches += 1;
          setProgress(formatProgressLabel(evt, counts));
        } else if (eventType === "reasoning") {
          if (progressEl) { progressEl.remove(); progressEl = null; }
          appendReasoning(evt.text || "");
        } else if (eventType === "delta") {
          ensureStreamBubble();
          streamBuf += evt.text || "";
          if (!streamTimer) streamTimer = setTimeout(renderStream, 85);
        } else if (eventType === "answer") {
          clearStream();
          addAnswer(evt);
          state.lastPayload = null;
          completed = true;
        } else if (eventType === "error") {
          clearStream();
          addError(evt.message || "Unknown error");
          completed = true;
        } else if (eventType === "idle") {
          completed = true;
          clearStream();
          if (state.sessionId) {
            const sRes = await fetchSession(state.sessionId);
            if (sRes.ok) {
              resetView();
              renderTranscript(sRes.data.transcript);
              el("log-scroller").scrollTop = el("log-scroller").scrollHeight;
            }
          }
        }
      }
    }
  }

  try {
    const resp = await initialFetchFn();
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({}));
      clearStream();
      addError(body.error || `Request failed (${resp.status})`);
      return;
    }
    try {
      await readSSE(resp);
    } catch (streamErr) {
      if (!state.sessionId) throw streamErr;
    }

    let attempt = 0;
    const delays = [600, 1200, 2200, 3500, 5000];
    while (!completed && state.sessionId && attempt < delays.length) {
      setProgress(
        document.hidden
          ? "Paused in background — will resume on return…"
          : "Reconnecting to live response…",
        true,
      );
      await waitUntilVisible();
      setProgress("Reconnecting to live response…", true);
      try {
        const reResp = await resumeChatStream(state.sessionId);
        if (!reResp.ok) throw new Error(`HTTP ${reResp.status}`);
        await readSSE(reResp);
        if (!completed) {
          await new Promise((r) => setTimeout(r, delays[attempt++]));
        }
      } catch {
        await new Promise((r) => setTimeout(r, delays[attempt++]));
      }
    }

    if (!completed) {
      clearStream();
      addError("Connection lost while streaming. Tap Retry or refresh to check if the answer completed.");
    }
  } catch (err) {
    clearStream();
    addError("Connection error: " + err.message);
  } finally {
    setBusyUI(false);
    if (!MOBILE_MQ.matches) focusComposer();
    refreshSidebar();
  }
}

export function ask(payload) {
  state.lastPayload = payload;
  const body = {
    message: payload.message || "",
    regenerate: !!payload.regenerate,
    effort: el("effort").value,
    session_id: state.sessionId,
  };
  if (payload.filters) body.filters = payload.filters;
  if (payload.edit_turn_index != null) body.edit_turn_index = payload.edit_turn_index;
  return runChatStream(
    () => startChatStream(body),
    payload.regenerate ? "Regenerating…" : "Thinking…",
  );
}

function editAndResend(turnIndex, newText, origFilters) {
  if (state.busy || !state.sessionId) return;
  const log = el("log");
  const wraps = [...log.querySelectorAll(".msg-user-wrap")];
  const target = wraps.find((w) => Number(w.dataset.turnIndex) === turnIndex);
  if (target) {
    let cur = target;
    while (cur) {
      const next = cur.nextSibling;
      cur.remove();
      cur = next;
    }
  }
  _turnCounter = turnIndex;
  const filters = origFilters || getActiveFiltersPayload();
  addUserMsg(newText, filters, turnIndex);
  ask({ message: newText, filters, edit_turn_index: turnIndex });
}

export function attachToLiveSession(sid) {
  return runChatStream(() => resumeChatStream(sid), "Resuming live response…");
}

export function sendPrompt(text) {
  if (state.busy || !text) return;
  const filters = getActiveFiltersPayload();
  addUserMsg(text, filters);
  ask({ message: text, filters });
}

function downloadBlob(blob, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

function transcriptToMarkdown(d) {
  const lines = [
    "# " + (d.title || "Vault chat"),
    "",
    `_Exported ${new Date().toISOString().slice(0, 10)} from vault "${state.vaultName}"_`,
    "",
  ];
  for (const e of d.transcript || []) {
    if (e.type === "user") {
      lines.push("## You", "", e.text || "", "");
    } else if (e.type === "answer") {
      lines.push("## Assistant", "", e.answer || "");
      if (e.sources && e.sources.length) lines.push("", "**Sources:** " + e.sources.join(", "));
      if (e.citations && e.citations.length) {
        lines.push("", "**Citations:**");
        e.citations.forEach((c, i) =>
          lines.push(`${i + 1}. ${c.path || "?"} — ${(c.snippet || "").replace(/\s+/g, " ")}`),
        );
      }
      lines.push("");
    }
  }
  return lines.join("\n");
}

export function closeExportMenu() {
  const menu = el("export-menu");
  if (menu && !menu.hidden) {
    menu.hidden = true;
    return true;
  }
  return false;
}

export function initChatView() {
  const scroller = el("log-scroller");
  const scrollBtn = el("scroll-down");
  const log = el("log");

  scroller.addEventListener("scroll", () => {
    _stickToBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 64;
    scrollBtn.style.display = _stickToBottom ? "none" : "flex";
  });
  scrollBtn.addEventListener("click", () => {
    scroller.scrollTop = scroller.scrollHeight;
  });

  // Starter prompt chips
  document.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => {
      if (state.busy) return;
      const prompt = card.dataset.prompt;
      if (prompt) sendPrompt(prompt);
    });
  });

  // Delegated log click handlers
  log.addEventListener("click", (e) => {
    const codeBtn = e.target.closest(".code-copy");
    if (codeBtn) {
      copyText(CODE_STORE[+codeBtn.dataset.ci] || "").then((ok) => {
        codeBtn.textContent = ok ? "Copied ✓" : "Failed";
        setTimeout(() => { codeBtn.textContent = "Copy"; }, 1400);
      });
      return;
    }
    const msgBtn = e.target.closest(".msg-copy");
    if (msgBtn) {
      copyText(state.msgStore[+msgBtn.dataset.mi] || "").then((ok) => {
        const label = msgBtn.querySelector("span");
        if (label) {
          label.textContent = ok ? "Copied" : "Failed";
          setTimeout(() => { label.textContent = "Copy"; }, 1400);
        }
      });
      return;
    }
    const fuChip = e.target.closest(".fu-chip");
    if (fuChip && !state.busy) {
      const question = fuChip.dataset.q || fuChip.textContent.trim();
      fuChip.closest(".followups").remove();
      sendPrompt(question);
      return;
    }
    const regenBtn = e.target.closest(".regen-btn");
    if (regenBtn && !state.busy) {
      regenBtn.closest(".msg.assistant").remove();
      ask({ regenerate: true });
      return;
    }
    const retryBtn = e.target.closest(".retry-btn");
    if (retryBtn && !state.busy && state.lastPayload) {
      retryBtn.closest(".msg.error").remove();
      ask(state.lastPayload);
      return;
    }
    const fbBtn = e.target.closest(".fb-btn");
    if (fbBtn && state.sessionId) {
      const msg = fbBtn.closest(".msg.assistant");
      const idx = [...log.querySelectorAll(".msg.assistant")].indexOf(msg);
      const rating = fbBtn.classList.contains("on") ? null : fbBtn.dataset.rating;
      for (const b of msg.querySelectorAll(".fb-btn")) {
        b.classList.toggle("on", b.dataset.rating === rating);
      }
      sendFeedback(state.sessionId, idx, rating).catch(() => {});
    }
  });

  // Export menu
  const exportBtn = el("export-btn");
  const exportMenu = el("export-menu");
  exportBtn.addEventListener("click", () => { exportMenu.hidden = !exportMenu.hidden; });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#export-wrap")) exportMenu.hidden = true;
  });
  exportMenu.addEventListener("click", async (e) => {
    const fmt = e.target.closest("button[data-fmt]");
    if (!fmt) return;
    exportMenu.hidden = true;
    if (!state.sessionId) return;
    const res = await fetchSession(state.sessionId).catch(() => null);
    if (!res || !res.ok) return;
    const d = res.data;
    const base = (d.title || "vault-chat").replace(/[^\w\- ]+/g, "").trim().slice(0, 60) || "vault-chat";
    if (fmt.dataset.fmt === "json") {
      const payload = {
        title: d.title,
        session_id: d.id,
        created: d.created,
        exported: new Date().toISOString(),
        vault: state.vaultName,
        transcript: d.transcript,
      };
      downloadBlob(
        new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }),
        base + ".json",
      );
    } else {
      downloadBlob(new Blob([transcriptToMarkdown(d)], { type: "text/markdown" }), base + ".md");
    }
  });

  // Composer
  initComposer({
    onSend: (text) => sendPrompt(text),
    onStop: () => stopCurrent(),
  });
}

export async function hydrateInitialSession() {
  if (!state.sessionId) return;
  try {
    const res = await fetchSession(state.sessionId);
    if (!res.ok) throw new Error("gone");
    const d = res.data;
    updateContextBadge(d.notes != null ? d.notes : state.metaNotes, d.chunks != null ? d.chunks : null);
    renderTranscript(d.transcript);
    el("log-scroller").scrollTop = el("log-scroller").scrollHeight;
    if (d.in_flight) attachToLiveSession(state.sessionId);
  } catch {
    state.sessionId = null;
    localStorage.removeItem(LS_KEYS.sessionId);
  }
}
