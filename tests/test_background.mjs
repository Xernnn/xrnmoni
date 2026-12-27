// The extension's background script in a vm with a stand-in chrome.*: what it posts to the agent.
//
//     node --test tests/test_background.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../extension/background.js", import.meta.url), "utf8");

function listener() {
  const fns = [];
  return { addListener: (fn) => fns.push(fn), fire: (...a) => Promise.all(fns.map((fn) => fn(...a))) };
}

// Loads background.js with [tab] in front; returns the posts it makes and a way to move the clock.
// `session` is what session storage already holds (a service worker woken again); `woken` runs
// right after the script, before anything it started has settled (the event that woke it). `api` and
// `agent` are the milliseconds the browser and the agent take to answer, on this file's own clock.
async function load(tab, { session: saved = {}, woken = null, api = 0, agent = 0 } = {}) {
  const posts = [];
  let clock = Date.parse("2027-01-15T12:00:00Z") - elapsed;
  const session = typeof saved === "function" ? saved(clock + elapsed) : { ...saved };
  const local = { bridgePort: 8129, bridgeSecret: "test-secret" };
  const events = {
    onActivated: listener(), onUpdated: listener(), onFocusChanged: listener(),
    onStateChanged: listener(), onStartup: listener(), onInstalled: listener(), onAlarm: listener(),
    onClicked: listener(),
  };
  const opened = [];
  const after = async (ms, answer) => { if (ms) await sleep(ms); return answer; };
  const chrome = {
    tabs: {
      onActivated: events.onActivated, onUpdated: events.onUpdated,
      query: () => after(api, state.tab ? [state.tab] : []),
    },
    windows: { onFocusChanged: events.onFocusChanged, getLastFocused: () => after(api, { focused: state.focused }) },
    idle: { setDetectionInterval() {}, onStateChanged: events.onStateChanged },
    runtime: {
      onStartup: events.onStartup, onInstalled: events.onInstalled, openOptionsPage: () => opened.push("options"),
      getManifest: () => ({ version: "1.9.0" }), reload: () => opened.push("reload"),
    },
    action: { onClicked: events.onClicked },
    alarms: { create() {}, onAlarm: events.onAlarm },
    storage: {
      session: { get: () => after(api, { ...session }), set: (o) => after(api, Object.assign(session, o)) },
      local: { get: (d) => after(api, { ...d, ...local }), set: (o) => after(api, Object.assign(local, o)) },
    },
  };
  const state = { tab, focused: true };
  const context = {
    chrome, crypto, URL, console, AbortSignal,
    Date: { now: () => clock + elapsed },
    fetch: async (url, init) => {
      await after(agent);
      posts.push({ url, headers: init.headers, body: JSON.parse(init.body) });
      return { status: 200, json: async () => ({ ok: true, accepted: 1, hub: state.hub, extension: state.onDisk }) };
    },
  };
  vm.runInNewContext(SOURCE, context);
  if (woken) woken(events);
  await settle();
  return {
    posts, events, state, opened, local,
    advance(seconds) { clock += seconds * 1000; },
  };
}

// The time these tests run on. No timer of the machine's is used: Windows' tick every 15 ms or so, and
// a page then started after the test had moved the clock on. `pass` lets that many ms go by, `settle`
// all that is under way end.
let elapsed = 0;
const waiting = [];
const sleep = (ms) => new Promise((resolve) => waiting.push({ at: elapsed + ms, resolve }));
async function pass(ms) {
  const end = elapsed + ms;
  for (;;) {
    await new Promise(setImmediate);   // everything that needs no time is done
    const next = waiting.reduce((a, b) => (a && a.at <= b.at ? a : b), null);
    if (!next || next.at > end) break;
    waiting.splice(waiting.indexOf(next), 1);
    elapsed = next.at;
    next.resolve();
  }
  if (end < Infinity) elapsed = end;
}
const settle = () => pass(Infinity);

