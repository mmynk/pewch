"use strict";

// The search box in the sidebar. Each host searches its own chats and draws its own section,
// so a slow host holds up no other. The results stay while the reader opens them one by one.
const SEARCH_DELAY_MS = 150;
let searchTimer = 0;
let searchRun = 0; // an answer to an older search is dropped

function hitEl(hit) {
  return h("div", { class: "hit" }, hit.parts.map((part, i) => (i % 2 ? h("mark", {}, part) : part)));
}

function foundItem(chat, host) {
  const key = host ? `${host}/${chat.id}` : chat.id;
  const item = h("li", {
    class: key === current ? "on" : "",
    onclick: () => {
      for (const other of document.querySelectorAll("#found li.on")) other.classList.remove("on");
      item.classList.add("on");
      open(key).catch((err) => showError(err.message));
    },
  },
  h("div", { class: "title" }, chat.title),
  h("div", { class: "when" }, agents.length > 1 ? `${chat.agent} · ` : null, ago(chat.updated_at)),
  chat.hits.map(hitEl));
  return item;
}

async function searchHost(host, query, run) {
  const section = h("section", {});
  const base = host ? `/h/${host}` : "";
  const draw = (...content) => {
    if (run !== searchRun) return;
    section.replaceChildren(
      ...(farHosts.length ? [h("h2", {}, `Chats on ${host || hostName || "this host"}`)] : []), ...content);
  };
  draw();
  document.getElementById("found").append(section);
  try {
    const { results } = await api(`${base}/api/search?${new URLSearchParams({ q: query })}`, undefined, FAR_WAIT_MS);
    draw(results.length
      ? h("ol", { class: "chats" }, results.map((chat) => foundItem(chat, host)))
      : h("p", { class: "mute small" }, "No chat matches."));
  } catch (err) {
    draw(h("p", { class: "mute small" }, `Cannot search ${host || "this host"}: ${err.message.split("\n")[0]}`));
  }
}

function runSearch() {
  const query = document.getElementById("search").value.trim();
  const run = ++searchRun;
  const found = document.getElementById("found");
  document.getElementById("lists").hidden = Boolean(query);
  found.hidden = !query;
  found.replaceChildren();
  if (query) for (const host of ["", ...farHosts]) searchHost(host, query, run);
}

document.getElementById("search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, e.target.value.trim() ? SEARCH_DELAY_MS : 0);
});
document.getElementById("search").addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  e.preventDefault();
  e.target.value = "";
  clearTimeout(searchTimer);
  runSearch();
});
