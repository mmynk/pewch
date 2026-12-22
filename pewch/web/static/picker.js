"use strict";

// The folder picker takes the place of the setup cards. A click on a folder opens it, and the
// button at the bottom picks the marked folder, or else the open one. Typed text finds folders by the start of their name,
// and recent folders by any part of their path. A typed path that ends in "/" opens it.
const picker = { dir: "/", folders: [], recent: [], at: -1, asked: 0, timer: 0 };
const MAX_RECENT = 5;

const pickerBox = document.getElementById("picker");
const pickerInput = document.getElementById("picker-find");

function trimSlash(path) {
  return path.length > 1 ? path.replace(/\/+$/, "") || "/" : path;
}

function parentOf(path) {
  return trimSlash(path).replace(/[^/]*$/, "") || "/";
}

function openPicker() {
  pickerBox.hidden = false;
  document.getElementById("setups").hidden = true;
  openFolder(parentOf(nextFolder() || "~/"));
}

function closePicker() {
  picker.asked++;
  clearTimeout(picker.timer);
  pickerBox.hidden = true;
  document.getElementById("setups").hidden = false;
}

function openFolder(dir) {
  picker.dir = dir.endsWith("/") ? dir : `${dir}/`;
  pickerInput.value = "";
  pickerInput.focus();
  return findFolders();
}

async function findFolders() {
  const typed = pickerInput.value.trim();
  const isPath = typed.startsWith("/") || typed.startsWith("~/");
  if (isPath && typed.endsWith("/")) {
    openFolder(typed);
    return;
  }
  const asked = ++picker.asked;
  const host = pickedHost();
  let problem = "";
  let folders = [];
  try {
    const prefix = encodeURIComponent(isPath ? typed : picker.dir + typed);
    folders = (await api(`${host ? `/h/${host}` : ""}/api/folders?prefix=${prefix}`, undefined, FAR_WAIT_MS)).folders;
  } catch (err) {
    problem = `Cannot list the folders: ${err.message.split("\n")[0]}`;
  }
  if (asked !== picker.asked) return;
  picker.folders = folders;
  const word = typed.toLowerCase();
  picker.recent = typed && !isPath
    ? recentFor(host).filter((w) => w.toLowerCase().includes(word) && !folders.includes(`${w}/`)).slice(0, MAX_RECENT)
    : [];
  picker.at = typed && folders.length + picker.recent.length ? 0 : -1;
  drawPicker(problem);
}

function crumbs() {
  const parts = picker.dir.split("/").slice(0, -1);
  return parts.map((part, i) => h("button", {
    type: "button", class: "crumb", onclick: () => openFolder(`${parts.slice(0, i + 1).join("/")}/`),
  }, part || "/"));
}

function pickerRows() {
  return [
    ...picker.folders.map((path) => ({ path, name: folderName(path), note: "", run: () => openFolder(path) })),
    ...picker.recent.map((path) => ({ path, name: folderName(path), note: path, run: () => pickFolder(path) })),
  ];
}

function drawPicker(problem) {
  const rows = pickerRows();
  document.getElementById("picker-path").replaceChildren(...crumbs());
  document.getElementById("picker-list").replaceChildren(...rows.map((row, i) => h("button", {
    type: "button", class: `row${i === picker.at ? " at" : ""}`, title: row.path, onclick: row.run,
  }, h("span", { class: "name" }, row.name), h("span", { class: "note" }, row.note ? `recent · ${row.note}` : "›"))),
  ...(rows.length ? [] : [h("p", { class: "mute small" }, problem || (pickerInput.value ? "No folder matches" : "No folders in here"))]));
  drawUse();
  const hosts = farHosts.length ? ["", ...farHosts] : [];
  document.getElementById("picker-hosts").replaceChildren(...hosts.map((n) => h("button", {
    type: "button", class: `host-tab${n === pickedHost() ? " on" : ""}`,
    onclick: () => { chooseHost(n); openPicker(); },
  }, n || hostName || "here")));
}

function markedFolder() {
  return pickerRows()[picker.at]?.path || picker.dir;
}

function drawUse() {
  setText(document.getElementById("picker-use"), `Work in ${folderName(markedFolder())}`);
}

function movePicker(by) {
  const rows = document.querySelectorAll("#picker-list .row");
  if (!rows.length) return;
  rows[picker.at]?.classList.remove("at");
  picker.at = Math.min(Math.max(picker.at + by, 0), rows.length - 1);
  rows[picker.at].classList.add("at");
  rows[picker.at].scrollIntoView({ block: "nearest" });
  drawUse();
}

function pickFolder(path) {
  closePicker();
  pickSetup({ host: pickedHost(), cwd: trimSlash(path), harness: document.getElementById("agent").value });
}

pickerInput.addEventListener("input", () => {
  clearTimeout(picker.timer);
  picker.timer = setTimeout(findFolders, 120);
});

// Enter waits for the list of the typed text, so a fast Enter does not act on an older list.
pickerInput.addEventListener("keydown", async (e) => {
  if (e.key === "Escape") {
    closePicker();
  } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    movePicker(e.key === "ArrowDown" ? 1 : -1);
  } else if (e.key === "Backspace" && !pickerInput.value) {
    e.preventDefault();
    openFolder(parentOf(picker.dir));
  } else if (e.key === "Enter") {
    e.preventDefault();
    const at = picker.at;
    clearTimeout(picker.timer);
    if (at < 1 && pickerInput.value) await findFolders();
    const row = pickerRows()[picker.at];
    if (row) row.run();
    else if (!pickerInput.value) pickFolder(picker.dir);
  }
});

document.getElementById("picker-use").addEventListener("click", () => pickFolder(markedFolder()));
document.getElementById("picker-cancel").addEventListener("click", closePicker);
