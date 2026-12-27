// xrnmoni web tracker — reports active-tab page intervals to the local agent.
//
// It posts to 127.0.0.1 only; the agent tags the events with this machine's
// name and forwards them to the central server. The extension never holds the
// server URL or token.
//
// The options page sets the agent's port (bridge_port) and the shared secret
// (bridge_secret), sent as X-Xrnmoni-Secret; the agent takes posts only from the
// origins in its bridge_origins that send it.

const DEFAULTS = { bridgePort: 8129, bridgeSecret: "" };
// A private (incognito) window's tab is sent as its time and this, never its address or title.
const PRIVATE = "Private";
const IDLE_SECONDS = 60;      // match the agent's afk_threshold-ish
const HEARTBEAT_MIN = 0.5;    // 30s: chunk long sessions + keep SW warm
const GAP_SECONDS = 90;       // a longer stretch than this without a heartbeat: the machine slept
const POST_MS = 5000;         // an agent that takes the connection and never answers

// In-memory current interval; mirrored to session storage so a service-worker
// restart loses at most one heartbeat chunk.
let current = null; // { url, title, domain, private, audible, start }
// chrome.idle's last word. While the machine is idle a tab that plays sound is still
// recorded (someone is watching it); a silent one isn't.
let idleState = "active";

// One event at a time: each handler waits for the agent and the browser while it reads and writes
// `current`, and two at once put a page back after the other had ended it.
let turn = Promise.resolve();
function inTurn(fn) { return (...args) => (turn = turn.then(() => fn(...args)).then(renew).catch(() => {})); }

// Recover the mirrored state when the service worker starts again. Every handler waits for
// it: the alarm that woke the worker used to run first, find `current` empty and skip the
// stretch it had kept, which was then lost if the browser closed before the next change.
const ready = (async () => {
  try {
    const d = await chrome.storage.session.get("current");
    if (d && d.current && !current) current = d.current;
  } catch {}
  try { idleState = await chrome.idle.queryState(IDLE_SECONDS); } catch {}
})();

function domainOf(url) {
  try { return new URL(url).hostname || null; } catch { return null; }
}

async function saveCurrent() {
  try { await chrome.storage.session.set({ current }); } catch {}
}

async function settings() {
  try { return await chrome.storage.local.get(DEFAULTS); } catch { return DEFAULTS; }
}

// What the last post got, for the options page: the agent's answer, and how the hub last
// answered the agent ("ok", "refused", "unreachable"), which the agent passes on.
async function note(status, hub = null) {
  try { await chrome.storage.local.set({ lastPost: { at: Date.now(), status, hub } }); } catch {}
}

async function post(interval) {
  const { bridgePort, bridgeSecret } = await settings();
  if (!bridgeSecret) { await note("no secret set"); return; }
  try {
    const r = await fetch(`http://127.0.0.1:${bridgePort}/browser`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Xrnmoni-Secret": bridgeSecret },
      body: JSON.stringify(interval),
      signal: AbortSignal.timeout(POST_MS),   // the next event waits for this one
    });
    let hub = null;
    try {
      const answer = await r.json();
      hub = answer.hub || null;
      onDisk = answer.extension;
    } catch {}
    await note(String(r.status), hub);
  } catch (e) {
    // agent offline — drop it; the agent is the buffering layer, not us
    await note("agent offline");
  }
}

// The version of these files on disk, as the agent says. An update replaces them in the folder the
// browser loaded, and the browser goes on with the old ones until its reload arrow is pressed. The
// extension presses it itself, between two events: once for a version, since one loaded from some
// other folder stays as old as it was.
let onDisk = null;
async function renew() {
  const there = numbers(onDisk), here = numbers(chrome.runtime.getManifest().version);
  const at = there.findIndex((n, i) => n !== (here[i] || 0));
  if (at < 0 || !(there[at] > (here[at] || 0))) return;
  const { reloadedFor } = await chrome.storage.local.get({ reloadedFor: null });
  if (reloadedFor === onDisk) return;
  await chrome.storage.local.set({ reloadedFor: onDisk });
  chrome.runtime.reload();
}
function numbers(version) { return String(version || "").split(".").map(Number); }

function now() { return Date.now() / 1000; }

// Where the page's stretch ends at the time [t]. Each heartbeat begins a new one, so one longer than
// GAP_SECONDS had the machine asleep in it, and only its first half minute is sure.
function endAt(page, t) { return t - page.start > GAP_SECONDS ? page.start + HEARTBEAT_MIN * 60 : t; }

