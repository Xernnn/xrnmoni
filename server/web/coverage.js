// The Devices page's 7-day strip: how much of each day a device recorded. No DOM here, so node can
// test it (server/test_web.mjs).

// One day's column from /api/coverage, in % of the whole day [span]: what was recorded (in use,
// idle, locked or asleep), then Not recording and No data, in amber. The rest of the day the
// device was off, or the day hasn't happened yet.
export function coverageCell(day, span) {
  const pct = (s) => (span > 0 ? Math.min(100, (100 * Math.max(0, s || 0)) / span) : 0);
  return { recorded: pct(day.recorded), stopped: pct(day.stopped), nodata: pct(day.nodata), trouble: day.stopped > 0 || day.nodata > 0 };
}
