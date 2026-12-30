// The daily targets per category, agreed with the child and drawn on the Day cards: no DOM here,
// so node can test it (server/test_web.mjs). A target blocks nothing; past it, the bar turns amber.
import { parseKey } from "./dates.js";

// What the owner types for a target: "1h 30m", "1h30", "90m", "90" (minutes), "1:30" or "2h".
// "" is no target (null); anything else, or more than a day, is NaN.
export function parseDuration(text) {
  const t = String(text ?? "").trim().toLowerCase().replace(/\s+/g, "");
  if (!t) return null;
  let s = NaN;
  let m = /^(\d{1,2}):([0-5]\d)$/.exec(t);
  if (m) s = Number(m[1]) * 3600 + Number(m[2]) * 60;
  else if ((m = /^(?:(\d{1,2})h)?(?:(\d{1,4})(?:m|min)?)?$/.exec(t)) && (m[1] || m[2])) {
    s = Number(m[1] || 0) * 3600 + Number(m[2] || 0) * 60;
  }
  return s <= 86400 ? s : NaN;
}

// A target as the owner would write it: "1h 30m", "2h", "45m", "0m".
export function formatTarget(s) {
  const min = Math.round(s / 60);
  const h = Math.floor(min / 60);
  const m = min % 60;
  if (!h) return `${m}m`;
  return m ? `${h}h ${m}m` : `${h}h`;
}

export function isWeekend(key) {
  const day = parseKey(key).getDay();
  return day === 0 || day === 6;
}

// A target's time on the day [key]: "seconds" Monday to Friday, "weekend" on Saturday and Sunday,
// and "seconds" every day for a target kept before weekends had their own. null: none that day.
export function targetOn(t, key) {
  return isWeekend(key) && "weekend" in t ? t.weekend : t.seconds;
}

// Each target's row for one device's card on the day [key]: [mine] is that device's categories
// ([name, seconds]), [all] every device's for the same day together. The child's day counts against
// a target, so the bar holds every device's time, with this device's part drawn solid.
export function targetRows(targets, mine, all, key) {
  const same = (rows, c) => rows.filter(([name]) => name.toLowerCase() === c.toLowerCase());
  const sum = (rows) => rows.reduce((s, r) => s + r[1], 0);
  return (targets || []).flatMap((t) => {
    const target = targetOn(t, key);
    if (target == null) return [];
    const found = same(all, t.category);
    const total = sum(found);
    // Named as the rules spell it, which its colour and its details go by.
    return [{ category: found.length ? found[0][0] : t.category, target, mine: sum(same(mine, t.category)), total, over: total > target }];
  });
}

// Where the bar's parts end, in % of its width: the bar is as long as the target, or the time
// once past it, and the target's line sits where the target is.
export function barParts(row) {
  const scale = Math.max(row.target, row.total) || 1;
  return { mine: (100 * row.mine) / scale, total: (100 * row.total) / scale, line: (100 * row.target) / scale };
}
