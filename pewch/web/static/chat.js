"use strict";

let current = (location.hash.match(/^#(.+)$/) || [])[1] || null;
let sent = [];
let recall = { index: -1, draft: "" };
let held = [];
let returned = null; // the failed message that went back to the box; the same text keeps its id
let reloadDue = false;
const SEND_WAIT_MS = 10_000;
const SEND_FOR_MS = 120_000;
let background = []; // the current chat's background tasks and agents
let folder = { cwd: "", fixed: false }; // the folder the header shows, and whether it can change
let recentFolders = { latest: "", fallback: "" };
const LAST_FOLDER = "chat.folder";
const LAST_AGENT = "chat.agent";
const LAST_HOST = "chat.host";
let agents = [];
let hostName = "";
let farHosts = [];
let farInfo = new Map(); // each answering host's agents, recent folders and default folder
let draftHost = localStorage.getItem(LAST_HOST) || "";
let draftPick = null; // the setup card picked for the next chat: { host, cwd, harness }
let hereChats = [];
let draftScope = null; // the host whose plus started this draft; its cards show alone
const MAX_SETUPS = 4;
let recentWorkspaces = [];
let suggested = [];
let suggestTimer = 0;

function showError(text) {
  if (signIn.needed) return;
  const banner = document.getElementById("banner");
  banner.hidden = !text;
  banner.textContent = text || "";
}

const GATEWAY_ERRORS = [502, 503, 504];

// An error with noAnswer set leaves open whether the server did the work.
async function api(path, body, waitMs) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  if (waitMs) options.signal = AbortSignal.timeout(waitMs);
  let res;
  let answer;
  try {
    res = await request(path, options);
    answer = await (res.ok ? res.json() : res.text());
  } catch (err) {
    if (err.signedOut) throw err;
    const lost = err.name === "TimeoutError" ? new Error(`no answer in ${waitMs / 1000} s`) : err;
    lost.noAnswer = true;
    throw lost;
  }
  if (res.ok) return answer;
  const refused = new Error(isHtml(res) ? `The server answered ${res.status}` : answer);
  refused.noAnswer = GATEWAY_ERRORS.includes(res.status);
  throw refused;
}

function folderName(path) {
  return path.split("/").filter(Boolean).pop() || path;
}

async function openSession(id, action) {
  try {
    const { id: chatId } = await api(`/api/sessions/${id}/${action}`, {});
    showError("");
    await open(chatId);
    loadSessions();
  } catch (err) {
    showError(err.message);
  }
}

function sessionEl(s) {
  const where = s.hosted ? `in Chats here · ${ago(s.updated_at)}`
    : s.live ? `open in another process · ${s.status}` : `ended ${ago(s.updated_at)}`;
  const go = s.hosted
    ? h("button", { type: "button", onclick: () => open(s.id) }, "Open")
    : h("button", {
        type: "button",
        disabled: s.live,
        title: s.live ? "End the session in its terminal first, or branch it." : "Move this session here.",
        onclick: () => openSession(s.id, "continue"),
      }, "Continue");
  return h("li", { class: s.id === current ? "on" : "" },
    h("div", { class: "title", title: s.title }, s.title),
    s.subtitle ? h("div", { class: "subtitle", title: s.subtitle }, s.subtitle) : null,
    h("div", { class: "when", title: s.cwd }, `${folderName(s.cwd)} · ${where}`),
    h("div", { class: "row" }, go,
      h("button", { type: "button", title: "Copy into a new chat.", onclick: () => openSession(s.id, "branch") }, "Branch")));
}

async function loadSessions() {
  try {
    const body = await api("/api/sessions");
    const note = document.getElementById("sessions-error");
    note.hidden = !body.error;
    note.textContent = body.error ? `Cannot tell which sessions are open: ${body.error}` : "";
    document.getElementById("sessions").replaceChildren(...body.sessions.map(sessionEl));
  } catch (err) {
    showError(err.message);
  }
}

// Chat id to "was running" at the last list load. Empty until the first load, so a page that
// opens does not announce turns that ended before it.
const wasRunning = new Map();

async function announce(chat) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  if (!document.hidden && chat.id === current) return;
  const { messages } = await api(`/api/chats/${chat.id}`);
  const last = [...messages].reverse().find((m) => m.role === "assistant" || m.role === "error");
  const problem = last && last.role === "error";
  const note = new Notification(`${chat.agent} ${problem ? "needs you" : "finished"} · ${chat.title}`, {
    body: last ? last.text.slice(0, 160) : "",
    tag: chat.id,
  });
  note.onclick = () => { window.focus(); open(chat.id); note.close(); };
}

function trackTurns(chats) {
  const first = wasRunning.size === 0;
  for (const c of chats) {
    if (!first && wasRunning.get(c.id) && !c.running) announce(c).catch(() => {});
    wasRunning.set(c.id, c.running);
  }
}

function showNotifyButton() {
  const button = document.getElementById("notify");
  const supported = "Notification" in window;
  button.hidden = !supported || Notification.permission === "granted";
  button.disabled = supported && Notification.permission === "denied";
  button.textContent = button.disabled ? "Notifications are blocked in the browser" : "Notify me when a chat finishes";
}

document.getElementById("notify").addEventListener("click", async () => {
  await Notification.requestPermission();
  showNotifyButton();
});
showNotifyButton();

// Runs one call at a time. A call that comes during a run makes one more run after it, so
// the last render always holds the newest state: an older answer cannot draw over a newer one.
function oneAtATime(fn) {
  let running = null;
  let again = false;
  return () => {
    if (running) {
      again = true;
      return running;
    }
    running = (async () => {
      try {
        do {
          again = false;
          await fn();
        } while (again);
      } finally {
        running = null;
      }
    })();
    return running;
  };
}

// The sidebar and the folder list, drawn again only when what they show changes.
let listKey = "";

// Other hosts reach this page through the hub, each under /h/NAME. A chat on another host goes
// by "NAME/ID" in `current` and in the address; a chat here goes by its id alone.
function where(key) {
  const slash = key.indexOf("/");
  return slash < 0 ? { host: "", id: key } : { host: key.slice(0, slash), id: key.slice(slash + 1) };
}

function hostBase(key) {
  const { host } = where(key || "");
  return host ? `/h/${host}` : "";
}

