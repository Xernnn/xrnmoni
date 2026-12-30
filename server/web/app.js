// The dashboard: each device's day, the week, the category rules, and the devices' tokens.
//
// Everything shown comes from agents, and window and page titles are chosen by whatever app or
// website was open, so text only ever goes in through textContent, never as HTML.
import { coverageCell } from "./coverage.js";
import { dayBounds, hourMarks, parseKey, shiftKey, spanKeys, today, weekBounds, weekDays } from "./dates.js";
import { ONLINE_S, clockJump, nowState, online as heard, problems, update } from "./live.js";
import { role } from "./people.js";
import { qr } from "./qr.js";
import { missingStarter } from "./starter.js";
import { barParts, formatTarget, parseDuration, targetRows } from "./targets.js";

const CLIENT = { "X-Xrn-Client": "xrnmoni" };
const AWAY = { idle: "Idle", locked: "Locked", sleep: "Asleep" };
// Time the device didn't account for: its agent wasn't recording, or nothing came at all.
const GAPS = { stopped: "Not recording", nodata: "No data" };
const KNOWN = new Set(["app", "web", "idle", "locked", "sleep", "stopped"]);
const MARKS = { boot: "Start", shutdown: "Stop", clock: "Clock" };
// These pages hold what is being typed or shown only once (a setup code), so nothing redraws them but
// opening them: a network blip, midnight or a save beside it used to wipe an unsaved rule or a code.
const KEPT = new Set(["rules", "devices", "people"]);
const SLOTS = 8;
const SHOWN = 8;

const $app = document.getElementById("app");
const $tip = document.getElementById("tip");

let state = readHash();
let devices = [];
let isOwner = false; // the signed-in person is the owner (may manage devices and monitors)
let skew = 0; // the server's clock minus this one, in seconds
let seq = 0;
let signedIn = false;
let watching = false;
let renderCount = 0;
let refreshTimer = 0;
let $header = null;
let $main = null;
let $sheet = null;
const opened = new Set(); // the lists opened with their +N, until another view is
let failed = false; // the view on screen is only an error
let downSince = 0; // when the hub stopped answering (this clock, seconds); 0 while it answers

class Unauthorized extends Error {}

// ---- small helpers -----------------------------------------------------------------------------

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

const local = {
  get(key) {
    try {
      return JSON.parse(localStorage.getItem(key));
    } catch {
      return null;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // private window: nothing is remembered
    }
  },
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const nowS = () => Date.now() / 1000 + skew;

function dur(s) {
  s = Math.round(s || 0);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function hours(s) {
  if (s < 3600) return dur(s);
  const h = s / 3600;
  return `${Number.isInteger(h) || h >= 10 ? Math.round(h) : h.toFixed(1)}h`;
}

// 24-hour, as the timeline's hours are.
function clock(ts) {
  return ts == null ? "—" : new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

function icon(...paths) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  for (const [d, filled] of paths) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    if (filled) path.setAttribute("class", "fill");
    svg.append(path);
  }
  return svg;
}

function ago(s) {
  s = Math.max(0, s);
  if (s < 60) return `${Math.round(s)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

function dayLabel(key, opts = { weekday: "short", day: "numeric", month: "short" }) {
  return parseKey(key).toLocaleDateString([], opts);
}

function sum(rows) {
  return rows.reduce((a, r) => a + r[1], 0);
}

// Rows of [name, seconds, ...] from several devices, added up by name.
function merge(lists) {
  const by = new Map();
  for (const rows of lists) {
    for (const [name, secs, ...rest] of rows) {
      const cur = by.get(name);
      if (cur) cur[1] += secs;
      else by.set(name, [name, secs, ...rest]);
    }
  }
  return [...by.values()].sort((a, b) => b[1] - a[1]);
}

// A colour stays with its app (or device, or category) from one day and view to the next, while
// there are slots: the names on screen keep theirs, and a new one takes a free one.
function colours(kind, names) {
  const key = `xrnmoni.colours.${kind}`;
  const kept = local.get(key) || {};
  const out = new Map();
  const used = new Set();
  const top = names.slice(0, SLOTS);
  for (const n of top) {
    const slot = kept[n];
    if (slot && !used.has(slot)) {
      out.set(n, slot);
      used.add(slot);
    }
  }
  for (const n of top) {
    if (out.has(n)) continue;
    let slot = 1;
    while (used.has(slot)) slot += 1;
    out.set(n, slot);
    used.add(slot);
    delete kept[n];
    kept[n] = slot;
  }
  const names64 = Object.keys(kept);
  for (const n of names64.slice(0, Math.max(0, names64.length - 64))) delete kept[n];
  local.set(key, kept);
  return new Map([...out].map(([n, slot]) => [n, `var(--c${slot})`]));
}

// ---- the server --------------------------------------------------------------------------------

// The hub stopped answering (the network, or the proxy saying it's gone): said above every view,
// with since when, until something answers again. A live redraw that fails keeps what's on screen,
// and the dots and "now" ran on as if nothing had happened.
const $banner = h("div", { class: "banner", role: "status", hidden: true });

function hubAnswered(answered) {
  if (answered) {
    if (!downSince) return;
    downSince = 0;
    $banner.hidden = true;
    refreshSoon();
    return;
  }
  if (!downSince) downSince = Date.now() / 1000;
  $banner.textContent = `Hub not answering since ${clock(downSince)}`;
  $banner.hidden = false;
}

async function api(path, opts = {}) {
  let res;
  try {
    res = await fetch(path, { credentials: "same-origin", ...opts, headers: { ...CLIENT, ...(opts.headers || {}) } });
  } catch (e) {
    hubAnswered(false);
    throw e;
  }
  hubAnswered(res.status !== 502 && res.status !== 504);
  if (res.status === 401) {
    showSignIn();
    throw new Unauthorized();
  }
  if (!res.ok && res.status !== 304) throw new Error(String(res.status));
  return res;
}

const getJSON = async (path) => (await api(path)).json();

// What only the owner is given; null for a monitor.
const ownerJSON = (path) => getJSON(path).catch((e) => {
  if (e.message === "403") return null;
  throw e;
});

function deviceParam(device = state.device) {
  return device ? `&device=${encodeURIComponent(device)}` : "";
}

async function loadDevices() {
  const doc = await getJSON("api/devices");
  devices = doc.devices;
  isOwner = !!doc.owner;
  skew = doc.now - Date.now() / 1000;
  if (!seq) seq = doc.seq;
  return devices;
}

// The daily targets. A hub that can't read them still shows the day, without them.
async function loadTargets() {
  try {
    return (await getJSON("api/targets")).targets;
  } catch (e) {
    if (e instanceof Unauthorized) throw e;
    return [];
  }
}

// ---- where we are ------------------------------------------------------------------------------

function readHash() {
  const p = new URLSearchParams(location.hash.slice(1));
  const view = ["day", "week", "rules", "devices", "people"].includes(p.get("v")) ? p.get("v") : "day";
  const date = parseKey(p.get("d")) ? p.get("d") : today();
  return { view, date, device: p.get("dev") || "", colour: p.get("c") === "cat" ? "cat" : "app" };
}

function hashOf(next) {
  const p = new URLSearchParams();
  if (next.view !== "day") p.set("v", next.view);
  if (next.date !== today()) p.set("d", next.date); // without one it follows today past midnight
  if (next.device) p.set("dev", next.device);
  if (next.colour === "cat") p.set("c", "cat");
  return p.toString();
}

function go(change) {
  const hash = hashOf({ ...state, ...change });
  if (hash !== location.hash.slice(1)) location.hash = hash;
  else if (failed || !KEPT.has(state.view)) render();
}

// The address may still name a device that was removed since: it's every device's again.
function leaveRemoved() {
  if (!state.device || devices.some((d) => d.device === state.device)) return;
  state.device = "";
  history.replaceState(null, "", `#${hashOf(state)}`);
}

window.addEventListener("hashchange", () => {
  state = readHash();
  render();
});

function range() {
  if (state.view === "week") {
    const b = weekBounds(state.date);
    return [b[0], b[7]];
  }
  return dayBounds(state.date);
}

function showsNow() {
  if (state.view === "day") return state.date === today();
  if (state.view === "week") return weekDays(state.date).includes(today());
  return false;
}

// ---- sign-in -----------------------------------------------------------------------------------

function showSignIn(message = "") {
  signedIn = false;
  closeSheet();
  const msg = h("div", { class: "msg", text: message });
  const user = h("input", { name: "username", autocomplete: "username", placeholder: "Name", required: true });
  const pass = h("input", { name: "password", type: "password", autocomplete: "current-password", placeholder: "Password", required: true });
  const button = h("button", { class: "primary", type: "submit", text: "Sign in" });
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      button.disabled = true;
      msg.textContent = "";
      try {
        const bytes = new TextEncoder().encode(`${user.value}:${pass.value}`);
        const res = await fetch("api/session", {
          method: "POST",
          credentials: "same-origin",
          headers: { ...CLIENT, Authorization: `Basic ${btoa(String.fromCharCode(...bytes))}` },
        });
        if (res.ok) return start();
        msg.textContent = res.status === 429 ? waitText(res)
          : { 401: "Wrong name or password", 403: "No access" }[res.status] || `Error ${res.status}`;
      } catch {
        msg.textContent = "Server unreachable";
      } finally {
        button.disabled = false;
      }
    },
  }, h("img", { class: "tile", src: "icon.svg", alt: "xrnmoni" }), user, pass, button, msg);
  $app.replaceChildren(h("div", { class: "signin" }, form));
  user.focus();
}

