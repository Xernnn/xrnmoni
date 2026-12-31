// The dashboard's local dates, in time zones on both sides of UTC.
//
//     node --test server/test_web.mjs
//
// Each case runs in its own node with TZ set, because a process reads its zone once.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const dates = pathToFileURL(path.join(here, "web", "dates.js")).href;

function inZone(tz, code) {
  const script = `import * as d from ${JSON.stringify(dates)};
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    console.log(JSON.stringify({ zone, out: (() => { ${code} })() }));`;
  const out = execFileSync(process.execPath, ["--input-type=module", "-e", script], {
    env: { ...process.env, TZ: tz },
    encoding: "utf8",
  });
  return JSON.parse(out);
}

function check(t, tz, code) {
  const got = inZone(tz, code);
  if (got.zone !== tz) {
    t.skip(`this node can't be put in ${tz}`);
    return null;
  }
  return got.out;
}

test("just after midnight in Auckland, today is the local date, not the UTC one", (t) => {
  // 00:27 on 20 November in Auckland (summer time, UTC+13) is 11:27 on the 19th in UTC.
  const out = check(t, "Pacific/Auckland", `
    const now = new Date(Date.UTC(2026, 10, 19, 11, 27));
    return { today: d.today(now), utc: now.toISOString().slice(0, 10), bounds: d.dayBounds(d.today(now)) };`);
  if (!out) return;
  assert.equal(out.today, "2026-11-20");
  assert.equal(out.utc, "2026-11-19"); // what the first dashboard showed
  assert.deepEqual(out.bounds, [Date.UTC(2026, 10, 19, 11) / 1000, Date.UTC(2026, 10, 20, 11) / 1000]);
});

test("late in the evening west of UTC, today is still the local date", (t) => {
  const out = check(t, "America/Los_Angeles", `
    const now = new Date(Date.UTC(2026, 10, 20, 7, 30));
    return d.today(now);`);
  if (out) assert.equal(out, "2026-11-19");
});

test("a day with a daylight-saving change is that many hours long", (t) => {
  const out = check(t, "Pacific/Auckland", `
    return [d.dayBounds("2026-09-27"), d.dayBounds("2026-04-05"), d.shiftKey("2026-09-26", 1)];`);
  if (!out) return;
  const [spring, autumn, next] = out;
  assert.equal(spring[1] - spring[0], 23 * 3600);
  assert.equal(autumn[1] - autumn[0], 25 * 3600);
  assert.equal(next, "2026-09-27");
});

