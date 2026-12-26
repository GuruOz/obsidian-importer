// Thin fetch wrappers for all backend API endpoints

async function fetchJson(url, opts) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

export function fetchMeta() {
  return fetch("/api/meta").then((r) => r.json());
}

export function fetchNote(path) {
  return fetchJson(`/api/note?path=${encodeURIComponent(path)}`);
}

export function fetchSessions(q) {
  const url = "/api/sessions" + (q ? `?q=${encodeURIComponent(q)}` : "");
  return fetch(url).then((r) => r.json());
}

export function fetchSession(sid) {
  return fetchJson(`/api/sessions/${encodeURIComponent(sid)}`);
}

export function patchSession(sid, body) {
  return fetch(`/api/sessions/${encodeURIComponent(sid)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function deleteSessionApi(sid) {
  return fetchJson(`/api/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
}

export function sendFeedback(sid, answerIndex, rating) {
  return fetch(`/api/sessions/${encodeURIComponent(sid)}/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ answer_index: answerIndex, rating }),
  });
}

export function startChatStream(body) {
  return fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function resumeChatStream(sid) {
  return fetch(`/api/sessions/${encodeURIComponent(sid)}/stream`);
}

export function stopChat(sid) {
  return fetch("/api/chat/stop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sid }),
  });
}

// Settings / Ingestion / Ledger / Connections / Logs / Simulator / System
export function fetchSettingsList() {
  return fetch("/api/settings").then((r) => r.json());
}

export function fetchSettingFile(filename) {
  return fetchJson(`/api/settings/${filename}`);
}

export function saveSettingFile(filename, payload) {
  return fetchJson(`/api/settings/${filename}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function restartSystem() {
  return fetchJson("/api/system/restart", { method: "POST" });
}

export function fetchIngestStatus() {
  return fetch("/api/ingest/status").then((r) => r.json());
}

export function startIngest(source, body) {
  return fetchJson(`/api/ingest/${source}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function stopIngest(source) {
  return fetchJson(`/api/ingest/${source}/stop`, { method: "POST" });
}

export function fetchLedger(source, limit = 100) {
  return fetch(`/api/ledger/${source}?limit=${limit}`).then((r) => r.json());
}

export function removeLedgerEntries(source, ids) {
  return fetchJson(`/api/ledger/${source}/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ids }),
  });
}

export function fetchTelegramStatus() {
  return fetch("/api/telegram/status").then((r) => r.json());
}

export function postTelegram(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  }).then((r) => r.json());
}

export function fetchTelegramChats() {
  return fetch("/api/telegram/chats").then((r) => r.json());
}

export function fetchWhatsAppStatus() {
  return fetch("/api/whatsapp/status").then((r) => r.json());
}

export function repairWhatsApp() {
  return fetch("/api/whatsapp/repair", { method: "POST" });
}

export function fetchWhatsAppChats() {
  return fetch("/api/whatsapp/chats").then((r) => r.json());
}

export function fetchLogsList() {
  return fetch("/api/logs").then((r) => r.json());
}

export function fetchLogFile(name, lines) {
  return fetch(`/api/logs/${name}?lines=${lines}`).then((r) => r.json());
}

export function runEmailSimulator(body, signal) {
  return fetch("/api/simulator/email", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}
