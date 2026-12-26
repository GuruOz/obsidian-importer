import { ICONS } from "../icons.js";
import { renderMarkdown } from "../markdown.js";
import { copyText, state } from "../state.js";
import { buildSourceStrip, injectInlineCitations } from "./citations.js";
import { createReasoningDisclosure, renderTraceDisclosure } from "./trace.js";

const CONF_LABELS = {
  high: "High confidence",
  medium: "Medium confidence",
  low: "Low confidence",
  not_found: "Not found in vault",
};

export function createUserMessageEl(text, filters, turnIndex, { onEditTurn }) {
  const wrap = document.createElement("div");
  wrap.className = "msg msg-user-wrap";
  wrap.dataset.turnIndex = String(turnIndex);

  const bubble = document.createElement("div");
  bubble.className = "msg user";
  bubble.textContent = text;
  wrap.appendChild(bubble);

  if (filters && (filters.path_prefix || filters.date_from || filters.date_to)) {
    const fRow = document.createElement("div");
    fRow.className = "msg-user-filters";
    if (filters.path_prefix) {
      const tag = document.createElement("span");
      tag.className = "msg-filter-tag";
      tag.textContent = filters.path_prefix.replace(/\/$/, "");
      fRow.appendChild(tag);
    }
    if (filters.date_from || filters.date_to) {
      const tag = document.createElement("span");
      tag.className = "msg-filter-tag";
      tag.textContent = filters.date_from && filters.date_to
        ? `${filters.date_from} → ${filters.date_to}`
        : (filters.date_from ? `Since ${filters.date_from}` : `Until ${filters.date_to}`);
      fRow.appendChild(tag);
    }
    wrap.appendChild(fRow);
  }

  const actions = document.createElement("div");
  actions.className = "msg-user-actions";

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.title = "Copy message";
  copyBtn.innerHTML = ICONS.copy;
  copyBtn.addEventListener("click", () => {
    copyText(text).then((ok) => {
      copyBtn.innerHTML = ok ? ICONS.check : ICONS.copy;
      setTimeout(() => { copyBtn.innerHTML = ICONS.copy; }, 1200);
    });
  });

  const editBtn = document.createElement("button");
  editBtn.type = "button";
  editBtn.title = "Edit & resend";
  editBtn.innerHTML = ICONS.edit;
  editBtn.addEventListener("click", () => {
    if (state.busy) return;
    openInlineEdit(wrap, text, filters, turnIndex, onEditTurn);
  });

  actions.append(copyBtn, editBtn);
  wrap.appendChild(actions);
  return wrap;
}

function openInlineEdit(wrap, origText, filters, turnIndex, onEditTurn) {
  if (wrap.querySelector(".msg-edit-box")) return;
  const bubble = wrap.querySelector(".msg.user");
  const acts = wrap.querySelector(".msg-user-actions");
  if (bubble) bubble.style.display = "none";
  if (acts) acts.style.display = "none";

  const box = document.createElement("div");
  box.className = "msg-edit-box";
  const ta = document.createElement("textarea");
  ta.value = origText;
  const row = document.createElement("div");
  row.className = "msg-edit-actions";

  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "btn btn-sm";
  cancel.textContent = "Cancel";

  const save = document.createElement("button");
  save.type = "button";
  save.className = "btn btn-sm btn-primary";
  save.textContent = "Save & Resend";

  const restore = () => {
    box.remove();
    if (bubble) bubble.style.display = "";
    if (acts) acts.style.display = "";
  };

  const commit = () => {
    const next = ta.value.trim();
    if (!next) return;
    onEditTurn(turnIndex, next, filters || null);
  };

  cancel.addEventListener("click", restore);
  save.addEventListener("click", commit);
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      commit();
    } else if (e.key === "Escape") {
      e.preventDefault();
      restore();
    }
  });

  row.append(cancel, save);
  box.append(ta, row);
  wrap.appendChild(box);
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
}

