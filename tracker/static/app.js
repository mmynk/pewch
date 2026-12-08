"use strict";

const STATUS_LABEL = {
  todo: "To do", in_progress: "In progress", in_review: "In review",
  blocked: "Blocked", deploying: "Deploying", done: "Done",
};
const PRIORITY_RANK = { high: 0, normal: 1, low: 2 };
const REVIEW_ID = /^PR-\d+$/;
const SAVED = "tracker.filters";

let data = null;
const filters = Object.assign(
  { view: "all", hidden: [], showDone: false, q: "", collapsed: [] },
  JSON.parse(localStorage.getItem(SAVED) || "{}"),
);

function save() {
  localStorage.setItem(SAVED, JSON.stringify(filters));
}

// Text goes in through textContent only, so row data never becomes markup.
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "onclick") el.addEventListener("click", v);
    else if (k === "href") { if (safeHref(v)) el.href = v; }
    else el.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

function safeHref(v) {
  return typeof v === "string" && (v.startsWith("https://") || v.startsWith("/docs/"));
}

function link(href, text) {
  return h("a", { href, target: "_blank", rel: "noopener noreferrer" }, text);
}

function ago(iso) {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

function shortDate(iso) {
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function waitingOnYou(t) {
  return t.decision !== "";
}

function visible(t) {
  if (!filters.showDone && t.status === "done") return false;
  if (filters.hidden.includes(t.project)) return false;
  if (filters.view === "decide" && !waitingOnYou(t)) return false;
  if (filters.view === "blocked" && t.status !== "blocked") return false;
  const q = filters.q.trim().toLowerCase();
  if (q) {
    const hay = [t.name, t.description, t.owner, t.next_action, t.decision, t.id, ...t.reviews]
      .join(" ").toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function order(a, b) {
  return (waitingOnYou(b) - waitingOnYou(a))
    || (PRIORITY_RANK[a.priority] - PRIORITY_RANK[b.priority])
    || b.updated_at.localeCompare(a.updated_at);
}

function renderBar() {
  const tasks = data.tasks.filter((t) => filters.showDone || t.status !== "done");
  const bar = document.getElementById("bar");
  const chip = (label, n, on, onclick, cls = "") =>
    h("span", { class: `chip ${cls} ${on ? "on" : ""}`, onclick }, label, h("span", { class: "n" }, n));
  const setView = (v) => () => { filters.view = v; save(); render(); };
  const search = h("input", { type: "search", placeholder: "Search task, review, owner" });
  search.value = filters.q;
  search.addEventListener("input", () => { filters.q = search.value; save(); renderRows(); });
  const done = h("input", { type: "checkbox" });
  done.checked = filters.showDone;
  done.addEventListener("change", () => { filters.showDone = done.checked; save(); render(); });
  bar.replaceChildren(
    chip("All", tasks.length, filters.view === "all", setView("all")),
    chip("Waiting on you", tasks.filter(waitingOnYou).length, filters.view === "decide", setView("decide"), "you"),
    chip("Blocked", tasks.filter((t) => t.status === "blocked").length, filters.view === "blocked", setView("blocked")),
    h("span", { class: "sep" }, "|"),
    ...data.projects.map((p) => chip(
      p.label,
      tasks.filter((t) => t.project === p.name).length,
      !filters.hidden.includes(p.name),
      () => {
        filters.hidden = filters.hidden.includes(p.name)
          ? filters.hidden.filter((n) => n !== p.name) : [...filters.hidden, p.name];
        save(); render();
      },
    )),
    h("span", { class: "sep" }, "|"),
    h("label", {}, done, " Show done"),
    h("span", { class: "grow" }),
    search,
  );
}

function reviewCell(t) {
  if (!t.review_states.length) return h("td", { class: "review_id mute" }, "-");
  return h("td", { class: "review_id" }, t.review_states.map((c) => {
    const s = c.state;
    const label = s ? s.label : "not synced";
    const detail = s ? [`rev ${s.revision}`, `${s.approvers.length} approval${s.approvers.length === 1 ? "" : "s"}`] : [];
    if (s && s.failed_checks.length) detail.push(`failed: ${s.failed_checks.join(", ")}`);
    if (s && s.open_critical_comments) detail.push(`${s.open_critical_comments} open critical comments`);
    return h("div", { class: "reviewline" },
      link(c.url, c.review_id), " ",
      h("span", { class: `pill review-${s ? s.label : "unknown"}` }, label),
      detail.length ? h("span", { class: "stage", title: s && s.summary }, detail.join(" · ")) : null,
      c.error ? h("span", { class: "err", title: c.error }, `Sync failed ${ago(c.error_at)}: ${c.error.slice(0, 120)}`) : null,
    );
  }), t.drift ? h("span", { class: "drift" }, t.drift) : null);
}

function blockedCell(t, byKey) {
  if (!t.blocked_by.length) return h("td", { class: "mute" }, "-");
  return h("td", {}, t.blocked_by.map((b, i) => {
    const other = byKey.get(`${t.project}:${b}`);
    const item = REVIEW_ID.test(b) ? link(`https://reviews.example.dev/${b}`, b)
      : other ? h("span", { title: b }, other.name) : b;
    return [i ? ", " : "", item];
  }));
}

function row(t, byKey, kind, childCount) {
  const collapsed = filters.collapsed.includes(t.key);
  const toggle = kind === "parent" ? h("span", {
    class: "toggle",
    title: collapsed ? "Show sub-tasks" : "Hide sub-tasks",
    onclick: () => {
      filters.collapsed = collapsed ? filters.collapsed.filter((k) => k !== t.key) : [...filters.collapsed, t.key];
      save(); renderRows();
    },
  }, collapsed ? "▸" : "▾") : null;
  const project = data.projects.find((p) => p.name === t.project);
  const links = Object.entries(t.links).map(([kind_, href]) =>
    link(href, kind_[0].toUpperCase() + kind_.slice(1)));
  return h("tr", { class: [kind, waitingOnYou(t) ? "you" : ""].join(" ").trim() },
    h("td", {}, kind === "child" ? null : h("span", { class: "proj" }, project ? project.label : t.project)),
    h("td", { class: "task" },
      h("div", { class: "name" }, toggle, t.name,
        kind === "parent" ? h("span", { class: "subs" }, `${childCount} sub-task${childCount === 1 ? "" : "s"}`) : null),
      t.description ? h("div", { class: "desc" }, t.description) : null),
    h("td", {}, h("span", { class: `pill st-${t.status}` }, STATUS_LABEL[t.status] || t.status)),
    reviewCell(t),
    h("td", {}, t.next_action || h("span", { class: "mute" }, "-"),
      t.owner ? h("span", { class: "owner" }, `Owner: ${t.owner}`) : null),
    waitingOnYou(t) ? h("td", { class: "ask" }, h("b", {}, "Decide"), t.decision) : h("td", { class: "mute" }, "-"),
    h("td", { class: `prio-${t.priority}` }, t.priority[0].toUpperCase() + t.priority.slice(1)),
    blockedCell(t, byKey),
    h("td", { class: "links" }, links.length ? links : h("span", { class: "mute" }, "-")),
    h("td", { class: "mute", title: t.updated_at }, shortDate(t.updated_at)),
  );
}

function renderRows() {
  const byKey = new Map(data.tasks.map((t) => [t.key, t]));
  const shown = data.tasks.filter(visible);
  const shownKeys = new Set(shown.map((t) => t.key));
  const children = new Map();
  const top = [];
  for (const t of shown) {
    const parentKey = t.parent ? `${t.project}:${t.parent}` : null;
    if (parentKey && shownKeys.has(parentKey)) {
      if (!children.has(parentKey)) children.set(parentKey, []);
      children.get(parentKey).push(t);
    } else {
      top.push(t);
    }
  }
  const out = [];
  for (const t of top.sort(order)) {
    const kids = (children.get(t.key) || []).sort(order);
    out.push(row(t, byKey, kids.length ? "parent" : "", kids.length));
    if (!filters.collapsed.includes(t.key)) for (const k of kids) out.push(row(k, byKey, "child"));
  }
  document.getElementById("rows").replaceChildren(...out);
  document.getElementById("empty").hidden = out.length > 0;
}

function renderSync() {
  const s = data.sync;
  document.getElementById("sync").textContent = s.running
    ? "Syncing reviews..." : `Reviews synced ${ago(s.last_sync)}`;
  const banner = document.getElementById("banner");
  banner.hidden = !s.error;
  banner.textContent = s.error || "";
}

function render() {
  renderBar();
  renderRows();
  renderSync();
}

async function load() {
  const res = await fetch("/api/tasks", { cache: "no-store" });
  if (!res.ok) throw new Error(`GET /api/tasks: ${res.status}`);
  data = await res.json();
  render();
}

async function refresh() {
  const button = document.getElementById("refresh");
  button.disabled = true;
  const before = data && data.sync.last_sync;
  try {
    await fetch("/api/refresh", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 2000));
      await load();
      if (!data.sync.running && data.sync.last_sync !== before) break;
    }
  } finally {
    button.disabled = false;
  }
}

function listen() {
  const live = document.getElementById("live");
  const events = new EventSource("/api/events");
  events.addEventListener("open", () => live.classList.add("on"));
  events.addEventListener("error", () => live.classList.remove("on"));
  events.addEventListener("version", (e) => {
    if (!data || Number(e.data) !== data.version) load();
  });
}

document.getElementById("refresh").addEventListener("click", refresh);
setInterval(() => data && renderSync(), 30000);
load().then(listen).catch((err) => {
  const banner = document.getElementById("banner");
  banner.hidden = false;
  banner.textContent = String(err);
});