function chatUrl(key, rest = "") {
  return `${hostBase(key)}/api/chats/${where(key).id}${rest}`;
}

// A new chat starts on the host picked in the message box; "" is this host. A picked host
// that is gone falls back to this one.
function pickedHost() {
  return farHosts.includes(draftHost) ? draftHost : "";
}

// The host of the open chat, or of the new chat when none is open.
function activeHost() {
  return current ? where(current).host : pickedHost();
}

function draftAgents() {
  const host = pickedHost();
  return host ? farInfo.get(host)?.agents || [] : agents;
}

function recentFor(host) {
  return host ? farInfo.get(host)?.workspaces || [] : recentWorkspaces;
}

// Each other host has its own event stream, through the hub.
const farStreams = new Map();

function followHosts() {
  for (const [name, close] of farStreams) {
    if (!farHosts.includes(name)) {
      close();
      farStreams.delete(name);
    }
  }
  for (const name of farHosts.filter((n) => !farStreams.has(n))) {
    farStreams.set(name, liveEvents({
      version: refresh,
      open: refresh,
      live: (e) => {
        if (`${name}/${JSON.parse(e.data).chat}` === current) loadChat();
      },
      draft: (e) => {
        const { chat, text } = JSON.parse(e.data);
        if (`${name}/${chat}` === current) showDraft(text);
      },
    }, `/h/${name}/api/events`, null));
  }
}

// A host that does not answer shows why instead of its chats.
async function loadHosts() {
  const body = await api("/api/hosts");
  hostName = body.name;
  farHosts = body.hosts;
  followHosts();
}

// Each other host's list loads on its own, so a slow host holds up neither this host's list
// nor another host's.
const FAR_WAIT_MS = 5000;
const farLists = new Map(); // host -> { chats } or { error }; a host missing here has not answered
const farLoads = new Map();

function loadFar(name) {
  if (!farLoads.has(name)) {
    farLoads.set(name, oneAtATime(async () => {
      try {
        const b = await api(`/h/${name}/api/chats`, undefined, FAR_WAIT_MS);
        farInfo.set(name, { agents: b.agents, workspaces: b.workspaces, cwd: b.cwd, dropsRepeats: b.drops_repeats });
        farLists.set(name, { chats: b.chats });
      } catch (err) {
        farInfo.delete(name);
        farLists.set(name, { error: err.message.split("\n")[0] || "no answer" });
      }
      drawFar();
    }));
  }
  return farLoads.get(name)();
}

let farKey = "";

function drawFar() {
  drawHosts();
  drawAgents();
  if (!current) showFolder(nextFolder(), false);
  drawSetups();
  const shown = farHosts.map((name) => ({ name, ...farLists.get(name) }));
  const key = JSON.stringify([current, shown.map((f) => [f.name, f.error, f.chats && chatKey(f.chats)])]);
  if (key === farKey) return;
  farKey = key;
  drawFolderOptions();
  document.getElementById("far").replaceChildren(...shown.map((f) => h("section", { class: "host" },
    h("h2", {}, h("span", {}, `Chats on ${f.name}`), drawAddButton(h("button"), f.name, f.name)),
    f.error ? h("p", { class: "far-error mute small" }, `Cannot reach ${f.name}: ${f.error}`)
      : f.chats ? [...recentList(h("ol", { class: "chats" }), f.chats.filter(isRecent), f.name),
        ...archiveFold(f.chats.filter((c) => !isRecent(c)), f.name)] : null)));
}

// A dot for what came after the reader last saw the chat: red for an error or a blocked
// action, green for a reply. A working chat shows "working" instead.
function unreadDot(c, key) {
  if (!c.unread || c.running || key === current) return null;
  const problem = c.unread === "problem";
  return h("span", { class: `dot ${c.unread}`, title: problem ? "Needs you" : "New reply",
    "aria-label": problem ? "Needs you" : "New reply" });
}

function chatItem(c, host) {
  const key = host ? `${host}/${c.id}` : c.id;
  const archived = !isRecent(c);
  return h("li", { class: key === current ? "on" : "", onclick: () => open(key) },
    h("span", { class: "acts" },
      c.running || c.tasks.length ? null : h("button", {
        type: "button", class: "arch", title: archived ? "Take out of the archive" : "Archive",
        "aria-label": `${archived ? "Unarchive" : "Archive"} ${c.title}`,
        onclick: (e) => { e.stopPropagation(); setArchived(c, host, !archived); },
      }, icon(archived ? "unarchive" : "archive")),
      h("button", {
        type: "button", class: "del", title: "Delete chat", "aria-label": `Delete ${c.title}`,
        onclick: (e) => { e.stopPropagation(); deleteChat(c, key); },
      }, icon("trash"))),
    h("div", { class: "title" }, unreadDot(c, key), c.title),
    h("div", { class: "when" },
      agents.length > 1 ? `${c.agent} · ` : null,
      c.running ? h("span", { class: "busy" }, "working · ") : null,
      c.tasks.length ? h("span", { class: "busy" }, `${c.tasks.length} in background · `) : null,
      ago(c.updated_at)));
}

// The archive holds a chat that the reader archived, and a chat with no message for a week.
// A working chat stays out. A new message brings a chat back: the list orders chats by their
// last message, and the server ends an archive when a message comes after it.
const QUIET_MS = 7 * 24 * 3600 * 1000;
const openArchive = new Set(); // the hosts whose archive fold the reader opened

function isRecent(c) {
  if (c.running || c.tasks.length > 0) return true;
  return !c.archived && Date.now() - Date.parse(c.updated_at) < QUIET_MS;
}

// Each host shows its latest chats. A later one still shows when it is open, works or is unread.
const SHOWN_CHATS = 10;
const openLists = new Set(); // the hosts whose whole list the reader opened

function recentList(list, chats, host) {
  const items = chats.map((c) => chatItem(c, host));
  list.replaceChildren(...items);
  const extra = items.filter((_, i) => {
    const c = chats[i];
    const key = host ? `${host}/${c.id}` : c.id;
    return i >= SHOWN_CHATS && key !== current && !c.running && !c.tasks.length && !c.unread;
  });
  if (!extra.length) return [list];
  const button = h("button", { type: "button", class: "more" });
  const draw = () => {
    const all = openLists.has(host);
    for (const item of extra) item.hidden = !all;
    button.textContent = all ? "Show less" : `Show ${extra.length} more`;
  };
  button.addEventListener("click", () => {
    if (!openLists.delete(host)) openLists.add(host);
    draw();
  });
  draw();
  return [list, button];
}

