"""The extension in a real (headless) Chromium, posting to the agent's real bridge.

Needs Playwright (`pip install playwright`) and a Chromium it can start: its own
download, or one found under ~/.cache/ms-playwright. Skipped when neither is there,
as in CI. Firefox/Zen aren't run (the manifest test covers what differs for them).

    python -m unittest tests/test_extension_chromium.py
"""
import glob
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent_helpers import ROOT, config
from test_extension import CHROMIUM_ID

import agent

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

EXT = os.path.join(ROOT, "extension")
SECRET = "chromium-test-secret"


def chromium_path():
    found = sorted(glob.glob(os.path.expanduser(
        "~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome")))
    return found[-1] if found else None


class Pages(BaseHTTPRequestHandler):
    def do_GET(self):
        name = self.path.split("?")[0].strip("/") or "index"
        body = f"<!doctype html><title>Page {name}</title><p>{name}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Collect:
    def __init__(self):
        self.events = []

    def put(self, event):
        self.events.append(event)


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.1)
    return cond()


@unittest.skipUnless(sync_playwright, "Playwright is not installed")
class ChromiumExtensionTest(unittest.TestCase):
    def setUp(self):
        self.sender = Collect()
        self.bridge = agent.BrowserBridge(config(bridge_secret=SECRET), self.sender)
        threading.Thread(target=self.bridge.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.bridge.server_close)
        self.addCleanup(self.bridge.shutdown)
        self.pages = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        threading.Thread(target=self.pages.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.pages.server_close)
        self.addCleanup(self.pages.shutdown)
        self.profile = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.profile, True)

    def launch(self, pw, folder=EXT):
        args = dict(headless=True, args=[f"--disable-extensions-except={folder}",
                                         f"--load-extension={folder}"])
        try:
            return pw.chromium.launch_persistent_context(self.profile, **args)
        except Exception:
            path = chromium_path()
            if not path:
                self.skipTest("no Chromium for Playwright")
            return pw.chromium.launch_persistent_context(self.profile, executable_path=path,
                                                         **args)

    def test_a_newer_copy_in_its_folder_is_loaded_by_itself(self):
        folder = os.path.join(self.profile, "unpacked")
        shutil.copytree(EXT, folder)
        origin = f"chrome-extension://{CHROMIUM_ID}"
        self.bridge.origins.add(origin)
        # with Developer mode on, as "Load unpacked" needs: Chrome keeps no unpacked one without it
        os.makedirs(os.path.join(self.profile, "Default"))
        with open(os.path.join(self.profile, "Default", "Preferences"), "w", encoding="utf-8") as f:
            json.dump({"extensions": {"ui": {"developer_mode": True}}}, f)
        with sync_playwright() as pw:
            ctx = self.launch(pw, folder)
            try:
                worker = ctx.service_workers[0] if ctx.service_workers else \
                    ctx.wait_for_event("serviceworker", timeout=10000)
                worker.evaluate("([p, s]) => chrome.storage.local.set({bridgePort: p, bridgeSecret: s})",
                                [self.bridge.server_address[1], SECRET])
                # the installer's part: the new files, then the agent started again
                path = os.path.join(folder, "manifest.json")
                with open(path, encoding="utf-8") as f:
                    manifest = json.load(f)
                manifest["version"] = "99.0.1"
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(manifest, f)
                self.bridge.extension = "99.0.1"
                page = ctx.new_page()
                page.goto(f"http://127.0.0.1:{self.pages.server_address[1]}/first")
                time.sleep(1.5)
                page.goto(f"http://127.0.0.1:{self.pages.server_address[1]}/second")

                def version():
                    for w in ctx.service_workers:
                        try:
                            got = w.evaluate("() => chrome.runtime.getManifest().version")
                        except Exception:   # the old worker, gone meanwhile
                            continue
                        if got == "99.0.1":
                            return w
                new = wait_for(version)
                self.assertTrue(new, "it still runs the old version")
                self.assertEqual(SECRET, new.evaluate("async () => (await chrome.storage.local.get()).bridgeSecret"))
                time.sleep(1.5)
                page.goto(f"http://127.0.0.1:{self.pages.server_address[1]}/third")
                self.assertTrue(wait_for(lambda: [e for e in self.sender.events if (e["url"] or "").endswith("/second")]))
            finally:
                ctx.close()

    def test_it_posts_page_intervals_with_the_secret(self):
        base = f"http://127.0.0.1:{self.pages.server_address[1]}"
        with sync_playwright() as pw:
            ctx = self.launch(pw)
            try:
                worker = ctx.service_workers[0] if ctx.service_workers else \
                    ctx.wait_for_event("serviceworker", timeout=10000)
                ext_id = re.match(r"chrome-extension://([a-p]{32})/", worker.url).group(1)
                self.assertEqual(ext_id, CHROMIUM_ID)  # from the manifest's key, not the path
                origin = f"chrome-extension://{ext_id}"

                options = ctx.new_page()
                options.goto(f"{origin}/options.html")
                self.assertEqual(options.text_content("#origin"), origin)
                options.fill("#port", str(self.bridge.server_address[1]))
                options.fill("#secret", SECRET)
                options.click("#save")
                options.wait_for_selector("#saved:has-text('Saved')")

                page = ctx.new_page()
                page.goto(f"{base}/first?q=private#part")
                time.sleep(1.5)
                page.goto(f"{base}/second")          # closes the first page's interval
                # not in bridge_origins yet: refused, and the options page says so
                self.assertTrue(wait_for(lambda: "403" in options.text_content("#last")))
                self.assertEqual(self.sender.events, [])

                self.bridge.origins.add(origin)      # the user adds it to the config
                time.sleep(1.5)
                page.goto(f"{base}/third")           # closes the second page's interval
                got = wait_for(lambda: [e for e in self.sender.events
                                        if e["url"] == f"{base}/second"])
                self.assertTrue(got, self.sender.events)
                e = got[0]
                self.assertRegex(e["id"], r"^[0-9a-f]{32}$")
                self.assertEqual(e["title"], "Page second")
                self.assertEqual(e["domain"], "127.0.0.1")
                self.assertGreater(e["ts_end"] - e["ts_start"], 1.0)
                self.assertTrue(wait_for(lambda: "200" in options.text_content("#last")))
            finally:
                ctx.close()


if __name__ == "__main__":
    unittest.main()
