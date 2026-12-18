"use strict";

// Tool calls as quiet rows, one icon and colour for each kind of tool. A run of FOLD_AT or
// more calls folds into one line that counts the calls by tool and shows the latest one.

const ICONS = {
  plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
  shell: '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
  file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
  edit: '<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/>',
  search: '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  agent: '<rect x="3" y="11" width="18" height="10" rx="2"/><circle cx="12" cy="5" r="2"/><path d="M12 7v4"/><line x1="8" y1="16" x2="8.01" y2="16"/><line x1="16" y1="16" x2="16.01" y2="16"/>',
  mcp: '<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/>',
  web: '<circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
  tool: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  chev: '<polyline points="9 18 15 12 9 6"/>',
  copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  check: '<polyline points="20 6 9 17 4 12"/>',
  reply: '<polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/>',
  archive: '<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>',
  unarchive: '<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="m9 15 3-3 3 3"/><path d="M12 12v6"/>',
  trash: '<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>',
};

// The SVG markup comes only from the constants above.
function icon(name, cls = "ic") {
  const span = h("span", { class: cls });
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return span;
}

// Returns [colour kind, icon name].
function toolKind(name) {
  if (name === "Bash" || name === "BashOutput" || name === "KillShell") return ["shell", "shell"];
  if (["Edit", "Write", "MultiEdit", "NotebookEdit"].includes(name)) return ["file", "edit"];
  if (name === "Read") return ["file", "file"];
  if (["Grep", "Glob", "ToolSearch"].includes(name)) return ["search", "search"];
  if (["Agent", "Task", "SendMessage"].includes(name)) return ["agent", "agent"];
  if (name.startsWith("mcp__")) return ["mcp", "mcp"];
  if (name === "WebFetch" || name === "WebSearch") return ["web", "web"];
  return ["tool", "tool"];
}

// "mcp__docs-mcp__ReadPage" shows as "docs-mcp · ReadPage".
function toolLabel(name) {
  return name.startsWith("mcp__") ? name.split("__").slice(1).join(" · ") : name;
}

function splitTool(line) {
  const space = line.indexOf(" ");
  return space < 0 ? [line, ""] : [line.slice(0, space), line.slice(space + 1)];
}

function stepEl(m) {
  const [name, detail] = splitTool(m.text);
  const [kind, ic] = toolKind(name);
  return h("div", { class: `step k-${kind}`, title: m.at },
    icon(ic), h("span", { class: "n" }, toolLabel(name)), h("span", { class: "d" }, detail));
}

const FOLD_AT = 3;

function runEl(run) {
  const rows = h("div", { class: "steps" }, run.map(stepEl));
  if (run.length < FOLD_AT) return rows;
  const counts = new Map();
  for (const m of run) {
    const name = splitTool(m.text)[0];
    counts.set(name, (counts.get(name) || 0) + 1);
  }
  const kinds = [...new Map([...counts.keys()].map((n) => [toolKind(n)[0], toolKind(n)])).values()].slice(0, 3);
  const tally = [...counts].map(([n, c]) => `${n.startsWith("mcp__") ? n.split("__")[2] || n : n} ${c}`).join(" · ");
  const [lastName, lastDetail] = splitTool(run[run.length - 1].text);
  const fold = h("details", { class: "run", "data-key": `run:${run[0].id}` },
    h("summary", {},
      h("span", { class: "icons" }, kinds.map(([k, ic]) => icon(ic, `ic k-${k}`))),
      h("span", { class: "cnt" }, `${run.length} steps`),
      h("span", { class: "tally" }, tally),
      h("span", { class: "last" }, h("b", {}, toolLabel(lastName)), lastDetail ? ` ${lastDetail}` : ""),
      icon("chev", "chev")),
    rows);
  return fold;
}

// The tool messages at the end of the list, which a later tool message joins.
function trailingTools(messages) {
  let i = messages.length;
  while (i > 0 && messages[i - 1].role === "tool") i--;
  return messages.slice(i);
}

// Replaces each run of tool messages with one element.
function withRuns(messages, render) {
  const out = [];
  let run = [];
  const flush = () => {
    if (run.length) out.push(runEl(run));
    run = [];
  };
  for (const m of messages) {
    if (m.role === "tool") {
      run.push(m);
      continue;
    }
    flush();
    out.push(...render(m));
  }
  flush();
  return out;
}