// A 429's Retry-After, as the minutes left before this name may try again.
function waitText(res) {
  const s = Number(res.headers.get("Retry-After")) || 900;
  return `Too many tries · ${Math.max(1, Math.ceil(s / 60))} min`;
}

async function signOut() {
  const del = await fetch("api/session", { method: "DELETE", credentials: "same-origin", headers: CLIENT }).catch(() => null);
  if (del && del.ok) return showSignIn();
  $banner.textContent = `Not signed out · ${del ? `Error ${del.status}` : "Server unreachable"}`; // the cookie still works
  $banner.hidden = false;
  setTimeout(() => (downSince ? hubAnswered(false) : ($banner.hidden = true)), 4000);
}

// ---- the frame ---------------------------------------------------------------------------------

function applyTheme() {
  document.documentElement.dataset.theme = local.get("xrnmoni.theme") === "light" ? "light" : "dark";
}

function segmented(options, current, pick) {
  return h("div", { class: "seg-ctl", role: "group" },
    options.map(([value, label]) => h("button", {
      type: "button", "aria-pressed": String(value === current), text: label, onclick: () => pick(value),
    })));
}

function header() {
  const date = h("input", {
    type: "date", value: state.date, max: today(), "aria-label": "Date",
    onchange: (e) => parseKey(e.target.value) && go({ date: e.target.value }),
  });
  const step = state.view === "week" ? 7 : 1;
  const plain = KEPT.has(state.view); // no dates, device picker or CSV
  const dates = plain ? null : h("div", { class: "dates" },
    h("button", { class: "icon-btn", type: "button", "aria-label": "Earlier", text: "‹", onclick: () => go({ date: shiftKey(state.date, -step) }) }),
    date,
    h("button", {
      class: "icon-btn", type: "button", "aria-label": "Later", text: "›",
      disabled: state.date >= today(),
      onclick: () => {
        const next = shiftKey(state.date, step);
        go({ date: next > today() ? today() : next });
      },
    }),
    h("button", { type: "button", text: "Today", disabled: state.date === today(), onclick: () => go({ date: today() }) }));
  const picker = h("select", { "aria-label": "Device", onchange: (e) => go({ device: e.target.value }) },
    h("option", { value: "", text: "All devices" }),
    devices.map((d) => h("option", { value: d.device, text: d.device, selected: d.device === state.device })));
  const el = h("header", { class: "bar" },
    h("div", { class: "left" },
      h("img", { class: "tile", src: "icon.svg", alt: "xrnmoni" }),
      segmented([["day", "Day"], ["week", "Week"], ["rules", "Rules"],
        ...(isOwner ? [["devices", "Devices"], ["people", "People"]] : [])], state.view,
        (view) => go({ view }))),
    plain ? null : h("div", { class: "filters" },
      dates, picker, segmented([["app", "Apps"], ["cat", "Categories"]], state.colour, (colour) => go({ colour }))),
    h("div", { class: "right" },
      plain ? null : h("button", { type: "button", text: "CSV", onclick: (e) => exportCsv(e.currentTarget) }),
      h("button", {
        class: "icon-btn", type: "button", "aria-label": "Theme", title: "Theme",
        onclick: () => {
          local.set("xrnmoni.theme", document.documentElement.dataset.theme === "light" ? "dark" : "light");
          applyTheme();
        },
      }, icon(["M8 2.5a5.5 5.5 0 1 0 0 11a5.5 5.5 0 1 0 0-11z"], ["M8 2.5a5.5 5.5 0 0 0 0 11z", true])),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Sign out", title: "Sign out", onclick: signOut },
        icon(["M6.5 2.5H3.5v11h3"], ["M10 5l3 3-3 3"], ["M13 8H6.5"]))));
  el.dataset.devices = devices.map((d) => d.device).join("\n");
  return el;
}

// [live]: new data for the same view, drawn over the old without a flash.
async function render(live = false) {
  if (!signedIn || (live && KEPT.has(state.view) && !failed)) return;
  const mine = ++renderCount;
  leaveRemoved();
  if (!live || !$main) {
    opened.clear();
    $main = h("main", { class: "loading" });
    $header = header();
    $app.replaceChildren($header, $banner, $main);
    if ($sheet) $app.append($sheet);
  }
  let error = false;
  let body;
  try {
    body = await { day: dayView, week: weekView, rules: rulesView, devices: devicesView, people: peopleView }[state.view]();
  } catch (e) {
    if (e instanceof Unauthorized) return;
    if (live) return; // keep what's on screen; the next change tries again
    error = true;
    body = h("div", { class: "error", text: e.message === "503" ? "Storage unreadable" : "Server unreachable" });
  }
  if (mine !== renderCount) return;
  failed = error;
  if (devices.map((d) => d.device).join("\n") !== $header.dataset.devices) { // its picker names them
    const now = header();
    $header.replaceWith(now);
    $header = now;
  }
  $main.classList.remove("loading");
  // A view leaves out a part with null, which replaceChildren would write on the page as "null".
  $main.replaceChildren(...[body].flat().filter((el) => el != null && el !== false));
}

function refreshSoon() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => document.hidden || render(true), 1500);
}

// ---- the day -----------------------------------------------------------------------------------

function fig(label, value, colour) {
  return h("div", { class: "fig" },
    h("div", { class: "k" }, colour ? swatch(colour) : null, label),
    h("div", { class: "v", text: value }));
}

function swatch(colour) {
  const el = h("span", { class: "sw" });
  el.style.background = colour;
  return el;
}

function bar(fraction, colour) {
  const fill = h("div");
  fill.style.width = `${Math.max(1, Math.min(100, fraction * 100))}%`;
  fill.style.background = colour;
  return h("div", { class: "b" }, fill);
}

function online(info) {
  return heard(info, nowS());
}

// "21:02", or "Sat 21:02" for a moment before today.
function when(ts) {
  const d = new Date(ts * 1000);
  return d.toDateString() === new Date().toDateString() ? clock(ts) : `${d.toLocaleDateString([], { weekday: "short" })} ${clock(ts)}`;
}

function nowText(info) {
  if (info && info.silent) return `Not heard from since ${when(info.silent.since)}`;
  const n = nowState(info, nowS());
  if (!n) return info && info.rest ? `${info.rest.type === "off" ? "Off" : "Asleep"} since ${when(info.rest.since)}` : "";
  if (n.type in AWAY) return AWAY[n.type];
  if (n.type in GAPS) return GAPS[n.type];
  const what = n.type === "app" ? n.app : n.domain;
  const detail = n.domain && n.type === "app" ? n.domain : n.page || n.title;
  return [what, detail].filter(Boolean).join(" · ");
}

function ageSpan(info) {
  const el = h("span", { class: "age" });
  if (info) {
    el.dataset.seen = String(info.last_seen);
    el.textContent = ago(nowS() - info.last_seen);
  }
  return el;
}

function topNames(lists) {
  return merge(lists).filter((r) => r[0]).map((r) => r[0]);
}

