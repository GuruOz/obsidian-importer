import { fetchNote } from "../api.js";
import { ICONS } from "../icons.js";
import { escapeHtml, extractFrontmatter, normalizeForMatch, renderMarkdown } from "../markdown.js";
import { TABLET_MQ, copyText, formatRelativeDate, obsidianUri, state } from "../state.js";

function drawerEl() { return document.getElementById("note-drawer"); }
function backdropEl() { return document.getElementById("drawer-backdrop"); }

function syncBackdrop() {
  const bd = backdropEl();
  if (!bd) return;
  bd.classList.toggle("show", TABLET_MQ.matches && state.drawerOpen);
}

export function isDrawerOpen() {
  return state.drawerOpen;
}

export function closeNoteDrawer() {
  if (!state.drawerOpen) return false;
  state.drawerOpen = false;
  state.currentNotePath = null;
  const d = drawerEl();
  if (d) d.classList.remove("open");
  syncBackdrop();
  return true;
}

function highlightSectionAndSnippet(container, section, snippet) {
  let scrollTarget = null;

  // 1. Highlight cited section heading
  if (section) {
    const leaf = String(section).split(">").pop().replace(/^#+\s*/, "").trim();
    const targetNorm = normalizeForMatch(leaf);
    if (targetNorm) {
      const headings = [...container.querySelectorAll("h1, h2, h3, h4, h5, h6")];
      const match = headings.find((h) => {
        const hn = h.dataset.headingNorm || normalizeForMatch(h.textContent);
        return hn && (hn === targetNorm || hn.includes(targetNorm) || targetNorm.includes(hn));
      });
      if (match) {
        match.classList.add("note-section-active");
        scrollTarget = match;
      }
    }
  }

  // 2. Highlight cited snippet inside text nodes (never across pre/code tags)
  const rawSnip = String(snippet || "").replace(/\s+/g, " ").trim();
  const probe = rawSnip.split(/\.{3}|…/)[0].trim();
  const snippetClean = probe.length >= 10 ? probe.slice(0, 120) : "";
  if (snippetClean) {
    const needles = [snippetClean];
    if (snippetClean.length > 48) needles.push(snippetClean.slice(0, 48));
    for (const needle of needles) {
      const nl = needle.toLowerCase();
      const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
        acceptNode: (n) => (n.parentElement && n.parentElement.closest("pre, code, mark")
          ? NodeFilter.FILTER_REJECT
          : NodeFilter.FILTER_ACCEPT),
      });
      let node;
      while ((node = walker.nextNode())) {
        const val = node.nodeValue || "";
        const idx = val.toLowerCase().indexOf(nl);
        if (idx !== -1) {
          const before = val.slice(0, idx);
          const matched = val.slice(idx, idx + needle.length);
          const after = val.slice(idx + needle.length);
          const frag = document.createDocumentFragment();
          if (before) frag.appendChild(document.createTextNode(before));
          const mark = document.createElement("mark");
          mark.className = "note-highlight";
          mark.textContent = matched;
          frag.appendChild(mark);
          if (after) frag.appendChild(document.createTextNode(after));
          node.replaceWith(frag);
          scrollTarget = mark;
          break;
        }
      }
      if (scrollTarget && scrollTarget.tagName === "MARK") break;
    }
  }

  // Scroll ONLY the drawer body (preserve chat scroll position!)
  if (scrollTarget) {
    const body = document.getElementById("drawer-body");
    if (body) {
      requestAnimationFrame(() => {
        const topOffset = scrollTarget.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop;
        body.scrollTo({ top: Math.max(0, topOffset - 48), behavior: "smooth" });
      });
    }
  }
}

