import { fetchLogFile, fetchLogsList } from "../api.js";

let currentLogFile = null;
let logRefreshInterval = null;

async function fetchLog() {
  if (!currentLogFile) return;
  try {
    const lines = document.getElementById("logs-lines").value;
    const data = await fetchLogFile(currentLogFile, lines);
    document.getElementById("logs-current").textContent = data.name;
    document.getElementById("logs-meta").textContent = `Showing ${data.shown_lines} of ${data.total_lines} lines`;
    const content = document.getElementById("logs-content");
    const isAtBottom = content.scrollHeight - content.scrollTop <= content.clientHeight + 10;
    content.textContent = data.content;
    if (isAtBottom || document.getElementById("logs-follow").checked) {
      content.scrollTop = content.scrollHeight;
    }
  } catch (e) {
    console.error(e);
  }
}

export async function loadLogsList() {
  try {
    const data = await fetchLogsList();
    const list = document.getElementById("logs-list");
    list.innerHTML = "";
    data.files.forEach((f) => {
      const el = document.createElement("div");
      el.className = "settings-item";
      el.textContent = f.name;
      el.onclick = () => {
        currentLogFile = f.name;
        [...list.children].forEach((c) => c.classList.remove("active"));
        el.classList.add("active");
        fetchLog();
      };
      list.appendChild(el);
    });
    if (data.files.length > 0 && !currentLogFile) {
      currentLogFile = data.files[0].name;
      list.firstChild.classList.add("active");
      fetchLog();
    } else if (currentLogFile) {
      const activeEl = [...list.children].find((c) => c.textContent === currentLogFile);
      if (activeEl) activeEl.classList.add("active");
    }
  } catch (e) {
    console.error(e);
  }
}

function startPolling() {
  clearInterval(logRefreshInterval);
  if (document.getElementById("logs-follow").checked) {
    fetchLog();
    logRefreshInterval = setInterval(fetchLog, 2000);
  }
}

export function onActivate() {
  loadLogsList();
  startPolling();
}

export function onDeactivate() {
  clearInterval(logRefreshInterval);
  logRefreshInterval = null;
}

export function initLogsView() {
  document.getElementById("logs-refresh").onclick = fetchLog;
  document.getElementById("logs-lines").onchange = fetchLog;
  document.getElementById("logs-follow").onchange = (e) => {
    if (e.target.checked) startPolling();
    else onDeactivate();
  };
}