test("a week runs Monday to Sunday around the day picked", (t) => {
  const out = check(t, "Europe/Berlin", `
    return { days: d.weekDays("2026-11-20"), bounds: d.weekBounds("2026-11-20") };`);
  if (!out) return;
  assert.deepEqual(out.days, ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"]);
  assert.equal(out.bounds.length, 8);
  assert.equal(out.bounds[0], Date.UTC(2026, 10, 15, 23) / 1000);
});

test("a detail sheet names the days its figures cover: the week's, or the one day", (t) => {
  // A week's app or site opened a sheet labelled with the picked day ("Wed, Dec 2") over the
  // whole week's time. This week ends on the day summer time ends, so it is 169 hours long.
  const out = check(t, "Europe/Berlin", `
    const w = d.weekBounds("2026-10-22");
    return { week: d.spanKeys(w[0], w[7]), day: d.spanKeys(...d.dayBounds("2026-10-25")) };`);
  if (!out) return;
  assert.deepEqual(out.week, ["2026-10-19", "2026-10-25"]);
  assert.deepEqual(out.day, ["2026-10-25", "2026-10-25"]);
});

test("only real dates are taken", (t) => {
  const out = check(t, "UTC", `return ["2026-02-30", "2026-1-5", "x", "2026-02-28"].map((k) => d.parseKey(k) !== null);`);
  if (out) assert.deepEqual(out, [false, false, false, true]);
});

// ---- what a device card says about the device's state (web/live.js) -----------------------------

const live = await import(pathToFileURL(path.join(here, "web", "live.js")).href);

test("only the parts whose newest status isn't ok are shown, by their own names", () => {
  const info = { statuses: [{ part: "extension", state: "no posts" }, { part: "usage access", state: "ok" },
    { part: "battery", state: "restricted" }, { part: "something new", state: "off" }, { part: "clock", state: "ahead" }] };
  assert.deepEqual(live.problems(info), ["Extension · no posts", "Battery · restricted", "something new · off", "Clock · ahead"]);
  assert.deepEqual(live.problems({}), []);
  assert.deepEqual(live.problems(undefined), []);
});

test("the card names every clock change of the day, in order", () => {
  // Only the last was shown: a clock put a day ahead and back again read as "-1d", a day back.
  assert.equal(live.clockJump([[1, "boot"], [2, "clock", "+1d"], [3, "clock", "-1d"]]), "+1d, -1d");
  assert.equal(live.clockJump([[2, "clock", "+2d 3h"], [3, "clock"], [4, "clock", "-45m"]]), "+2d 3h, -45m");
  assert.equal(live.clockJump([[1, "boot"]]), "");
  assert.equal(live.clockJump(undefined), "");
});

test("now is shown only while the device's newest stretch reaches the last two minutes", () => {
  const now = 1_800_000_000;
  const info = (until, seen = now - 5) => ({ last_seen: seen, now: { type: "app", app: "code", since: until - 60, until } });
  assert.equal(live.nowState(info(now - 10), now).app, "code");
  assert.equal(live.nowState(info(now - 4 * 3600), now), null); // a spool from the night, posted just now
  assert.equal(live.nowState(info(now - 10, now - 600), now), null); // not heard from lately
  assert.equal(live.nowState({ last_seen: now }, now), null);
});

// ---- what the People page says about each person (web/people.js) ------------------------------

const people = await import(pathToFileURL(path.join(here, "web", "people.js")).href);

test("People says no access for a name in the users file that isn't a monitor", () => {
  // Every name but the owner read "monitor", including one made with `user add` on the server and
  // never added on People, who got "No access" signing in.
  assert.equal(people.role({ name: "alex", owner: true, added: null, watches: true }), "you · owner");
  assert.equal(people.role({ name: "gran", owner: false, added: 1_800_000_000, watches: true }), "monitor");
  assert.equal(people.role({ name: "guest", owner: false, added: null, watches: false }), "no access");
});

// ---- the daily targets on the Day cards and the Rules page (web/targets.js) ----------------------

const targets = await import(pathToFileURL(path.join(here, "web", "targets.js")).href);

test("a target is typed as a parent would write it", () => {
  const cases = { "1h 30m": 5400, "1h30": 5400, "1H 30M": 5400, "90m": 5400, "90": 5400, "90 min": 5400, "1:30": 5400,
    "2h": 7200, "0": 0, "0m": 0, "24h": 86400, "": null, "  ": null };
  for (const [text, want] of Object.entries(cases)) assert.equal(targets.parseDuration(text), want, text);
  for (const bad of ["h", "m", "1.5h", "25h", "1h 30m 10s", "-1h", "abc", "1:75", "24:01"]) {
    assert.ok(Number.isNaN(targets.parseDuration(bad)), bad);
  }
  assert.deepEqual([5400, 7200, 2700, 0].map(targets.formatTarget), ["1h 30m", "2h", "45m", "0m"]);
  // What is shown is read back as the same target.
  for (const s of [0, 60, 3600, 5400, 86400]) assert.equal(targets.parseDuration(targets.formatTarget(s)), s);
});

test("a device's card draws the child's whole day against each target, its own part solid", () => {
  const set = [{ category: "Games", seconds: 3600 }, { category: "Video", seconds: 5400 }, { category: "Reading", seconds: 0 }];
  // The laptop played 40 minutes, the phone 30: 1h 10m of games against an hour.
  const rows = targets.targetRows(set, [["Games", 2400], ["Video", 600]], [["Games", 4200], ["Video", 600], ["", 900]], "2026-12-02");
  assert.deepEqual(rows, [
    { category: "Games", target: 3600, mine: 2400, total: 4200, over: true },
    { category: "Video", target: 5400, mine: 600, total: 600, over: false },
    { category: "Reading", target: 0, mine: 0, total: 0, over: false },
  ]);
  // Past the target the bar is as long as the time, and the target's line moves in.
  const games = targets.barParts(rows[0]);
  assert.equal(Math.round(games.line), 86);
  assert.equal(games.total, 100);
  assert.equal(Math.round(games.mine), 57);
  assert.deepEqual(targets.barParts(rows[1]), { mine: (100 * 600) / 5400, total: (100 * 600) / 5400, line: 100 });
  assert.deepEqual(targets.barParts(rows[2]), { mine: 0, total: 0, line: 0 });
  assert.deepEqual(targets.targetRows([], [["Games", 60]], [["Games", 60]], "2026-12-02"), []);
});

test("a target typed in small letters is still its category's", () => {
  // "games" beside rules that say "Games" stood at 0m all day, and its bar opened nothing.
  const day = [["Games", 9000], ["", 60]];
  assert.deepEqual(targets.targetRows([{ category: "games", seconds: 3600 }], day, day, "2026-12-02"),
    [{ category: "Games", target: 3600, mine: 9000, total: 9000, over: true }]);
  // Rules that spell it both ways make one category of it here.
  const both = [["Games", 600], ["games", 300]];
  assert.deepEqual(targets.targetRows([{ category: "GAMES", seconds: 3600 }], [["games", 300]], both, "2026-12-02"),
    [{ category: "Games", target: 3600, mine: 300, total: 900, over: false }]);
});

test("school days and the weekend each have their own target", () => {
  const set = [{ category: "Games", seconds: 1800, weekend: 7200 }, { category: "School", seconds: null, weekend: 0 },
    { category: "Video", seconds: 5400, weekend: null }, { category: "Social", seconds: 600 }];
  const day = [["Games", 3600], ["Video", 600]];
  const on = (key) => targets.targetRows(set, day, day, key).map((r) => [r.category, r.target, r.over]);
  // Friday 4 December 2026, Saturday the 5th, Sunday the 6th, Monday the 7th.
  const school = [["Games", 1800, true], ["Video", 5400, false], ["Social", 600, false]];
  const weekend = [["Games", 7200, false], ["School", 0, false], ["Social", 600, false]];
  assert.deepEqual(on("2026-12-04"), school);
  assert.deepEqual(on("2026-12-05"), weekend);
  assert.deepEqual(on("2026-12-06"), weekend);
  assert.deepEqual(on("2026-12-07"), school);
  assert.deepEqual(["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07"].map(targets.isWeekend), [false, true, true, false]);
});

// ---- the starter rules on the Rules page (web/starter.js) ---------------------------------------

const starter = await import(pathToFileURL(path.join(here, "web", "starter.js")).href);

// The hub's matching (Categories.matcher): case-insensitive, * and ?, a site its subdomains too.
function categoryOf(rules, kind, name) {
  const low = name.toLowerCase();
  const glob = (p) => new RegExp(`^${p.toLowerCase().replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".")}$`);
  const hit = rules.find((r) => r.kind === kind && (glob(r.pattern).test(low) || (kind === "site" && low.endsWith(`.${r.pattern.toLowerCase()}`))));
  return hit ? hit.category : null;
}

test("the starter rules put a child's usual games, video, social and school apps and sites where they belong", () => {
  const all = starter.missingStarter([]);
  const cases = [
    ["app", "steam.exe", "Games"], ["app", "steamwebhelper", "Games"], ["app", "RobloxPlayerBeta.exe", "Games"],
    ["app", "Roblox", "Games"], ["app", "Minecraft.Windows.exe", "Games"], ["app", "MinecraftLauncher.exe", "Games"],
    ["app", "EpicGamesLauncher.exe", "Games"], ["app", "FortniteClient-Win64-Shipping.exe", "Games"],
    ["site", "store.steampowered.com", "Games"], ["site", "www.roblox.com", "Games"],
    ["app", "YouTube", "Video"], ["app", "Netflix", "Video"], ["site", "m.youtube.com", "Video"], ["site", "twitch.tv", "Video"],
    ["app", "TikTok", "Social"], ["app", "com.discordapp.Discord", "Social"], ["app", "Discord.exe", "Social"],
    ["site", "www.instagram.com", "Social"], ["site", "discord.com", "Social"],
    ["app", "Classroom", "School"], ["site", "classroom.google.com", "School"], ["site", "docs.google.com", "School"],
    ["app", "code", null], ["site", "google.com", null], ["site", "notyoutube.com", null], ["app", "chrome.exe", null],
  ];
  for (const [kind, name, want] of cases) assert.equal(categoryOf(all, kind, name), want, name);
  for (const r of all) assert.match(r.category, /^(Games|Video|Social|School)$/);
});

test("the starter rules add only what isn't there, after the owner's own", () => {
  const own = [{ kind: "app", pattern: "Steam*", category: "Play" }, { kind: "app", pattern: " *ROBLOX* ", category: "Play" }];
  const added = starter.missingStarter(own);
  assert.equal(added.length, starter.STARTER.length - 1); // "Steam*" isn't the starter's "*steam*"
  assert.ok(!added.some((r) => r.kind === "app" && r.pattern === "*roblox*"));
  const rules = [...own, ...added];
  assert.equal(categoryOf(rules, "app", "steam.exe"), "Play"); // the owner's rule comes first and wins
  assert.deepEqual(starter.missingStarter(rules), []);
  added[0].category = "Changed";
  assert.equal(starter.STARTER[0].category, "Games"); // the rules on the page are copies
});

// ---- the Devices page's 7-day strip (web/coverage.js) -------------------------------------------

const coverage = await import(pathToFileURL(path.join(here, "web", "coverage.js")).href);

test("a day's column is filled as far as it was recorded, and amber where it wasn't", () => {
  const day = 86400;
  assert.deepEqual(coverage.coverageCell({ length: day, recorded: 43200, stopped: 0, nodata: 0 }, day),
    { recorded: 50, stopped: 0, nodata: 0, trouble: false });
  assert.deepEqual(coverage.coverageCell({ length: day, recorded: 21600, stopped: 8640, nodata: 4320 }, day),
    { recorded: 25, stopped: 10, nodata: 5, trouble: true });
  // Today, half gone, is half a column at most; a day off is empty, not amber.
  assert.deepEqual(coverage.coverageCell({ length: day / 2, recorded: day / 2, stopped: 0, nodata: 0 }, day).recorded, 50);
  assert.deepEqual(coverage.coverageCell({ length: day, recorded: 0, stopped: 0, nodata: 0 }, day),
    { recorded: 0, stopped: 0, nodata: 0, trouble: false });
  // A daylight-saving day is 25 hours long, and nothing overflows its column.
  assert.equal(coverage.coverageCell({ recorded: 90000 }, 90000).recorded, 100);
  assert.equal(coverage.coverageCell({ recorded: 100000 }, 90000).recorded, 100);
});

// ---- the Get page (web/get.js), in a small stand-in for the browser's DOM -----------------------

class FakeElement {
  constructor(tag) {
    Object.assign(this, { tag, attrs: {}, children: [], listeners: {}, className: "", textContent: "", value: "", style: {}, disabled: false });
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  append(...kids) { this.children.push(...kids); }
  replaceChildren(...kids) { this.children = kids; }
  focus() {}
  *walk() {
    yield this;
    for (const kid of this.children) if (kid instanceof FakeElement) yield* kid.walk();
  }
}

test("the Get page keeps the token on screen, with its own Copy, so it can be pasted into the installer", async () => {
  const root = new FakeElement("div");
  const copied = [];
  const token = "xrnmoni_0123abcd_" + "A".repeat(43);
  globalThis.location = { hash: "" };
  globalThis.document = {
    getElementById: () => root,
    createElement: (tag) => new FakeElement(tag),
    documentElement: { dataset: {} },
    baseURI: "https://hub.example/xrnmoni/get",
  };
  globalThis.localStorage = { getItem: () => null };
  Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async (t) => copied.push(t) } }, configurable: true });
  globalThis.fetch = async (_url, opts) => {
    const auth = opts.headers.Authorization;
    if (auth !== `Bearer ${token}`) return { ok: false, status: 401 };
    return { ok: true, status: 200, json: async () => ({ files: [{ kind: "Windows", name: "xrnmoni-windows.zip", size: 2048, sha256: "ab", href: "downloads/x" }] }) };
  };
  const settle = () => new Promise((r) => setTimeout(r, 0));
  await import(pathToFileURL(path.join(here, "web", "get.js")).href);
  await settle();
  const input = [...root.walk()].find((el) => el.tag === "input");
  assert.equal(input.attrs.type, "text"); // it shows what is typed: the parent is there, pasting it
  input.value = `  ${token} `;
  const form = [...root.walk()].find((el) => el.tag === "form");
  await form.listeners.submit({ preventDefault() {} });
  await settle();
  const cards = [...root.walk()].filter((el) => el.tag === "section" && el.className === "card hub");
  const shown = cards.map((card) => card.children.map((el) => el.textContent));
  assert.deepEqual(shown, [["Hub", "https://hub.example/xrnmoni", "Copy"], ["Token · one device", token, "Copy"]]);
  await cards[1].children[2].listeners.click();
  assert.deepEqual(copied, [token]);
});

