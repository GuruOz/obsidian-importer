// Dependency-free, DOM-free markdown renderer + lightweight syntax highlighter.
// Safe to import directly in Node for unit testing.
export const CODE_STORE = [];

export function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function normalizeForMatch(s) {
  return String(s ?? "")
    .replace(/[\u201C\u201D]/g, '"')
    .replace(/[\u2018\u2019]/g, "'")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\u00A0/g, " ")
    .replace(/\u2026/g, "...")
    .toLowerCase()
    .replace(/[*_`#>\[\]"']/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function extractFrontmatter(src) {
  const text = String(src ?? "");
  if (!text.startsWith("---")) return { meta: null, body: text };
  const m = text.match(/^---\s*\r?\n([\s\S]*?)\r?\n---\s*(?:\r?\n|$)/);
  if (!m) return { meta: null, body: text };
  const meta = [];
  let currentKey = null;
  let currentList = null;
  for (const rawLine of m[1].split(/\r?\n/)) {
    const listItem = rawLine.match(/^\s+-\s+(.*)$/);
    if (listItem && currentKey) {
      if (!currentList) currentList = [];
      currentList.push(listItem[1].trim());
      continue;
    }
    if (currentKey && currentList) {
      meta.push({ key: currentKey, value: currentList.join(", ") });
      currentKey = null;
      currentList = null;
    }
    const kv = rawLine.match(/^([A-Za-z0-9_-]+):\s*(.*)$/);
    if (!kv) continue;
    const key = kv[1].trim();
    const val = kv[2].trim();
    if (!val) {
      currentKey = key;
      currentList = [];
    } else {
      meta.push({ key, value: val.replace(/^\[|\]$/g, "").trim() });
    }
  }
  if (currentKey && currentList && currentList.length) {
    meta.push({ key: currentKey, value: currentList.join(", ") });
  }
  return { meta: meta.length ? meta : null, body: text.slice(m[0].length) };
}

const HL_RE = new RegExp(
  "(\\/\\*[\\s\\S]*?\\*\\/|\\/\\/[^\\n]*|#[^\\n]*)" +
  "|(\"(?:[^\"\\\\\\n]|\\\\.)*\"|'(?:[^'\\\\\\n]|\\\\.)*'|`(?:[^`\\\\]|\\\\.)*`)" +
  "|\\b(def|return|if|elif|else|for|while|class|import|from|const|let|var|function|" +
  "async|await|try|except|catch|finally|with|in|not|and|or|None|True|False|null|" +
  "true|false|new|this|self|lambda|pass|raise|yield|switch|case|break|continue|" +
  "type|interface|public|private|static|void|print)\\b" +
  "|\\b(\\d+(?:\\.\\d+)?)\\b",
  "g",
);

export function highlight(code) {
  let out = "";
  let last = 0;
  let m;
  HL_RE.lastIndex = 0;
  while ((m = HL_RE.exec(code))) {
    out += escapeHtml(code.slice(last, m.index));
    const cls = m[1] ? "tok-com" : m[2] ? "tok-str" : m[3] ? "tok-kw" : "tok-num";
    out += '<span class="' + cls + '">' + escapeHtml(m[0]) + "</span>";
    last = m.index + m[0].length;
  }
  return out + escapeHtml(code.slice(last));
}

function inline(s, opts = {}) {
  const tokens = [];
  const stash = (html) => {
    tokens.push(html);
    return "\x01" + (tokens.length - 1) + "\x01";
  };

  s = s.replace(/`([^`]+)`/g, (m, c) => stash("<code>" + c + "</code>"));

  s = s.replace(
    /\[([^\]]+)\]\((https?:\/\/[^)\s]+|obsidian:\/\/[^)\s]+)\)/g,
    (m, label, url) => stash('<a href="' + url + '" target="_blank" rel="noopener">' + label + "</a>"),
  );

  if (opts.obsidian) {
    s = s.replace(/\[\[([^\]|#]+)(?:#([^\]|]+))?(?:\|([^\]]+))?\]\]/g, (m, target, section, alias) => {
      const cleanTarget = target.trim();
      const label = (alias || cleanTarget).trim();
      const secAttr = section ? ' data-section="' + section.trim() + '"' : "";
      return stash(
        '<button type="button" class="wikilink" data-note="' + cleanTarget + '"' + secAttr + ">" +
        label + "</button>",
      );
    });
  }

  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  return s.replace(/\x01(\d+)\x01/g, (m, i) => tokens[+i]);
}

export function renderMarkdown(src, opts = {}) {
  const blocks = [];
  const source = String(src ?? "");
  const fenced = source.replace(/```([\w+-]*)[ \t]*\n?([\s\S]*?)```/g, (m, lang, code) => {
    blocks.push({ lang, code: code.replace(/\n$/, "") });
    return "\x00" + (blocks.length - 1) + "\x00";
  });

  const lines = escapeHtml(fenced).split("\n");
  const out = [];
  let para = [];

  function flushPara() {
    if (para.length) {
      out.push("<p>" + para.map((l) => inline(l, opts)).join("<br>") + "</p>");
      para = [];
    }
  }

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (/^\x00\d+\x00\s*$/.test(line)) {
      flushPara();
      out.push(line.trim());
      continue;
    }
    if (/^\s*$/.test(line)) {
      flushPara();
      continue;
    }

    const h = line.match(/^(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (h) {
      flushPara();
      const level = h[1].length;
      const rawText = h[2].replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">")
        .replace(/&quot;/g, '"').replace(/&#39;/g, "'");
      const normAttr = escapeHtml(normalizeForMatch(rawText));
      out.push(`<h${level} data-heading-norm="${normAttr}">${inline(h[2], opts)}</h${level}>`);
      continue;
    }

    if (/^(-{3,}|\*{3,})\s*$/.test(line)) {
      flushPara();
      out.push("<hr>");
      continue;
    }

    if (/^&gt;\s?/.test(line)) {
      flushPara();
      const quote = [];
      while (i < lines.length && /^&gt;\s?/.test(lines[i])) {
        quote.push(lines[i].replace(/^&gt;\s?/, ""));
        i++;
      }
      i--;
      if (opts.obsidian && quote.length) {
        const cm = quote[0].match(/^\[!([A-Za-z]+)\]\s*(.*)$/);
        if (cm) {
          const kind = cm[1].toLowerCase();
          const title = cm[2].trim() || kind;
          const bodyLines = quote.slice(1).map((l) => inline(l, opts)).join("<br>");
          out.push(
            `<div class="obs-callout ${escapeHtml(kind)}">` +
            `<div class="obs-callout-title">${inline(title, opts)}</div>` +
            (bodyLines ? `<div>${bodyLines}</div>` : "") +
            "</div>",
          );
          continue;
        }
      }
      out.push("<blockquote>" + quote.map((l) => inline(l, opts)).join("<br>") + "</blockquote>");
      continue;
    }

    // GFM checklist or unordered/ordered list
    if (/^[-*]\s+\[[ xX]\]\s+/.test(line)) {
      flushPara();
      const items = [];
      while (i < lines.length && /^[-*]\s+\[[ xX]\]\s+/.test(lines[i])) {
        const cm = lines[i].match(/^[-*]\s+\[([ xX])\]\s+(.*)$/);
        const checked = cm[1].toLowerCase() === "x";
        items.push(
          `<li class="md-check${checked ? " checked" : ""}">` +
          `<input type="checkbox" disabled${checked ? " checked" : ""}>` +
          `<span>${inline(cm[2], opts)}</span></li>`,
        );
        i++;
      }
      i--;
      out.push('<ul class="md-checklist">' + items.join("") + "</ul>");
      continue;
    }

    if (/^[-*]\s+/.test(line) || /^\d+\.\s+/.test(line)) {
      flushPara();
      const ordered = /^\d+\.\s+/.test(line);
      const items = [];
      const re = ordered ? /^\d+\.\s+/ : /^[-*]\s+/;
      while (i < lines.length && re.test(lines[i])) {
        const itemText = lines[i].replace(re, "");
        if (!ordered && /^\[[ xX]\]\s+/.test(itemText)) {
          const cm = itemText.match(/^\[([ xX])\]\s+(.*)$/);
          const checked = cm[1].toLowerCase() === "x";
          items.push(
            `<li class="md-check${checked ? " checked" : ""}">` +
            `<input type="checkbox" disabled${checked ? " checked" : ""}>` +
            `<span>${inline(cm[2], opts)}</span></li>`,
          );
        } else {
          items.push("<li>" + inline(itemText, opts) + "</li>");
        }
        i++;
      }
      i--;
      const tag = ordered ? "ol" : "ul";
      out.push("<" + tag + ">" + items.join("") + "</" + tag + ">");
      continue;
    }

    if (
      /^\|.*\|\s*$/.test(line) &&
      i + 1 < lines.length &&
      /^\|[\s:|-]+\|\s*$/.test(lines[i + 1])
    ) {
      flushPara();
      const cells = (l) =>
        l.replace(/^\||\|\s*$/g, "").split("|").map((c) => inline(c.trim(), opts));
      const head = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\|.*\|\s*$/.test(lines[i])) {
        rows.push(cells(lines[i]));
        i++;
      }
      i--;
      let t = "<table><thead><tr>" + head.map((c) => "<th>" + c + "</th>").join("") + "</tr></thead><tbody>";
      for (const r of rows) {
        t += "<tr>" + r.map((c) => "<td>" + c + "</td>").join("") + "</tr>";
      }
      out.push(t + "</tbody></table>");
      continue;
    }

    para.push(line);
  }
  flushPara();

  return out.join("\n").replace(/\x00(\d+)\x00/g, (m, i) => {
    const b = blocks[+i];
    const ci = CODE_STORE.length;
    CODE_STORE.push(b.code);
    return (
      '<div class="codewrap"><div class="code-bar">' +
      '<span class="code-lang">' + escapeHtml(b.lang || "code") + "</span>" +
      '<button type="button" class="code-copy" data-ci="' + ci + '">Copy</button>' +
      "</div><pre><code>" + highlight(b.code) + "</code></pre></div>"
    );
  });
}