test("a private window's tab is posted as its time and Private, never its address or title", async () => {
  const ext = await load({ url: "https://mail.example.com/inbox/42", title: "Inbox (3) - alex", incognito: true });
  ext.advance(40);
  await ext.events.onAlarm.fire({ name: "heartbeat" });
  await settle(); // the alarm's handler doesn't wait for its post
  ext.advance(20);
  await ext.events.onStateChanged.fire("idle");
  assert.equal(ext.posts.length, 2);
  for (const { body } of ext.posts) {
    assert.equal(body.url, null);
    assert.equal(body.domain, null);
    assert.equal(body.title, "Private");
    assert.equal(body.private, true);
    assert.doesNotMatch(JSON.stringify(body), /example|Inbox|alex/);
  }
  assert.deepEqual(ext.posts.map((p) => p.body.duration), [40, 20]);
});

test("an ordinary tab is posted with its address and title", async () => {
  const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
  ext.advance(15);
  await ext.events.onStateChanged.fire("locked");
  assert.equal(ext.posts.length, 1);
  const { body, headers } = ext.posts[0];
  assert.equal(body.url, "https://news.example.com/today");
  assert.equal(body.title, "Today");
  assert.equal(body.domain, "news.example.com");
  assert.equal(body.private, undefined);
  assert.equal(headers["X-Xrnmoni-Secret"], "test-secret");
});

test("moving from an ordinary tab to a private one ends the ordinary page there", async () => {
  const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
  ext.advance(10);
  ext.state.tab = { url: "https://shop.example.com/", title: "Shop", incognito: true };
  await ext.events.onActivated.fire({});
  ext.advance(5);
  await ext.events.onStateChanged.fire("idle");
  assert.deepEqual(ext.posts.map((p) => [p.body.title, p.body.url, p.body.duration]),
    [["Today", "https://news.example.com/today", 10], ["Private", null, 5]]);
});

test("a tab playing sound is kept while the machine is idle, and says so", async () => {
  const ext = await load({ url: "https://www.youtube.com/watch", title: "Cat videos", incognito: false, audible: true });
  await settle();
  const first = ext.posts.length;            // starting on an audible tab tells the agent at once
  assert.equal(first, 1);
  assert.equal(ext.posts[0].body.audible, true);
  ext.advance(30);
  await ext.events.onAlarm.fire({ name: "heartbeat" });
  await settle();
  ext.advance(30);
  await ext.events.onStateChanged.fire("idle");   // no input for a minute: still watching
  ext.advance(30);
  await ext.events.onAlarm.fire({ name: "heartbeat" });
  await settle();
  const later = ext.posts.slice(first);
  assert.deepEqual(later.map((p) => [p.body.duration, p.body.audible]), [[30, true], [60, true]]);
});

test("a silent tab stops at idle as before, and when the sound ends while idle", async () => {
  const ext = await load({ url: "https://www.youtube.com/watch", title: "Cat videos", incognito: false, audible: true });
  await settle();
  ext.advance(10);
  await ext.events.onStateChanged.fire("idle");
  ext.advance(20);
  ext.state.tab = Object.assign({}, ext.state.tab, { audible: false });
  await ext.events.onUpdated.fire(1, { audible: false }, Object.assign({ active: true }, ext.state.tab));
  await settle();
  const durations = ext.posts.map((p) => p.body.duration).filter((d) => d > 0);
  assert.deepEqual(durations, [30]);         // the page ends when its sound does
  ext.advance(60);
  await ext.events.onAlarm.fire({ name: "heartbeat" });
  await settle();
  assert.deepEqual(ext.posts.map((p) => p.body.duration).filter((d) => d > 0), [30]);
});

test("sound starting on the page in front is told to the agent at once", async () => {
  const ext = await load({ url: "https://www.youtube.com/watch", title: "Cat videos", incognito: false, audible: false });
  ext.advance(12);
  ext.state.tab = Object.assign({}, ext.state.tab, { audible: true });
  await ext.events.onUpdated.fire(1, { audible: true }, Object.assign({ active: true }, ext.state.tab));
  await settle();
  assert.equal(ext.posts.length, 1);
  assert.deepEqual([ext.posts[0].body.duration, ext.posts[0].body.audible], [12, true]);
});

