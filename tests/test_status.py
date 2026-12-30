"""`status` points tell the hub when part of the recording isn't working.

Before, a bridge port taken by another program ended the agent (and the logon task started it
into the same crash every 5 minutes), and an extension disabled or removed was invisible: the
agent logged once on the laptop, and the hub just stopped getting pages.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from agent_helpers import AGENT, FakeServer, config

import agent
from test_tracker import T0, Clock


class StatusTest(unittest.TestCase):
    def setUp(self):
        self.events, self.clock = [], Clock(T0)
        self.status = agent.Status(self.events.extend, now=self.clock)

    def got(self):
        return [(e["type"], e["app"], e["title"], e["ts_start"] - T0) for e in self.events]

    def test_a_change_is_sent_and_a_repeat_is_not(self):
        self.status.set("bridge", "ok")
        self.status.set("bridge", "ok")
        self.clock.t += 5
        self.status.set("extension", "no posts")
        self.assertEqual(self.got(), [("status", "bridge", "ok", 0), ("status", "extension", "no posts", 5)])
        e = self.events[0]
        self.assertEqual((e["ts_end"], e["duration"]), (e["ts_start"], 0.0))
        self.assertTrue(agent.valid_id(e["id"]))

    def test_every_part_again_every_six_hours(self):
        self.status.set("bridge", "ok")
        self.status.set("extension", "ok")
        self.clock.t += 6 * 3600 - 1
        self.status.tick()
        self.assertEqual(len(self.events), 2)
        self.clock.t += 1
        self.status.tick()
        self.assertEqual(self.got()[2:], [("status", "bridge", "ok", 6 * 3600),
                                          ("status", "extension", "ok", 6 * 3600)])


class ExtensionWatchTest(unittest.TestCase):
    def setUp(self):
        self.events, self.clock = [], Clock(T0)
        self.watch = agent.ExtensionWatch(agent.Status(self.events.extend, now=self.clock))

    def run_for(self, seconds, part, step=2.0):
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.watch.tick(self.clock.t, part)
            self.clock.t += step

    def states(self):
        return [e["title"] for e in self.events if e["app"] == "extension"]

    def test_five_minutes_of_a_browser_with_no_posts_is_no_posts(self):
        browser = {"type": "app", "app": "chrome.exe", "title": "News - Google Chrome"}
        self.run_for(290, browser)
        self.assertEqual(self.states(), [])
        self.run_for(20, browser)
        self.assertEqual(self.states(), ["no posts"])
        self.run_for(60, browser)
        self.assertEqual(self.states(), ["no posts"])     # once, not every tick
        self.watch.posted()
        self.assertEqual(self.states(), ["no posts", "ok"])

    def test_only_time_with_real_input_counts(self):
        # a silent fullscreen video or controller play in the browser: the agent counts the
        # time as somebody there, but the browser says idle and the extension stops posting
        browser = {"type": "app", "app": "chrome.exe", "title": "A game - Google Chrome"}
        end = self.clock.t + 900
        while self.clock.t < end:
            self.watch.tick(self.clock.t, browser, idle=120.0)
            self.clock.t += 2
        self.assertEqual(self.states(), [])
        self.run_for(310, browser)                     # with input again: it counts
        self.assertEqual(self.states(), ["no posts"])

    def test_other_apps_idle_and_private_windows_do_not_count(self):
        for part in ({"type": "app", "app": "game.exe", "title": "A game"},
                     {"type": "idle", "app": None, "title": None},
                     {"type": "app", "app": "msedge.exe", "title": agent.PRIVATE},
                     None):
            self.run_for(600, part)
        self.assertEqual(self.states(), [])

    def test_posts_keep_it_quiet(self):
        browser = {"type": "app", "app": "brave-browser", "title": "Shop"}
        for _ in range(10):
            self.run_for(120, browser)
            self.watch.posted()
        self.assertEqual(set(self.states()), {"ok"})

    def test_browser_names(self):
        for app in ("chrome.exe", "MSEDGE.EXE", "C:\\Program Files\\x\\brave.exe", "chromium",
                    "firefox", "zen", "google-chrome", "vivaldi.exe"):
            self.assertTrue(agent.is_browser(app), app)
        for app in ("code", "explorer.exe", "", None, "chromebook-helper"):
            self.assertFalse(agent.is_browser(app), app)


class BridgeTellsTheWatchTest(unittest.TestCase):
    def test_an_accepted_post_sets_the_extension_ok(self):
        import http.client
        import threading
        origin, secret = "chrome-extension://jiogollbnlahboaadnimlllpohpmgnaa", "s" * 20
        events = []
        watch = agent.ExtensionWatch(agent.Status(events.extend))
        bridge = agent.BrowserBridge(config(bridge_origins=[origin], bridge_secret=secret),
                                     agent.Sender(config(), agent.Spool(":memory:")), None, watch)
        threading.Thread(target=bridge.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(bridge.server_close)
        self.addCleanup(bridge.shutdown)
        now = time.time()

        def post(sec):
            c = http.client.HTTPConnection("127.0.0.1", bridge.server_address[1], timeout=5)
            c.request("POST", "/browser", json.dumps({"url": "https://example.com/", "title": "x",
                                                      "ts_start": now - 5, "ts_end": now}),
                      {"Origin": origin, "X-Xrnmoni-Secret": sec, "Content-Type": "application/json"})
            status = c.getresponse().status
            c.close()
            return status

        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(post("wrong"), 403)
        self.assertEqual(events, [])           # a refused post isn't the extension working
        self.assertEqual(post(secret), 200)
        self.assertEqual([(e["app"], e["title"]) for e in events], [("extension", "ok")])


class HubStateFileTest(unittest.TestCase):
    """How the hub last answered the agent itself is kept beside the spool, for status.bat: its
    token check goes out through PowerShell's network path, which may differ from the agent's."""

    def test_the_state_is_written_when_it_changes(self):
        import contextlib, io, json, os, shutil, tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        answers = iter([(401, {"error": "bad token"}), (200, {"ok": True, "inserted": 1})])
        server = FakeServer(lambda body: next(answers))
        self.addCleanup(server.close)
        spool = agent.Spool(os.path.join(d, "spool.sqlite"))
        self.addCleanup(spool.close)
        s = agent.Sender(config(server_url=server.url), spool)
        s.put({"type": "boot", "ts_start": T0})
        path = os.path.join(d, agent.HUB_STATE_FILE)
        with contextlib.redirect_stdout(io.StringIO()):
            s.send_once()
        with open(path, encoding="utf-8") as f:
            first = json.load(f)
        self.assertEqual((first["hub"], first["code"]), ("refused", 401))
        with contextlib.redirect_stdout(io.StringIO()):
            s.send_once()
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["hub"], "ok")
        self.assertFalse(os.path.exists(path + ".tmp"))

    def test_a_state_that_could_not_be_written_is_written_at_the_next_answer(self):
        # Windows refuses to replace a file another program is reading: install.ps1 and status.bat
        # read this one, and the next try came 5 minutes later.
        import contextlib, io, json, os, shutil, tempfile, unittest.mock
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        spool = agent.Spool(os.path.join(d, "spool.sqlite"))
        self.addCleanup(spool.close)
        s = agent.Sender(config(), spool)
        with contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(agent.os, "replace", side_effect=PermissionError("in use")):
            s._set_hub("ok", 200)
        s._set_hub("ok", 200)
        with open(os.path.join(d, agent.HUB_STATE_FILE), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["hub"], "ok")

    def test_no_file_for_an_in_memory_spool(self):
        s = agent.Sender(config(), agent.Spool(":memory:"))
        self.assertIsNone(s.state_path)


class SystemTrustTest(unittest.TestCase):
    """The agent checks the hub's certificate against the system's trust store, as the
    installers' PowerShell check does: an HTTPS-scanning antivirus puts its root there."""

    def test_truststore_is_used_when_there(self):
        import sys, types
        calls = []
        fake = types.SimpleNamespace(inject_into_ssl=lambda: calls.append(1))
        saved = sys.modules.get("truststore")
        sys.modules["truststore"] = fake
        try:
            self.assertTrue(agent.use_system_trust())
        finally:
            if saved is None:
                sys.modules.pop("truststore", None)
            else:
                sys.modules["truststore"] = saved
        self.assertEqual(calls, [1])

    def test_without_it_certifi_as_before(self):
        import sys
        saved = sys.modules.get("truststore")
        sys.modules["truststore"] = None          # import fails
        try:
            self.assertFalse(agent.use_system_trust())
        finally:
            if saved is None:
                sys.modules.pop("truststore", None)
            else:
                sys.modules["truststore"] = saved

    def test_it_is_installed_and_built_into_the_exe(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "agent", "requirements.txt")) as f:
            self.assertIn("truststore", f.read())
        with open(os.path.join(root, "windows", "xrnmoni-agent.spec")) as f:
            self.assertIn('"truststore"', f.read())