async function dayView() {
  const [since, until] = dayBounds(state.date);
  const [day, targets] = await Promise.all([getJSON(`api/day?since=${since}&until=${until}${deviceParam()}`), loadTargets(), loadDevices()]);
  // A target is for the child's day on every device, so one device's card still needs the others'.
  const every = targets.length && state.device ? await getJSON(`api/day?since=${since}&until=${until}&timeline=0`) : day;
  const shown = day.devices.filter((d) => d.active || d.segments.length || (d.gaps && d.gaps.length));
  const isToday = state.date === today();
  const quiet = isToday ? day.devices.filter((d) => !shown.includes(d)).map((d) => quietCard(d)) : [];
  if (!shown.length) {
    // Nothing has ever posted: the owner's next step is a device, not another day.
    const start = isOwner && !devices.length ? h("div", { class: "start" }, h("a", { class: "button", href: "#v=devices", text: "Add a device" })) : null;
    return [h("div", { class: "empty", text: "No data" }), start, ...quiet];
  }
  const ctx = {
    since, until,
    isToday,
    apps: colours("app", topNames(shown.map((d) => d.apps))),
    cats: colours("cat", topNames(shown.map((d) => d.categories))),
    targets,
    allCats: every.categories,
  };
  const hero = h("section", { class: "hero" },
    h("div", { class: "v", text: dur(day.active) }),
    h("div", { class: "k", text: "Active" }),
    shown.length > 1 ? h("div", { class: "per" }, shown.map((d) => h("span", {}, `${d.device} `, h("b", { text: dur(d.active) })))) : null);
  return [hero, ...shown.map((d) => deviceCard(d, ctx)), ...quiet];
}

function deviceHead(d, isToday) {
  const info = devices.find((x) => x.device === d.device);
  const silent = isToday && info && info.silent;
  const head = h("div", { class: "dev-head" },
    h("span", { class: `dot${silent ? " warn" : online(info) ? " on" : ""}`, "data-device": d.device }),
    h("span", { class: "name", text: d.device }),
    h("span", { class: "os", text: d.os || "" }),
    h("span", { class: `now${silent ? " warn" : ""}`, text: isToday ? nowText(info) : "" }),
    isToday ? ageSpan(info) : null);
  const issues = isToday ? problems(info) : [];
  return issues.length ? [head, h("div", { class: "chips" }, issues.map((t) => h("span", { class: "chip warn", text: t })))] : head;
}

// A device with nothing today: where it is, and when it was last heard from.
function quietCard(d) {
  return h("section", { class: "card quiet" }, deviceHead(d, true));
}

function deviceCard(d, ctx) {
  const head = deviceHead(d, ctx.isToday);
  const figs = h("div", { class: "figs" }, fig("Active", dur(d.active)));
  if (d.sittings) {
    // How many times someone sat down at it, and the longest of those, start to end.
    const [a, b] = d.longest;
    const longest = fig("Longest", dur(b - a));
    longest.title = `${clock(a)}–${clock(b)}`;
    figs.append(fig("Sittings", String(d.sittings)), longest);
  }
  for (const [type, label] of Object.entries(AWAY)) {
    if (d.totals[type]) figs.append(fig(label, dur(d.totals[type]), `var(--${type})`));
  }
  if (d.totals.stopped) figs.append(fig(GAPS.stopped, dur(d.totals.stopped), "var(--stopped)"));
  if (d.nodata) figs.append(fig(GAPS.nodata, dur(d.nodata), "var(--nodata)"));
  for (const [type, secs] of Object.entries(d.totals)) {
    if (!KNOWN.has(type)) figs.append(fig(type, dur(secs)));
  }
  figs.append(fig("First", clock(d.first)), fig("Last", clock(d.last)));
  const jump = clockJump(d.marks);
  if (jump) figs.append(fig("Clock", jump, "var(--warn)"));
  const scope = { ...ctx, device: d.device };
  return h("section", { class: "card" }, head, figs, timeline(d, scope), targetBlock(d, scope),
    h("div", { class: "cols" },
      list("Apps", d.apps, "app", scope),
      list("Sites", d.sites, "site", scope)),
    categoryBlock(d.categories, scope));
}

function segmentColour(seg, ctx) {
  if (seg[2] in AWAY || seg[2] in GAPS) return `var(--${seg[2]})`;
  if (state.colour === "cat") return (seg[4] && ctx.cats.get(seg[4])) || "var(--other)";
  return ctx.apps.get(seg[3]) || "var(--other)";
}

function timeline(d, ctx) {
  const span = ctx.until - ctx.since;
  const pct = (t) => ((t - ctx.since) / span) * 100;
  const place = (el, a, b) => {
    el.style.left = `${pct(a)}%`;
    el.style.width = `${Math.max(pct(b) - pct(a), 0.06)}%`;
    return el;
  };
  const track = h("div", { class: "track" });
  // The stretches no event covers sit among the rest, so the pointer finds them too.
  const segments = [...d.segments, ...(d.gaps || []).map(([a, b]) => [a, b, "nodata", "", null])].sort((a, b) => a[0] - b[0]);
  for (const seg of segments) {
    const el = place(h("div", { class: seg[2] in GAPS ? `gap ${seg[2]}` : null }), seg[0], seg[1]);
    if (!(seg[2] in GAPS)) el.style.background = segmentColour(seg, ctx);
    track.append(el);
  }
  for (const [t, kind] of d.marks) {
    const el = h("div", { class: kind === "clock" ? "mark clock" : "mark" });
    el.style.left = `${pct(t)}%`;
    track.append(el);
  }
  const web = h("div", { class: "webtrack" });
  for (const w of d.web) {
    const el = place(h("div"), w[0], w[1]);
    el.style.background = state.colour === "cat" && w[3] ? ctx.cats.get(w[3]) || "var(--other)" : "var(--web)";
    web.append(el);
  }
  const ticks = h("div", { class: "ticks" });
  for (const [hour, t] of hourMarks(state.date, 3)) {
    const el = h("span", { class: hour % 6 ? "minor" : null, text: String(hour).padStart(2, "0") });
    el.style.left = `${pct(t)}%`;
    ticks.append(el);
  }
  const box = h("div", { class: "timeline" }, track, web, ticks);
  if (ctx.isToday) {
    const line = h("div", { class: "nowline" });
    line.style.left = `${Math.min(100, pct(nowS()))}%`;
    box.append(line);
  }
  // The pointer finds the stretch under it, however thin: a two-second window is still there.
  const find = (e) => {
    const onWeb = e.target === web || e.target.parentElement === web;
    const rect = track.getBoundingClientRect();
    const t = ctx.since + ((e.clientX - rect.left) / rect.width) * span;
    const slack = (4 / rect.width) * span;
    const list = onWeb ? d.web : segments;
    let best = null;
    let gap = slack;
    for (const s of list) {
      const off = t < s[0] ? s[0] - t : t > s[1] ? t - s[1] : 0;
      if (off <= gap) {
        best = s;
        gap = off;
        if (!off) break;
      }
    }
    if (!best && !onWeb) {
      const mark = d.marks.find(([m]) => Math.abs(m - t) <= slack);
      if (mark) return { mark };
    }
    return best && { seg: best, web: onWeb };
  };
  const tipFor = (hit) => {
    if (hit.mark) return [[clock(hit.mark[0]), MARKS[hit.mark[1]] || hit.mark[1]], hit.mark[2] ? [null, hit.mark[2]] : null];
    const s = hit.seg;
    if (s[2] in GAPS) return [[dur(s[1] - s[0]), `${clock(s[0])}–${clock(s[1])}`], [null, GAPS[s[2]]], s[3] ? [null, s[3]] : null];
    const label = hit.web ? s[2] : s[2] in AWAY ? AWAY[s[2]] : s[3];
    const cat = hit.web ? s[3] : s[4];
    return [[dur(s[1] - s[0]), `${clock(s[0])}–${clock(s[1])}`], [null, label], cat ? [null, cat] : null];
  };
  box.addEventListener("pointermove", (e) => {
    const hit = find(e);
    if (hit) showTip(e, tipFor(hit));
    else hideTip();
  });
  box.addEventListener("pointerleave", hideTip);
  box.addEventListener("click", (e) => {
    const hit = find(e);
    if (!hit || hit.mark) return;
    const s = hit.seg;
    if (hit.web) openDetail("site", s[2], ctx.device, [ctx.since, ctx.until]);
    else if (s[2] === "app") openDetail("app", s[3], ctx.device, [ctx.since, ctx.until]);
    else if (s[2] === "web") openDetail("site", s[3], ctx.device, [ctx.since, ctx.until]);
  });
  return box;
}

