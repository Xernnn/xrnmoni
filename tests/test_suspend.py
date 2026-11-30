"""Before a suspend the agent tells the hub at once, so the night isn't "Not heard from".

A laptop going to sleep posted nothing beforehand: Windows noticed the gap only on the wake,
and on Linux the open sleep interval wasn't sent until it closed. The hub calls a desktop
silent for 10 minutes "not heard from" unless its newest event is sleep, locked or a shutdown,
so every night showed an amber "Not heard from since 22:00". Now a `sleep` point (no length)
is posted the moment the machine says it is about to suspend.
"""
import os
import sys
import threading
import time
import unittest

from agent_helpers import FakeServer, config

import agent
import platform_linux as pl
from test_tracker import FakeBackend, T0, Clock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agent"))
import platform_win  # noqa: E402


class NoticeTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.addCleanup(self.server.close)
        self.sender = agent.Sender(config(server_url=self.server.url), agent.Spool(":memory:"))
        self.tracker = agent.Tracker(config(), self.sender.put_many, FakeBackend())

    def test_a_suspend_notice_posts_a_sleep_point_at_once(self):
        # the sender thread isn't even running: the notice posts from its own thread
        self.assertTrue(agent.on_suspend(self.sender, self.tracker, now=lambda: T0))
        sleep = [e for e in self.server.events() if e["type"] == "sleep"]
        self.assertEqual(len(sleep), 1)
        self.assertEqual((sleep[0]["ts_start"], sleep[0]["ts_end"], sleep[0]["duration"]), (T0, T0, 0.0))
        self.assertTrue(agent.valid_id(sleep[0]["id"]))
        self.assertTrue(self.tracker.wake.is_set())
        self.assertEqual(len(self.sender.spool), 0)

    def test_a_post_already_in_flight_doesnt_hold_the_suspend_up(self):
        self.sender._send_lock.acquire()      # the sender thread is mid-post
        self.addCleanup(self.sender._send_lock.release)
        started = time.monotonic()
        self.assertFalse(agent.on_suspend(self.sender, self.tracker, now=lambda: T0))
        self.assertLess(time.monotonic() - started, agent.SUSPEND_FLUSH_S + 0.2)
        self.assertEqual(len(self.sender.spool), 1)   # kept: it goes out after the wake

    def test_a_hub_that_doesnt_answer_in_time_keeps_the_point(self):
        import contextlib, io
        sender = agent.Sender(config(server_url="http://127.0.0.1:9"), agent.Spool(":memory:"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(agent.on_suspend(sender, self.tracker, now=lambda: T0))
        self.assertEqual(len(sender.spool), 1)

    def test_the_wake_looks_and_posts_at_once(self):
        agent.on_resume(self.sender, self.tracker)
        self.assertTrue(self.tracker.wake.is_set())
        self.assertTrue(self.sender.wake.is_set())


class PowerNoticesTest(unittest.TestCase):
    """One sleep point per suspend, and the display going off ends watching."""

    def setUp(self):
        self.server = FakeServer()
        self.addCleanup(self.server.close)
        self.sender = agent.Sender(config(server_url=self.server.url), agent.Spool(":memory:"))
        self.tracker = agent.Tracker(config(), self.sender.put_many, FakeBackend())
        self.clock = Clock(T0)
        self.power = agent.PowerNotices(self.sender, self.tracker, now=self.clock)

    def points(self):
        self.sender.flush(2.0)
        return [e for e in self.server.events() if e["type"] == "sleep"]

    def test_display_off_then_suspend_is_one_point(self):
        self.power.display_off()
        self.clock.t += 30
        self.power.suspend()
        self.assertEqual([(e["ts_start"], e["ts_end"]) for e in self.points()], [(T0, T0)])
        self.assertEqual(self.tracker._display_off_at, T0)

    def test_each_suspend_after_a_resume_gets_its_own(self):
        self.power.suspend()
        self.power.resume()
        self.clock.t += 600
        self.power.display_off()
        self.power.display_on()
        self.clock.t += 600
        self.power.suspend()
        self.assertEqual(len(self.points()), 3)
        self.assertIsNone(self.tracker._display_off_at)

    def test_display_off_doesnt_hold_up_the_window_thread(self):
        self.sender._send_lock.acquire()          # a post in flight
        self.addCleanup(self.sender._send_lock.release)
        started = time.monotonic()
        self.power.display_off()
        self.assertLess(time.monotonic() - started, 0.2)


class WakePointTest(unittest.TestCase):
    """A `wake` point goes to the hub the moment the display comes on or the machine resumes,
    once per sleep point. Before, the sleep point stayed the device's newest word until the
    next minute's post, so an agent ended right after the wake left the hub excusing the
    quiet as sleep for the rest of the night."""

    def setUp(self):
        self.server = FakeServer()
        self.addCleanup(self.server.close)
        self.sender = agent.Sender(config(server_url=self.server.url), agent.Spool(":memory:"))
        self.tracker = agent.Tracker(config(), self.sender.put_many, FakeBackend())
        self.clock = Clock(T0)
        self.power = agent.PowerNotices(self.sender, self.tracker, now=self.clock)

    def posted(self, kind, n, wait=3.0):
        """The `kind` points the hub has, once it has n of them (the flush runs on a thread)."""
        deadline = time.monotonic() + wait
        while True:
            got = [e for e in self.server.events() if e["type"] == kind]
            if len(got) >= n or time.monotonic() > deadline:
                return got
            time.sleep(0.02)

    def test_display_on_after_the_display_went_off_posts_a_wake_at_once(self):
        self.power.display_off()
        self.posted("sleep", 1)
        self.clock.t += 120
        self.power.display_on()
        wake = self.posted("wake", 1)
        self.assertEqual([(e["ts_start"], e["ts_end"], e["duration"]) for e in wake],
                         [(T0 + 120, T0 + 120, 0.0)])
        self.assertTrue(agent.valid_id(wake[0]["id"]))
        self.assertEqual(len(self.sender.spool), 0)

    def test_one_wake_per_sleep_point(self):
        # S3: the display goes off, the machine suspends, then Windows says it resumed twice
        # (automatic, then by the user) and that the display is on
        self.power.display_off()
        self.power.suspend()
        self.clock.t += 3600
        self.power.resume()
        self.power.resume()
        self.power.display_on()
        self.clock.t += 600
        self.power.suspend()                 # Linux: PrepareForSleep(true) ...
        self.clock.t += 600
        self.power.resume()                  # ... and (false)
        self.posted("wake", 2)
        time.sleep(0.2)
        self.assertEqual([e["ts_start"] for e in self.posted("wake", 2)], [T0 + 3600, T0 + 4800])
        self.assertEqual(len(self.posted("sleep", 2)), 2)

    def test_no_wake_without_a_sleep_point(self):
        # Windows says the display is on when the agent registers for the notice at start
        self.power.display_on()
        self.power.resume()
        time.sleep(0.2)
        self.sender.flush(2.0)
        self.assertEqual([e for e in self.server.events() if e["type"] == "wake"], [])

    def test_the_wake_doesnt_hold_up_the_window_thread(self):
        self.power.suspend()
        self.sender._send_lock.acquire()          # a post in flight
        self.addCleanup(self.sender._send_lock.release)
        started = time.monotonic()
        self.power.resume()
        self.assertLess(time.monotonic() - started, 0.2)
        self.assertTrue(self.sender.wake.is_set())
        self.assertEqual([e["type"] for _, e in self.sender.spool.peek(10)], ["wake"])

    def test_linux_prepare_for_sleep_false_posts_the_wake(self):
        watcher = pl.LogindWatcher("/org/freedesktop/login1/session/_2")
        saved = dict(pl._LOGIND), dict(pl._DELAY), dict(pl._power)
        self.addCleanup(lambda: (pl._LOGIND.update(saved[0]), pl._DELAY.update(saved[1]),
                                 pl._power.update(saved[2])))
        pl._LOGIND.update(started=True, watcher=watcher)
        pl.watch_power(on_suspend=self.power.suspend, on_resume=self.power.resume,
                       delay=LinuxPowerTest.Delay([]))
        watcher.feed(LinuxPowerTest.SLEEP % "true")
        self.clock.t += 900
        watcher.feed(LinuxPowerTest.SLEEP % "false")
        self.assertEqual([e["ts_start"] for e in self.posted("wake", 1)], [T0 + 900])


class WakeAfterNoticeTest(unittest.TestCase):
    """The sleep interval sent on the wake stays: the point and it overlap, which the hub
    takes (separate ids, sleep wins), and a real suspend is still sleep, not "paused"."""

    def test_point_then_a_real_suspend_gives_the_sleep_interval(self):
        events = []
        wall, elapsed, awake = Clock(T0), Clock(5000.0), Clock(4000.0)
        tracker = agent.Tracker(config(poll_interval=2.0), events.extend, FakeBackend(),
                                now=wall, clock=elapsed, awake=awake)
        for _ in range(5):
            tracker.tick()
            for c in (wall, elapsed, awake):
                c.t += 2
        events.append({"type": "sleep", "ts_start": wall.t, "ts_end": wall.t, "duration": 0.0})
        wall.t += 3600
        elapsed.t += 3600                 # asleep: the awake clock stood still
        tracker.tick()
        tracker.close()
        sleep = [(e["ts_start"] - T0, e["ts_end"] - T0) for e in events if e["type"] == "sleep"]
        self.assertEqual(sleep[0], (10, 10))                       # the point
        self.assertEqual((sleep[1][0], sleep[-1][1]), (8, 3610))   # the interval on the wake
        self.assertEqual([e for e in events if e["type"] == "stopped"], [])


class WindowsPowerTest(unittest.TestCase):
    """The hidden window's WM_POWERBROADCAST: suspend, resume, and the display on and off."""

    def setUp(self):
        self.calls = []
        platform_win.watch_power(on_suspend=lambda: self.calls.append("suspend"),
                                 on_resume=lambda: self.calls.append("resume"))
        self.addCleanup(platform_win.watch_power, None, None)
        self.settings = {}
        self.watch = platform_win._SessionEnd(lambda reason: None, threading.Event(), wait=0.1,
                                              read_setting=lambda lp: self.settings[lp])

    def msg(self, wparam, lparam=0):
        return self.watch.on_message(platform_win.WM_POWERBROADCAST, wparam, lparam)

    def test_suspend_and_resume(self):
        self.assertEqual(self.msg(platform_win.PBT_APMSUSPEND), 1)
        self.assertEqual(self.msg(platform_win.PBT_APMRESUMEAUTOMATIC), 1)
        self.assertEqual(self.msg(platform_win.PBT_APMRESUMESUSPEND), 1)
        self.assertEqual(self.calls, ["suspend", "resume", "resume"])

    def test_the_display_has_its_own_notices_when_the_agent_takes_them(self):
        platform_win.watch_power(on_suspend=lambda: self.calls.append("suspend"),
                                 on_resume=lambda: self.calls.append("resume"),
                                 on_display_off=lambda: self.calls.append("off"),
                                 on_display_on=lambda: self.calls.append("on"))
        display = platform_win.GUID_CONSOLE_DISPLAY_STATE
        self.settings = {1: (display, platform_win.DISPLAY_OFF), 3: (display, platform_win.DISPLAY_ON)}
        self.msg(platform_win.PBT_POWERSETTINGCHANGE, 1)
        self.msg(platform_win.PBT_APMSUSPEND)
        self.msg(platform_win.PBT_APMRESUMEAUTOMATIC)
        self.msg(platform_win.PBT_POWERSETTINGCHANGE, 3)
        self.assertEqual(self.calls, ["off", "suspend", "resume", "on"])

    def test_the_display_going_off_is_a_suspend_notice_and_on_a_resume(self):
        display = platform_win.GUID_CONSOLE_DISPLAY_STATE
        self.settings = {1: (display, platform_win.DISPLAY_OFF), 2: (display, platform_win.DISPLAY_DIMMED),
                         3: (display, platform_win.DISPLAY_ON),
                         4: ("02731015-4510-4526-99e6-e5a17ebd1aea", 0)}   # another setting
        for lp in (1, 2, 3, 4):
            self.assertEqual(self.msg(platform_win.PBT_POWERSETTINGCHANGE, lp), 1)
        self.assertEqual(self.calls, ["suspend", "resume"])

    def test_a_failing_handler_or_setting_read_doesnt_break_the_window(self):
        platform_win.watch_power(on_suspend=lambda: 1 / 0)
        self.assertEqual(self.msg(platform_win.PBT_APMSUSPEND), 1)
        self.watch.read_setting = lambda lp: 1 / 0
        self.assertEqual(self.msg(platform_win.PBT_POWERSETTINGCHANGE, 9), 1)

    def test_the_session_end_messages_still_work(self):
        self.assertEqual(self.watch.on_message(platform_win.WM_QUERYENDSESSION, 0), 1)
        self.assertIsNone(self.watch.on_message(0x0001, 0))

    def test_reading_a_powerbroadcast_setting(self):
        import ctypes
        import uuid
        raw = (uuid.UUID(platform_win.GUID_CONSOLE_DISPLAY_STATE).bytes_le
               + (4).to_bytes(4, "little") + (0).to_bytes(4, "little"))
        buf = ctypes.create_string_buffer(raw, len(raw))
        api = platform_win._Win32.__new__(platform_win._Win32)
        self.assertEqual(api.read_power_setting(ctypes.addressof(buf)),
                         (platform_win.GUID_CONSOLE_DISPLAY_STATE, 0))


class LinuxPowerTest(unittest.TestCase):
    SESSION = "/org/freedesktop/login1/session/_2"
    SLEEP = "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (%s,)"

    class Delay:
        def __init__(self, log):
            self.log = log

        def take(self):
            self.log.append("take")

        def release(self):
            self.log.append("release")

    def test_prepare_for_sleep_posts_then_lets_the_machine_sleep(self):
        log = []
        watcher = pl.LogindWatcher(self.SESSION)
        saved = dict(pl._LOGIND), dict(pl._DELAY), dict(pl._power)
        self.addCleanup(lambda: (pl._LOGIND.update(saved[0]), pl._DELAY.update(saved[1]),
                                 pl._power.update(saved[2])))
        pl._LOGIND.update(started=True, watcher=watcher)
        self.assertTrue(pl.watch_power(on_suspend=lambda: log.append("suspend"),
                                       on_resume=lambda: log.append("resume"),
                                       delay=self.Delay(log)))
        self.assertEqual(log, ["take"])               # held from the start
        watcher.feed(self.SLEEP % "true")
        self.assertIsNotNone(watcher.sleep_since)     # the tracker still opens its sleep
        self.assertEqual(log, ["take", "suspend", "release"])
        watcher.feed(self.SLEEP % "false")
        self.assertEqual(log, ["take", "suspend", "release", "take", "resume"])

    def test_the_delay_lock_is_a_child_that_ends_when_released(self):
        import shutil
        if not shutil.which("cat"):
            self.skipTest("no cat")
        delay = pl.SleepDelay(command=["cat"])
        self.assertTrue(delay.take())
        proc = delay.proc
        self.assertIsNone(proc.poll())
        self.assertTrue(delay.take())                  # taken once
        self.assertIs(delay.proc, proc)
        delay.release()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(pl.SleepDelay(command=["no-such-xrnmoni-command"]).take())


if __name__ == "__main__":
    unittest.main()
