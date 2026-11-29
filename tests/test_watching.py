"""Watching a video or playing a game with no keyboard or mouse is still using the screen.

A child watching YouTube for two hours touches nothing, so on Windows (GetLastInputInfo) the
agent called it idle after a minute and the browser's page time was cut out with it: the day
showed "Idle 1h 59m" and a minute of YouTube. Now an audible tab in the browser in front, or
a window covering its whole monitor, counts as being there.
"""
import http.client
import json
import threading
import unittest

from agent_helpers import config

import agent
from test_tracker import FakeBackend, T0, Clock

ORIGIN = "chrome-extension://jiogollbnlahboaadnimlllpohpmgnaa"
SECRET = "bridge-secret-for-tests"


class Collect:
    def __init__(self):
        self.events = []

    def put(self, event):
        self.events.append(event)


class WatchBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.fullscreen = False

    def is_fullscreen(self):
        return self.fullscreen

    def is_locked(self):
        return getattr(self, "locked", False)


class WatchingTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.backend = WatchBackend()
        self.backend.window = ("chrome.exe", "Cat videos - YouTube - Google Chrome")
        self.clock = Clock(T0)
        self.tracker = agent.Tracker(config(poll_interval=2.0), self.events.extend,
                                     self.backend, now=self.clock)

    def run_for(self, seconds, audible_every=None, step=2.0):
        """Tick for `seconds` with no input at all; the extension reports an audible tab
        every `audible_every` seconds if given."""
        end = self.clock.t + seconds
        while self.clock.t < end:
            self.tracker.tick()
            self.clock.t += step
            self.backend.idle += step
            if audible_every and int(self.clock.t - T0) % audible_every == 0:
                self.tracker.note_audible(self.clock.t)

    def total(self, kind):
        return sum(e["ts_end"] - e["ts_start"] for e in self.events if e["type"] == kind)

    def test_half_an_hour_of_an_audible_tab_with_no_input_is_app_time(self):
        self.run_for(1800, audible_every=30)
        self.tracker.close()
        self.assertEqual(self.total("idle"), 0)
        self.assertAlmostEqual(self.total("app"), 1800, delta=2)
        self.assertEqual(self.tracker.away_periods(T0), [])

    def test_a_fullscreen_window_with_no_input_is_app_time(self):
        self.backend.window = ("game.exe", "A game")
        self.backend.fullscreen = True
        self.run_for(1800)
        self.tracker.close()
        self.assertEqual(self.total("idle"), 0)
        self.assertAlmostEqual(self.total("app"), 1800, delta=2)

    def test_a_silent_page_left_open_is_idle_as_before(self):
        self.run_for(600)
        self.tracker.close()
        self.assertGreater(self.total("idle"), 500)
        self.assertLessEqual(self.total("app"), 62)

    def test_idle_starts_a_threshold_after_the_watching_ends_not_back_when_input_stopped(self):
        # 10 minutes of video with no input, then the sound stops: the idle that follows
        # starts a minute after the last audible report, and the 10 minutes stay app time
        self.run_for(600, audible_every=30)
        self.run_for(300)
        self.tracker.close()
        idle = [e for e in self.events if e["type"] == "idle"]
        self.assertTrue(idle)
        self.assertGreaterEqual(min(e["ts_start"] for e in idle) - T0, 600 + 60 - 2)
        self.assertGreaterEqual(self.total("app"), 600 + 60 - 4)
        away = self.tracker.away_periods(T0)
        self.assertGreaterEqual(away[0][0] - T0, 600 + 60 - 2)

    def test_a_stale_audible_report_does_not_hold_idle_off(self):
        self.tracker.note_audible(T0 - 300)
        self.run_for(300)
        self.tracker.close()
        self.assertGreater(self.total("idle"), 200)

    def test_the_clock_set_back_forgets_the_watching(self):
        self.run_for(120, audible_every=30)
        self.clock.t -= 3600
        self.run_for(300)
        self.tracker.close()
        self.assertGreater(self.total("idle"), 200)


class WatchingEndsTest(WatchingTest):
    """Watching stands in for input for a while, not for ever: a child asleep with autoplay
    running, or a game left at its pause menu, used to be counted as a whole night of use.
    The display going off ends it at once."""

    def test_eight_hours_of_autoplay_with_no_input_is_two_hours_then_idle(self):
        self.run_for(8 * 3600, audible_every=30, step=10.0)
        self.tracker.close()
        self.assertLessEqual(self.total("app"), agent.AUDIBLE_CAP + 70)
        self.assertGreaterEqual(self.total("app"), agent.AUDIBLE_CAP - 70)
        idle = [e for e in self.events if e["type"] == "idle"]
        self.assertAlmostEqual(min(e["ts_start"] for e in idle) - T0, agent.AUDIBLE_CAP, delta=20)
        self.assertAlmostEqual(self.total("idle"), 6 * 3600, delta=90)

    def test_a_fullscreen_game_left_paused_is_an_hour_then_idle(self):
        self.backend.window = ("game.exe", "A game")
        self.backend.fullscreen = True
        self.run_for(3 * 3600, step=10.0)
        self.tracker.close()
        self.assertLessEqual(self.total("app"), agent.FULLSCREEN_CAP + 70)
        self.assertAlmostEqual(self.total("idle"), 2 * 3600, delta=90)

    def test_input_starts_the_cap_again(self):
        self.run_for(3 * 3600, audible_every=30, step=10.0)
        self.backend.idle = 0.0              # somebody touched it
        self.run_for(1800, audible_every=30, step=10.0)
        self.tracker.close()
        self.assertGreaterEqual(self.total("app"), agent.AUDIBLE_CAP + 1800 - 80)

    def test_the_display_going_off_ends_watching_at_once(self):
        self.run_for(600, audible_every=30)
        self.tracker.display_off(self.clock.t)       # minute 10
        self.run_for(1800, audible_every=30)
        self.tracker.close()
        idle = [e for e in self.events if e["type"] == "idle"]
        self.assertTrue(idle)
        self.assertAlmostEqual(min(e["ts_start"] for e in idle) - T0, 600, delta=2)
        self.assertAlmostEqual(self.total("app"), 600, delta=2)
        self.assertAlmostEqual(self.total("idle"), 1800, delta=4)

    def test_the_display_on_again_or_input_ends_the_display_off_idle(self):
        self.tracker.display_off(self.clock.t)
        self.run_for(120)
        self.tracker.display_on()
        self.backend.idle = 0.0
        self.run_for(50)
        self.tracker.close()
        self.assertGreater(self.total("app"), 40)
        # a missed display-on notice: input after the display went off counts as on
        self.events.clear()
        self.tracker.display_off(self.clock.t)
        self.run_for(30)
        self.backend.idle = 0.0
        self.run_for(30)
        self.assertEqual(self.tracker.cur["type"], "app")

    def test_locked_beats_the_display_being_off(self):
        self.backend.locked = True
        self.tracker.display_off(self.clock.t)
        self.run_for(10)
        self.assertEqual(self.tracker.cur["type"], "locked")