// Each interval gets an id once, so the agent and the server can tell a resend
// from a new interval.
function newId() { return crypto.randomUUID().replaceAll("-", ""); }

// What is sent for one stretch of a page. `audible` is whether the tab plays sound now:
// the agent doesn't call the machine idle while it does.
function interval(page, startTs, endTs) {
  const out = { id: newId(), url: page.url, title: page.title, domain: page.domain };
  if (page.private) out.private = true;
  return Object.assign(out, { audible: !!page.audible, ts_start: startTs, ts_end: endTs,
    duration: endTs - startTs });
}

// The page leaves the front: its last stretch says it no longer plays sound, so the agent
// stops counting it as somebody watching (it used to carry the page's last "audible: true").
async function stop(t) {
  const endTs = current ? endAt(current, t) : t;
  if (current && (endTs > current.start || (current.audible && endTs >= current.start))) {
    await post(interval(Object.assign({}, current, { audible: false }), current.start, endTs));
  }
  current = null;
  await saveCurrent();
}

async function start(page, startTs) {
  current = Object.assign({}, page, { start: startTs });
  await saveCurrent();
}

// The tab as it is recorded: a private window's tabs are all one "Private" page.
function pageOf(tab) {
  const audible = !!tab.audible;
  if (tab.incognito) return { url: null, title: PRIVATE, domain: null, private: true, audible };
  return { url: tab.url, title: tab.title || "", domain: domainOf(tab.url), private: false, audible };
}

// Re-evaluate what the user is actually looking at right now.
async function reeval() {
  await ready;
  let tab;
  try {
    const wins = await chrome.windows.getLastFocused({ populate: false });
    if (!wins || wins.focused === false) { await stop(now()); return; }
    const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    tab = tabs && tabs[0];
  } catch { return; }

  if (!tab || !(tab.url || tab.incognito)) { await stop(now()); return; }

  const page = pageOf(tab);
  const t = now();
  if (idleState !== "active" && !(idleState === "idle" && page.audible)) {
    await stop(t);   // nobody there: no page time, unless a tab plays sound while idle
    return;
  }
  if (!current || current.url !== page.url || !current.private !== !page.private) {
    await stop(t);
    await start(page, t);
    if (page.audible) await heartbeat(true);   // tell the agent at once that sound plays
  } else if (current.title !== page.title || !current.audible !== !page.audible) {
    const changed = !current.audible !== !page.audible;
    current.title = page.title; // same page, title updated (e.g. SPA)
    current.audible = page.audible;
    await saveCurrent();
    if (changed) await heartbeat(true);   // tell the agent at once: sound started, or stopped
  }
}

// Heartbeat: finalize the current chunk and immediately continue it, so long
// sessions are recorded incrementally and survive SW termination.
async function heartbeat(changed = false) {
  await ready;
  if (current && idleState === "idle" && !current.audible) { await stop(now()); return; }
  if (current) {
    const t = now();
    // a change of sound posts even a moment: that is how the agent hears it started or stopped
    if (t > current.start || ((current.audible || changed) && t >= current.start)) {
      await post(interval(current, current.start, endAt(current, t)));
      current.start = t;
      await saveCurrent();
    }
  }
}

// ---- events ----------------------------------------------------------------
const look = inTurn(reeval);
chrome.tabs.onActivated.addListener(look);
chrome.tabs.onUpdated.addListener((id, info, tab) => {
  // a site that changes page without a load sets its title after its address
  if ((info.url || info.title || info.status === "complete" || info.audible !== undefined) && tab.active) look();
});
chrome.windows.onFocusChanged.addListener(look);
chrome.idle.setDetectionInterval(IDLE_SECONDS);
chrome.idle.onStateChanged.addListener(inTurn(async (state) => {
  await ready;
  idleState = state;
  if (state === "active") await reeval();
  else if (state === "idle" && current && current.audible) return;   // watching: keep it
  else await stop(now());   // idle or locked
}));

// The toolbar button shows the extension is there; a click opens its options.
chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());

chrome.runtime.onStartup.addListener(look);
chrome.runtime.onInstalled.addListener(look);

// It looks first: a focus change the browser never told of must not leave a page recorded behind a game.
const beat = inTurn(async () => { await reeval(); await heartbeat(); });
chrome.alarms.create("heartbeat", { periodInMinutes: HEARTBEAT_MIN });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "heartbeat") return beat(); });

look();
