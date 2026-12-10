"use strict";

// Copy in the chat. The button copies one message as its Markdown source, with HTML next to it
// for editors that keep formatting. A copied selection keeps its structure, such as lists, code
// and links, but not the page's fonts, colours or buttons.

async function copyMessage(text, html) {
  if (!navigator.clipboard) throw new Error("the browser lets only an https or localhost page write to the clipboard");
  if (html && window.ClipboardItem) {
    await navigator.clipboard.write([new ClipboardItem({
      "text/plain": new Blob([text], { type: "text/plain" }),
      "text/html": new Blob([html], { type: "text/html" }),
    })]);
  } else {
    await navigator.clipboard.writeText(text);
  }
}

function copyButton(text, html) {
  const button = h("button", { type: "button", class: "copy", title: "Copy", "aria-label": "Copy message" }, icon("copy"));
  button.addEventListener("click", () => {
    copyMessage(text, html).then(() => {
      button.replaceChildren(icon("check"));
      button.classList.add("done");
      setTimeout(() => {
        button.replaceChildren(icon("copy"));
        button.classList.remove("done");
      }, 1500);
    }).catch((err) => showError(`Copy failed: ${err.message}`));
  });
  return h("div", { class: "msg-actions" }, button);
}

// The message element in a wrapper that also holds its copy button.
function withCopy(el, text, html) {
  return h("div", { class: `say ${el.classList.contains("user") ? "user" : "assistant"}` }, el, copyButton(text, html));
}

// Markup of the selection without the page's own classes and buttons.
function selectionHtml(selection) {
  const box = document.createElement("div");
  for (let i = 0; i < selection.rangeCount; i++) box.append(selection.getRangeAt(i).cloneContents());
  for (const el of box.querySelectorAll(".msg-actions, button, svg")) el.remove();
  for (const el of box.querySelectorAll("[class], [id], [title]")) {
    el.removeAttribute("class");
    el.removeAttribute("id");
    el.removeAttribute("title");
  }
  return box.innerHTML;
}

document.getElementById("log").addEventListener("copy", (e) => {
  const selection = document.getSelection();
  if (!selection || selection.isCollapsed) return;
  e.clipboardData.setData("text/plain", selection.toString());
  e.clipboardData.setData("text/html", selectionHtml(selection));
  e.preventDefault();
});