test("sound stopping on the page in front is told to the agent at once", async () => {
  const ext = await load({ url: "https://www.youtube.com/watch", title: "Cat videos", incognito: false, audible: true });
  await settle();
  ext.advance(8);
  ext.state.tab = Object.assign({}, ext.state.tab, { audible: false });
  await ext.events.onUpdated.fire(1, { audible: false }, Object.assign({ active: true }, ext.state.tab));
  await settle();
  const last = ext.posts[ext.posts.length - 1].body;
  assert.deepEqual([last.duration, last.audible], [8, false]);
});

test("a page leaving the front never says it still plays sound", async () => {
  const ext = await load({ url: "https://www.youtube.com/watch", title: "Cat videos", incognito: false, audible: true });
  await settle();
  ext.advance(10);
  ext.state.tab = { url: "https://news.example.com/", title: "News", incognito: false, audible: false };
  await ext.events.onActivated.fire({});
  await settle();
  const last = ext.posts[ext.posts.length - 1].body;
  assert.deepEqual([last.url, last.duration, last.audible], ["https://www.youtube.com/watch", 10, false]);
});

test("an alarm that wakes the worker posts the stretch it kept, not nothing", async () => {
  // The worker was stopped 30 s into a page; the heartbeat alarm starts it again. Its handler
  // ran before the saved interval was read back, found none and skipped the chunk.
  const page = { url: "https://news.example.com/today", title: "Today", domain: "news.example.com", private: false, audible: false };
  const ext = await load(Object.assign({ incognito: false }, page), {
    session: (clock) => ({ current: Object.assign({}, page, { start: clock / 1000 - 30 }) }),
    woken: (events) => events.onAlarm.fire({ name: "heartbeat" }),
  });
  await settle();
  assert.deepEqual(ext.posts.map((p) => [p.body.url, p.body.duration]), [["https://news.example.com/today", 30]]);
});

test("the last post notes how the hub last answered the agent", async () => {
  const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
  ext.state.hub = "refused";
  ext.advance(15);
  await ext.events.onStateChanged.fire("locked");
  await settle();
  assert.deepEqual([ext.local.lastPost.status, ext.local.lastPost.hub], ["200", "refused"]);
});

test("the toolbar button opens the options", async () => {
  const ext = await load(null);
  await ext.events.onClicked.fire({});
  assert.deepEqual(ext.opened, ["options"]);
  assert.equal(ext.posts.length, 0);
});

test("a title that comes after its address is the one recorded", async () => {
  // A video site changes the address first and the title a moment later, with no page load between:
  // only the title's own event told of it, and that was let pass, so a video had the last one's name.
  const ext = await load({ url: "https://www.youtube.com/watch?v=a", title: "Video A", incognito: false });
  ext.advance(20);
  ext.state.tab = { url: "https://www.youtube.com/watch?v=b", title: "Video A", incognito: false };
  await ext.events.onUpdated.fire(1, { url: ext.state.tab.url }, Object.assign({ active: true }, ext.state.tab));
  await settle();
  ext.state.tab = Object.assign({}, ext.state.tab, { title: "Video B" });
  await ext.events.onUpdated.fire(1, { title: "Video B" }, Object.assign({ active: true }, ext.state.tab));
  await settle();
  ext.advance(25);
  await ext.events.onStateChanged.fire("locked");
  await settle();
  assert.deepEqual(ext.posts.map((p) => [p.body.url.slice(-1), p.body.title, p.body.duration]),
    [["a", "Video A", 20], ["b", "Video B", 25]]);
});