test("a locked-out token says the minutes the hub gives, as the sign-in does", () => {
  // It always said "Locked for 15 min", however little of the lockout was left. In a node of its
  // own: the page above is loaded already, and a second import of it doesn't run it again.
  const script = `const FakeElement = ${FakeElement};
    const root = new FakeElement("div");
    globalThis.document = { getElementById: () => root, createElement: (tag) => new FakeElement(tag),
      documentElement: { dataset: {} }, baseURI: "https://hub.example/xrnmoni/get" };
    globalThis.localStorage = { getItem: () => null };
    globalThis.location = { hash: "" };
    globalThis.fetch = async (_url, opts) => (opts.headers.Authorization
      ? { ok: false, status: 429, headers: { get: (k) => (k === "Retry-After" ? "130" : null) } }
      : { ok: false, status: 401, headers: { get: () => null } });
    const settle = () => new Promise((r) => setTimeout(r, 0));
    await import(${JSON.stringify(pathToFileURL(path.join(here, "web", "get.js")).href)});
    await settle();
    [...root.walk()].find((el) => el.tag === "input").value = "xrnmoni_0123abcd_" + "B".repeat(43);
    await [...root.walk()].find((el) => el.tag === "form").listeners.submit({ preventDefault() {} });
    await settle();
    console.log(JSON.stringify([...root.walk()].find((el) => el.className === "msg").textContent));`;
  const out = execFileSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8" });
  assert.equal(JSON.parse(out), "Too many tries · 3 min");
});

test("the code after the # opens the Get page with the device's name, and leaves the address", () => {
  // What the dashboard's QR code opens on the phone being set up.
  const script = `const FakeElement = ${FakeElement};
    const root = new FakeElement("div");
    globalThis.document = { getElementById: () => root, createElement: (tag) => new FakeElement(tag), querySelector: () => new FakeElement("div"),
      documentElement: { dataset: {} }, baseURI: "https://hub.example/xrnmoni/get" };
    globalThis.localStorage = { getItem: () => null };
    globalThis.location = { hash: "#abcd-2345", pathname: "/xrnmoni/get", search: "" };
    const gone = [];
    globalThis.history = { replaceState: (_s, _t, to) => gone.push(to) };
    Object.defineProperty(globalThis, "navigator", { value: { userAgent: "Mozilla/5.0 (Linux; Android 15; K) Chrome/143.0.0.0 Mobile" }, configurable: true });
    const asked = [];
    const file = (kind) => ({ kind, name: kind, size: 2048, sha256: "ab", href: "downloads/" + kind });
    globalThis.fetch = async (url, opts) => {
      asked.push([url, opts.method || "GET", opts.headers.Authorization]);
      return { ok: true, status: 200, json: async () => (url === "api/setup" ? { device: "sam-phone", token: "xrnmoni_t" }
        : { files: [file("Windows"), file("Android")] }) };
    };
    await import(${JSON.stringify(pathToFileURL(path.join(here, "web", "get.js")).href)});
    await new Promise((r) => setTimeout(r, 20));
    const all = [...root.walk()];
    const text = (cls) => all.filter((el) => el.className === cls).map((el) => el.textContent);
    console.log(JSON.stringify({ asked, gone, title: all.find((el) => el.tag === "h1").textContent, kinds: text("kind"), buttons: text("button"),
      next: all.filter((el) => el.tag === "li").map((el) => el.textContent), folded: [...all.find((el) => el.tag === "details").walk()].filter((el) => el.className === "kind").map((el) => el.textContent) }));`;
  const out = JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8" }));
  assert.deepEqual(out.asked, [["api/setup", "POST", "Code ABCD2345"], ["api/downloads", "GET", "Bearer xrnmoni_t"]]);
  assert.deepEqual(out.gone, ["/xrnmoni/get"]);
  assert.equal(out.title, "sam-phone");
  assert.deepEqual(out.kinds, ["Android", "Windows"]); // this device's own first
  assert.deepEqual(out.folded, ["Windows"]);
  assert.deepEqual(out.buttons, ["Download", "Open in app", "Download"]);
  // "Open in app" before the app is there leads to a store that doesn't have it: what comes when is beside it.
  assert.deepEqual(out.next, ["Install", "Open in app", "Save"]);
});

