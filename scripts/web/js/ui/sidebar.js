import { fetchSessions, patchSession, deleteSessionApi } from "../api.js";
import { ICONS } from "../icons.js";
import { LS_KEYS, MOBILE_MQ, state } from "../state.js";

let _callbacks = { onSwitch: () => {}, onNewChat: () => {} };
let _searchTimer = null;

function el(id) {
  return document.getElementById(id);
}

export function bucketOf(ts) {
  const now = new Date();
  const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const today = startOfDay(now);
  const day = startOfDay(new Date(ts * 1000));
  if (day >= today) return "Today";
  if (day >= today - 864e5) return "Yesterday";
  if (day >= today - 7 * 864e5) return "Previous 7 Days";
  return "Older";
}

export function markActiveSession() {
  const list = el("sess-list");
  if (!list) return;
  for (const item of list.querySelectorAll(".sess")) {
    item.classList.toggle("active", item.dataset.id === state.sessionId);
  }
}

export function syncSidebarBackdrop() {
  const sb = el("sidebar");
  const bd = el("sb-backdrop");
  if (!sb || !bd) return;
  bd.classList.toggle("show", MOBILE_MQ.matches && !sb.classList.contains("collapsed"));
}

export function closeMobileSidebar() {
  const sb = el("sidebar");
  if (sb && MOBILE_MQ.matches && !sb.classList.contains("collapsed")) {
    sb.classList.add("collapsed");
    syncSidebarBackdrop();
    return true;
  }
  return false;
}

export async function refreshSidebar() {
  const list = el("sess-list");
  if (!list) return;
  const q = state.searchQuery;
  let sessions;
  try {
    sessions = (await fetchSessions(q)).sessions || [];
  } catch {
    return;
  }
  if (q !== state.searchQuery) return;
  list.innerHTML = "";
  if (!sessions.length) {
    const empty = document.createElement("div");
    empty.id = "sess-empty";
    empty.textContent = q ? "No matching chats" : "No chats yet";
    list.appendChild(empty);
    return;
  }
  let bucket = null;
  for (const s of sessions) {
    const label = q ? "Results" : (s.pinned ? "Pinned" : bucketOf(s.last_used));
    if (label !== bucket) {
      bucket = label;
      const head = document.createElement("div");
      head.className = "sess-bucket";
      head.textContent = label;
      list.appendChild(head);
    }
    const item = document.createElement("div");
    item.className = "sess";
    item.dataset.id = s.id;
    if (s.pinned) {
      item.dataset.pinned = "1";
      const mark = document.createElement("span");
      mark.className = "pin-mark";
      mark.innerHTML = ICONS.pin;
      item.appendChild(mark);
    }
    const title = document.createElement("span");
    title.className = "sess-title";
    title.textContent = s.title;
    title.title = s.title;

    const act = document.createElement("span");
    act.className = "sess-act";
    const pin = document.createElement("button");
    pin.type = "button";
    pin.className = "sess-pin";
    pin.title = s.pinned ? "Unpin" : "Pin";
    pin.innerHTML = ICONS.pin;

    const ren = document.createElement("button");
    ren.type = "button";
    ren.className = "sess-rename";
    ren.title = "Rename";
    ren.innerHTML = ICONS.edit;

    const del = document.createElement("button");
    del.type = "button";
    del.className = "sess-del";
    del.title = "Delete";
    del.innerHTML = ICONS.trash;

    act.append(pin, ren, del);
    item.append(title, act);
    list.appendChild(item);
  }
  markActiveSession();
}

async function togglePin(item) {
  try {
    await patchSession(item.dataset.id, { pinned: !item.dataset.pinned });
  } catch {}
  refreshSidebar();
}

function startRename(item) {
  const titleEl = item.querySelector(".sess-title");
  if (!titleEl) return;
  const orig = titleEl.textContent;
  const box = document.createElement("input");
  box.className = "sess-edit";
  box.value = orig;
  titleEl.replaceWith(box);
  box.focus();
  box.select();
  let done = false;
  const commit = async () => {
    if (done) return;
    done = true;
    const title = box.value.trim();
    if (title && title !== orig) {
      try {
        await patchSession(item.dataset.id, { title });
      } catch {}
    }
    refreshSidebar();
  };
  box.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commit();
    } else if (e.key === "Escape") {
      done = true;
      refreshSidebar();
    }
  });
  box.addEventListener("blur", commit);
}

async function deleteSession(id) {
  if (!confirm("Delete this chat?")) return;
  try {
    const res = await deleteSessionApi(id);
    if (!res.ok) {
      alert(res.data.error || "Delete failed");
      return;
    }
  } catch {
    return;
  }
  state.viewCache.delete(id);
  if (id === state.sessionId) _callbacks.onNewChat();
  refreshSidebar();
}

export function initSidebar(callbacks) {
  _callbacks = { ..._callbacks, ...callbacks };
  const sidebar = el("sidebar");
  const backdrop = el("sb-backdrop");
  const list = el("sess-list");
  const searchBox = el("sess-search");
  const toggleBtn = el("sb-toggle");

  if (localStorage.getItem(LS_KEYS.sidebar) === "0" || MOBILE_MQ.matches) {
    sidebar.classList.add("collapsed");
  }
  syncSidebarBackdrop();

  MOBILE_MQ.addEventListener("change", (e) => {
    if (e.matches) sidebar.classList.add("collapsed");
    syncSidebarBackdrop();
  });

  toggleBtn.addEventListener("click", () => {
    sidebar.classList.toggle("collapsed");
    localStorage.setItem(LS_KEYS.sidebar, sidebar.classList.contains("collapsed") ? "0" : "1");
    syncSidebarBackdrop();
  });

  backdrop.addEventListener("click", () => {
    sidebar.classList.add("collapsed");
    syncSidebarBackdrop();
  });

  list.addEventListener("click", (e) => {
    const item = e.target.closest(".sess");
    if (!item) return;
    if (e.target.closest(".sess-pin")) { togglePin(item); return; }
    if (e.target.closest(".sess-rename")) { startRename(item); return; }
    if (e.target.closest(".sess-del")) { deleteSession(item.dataset.id); return; }
    if (e.target.closest(".sess-edit")) return;
    _callbacks.onSwitch(item.dataset.id);
    if (MOBILE_MQ.matches) {
      sidebar.classList.add("collapsed");
      syncSidebarBackdrop();
    }
  });

  searchBox.addEventListener("input", () => {
    clearTimeout(_searchTimer);
    _searchTimer = setTimeout(() => {
      state.searchQuery = searchBox.value.trim();
      refreshSidebar();
    }, 180);
  });

  searchBox.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && searchBox.value) {
      e.stopPropagation();
      searchBox.value = "";
      state.searchQuery = "";
      refreshSidebar();
    }
  });
}
