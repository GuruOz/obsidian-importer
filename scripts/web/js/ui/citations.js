import { ICONS } from "../icons.js";
import { baseName, obsidianUri, state } from "../state.js";

let _popoverEl = null;
let _hideTimer = null;
let _activeChip = null;

function ensurePopover() {
  if (_popoverEl) return _popoverEl;
  const pop = document.createElement("div");
  pop.className = "cite-popover";
  pop.id = "cite-popover";
  pop.hidden = true;
  pop.addEventListener("mouseenter", () => {
    clearTimeout(_hideTimer);
  });
  pop.addEventListener("mouseleave", () => {
    scheduleHide();
  });
  document.body.appendChild(pop);
  _popoverEl = pop;
  return pop;
}

function scheduleHide() {
  clearTimeout(_hideTimer);
  _hideTimer = setTimeout(() => {
    hideCitePopover();
  }, 180);
}

export function hideCitePopover() {
  clearTimeout(_hideTimer);
  if (_popoverEl && !_popoverEl.hidden) {
    _popoverEl.hidden = true;
    _activeChip = null;
    return true;
  }
  return false;
}

function truncateExcerpt(text, limit = 200) {
  const clean = String(text || "").replace(/\s+/g, " ").trim();
  if (clean.length <= limit) return clean;
  return clean.slice(0, limit - 1).trimEnd() + "…";
}

function positionPopover(pop, anchor) {
  const rect = anchor.getBoundingClientRect();
  pop.hidden = false;
  const pw = pop.offsetWidth || 340;
  const ph = pop.offsetHeight || 160;
  let left = rect.left + rect.width / 2 - pw / 2;
  left = Math.max(12, Math.min(left, window.innerWidth - pw - 12));
  let top = rect.bottom + 8;
  if (top + ph > window.innerHeight - 12) {
    top = Math.max(12, rect.top - ph - 8);
  }
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

export function showCitePopover(anchor, cite, num, onOpenNote) {
  if (!cite) return;
  clearTimeout(_hideTimer);
  const pop = ensurePopover();
  _activeChip = anchor;
  pop.innerHTML = "";

  const head = document.createElement("div");
  head.className = "cite-pop-head";

  const title = document.createElement("div");
  title.className = "cite-pop-title";
  title.textContent = `[${num}] ${baseName(cite.path || "note")}`;

  const badge = document.createElement("span");
  if (cite.excluded) {
    badge.className = "cite-pill bad";
    badge.textContent = "Excluded";
  } else if (cite.verified === false) {
    badge.className = "cite-pill warn";
    badge.textContent = "Approximate";
  } else if (cite.unread) {
    badge.className = "cite-pill warn";
    badge.textContent = "Unread";
  } else {
    badge.className = "cite-pill ok";
    badge.textContent = "✓ Verified";
  }
  head.append(title, badge);
  pop.appendChild(head);

  if (cite.section) {
    const sec = document.createElement("div");
    sec.className = "cite-pop-section";
    sec.textContent = cite.section;
    pop.appendChild(sec);
  }

  if (cite.snippet) {
    const snip = document.createElement("div");
    snip.className = "cite-pop-snip";
    snip.textContent = `“${truncateExcerpt(cite.snippet, 200)}”`;
    pop.appendChild(snip);
  }

  if (cite.excluded) {
    const warn = document.createElement("div");
    warn.className = "cite-pop-warn";
    warn.textContent = "This citation pointed to an excluded/raw path and cannot be opened.";
    pop.appendChild(warn);
  } else if (cite.verified === false) {
    const warn = document.createElement("div");
    warn.className = "cite-pop-warn";
    warn.textContent = "This exact text couldn't be located in the note — it may be paraphrased or approximate.";
    pop.appendChild(warn);
  } else if (cite.unread) {
    const warn = document.createElement("div");
    warn.className = "cite-pop-warn";
    warn.textContent = "The assistant cited this snippet without opening the full note during this turn.";
    pop.appendChild(warn);
  }

  if (!cite.excluded && cite.path) {
    const actions = document.createElement("div");
    actions.className = "cite-pop-actions";

    const viewBtn = document.createElement("button");
    viewBtn.type = "button";
    viewBtn.className = "btn btn-sm btn-primary";
    viewBtn.innerHTML = ICONS.note + "<span>Read note</span>";
    viewBtn.addEventListener("click", () => {
      hideCitePopover();
      onOpenNote({ path: cite.path, section: cite.section, snippet: cite.snippet });
    });

    const obsLink = document.createElement("a");
    obsLink.className = "btn btn-sm";
    obsLink.href = obsidianUri(state.vaultName, cite.path);
    obsLink.innerHTML = ICONS.external + "<span>Open in Obsidian</span>";
    obsLink.title = cite.path;

    actions.append(viewBtn, obsLink);
    pop.appendChild(actions);
  }

  positionPopover(pop, anchor);
}

/**
 * Safely convert ONLY explicit [N] citation markers (1 <= N <= citations.length)
 * outside <pre>/<code> into clickable inline citation chips. Never injects
 * fragile text-matching markers if the answer prose omitted [N] markers.
 */
export function injectInlineCitations(mdRoot, citations, onOpenNote) {
  if (!citations || !citations.length) return;
  const count = citations.length;
  const walker = document.createTreeWalker(mdRoot, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement && n.parentElement.closest("pre, code")
      ? NodeFilter.FILTER_REJECT
      : NodeFilter.FILTER_ACCEPT),
  });
  const texts = [];
  let node;
  while ((node = walker.nextNode())) {
    if (/\[\d{1,2}\]/.test(node.nodeValue)) texts.push(node);
  }
  const hasHover = window.matchMedia("(hover: hover)").matches;
  for (const t of texts) {
    const frag = document.createDocumentFragment();
    const re = /\[(\d{1,2})\]/g;
    let last = 0;
    let m;
    while ((m = re.exec(t.nodeValue))) {
      const num = +m[1];
      if (num < 1 || num > count) continue;
      frag.appendChild(document.createTextNode(t.nodeValue.slice(last, m.index)));
      const cite = citations[num - 1];
      const chip = document.createElement("button");
      chip.type = "button";
      const statusCls = cite?.excluded ? " excluded" : (cite?.verified === false ? " unverified" : "");
      chip.className = "cite-chip" + statusCls;
      chip.dataset.n = String(num);
      chip.textContent = cite?.verified === false ? `${num}!` : String(num);
      chip.setAttribute("aria-label", `Citation ${num}: ${baseName(cite?.path || "note")}`);

      if (hasHover) {
        chip.addEventListener("mouseenter", () => showCitePopover(chip, cite, num, onOpenNote));
        chip.addEventListener("mouseleave", scheduleHide);
        chip.addEventListener("click", (e) => {
          e.stopPropagation();
          hideCitePopover();
          if (cite && !cite.excluded && cite.path) {
            onOpenNote({ path: cite.path, section: cite.section, snippet: cite.snippet });
          } else {
            showCitePopover(chip, cite, num, onOpenNote);
          }
        });
      } else {
        chip.addEventListener("click", (e) => {
          e.stopPropagation();
          if (_activeChip === chip && _popoverEl && !_popoverEl.hidden) {
            hideCitePopover();
          } else {
            showCitePopover(chip, cite, num, onOpenNote);
          }
        });
      }
      frag.appendChild(chip);
      last = m.index + m[0].length;
    }
    if (!last) continue;
    frag.appendChild(document.createTextNode(t.nodeValue.slice(last)));
    t.replaceWith(frag);
  }
}