test("a code whose device is set up already says so, not that it is wrong", () => {
  // Typed on a second device: "wrong" would have it typed again and again, and it is right.
  const script = `const FakeElement = ${FakeElement};
    const root = new FakeElement("div");
    const msg = new FakeElement("div");
    globalThis.document = { getElementById: () => root, createElement: (tag) => new FakeElement(tag), querySelector: () => msg,
      documentElement: { dataset: {} }, baseURI: "https://hub.example/xrnmoni/get" };
    globalThis.localStorage = { getItem: () => null };
    globalThis.location = { hash: "#ABCD-2345", pathname: "/xrnmoni/get", search: "" };
    globalThis.history = { replaceState() {} };
    const asked = [];
    globalThis.fetch = async (url) => { asked.push(url); return { ok: false, status: 410, headers: { get: () => null } }; };
    await import(${JSON.stringify(pathToFileURL(path.join(here, "web", "get.js")).href)});
    await new Promise((r) => setTimeout(r, 20));
    console.log(JSON.stringify([msg.textContent, asked]));`;
  assert.deepEqual(JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8" })), ["Code already used", ["api/setup"]]);
});

// ---- the dashboard (web/app.js), in the same stand-in, in a node of its own ------------------------

// Opens the dashboard at [hash] with [answers] by path and runs [code]; what that returns. [code] has
// text(el), byClass(name), button(label) (the last with it), settle() (20 ms), blip() (the hub gone and
// back) and midnight(); say["PUT api/x"] = [status, body] answers that request so. Each other PUT is
// answered as saved. The page's own timers run a hundred times as fast. [down]: the hub is gone at first.
function onPage(hash, answers, code, down = false) {
  const script = `const FakeElement = ${FakeElement};
    class El extends FakeElement {
      constructor(tag) { super(tag); this.dataset = {}; this.hidden = false; this.classList = { add() {}, remove() {}, toggle() {} }; }
      setAttribute(k, v) { super.setAttribute(k, v); if (k === "disabled") this.disabled = true; }
      own(kids) { for (const kid of kids) if (kid instanceof El) { kid.remove(); kid.parent = this; } return kids; }
      append(...kids) { super.append(...this.own(kids.flat())); }
      prepend(...kids) { this.children.unshift(...this.own(kids)); }
      replaceChildren(...kids) { for (const kid of this.children) if (kid instanceof El) kid.parent = null; super.replaceChildren(...this.own(kids)); }
      replaceWith(...kids) { const { parent } = this; const i = parent.children.indexOf(this); this.own(kids); parent.children.splice(i, 1, ...kids); this.parent = null; for (const kid of kids) kid.parent = parent; }
      remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
      querySelector(sel) { return [...this.walk()].slice(1).find((el) => el.className === sel.slice(1)) || null; }
      scrollIntoView() {}
      get isConnected() { return this === root || !!this.parent && this.parent.isConnected; }
    }
    const root = new El("div");
    const listening = {};
    globalThis.document = { getElementById: () => root, createElement: (tag) => new El(tag), createElementNS: (_, tag) => new El(tag),
      documentElement: { dataset: {} }, querySelectorAll: () => [], addEventListener: (type, fn) => (listening[type] = fn), hidden: false, baseURI: "https://hub.example/xrnmoni/" };
    globalThis.localStorage = { getItem: () => null, setItem() {} };
    globalThis.location = { hash: ${JSON.stringify(hash)} };
    globalThis.window = { addEventListener: (type, fn) => (listening[type] = fn) };
    globalThis.history = { replaceState: (_state, _title, to) => (location.hash = to) };
    const every = [];
    globalThis.setInterval = (fn) => every.push(fn);
    const later = setTimeout;
    globalThis.setTimeout = (fn, ms) => later(fn, ms / 100);
    const RealDate = Date;
    let ahead = 0;
    globalThis.Date = class extends RealDate {
      constructor(...given) { super(...(given.length ? given : [RealDate.now() + ahead])); }
      static now() { return RealDate.now() + ahead; }
    };
    const answers = ${JSON.stringify(answers)};
    const say = {};
    let down = ${down};
    let back = false;
    const polls = [];
    globalThis.fetch = async (url, opts = {}) => {
      if (down) throw new TypeError("Failed to fetch");
      const path = url.split("?")[0];
      if (path === "api/changes" && !back) return new Promise((_, fail) => polls.push(fail));
      if (path === "api/changes") { back = false; return { ok: true, status: 200, json: async () => ({ seq: 1 }) }; }
      const [status, body] = say[(opts.method || "GET") + " " + path] || [200, answers[path]];
      return { ok: status < 400, status, headers: { get: () => '"1"' }, text: async () => (typeof body === "string" ? body : ""), json: async () => body };
    };
    const settle = (ms = 20) => new Promise((r) => later(r, ms));
    const blip = async () => {
      down = true;
      for (const fail of polls.splice(0)) fail(new TypeError("Failed to fetch"));
      await settle(80);
      down = false;
      back = true;
      await settle(160);
    };
    const midnight = async () => { ahead += 86400000; every[0](); await settle(); };
    const text = (el) => (el.textContent || "") + el.children.map((kid) => (typeof kid === "string" ? kid : text(kid))).join("");
    const all = () => [...root.walk()];
    const byClass = (name) => all().filter((el) => el.className === name);
    const button = (label) => all().filter((el) => el.tag === "button" && text(el) === label).at(-1);
    await import(${JSON.stringify(pathToFileURL(path.join(here, "web", "app.js")).href)});
    await settle();
    const out = await (async () => { ${code} })();
    console.log(JSON.stringify(out));
    process.exit(0);`;
  return JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8" }));
}

const device = (name, active) => ({
  device: name, os: "linux", active, totals: { app: active }, apps: [["code", active, null]], sites: [], categories: [["", active]],
  first: 0, last: active, sittings: 1, longest: [0, active], nodata: 0, segments: [], web: [], marks: [], gaps: [],
});
const HUB = { devices: [], now: 1794000000, seq: 1, owner: true };

test("an hour on two devices at once is an hour in the day's figure, and each device keeps its own", () => {
  const out = onPage("#d=2026-11-04", {
    "api/devices": HUB, "api/targets": { targets: [] },
    "api/day": { active: 3600, devices: [device("laptop", 3600), device("phone", 3600)] },
  }, `return [text(byClass("hero")[0].children[0]), text(byClass("per")[0])];`);
  assert.deepEqual(out, ["1h 0m", "laptop 1h 0mphone 1h 0m"]);
});

test("the week's figure, its columns and its table count that hour once too", () => {
  const both = { laptop: device("laptop", 3600), phone: device("phone", 3600) };
  const out = onPage("#v=week&d=2026-11-04", {
    "api/devices": HUB,
    "api/day": { active: 3600, categories: [["", 3600]], devices: Object.values(both) },
    "api/days": { days: Array.from({ length: 7 }, (_, i) => (i === 2 ? { active: 3600, devices: both } : { active: 0, devices: {} })) },
  }, `const rows = all().filter((el) => el.tag === "tr").map((row) => row.children.map(text));
    return { hero: text(byClass("hero")[0].children[0]), wednesday: rows[3].slice(1), week: rows.at(-1).slice(1),
      cap: byClass("cap").map(text), height: byClass("stack")[2].style.height };`);
  assert.equal(out.hero, "1h 0m");
  assert.deepEqual(out.wednesday, ["1h 0m", "1h 0m", "1h 0m"]);
  assert.deepEqual(out.week, ["1h 0m", "1h 0m", "1h 0m"]);
  assert.deepEqual(out.cap, ["1h"]);
  assert.equal(out.height, "100%"); // of an axis an hour high
});

test("saving the rules says Saved on the page drawn again after it, until the next change", () => {
  const out = onPage("#v=rules", {
    "api/devices": HUB, "api/targets": { targets: [] }, "api/day": { active: 0, devices: [] },
    "api/categories": { rules: [{ kind: "app", pattern: "code", category: "School" }] },
  }, `const said = () => byClass("msg").map(text); // the targets' first, then the rules'
    const before = said();
    const old = button("Save");
    button("Add").listeners.click();
    await old.listeners.click();
    await settle();
    const saved = [said(), button("Save") !== old];
    button("Add").listeners.click();
    return { before, saved, changed: said() };`);
  assert.deepEqual(out, { before: ["", ""], saved: [["", "Saved"], true], changed: ["", ""] });
});

test("a QR code is the one its text makes, whatever its length", async () => {
  const { qr } = await import(pathToFileURL(path.join(here, "web", "qr.js")).href);
  const { createHash } = await import("node:crypto");
  const sum = (text) => createHash("sha256").update(qr(text).map((r) => r.map(Number).join("")).join("\n")).digest("hex").slice(0, 16);
  // Each of these was read back by ZXing without one error to correct, in versions 4, 7 and 10.
  const link = "https://hub.example.net/xrnmoni/get#ABCD-2345";
  assert.equal(qr(link).length, 33);
  assert.deepEqual([link, `${link}?${"a".repeat(70)}`, `${link}?${"a".repeat(150)}`].map(sum), ["2cea6845060f12ea", "d7a8e180d6b79593", "32778027f70bcaee"]);
  assert.equal(qr("a".repeat(214)), null); // more than version 10 holds
});

test("a setup code is taken however it is typed, and a token isn't one", async () => {
  const { appLink, kindFor, NEXT, setupCode } = await import(pathToFileURL(path.join(here, "web", "setup.js")).href);
  for (const typed of ["ABCD2345", "abcd-2345", " ABCD 2345 "]) assert.equal(setupCode(typed), "ABCD2345");
  for (const typed of ["", null, "ABCD-234", "ABCD-2341", "ABCO-2345", "UBCD-2345", `xrnmoni_0a1b2c3d_${"x".repeat(43)}`]) assert.equal(setupCode(typed), null);
  assert.equal(kindFor("Mozilla/5.0 (Linux; Android 15; K) AppleWebKit/537.36 Chrome/143.0.0.0 Mobile"), "Android");
  assert.equal(kindFor("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/143.0.0.0 Edg/143.0.0.0"), "Windows");
  assert.equal(kindFor("Mozilla/5.0 (X11; Linux x86_64) Chrome/143.0.0.0"), "Linux");
  assert.equal(kindFor("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)"), null);
  // What is in the zip, by the name it has there.
  assert.ok(NEXT.Windows.some((step) => step.split(" › ").join("/") === "windows/install.bat" && existsSync(path.join(here, "..", "windows", "install.bat"))));
  assert.equal(appLink("https://hub.example.net/xrnmoni", "xrnmoni_1_a-b"),
    "intent://setup?hub=https%3A%2F%2Fhub.example.net%2Fxrnmoni&token=xrnmoni_1_a-b#Intent;scheme=xrnmoni;package=com.xern.xrnmoni;end");
});

test("an empty hub shows no null on Rules, and its Day leads to the first device", () => {
  const empty = { "api/devices": { devices: [], user: "alex", owner: true }, "api/day": { devices: [], active: 0 },
    "api/categories": { rules: [] }, "api/targets": { targets: [] } };
  // replaceChildren(null) writes "null" on a real page; the stand-in keeps it as a child.
  assert.equal(onPage("#v=rules", empty, "return all().some((el) => el.children.includes(null));"), false);
  assert.deepEqual(onPage("#v=day", empty, "return byClass('button').map(text);"), ["Add a device"]);
});

test("a device older than the hub's download for it says so", async () => {
  const { update } = await import(pathToFileURL(path.join(here, "web", "live.js")).href);
  const files = [{ kind: "Windows", version: "1.10.0" }, { kind: "Android", version: "0.3.0" }, { kind: "Linux", version: null }];
  assert.equal(update({ os: "windows", version: "1.9.3" }, files), "1.10.0"); // by number: as text 1.9 comes after 1.10
  assert.equal(update({ os: "windows", version: "1.10.0" }, files), null);
  assert.equal(update({ os: "windows", version: "1.10.1" }, files), null);
  assert.equal(update({ os: "android", version: "0.2.4" }, files), "0.3.0");
  for (const info of [undefined, { os: "linux", version: "1.0.0" }, { os: "windows", version: null }]) assert.equal(update(info, files), null);
});

const DEVICES = {
  "api/devices": { devices: ["old-pc", "sam-phone"].map((d) => ({ device: d, os: "android", last_seen: 1793999000, statuses: [] })), now: 1794000000, seq: 1, owner: true },
  "api/tokens": { tokens: ["old-pc", "sam-phone"].map((d, i) => ({ id: `0000000${i}`, device: d, created: 1, last_seen: 1793999000 })) },
  "api/coverage": { devices: [] }, "api/downloads": { files: [] },
};

test("a setup card stays until its page is left: past a dropped network, midnight, another device's card and Remove", () => {
  // It went with every redraw: a phone's network blip redrew the page seconds later, and its code,
  // shown only once, was gone.
  const out = onPage("#v=devices", DEVICES, `const codes = () => byClass("code").map(text);
    const add = async (device, code) => {
      say["POST api/tokens"] = [200, { id: code, device, token: "xrnmoni_t", code, code_s: 172800 }]; // midnight() is a day later
      await all().find((el) => el.tag === "form").listeners.submit({ preventDefault() {} });
    };
    await add("sam-laptop", "ABCD2345");
    const shown = codes();
    await blip();
    const dropped = codes();
    await midnight();
    const nextDay = codes();
    const remove = button("Remove");
    remove.listeners.click();
    await remove.listeners.click();
    await settle();
    const removed = codes();
    await add("sam-tablet", "EFGH6789");
    return { shown, dropped, nextDay, removed, two: codes(), left: byClass("name").map(text) };`);
  const one = ["ABCD-2345"];
  assert.deepEqual(out, { shown: one, dropped: one, nextDay: one, removed: one, two: ["EFGH-6789", "ABCD-2345"],
    left: ["old-pc", "sam-laptop", "sam-tablet"] });
});

test("rules and targets not saved yet stay past a dropped network and midnight, and past saving the other", () => {
  const out = onPage("#v=rules", {
    "api/devices": HUB, "api/targets": { targets: [{ category: "Games", seconds: 3600, weekend: 7200 }] }, "api/day": { active: 0, devices: [] },
    "api/categories": { rules: [{ kind: "app", pattern: "code", category: "School" }] },
  }, `const rows = () => [byClass("rule target").length, byClass("rule").length]; // targets, rules
    const [targets, rules] = byClass("actions").map((el) => el.children);
    const buttonOf = (kids, label) => kids.find((el) => text(el) === label);
    buttonOf(targets, "Add").listeners.click();
    buttonOf(rules, "Add").listeners.click();
    const before = rows();
    await blip();
    const dropped = rows();
    await midnight();
    const nextDay = rows();
    await buttonOf(rules, "Save").listeners.click();
    await settle();
    return { before, dropped, nextDay, saved: rows() };`);
  assert.deepEqual(out, { before: [2, 2], dropped: [2, 2], nextDay: [2, 2], saved: [2, 1] }); // the empty rule isn't one to save
});

test("rules changed on another page meanwhile are said to be, and this page's stay until saved anyway", () => {
  for (const [which, path] of [[0, "api/targets"], [1, "api/categories"]]) {
    const out = onPage("#v=rules", {
      "api/devices": HUB, "api/targets": { targets: [{ category: "Games", seconds: 3600, weekend: 7200 }] }, "api/day": { active: 0, devices: [] },
      "api/categories": { rules: [{ kind: "app", pattern: "code", category: "School" }] },
    }, `const card = () => byClass("actions")[${which}];
      const save = () => card().children.find((el) => el.className === "primary");
      const inputs = () => all().filter((el) => el.tag === "input").length;
      card().children[0].listeners.click(); // Add
      const typed = inputs();
      const last = all().filter((el) => el.tag === "input").at(${which} ? -1 : 2);
      const matched = [];
      const real = fetch;
      globalThis.fetch = (url, opts = {}) => { if (opts.method === "PUT") matched.push(opts.headers["If-Match"]); return real(url, opts); };
      say["PUT ${path}"] = [412, "changed since"];
      await save().listeners.click();
      await settle();
      const refused = [inputs() === typed, text(card().children.at(-1)), text(save()), save().disabled];
      delete say["PUT ${path}"];
      await save().listeners.click();
      await settle();
      return { refused, matched, after: [text(card().children.at(-1)), text(save()), save().disabled] };`);
    assert.deepEqual(out, { refused: [true, "Changed elsewhere", "Save anyway", false], matched: ['"1"', "*"], after: ["Saved", "Save", true] }, path);
  }
});

test("a page that couldn't be read is read again once the hub answers", () => {
  const out = onPage("#v=devices", { ...DEVICES, "api/categories": { rules: [] }, "api/targets": { targets: [] }, "api/day": { active: 0, devices: [] } }, `down = true;
    location.hash = "#v=rules";
    listening.hashchange();
    await settle();
    const failed = byClass("error").map(text);
    await blip();
    return { failed, after: byClass("error").length, rules: all().filter((el) => el.tag === "h3").map(text) };`);
  assert.deepEqual(out, { failed: ["Server unreachable"], after: 0, rules: ["Targets", "Rules"] });
});

test("New code gives the device there another code, and Connected waits for a post with a token it gave", () => {
  // The device goes on posting with the token it had, and "heard from since" alone said Connected at
  // once, before the code was typed anywhere. An installer only asking about its token isn't the
  // device either: the install may still fail, and the code is good for another try until then.
  const out = onPage("#v=devices", DEVICES, `const card = () => byClass("made").map((el) => el.children[0].children); // name, address, code, its label, its buttons
    const said = () => [...card().map((kids) => kids.map(text)), all().filter((el) => el.attrs.class === "qr").length];
    const posted = [];
    const real = fetch;
    globalThis.fetch = (url, opts = {}) => { if (opts.method === "POST") posted.push(JSON.parse(opts.body)); return real(url, opts); };
    const heard = (id, code, used) => [200, { tokens: [{ id, device: "sam-phone", created: 1, last_seen: 4e9, code, used }] }];
    say["POST api/tokens"] = [200, { id: "0000000b", device: "sam-phone", token: "xrnmoni_t", code: "ABCD2345", code_s: 3600 }];
    const again = button("New code");
    await again.listeners.click();
    const asked = [text(again), posted.length];
    say["GET api/tokens"] = heard("00000001", "00000001", true); // the token it had
    await again.listeners.click();
    await settle(120);
    const waiting = said();
    say["GET api/tokens"] = heard("0000000b", "0000000b", false); // only asked about
    await settle(120);
    const checked = said();
    say["GET api/tokens"] = heard("0000000c", "0000000b", true); // the one the code gave, posting
    await settle(120);
    const connected = said();
    const labels = byClass("btns").at(-1).children.map(text);
    say["POST api/tokens"] = [409, "sam-phone is in use"];
    all().find((el) => el.attrs["aria-label"] === "Device name").value = "sam-phone";
    const form = all().find((el) => el.tag === "form");
    await form.listeners.submit({ preventDefault() {} });
    return { asked, posted, waiting, checked, connected, labels, refused: text(form.children.at(-1)) };`);
  const waiting = [["sam-phone", "https://hub.example/xrnmoni/get", "ABCD-2345", "One device", "Copy linkWaiting · 60 min"], 1];
  assert.deepEqual(out, {
    asked: ["New code?", 0], posted: [{ device: "sam-phone", again: true }, { device: "sam-phone" }],
    waiting, checked: waiting, connected: [["sam-phone", "Connected"], 0],
    labels: ["New code", "Revoke", "Remove"], refused: "sam-phone is in use",
  });
});

test("a device whose quiet is explained says since when it is off or asleep, not nothing", () => {
  const now = new Date();
  const at = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 5).getTime() / 1000;
  const info = (name, more) => ({ device: name, os: "windows", last_seen: at, now: null, silent: null, rest: null, statuses: [], ...more });
  const quiet = (name) => ({ ...device(name, 0), totals: {}, apps: [], categories: [] });
  const out = onPage("", {
    "api/devices": { devices: [info("laptop", { rest: { type: "off", since: at } }), info("phone", { rest: { type: "asleep", since: at } }),
      info("pc", { rest: { type: "asleep", since: at }, last_seen: now.getTime() / 1000, now: { type: "idle", since: at, until: now.getTime() / 1000 } })], now: now.getTime() / 1000, seq: 1, owner: true },
    "api/targets": { targets: [] }, "api/day": { active: 60, devices: [quiet("laptop"), quiet("phone"), { ...device("pc", 60), segments: [[at, at + 60, "app", "code", null]] }] },
  }, `return byClass("now").map(text);`);
  assert.deepEqual(out, ["Idle", "Off since 00:05", "Asleep since 00:05"]);
});