function list(title, rows, kind, ctx) {
  const box = h("div", { class: "list" }, h("h3", { text: title }));
  if (!rows.length) {
    box.append(h("div", { class: "none", text: "—" }));
    return box;
  }
  const max = rows[0][1] || 1;
  const colourOf = ([name, , cat]) => {
    if (state.colour === "cat") return (cat && ctx.cats.get(cat)) || "var(--other)";
    return kind === "app" ? ctx.apps.get(name) || "var(--other)" : "var(--web)";
  };
  const swatchOf = (r) => (kind === "site" && state.colour !== "cat" ? swatch("transparent") : swatch(colourOf(r)));
  const draw = (some) => some.map((r) => h("button", {
    class: "row", type: "button", title: r[0],
    onclick: () => openDetail(kind, r[0], ctx.device, [ctx.since, ctx.until]),
  }, swatchOf(r), h("span", { class: "n", text: r[0] }), bar(r[1] / max, colourOf(r)), h("span", { class: "d", text: dur(r[1]) })));
  const key = `${ctx.device}\n${title}`;
  const shown = opened.has(key) ? rows.length : SHOWN;
  box.append(...draw(rows.slice(0, shown)));
  if (rows.length > shown) {
    const more = h("button", {
      class: "more", type: "button", text: `+${rows.length - SHOWN}`,
      onclick: () => {
        opened.add(key);
        more.replaceWith(...draw(rows.slice(SHOWN)));
      },
    });
    box.append(more);
  }
  return box;
}

// Each target against the child's time in its category today: this device's part solid, the other
// devices' lighter, the target a line; amber once past it.
function targetBlock(d, ctx) {
  const rows = targetRows(ctx.targets, d.categories, ctx.allCats, state.date);
  if (!rows.length) return null;
  return h("div", { class: "block" }, h("h3", { text: "Targets" }), rows.map((r) => {
    const p = barParts(r);
    const colour = r.over ? "var(--warn)" : ctx.cats.get(r.category) || "var(--other)";
    const mine = h("div", { class: "mine" });
    mine.style.width = `${p.mine}%`;
    const rest = h("div", { class: "rest" });
    rest.style.left = `${p.mine}%`;
    rest.style.width = `${p.total - p.mine}%`;
    mine.style.background = rest.style.background = colour;
    const line = h("div", { class: "line" });
    line.style.left = `${p.line}%`;
    return h("button", {
      class: `row target${r.over ? " over" : ""}`, type: "button",
      onclick: () => openDetail("category", r.category, ctx.device, [ctx.since, ctx.until]),
    }, swatch(colour), h("span", { class: "n", text: r.category }), h("div", { class: "tb" }, mine, rest, line),
    h("span", { class: "d", text: `${r.total ? dur(r.total) : "0m"} / ${formatTarget(r.target)}` }));
  }));
}

function categoryBlock(cats, ctx) {
  if (!cats.some(([c]) => c)) return null;
  const total = sum(cats) || 1;
  const colourOf = (c) => (c && ctx.cats.get(c)) || "var(--other)";
  const split = h("div", { class: "split", role: "img", "aria-label": cats.map(([c, s]) => `${c || "Other"} ${dur(s)}`).join(", ") });
  for (const [c, s] of cats) {
    const part = h("div");
    part.style.flex = `${s} 0 0`;
    part.style.background = colourOf(c);
    split.append(part);
  }
  const rows = cats.map(([c, s]) => h("button", {
    class: "row cat", type: "button",
    onclick: () => openDetail("category", c, ctx.device, [ctx.since, ctx.until]),
  }, swatch(colourOf(c)), h("span", { class: "n", text: c || "Other" }),
  h("span", { class: "p", text: `${Math.round((100 * s) / total)}%` }), h("span", { class: "d", text: dur(s) })));
  return h("div", { class: "block" }, h("h3", { text: "Categories" }), split, rows);
}

// ---- details -----------------------------------------------------------------------------------

function closeSheet() {
  if ($sheet) $sheet.remove();
  $sheet = null;
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeSheet();
});

// What a failed request says, in a word or two.
function failure(e) {
  if (e instanceof TypeError || e.message === "502" || e.message === "504") return "Server unreachable";
  return e.message === "503" ? "Storage unreadable" : `Error ${e.message}`;
}

async function openDetail(kind, name, device, span) {
  const [since, until] = span || range();
  let doc;
  try {
    doc = await getJSON(`api/detail?since=${since}&until=${until}&${kind}=${encodeURIComponent(name)}${deviceParam(device)}`);
  } catch (e) {
    if (e instanceof Unauthorized) return;
    doc = { error: failure(e), rows: [], total: 0 };
  }
  const max = doc.rows.length ? doc.rows[0][2] : 1;
  const rows = doc.rows.map(([text, extra, secs]) => {
    const parts = [h("span", { class: "n", text: text || "—" }), h("span", { class: "d", text: dur(secs) })];
    if (kind === "site" && extra) parts.push(h("span", { class: "u", text: extra, title: extra }));
    if (kind === "category") parts.push(h("span", { class: "u", text: extra === "site" ? "Site" : "App" }));
    parts.push(bar(secs / (max || 1), "var(--c1)"));
    return kind === "category"
      ? h("button", { class: "drow", type: "button", onclick: () => openDetail(extra, text, device, span) }, parts)
      : h("div", { class: "drow" }, parts);
  });
  closeSheet();
  const label = { app: "App", site: "Site", category: "Category" }[kind];
  // The days its figures are from: a week's app was labelled with the day picked in it.
  const [first, last] = spanKeys(since, until);
  const short = { day: "numeric", month: "short" };
  const days = first === last ? dayLabel(first) : `${dayLabel(first, short)} – ${dayLabel(last, short)}`;
  $sheet = h("aside", { class: "sheet", "aria-label": name || "Other" },
    h("div", { class: "sheet-head" },
      h("div", { class: "t" },
        h("div", { class: "k", text: [label, device || "All devices", days].join(" · ") }),
        h("div", { class: "name", text: name || "Other" }),
        doc.error ? null : h("div", { class: "v", text: dur(doc.total) })),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Close", text: "×", onclick: closeSheet })),
    doc.error ? h("div", { class: "error", text: doc.error }) : rows.length ? rows : h("div", { class: "none", text: "—" }));
  $app.append($sheet);
}

// ---- the week ----------------------------------------------------------------------------------

function niceStep(maxS) {
  for (const step of [1800, 3600, 7200, 10800, 14400, 21600, 28800]) if (maxS / step <= 4) return step;
  return 43200;
}

async function weekView() {
  const bounds = weekBounds(state.date);
  const keys = weekDays(state.date);
  const [days, week] = await Promise.all([
    getJSON(`api/days?bounds=${bounds.join(",")}${deviceParam()}`),
    getJSON(`api/day?since=${bounds[0]}&until=${bounds[7]}&timeline=0${deviceParam()}`),
    loadDevices(),
  ]);
  const byCat = state.colour === "cat";
  // Each day's parts: per device, or per category over every device shown (one on two at once counted once).
  const parts = days.days.map((day) => {
    if (!byCat) return Object.entries(day.devices).map(([name, d]) => [name, d.active]);
    return day.categories;
  });
  const totals = merge(parts);
  const names = totals.map((r) => r[0]);
  const palette = byCat ? colours("cat", names.filter(Boolean)) : colours("device", names);
  const colourOf = (n) => palette.get(n) || "var(--other)";
  const labelOf = (n) => (byCat ? n || "Other" : n);
  const order = new Map(names.map((n, i) => [n, i]));
  // The child's time each day, an hour on two devices at once counted once: the column is that high,
  // and its parts share it out.
  const dayTotal = days.days.map((day) => day.active);
  const max = Math.max(3600, ...dayTotal);
  const step = niceStep(max);
  const top = Math.ceil(max / step) * step;

  const plot = h("div", { class: "plot" });
  const yaxis = h("div", { class: "yaxis" });
  for (let v = step; v <= top; v += step) {
    const line = h("div", { class: "grid" });
    line.style.bottom = `${(100 * v) / top}%`;
    plot.append(line);
    const tick = h("span", { text: hours(v) });
    tick.style.bottom = `${(100 * v) / top}%`;
    yaxis.append(tick);
  }
  keys.forEach((key, i) => {
    const stack = h("div", { class: "stack" });
    stack.style.height = `${(100 * dayTotal[i]) / top}%`;
    const sorted = [...parts[i]].filter(([, s]) => s > 0).sort((a, b) => order.get(a[0]) - order.get(b[0]));
    for (const [n, s] of sorted) {
      const seg = h("div");
      seg.style.flex = `${s} 0 0`;
      seg.style.background = colourOf(n);
      seg.addEventListener("pointermove", (e) => showTip(e, [[dur(s), labelOf(n)], [null, dayLabel(key)]]));
      seg.addEventListener("pointerleave", hideTip);
      stack.append(seg);
    }
    const col = h("div", {
      class: "daycol", role: "button", tabindex: "0", "aria-label": `${dayLabel(key)} ${dur(dayTotal[i])}`,
      onclick: () => go({ view: "day", date: key }),
      onkeydown: (e) => (e.key === "Enter" || e.key === " ") && go({ view: "day", date: key }),
    }, dayTotal[i] ? h("div", { class: "cap", text: hours(dayTotal[i]) }) : null, stack);
    plot.append(col);
  });
  const xlabels = h("div", { class: "xlabels" }, h("span"),
    keys.map((key) => h("span", { class: key === today() ? "today" : null, text: dayLabel(key, { weekday: "short", day: "numeric" }) })));
  const keyRow = h("div", { class: "keys" }, totals.filter(([, s]) => s > 0).map(([n, s]) =>
    h("span", {}, swatch(colourOf(n)), labelOf(n), h("b", { text: dur(s) }))));

  const cols = byCat ? names : Object.keys(Object.assign({}, ...days.days.map((d) => d.devices))).sort();
  const cellOf = (i, n) => {
    const hit = parts[i].find(([m]) => m === n);
    return hit && hit[1] ? dur(hit[1]) : "—";
  };
  const table = h("div", { class: "tablewrap" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { text: "Day" }), cols.map((n) => h("th", { text: labelOf(n) })), h("th", { text: "Total" }))),
    h("tbody", {},
      keys.map((key, i) => h("tr", {}, h("td", { text: dayLabel(key) }), cols.map((n) => h("td", { text: cellOf(i, n) })),
        h("td", { text: dayTotal[i] ? dur(dayTotal[i]) : "—" }))),
      h("tr", { class: "total" }, h("td", { text: "Week" }),
        cols.map((n) => h("td", { text: dur((totals.find(([m]) => m === n) || [0, 0])[1]) })),
        h("td", { text: dur(dayTotal.reduce((a, b) => a + b, 0)) })))));

  const all = week.devices;
  const ctx = {
    since: bounds[0], until: bounds[7], device: state.device,
    apps: colours("app", topNames(all.map((d) => d.apps))),
    cats: colours("cat", topNames(all.map((d) => d.categories))),
  };
  const weekTotal = week.active;
  const hero = h("section", { class: "hero" },
    h("div", { class: "v", text: dur(weekTotal) }),
    h("div", { class: "k", text: `${dayLabel(keys[0], { day: "numeric", month: "short" })} – ${dayLabel(keys[6], { day: "numeric", month: "short" })}` }),
    h("div", { class: "per" }, h("span", {}, "Per day ", h("b", { text: dur(weekTotal / Math.max(1, keys.filter((k) => k <= today()).length)) }))));
  return [
    hero,
    h("section", { class: "card" },
      h("div", { class: "week" }, yaxis, plot), xlabels, keyRow),
    h("section", { class: "card" }, table),
    h("section", { class: "card" },
      h("div", { class: "cols" },
        list("Apps", merge(all.map((d) => d.apps)), "app", ctx),
        list("Sites", merge(all.map((d) => d.sites)), "site", ctx)),
      categoryBlock(week.categories, ctx)),
  ];
}