test("a page isn't recorded behind a game its Play button started, however the two events fall", async () => {
  // "Play" opens a page and starts the game. The page's event and the focus's shared one variable
  // while each waited for the browser (`api` ms) and the agent, and the page was put back after the
  // focus had ended it: every half minute of the game was then posted as that page.
  const wrong = [];
  for (const [api, agent] of [[1, 5], [20, 5], [1, 60], [60, 200]]) {
    const span = 8 * api + agent + 10;
    for (let gap = 0; gap <= span; gap += Math.ceil(span / 60)) {
      const ext = await load({ url: "https://play.example.com/games/1", title: "Game", incognito: false }, { api, agent });
      ext.advance(20);
      ext.state.tab = { url: "https://play.example.com/start", title: "Starting", incognito: false };
      ext.events.onUpdated.fire(1, { url: ext.state.tab.url }, Object.assign({ active: true }, ext.state.tab));
      await pass(gap);
      ext.state.focused = false;
      ext.events.onFocusChanged.fire(-1);
      for (let n = 0; n < 4; n++) {
        await pass(30000);
        ext.events.onAlarm.fire({ name: "heartbeat" });
      }
      await settle();
      const time = (part) => ext.posts.filter((p) => p.body.url.includes(part)).reduce((sum, p) => sum + p.body.duration, 0);
      // both to within what the browser and the agent took to answer: the page before keeps its 20 s
      if (time("/start") > 1.5 || Math.abs(time("/games/1") - 20) > 1.5) wrong.push({ api, agent, gap, start: time("/start"), before: time("/games/1") });
    }
  }
  assert.deepEqual(wrong, []);
});

test("a focus change the browser never told of ends the page at the next heartbeat", async () => {
  const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
  ext.state.focused = false;
  for (let n = 0; n < 5; n++) {
    ext.advance(30);
    await ext.events.onAlarm.fire({ name: "heartbeat" });
    await settle();
  }
  assert.deepEqual(ext.posts.map((p) => p.body.duration), [30]);
});

for (const [what, wake] of [
  ["the heartbeat", (ext) => ext.events.onAlarm.fire({ name: "heartbeat" })],
  ["the machine turning active", (ext) => ext.events.onStateChanged.fire("active")],
  ["another tab", (ext) => {
    ext.state.tab = { url: "https://mail.example.com/", title: "Mail", incognito: false };
    return ext.events.onActivated.fire({});
  }],
  ["the browser losing the front", (ext) => { ext.state.focused = false; return ext.events.onFocusChanged.fire(-1); }],
]) {
  test(`a night asleep isn't page time when ${what} comes first after it`, async () => {
    const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
    ext.advance(30);
    await ext.events.onAlarm.fire({ name: "heartbeat" });
    await settle();
    ext.advance(8 * 3600);
    await wake(ext);
    await settle();
    ext.advance(30);
    await ext.events.onAlarm.fire({ name: "heartbeat" });
    await settle();
    const total = ext.posts.reduce((sum, p) => sum + p.body.duration, 0);
    assert.ok(total <= 90, `${total} s recorded`);
    assert.ok(ext.posts.every((p) => p.body.ts_end - p.body.ts_start === p.body.duration));
  });
}

test("a newer copy of the extension on disk is loaded, once, after what was open is posted", async () => {
  // An update replaces the files in the folder the browser loaded, and the browser runs the old ones
  // until somebody presses the reload arrow, on the child's PC. The agent says what lies there.
  const ext = await load({ url: "https://news.example.com/today", title: "Today", incognito: false });
  const beat = async (onDisk) => {
    ext.state.onDisk = onDisk;
    ext.advance(30);
    await ext.events.onAlarm.fire({ name: "heartbeat" });
    await settle();
  };
  for (const same of [undefined, null, "1.9.0", "1.8.9", "nonsense"]) await beat(same);
  assert.deepEqual(ext.opened, []);
  await beat("1.10.0");
  assert.deepEqual(ext.opened, ["reload"]);
  assert.equal(ext.posts.length, 6);
  // Loaded from some other folder, it is still the old one: it doesn't reload for ever.
  await beat("1.10.0");
  assert.deepEqual(ext.opened, ["reload"]);
  await beat("1.11.0");
  assert.deepEqual(ext.opened, ["reload", "reload"]);
});
