// What the Get page works out about the device it is open on: no DOM here, so node can test it
// (server/test_web.mjs).

// A setup code as it is typed (ABCD-2345, in small letters, with spaces), or null for anything else.
export function setupCode(typed) {
  const code = String(typed || "").replace(/[\s-]/g, "").toUpperCase();
  return /^[2-9A-HJKMNP-TV-Z]{8}$/.test(code) ? code : null;
}

// The download this device needs, by its browser's own words; null for one there is no agent for.
// The Windows and Linux packages hold the browser's extension too.
export function kindFor(agent) {
  if (/Android/i.test(agent)) return "Android";
  if (/Windows/i.test(agent)) return "Windows";
  if (/Linux|X11/i.test(agent) && !/CrOS/i.test(agent)) return "Linux";
  return null;
}

// What comes after the download, in the words Windows, Android and the app have on screen.
export const NEXT = {
  Windows: ["Extract All", "windows › install.bat", "More info › Run anyway"],
  Android: ["Install", "Open in app", "Save"],
};

// Opens the phone app with the hub and the token filled in, there to be saved. It names the app, so
// the browser hands the token to no other one.
export function appLink(hub, token) {
  const q = `hub=${encodeURIComponent(hub)}&token=${encodeURIComponent(token)}`;
  return `intent://setup?${q}#Intent;scheme=xrnmoni;package=com.xern.xrnmoni;end`;
}
