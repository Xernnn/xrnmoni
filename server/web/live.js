// What the dashboard says about a device's state right now, from what the hub sent and the time:
// no DOM here, so node can test it (server/test_web.mjs).

export const ONLINE_S = 120;

const PARTS = {
  agent: "Agent",
  bridge: "Browser bridge",
  extension: "Extension",
  "usage access": "Usage access",
  notifications: "Notifications",
  battery: "Battery",
  autostart: "Autostart",
  clock: "Clock",
};

// Heard from within the last two minutes.
export function online(info, now) {
  return !!info && info.last_seen != null && now - info.last_seen < ONLINE_S;
}

// The parts whose newest status isn't "ok", each as "Part · state".
export function problems(info) {
  return ((info && info.statuses) || [])
    .filter((s) => s.state && s.state !== "ok")
    .map((s) => `${PARTS[s.part] || s.part} · ${s.state}`);
}

// The version the hub's downloads hold for this device when it is newer than the device's own, or
// null: each part a number, so 1.10.0 is newer than 1.9.0.
export function update(info, files) {
  const file = (files || []).find((f) => f.kind.toLowerCase() === ((info && info.os) || "").toLowerCase());
  if (!file || !file.version || !info.version) return null;
  const [have, held] = [info.version, file.version].map((v) => v.split(".").map(Number));
  for (let i = 0; i < Math.max(have.length, held.length); i++) {
    if ((held[i] || 0) !== (have[i] || 0)) return (held[i] || 0) > (have[i] || 0) ? file.version : null;
  }
  return null;
}

// Every clock jump of the day, in order ("+1d, -1d"), or "". The last alone hid a clock set
// ahead and back again.
export function clockJump(marks) {
  return (marks || []).filter((m) => m[1] === "clock" && m[2]).map((m) => m[2]).join(", ");
}

// What the device is doing now: its newest stretch, while it is heard from and that stretch reaches
// the last two minutes. An agent emptying its spool after a night offline is heard from, but what it
// sends is hours old.
export function nowState(info, now) {
  const n = info && info.now;
  if (!n || !online(info, now) || n.until == null || now - n.until > ONLINE_S) return null;
  return n;
}