class HubStateTest(unittest.TestCase):
    """The agent keeps how the hub last answered, and the bridge hands it to the extension:
    its "Last post 200" was only ever the local agent's answer."""

    def sender(self, reply):
        server = FakeServer(reply)
        self.addCleanup(server.close)
        s = agent.Sender(config(server_url=server.url), agent.Spool(":memory:"))
        s.put({"type": "boot", "ts_start": T0})
        return s

    def test_each_answer(self):
        import contextlib, io
        cases = [((200, {"ok": True, "inserted": 1}), "ok"),
                 ((401, {"error": "bad token"}), "refused"),
                 ((429, {"error": "locked out"}), "refused"),
                 ((503, {"error": "down"}), "unreachable"),
                 ((200, b"<html>Sign in to the Wi-Fi</html>"), "unreachable")]
        for answer, want in cases:
            with self.subTest(answer=answer[0]):
                s = self.sender(lambda body, a=answer: a)
                self.assertIsNone(s.hub)
                with contextlib.redirect_stdout(io.StringIO()):
                    s.send_once()
                self.assertEqual(s.hub, want)
        s = agent.Sender(config(server_url="http://127.0.0.1:9"), agent.Spool(":memory:"))
        s.put({"type": "boot", "ts_start": T0})
        with contextlib.redirect_stdout(io.StringIO()):
            s.send_once()
        self.assertEqual(s.hub, "unreachable")

    def test_the_bridge_answer_carries_it(self):
        import http.client
        import threading
        origin, secret = "chrome-extension://jiogollbnlahboaadnimlllpohpmgnaa", "s" * 20
        sender = agent.Sender(config(), agent.Spool(":memory:"))
        sender.hub = "refused"
        bridge = agent.BrowserBridge(config(bridge_origins=[origin], bridge_secret=secret), sender)
        threading.Thread(target=bridge.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(bridge.server_close)
        self.addCleanup(bridge.shutdown)
        now = time.time()
        c = http.client.HTTPConnection("127.0.0.1", bridge.server_address[1], timeout=5)
        c.request("POST", "/browser", json.dumps({"url": "https://example.com/", "title": "x",
                                                  "ts_start": now - 5, "ts_end": now}),
                  {"Origin": origin, "X-Xrnmoni-Secret": secret, "Content-Type": "application/json"})
        r = c.getresponse()
        self.assertEqual((r.status, json.loads(r.read())["hub"]), (200, "refused"))
        c.close()


class VersionTest(unittest.TestCase):
    def test_every_post_carries_the_agents_version(self):
        server = FakeServer()
        self.addCleanup(server.close)
        spool = agent.Spool(":memory:")
        sender = agent.Sender(config(server_url=server.url), spool)
        sender.put({"type": "boot", "ts_start": T0})
        self.assertEqual(sender.send_once(), "sent")
        body = server.requests[0][2]
        self.assertEqual(body["version"], agent.VERSION)
        self.assertRegex(agent.VERSION, r"^\d+\.\d+\.\d+$")
        manifest = json.load(open(os.path.join(os.path.dirname(AGENT), "extension", "manifest.json")))
        self.assertEqual(agent.VERSION, manifest["version"])


class TagTest(unittest.TestCase):
    """release.yml asks this before it builds anything."""

    def check(self, tag):
        script = os.path.join(os.path.dirname(AGENT), "scripts", "check-tag.py")
        return subprocess.run([sys.executable, script, tag], capture_output=True, text=True)

    def test_only_the_version_in_the_files_is_a_good_tag(self):
        self.assertEqual(0, self.check("v" + agent.VERSION).returncode)
        for tag in ("v99.0.0", agent.VERSION, "v" + agent.VERSION + ".1"):
            r = self.check(tag)
            self.assertEqual(1, r.returncode, tag)
            self.assertIn(f"agent/agent.py says {agent.VERSION} and extension/manifest.json says {agent.VERSION}", r.stderr)

    def test_the_release_checks_its_tag_before_it_tests_or_drafts(self):
        with open(os.path.join(os.path.dirname(AGENT), ".github", "workflows", "release.yml"), encoding="utf-8") as f:
            steps = f.read()
        self.assertLess(steps.index('python scripts/check-tag.py "$GITHUB_REF_NAME"'), steps.index("- name: Tests"))


FAKE_MAIN = textwrap.dedent("""
    import sys, types
    sys.path.insert(0, sys.argv[1])
    import agent
    agent.BRIDGE_RETRY_S = 0.5
    fake = types.SimpleNamespace(NAME="fake", get_idle_seconds=lambda: 0.0,
                                 get_active_window=lambda: ("editor", "notes"))
    agent.backend = fake
    sys.argv = ["agent.py", "--config", sys.argv[2]]
    agent.main()
""")


@unittest.skipIf(sys.platform.startswith("win"), "POSIX signals")
class PortBusyTest(unittest.TestCase):
    def test_a_taken_bridge_port_leaves_the_agent_running_and_says_so(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        squatter = socket.socket()
        squatter.bind(("127.0.0.1", 0))
        squatter.listen()
        port = squatter.getsockname()[1]
        cfg, spool = os.path.join(d, "config.toml"), os.path.join(d, "spool.sqlite")
        with open(cfg, "w") as f:
            f.write(f'server_url = "http://127.0.0.1:9"\ntoken = "{"t" * 20}"\n'
                    f'device = "test-pc"\npoll_interval = 0.2\nflush_interval = 0.2\n'
                    f'bridge_port = {port}\nspool_path = "{spool}"\n')
        p = subprocess.Popen([sys.executable, "-c", FAKE_MAIN, AGENT, cfg],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        for _ in range(20):
            if "[xrnmoni]" in p.stdout.readline():
                break
        else:
            self.fail("no banner")
        time.sleep(0.5)
        self.assertIsNone(p.poll(), "the agent ended")
        squatter.close()                   # the port comes free: the bridge takes it
        time.sleep(1.5)
        p.terminate()
        p.wait(timeout=15)
        s = agent.Spool(spool)
        self.addCleanup(s.close)
        events = [e for _, e in s.peek(10000)]
        bridge = [e["title"] for e in events if e["type"] == "status" and e["app"] == "bridge"]
        self.assertEqual(bridge, ["port busy", "ok"])
        self.assertTrue([e for e in events if e["type"] == "app"])


if __name__ == "__main__":
    unittest.main()
