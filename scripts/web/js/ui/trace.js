import { ICONS } from "../icons.js";
import { baseName, formatRetrievalMode, state } from "../state.js";

export function formatProgressLabel(evt, counts = null) {
  if (!evt || !evt.tool) return "Thinking…";
  const args = evt.args || {};
  if (evt.tool === "search_relevant") {
    const q = args.query || (Array.isArray(args.queries) ? args.queries[0] : "") || "";
    return q ? `Searching vault for “${q}”…` : "Searching vault…";
  }
  if (evt.tool === "grep_search") {
    return args.query ? `Scanning notes for “${args.query}”…` : "Scanning notes…";
  }
  if (evt.tool === "glob_search") {
    return args.pattern ? `Finding files matching “${args.pattern}”…` : "Finding files…";
  }
  if (evt.tool === "read_file") {
    if (counts && counts.reads > 1) return `Reading ${counts.reads} notes…`;
    const name = String(args.path || "").split("/").pop();
    return name ? `Reading ${name}…` : "Reading note…";
  }
  return "Searching vault…";
}

export function createLiveTracePill(label, isReconnecting = false) {
  const div = document.createElement("div");
  div.className = "progress" + (isReconnecting ? " reconnecting" : "");
  const dot = document.createElement("span");
  dot.className = "pulse-dot";
  const span = document.createElement("span");
  span.className = "progress-text";
  span.textContent = label;
  div.append(dot, span);
  return div;
}

export function createReasoningDisclosure(initialText = "") {
  const details = document.createElement("details");
  details.className = "reasoning";
  const summary = document.createElement("summary");
  const caret = document.createElement("span");
  caret.className = "disclosure-caret";
  caret.innerHTML = ICONS.chevron;
  const label = document.createElement("span");
  label.textContent = "Thinking";
  summary.append(caret, label);
  const body = document.createElement("div");
  body.className = "reasoning-body";
  body.textContent = initialText;
  details.append(summary, body);
  return { details, body };
}

export function renderTraceDisclosure(trace, elapsed, onOpenNote) {
  if (!trace || (!trace.tool_calls && !(trace.steps && trace.steps.length))) return null;
  const steps = Array.isArray(trace.steps) ? trace.steps : [];
  const qCount = trace.queries_count || 0;
  const notesRead = Array.isArray(trace.notes_read) ? trace.notes_read : [];

  const summaryBits = [];
  if (qCount > 0) summaryBits.push(`Searched ${qCount} ${qCount === 1 ? "query" : "queries"}`);
  if (notesRead.length > 0) summaryBits.push(`Read ${notesRead.length} ${notesRead.length === 1 ? "note" : "notes"}`);
  if (!summaryBits.length) summaryBits.push(`${steps.length} tool ${steps.length === 1 ? "step" : "steps"}`);
  if (elapsed != null) summaryBits.push(`${elapsed}s`);

  const details = document.createElement("details");
  details.className = "trace-box";
  const summary = document.createElement("summary");

  const caret = document.createElement("span");
  caret.className = "disclosure-caret";
  caret.innerHTML = ICONS.chevron;
  const text = document.createElement("span");
  text.textContent = summaryBits.join(" · ");
  summary.append(caret, text);

  const modeLabel = formatRetrievalMode(trace.retrieval_mode || state.retrievalMode);
  const rrLabel = trace.reranker || "";
  if (modeLabel) {
    const modeEl = document.createElement("span");
    modeEl.className = "trace-summary-mode";
    modeEl.textContent = rrLabel ? `${modeLabel} (${rrLabel})` : modeLabel;
    summary.appendChild(modeEl);
  }

  const body = document.createElement("div");
  body.className = "trace-body";

  if (trace.filters && Object.keys(trace.filters).length) {
    const fRow = document.createElement("div");
    fRow.className = "trace-meta-line";
    const fp = [];
    if (trace.filters.path_prefix) fp.push(`folder: ${trace.filters.path_prefix}`);
    if (trace.filters.date_from) fp.push(`from: ${trace.filters.date_from}`);
    if (trace.filters.date_to) fp.push(`to: ${trace.filters.date_to}`);
    fRow.textContent = "Scope filters: " + fp.join(" · ");
    body.appendChild(fRow);
  }

  for (const st of steps) {
    const row = document.createElement("div");
    row.className = "trace-row";
    const head = document.createElement("div");
    head.className = "trace-row-head";

    const badge = document.createElement("span");
    badge.className = "trace-badge";
    badge.textContent = st.tool || "tool";
    head.appendChild(badge);

    const desc = document.createElement("span");
    if (st.tool === "search_relevant") {
      const qs = Array.isArray(st.queries) && st.queries.length ? st.queries.join(" | ") : "";
      desc.textContent = qs ? `“${qs}”` : "semantic/lexical search";
      if (typeof st.hits === "number") desc.textContent += ` → ${st.hits} hit${st.hits === 1 ? "" : "s"}`;
    } else if (st.tool === "read_file") {
      desc.textContent = st.path || "note";
    } else if (st.tool === "grep_search") {
      desc.textContent = `“${st.query || ""}” → ${st.hits || 0} match${st.hits === 1 ? "" : "es"}`;
    } else if (st.tool === "glob_search") {
      desc.textContent = `“${st.pattern || ""}” → ${st.hits || 0} file${st.hits === 1 ? "" : "s"}`;
    }
    head.appendChild(desc);

    if (st.low_confidence) {
      const lc = document.createElement("span");
      lc.className = "trace-badge low";
      lc.textContent = "low confidence";
      head.appendChild(lc);
    }

    if (typeof st.elapsed_ms === "number") {
      const ms = document.createElement("span");
      ms.className = "trace-meta-line";
      ms.textContent = `${st.elapsed_ms}ms`;
      head.appendChild(ms);
    }

    row.appendChild(head);

    if (st.tool === "search_relevant" && Array.isArray(st.top_scores) && st.top_scores.length) {
      const scoresWrap = document.createElement("div");
      scoresWrap.className = "trace-scores";
      for (const sc of st.top_scores) {
        const sRow = document.createElement("div");
        sRow.className = "trace-score-item";
        const val = document.createElement("span");
        val.className = "trace-score-val";
        val.textContent = sc.score != null ? Number(sc.score).toFixed(3) : "—";
        const link = document.createElement("button");
        link.type = "button";
        link.className = "trace-score-link";
        link.textContent = baseName(sc.path || "");
        link.title = `${sc.path || ""}${sc.method ? ` (${sc.method})` : ""}`;
        link.addEventListener("click", () => {
          if (sc.path) onOpenNote({ path: sc.path });
        });
        sRow.append(val, link);
        scoresWrap.appendChild(sRow);
      }
      row.appendChild(scoresWrap);
    }
    body.appendChild(row);
  }

  if (notesRead.length) {
    const notesRow = document.createElement("div");
    notesRow.className = "trace-row";
    const lbl = document.createElement("div");
    lbl.className = "trace-meta-line";
    lbl.textContent = "Opened notes:";
    const list = document.createElement("div");
    list.className = "trace-notes-list";
    for (const np of notesRead) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "trace-note-btn";
      btn.textContent = baseName(np);
      btn.title = np;
      btn.addEventListener("click", () => onOpenNote({ path: np }));
      list.appendChild(btn);
    }
    notesRow.append(lbl, list);
    body.appendChild(notesRow);
  }

  details.append(summary, body);
  return details;
}
