import { ICONS } from "../icons.js";
import { LS_KEYS } from "../state.js";

const DARK_THEME_COLOR = "#141416";
const LIGHT_THEME_COLOR = "#faf9f6";

export function syncThemeUI() {
  const isLight = document.documentElement.dataset.theme === "light";
  const icon = document.getElementById("theme-icon");
  if (icon) icon.innerHTML = isLight ? ICONS.moon : ICONS.sun;
  const meta = document.getElementById("theme-color-meta");
  if (meta) meta.content = isLight ? LIGHT_THEME_COLOR : DARK_THEME_COLOR;
}

export function toggleTheme() {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  localStorage.setItem(LS_KEYS.theme, next);
  syncThemeUI();
}

export function initTheme() {
  syncThemeUI();
  const btn = document.getElementById("theme-toggle");
  if (btn) btn.addEventListener("click", toggleTheme);
}
