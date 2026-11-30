"""Time the agent wasn't recording while the machine was on is sent as `stopped`.

Before, a stretch the agent missed while the laptop was on looked exactly like the laptop
being off or asleep: End task in Task Manager (or a crash) left nothing at all, stopping it
by hand left a shutdown just like a real one, and a paused process was recorded as sleep.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

from agent_helpers import AGENT, config

import agent
from test_tracker import FakeBackend, T0, Clock


class PausedTest(unittest.TestCase):
    """A gap in the loop: the awake clock (stops in sleep) says which kind it was."""

    def setUp(self):
        self.events = []
        self.wall, self.elapsed, self.awake = Clock(T0), Clock(5000.0), Clock(4000.0)
        self.tracker = agent.Tracker(config(poll_interval=2.0), self.events.extend,
                                     FakeBackend(), now=self.wall, clock=self.elapsed,
                                     awake=self.awake)

    def run_for(self, seconds, step=2.0):
        end = self.wall.t + seconds
        while self.wall.t < end:
            self.tracker.tick()
            for c in (self.wall, self.elapsed, self.awake):
                c.t += step

    def spans(self, kind):
        return [(e["ts_start"] - T0, e["ts_end"] - T0, e.get("title")) for e in self.events
                if e["type"] == kind]

    def test_a_paused_agent_is_stopped_not_sleep(self):
        self.run_for(10)                       # last tick at +8
        for c in (self.wall, self.elapsed, self.awake):
            c.t += 600                         # the machine was awake all along
        self.run_for(10)
        self.tracker.close()
        self.assertEqual(self.spans("sleep"), [])
        stopped = self.spans("stopped")
        self.assertEqual((stopped[0][0], stopped[-1][1]), (8, 610))
        self.assertEqual({t for _, _, t in stopped}, {"paused"})
        self.assertTrue(all(e["app"] == "agent" for e in self.events if e["type"] == "stopped"))
        self.assertEqual(self.spans("app")[0][:2], (0, 8))

    def test_a_suspend_is_still_sleep(self):
        self.run_for(10)
        self.wall.t += 600
        self.elapsed.t += 600                  # the awake clock stood still
        self.run_for(10)
        self.tracker.close()
        self.assertEqual(self.spans("stopped"), [])
        sleep = self.spans("sleep")
        self.assertEqual((sleep[0][0], sleep[-1][1]), (8, 610))

    def test_no_awake_clock_means_sleep_as_before(self):
        self.tracker.awake = lambda: None      # Modern Standby: can't tell
        self.run_for(10)
        for c in (self.wall, self.elapsed, self.awake):
            c.t += 600
        self.run_for(10)
        self.tracker.close()
        self.assertEqual(self.spans("stopped"), [])
        self.assertTrue(self.spans("sleep"))


class RecoverTest(unittest.TestCase):
    """What the next start sends from the last run's saved tick."""

    BOOT = "4f0c2a8e-0000-4000-8000-123456789abc"
    OPEN = {"type": "app", "app": "game.exe", "title": "A game", "start": T0 - 40}

    def saved(self, **kw):
        return dict({"wall": T0, "boot_id": self.BOOT, "boot_at": T0 - 9000, "open": self.OPEN,
                     "clean": None}, **kw)

    def got(self, saved, now=T0 + 300, boot_id=BOOT, boot_at=T0 - 9000):
        return [(e["type"], e["ts_start"] - T0, e["ts_end"] - T0, e.get("title"))
                for e in agent.recover(saved, now, boot_id, boot_at, 12)]

    def test_end_task_or_a_crash_is_ended_and_its_lost_minute_comes_back(self):
        got = self.got(self.saved())
        self.assertEqual(got[0], ("app", -40, 0, "A game"))
        stopped = [g for g in got if g[0] == "stopped"]
        self.assertEqual((stopped[0][1], stopped[-1][2]), (0, 300))
        self.assertEqual({g[3] for g in stopped}, {"ended"})

    def test_stopped_by_hand_is_stopped(self):
        got = self.got(self.saved(clean="stopped", open=None))
        self.assertEqual({g[0] for g in got}, {"stopped"})
        self.assertEqual({g[3] for g in got}, {"stopped"})
        self.assertEqual((got[0][1], got[-1][2]), (0, 300))

    def test_a_shutdown_is_no_gap(self):
        self.assertEqual(self.got(self.saved(clean="system", open=None)), [])

    def test_a_sign_out_and_back_in_in_the_same_boot_is_signed_out(self):
        # A logoff left no gap at all, like a shutdown, so a child could disable the logon
        # task, sign out and back in, and the time until the agent ran again showed nothing.
        got = self.got(self.saved(clean="logoff", open=None))
        self.assertEqual({g[0] for g in got}, {"stopped"})
        self.assertEqual({g[3] for g in got}, {"signed out"})
        self.assertEqual((got[0][1], got[-1][2]), (0, 300))
        self.assertEqual(self.got(self.saved(clean="logoff", open=None), boot_id="another"), [])

    def test_the_stop_reason_passes_a_logoff_on(self):
        import types
        for why in ("system", "logoff", "stopped"):
            self.assertEqual(agent.stop_reason(types.SimpleNamespace(stop_reason=lambda s, w=why: w), 15), why)
        self.assertEqual(agent.stop_reason(types.SimpleNamespace(stop_reason=lambda s: "odd"), 15), "stopped")

    def test_another_boot_is_no_gap_but_a_crash_still_gets_its_minute_back(self):
        self.assertEqual(self.got(self.saved(), boot_id="another-boot"),
                         [("app", -40, 0, "A game")])
        self.assertEqual(self.got(self.saved(clean="stopped", open=None), boot_id="another"), [])

    def test_without_a_boot_id_the_boot_time_decides(self):
        saved = self.saved(boot_id=None)
        self.assertTrue([g for g in self.got(saved, boot_id=None, boot_at=T0 - 9020)
                         if g[0] == "stopped"])
        self.assertFalse([g for g in self.got(saved, boot_id=None, boot_at=T0 + 100)
                          if g[0] == "stopped"])

    def test_a_quick_restart_is_no_gap(self):
        self.assertEqual([g[0] for g in self.got(self.saved(), now=T0 + 5)], ["app"])

    def test_nothing_saved_or_the_clock_set_back(self):
        self.assertEqual(self.got(None), [])
        self.assertEqual(self.got({"junk": 1}), [])
        self.assertEqual(self.got(self.saved(), now=T0 - 100), [])