function archiveFold(old, host) {
  if (!old.length) return [];
  const fold = h("details", { class: "archive" },
    h("summary", {}, `Archive (${old.length})`),
    h("ol", { class: "chats" }, ...old.map((c) => chatItem(c, host))));
  fold.open = openArchive.has(host);
  fold.addEventListener("toggle", () => {
    if (fold.open) openArchive.add(host);
    else openArchive.delete(host);
  });
  return [fold];
}

async function setArchived(c, host, archived) {
  try {
    await api(chatUrl(host ? `${host}/${c.id}` : c.id, "/archive"), { archived });
    await loadList();
  } catch (err) {
    showError(err.message);
  }
}

function chatKey(chats) {
  return chats.map((c) => [c.id, c.title, c.agent, c.running, c.tasks.length, c.unread, c.archived, ago(c.updated_at)]);
}

const loadList = oneAtATime(async () => {
  for (const name of farHosts) loadFar(name);
  const body = await api("/api/chats");
  trackTurns(body.chats);
  hereChats = body.chats;
  recentFolders = { latest: body.workspaces[0] || body.cwd, fallback: body.cwd };
  agents = body.agents;
  drawHosts();
  drawAgents();
  if (!current) showFolder(nextFolder(), false);
  drawSetups();
  drawFar();
  const key = JSON.stringify([current, body.workspaces, agents, hostName, farHosts, chatKey(body.chats)]);
  if (key === listKey) return;
  listKey = key;
  recentWorkspaces = body.workspaces;
  drawFolderOptions();
  setText(document.getElementById("here"), hostName ? `Chats on ${hostName}` : "Chats here");
  drawAddButton(document.getElementById("new-here"), "", hostName || "this host");
  document.getElementById("new-here").hidden = !farHosts.length;
  const [, ...more] = recentList(document.getElementById("chats"), body.chats.filter(isRecent), "");
  document.getElementById("more-here").replaceChildren(...more);
  document.getElementById("archive-here").replaceChildren(
    ...archiveFold(body.chats.filter((c) => !isRecent(c)), ""));
});

// Each "html" value comes from the server's Markdown renderer, which escapes raw HTML.
// The page CSP also blocks any script in it.
function htmlEl(tag, attrs, html) {
  const el = h(tag, attrs);
  el.innerHTML = html;
  return el;
}

function lineCount(text) {
  return text.split("\n").length;
}

function lines(text) {
  const n = lineCount(text);
  return n === 1 ? "1 line" : `${n} lines`;
}

function fold(cls, summary, body, open) {
  const el = h("details", { class: `fold ${cls}` }, h("summary", {}, summary), body);
  el.open = Boolean(open);
  return el;
}

const STATUS_CLASS = { completed: "ok", failed: "bad", killed: "bad", stopped: "bad" };

function partEls(m) {
  const out = [];
  let bubble = null;
  const own = (el) => {
    if (!bubble) {
      bubble = h("div", { class: "msg user", title: m.at });
      out.push(bubble);
    }
    bubble.append(el);
  };
  for (const p of m.parts) {
    if (p.kind === "text") own(htmlEl("div", { class: "md" }, p.html));
    else if (p.kind === "file") own(h("div", { class: "file", title: p.path }, icon("file"), h("span", { class: "name" }, p.name)));
    else if (p.kind === "pasted") {
      own(fold("pasted", `Pasted text · ${lines(p.text)}`, h("pre", {}, p.text)));
    } else {
      bubble = null;
      if (p.kind === "command" || p.kind === "bash") {
        const label = p.kind === "bash" ? `! ${p.text}` : [p.name, p.args].filter(Boolean).join(" ");
        out.push(h("div", { class: "event cmd", title: m.at }, h("code", {}, label)));
      } else if (p.kind === "output") {
        const short = lineCount(p.text) <= 3 && p.text.length <= 300;
        out.push(fold(`event output ${p.label === "Errors" ? "bad" : ""}`,
          `${p.label} · ${lines(p.text)}`, h("pre", {}, p.text), short));
      } else if (p.kind === "teammate") {
        out.push(fold("event peer",
          [h("span", { class: "who" }, p.from), " ", p.summary],
          htmlEl("div", { class: "md" }, p.html)));
      } else if (p.kind === "prompt") {
        out.push(fold("event peer",
          [h("span", { class: "who" }, p.source === "scheduled" ? "Scheduled" : "From the agent"), " ", p.summary],
          htmlEl("div", { class: "md" }, p.html)));
      } else if (p.kind === "task") {
        const head = [h("span", { class: `badge ${STATUS_CLASS[p.status] || ""}` }, p.status || "task"), " ", p.summary];
        out.push(p.html ? fold("event task", head, htmlEl("div", { class: "md" }, p.html))
          : h("div", { class: "event task flat" }, head));
      } else if (p.kind === "note") {
        out.push(h("div", { class: "event note" }, p.text));
      }
    }
  }
  return out;
}

// Each fold gets a key from its message id and its place in the message, so a re-render can
// keep the folds the reader opened or closed.
function keyFolds(m, els) {
  let n = 0;
  for (const el of els) {
    for (const d of el.matches("details") ? [el] : el.querySelectorAll("details")) d.dataset.key = `${m.id}:${n++}`;
  }
  return els;
}

function foldStates(log) {
  return new Map([...log.querySelectorAll("details[data-key]")].map((d) => [d.dataset.key, d.open]));
}

