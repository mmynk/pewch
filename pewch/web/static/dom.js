"use strict";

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

// A write of the same text still replaces the text node, so it is skipped.
function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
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

// The server's event stream, with a listener per event name. The server sends "ping" every
// 25 seconds, so a stream with no event for a minute is dead even when the browser still
// holds it open, as after sleep or a dropped tunnel. Then the page opens a new stream, and
// each new stream fires "open". A changed boot id means new server code, so the page reloads;
// a stream of another host passes no reload. The result closes the stream for good.
const STALE_MS = 60000;

function liveEvents(listeners, url = "/api/events", reload = () => location.reload()) {
  let source = null;
  let last = 0;
  let boot = null;
  const seen = () => { last = Date.now(); };
  const connect = () => {
    if (source) source.close();
    seen();
    source = new EventSource(url);
    source.addEventListener("ping", seen);
    source.addEventListener("boot", (e) => {
      seen();
      if (reload && boot !== null && e.data !== boot) reload();
      boot = e.data;
    });
    for (const [name, listener] of Object.entries(listeners)) {
      source.addEventListener(name, (e) => {
        seen();
        listener(e);
      });
    }
  };
  const check = () => {
    if (Date.now() - last > STALE_MS || source.readyState === EventSource.CLOSED) connect();
  };
  const visible = () => { if (!document.hidden) check(); };
  const timer = setInterval(check, 15000);
  document.addEventListener("visibilitychange", visible);
  window.addEventListener("focus", check);
  window.addEventListener("online", connect);
  connect();
  return () => {
    clearInterval(timer);
    document.removeEventListener("visibilitychange", visible);
    window.removeEventListener("focus", check);
    window.removeEventListener("online", connect);
    source.close();
  };
}