export function createAssistantMessageEl(payload, { onOpenNote }) {
  const div = document.createElement("div");
  div.className = "msg assistant";

  const avatar = document.createElement("div");
  avatar.className = "ai-avatar";
  avatar.innerHTML = ICONS.sparkle;

  const body = document.createElement("div");
  body.className = "ai-body";

  // 1. Collapsible retrieval trace
  const traceEl = renderTraceDisclosure(payload.trace, payload.elapsed, onOpenNote);
  if (traceEl) body.appendChild(traceEl);

  // 2. Persisted collapsible Thinking block
  if (payload.reasoning) {
    const { details } = createReasoningDisclosure(payload.reasoning);
    body.appendChild(details);
  }

  // 3. Confidence badge & abstention banner
  const conf = String(payload.confidence || "").toLowerCase();
  if (conf && CONF_LABELS[conf]) {
    const confRow = document.createElement("div");
    confRow.className = "conf-row";
    const badge = document.createElement("span");
    badge.className = `conf-badge ${conf}`;
    badge.textContent = CONF_LABELS[conf];
    confRow.appendChild(badge);
    body.appendChild(confRow);

    if (conf === "low" || conf === "not_found") {
      const banner = document.createElement("div");
      banner.className = `conf-banner ${conf}`;
      banner.innerHTML = ICONS.alert;
      const msgSpan = document.createElement("span");
      msgSpan.textContent = conf === "not_found"
        ? "No direct supporting evidence was found in your vault. Try broadening your scope filters or rephrasing."
        : "Evidence in the vault is weak or indirect — double-check the cited notes directly.";
      banner.appendChild(msgSpan);
      body.appendChild(banner);
    }
  }

  // 4. Rendered Markdown with safe inline citations
  const mdDiv = document.createElement("div");
  mdDiv.className = "md";
  mdDiv.innerHTML = renderMarkdown(
    payload.answer || (payload.stopped ? "*Stopped before an answer was produced.*" : ""),
  );

  const citations = payload.citations || [];
  if (citations.length) {
    div.dataset.cs = String(state.citeStore.length);
    state.citeStore.push(citations);
    injectInlineCitations(mdDiv, citations, onOpenNote);
  }
  body.appendChild(mdDiv);

  // 5. Horizontal source strip (always works even if prose has no [N] markers)
  const sourceStrip = buildSourceStrip(payload.sources || [], citations, onOpenNote);
  if (sourceStrip) body.appendChild(sourceStrip);

  // 6. Consolidated footer (Copy, Regenerate, Thumbs up/down, usage/cache/elapsed stats)
  const footer = document.createElement("div");
  footer.className = "msg-footer";
  const actions = document.createElement("div");
  actions.className = "msg-actions";

  const mi = state.msgStore.length;
  state.msgStore.push(payload.answer || "");
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "msg-copy";
  copyBtn.dataset.mi = String(mi);
  copyBtn.innerHTML = ICONS.copy + "<span>Copy</span>";

  const regenBtn = document.createElement("button");
  regenBtn.type = "button";
  regenBtn.className = "regen-btn";
  regenBtn.innerHTML = ICONS.regen + "<span>Regenerate</span>";

  actions.append(copyBtn, regenBtn);
  for (const rating of ["up", "down"]) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "fb-btn" + (payload.feedback === rating ? " on" : "");
    btn.dataset.rating = rating;
    btn.title = rating === "up" ? "Good response" : "Bad response";
    btn.innerHTML = rating === "up" ? ICONS.up : ICONS.down;
    actions.appendChild(btn);
  }
  footer.appendChild(actions);

  const metaBits = [];
  if (payload.usage && (payload.usage.input_tokens || payload.usage.output_tokens)) {
    const u = payload.usage;
    let bit = `↑${(u.input_tokens || 0).toLocaleString()}`;
    if (u.cached_tokens) {
      bit += ` (${Math.round((100 * u.cached_tokens) / (u.input_tokens || 1))}% cached)`;
    }
    bit += ` ↓${(u.output_tokens || 0).toLocaleString()}`;
    if (u.reasoning_tokens) bit += ` · ${u.reasoning_tokens.toLocaleString()} thinking`;
    metaBits.push(bit);
  }
  if (payload.elapsed != null) metaBits.push(`${payload.elapsed}s`);
  if (payload.stopped) metaBits.push("stopped");
  if (metaBits.length) {
    const meta = document.createElement("div");
    meta.className = "msg-meta";
    meta.textContent = metaBits.join(" · ");
    footer.appendChild(meta);
  }
  body.appendChild(footer);

  // 7. Follow-up chips
  const followups = payload.followups || [];
  if (followups.length) {
    const fuRow = document.createElement("div");
    fuRow.className = "followups";
    for (const q of followups.slice(0, 3)) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "fu-chip";
      chip.dataset.q = q;
      const span = document.createElement("span");
      span.textContent = q;
      chip.innerHTML = ICONS.arrow;
      chip.appendChild(span);
      fuRow.appendChild(chip);
    }
    body.appendChild(fuRow);
  }

  div.append(avatar, body);
  return div;
}