test("a device removed since is no longer the one shown, and one that joined can be picked", () => {
  // After Remove, the Day it had been picked on said No data under "All devices": the address still
  // named it. And a device's first post drew its card but not its name in the picker.
  const named = (...names) => ({ ...DEVICES["api/devices"], devices: names.map((d) => ({ device: d, os: "linux", last_seen: 1793999000, statuses: [] })) });
  const out = onPage("#dev=old-pc&d=2026-11-04", { ...DEVICES, "api/targets": { targets: [] }, "api/day": { active: 0, devices: [] }, "api/devices": named("sam-phone") }, `
    const asked = [];
    const real = fetch;
    globalThis.fetch = (url, opts) => { if (url.startsWith("api/day")) asked.push(new URLSearchParams(url.split("?")[1]).get("device")); return real(url, opts); };
    const picked = () => all().filter((el) => el.tag === "option").map(text);
    const first = [location.hash, picked()];
    say["GET api/devices"] = [200, ${JSON.stringify(named("sam-laptop", "sam-phone"))}];
    await blip();
    return { first, asked, then: picked() };`);
  assert.deepEqual(out, { first: ["#d=2026-11-04", ["All devices", "sam-phone"]], asked: [null], then: ["All devices", "sam-laptop", "sam-phone"] });
});

