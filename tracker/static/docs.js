"use strict";

const RECENT = 12;
let all = { projects: {}, docs: [] };
let project = "";
let pending = 0;

function when(mtime) {
  return ago(new Date(mtime * 1000).toISOString());
}

// Wraps each search term in <mark> without parsing the text as markup.
function marked(text, terms) {
  if (!terms.length) return [text];
  const pattern = new RegExp(`(${terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "ig");
  return text.split(pattern).map((part, i) => (i % 2 ? h("mark", {}, part) : part));
}

function entry(doc, terms = [], snippet = "") {
  const label = Object.keys(all.projects).length > 1 ? h("span", { class: "proj" }, all.projects[doc.project]) : null;
  return h("li", {},
    h("a", { href: doc.url, target: "_blank", rel: "noopener" }, marked(doc.title, terms)),
    " ", label,
    h("div", { class: "path" }, marked(doc.path, terms), " · ", when(doc.mtime)),
    snippet ? h("div", { class: "snippet" }, marked(snippet, terms)) : null);
}

function treeOf(docs) {
  const root = { dirs: new Map(), files: [] };
  for (const doc of docs) {
    const parts = doc.path.split("/");
    let node = root;
    for (const dir of parts.slice(0, -1)) {
      if (!node.dirs.has(dir)) node.dirs.set(dir, { dirs: new Map(), files: [] });
      node = node.dirs.get(dir);
    }
    node.files.push(doc);
  }
  return root;
}

function countFiles(node) {
  let n = node.files.length;
  for (const child of node.dirs.values()) n += countFiles(child);
  return n;
}

function renderNode(node) {
  const dirs = [...node.dirs.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([name, child]) =>
    h("details", {},
      h("summary", {}, name, h("span", { class: "n" }, countFiles(child))),
      renderNode(child)));
  const files = node.files.sort((a, b) => a.title.localeCompare(b.title)).map((doc) =>
    h("div", { class: "file" }, h("a", { href: doc.url, target: "_blank", rel: "noopener", title: doc.path }, doc.title)));
  return h("div", { class: "node" }, dirs, files);
}

function shown() {
  return all.docs.filter((d) => !project || d.project === project);
}

function renderBrowse() {
  const docs = shown();
  document.getElementById("count").textContent = `${docs.length} docs`;
  const recent = [...docs].sort((a, b) => b.mtime - a.mtime).slice(0, RECENT);
  document.getElementById("recent").replaceChildren(...recent.map((d) => entry(d)));
  const byProject = Object.keys(all.projects).filter((p) => !project || p === project);
  document.getElementById("tree").replaceChildren(...byProject.map((p) => {
    const node = renderNode(treeOf(docs.filter((d) => d.project === p)));
    return byProject.length > 1 ? h("details", { open: "" }, h("summary", {}, all.projects[p]), node) : node;
  }));
}

function renderProjects() {
  const names = Object.keys(all.projects);
  const box = document.getElementById("projects");
  if (names.length < 2) return box.replaceChildren();
  const chip = (name, label) => h("span", {
    class: `chip ${project === name ? "on" : ""}`,
    onclick: () => { project = name; renderProjects(); renderBrowse(); search(); },
  }, label);
  box.replaceChildren(chip("", "All"), ...names.map((n) => chip(n, all.projects[n])));
}

async function search() {
  const q = document.getElementById("q").value.trim();
  history.replaceState(null, "", q ? `#q=${encodeURIComponent(q)}` : location.pathname);
  const section = document.getElementById("results");
  document.getElementById("browse").hidden = Boolean(q);
  section.hidden = !q;
  if (!q) return;
  const ticket = ++pending;
  const params = new URLSearchParams({ q });
  if (project) params.set("project", project);
  const res = await fetch(`/api/docs/search?${params}`);
  if (ticket !== pending) return;
  const body = await res.json();
  const terms = q.toLowerCase().split(/\s+/).filter(Boolean);
  document.getElementById("results-title").textContent =
    `${body.results.length}${body.results.length === 50 ? "+" : ""} result${body.results.length === 1 ? "" : "s"}`;
  document.getElementById("result-list").replaceChildren(
    ...body.results.map((r) => entry(r, terms, r.snippet)));
}

let timer = 0;
const input = document.getElementById("q");
input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 150); });
input.value = decodeURIComponent((location.hash.match(/^#q=(.*)$/) || [])[1] || "");

fetch("/api/docs").then((r) => r.json()).then((body) => {
  all = body;
  renderProjects();
  renderBrowse();
  search();
}).catch((err) => {
  const banner = document.getElementById("banner");
  banner.hidden = false;
  banner.textContent = String(err);
});

reloadOnRestart(new EventSource("/api/events"));