function messageEl(m) {
  if (m.parts) {
    const els = keyFolds(m, partEls(m));
    const text = m.parts.filter((p) => p.kind === "text").map((p) => p.text).join("\n\n");
    const bubble = els.find((el) => el.matches(".msg.user"));
    return bubble && text ? els.map((el) => (el === bubble ? withCopy(el, text) : el)) : els;
  }
  if (m.repeats > 1) {
    const last = new Date(m.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return [h("div", { class: `msg ${m.role}`, title: `${m.since} to ${m.at}` }, m.text,
      h("span", { class: "times" }, `${m.repeats} times · last ${last}`))];
  }
  if (m.html !== undefined) return [withCopy(htmlEl("div", { class: `msg ${m.role} md`, title: m.at }, m.html), m.text, m.html)];
  return [h("div", { class: `msg ${m.role}`, title: m.at }, m.text)];
}

function nearBottom(log) {
  return log.scrollHeight - log.scrollTop - log.clientHeight < 40;
}

function showDraft(text) {
  const log = document.getElementById("log");
  let el = document.getElementById("draft");
  if (!text) {
    if (el) el.remove();
    return;
  }
  const atBottom = nearBottom(log);
  if (!el) {
    el = h("div", { id: "draft", class: "msg assistant draft" });
    document.getElementById("status").prepend(el);
  }
  setText(el, text);
  if (atBottom) log.scrollTop = log.scrollHeight;
}

// Tool steps do not count as new messages.
function messageCount(messages) {
  return messages.filter((m) => m.role !== "tool").length;
}

// Shows the "New messages" button when messages arrive while the reader is scrolled up.
function newBelow(more) {
  const button = document.getElementById("new-below");
  if (more) button.hidden = false;
  if (nearBottom(document.getElementById("log"))) button.hidden = true;
}

document.getElementById("new-below").addEventListener("click", () => {
  const log = document.getElementById("log");
  log.scrollTop = log.scrollHeight;
});
document.getElementById("log").addEventListener("scroll", (e) => {
  newBelow(false);
  if (e.target.scrollTop < OLDER_EDGE_PX) loadOlder().catch((err) => showError(err.message));
  else trimAtBottom();
});
document.getElementById("older").addEventListener("click", () => loadOlder().catch((err) => showError(err.message)));

// The open chat's loaded messages: the newest page, plus each older page the reader scrolled
// up to. A load after that asks only for newer messages. A changed revision means a message
// went away, so the page loads the newest page again. Back at the bottom, a chat that holds
// more than MAX_LOADED messages drops all but the newest KEPT, as chat apps do.
let view = null; // { id, messages, more, revision, chat, draft }
let pinBottom = false; // the next render scrolls to the end, as after the reader sends
const OLDER_EDGE_PX = 400;
const MAX_LOADED = 300;
const KEPT = 150;

const loadChat = oneAtATime(async () => {
  if (!current) {
    view = null;
    statusKey = "";
    document.getElementById("msgs").replaceChildren();
    document.getElementById("status").replaceChildren();
    document.getElementById("older").hidden = true;
    drawOutbox();
    return;
  }
  drawOutbox();
  const id = current;
  const shown = view;
  const opened = !shown || shown.id !== id;
  const last = opened ? null : shown.messages.at(-1);
  let body;
  try {
    body = await api(chatUrl(id, last ? `?after=${last.id}` : ""));
  } catch (err) {
    if (id !== current) return; // the chat closed, or went, while it loaded
    throw err;
  }
  if (id !== current || view !== shown) return; // another load replaced the view
  if (!opened && last && !body.reset && body.chat.revision !== view.revision) {
    body = await api(chatUrl(id));
    if (id !== current || view !== shown) return;
  }
  const rebuild = opened || !last || "more" in body;
  if (rebuild) {
    view = { id, messages: body.messages, more: body.more, revision: body.chat.revision };
  } else {
    view.messages.push(...body.messages);
  }
  Object.assign(view, { chat: body.chat, draft: body.draft });
  render({ opened, rebuild, added: rebuild ? [] : body.messages });
});

// Prepends the page before the first loaded message, and keeps the reader's place. Scroll
// events during a load add nothing, so one scroll loads one page.
let loadingOlder = null;
function loadOlder() {
  loadingOlder = loadingOlder || prependOlder().finally(() => { loadingOlder = null; });
  return loadingOlder;
}

async function prependOlder() {
  if (!view || !view.more) return;
  const { id } = view;
  const first = view.messages[0].id;
  const body = await api(chatUrl(id, `?before=${first}`));
  if (!view || view.id !== id || view.messages[0].id !== first) return;
  view.messages.unshift(...body.messages);
  view.more = body.more;
  const log = document.getElementById("log");
  const height = log.scrollHeight;
  const top = log.scrollTop;
  render({ opened: false, rebuild: true, added: [] });
  log.scrollTop = top + log.scrollHeight - height;
}

// Drops the older pages once the reader is back at the bottom.
function trimAtBottom() {
  const log = document.getElementById("log");
  if (!view || view.messages.length <= MAX_LOADED || !nearBottom(log)) return;
  view.messages = view.messages.slice(-KEPT);
  view.more = true;
  drawMessages();
  log.scrollTop = log.scrollHeight;
}

// The same error again and again, such as a scheduled turn with no credentials, shows as one
// message with a count.
function foldRepeats(messages) {
  const out = [];
  for (const m of messages) {
    const prev = out.at(-1);
    if (prev && m.role === "error" && prev.role === "error" && prev.text === m.text) {
      out[out.length - 1] = { ...m, repeats: (prev.repeats || 1) + 1, since: prev.since || prev.at };
    } else {
      out.push(m);
    }
  }
  return out;
}

// The messages at the end of the list that the next message m joins in one element: the tool
// run before a tool message, or the same error before an error.
function joinedTail(messages, m) {
  if (m.role === "tool") return trailingTools(messages);
  let i = messages.length;
  while (m.role === "error" && i > 0 && messages[i - 1].role === "error" && messages[i - 1].text === m.text) i--;
  return messages.slice(i);
}

function drawMany(messages) {
  return withRuns(foldRepeats(messages), messageEl);
}

// The drawn messages: the element at the end, which a later tool message or the same error
// joins.
let drawn = { tail: null };

function tailOf(box) {
  const last = view.messages.at(-1);
  return last && (last.role === "tool" || last.role === "error") ? box.lastElementChild : null;
}

function drawMessages() {
  const box = document.getElementById("msgs");
  const folds = foldStates(box);
  box.replaceChildren(...drawMany(view.messages));
  for (const d of box.querySelectorAll("details[data-key]")) {
    if (folds.has(d.dataset.key)) d.open = folds.get(d.dataset.key);
  }
  drawn = { tail: tailOf(box) };
  document.getElementById("older").hidden = !view.more;
}

// Adds the new messages after the drawn ones. Only the element at the end that the first new
// message joins is drawn again.
function appendMessages(added) {
  const box = document.getElementById("msgs");
  const before = view.messages.length - added.length;
  const joined = drawn.tail ? joinedTail(view.messages.slice(0, before), added[0]) : [];
  if (joined.length) {
    const open = drawn.tail.matches("details") && drawn.tail.open;
    const todo = [...joined, ...added];
    drawn.tail.remove();
    box.append(...drawMany(todo));
    const run = box.querySelector(`details[data-key="run:${todo[0].id}"]`);
    if (run) run.open = open;
  } else {
    box.append(...drawMany(added));
  }
  drawn = { tail: tailOf(box) };
}

// The working line, background work and waiting messages, drawn again only when they change.
let statusKey = "";

function drawStatus(chat) {
  const key = JSON.stringify([chat.agent, chat.running, chat.tasks, chat.queued]);
  if (key === statusKey) return;
  statusKey = key;
  const items = [];
  if (chat.running) {
    items.push(h("div", { id: "working", class: "working" },
      h("span", { class: "dots" }, h("span"), h("span"), h("span")), `${chat.agent} is working`));
  }
  if (chat.tasks.length) {
    items.push(h("div", { class: "tasks" },
      h("div", { class: "tasks-title" }, "Running in the background"),
      ...chat.tasks.map((t) => h("div", { class: "bg-task" },
        h("span", { class: "badge" }, t.kind), " ", t.name,
        t.doing ? h("div", { class: "doing" }, t.doing) : null))));
  }
  for (const q of chat.queued) {
    const els = partEls({ parts: q.parts });
    const bubble = els.find((el) => el.matches(".msg.user")) || h("div", { class: "msg user" }, q.text);
    bubble.classList.add("queued");
    bubble.append(h("span", { class: "note" }, q.cancellable ? "Waiting" : "Sent"));
    items.push(bubble);
  }
  const draft = document.getElementById("draft");
  document.getElementById("status").replaceChildren(...(draft ? [draft] : []), ...items);
}

// The open chat is read up to its last message while the reader can see it. A narrow screen
// that shows the list cannot see the chat.
const readSent = new Map();
function markRead() {
  if (!view || !view.messages.length || document.visibilityState !== "visible") return;
  if (document.body.classList.contains("list") && matchMedia("(max-width: 700px)").matches) return;
  const last = view.messages.at(-1).id;
  if (last <= (readSent.get(view.id) || 0)) return;
  readSent.set(view.id, last);
  api(chatUrl(view.id, "/read"), { id: last }).catch(() => readSent.delete(view.id));
}
document.addEventListener("visibilitychange", markRead);

function render({ opened, rebuild, added }) {
  const log = document.getElementById("log");
  const { chat } = view;
  showFolder(chat.cwd, chat.session_started || Boolean(chat.fork_from), chat.agent);
  drawAgents();
  drawHosts();
  if (!where(current).host) localStorage.setItem(LAST_FOLDER, chat.cwd);
  const atBottom = nearBottom(log);
  const top = log.scrollTop;
  sent = view.messages.filter((m) => m.role === "user" && !m.text.startsWith("<")).map((m) => m.text);
  held = chat.queued.filter((q) => q.cancellable);
  background = chat.tasks;
  if (opened) statusKey = "";
  if (rebuild) drawMessages();
  else if (added.length) appendMessages(added);
  markRead();
  drawStatus(chat);
  drawOutbox();
  showDraft(view.draft);
  if (opened || atBottom || pinBottom) log.scrollTop = log.scrollHeight;
  else if (rebuild) log.scrollTop = top;
  pinBottom = false;
  if (atBottom) trimAtBottom();
  newBelow(!opened && !atBottom && messageCount(added) > 0);
  const stop = document.getElementById("stop");
  stop.hidden = !chat.running;
  setText(stop, held.length ? "Cancel queued" : "Stop");
  const branch = chat.fork_from && !chat.session_started;
  setText(document.getElementById("state"), branch
    ? "Branch: your first message starts a copy of the session."
    : chat.session_started ? "" : "New session");
}

function showList(on) {
  document.body.classList.toggle("list", on);
}

async function open(id) {
  current = id;
  showList(false);
  pinBottom = true;
  forgetOtherChats();
  history.replaceState(null, "", `#${id}`);
  await Promise.all([loadList(), loadChat()]);
  document.getElementById("text").focus();
}

async function refresh() {
  try {
    await Promise.all([loadList(), loadChat()]);
  } catch (err) {
    showError(err.message);
  }
}

// A new chat here works in the folder of the chat that was open last. On another host it
// works in that host's latest folder.
function nextFolder() {
  const host = pickedHost();
  if (draftPick && draftPick.host === host) return draftPick.cwd;
  if (host) {
    const info = farInfo.get(host);
    return info ? info.workspaces[0] || info.cwd : "";
  }
  return localStorage.getItem(LAST_FOLDER) || recentFolders.latest || recentFolders.fallback;
}

// One card for each host, folder and agent of the latest chats, newest first.
function recentSetups() {
  const lists = [["", hereChats], ...farHosts.map((n) => [n, farLists.get(n)?.chats || []])]
    .filter(([host]) => draftScope === null || host === draftScope);
  const latest = new Map();
  for (const [host, chats] of lists) {
    for (const c of chats) {
      const key = JSON.stringify([host, c.cwd, c.harness]);
      const seen = latest.get(key);
      if (!seen || seen.at < c.updated_at) latest.set(key, { host, cwd: c.cwd, harness: c.harness, at: c.updated_at });
    }
  }
  return [...latest.values()].sort((a, b) => (a.at < b.at ? 1 : -1)).slice(0, MAX_SETUPS);
}

function agentLabel(host, harness) {
  const list = host ? farInfo.get(host)?.agents || [] : agents;
  return list.find((a) => a.name === harness)?.label || harness;
}

let setupsKey = "";

function drawSetups() {
  const setups = recentSetups();
  const agentSelect = document.getElementById("agent");
  const on = (s) => s.host === pickedHost() && s.cwd === nextFolder() && s.harness === agentSelect.value;
  const other = draftPick && !setups.some(on) ? draftPick : null;
  const key = JSON.stringify([setups.map((s) => [s.host, s.cwd, s.harness, ago(s.at), on(s)]), other]);
  if (key === setupsKey) return;
  setupsKey = key;
  document.getElementById("setups").replaceChildren(...setups.map((s) => h("button", {
    type: "button", class: `setup${on(s) ? " on" : ""}`, title: s.cwd, onclick: () => pickSetup(s),
  },
  h("span", { class: "name" }, folderName(s.cwd), s.host ? h("span", { class: "host" }, ` · ${s.host}`) : ""),
  h("span", { class: "sub" }, `${agentLabel(s.host, s.harness)} · used ${ago(s.at)}`))),
  h("button", { type: "button", class: `setup other${other ? " on" : ""}`, title: other?.cwd, onclick: openPicker },
    h("span", { class: "name" }, other ? folderName(other.cwd) : "Other folder…",
      other?.host ? h("span", { class: "host" }, ` · ${other.host}`) : ""),
    h("span", { class: "sub" }, other ? "Pick another folder" : "Browse or search")));
}

function pickSetup(setup) {
  draftPick = setup;
  draftHost = setup.host;
  localStorage.setItem(LAST_HOST, setup.host);
  localStorage.setItem(LAST_AGENT, setup.harness);
  if (!setup.host) localStorage.setItem(LAST_FOLDER, setup.cwd);
  suggested = [];
  drawHosts();
  drawAgents();
  drawFolderOptions();
  showFolder(nextFolder(), false);
  drawSetups();
  document.getElementById("text").focus();
}

// The host picker shows only before the first message, and only when another host is known.
function drawHosts() {
  const select = document.getElementById("host");
  select.hidden = Boolean(current) || !farHosts.length;
  const names = ["", ...farHosts];
  const labels = names.map((n) => (n || hostName ? `on ${n || hostName}` : "here"));
  if (select.dataset.names !== labels.join()) {
    select.dataset.names = labels.join();
    select.replaceChildren(...names.map((n, i) => h("option", { value: n }, labels[i])));
  }
  select.value = pickedHost();
}

function drawAddButton(button, host, label) {
  Object.assign(button, { type: "button", className: "add", title: `New chat on ${label}` });
  button.setAttribute("aria-label", `New chat on ${label}`);
  button.replaceChildren(icon("plus"));
  button.onclick = () => startDraft(host);
  return button;
}

function chooseHost(host) {
  draftHost = host;
  draftPick = null;
  if (draftScope !== null) draftScope = draftHost;
  localStorage.setItem(LAST_HOST, draftHost);
  suggested = [];
  drawHosts();
  drawAgents();
  drawFolderOptions();
  showFolder(nextFolder(), false);
  drawSetups();
}

document.getElementById("host").addEventListener("change", (e) => {
  closePicker();
  chooseHost(e.target.value);
});

// A chat keeps the agent that it started with, so the picker shows only before the first
// message, and only when this host has more than one agent.
function drawAgents() {
  const select = document.getElementById("agent");
  const list = draftAgents();
  select.hidden = Boolean(current) || list.length < 2;
  const names = list.map((a) => a.name);
  if (select.dataset.names !== names.join()) {
    select.dataset.names = names.join();
    select.replaceChildren(...list.map((a) => h("option", { value: a.name }, a.label)));
  }
  const saved = localStorage.getItem(LAST_AGENT);
  if (names.includes(saved) && select.value !== saved) select.value = saved;
}

document.getElementById("agent").addEventListener("change", (e) => {
  localStorage.setItem(LAST_AGENT, e.target.value);
  if (!current) showFolder(nextFolder(), false);
  drawSetups();
});

function newChatBody(cwd) {
  const select = document.getElementById("agent");
  return { ...(cwd ? { cwd } : {}), ...(select.value ? { harness: select.value } : {}) };
}

// Returns the new chat's key, with its host for a chat on another host.
async function createChat(cwd) {
  const host = pickedHost();
  const { id } = await api(`${host ? `/h/${host}` : ""}/api/chats`, newChatBody(cwd));
  return host ? `${host}/${id}` : id;
}

// A refused folder is forgotten, so the next try uses the latest or the default folder.
async function newChat(cwd = nextFolder()) {
  try {
    return await createChat(cwd);
  } catch (err) {
    if (!pickedHost() && !err.signedOut) localStorage.removeItem(LAST_FOLDER);
    throw err;
  }
}

function showFolder(cwd, fixed, agent = "") {
  folder = { cwd, fixed };
  const button = document.getElementById("cwd");
  const on = pickedHost() ? `on ${pickedHost()} ` : "";
  setText(button, current ? `${agent} reads in ${cwd}` : `New chats ${on}read in ${cwd}`);
  const picked = draftAgents().find((a) => a.name === document.getElementById("agent").value);
  document.getElementById("text").placeholder = `Message ${current ? agent : picked?.label || "Claude"}`;
  button.classList.toggle("fixed", fixed);
  button.title = fixed ? "A started session stays in the folder where it began" : "Change the folder";
}

function editFolder(on) {
  const form = document.getElementById("cwd-form");
  form.hidden = !on;
  document.getElementById("cwd").hidden = on;
  if (!on) return;
  const input = document.getElementById("cwd-input");
  input.value = folder.cwd;
  input.focus();
  input.select();
  suggestFolders();
}

document.getElementById("cwd").addEventListener("click", () => {
  if (!current) openPicker();
  else if (!folder.fixed) editFolder(true);
});
document.getElementById("cwd-cancel").addEventListener("click", () => editFolder(false));

// The folder box suggests the folders that complete the typed path, then the recent folders.
function drawFolderOptions() {
  const values = [...new Set([...suggested, ...recentFor(activeHost())])];
  document.getElementById("workspaces").replaceChildren(...values.map((w) => h("option", { value: w })));
}

async function suggestFolders() {
  const input = document.getElementById("cwd-input");
  const typed = input.value;
  try {
    const base = activeHost() ? `/h/${activeHost()}` : "";
    const body = await api(`${base}/api/folders?prefix=${encodeURIComponent(typed)}`);
    if (input.value !== typed) return;
    suggested = body.folders;
    drawFolderOptions();
  } catch {
    // The list stays as it was; the box still takes any path.
  }
}

function commonStart(values) {
  return values.reduce((a, b) => {
    let n = 0;
    while (n < a.length && a[n] === b[n]) n++;
    return a.slice(0, n);
  });
}

document.getElementById("cwd-input").addEventListener("input", () => {
  clearTimeout(suggestTimer);
  suggestTimer = setTimeout(suggestFolders, 120);
});

// Tab fills in as much of the path as every matching folder shares, as a shell does.
document.getElementById("cwd-input").addEventListener("keydown", (e) => {
  if (e.key === "Escape") editFolder(false);
  if (e.key !== "Tab" || e.shiftKey) return;
  const input = e.target;
  const matching = suggested.filter((s) => s.startsWith(input.value));
  const common = matching.length ? commonStart(matching) : "";
  if (common.length <= input.value.length) return;
  e.preventDefault();
  input.value = common;
  suggestFolders();
});
document.getElementById("cwd-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const cwd = document.getElementById("cwd-input").value.trim();
  try {
    if (current) await api(chatUrl(current, "/cwd"), { cwd });
    else current = await createChat(cwd);
    if (!where(current).host) localStorage.setItem(LAST_FOLDER, cwd);
    editFolder(false);
    showError("");
    await open(current);
  } catch (err) {
    showError(err.message);
  }
});