test("a target's bar, and a week by category, have an hour on two devices at once as one hour", () => {
  const video = (name) => ({ ...device(name, 3600), categories: [["Video", 3600]], segments: [[0, 3600, "app", "vlc", "Video"]] });
  const both = [video("laptop"), video("phone")];
  const answers = {
    "api/devices": { ...HUB, devices: ["laptop", "phone"].map((d) => ({ device: d, os: "linux", last_seen: 1793999000, statuses: [] })) },
    "api/targets": { targets: [{ category: "Video", seconds: 5400, weekend: 5400 }] },
    "api/day": { active: 3600, categories: [["Video", 3600]], devices: both },
    "api/days": { days: Array.from({ length: 7 }, (_, i) => (i === 2 ? { active: 3600, categories: [["Video", 3600]], devices: { laptop: both[0], phone: both[1] } } : { active: 0, categories: [], devices: {} })) },
  };
  const bars = 'return all().filter((el) => el.className.startsWith("row target")).map((el) => text(el.children.at(-1)));';
  assert.deepEqual(onPage("#d=2026-11-04", answers, bars), ["1h 0m / 1h 30m", "1h 0m / 1h 30m"]);
  assert.deepEqual(onPage("#v=week&d=2026-11-04&c=cat", answers, `const rows = all().filter((el) => el.tag === "tr").map((row) => row.children.map(text));
    return { wednesday: rows[3].slice(1), week: rows.at(-1).slice(1), category: byClass("row cat").map(text) };`),
  { wednesday: ["1h 0m", "1h 0m"], week: ["1h 0m", "1h 0m"], category: ["Video100%1h 0m"] });
});