/**
 * Compact horizontal source strip merging citations and sources (deduped by path).
 * Works cleanly even when the answer prose has no inline [N] markers.
 */
export function buildSourceStrip(sources, citations, onOpenNote) {
  const byPath = new Map();
  const citeList = Array.isArray(citations) ? citations : [];
  citeList.forEach((c, idx) => {
    if (!c || !c.path) return;
    const key = String(c.path).replace(/\\/g, "/").toLowerCase();
    if (!byPath.has(key)) {
      byPath.set(key, {
        path: c.path,
        num: idx + 1,
        section: c.section || null,
        snippet: c.snippet || null,
        verified: c.verified,
        excluded: c.excluded,
      });
    }
  });
  for (const s of Array.isArray(sources) ? sources : []) {
    if (!s) continue;
    const key = String(s).replace(/\\/g, "/").toLowerCase();
    if (!byPath.has(key)) {
      byPath.set(key, { path: s, num: null, section: null, snippet: null, verified: true, excluded: false });
    }
  }
  if (!byPath.size) return null;

  const strip = document.createElement("div");
  strip.className = "source-strip";
  for (const item of byPath.values()) {
    const card = document.createElement("div");
    card.className = "source-card";
    card.title = item.path;
    card.setAttribute("role", "button");
    card.tabIndex = 0;

    const top = document.createElement("div");
    top.className = "source-card-top";
    if (item.num != null) {
      const n = document.createElement("span");
      n.className = "source-card-num" + (item.verified === false || item.excluded ? " warn" : "");
      n.textContent = String(item.num);
      top.appendChild(n);
    }
    const title = document.createElement("span");
    title.className = "source-card-title";
    title.textContent = baseName(item.path);
    top.appendChild(title);

    const foot = document.createElement("div");
    foot.className = "source-card-foot";
    const pathEl = document.createElement("span");
    pathEl.className = "source-card-path";
    const folder = String(item.path).replace(/\\/g, "/").split("/").slice(0, -1).join("/");
    pathEl.textContent = item.section || folder || item.path;

    const obs = document.createElement("a");
    obs.className = "source-card-obs";
    obs.href = obsidianUri(state.vaultName, item.path);
    obs.title = "Open in Obsidian";
    obs.innerHTML = ICONS.external;
    obs.addEventListener("click", (e) => e.stopPropagation());

    foot.append(pathEl, obs);
    card.append(top, foot);

    const open = () => {
      if (item.excluded) return;
      onOpenNote({ path: item.path, section: item.section, snippet: item.snippet });
    };
    card.addEventListener("click", open);
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        open();
      }
    });
    strip.appendChild(card);
  }
  return strip;
}

export function initCitationsGlobalListeners() {
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".cite-popover") && !e.target.closest(".cite-chip")) {
      hideCitePopover();
    }
  });
}
