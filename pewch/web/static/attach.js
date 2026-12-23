"use strict";

// Files for the next message. Each one uploads as soon as it is picked, pasted or dropped, so
// Send waits only for the uploads that have not ended.

const MAX_FILE_BYTES = 20 * 1024 * 1024;
let attached = []; // { id, chat, name, size, upload: Promise<string> }
let attachSeq = 0;

function base64Of(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(",") + 1));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function sizeLabel(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function showAttached() {
  const list = document.getElementById("attached");
  list.hidden = attached.length === 0;
  list.replaceChildren(...attached.map((a) => h("span", { class: `file${a.failed ? " failed" : ""}${a.done ? "" : " busy"}`, title: a.failed || a.name },
    h("span", { class: "name" }, a.name),
    h("span", { class: "size" }, sizeLabel(a.size)),
    h("button", { type: "button", class: "drop", title: "Remove", "aria-label": `Remove ${a.name}`, onclick: () => unattach(a.id) }, "×"))));
}

function unattach(id) {
  attached = attached.filter((a) => a.id !== id);
  showAttached();
}

async function attach(files) {
  if (!current) await open(await newChat());
  for (const file of files) {
    const item = { id: ++attachSeq, chat: current, name: file.name || "pasted.png", size: file.size, done: false };
    if (file.size > MAX_FILE_BYTES) {
      showError(`${item.name} is larger than 20 MB.`);
      continue;
    }
    item.upload = base64Of(file)
      .then((data) => api(chatUrl(item.chat, "/files"), { name: item.name, data }))
      .then((saved) => {
        item.done = true;
        showAttached();
        return saved.path;
      })
      .catch((err) => {
        item.failed = err.message || String(err);
        showAttached();
        throw err;
      });
    item.upload.catch(() => {}); // Send reports the error
    attached.push(item);
  }
  showAttached();
}

function hasAttached() {
  return attached.some((a) => a.chat === current);
}

// Moves the current chat's files out of the message box and returns them.
function takeAttached() {
  const taken = attached.filter((a) => a.chat === current);
  attached = attached.filter((a) => a.chat !== current);
  showAttached();
  return taken;
}

function putBackAttached(items) {
  attached.push(...items);
  showAttached();
}

function forgetOtherChats() {
  attached = attached.filter((a) => a.chat === current);
  showAttached();
}

function attachOrShow(files) {
  if (files.length) attach(files).catch((err) => showError(err.message));
}

document.getElementById("attach").addEventListener("click", () => document.getElementById("file").click());
document.getElementById("file").addEventListener("change", (e) => {
  attachOrShow([...e.target.files]);
  e.target.value = "";
});
// Some browsers list a pasted image only in the items. A paste that also holds text is text:
// an office app puts a picture of the copied cells next to their text.
function pastedFiles(data) {
  if (data.getData("text/plain")) return [];
  const files = [...data.files];
  if (files.length) return files;
  return [...data.items].filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
}

// The clipboard API reads an image that the paste event did not carry. The browser may ask
// for permission first.
async function clipboardImages() {
  if (!navigator.clipboard || !navigator.clipboard.read) return [];
  const files = [];
  for (const item of await navigator.clipboard.read()) {
    const type = item.types.find((t) => t.startsWith("image/"));
    if (type) files.push(new File([await item.getType(type)], `pasted.${type.split("/")[1]}`, { type }));
  }
  return files;
}

async function pasteImages(types) {
  let files = [];
  try {
    files = await clipboardImages();
  } catch (err) {
    showError(`The browser did not let the page read the clipboard: ${err.message}`);
    return;
  }
  if (files.length) attachOrShow(files);
  else showError(`The paste held no image. The clipboard had: ${types.join(", ") || "nothing"}.`);
}

document.addEventListener("paste", (e) => {
  const data = e.clipboardData;
  const files = pastedFiles(data);
  if (files.length) {
    e.preventDefault();
    attachOrShow(files);
  } else if (!data.getData("text/plain")) {
    e.preventDefault();
    pasteImages([...data.types]);
  }
});

const composerBox = document.querySelector(".composer .box");
composerBox.addEventListener("dragover", (e) => {
  if (![...e.dataTransfer.types].includes("Files")) return;
  e.preventDefault();
  composerBox.classList.add("drop-here");
});
composerBox.addEventListener("dragleave", () => composerBox.classList.remove("drop-here"));
composerBox.addEventListener("drop", (e) => {
  composerBox.classList.remove("drop-here");
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  attachOrShow([...e.dataTransfer.files]);
});