test("a page opened while the hub is down opens once it answers", () => {
  // It said Server unreachable for good: a phone's browser reopening the page before the Wi-Fi was
  // back stayed so until somebody reloaded it.
  const out = onPage("#v=devices", DEVICES, `const first = byClass("error").map(text);
    down = false;
    await settle(120);
    return { first, after: byClass("error").length, devices: byClass("name").map(text) };`, true);
  assert.deepEqual(out, { first: ["Server unreachable"], after: 0, devices: ["old-pc", "sam-phone"] });
});

test("a list opened with its +N stays open while the day redraws, until another day", () => {
  const apps = Array.from({ length: 11 }, (_, i) => [`app${i}`, 600 - i, null]);
  const out = onPage("#d=2026-11-04", {
    "api/devices": { ...HUB, devices: [{ device: "laptop", os: "linux", last_seen: 1793999000, statuses: [] }] }, "api/targets": { targets: [] },
    "api/day": { active: 3600, categories: [], devices: [{ ...device("laptop", 3600), apps, sites: apps }] },
  }, `const rows = () => [byClass("row").length, byClass("more").map(text)];
    const first = rows();
    byClass("more")[0].listeners.click(); // the apps'
    const open = rows();
    await blip();
    const redrawn = rows();
    location.hash = "#d=2026-11-03";
    listening.hashchange();
    await settle();
    return { first, open, redrawn, next: rows() };`);
  assert.deepEqual(out, { first: [16, ["+3", "+3"]], open: [19, ["+3"]], redrawn: [19, ["+3"]], next: [16, ["+3", "+3"]] });
});