class OvernightTest(RecoverTest):
    """End task, then the lid closed (or a Fast Startup "shutdown", which keeps the boot): only
    the time the machine was awake is "ended"; the night was sleep. Before, the whole night
    came out as "ended 21:00–07:00"."""

    NIGHT = 10 * 3600

    def events(self, saved, now=T0 + NIGHT, awake=None, sleeps=None):
        return [(e["type"], e["ts_start"] - T0, e["ts_end"] - T0, e.get("title"))
                for e in agent.recover(saved, now, self.BOOT, T0 - 9000, 12, awake=awake,
                                       sleeps=sleeps)]

    def spans(self, got, kind):
        return [(a, b) for k, a, b, _ in got if k == kind]

    def joined(self, spans):
        return (spans[0][0], spans[-1][1]) if spans else None

    def test_the_awake_clock_says_two_minutes_were_awake(self):
        got = self.events(self.saved(awake=5000.0), awake=5120.0)
        self.assertEqual(self.joined(self.spans(got, "stopped")), (0, 120))
        self.assertEqual(self.joined(self.spans(got, "sleep")), (120, self.NIGHT))
        self.assertEqual({t for k, _, _, t in got if k == "stopped"}, {"ended"})

    def test_fast_startup_keeps_the_boot_and_the_shutdown_is_sleep(self):
        # stopped by hand, then shut down with Fast Startup: same boot, hibernation not awake
        got = self.events(self.saved(clean="stopped", open=None, awake=5000.0), awake=5030.0)
        self.assertEqual(self.joined(self.spans(got, "stopped")), (0, 30))
        self.assertEqual(self.joined(self.spans(got, "sleep")), (30, self.NIGHT))
        # a real shutdown before it is still no gap at all
        self.assertEqual(self.events(self.saved(clean="system", open=None, awake=5000.0),
                                     awake=5030.0), [])

    def test_a_night_signed_out_is_signed_out_only_while_the_machine_was_awake(self):
        # signed out at 21:00, the sign-in screen up 15 minutes before the machine slept
        got = self.events(self.saved(clean="logoff", open=None, awake=5000.0), awake=5900.0)
        self.assertEqual(self.joined(self.spans(got, "stopped")), (0, 900))
        self.assertEqual({t for k, _, _, t in got if k == "stopped"}, {"signed out"})
        self.assertEqual(self.joined(self.spans(got, "sleep")), (900, self.NIGHT))

    def test_awake_all_along_is_ended_all_along(self):
        got = self.events(self.saved(awake=5000.0), now=T0 + 3600, awake=5000.0 + 3600)
        self.assertEqual(self.joined(self.spans(got, "stopped")), (0, 3600))
        self.assertEqual(self.spans(got, "sleep"), [])

    def test_without_the_awake_clock_windows_log_of_its_sleeps_decides(self):
        asked = []

        def sleeps(start, end):
            asked.append((start - T0, end - T0))
            return [(T0 + 100, T0 + self.NIGHT - 50)]

        got = self.events(self.saved(), sleeps=sleeps)       # Modern Standby: no awake clock
        self.assertEqual(asked, [(0, self.NIGHT)])
        stopped = self.spans(got, "stopped")
        self.assertEqual((stopped[0][0], stopped[-1][1]), (0, self.NIGHT))
        self.assertEqual(sum(b - a for a, b in stopped), 150)
        self.assertEqual(self.joined(self.spans(got, "sleep")), (100, self.NIGHT - 50))

    def test_with_nothing_to_go_by_at_most_ten_minutes_are_sent(self):
        for sleeps in (None, lambda start, end: None, lambda start, end: 1 / 0):
            got = self.events(self.saved(), sleeps=sleeps)
            self.assertEqual(self.joined(self.spans(got, "stopped")), (0, agent.ENDED_UNKNOWN_S))
            self.assertEqual(self.spans(got, "sleep"), [])

    def test_a_state_saved_by_1_2_0_has_no_awake_clock(self):
        got = self.events(self.saved(), awake=5120.0)     # saved without "awake"
        self.assertEqual(self.joined(self.spans(got, "stopped")), (0, agent.ENDED_UNKNOWN_S))


