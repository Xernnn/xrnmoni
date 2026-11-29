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

    def test_a_logoff_is_no_gap(self):
        self.assertEqual(self.got(self.saved(clean="system", open=None)), [])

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