// A chat with no messages and no work goes without a question: nothing in it can be lost.
async function deleteChat(c, key) {
  const idle = !c.running && !c.tasks.length;
  const work = idle ? "" : ` ${c.agent} stops, with its background work.`;
  if (!(c.empty && idle) && !confirm(`Delete "${c.title}"? Its messages and attached files go.${work} ${c.agent} keeps its own session file.`)) return;
  // The chat closes before the delete, so a reload that the delete causes does not ask for it.
  const wasOpen = key === current;
  if (wasOpen) {
    current = null;
    document.getElementById("stop").hidden = true;
    history.replaceState(null, "", location.pathname);
  }
  try {
    await api(chatUrl(key, "/delete"), {});
    await refresh();
  } catch (err) {
    if (wasOpen) current = key;
    showError(err.message);
  }
}

// The chat itself starts with its first message, on the host and with the agent picked by
// then. A plus next to a host's name picks that host.
async function startDraft(host) {
  draftScope = host === undefined ? null : host;
  if (host !== undefined) {
    draftHost = host;
    localStorage.setItem(LAST_HOST, host);
  }
  current = null;
  closePicker();
  showList(false);
  suggested = [];
  document.getElementById("stop").hidden = true;
  history.replaceState(null, "", location.pathname);
  await refresh();
  document.getElementById("text").focus();
}

