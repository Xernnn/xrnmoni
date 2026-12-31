// The Get page: what a device needs to be set up (the agents' installers, the extension, the phone
// app), each with its size and SHA-256, this device's own first. It opens for a signed-in viewer, or
// with the setup code the dashboard shows for a new device (typed, or after the # of the address a
// QR code opens), so the owner's password never has to be typed on a child's device. The code is
// traded for a token that device will post with, which stays in this page's memory only, and on
// screen with its own Copy, for the installer asking for it on the same machine. It is one device's:
// the code gives another each time, until the first post from any of them. A token itself opens the
// page too.
import { appLink, kindFor, NEXT, setupCode } from "./setup.js";

const CLIENT = { "X-Xrn-Client": "xrnmoni" };
const $app = document.getElementById("app");

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid);
  return el;
}

try {
  document.documentElement.dataset.theme = JSON.parse(localStorage.getItem("xrnmoni.theme")) === "light" ? "light" : "dark";
} catch {
  // no storage: the dark theme
}

function size(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// The address the agents and the phone app post to: this page's folder.
function hubAddress() {
  return new URL(".", document.baseURI).href.replace(/\/$/, "");
}

function copyButton(text) {
  const button = h("button", {
    type: "button", text: "Copy",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "Copied";
      } catch {
        button.textContent = "—";
      }
    },
  });
  return button;
}

function copyRow(label, text) {
  return h("section", { class: "card hub" }, h("div", { class: "k", text: label }), h("code", { class: "secret", text }), copyButton(text));
}

function fileRow(f, extra, next) {
  return h("div", { class: "file" },
    h("div", { class: "head" }, h("span", { class: "kind", text: f.kind }), h("span", { class: "size", text: size(f.size) })),
    h("div", { class: "name", text: f.name }),
    h("code", { class: "sum", text: f.sha256, title: "SHA-256" }),
    h("div", { class: "steps" }, h("a", { class: "button", href: f.href, download: f.name, text: "Download" }), extra),
    next ? h("ol", { class: "next" }, next.map((text) => h("li", { text }))) : null);
}

function show(files, token, device) {
  const hub = hubAddress();
  const kind = kindFor(navigator.userAgent);
  const mine = files.find((f) => f.kind === kind);
  const others = files.filter((f) => f !== mine);
  const fill = mine && kind === "Android" && token ? h("a", { class: "button", href: appLink(hub, token), text: "Open in app" }) : null;
  const rest = others.length ? h("section", { class: "card files" }, others.map((f) => fileRow(f))) : null;
  $app.replaceChildren(h("main", { class: "get" }, [
    h("header", { class: "gethead" }, h("img", { class: "tile", src: "icon.svg", alt: "xrnmoni" }), h("h1", { text: device || "Get" })),
    mine ? h("section", { class: "card files" }, fileRow(mine, fill, token && NEXT[kind])) : null,
    copyRow("Hub", hub),
    token ? copyRow("Token · one device", token) : null,
    mine && rest ? h("details", { class: "others" }, h("summary", { text: "Other devices" }), rest) : rest,
    files.length ? null : h("section", { class: "card files" }, h("div", { class: "none", text: "No downloads" })),
  ]));
}

function askCode(message = "", given = "") {
  const msg = h("div", { class: "msg", text: message });
  const code = h("input", { class: "code", name: "code", type: "text", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "Code", required: true });
  code.value = given;
  const button = h("button", { class: "primary", type: "submit", text: "Show" });
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      button.disabled = true;
      await open(code.value.trim(), msg);
      button.disabled = false;
    },
  }, h("img", { class: "tile", src: "icon.svg", alt: "xrnmoni" }), code, button, msg,
  h("a", { class: "alt", href: "./", text: "Sign in" }));
  $app.replaceChildren(h("div", { class: "signin" }, form));
  code.focus();
}

// A lockout says the minutes left that the hub gives, as the dashboard's sign-in does.
function refusal(res, wrong) {
  if (res.status === 429) return `Too many tries · ${Math.max(1, Math.ceil((Number(res.headers.get("Retry-After")) || 900) / 60))} min`;
  if (res.status === 410) return "Code already used";
  return res.status === 401 ? wrong : `Error ${res.status}`;
}

// Opens the page with what was typed: a setup code, traded for its token first, or a token.
async function open(typed, msg) {
  const code = setupCode(typed);
  if (!code) return load(typed, msg);
  let res;
  try {
    res = await fetch("api/setup", { method: "POST", credentials: "same-origin", headers: { ...CLIENT, Authorization: `Code ${code}` } });
  } catch {
    msg.textContent = "Server unreachable";
    return;
  }
  if (!res.ok) {
    msg.textContent = refusal(res, "Code wrong or expired");
    return;
  }
  const { token, device } = await res.json();
  return load(token, msg, device);
}

async function load(token, msg, device) {
  let res;
  try {
    res = await fetch("api/downloads", {
      credentials: "same-origin",
      headers: token ? { ...CLIENT, Authorization: `Bearer ${token}` } : CLIENT,
    });
  } catch {
    if (msg) msg.textContent = "Server unreachable";
    else $app.replaceChildren(h("div", { class: "error", text: "Server unreachable" }));
    return;
  }
  if (res.ok) return show((await res.json()).files, token, device);
  const said = refusal(res, token ? "Code wrong or expired" : "");
  if (msg) msg.textContent = said;
  else askCode(said);
}

// The dashboard's QR code and link bring the code after the #, which no server is sent; it leaves the
// address at once, so the browser's history doesn't keep it.
const given = setupCode(location.hash.slice(1));
if (given) {
  history.replaceState(null, "", location.pathname + location.search);
  askCode("", `${given.slice(0, 4)}-${given.slice(4)}`); // there to try again, should this not reach the hub
  open(given, document.querySelector(".msg"));
} else {
  load("", null);
}