class SleepLogTest(unittest.TestCase):
    """Reading Windows' log of its sleeps (wevtutil's XML), without Windows."""

    def setUp(self):
        sys.path.insert(0, AGENT)
        import platform_win
        self.pw = platform_win

    def xml(self, *events):
        ns = "http://schemas.microsoft.com/win/2004/08/events/event"
        return "".join(
            f'<Event xmlns="{ns}"><System><Provider Name="Microsoft-Windows-Kernel-Power"/>'
            f'<EventID>{i}</EventID><TimeCreated SystemTime="{t}"/></System></Event>'
            for i, t in events)

    def test_pairs_of_begin_and_end(self):
        start = self.pw._utc("2026-11-29T10:00:00Z")
        end = self.pw._utc("2026-11-29T22:00:00Z")
        text = self.xml((42, "2026-11-29T11:00:00.1234567Z"), (107, "2026-11-29T12:00:00.0000000Z"),
                        (506, "2026-11-29T13:00:00Z"), (507, "2026-11-29T14:30:00Z"),
                        (109, "2026-11-29T20:00:00Z"))
        got = self.pw.parse_sleep_events(text, start, end)
        self.assertEqual([(round(a - start, 3), round(b - start, 3)) for a, b in got],
                         [(3600.123, 7200), (10800, 16200), (36000, 43200)])

    def test_a_sleep_going_on_at_the_start_and_junk(self):
        start = self.pw._utc("2026-11-29T10:00:00Z")
        text = self.xml((107, "2026-11-29T10:30:00Z"), (42, "not a time")) + "<Event/>"
        got = self.pw.parse_sleep_events(text, start, start + 7200)
        self.assertEqual([(a - start, b - start) for a, b in got], [(0, 1800)])

    def test_modern_standby_that_hibernated_is_one_sleep_from_its_own_start(self):
        # End task at 20:00, the laptop used until 22:00, then Modern Standby (506), which
        # hibernated at 02:00 (42); woken at 07:00, Windows logs 107 for the hibernation and
        # then 507 for the standby. Any end closed any begin, so 107 closed the standby and the
        # 507 left over "closed" a sleep from the start of the window: the night and the two
        # hours of use before it were all asleep, and End task sent nothing at all.
        start = self.pw._utc("2026-11-29T20:00:00Z")
        end = self.pw._utc("2026-11-30T07:00:00Z")
        text = self.xml((506, "2026-11-29T22:00:00Z"), (42, "2026-11-30T02:00:00Z"),
                        (107, "2026-11-30T06:59:50Z"), (507, "2026-11-30T06:59:55Z"))
        got = self.pw.parse_sleep_events(text, start, end)
        self.assertEqual([(a - start, b - start) for a, b in got], [(7200, 39595)])
        gap = agent._gap(start, end, "ended", 12, slept=got)
        self.assertEqual(sum(e["duration"] for e in gap if e["type"] == "stopped"), 7200)

    def test_an_end_with_no_begin_closes_a_sleep_only_as_the_first_mark(self):
        start = self.pw._utc("2026-11-29T10:00:00Z")
        end = start + 6 * 3600
        # a 507 whose 506 isn't in the log, after a sleep and a wake: it says nothing more
        text = self.xml((42, "2026-11-29T11:00:00Z"), (107, "2026-11-29T12:00:00Z"),
                        (507, "2026-11-29T13:00:00Z"))
        got = self.pw.parse_sleep_events(text, start, end)
        self.assertEqual([(a - start, b - start) for a, b in got], [(3600, 7200)])
        # each begin has its own end: a 107 doesn't end Modern Standby, nor a 507 a sleep
        text = self.xml((506, "2026-11-29T11:00:00Z"), (107, "2026-11-29T12:00:00Z"),
                        (507, "2026-11-29T13:00:00Z"), (42, "2026-11-29T14:00:00Z"),
                        (507, "2026-11-29T14:30:00Z"), (107, "2026-11-29T15:00:00Z"))
        got = self.pw.parse_sleep_events(text, start, end)
        self.assertEqual([(a - start, b - start) for a, b in got], [(3600, 10800), (14400, 18000)])

    def test_the_boot_after_a_shutdown_is_not_in_this_log(self):
        # 27 is Kernel-Boot's ("the boot type was ..."), not Kernel-Power's, so the query never
        # returns it: a shutdown (109) is off until the window ends, the agent's start
        self.assertNotIn(27, self.pw.SLEEP_ENDS)
        start = self.pw._utc("2026-11-29T10:00:00Z")
        text = self.xml((109, "2026-11-29T12:00:00Z"))
        got = self.pw.parse_sleep_events(text, start, start + 4 * 3600)
        self.assertEqual([(a - start, b - start) for a, b in got], [(7200, 14400)])

    def test_the_query_and_a_failing_wevtutil(self):
        import types
        calls = []

        def run(args, **kw):
            calls.append((args, kw))
            return types.SimpleNamespace(returncode=0, stdout=self.xml(), stderr="")

        self.assertEqual(self.pw.sleep_periods(1795000000.0, 1795036000.0, run=run), [])
        args, kw = calls[0]
        self.assertEqual(args[:3], ["wevtutil", "qe", "System"])
        self.assertIn("Microsoft-Windows-Kernel-Power", args[3])
        self.assertIn("EventID=507", args[3])
        self.assertEqual(kw["creationflags"], self.pw.CREATE_NO_WINDOW)
        self.assertLessEqual(kw["timeout"], 10)
        failed = lambda args, **kw: types.SimpleNamespace(returncode=5, stdout="", stderr="Access denied")
        self.assertIsNone(self.pw.sleep_periods(1795000000.0, 1795036000.0, run=failed))

        def slow(args, **kw):
            import subprocess
            raise subprocess.TimeoutExpired(args, kw["timeout"])

        self.assertIsNone(self.pw.sleep_periods(1795000000.0, 1795036000.0, run=slow))