export async function openNoteDrawer({ path, section = null, snippet = null, pushHistory = true }) {
  if (!path) return;
  const d = drawerEl();
  const titleEl = document.getElementById("drawer-title");
  const pathEl = document.getElementById("drawer-path");
  const metaEl = document.getElementById("drawer-meta");
  const obsEl = document.getElementById("drawer-obsidian");
  const bodyEl = document.getElementById("drawer-body");
  const backBtn = document.getElementById("drawer-back");
  if (!d || !bodyEl) return;

  if (pushHistory && state.currentNotePath && state.currentNotePath !== path) {
    state.drawerHistory.push(state.currentNotePath);
  }
  backBtn.classList.toggle("visible", state.drawerHistory.length > 0);

  state.drawerOpen = true;
  state.currentNotePath = path;
  d.classList.add("open");
  syncBackdrop();

  titleEl.textContent = String(path).split("/").pop().replace(/\.md$/i, "");
  pathEl.textContent = path;
  metaEl.textContent = "";
  obsEl.href = obsidianUri(state.vaultName, path);
  bodyEl.innerHTML = '<div class="drawer-loading">Loading note…</div>';
  bodyEl.scrollTop = 0;

  let note = state.noteCache.get(path);
  if (!note) {
    try {
      const res = await fetchNote(path);
      if (!res.ok) {
        if (state.currentNotePath !== path) return;
        bodyEl.innerHTML = `<div class="drawer-error">${escapeHtml(res.data.error || `Failed to load note (${res.status})`)}</div>`;
        return;
      }
      note = res.data;
      if (state.noteCache.size > 40) {
        const firstKey = state.noteCache.keys().next().value;
        state.noteCache.delete(firstKey);
      }
      state.noteCache.set(path, note);
      if (note.path && note.path !== path) state.noteCache.set(note.path, note);
    } catch (err) {
      if (state.currentNotePath !== path) return;
      bodyEl.innerHTML = `<div class="drawer-error">Could not load note: ${escapeHtml(err.message)}</div>`;
      return;
    }
  }

  if (state.currentNotePath !== path) return;
  titleEl.textContent = note.title || titleEl.textContent;
  pathEl.textContent = note.path || path;
  obsEl.href = obsidianUri(state.vaultName, note.path || path);
  metaEl.textContent = note.mtime ? `Updated ${formatRelativeDate(note.mtime)}` : "";

  const { meta, body } = extractFrontmatter(note.content || "");
  bodyEl.innerHTML = "";

  if (meta && meta.length) {
    const fm = document.createElement("details");
    fm.className = "drawer-frontmatter";
    const sum = document.createElement("summary");
    sum.textContent = `Properties (${meta.length})`;
    const pills = document.createElement("div");
    pills.className = "drawer-fm-pills";
    for (const row of meta) {
      const p = document.createElement("span");
      p.className = "fm-pill";
      p.innerHTML = `<strong>${escapeHtml(row.key)}:</strong> ${escapeHtml(row.value)}`;
      pills.appendChild(p);
    }
    fm.append(sum, pills);
    bodyEl.appendChild(fm);
  }

  const contentDiv = document.createElement("div");
  contentDiv.id = "drawer-content";
  contentDiv.className = "md";
  contentDiv.innerHTML = renderMarkdown(body, { obsidian: true });
  bodyEl.appendChild(contentDiv);

  highlightSectionAndSnippet(contentDiv, section, snippet);
}

export function initDrawer() {
  const closeBtn = document.getElementById("drawer-close");
  const copyBtn = document.getElementById("drawer-copy-path");
  const backBtn = document.getElementById("drawer-back");
  const bodyEl = document.getElementById("drawer-body");
  const bd = backdropEl();

  if (closeBtn) closeBtn.addEventListener("click", closeNoteDrawer);
  if (bd) bd.addEventListener("click", closeNoteDrawer);

  if (backBtn) {
    backBtn.addEventListener("click", () => {
      const prev = state.drawerHistory.pop();
      if (prev) openNoteDrawer({ path: prev, pushHistory: false });
      backBtn.classList.toggle("visible", state.drawerHistory.length > 0);
    });
  }

  if (copyBtn) {
    copyBtn.addEventListener("click", () => {
      const pathText = document.getElementById("drawer-path")?.textContent || "";
      if (!pathText) return;
      copyText(pathText).then((ok) => {
        copyBtn.innerHTML = ok ? `${ICONS.check}<span>Copied</span>` : `${ICONS.copy}<span>Copy path</span>`;
        setTimeout(() => {
          copyBtn.innerHTML = `${ICONS.copy}<span>Copy path</span>`;
        }, 1400);
      });
    });
  }

  if (bodyEl) {
    bodyEl.addEventListener("click", (e) => {
      const wl = e.target.closest(".wikilink");
      if (wl) {
        const target = wl.dataset.note;
        const sec = wl.dataset.section || null;
        if (target) openNoteDrawer({ path: target, section: sec });
        return;
      }
      const codeBtn = e.target.closest(".code-copy");
      if (codeBtn) {
        import("../markdown.js").then(({ CODE_STORE }) => {
          copyText(CODE_STORE[+codeBtn.dataset.ci] || "").then((ok) => {
            codeBtn.textContent = ok ? "Copied ✓" : "Failed";
            setTimeout(() => { codeBtn.textContent = "Copy"; }, 1400);
          });
        });
      }
    });
  }

  TABLET_MQ.addEventListener("change", syncBackdrop);
}
