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

// A tunnel with its own login answers in place of the server when that login ends: a read
// redirects to the login site, and a write gets an HTML refusal. The server never answers a
// page's request in either way.
function isLoginWall(res) {
  return res.type === "opaqueredirect" || ([401, 403].includes(res.status) && isHtml(res));
}

function isHtml(res) {
  return (res.headers.get("Content-Type") || "").startsWith("text/html");
}

// keepWork saves what the page has not sent yet. It returns false when a reload loses work.
const signIn = { needed: false, leaving: false, keepWork: () => true };
const SIGN_IN_TRIED = "sign-in.tried";
const SIGN_IN_AGAIN_MS = 60000;

// Loading a page renews the login, so the page reloads itself. When that loses work, or did
// not help a moment ago, a link signs in from a new tab. A hidden page waits until it is seen.
function signedOut() {
  if (document.hidden || signIn.leaving) return;
  const tried = Number(sessionStorage.getItem(SIGN_IN_TRIED));
  if (Date.now() - tried > SIGN_IN_AGAIN_MS && signIn.keepWork()) {
    signIn.leaving = true;
    sessionStorage.setItem(SIGN_IN_TRIED, Date.now());
    location.reload();
    return;
  }
  if (signIn.needed) return;
  signIn.needed = true;
  const go = h("a", { target: "_blank", rel: "noopener" }, "Sign in");
  go.href = location.pathname;
  const banner = document.getElementById("banner");
  banner.replaceChildren("Your sign-in ended. ", go, " in a new tab, then come back. This page keeps your text.");
  banner.hidden = false;
}

function signedIn() {
  if (!signIn.needed) return;
  signIn.needed = false;
  document.getElementById("banner").hidden = true;
}

// fetch for this server. It throws an error with signedOut set when the login ended.
async function request(path, options = {}) {
  const res = await fetch(path, { ...options, redirect: "manual" });
  if (isLoginWall(res)) {
    signedOut();
    throw Object.assign(new Error("Your sign-in ended"), { signedOut: true });
  }
  if (res.ok) signedIn();
  return res;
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
    source.addEventListener("open", signedIn);
    // The stream does not say why it failed, so a plain request finds an ended login.
    source.addEventListener("error", () => {
      if (!document.hidden) request("/api/hosts").catch(() => {});
    });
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