test("a sign-out that didn't happen says so, and leaves the page", () => {
  // With the hub out of reach, or its disk full, the sign-in page came up all the same, and the next
  // reload was signed in again.
  const out = onPage("#v=devices", DEVICES, `const at = () => [byClass("signin").length, ...byClass("banner").filter((el) => !el.hidden).map(text)];
    const button = () => all().find((el) => el.attrs["aria-label"] === "Sign out");
    say["DELETE api/session"] = [503, "signed-out.json can't be written"];
    await button().listeners.click();
    const full = at();
    await settle(60);
    const later = at();
    down = true;
    await button().listeners.click();
    const away = at();
    down = false;
    delete say["DELETE api/session"];
    await button().listeners.click();
    return { full, later, away, out: at()[0] };`);
  assert.deepEqual(out, { full: [0, "Not signed out · Error 503"], later: [0], away: [0, "Not signed out · Server unreachable"], out: 1 });
});

test("Hub not answering goes as soon as the hub does answer", () => {
  // The question after a failed one was the usual long wait, which the hub answers after 25 s: the
  // banner stood half a minute over a hub that was there.
  const out = onPage("#v=devices", DEVICES, `const waits = [];
    const real = fetch;
    globalThis.fetch = (url, opts) => { if (url.startsWith("api/changes")) waits.push(new URLSearchParams(url.split("?")[1]).get("wait")); return real(url, opts); };
    await blip();
    return { back: waits.at(-2), after: waits.at(-1), banner: byClass("banner")[0].hidden };`);
  assert.deepEqual(out, { back: "0", after: "25", banner: true });
});

test("a page nobody is looking at is drawn when it is looked at again, not each time a device posts", () => {
  const out = onPage("", { "api/devices": HUB, "api/targets": { targets: [] }, "api/day": { active: 0, categories: [], devices: [] } }, `let drawn = 0;
    const real = fetch;
    globalThis.fetch = (url, opts) => { if (url.startsWith("api/day")) drawn += 1; return real(url, opts); };
    document.hidden = true;
    await blip();
    const hidden = drawn;
    document.hidden = false;
    listening.visibilitychange();
    await settle();
    return { hidden, seen: drawn };`);
  assert.deepEqual(out, { hidden: 0, seen: 1 });
});

test("a page nobody is looking at asks the hub nothing until it is looked at again", () => {
  // Each post answered its question and it asked the next, all day long.
  const out = onPage("", { "api/devices": HUB, "api/targets": { targets: [] }, "api/day": { active: 0, categories: [], devices: [] } }, `const real = fetch;
    let asked = 0, drawn = 0, seq = 1, post;
    globalThis.fetch = async (url, opts) => {
      if (url.startsWith("api/day?")) drawn += 1;
      if (!url.startsWith("api/changes")) return real(url, opts);
      asked += 1;
      await new Promise((r) => (post = r));
      return { ok: true, status: 200, json: async () => ({ seq: (seq += 1) }) };
    };
    await blip();
    post(); // the hub is back
    await settle(60);
    document.hidden = true;
    const before = [asked, drawn];
    for (let i = 0; i < 3; i += 1) { post(); await settle(); }
    const hidden = [asked - before[0], drawn - before[1]];
    document.hidden = false;
    listening.visibilitychange();
    await settle();
    post();
    await settle(60);
    return { hidden, seen: [asked - before[0], drawn - before[1]] };`);
  assert.deepEqual(out, { hidden: [0, 0], seen: [2, 1] }); // drawn at once, and not again for what it missed
});

test("today is drawn again as a device posts, this week only once a minute", () => {
  // Seven days of every device were added up again at each post, a second or more of work on the
  // phone that is the hub, for figures shown in whole minutes.
  const week = { "api/devices": HUB, "api/targets": { targets: [] }, "api/day": { active: 0, categories: [], devices: [] },
    "api/days": { days: Array.from({ length: 7 }, () => ({ active: 0, categories: [], devices: {} })) } };
  const drawn = (hash) => onPage(hash, week, `const real = fetch;
    let drawn = 0, seq = 1, post;
    globalThis.fetch = async (url, opts) => {
      if (!url.startsWith("api/changes")) { if (url.startsWith("api/day?")) drawn += 1; return real(url, opts); }
      await new Promise((r) => (post = r));
      return { ok: true, status: 200, json: async () => ({ seq: (seq += 1) }) };
    };
    await blip(); // the wait already begun ends; the next is the one above, whose first answer says the hub is back
    post();
    await settle(60);
    const at = [drawn = 0];
    for (let i = 0; i < 3; i += 1) { post(); await settle(60); }
    at.push(drawn);
    every[1](); // the minute's
    await settle();
    return [...at, drawn];`);
  assert.deepEqual({ day: drawn(""), week: drawn("#v=week") }, { day: [0, 3, 4], week: [0, 0, 1] });
});

test("a code that ran out leaves its card, and the device can still connect", () => {
  // The card said Code expired under a code and a QR code as good to look at as before.
  const out = onPage("#v=devices", DEVICES, `const card = () => [byClass("code").length, byClass("qr").length + all().filter((el) => el.attrs.class === "qr").length, byClass("made").map(text)];
    say["POST api/tokens"] = [200, { id: "0000000b", device: "sam-tablet", token: "xrnmoni_t", code: "ABCD2345", code_s: 3600 }];
    await all().find((el) => el.tag === "form").listeners.submit({ preventDefault() {} });
    const first = card().slice(0, 2);
    ahead += 3601000;
    await settle(120);
    const expired = card();
    // It was typed in its last minute, and the installer ran after it.
    say["GET api/tokens"] = [200, { tokens: [{ id: "0000000c", device: "sam-tablet", created: 1, last_seen: 1794003700, code: "0000000b", used: true }] }];
    await settle(120);
    return { first, expired, then: card() };`);
  assert.deepEqual(out, { first: [1, 1], expired: [0, 0, ["sam-tabletCode expired"]], then: [0, 0, ["sam-tabletConnected"]] });
});

test("a scanned code that met no network is there to try again", () => {
  // It leaves the address at once, so after Server unreachable it had to be scanned or typed again.
  const script = `const FakeElement = ${FakeElement};
    const root = new FakeElement("div");
    const msg = new FakeElement("div");
    globalThis.document = { getElementById: () => root, createElement: (tag) => new FakeElement(tag), querySelector: () => msg,
      documentElement: { dataset: {} }, baseURI: "https://hub.example/xrnmoni/get" };
    globalThis.localStorage = { getItem: () => null };
    globalThis.location = { hash: "#ABCD-2345", pathname: "/xrnmoni/get", search: "" };
    globalThis.history = { replaceState() {} };
    globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
    await import(${JSON.stringify(pathToFileURL(path.join(here, "web", "get.js")).href)});
    await new Promise((r) => setTimeout(r, 20));
    console.log(JSON.stringify([msg.textContent, [...root.walk()].find((el) => el.tag === "input").value]));`;
  assert.deepEqual(JSON.parse(execFileSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8" })), ["Server unreachable", "ABCD-2345"]);
});
