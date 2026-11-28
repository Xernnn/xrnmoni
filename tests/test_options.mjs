// The options page's "Last post": the agent's answer and, since 1.2, how the hub answered the agent.
//
//     node --test tests/test_options.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../extension/options.js", import.meta.url), "utf8");

async function page(lastPost) {
  const els = {};
  const el = (id) => (els[id] ||= { id, value: "", textContent: "", addEventListener() {} });
  const chrome = {
    storage: {
      local: { get: async (d) => ({ ...d, bridgePort: 8129, bridgeSecret: "s", lastPost }), set: async () => {} },
      onChanged: { addListener() {} },
    },
  };
  vm.runInNewContext(SOURCE, {
    chrome, document: { getElementById: el }, location: { origin: "chrome-extension://x" },
    Date, parseInt,
  });
  await new Promise((r) => setTimeout(r, 10));
  return els.last.textContent;
}

test("the hub's answer is shown next to the agent's", async () => {
  const at = Date.parse("2027-01-15T12:00:00Z");
  assert.match(await page({ at, status: "200", hub: "refused" }), / · 200 · hub refused the token$/);
  assert.match(await page({ at, status: "200", hub: "ok" }), / · 200 · hub ok$/);
  assert.match(await page({ at, status: "agent offline", hub: null }), / · agent offline$/);
  assert.equal(await page(null), "—");
});
