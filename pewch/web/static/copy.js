"use strict";

// The copy button copies one message as its Markdown source, with HTML next to it for editors
// that keep formatting. A selection copies as the browser copies it. The reply button quotes
// the part of the message that is selected, or all of it, in the message box.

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
  return button;
}

function quoted(text) {
  return text.trim().split("\n").map((line) => (line.trim() ? `> ${line}` : ">")).join("\n");
}

function replyTo(text) {
  const box = document.getElementById("text");
  const before = box.value.trimEnd();
  box.value = `${before ? `${before}\n\n` : ""}${quoted(text)}\n\n`;
  box.dispatchEvent(new Event("input"));
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

// The selection is read on pointerdown, because a click on the button can clear it.
function replyButton(el, text) {
  let picked = "";
  const button = h("button", { type: "button", class: "reply", title: "Reply", "aria-label": "Reply to message" }, icon("reply"));
  button.addEventListener("pointerdown", () => {
    const sel = window.getSelection();
    const inside = sel && !sel.isCollapsed && el.contains(sel.anchorNode) && el.contains(sel.focusNode);
    picked = inside ? sel.toString() : "";
  });
  button.addEventListener("click", () => {
    replyTo(picked || text);
    picked = "";
  });
  return button;
}

// The message element in a wrapper that also holds its reply and copy buttons.
function withCopy(el, text, html) {
  return h("div", { class: `say ${el.classList.contains("user") ? "user" : "assistant"}` }, el,
    h("div", { class: "msg-actions" }, replyButton(el, text), copyButton(text, html)));
}