document.getElementById("new").addEventListener("click", () => startDraft());
document.getElementById("back").addEventListener("click", () => showList(true));
showList(!current);

// A sent message leaves the box at once and waits here until the server has it:
// { chat, text, files, id, after, before, failed }. Messages go out one at a time, in order.
let outbox = [];
let sendLine = Promise.resolve();

// How often the loaded chat shows this message, among the messages after the send and the
// queue. A count above the one at the send means that the message arrived.
function timesShown(item) {
  if (!view || view.id !== item.chat) return 0;
  const same = (text) => (item.files.length
    ? item.paths?.every((p) => text.includes(p)) : text.trim() === item.text);
  return view.messages.filter((m) => m.role === "user" && m.id > item.after && same(m.text)).length
    + view.chat.queued.filter((q) => same(q.text)).length;
}

function arrived(item) {
  return timesShown(item) > item.before;
}

function outboxEl(item) {
  const label = [item.text, ...item.files.map((f) => f.name)].filter(Boolean).join("\n");
  return h("div", { class: `msg user queued${item.failed ? " failed" : ""}` },
    h("div", { class: "outgoing" }, label),
    h("span", { class: "note" }, item.failed || "Sending…"),
    item.failed ? h("div", { class: "outbox-actions" },
      h("button", { type: "button", onclick: () => dropSend(item) }, "Remove"),
      h("button", { type: "button", onclick: () => queueSend(item) }, "Try again")) : null);
}

