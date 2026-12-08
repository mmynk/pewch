"use strict";

let current = (location.hash.match(/^#(.+)$/) || [])[1] || null;
let shownCount = -1;

function showError(text) {
  const banner = document.getElementById("banner");
  banner.hidden = !text;
  banner.textContent = text || "";
}

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function loadList() {
  const body = await api("/api/chats");
  document.getElementById("cwd").textContent = `Claude reads in ${body.cwd}`;
  document.getElementById("chats").replaceChildren(...body.chats.map((c) =>
    h("li", { class: c.id === current ? "on" : "", onclick: () => open(c.id) },
      h("div", { class: "title" }, c.title),
      h("div", { class: "when" }, c.running ? h("span", { class: "busy" }, "working · ") : null, ago(c.updated_at)))));
}

async function loadChat() {
  const log = document.getElementById("log");
  document.getElementById("empty").hidden = Boolean(current);
  log.hidden = !current;
  if (!current) return;
  const body = await api(`/api/chats/${current}`);
  const running = body.chat.running;
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const items = body.messages.map((m) => h("div", { class: `msg ${m.role}`, title: m.at }, m.text));
  if (running) items.push(h("div", { class: "working" }, "Claude is working..."));
  log.replaceChildren(...items);
  if (atBottom || body.messages.length !== shownCount) log.scrollTop = log.scrollHeight;
  shownCount = body.messages.length;
  document.getElementById("stop").hidden = !running;
  document.getElementById("send").disabled = running;
  document.getElementById("state").textContent = body.chat.session_started ? "" : "New session";
}

async function open(id) {
  current = id;
  shownCount = -1;
  history.replaceState(null, "", `#${id}`);
  await Promise.all([loadList(), loadChat()]);
  document.getElementById("text").focus();
}

async function refresh() {
  try {
    await Promise.all([loadList(), loadChat()]);
  } catch (err) {
    showError(String(err));
  }
}

document.getElementById("new").addEventListener("click", async () => {
  const { id } = await api("/api/chats", {});
  await open(id);
});

document.getElementById("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const box = document.getElementById("text");
  const text = box.value.trim();
  if (!text) return;
  try {
    if (!current) current = (await api("/api/chats", {})).id;
    await api(`/api/chats/${current}/messages`, { text });
    box.value = "";
    showError("");
    await open(current);
  } catch (err) {
    showError(err.message);
  }
});

document.getElementById("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    document.getElementById("composer").requestSubmit();
  }
});

document.getElementById("stop").addEventListener("click", () => current && api(`/api/chats/${current}/stop`, {}));

const events = new EventSource("/api/events");
reloadOnRestart(events);
events.addEventListener("version", refresh);
refresh();