// ---- category rules ----------------------------------------------------------------------------

async function rulesView() {
  const rules = h("div", { class: "part" }); // drawn again by itself, so the targets beside it keep what is typed
  rules.replaceChildren(...await rulesCards(rules));
  return [await targetsCard(), rules];
}

// The rules and what they leave without a category, in [part]; [said] is beside their Save.
async function rulesCards(part, said = "") {
  const res = await api("api/categories");
  let etag = res.headers.get("ETag");
  const doc = await res.json();
  const rules = doc.rules.map((r) => ({ ...r }));
  const [since] = dayBounds(shiftKey(today(), -6));
  const [, until] = dayBounds(today());
  const recent = await getJSON(`api/day?since=${since}&until=${until}&timeline=0`);
  const known = () => [...new Set(rules.map((r) => r.category).filter(Boolean))].sort();

  const datalist = h("datalist", { id: "cats" });
  const box = h("div", { class: "rules" });
  const msg = h("span", { class: "msg", text: said });
  const save = h("button", { class: "primary", type: "button", text: "Save", disabled: true });
  const dirty = () => {
    save.disabled = false;
    msg.textContent = "";
  };
  const starter = h("button", {
    type: "button", text: "Starter rules",
    onclick: () => { rules.push(...missingStarter(rules)); dirty(); draw(); },
  });
  const draw = () => {
    starter.disabled = !missingStarter(rules).length;
    if (!isOwner) {
      // A monitor watches: the rules are shown, not offered for changing.
      box.replaceChildren(...(rules.length ? rules.map((r) => h("div", { class: "rule ro" },
        h("span", { class: "kind", text: r.kind === "site" ? "Site" : "App" }),
        h("span", { class: "n", text: r.pattern, title: r.pattern }),
        h("span", { class: "c", text: r.category, title: r.category }))) : [h("div", { class: "none", text: "—" })]));
      return;
    }
    datalist.replaceChildren(...known().map((c) => h("option", { value: c })));
    box.replaceChildren(...rules.map((r, i) => h("div", { class: "rule" },
      h("select", { "aria-label": "Kind", onchange: (e) => { r.kind = e.target.value; dirty(); } },
        h("option", { value: "app", text: "App", selected: r.kind === "app" }),
        h("option", { value: "site", text: "Site", selected: r.kind === "site" })),
      h("input", { value: r.pattern, placeholder: r.kind === "site" ? "example.com" : "code", "aria-label": "Pattern", oninput: (e) => { r.pattern = e.target.value; dirty(); } }),
      h("input", { value: r.category, placeholder: "Category", list: "cats", "aria-label": "Category", oninput: (e) => { r.category = e.target.value; dirty(); } }),
      h("button", {
        class: "icon-btn up", type: "button", "aria-label": "Up", text: "↑", disabled: i === 0,
        onclick: () => { rules.splice(i - 1, 0, ...rules.splice(i, 1)); dirty(); draw(); },
      }),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Remove", text: "×", onclick: () => { rules.splice(i, 1); dirty(); draw(); } }))));
  };
  draw();
  save.addEventListener("click", async () => {
    const kept = rules.filter((r) => r.pattern.trim() && r.category.trim());
    save.disabled = true;
    try {
      const put = await fetch("api/categories", {
        method: "PUT", credentials: "same-origin",
        headers: { ...CLIENT, "Content-Type": "application/json", "If-Match": etag || "*" },
        body: JSON.stringify({ rules: kept }),
      });
      if (put.status === 401) return showSignIn();
      if (put.status === 412) {
        etag = "*"; // what is typed here stays, and goes over the other's only when asked to again
        msg.textContent = "Changed elsewhere";
        save.textContent = "Save anyway";
        save.disabled = false;
        return;
      }
      if (!put.ok) {
        msg.textContent = (await put.text()) || `Error ${put.status}`;
        save.disabled = false;
        return;
      }
      etag = put.headers.get("ETag");
      save.textContent = "Save";
      // Drawn again for what the rules now leave without a category, unless more was typed meanwhile.
      const cards = await rulesCards(part, "Saved").catch(() => null);
      if (cards && save.disabled) part.replaceChildren(...cards);
      else if (save.disabled) msg.textContent = "Saved";
    } catch {
      msg.textContent = "Server unreachable";
      save.disabled = false;
    }
  });
  const add = h("button", { type: "button", text: "Add", onclick: () => { rules.push({ kind: "app", pattern: "", category: "" }); dirty(); draw(); } });

  const uncategorised = (kind, rows) => rows.filter((r) => !r[2] && r[0] && r[0] !== "?").slice(0, 15).map(([name, secs]) => {
    if (!isOwner) return h("div", { class: "uncat" }, h("span", { class: "n", text: name, title: name }), h("span", { class: "d", text: dur(secs) }));
    const input = h("input", { placeholder: "Category", list: "cats", "aria-label": `Category for ${name}` });
    return h("div", { class: "uncat" },
      h("span", { class: "n", text: name, title: name }), h("span", { class: "d", text: dur(secs) }), input,
      h("button", {
        type: "button", text: "Add",
        onclick: () => {
          if (!input.value.trim()) return input.focus();
          rules.push({ kind, pattern: name, category: input.value.trim() });
          dirty();
          draw();
          input.closest(".uncat").remove();
        },
      }));
  });
  const apps = uncategorised("app", merge(recent.devices.map((d) => d.apps)));
  const sites = uncategorised("site", merge(recent.devices.map((d) => d.sites)));
  return [
    h("section", { class: "card" }, h("div", { class: "list" }, h("h3", { text: "Rules" })), box, datalist,
      isOwner ? h("div", { class: "actions" }, add, starter, save, msg) : null),
    apps.length || sites.length ? h("section", { class: "card" },
      h("div", { class: "cols" },
        h("div", { class: "list" }, h("h3", { text: "Apps without one · 7 days" }), apps.length ? apps : h("div", { class: "none", text: "—" })),
        h("div", { class: "list" }, h("h3", { text: "Sites without one · 7 days" }), sites.length ? sites : h("div", { class: "none", text: "—" })))) : null,
  ].filter(Boolean);
}

// The daily targets per category, below the rules: the owner sets them, a monitor sees them.
async function targetsCard() {
  const res = await api("api/targets");
  let etag = res.headers.get("ETag");
  const text = (s) => (s == null ? "" : formatTarget(s));
  // Monday to Friday, and Saturday and Sunday: one kept before weekends had their own holds both.
  const rows = (await res.json()).targets.map((t) => ({ category: t.category, school: text(t.seconds), weekend: text("weekend" in t ? t.weekend : t.seconds) }));
  const head = h("div", { class: "list" }, h("h3", { text: "Targets" }));
  const box = h("div", { class: "rules" });
  const days = (cls) => h("div", { class: `rule target days${cls}` }, h("span"), h("span", { text: "Mon–Fri" }), h("span", { text: "Sat–Sun" }));
  if (!isOwner) {
    box.replaceChildren(...(rows.length ? [days(" ro"), ...rows.map((t) => h("div", { class: "rule ro target" },
      h("span", { class: "n", text: t.category, title: t.category }), h("span", { class: "c", text: t.school || "—" }),
      h("span", { class: "c", text: t.weekend || "—" })))] : [h("div", { class: "none", text: "—" })]));
    return h("section", { class: "card" }, head, box);
  }
  const msg = h("span", { class: "msg" });
  const save = h("button", { class: "primary", type: "button", text: "Save", disabled: true });
  const dirty = () => {
    save.disabled = false;
    msg.textContent = "";
  };
  const time = (t, key, label) => h("input", {
    value: t[key], placeholder: "1h 30m", "aria-label": `${t.category || "Target"} ${label}`,
    oninput: (e) => { t[key] = e.target.value; e.target.removeAttribute("aria-invalid"); dirty(); },
  });
  const draw = () => box.replaceChildren(...(rows.length ? [days("")] : []), ...rows.map((t, i) => h("div", { class: "rule target" },
    h("input", { value: t.category, placeholder: "Category", list: "cats", "aria-label": "Category", oninput: (e) => { t.category = e.target.value; dirty(); } }),
    time(t, "school", "Mon–Fri"), time(t, "weekend", "Sat–Sun"),
    h("button", { class: "icon-btn", type: "button", "aria-label": "Remove", text: "×", onclick: () => { rows.splice(i, 1); dirty(); draw(); } }))));
  draw();
  // Which field of a row is wrong: the category, a time that isn't one, or no time at all.
  const wrong = (t) => {
    const [a, b] = [parseDuration(t.school), parseDuration(t.weekend)];
    if (!t.category.trim()) return 0;
    if (Number.isNaN(a) || (a === null && b === null)) return 1;
    return Number.isNaN(b) ? 2 : -1;
  };
  save.addEventListener("click", async () => {
    const kept = rows.filter((t) => t.category.trim() || t.school.trim() || t.weekend.trim());
    const bad = kept.find((t) => wrong(t) >= 0);
    if (bad) {
      box.children[rows.indexOf(bad) + 1].querySelectorAll("input")[wrong(bad)].setAttribute("aria-invalid", "true");
      msg.textContent = "Check the times";
      return;
    }
    save.disabled = true;
    try {
      const put = await fetch("api/targets", {
        method: "PUT", credentials: "same-origin",
        headers: { ...CLIENT, "Content-Type": "application/json", "If-Match": etag || "*" },
        body: JSON.stringify({ targets: kept.map((t) => ({ category: t.category.trim(), seconds: parseDuration(t.school), weekend: parseDuration(t.weekend) })) }),
      });
      if (put.status === 401) return showSignIn();
      if (put.status === 412) {
        etag = "*"; // what is typed here stays, and goes over the other's only when asked to again
        msg.textContent = "Changed elsewhere";
        save.textContent = "Save anyway";
        save.disabled = false;
        return;
      }
      if (!put.ok) {
        msg.textContent = (await put.text()) || `Error ${put.status}`;
        save.disabled = false;
        return;
      }
      etag = put.headers.get("ETag");
      save.textContent = "Save";
      if (save.disabled) msg.textContent = "Saved"; // not what was typed while it was sent
    } catch {
      msg.textContent = "Server unreachable";
      save.disabled = false;
    }
  });
  const add = h("button", { type: "button", text: "Add", onclick: () => { rows.push({ category: "", school: "", weekend: "" }); dirty(); draw(); } });
  return h("section", { class: "card" }, head, box, h("div", { class: "actions" }, add, save, msg));
}

// ---- devices: a token for each, made here so a new device needs no ssh ---------------------------

async function devicesView() {
  const doc = await ownerJSON("api/tokens");
  if (!doc) return h("div", { class: "empty", text: "Owner only" });
  const { tokens } = doc;
  await loadDevices().catch(() => null);
  // The last seven days, today at the right, for each device's strip. Without it, no strips.
  const week = Array.from({ length: 7 }, (_, i) => shiftKey(today(), i - 6));
  const bounds = [...week.map((k) => dayBounds(k)[0]), dayBounds(today())[1]];
  const cover = await getJSON(`api/coverage?bounds=${bounds.join(",")}`).then((doc) => doc.devices, (e) => {
    if (e instanceof Unauthorized) throw e;
    return [];
  });
  const files = await getJSON("api/downloads").then((doc) => doc.files, () => []);

  const box = h("div", { class: "tokens" });
  const none = h("div", { class: "none", text: "—" });
  const rows = new Map(); // device -> its row
  const setups = new Map(); // device -> its setup card, each kept until the page is left
  const made = h("div");
  // A button that asks again before it acts: [ask] on the first click, then [send]; [done] gets the answer.
  const twice = (label, ask, send, done) => {
    const button = h("button", { type: "button", text: label });
    button.addEventListener("click", async () => {
      if (button.textContent !== ask) {
        button.textContent = ask; // a second click to be sure
        return;
      }
      button.disabled = true;
      const res = await send().catch(() => null);
      if (res && res.status === 401) return showSignIn();
      button.disabled = false;
      button.textContent = !res ? "Server unreachable" : res.ok ? label : `Error ${res.status}`;
      if (res && res.ok) await done(res);
    });
    return button;
  };
  const end = (path) => fetch(path, { method: "DELETE", credentials: "same-origin", headers: CLIENT });
  const make = (body) => fetch("api/tokens", {
    method: "POST", credentials: "same-origin", headers: { ...CLIENT, "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const gone = (device) => {
    rows.get(device)?.remove();
    rows.delete(device);
    none.hidden = rows.size > 0;
  };
  const put = (t) => {
    const el = row(t);
    if (rows.has(t.device)) rows.get(t.device).replaceWith(el);
    else box.append(el);
    rows.set(t.device, el);
    none.hidden = true;
  };
  const known = (device) => devices.find((x) => x.device === device);
  const setup = async (res) => {
    const t = await res.json();
    setups.get(t.device)?.remove();
    const card = h("div", { class: "made" }, setupCard(t, put));
    setups.set(t.device, card);
    made.prepend(card);
    card.scrollIntoView({ block: "nearest" }); // a phone's list is longer than its screen
    return t;
  };
  const row = (t) => {
    const info = known(t.device);
    // The code is for this same device: it goes on with the token it has until the new one works.
    const again = twice("New code", "New code?", () => make({ device: t.device, again: true }), async (res) => {
      const { id } = await setup(res);
      if (!t.id) put({ ...t, id }); // it had none
    });
    const revoke = t.id ? twice("Revoke", "Revoke?", () => end(`api/tokens/${encodeURIComponent(t.id)}`), () => {
      setups.get(t.device)?.remove();
      if (known(t.device)) put({ id: null, device: t.device, last_seen: known(t.device).last_seen });
      else gone(t.device);
    }) : null;
    // Removing a device takes its tokens and everything it sent: the parents' test devices go before
    // the child's are set up.
    const remove = info ? twice("Remove", "Remove?", () => end(`api/devices/${encodeURIComponent(t.device)}`), () => {
      devices = devices.filter((d) => d.device !== t.device);
      leaveRemoved();
      setups.get(t.device)?.remove();
      gone(t.device);
    }) : null;
    const newer = update(info, files);
    const issues = [...(info && info.silent ? [`Not heard from since ${when(info.silent.since)}`] : []), ...problems(info),
      ...(newer ? [`Update · ${newer}`] : [])];
    return h("div", { class: "token" },
      h("span", { class: "dot" + (info && info.silent ? " warn" : t.last_seen && nowS() - t.last_seen < ONLINE_S ? " on" : "") }),
      h("div", { class: "n" },
        h("div", { class: "name", text: t.device, title: t.device }),
        info && (info.version || issues.length) ? h("div", { class: "meta" },
          info.version ? h("span", { text: info.version }) : null,
          issues.map((x) => h("span", { class: "warn", text: x }))) : null,
        strip(cover.find((c) => c.device === t.device), week, bounds)),
      t.last_seen ? h("span", { class: "age", "data-seen": t.last_seen, text: ago(nowS() - t.last_seen) })
        : h("span", { class: "age", text: "—" }),
      h("code", { class: "id", text: t.id || "" }),
      h("span", { class: "btns" }, again, revoke, remove));
  };
  // Every device with a token, then each that posts without one of its own (its token revoked, or the
  // old shared token).
  box.append(none);
  for (const t of tokens) put(t);
  for (const d of devices) if (!rows.has(d.device)) put({ id: null, device: d.device, last_seen: d.last_seen });

  const name = h("input", { placeholder: "Name", "aria-label": "Device name", maxlength: "64", required: true });
  const add = h("button", { class: "primary", type: "submit", text: "Add" });
  const msg = h("span", { class: "msg" });
  const form = h("form", {
    class: "actions",
    onsubmit: async (e) => {
      e.preventDefault();
      add.disabled = true;
      msg.textContent = "";
      try {
        const post = await make({ device: name.value.trim() });
        if (post.status === 401) return showSignIn();
        if (!post.ok) {
          msg.textContent = (await post.text()) || `Error ${post.status}`;
          return;
        }
        const t = await setup(post);
        put({ id: t.id, device: t.device, last_seen: null });
        name.value = "";
      } catch {
        msg.textContent = "Server unreachable";
      } finally {
        add.disabled = false;
      }
    },
  }, name, add, msg);

  return [
    h("section", { class: "card" }, h("div", { class: "list" }, h("h3", { text: "Devices" })), box, form, made),
    h("section", { class: "card" }, h("div", { class: "list" }, h("h3", { text: "Downloads" })),
      h("a", { class: "button", href: "get", text: "Get" })),
  ];
}

// What a new device needs: the Get page's address and the code to type there, which gives that page
// a token, or for a phone the two as a QR code. Shown this once; New code on its row makes another.
// It says Connected once a device set up with the code has posted, which ends the code, and gives its
// row to [connected].
function setupCard(t, connected) {
  const code = `${t.code.slice(0, 4)}-${t.code.slice(4)}`;
  const address = new URL("get", document.baseURI).href;
  const link = `${address}#${code}`;
  const at = h("code", { class: "address", text: address });
  const typed = h("code", { class: "code", text: code });
  const once = h("div", { class: "k", text: "One device" });
  const image = qrImage(link);
  const copy = h("button", {
    type: "button", text: "Copy link",
    onclick: async () => {
      try {
        await navigator.clipboard.writeText(link);
        copy.textContent = "Copied";
      } catch {
        getSelection().selectAllChildren(at);
      }
    },
  });
  const state = h("span", { class: "msg", text: `Waiting · ${Math.round(t.code_s / 60)} min` });
  const until = Date.now() + t.code_s * 1000;
  const over = () => { for (const el of [at, typed, once, copy, image]) el?.remove(); }; // no use now; New code makes another
  const look = async () => {
    if (!state.isConnected || !signedIn) return;
    const found = await getJSON("api/tokens").then((doc) => doc.tokens.find((d) => d.device === t.device), () => null);
    // Not by its posts alone: with a new code it goes on posting with the token it had, and an
    // installer only asking about its token posts too.
    if (found && found.code === t.id && found.used) {
      state.textContent = "Connected";
      state.classList.add("ok");
      over();
      await loadDevices().catch(() => null);
      connected(found);
      return;
    }
    const left = Math.ceil((until - Date.now()) / 60000);
    state.textContent = left > 0 ? `Waiting · ${left} min` : "Code expired";
    if (left <= 0) over();
    setTimeout(look, 5000);
  };
  setTimeout(look, 5000);
  return [
    h("div", { class: "how" },
      h("div", { class: "k", text: t.device }),
      at,
      typed,
      once,
      h("div", { class: "actions" }, copy, state)),
    image,
  ];
}

function qrImage(text) {
  const grid = qr(text);
  if (!grid) return null;
  const size = grid.length + 8; // four light modules around it, which readers need
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
  svg.setAttribute("class", "qr");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "QR code");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", grid.flatMap((row, y) => row.map((on, x) => (on ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join(""));
  svg.append(path);
  return svg;
}

// How much of each of the last seven days a device recorded, a column a day: Not recording and No
// data in amber, so a stretch the agent was stopped or silent shows at a glance.
function strip(cover, keys, bounds) {
  if (!cover) return null;
  return h("div", { class: "strip" }, cover.days.map((day, i) => {
    const c = coverageCell(day, bounds[i + 1] - bounds[i]);
    const col = h("div", { class: `cell${c.trouble ? " warn" : ""}`, role: "img",
      "aria-label": [dayLabel(keys[i]), `Recorded ${dur(day.recorded)}`, day.stopped ? `${GAPS.stopped} ${dur(day.stopped)}` : null,
        day.nodata ? `${GAPS.nodata} ${dur(day.nodata)}` : null].filter(Boolean).join(", ") });
    for (const part of ["recorded", "stopped", "nodata"]) {
      if (!c[part]) continue;
      const el = h("div", { class: part });
      el.style.height = `${c[part]}%`;
      col.append(el);
    }
    col.addEventListener("pointermove", (e) => showTip(e, [[null, dayLabel(keys[i])], [dur(day.recorded), "Recorded"],
      day.stopped ? [dur(day.stopped), GAPS.stopped] : null, day.nodata ? [dur(day.nodata), GAPS.nodata] : null]));
    col.addEventListener("pointerleave", hideTip);
    return col;
  }));
}

// The People page (owner only): the people who can watch the dashboard. The owner, plus the
// monitors the owner adds here — each sees everything a device sends, and can change nothing. A
// name in the hub's own users file that isn't a monitor says "no access" until it's added here.
async function peopleView() {
  const doc = await ownerJSON("api/viewers");
  if (!doc) return h("div", { class: "empty", text: "Owner only" });
  const { people, manageable } = doc;

  const box = h("div", { class: "tokens" });
  const shown = new Map(); // name -> { el, person }
  const row = (person) => {
    const el = h("div", { class: "token person" },
      h("span", { class: "n", text: person.name, title: person.name }),
      h("span", { class: "age", text: person.added ? `${role(person)} · added ${ago(nowS() - person.added)}` : role(person) }));
    if (!person.owner && manageable) {
      const remove = h("button", { type: "button", text: "Remove" });
      remove.addEventListener("click", async () => {
        if (remove.textContent !== "Remove?") {
          remove.textContent = "Remove?"; // a second click to be sure
          return;
        }
        remove.disabled = true;
        const del = await fetch(`api/viewers/${encodeURIComponent(person.name)}`, { method: "DELETE", credentials: "same-origin", headers: CLIENT })
          .catch(() => null);
        if (del && del.status === 401) return showSignIn();
        if (!del || !del.ok) {
          remove.disabled = false;
          remove.textContent = del ? `Error ${del.status}` : "Server unreachable";
          return;
        }
        el.remove();
        shown.delete(person.name);
      });
      el.append(remove);
    }
    shown.set(person.name, { el, person });
    return el;
  };
  box.replaceChildren(...people.map(row));

  // A new session key: every browser signed in is signed out (a lost phone), this one gets a new cookie.
  const everywhere = h("button", { type: "button", text: "Sign out everywhere" });
  everywhere.addEventListener("click", async () => {
    if (everywhere.textContent !== "Sign out everywhere?") {
      everywhere.textContent = "Sign out everywhere?"; // a second click to be sure
      return;
    }
    everywhere.disabled = true;
    const del = await fetch("api/sessions", { method: "DELETE", credentials: "same-origin", headers: CLIENT }).catch(() => null);
    if (del && del.status === 401) return showSignIn();
    if (!del || !del.ok) {
      everywhere.disabled = false;
      everywhere.textContent = del ? `Error ${del.status}` : "Server unreachable";
      return;
    }
    everywhere.textContent = "Signed out everywhere";
  });
  const cards = [h("section", { class: "card" }, h("div", { class: "list" }, h("h3", { text: "People" })), box,
    manageable ? h("div", { class: "actions" }, everywhere) : null)];

  if (manageable) {
    const name = h("input", { placeholder: "Name", "aria-label": "Monitor name", maxlength: "64", autocomplete: "off", required: true });
    const pass = h("input", { type: "password", placeholder: "Password", "aria-label": "Password", autocomplete: "new-password", minlength: "8", required: true });
    const add = h("button", { class: "primary", type: "submit", text: "Add a monitor" });
    const msg = h("span", { class: "msg" });
    const form = h("form", {
      class: "actions",
      onsubmit: async (e) => {
        e.preventDefault();
        add.disabled = true;
        msg.textContent = "";
        try {
          const post = await fetch("api/viewers", {
            method: "POST", credentials: "same-origin",
            headers: { ...CLIENT, "Content-Type": "application/json" },
            body: JSON.stringify({ name: name.value.trim(), password: pass.value }),
          });
          if (post.status === 401) return showSignIn();
          if (!post.ok) {
            msg.textContent = (await post.text()) || `Error ${post.status}`;
            return;
          }
          const p = await post.json();
          // A name already there is given the new password and keeps its row; one with no access
          // is now a monitor, and its row says so.
          const was = shown.get(p.name);
          if (!was) box.append(row({ name: p.name, owner: false, added: nowS(), watches: true }));
          else if (was.person.watches === false) was.el.replaceWith(row({ ...was.person, added: nowS(), watches: true }));
          name.value = "";
          pass.value = "";
          msg.textContent = `${p.name} can now sign in`;
        } catch {
          msg.textContent = "Server unreachable";
        } finally {
          add.disabled = false;
        }
      },
    }, name, pass, add, msg);
    cards.push(h("section", { class: "card" }, h("div", { class: "list" }, h("h3", { text: "Add a monitor" })), form));
  } else {
    cards.push(h("section", { class: "card" },
      h("div", { class: "none", text: "This dashboard shares its sign-in with other services, so monitors are added on the server." })));
  }
  return cards;
}

// ---- export, tooltips, live updates ------------------------------------------------------------

async function exportCsv(button) {
  const [since, until] = range();
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
  let blob;
  try {
    const res = await api(`api/export?since=${since}&until=${until}&tz=${encodeURIComponent(tz)}${deviceParam()}`);
    blob = await res.blob();
  } catch (e) {
    if (e instanceof Unauthorized || !button) return;
    button.textContent = failure(e); // said on the button for a few seconds, then it's CSV again
    setTimeout(() => (button.textContent = "CSV"), 4000);
    return;
  }
  const url = URL.createObjectURL(blob);
  const name = `xrnmoni-${state.view === "week" ? `week-${weekDays(state.date)[0]}` : state.date}${state.device ? `-${state.device}` : ""}.csv`;
  const a = h("a", { href: url, download: name.replace(/[^\w.-]+/g, "_") });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

// [lines]: [value, label] pairs; the value is the strong part.
function showTip(e, lines) {
  $tip.replaceChildren(...lines.filter(Boolean).map(([value, label]) => h("div", {},
    value ? h("span", { class: "v", text: value }) : null, value && label ? " " : null,
    label ? h("span", { class: value ? "" : "l", text: label }) : null)));
  $tip.hidden = false;
  const pad = 14;
  const w = $tip.offsetWidth;
  const ht = $tip.offsetHeight;
  let x = e.clientX + pad;
  let y = e.clientY + pad;
  if (x + w > window.innerWidth - 8) x = e.clientX - w - pad;
  if (y + ht > window.innerHeight - 8) y = e.clientY - ht - pad;
  $tip.style.left = `${Math.max(8, x)}px`;
  $tip.style.top = `${Math.max(8, y)}px`;
}

function hideTip() {
  $tip.hidden = true;
}

let seen = null; // ends watch()'s rest, once someone looks at the page again

// The server answers when an agent posts (or after 25 s), and the view is drawn again if it shows now.
async function watch() {
  if (watching) return;
  watching = true;
  let rested = false;
  try {
    while (signedIn) {
      if (document.hidden) { // each post would answer, and it would ask again, for nobody
        await new Promise((resolve) => (seen = resolve));
        rested = true;
        continue;
      }
      try {
        // After a failure only whether it answers at all, so the banner doesn't stay for the long wait.
        const doc = await getJSON(`api/changes?seq=${seq}&wait=${downSince ? 0 : 25}`);
        if (doc.seq !== seq) {
          seq = doc.seq;
          // A week is whole minutes to look at and seconds of work for the hub: once a minute (below) does.
          if (showsNow() && state.view === "day" && !rested) refreshSoon(); // drawn as it was looked at
        }
        rested = false;
      } catch (e) {
        if (e instanceof Unauthorized) return;
        await sleep(5000);
      }
    }
  } finally {
    watching = false;
  }
}

setInterval(() => {
  // An address without a date follows today: a tab left open past midnight moves on to the new day.
  if (signedIn && !new URLSearchParams(location.hash.slice(1)).has("d") && state.date !== today()) {
    state = readHash();
    if (!KEPT.has(state.view)) return void render();
  }
  for (const el of document.querySelectorAll(".age[data-seen]")) el.textContent = ago(nowS() - Number(el.dataset.seen));
  // The dots and "now" follow the clock as the ages do: with the hub gone, a device last heard from
  // minutes ago isn't shown as there.
  for (const dot of document.querySelectorAll(".dev-head .dot[data-device]")) {
    const info = devices.find((x) => x.device === dot.dataset.device);
    if (info && info.silent) continue;
    dot.classList.toggle("on", !!online(info));
    const now = dot.parentElement.querySelector(".now");
    if (now && now.textContent) now.textContent = nowText(info);
  }
}, 1000);

// The now line and the online dots move on even when no agent posts, and this week with them.
setInterval(() => {
  if (signedIn && showsNow() && !document.hidden) render(true);
}, 60000);

// Drawn for nobody, a tab left behind asked for the whole day at each post. It is caught up when seen.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  if (seen) seen();
  // Of a hub that wasn't there, watch() asks first, and draws once it answers.
  if (!downSince && (showsNow() || failed)) render(true);
});

async function start() {
  applyTheme();
  try {
    await loadDevices();
  } catch (e) {
    if (e instanceof Unauthorized) return;
    $app.replaceChildren(h("div", { class: "error", text: "Server unreachable" }));
    setTimeout(start, 5000);
    return;
  }
  signedIn = true;
  state = readHash();
  render();
  watch();
}

start();