function drawOutbox() {
  const shown = outbox.filter((i) => i.chat === current && (i.failed || !arrived(i)));
  document.getElementById("outbox").replaceChildren(...shown.map(outboxEl));
  const pane = Boolean(current) || shown.length > 0;
  document.getElementById("empty").hidden = pane;
  document.getElementById("log").hidden = !pane;
}

function dropSend(item) {
  outbox = outbox.filter((i) => i !== item);
  drawOutbox();
  if (reloadDue && !outbox.length && !document.getElementById("text").value) location.reload();
}

function dropsRepeats(key) {
  const { host } = where(key);
  return !host || Boolean(farInfo.get(host)?.dropsRepeats);
}

// Messages on their way go out again after the reload, with the same ids. Text in the box and
// attached files do not survive one.
const UNSENT = "chat.unsent";
signIn.keepWork = () => {
  const safe = (i) => i.chat && !i.files.length && !i.failed && dropsRepeats(i.chat);
  if (document.getElementById("text").value || attached.length || !outbox.every(safe)) return false;
  sessionStorage.setItem(UNSENT, JSON.stringify(outbox));
  return true;
};

function sendKept() {
  const kept = JSON.parse(sessionStorage.getItem(UNSENT) || "[]");
  sessionStorage.removeItem(UNSENT);
  kept.forEach(queueSend);
}

// Sends until the server answers. An ended login stops a message before the server, so the
// message waits for the next login. The server drops a repeat of an id that it has. A host
// with an older pewch does not, so that host gets one try and then a look at the chat.
async function deliver(item) {
  const { host } = where(item.chat);
  const repeat = dropsRepeats(item.chat);
  const message = { text: item.text, files: item.paths, id: item.id };
  let end = Date.now() + SEND_FOR_MS;
  for (let pause = 500; ; pause = Math.min(pause * 2, 5000)) {
    try {
      await api(chatUrl(item.chat, "/messages"), message, repeat ? SEND_WAIT_MS : undefined);
      return;
    } catch (err) {
      if (err.signedOut) end = Date.now() + SEND_FOR_MS;
      else if (!err.noAnswer) throw err;
      else if (!repeat) {
        if (item.chat === current) await loadChat().catch(() => {});
        if (arrived(item)) return;
        throw Object.assign(new Error(`No answer from ${host}`), { unsure: true });
      }
      if (Date.now() > end) throw new Error("No connection");
    }
    await new Promise((resolve) => setTimeout(resolve, pause));
  }
}