class ShortSoundTest(WatchingTest):
    """A notification ping isn't somebody watching: the tab says when it goes quiet again."""

    def test_a_ping_every_five_minutes_with_nobody_there_adds_no_use(self):
        end = self.clock.t + 3600
        while self.clock.t < end:
            if int(self.clock.t - T0) % 300 == 0 and self.clock.t > T0:
                self.tracker.note_audible(self.clock.t)             # a 2 s ping...
                self.tracker.tick()
                self.clock.t += 2
                self.backend.idle += 2
                self.tracker.note_audible(self.clock.t, False)      # ...and quiet again
            self.tracker.tick()
            self.clock.t += 2
            self.backend.idle += 2
        self.tracker.close()
        self.assertLessEqual(self.total("app"), 60 + 12 * 4)       # the first minute, then pings
        self.assertGreater(self.total("idle"), 3600 - 60 - 12 * 4 - 10)

    def test_continuous_sound_still_holds(self):
        self.run_for(900, audible_every=30)
        self.tracker.close()
        self.assertEqual(self.total("idle"), 0)


class BridgeAudibleTest(unittest.TestCase):
    """The extension's `audible` flag reaches the tracker, and the page time stays whole."""

    def setUp(self):
        self.backend = WatchBackend()
        self.backend.window = ("chrome.exe", "Cat videos - YouTube - Google Chrome")
        self.tracker = agent.Tracker(config(), lambda events: None, self.backend)
        cfg = config(bridge_origins=[ORIGIN], bridge_secret=SECRET)
        self.sender = Collect()
        self.bridge = agent.BrowserBridge(cfg, self.sender, self.tracker)
        threading.Thread(target=self.bridge.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.bridge.server_close)
        self.addCleanup(self.bridge.shutdown)

    def post(self, body):
        c = http.client.HTTPConnection("127.0.0.1", self.bridge.server_address[1], timeout=5)
        c.request("POST", "/browser", json.dumps(body),
                  {"Content-Type": "application/json", "Origin": ORIGIN,
                   "X-Xrnmoni-Secret": SECRET})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def page(self, now, **kw):
        return dict({"url": "https://www.youtube.com/watch", "title": "Cat videos - YouTube",
                     "ts_start": now - 30, "ts_end": now}, **kw)

    def test_an_audible_post_keeps_the_agent_out_of_idle(self):
        import time
        now = time.time()
        self.backend.idle = 600.0      # no input for ten minutes
        self.assertEqual(self.post(self.page(now, audible=True))[0], 200)
        self.tracker.tick()
        self.assertEqual(self.tracker.cur["type"], "app")
        self.assertEqual(self.post(self.page(now + 1, ts_start=now - 29, audible=True))[0], 200)
        self.assertEqual(sum(e["ts_end"] - e["ts_start"] for e in self.sender.events), 30 + 30)

    def test_a_silent_post_leaves_idle_alone(self):
        import time
        now = time.time()
        self.backend.idle = 600.0
        self.assertEqual(self.post(self.page(now, audible=False))[0], 200)
        self.tracker.tick()
        self.assertEqual(self.tracker.cur["type"], "idle")

    def test_a_post_saying_the_tab_went_quiet_ends_the_hold_at_once(self):
        import time
        now = time.time()
        self.backend.idle = 600.0
        self.assertEqual(self.post(self.page(now, audible=True))[0], 200)
        self.assertIsNotNone(self.tracker._audible_at)
        self.assertEqual(self.post(self.page(now + 2, ts_start=now, audible=False))[0], 200)
        self.assertIsNone(self.tracker._audible_at)
        # a batch: the newest stretch decides
        self.assertEqual(self.post([self.page(now + 4, ts_start=now + 2, audible=False),
                                    self.page(now + 3, ts_start=now + 2, audible=True)])[0], 200)
        self.assertIsNone(self.tracker._audible_at)

    def test_audible_must_be_true_or_false(self):
        import time
        self.assertEqual(self.post(self.page(time.time(), audible="yes"))[0], 400)


if __name__ == "__main__":
    unittest.main()