FAKE_MAIN = textwrap.dedent("""
    import sys, types
    sys.path.insert(0, sys.argv[1])
    import agent
    fake = types.SimpleNamespace(NAME="fake", get_idle_seconds=lambda: 0.0,
                                 get_active_window=lambda: ("editor", "notes"))
    agent.backend = fake
    sys.argv = ["agent.py", "--config", sys.argv[2]]
    agent.main()
""")


@unittest.skipIf(sys.platform.startswith("win"), "POSIX signals")
class RestartTest(unittest.TestCase):
    """The real agent, stopped two ways and started again (with its last tick moved two
    minutes back, as if the restart came that much later)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cfg = os.path.join(self.dir, "config.toml")
        self.spool = os.path.join(self.dir, "spool.sqlite")
        with open(self.cfg, "w") as f:
            f.write(f'server_url = "http://127.0.0.1:9"\ntoken = "{"t" * 20}"\n'
                    f'device = "test-pc"\npoll_interval = 0.2\nflush_interval = 0.2\n'
                    f'bridge_port = 0\nspool_path = "{self.spool}"\n')

    def start(self):
        p = subprocess.Popen([sys.executable, "-c", FAKE_MAIN, AGENT, self.cfg],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        for _ in range(20):
            if "[xrnmoni]" in p.stdout.readline():
                break
        else:
            self.fail("no banner")
        time.sleep(1.0)
        return p

    def shift_last_tick(self, seconds):
        s = agent.Spool(self.spool)
        saved = s.get_state("last_tick")
        saved["wall"] -= seconds
        if saved.get("awake") is not None:     # awake all along: the restart came that much later
            saved["awake"] -= seconds
        if saved.get("open"):
            saved["open"]["start"] -= seconds
        s.set_state("last_tick", saved)
        s.close()
        return saved

    def events(self):
        s = agent.Spool(self.spool)
        self.addCleanup(s.close)
        return [e for _, e in s.peek(10000)]

    def test_end_task_then_a_restart_sends_ended(self):
        p = self.start()
        p.kill()                               # SIGKILL: what End task does
        p.wait(timeout=10)
        saved = self.shift_last_tick(120)
        self.assertIsNone(saved["clean"])
        p = self.start()
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=15)
        stopped = [e for e in self.events() if e["type"] == "stopped"]
        self.assertTrue(stopped)
        self.assertEqual({e["title"] for e in stopped}, {"ended"})
        self.assertGreater(sum(e["duration"] for e in stopped), 115)
        self.assertAlmostEqual(stopped[0]["ts_start"], saved["wall"], delta=0.01)

    def test_stopped_by_hand_says_so_in_its_shutdown_and_its_gap(self):
        p = self.start()
        p.send_signal(signal.SIGTERM)          # systemctl --user stop
        p.wait(timeout=15)
        shutdowns = [e for e in self.events() if e["type"] == "shutdown"]
        self.assertEqual([e["title"] for e in shutdowns], ["stopped"])
        saved = self.shift_last_tick(120)
        self.assertEqual(saved["clean"], "stopped")
        p = self.start()
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=15)
        stopped = [e for e in self.events() if e["type"] == "stopped"]
        self.assertEqual({e["title"] for e in stopped}, {"stopped"})
        self.assertGreater(sum(e["duration"] for e in stopped), 115)
        apps = [e for e in self.events() if e["type"] == "app"]
        # the clean stop sent its open interval: nothing of it is sent twice
        self.assertEqual(len({(e["ts_start"], e["ts_end"]) for e in apps}), len(apps))


if __name__ == "__main__":
    unittest.main()