// A failed message goes back to an empty box. When the box holds newer text, or the message
// may have arrived, it stays in the chat with a button to try again.
function sendFailed(item, err) {
  const box = document.getElementById("text");
  showError(err.message);
  if (err.unsure || item.chat !== current || box.value || hasAttached()) {
    item.failed = err.unsure ? "Not confirmed" : "Not sent";
    drawOutbox();
    return;
  }
  putBack([item.text]);
  putBackAttached(item.files);
  returned = item;
  dropSend(item);
}

async function sendNow(item) {
  try {
    if (!item.chat) {
      if (!current) current = await newChat();
      item.chat = current;
    }
    item.paths = await Promise.all(item.files.map((f) => f.upload));
    await deliver(item);
  } catch (err) {
    sendFailed(item, err);
    return;
  }
  showError("");
  if (item.chat === current) await open(item.chat).catch((err) => showError(err.message));
  dropSend(item);
}

function queueSend(item) {
  item.failed = "";
  if (!outbox.includes(item)) outbox.push(item);
  pinBottom = true;
  drawOutbox();
  const log = document.getElementById("log");
  log.scrollTop = log.scrollHeight;
  sendLine = sendLine.then(() => sendNow(item));
}

document.getElementById("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const box = document.getElementById("text");
  const text = box.value.trim();
  if (!text && !hasAttached()) return;
  const files = takeAttached();
  const again = returned && returned.chat === current && returned.text === text
    && returned.files.length === files.length && returned.files.every((f, i) => f === files[i]);
  const item = { chat: current, text, files, id: again ? returned.id : crypto.randomUUID(), after: view?.messages.at(-1)?.id || 0, before: 0, failed: "" };
  item.before = timesShown(item);
  returned = null;
  box.value = "";
  recall = { index: -1, draft: "" };
  showError("");
  queueSend(item);
});

// Up and Down walk through the messages sent in this chat, as in a terminal. They act only
// when the caret is on the first or last line, so they still move inside a long message.
function recallStep(box, step) {
  if (recall.index === -1) {
    if (step > 0) return false;
    recall = { index: sent.length, draft: box.value };
  }
  const next = recall.index + step;
  if (next < 0 || next > sent.length) return false;
  recall.index = next;
  box.value = next === sent.length ? recall.draft : sent[next];
  if (next === sent.length) recall.index = -1;
  box.setSelectionRange(box.value.length, box.value.length);
  return true;
}

// On a touch screen, Enter adds a line and the Send button sends.
function onTouch() {
  return matchMedia("(pointer: coarse)").matches;
}

document.getElementById("text").addEventListener("keydown", (e) => {
  const box = e.target;
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !onTouch()) {
    e.preventDefault();
    document.getElementById("composer").requestSubmit();
  } else if (e.key === "Escape" && document.getElementById("stop").hidden === false) {
    e.preventDefault();
    cancel();
  } else if (e.key === "ArrowUp" && !box.value && held.length) {
    e.preventDefault();
    takeBack(held[held.length - 1].id).catch((err) => showError(err.message));
  } else if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !e.shiftKey && !e.altKey && !e.metaKey && !e.ctrlKey) {
    const before = box.value.slice(0, box.selectionStart);
    const after = box.value.slice(box.selectionEnd);
    const edge = e.key === "ArrowUp" ? !before.includes("\n") : !after.includes("\n");
    if (edge && recallStep(box, e.key === "ArrowUp" ? -1 : 1)) e.preventDefault();
  } else if (e.key !== "Shift") {
    recall.index = -1;
  }
});

document.getElementById("reload-sessions").addEventListener("click", (e) => {
  e.preventDefault(); // a click inside the summary would also fold the list
  loadSessions();
});

const sessionsBox = document.getElementById("sessions-box");
sessionsBox.open = localStorage.getItem("sessions-open") === "1";
sessionsBox.addEventListener("toggle", () => {
  localStorage.setItem("sessions-open", sessionsBox.open ? "1" : "0");
});

// Takes back the waiting messages and puts their text in the box, newest last.
async function takeBack(id) {
  const { texts } = await api(chatUrl(current, "/queue/cancel"), id ? { id } : {});
  if (!texts.length) return false;
  putBack(texts);
  await loadChat();
  return true;
}

function putBack(texts) {
  returned = null;
  const box = document.getElementById("text");
  box.value = [...texts, box.value].filter(Boolean).join("\n\n");
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

// With messages waiting, cancel takes them back. With none, it stops Claude. A turn that shows
// nothing yet also gives its message back to the box. Claude Code stops every background task
// and agent with the turn, so the page asks first.
// Claude Code's stop ends the turn and every background agent with it, and it has no way to
// spare them. A background shell command runs on.
function stopQuestion(tasks) {
  const n = tasks.filter((t) => t.kind === "Agent").length;
  if (!n) return "";
  const agents = n === 1 ? "the background agent" : `the ${n} background agents`;
  return `Stop also ends ${agents} of this chat. Claude Code cannot stop only this reply. Stop?`;
}

async function cancel() {
  if (!current) return;
  try {
    if (held.length && await takeBack()) return;
    const question = stopQuestion(background);
    if (question && !confirm(question)) return;
    const { restored } = await api(chatUrl(current, "/stop"), { undo: true });
    if (restored) putBack([restored]);
    await loadChat();
  } catch (err) {
    showError(err.message);
  }
}

document.getElementById("stop").addEventListener("click", cancel);

liveEvents({
  version: refresh,
  hosts: () => loadHosts().then(refresh),
  open: refresh, // events sent while the stream was down are lost
  live: (e) => {
    if (JSON.parse(e.data).chat === current) loadChat();
  },
  draft: (e) => {
    const { chat, text } = JSON.parse(e.data);
    if (chat === current) showDraft(text);
  },
}, "/api/events", () => {
  if (outbox.length) reloadDue = true;
  else location.reload();
});
sendKept();
refresh();
loadHosts().then(refresh, () => {});
loadSessions();
