"""The Windows backend's logic, run on any OS against a fake Win32 API.

platform_win talks to Windows only through one `_Win32` object, so these tests swap in
`FakeWin32` and check what the agent gets back: UWP apps behind ApplicationFrameHost,
elevated windows, the lock screen, idle time across the 32-bit tick wrap, odd titles, and
that nothing raises. On Windows, `RealWin32Test` also calls the real API once.

    python -m unittest tests.test_platform_win
"""
import os
import signal
import sys
import threading
import time
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agent"))

import platform_win  # noqa: E402  (imports on any OS; loads Win32 only when first used)


class FakeWin32:
    def __init__(self):
        self.foreground = 0
        self.windows = {}    # hwnd -> (pid, title, [child hwnds])
        self.images = {}     # pid -> full path, or an exception to raise
        self.snapshot = {}   # pid -> name from the process list, or an exception
        self.aumids = {}     # pid -> AppUserModelID
        self.last_input = 0
        self.ticks = 0
        self.ticks64 = 0
        self.lock = False    # True / False / None, or an exception
        self.raise_on = set()
        self.classes = {}    # hwnd -> window class
        self.shell = 0
        self.zoomed = set()
        self.rects = {}      # hwnd -> (left, top, right, bottom)
        self.monitor = (0, 0, 1920, 1080)
        self.pads = {}       # slot -> (buttons, lt, rt, lx, ly, rx, ry)
        self.saver = False   # a screensaver running
        self.unbiased = 0    # 100 ns units, sleep left out
        self.aoac = False    # Modern Standby, or an exception
        self.sealed = {}     # DPAPI: sealed bytes -> what they unseal to for this account

    def _maybe_raise(self, name):
        if name in self.raise_on:
            raise OSError(1, f"{name} failed")

    def foreground_window(self):
        self._maybe_raise("foreground_window")
        return self.foreground

    def window_text(self, hwnd):
        self._maybe_raise("window_text")
        return self.windows[hwnd][1]

    def window_pid(self, hwnd):
        self._maybe_raise("window_pid")
        return self.windows[hwnd][0]

    def child_windows(self, hwnd):
        self._maybe_raise("child_windows")
        return list(self.windows[hwnd][2])

    def process_image(self, pid):
        v = self.images.get(pid)
        if isinstance(v, BaseException):
            raise v
        if v is None:
            raise OSError(87, "The parameter is incorrect")
        return v

    def snapshot_name(self, pid):
        v = self.snapshot.get(pid)
        if isinstance(v, BaseException):
            raise v
        return v

    def process_aumid(self, pid):
        return self.aumids.get(pid)

    def last_input_tick(self):
        self._maybe_raise("last_input_tick")
        return self.last_input

    def tick_count(self):
        return self.ticks

    def tick_count64(self):
        self._maybe_raise("tick_count64")
        return self.ticks64

    def session_locked(self):
        if isinstance(self.lock, BaseException):
            raise self.lock
        return self.lock

    def window_class(self, hwnd):
        return self.classes.get(hwnd, "Chrome_WidgetWin_1")

    def shell_window(self):
        return self.shell

    def screensaver_running(self):
        return self.saver

    def is_zoomed(self, hwnd):
        return hwnd in self.zoomed

    def window_rect(self, hwnd):
        self._maybe_raise("window_rect")
        return self.rects[hwnd]

    def monitor_rect(self, hwnd):
        return self.monitor

    def unbiased_ticks(self):
        self._maybe_raise("unbiased_ticks")
        return self.unbiased

    def unprotect(self, blob):
        if blob not in self.sealed:
            raise OSError(13, "The data is invalid")
        return self.sealed[blob]

    def modern_standby(self):
        if isinstance(self.aoac, BaseException):
            raise self.aoac
        return self.aoac

    def xinput_state(self, slot):
        self._maybe_raise("xinput_state")
        return self.pads.get(slot)


def denied():
    return PermissionError(13, "Access is denied")


class Base(unittest.TestCase):
    def setUp(self):
        self.api = FakeWin32()
        self._old = platform_win._api
        platform_win._api = self.api
        platform_win._warned.clear()
        platform_win._gamepads = platform_win._Gamepads()

    def tearDown(self):
        platform_win._api = self._old

    def window(self, hwnd, pid, title, exe, children=()):
        self.api.windows[hwnd] = (pid, title, list(children))
        if exe is not None:
            self.api.images[pid] = "C:\\Program Files\\App\\" + exe


class ActiveWindowTest(Base):
    def test_plain_window_reports_exe_name_and_title(self):
        self.window(10, 100, "notes.txt - Notepad", "notepad.exe")
        self.api.foreground = 10
        self.assertEqual(platform_win.get_active_window(), ("notepad.exe", "notes.txt - Notepad"))

    def test_no_foreground_window(self):
        self.api.foreground = 0
        self.assertEqual(platform_win.get_active_window(), (None, None))

    def test_uwp_app_is_named_after_its_own_process_not_the_frame_host(self):
        # Calculator: the top-level window belongs to ApplicationFrameHost.exe; the app's
        # CoreWindow is a child owned by CalculatorApp.exe.
        self.window(20, 200, "Calculator", "ApplicationFrameHost.exe", children=[21, 22])
        self.window(21, 200, "", None)                        # the frame host's own child
        self.window(22, 300, "Calculator", "CalculatorApp.exe")
        self.api.foreground = 20
        self.assertEqual(platform_win.get_active_window(), ("CalculatorApp.exe", "Calculator"))

    def test_uwp_app_in_a_generic_host_is_named_by_its_app_id(self):
        self.window(30, 200, "Some App", "ApplicationFrameHost.exe", children=[31])
        self.window(31, 310, "", "WWAHost.exe")
        self.api.aumids[310] = "Contoso.SomeApp_8wekyb3d8bbwe!App"
        self.api.foreground = 30
        self.assertEqual(platform_win.get_active_window(), ("Contoso.SomeApp", "Some App"))

    def test_a_game_in_a_program_named_for_something_else_has_its_own_name(self):
        # Minecraft Java runs in Java's own javaw.exe and the Store's Roblox in Windows10Universal.exe:
        # neither name says a game, so the starter rules' *minecraft* and *roblox* missed both.
        cases = [("javaw.exe", "Minecraft 1.21.4 - Singleplayer", "Minecraft"),
                 ("java.exe", "Minecraft* 1.20.1 - Multiplayer (3rd-party Server)", "Minecraft"),
                 ("Windows10Universal.exe", "Roblox", "Roblox"),
                 ("javaw.exe", "Eclipse IDE - Minecraft mod", "javaw.exe"),
                 ("Windows10Universal.exe", "Some App", "Windows10Universal.exe"),
                 ("notepad.exe", "Minecraft seeds.txt - Notepad", "notepad.exe")]
        for n, (exe, title, app) in enumerate(cases):
            with self.subTest(exe=exe, title=title):
                self.window(70 + n, 700 + n, title, exe)
                self.api.foreground = 70 + n
                self.assertEqual(platform_win.get_active_window(), (app, title))

    def test_frame_host_without_an_app_child_stays_the_frame_host(self):
        self.window(40, 200, "Settings", "ApplicationFrameHost.exe", children=[])
        self.api.foreground = 40
        self.assertEqual(platform_win.get_active_window(), ("ApplicationFrameHost.exe", "Settings"))

    def test_elevated_window_falls_back_to_the_process_list_name(self):
        self.window(50, 500, "Administrator: Terminal", None)
        self.api.images[500] = denied()
        self.api.snapshot[500] = "WindowsTerminal.exe"
        self.api.foreground = 50
        self.assertEqual(platform_win.get_active_window(),
                         ("WindowsTerminal.exe", "Administrator: Terminal"))

    def test_elevated_window_with_no_name_at_all_says_elevated(self):
        self.window(51, 510, "Setup", None)
        self.api.images[510] = denied()
        self.api.snapshot[510] = denied()
        self.api.foreground = 51
        self.assertEqual(platform_win.get_active_window(), ("elevated", "Setup"))

    def test_process_gone_says_unknown(self):
        self.window(52, 520, "Closing", None)   # process_image raises "parameter incorrect"
        self.api.foreground = 52
        self.assertEqual(platform_win.get_active_window(), ("unknown", "Closing"))

    def test_lock_screen_is_no_app(self):
        self.window(60, 600, "Windows Default Lock Screen", "LockApp.exe")
        self.api.foreground = 60
        self.assertEqual(platform_win.get_active_window(), (None, None))

    def test_locked_session_is_no_app_even_if_a_window_is_still_foreground(self):
        self.window(61, 610, "notes.txt - Notepad", "notepad.exe")
        self.api.foreground = 61
        self.api.lock = True
        self.assertEqual(platform_win.get_active_window(), (None, None))

    def test_titles_become_storable_text(self):
        cases = {
            "a\ud83d\ude00b": "a\U0001F600b",      # a pair split by the UTF-16 API is rejoined
            "bad\ud800half": "bad\ufffdhalf",      # a lone half can't go into UTF-8: replaced
            "two\r\nlines\x00": "two lines",       # control characters and NULs
            "x" * 5000: "x" * platform_win.MAX_TITLE,
            None: "",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw[:20] if raw else raw):
                self.window(70, 700, raw, "app.exe")
                self.api.foreground = 70
                app, title = platform_win.get_active_window()
                self.assertEqual(title, want)
                title.encode("utf-8")  # must not raise

    def test_a_failing_call_loses_only_what_it_was_for(self):
        self.window(80, 800, "notes", "app.exe")
        self.window(81, 810, "Settings", "ApplicationFrameHost.exe", children=[])
        cases = [
            ("foreground_window", 80, (None, None)),
            ("window_text", 80, ("app.exe", "")),
            ("window_pid", 80, ("unknown", "notes")),
            ("child_windows", 81, ("ApplicationFrameHost.exe", "Settings")),
        ]
        for failing, hwnd, want in cases:
            with self.subTest(failing=failing):
                self.api.foreground = hwnd
                self.api.raise_on = {failing}
                self.assertEqual(platform_win.get_active_window(), want)

    def test_a_failing_lock_check_does_not_stop_app_tracking(self):
        self.window(82, 820, "notes", "app.exe")
        self.api.foreground = 82
        self.api.lock = OSError(5, "WTS failed")
        self.assertEqual(platform_win.get_active_window(), ("app.exe", "notes"))

    def test_api_that_cannot_load_reports_nothing(self):
        def broken():
            raise OSError("no user32 here")
        platform_win._api = None
        old = platform_win._Win32
        platform_win._Win32 = broken
        try:
            self.assertEqual(platform_win.get_active_window(), (None, None))
            self.assertEqual(platform_win.get_idle_seconds(), 0.0)
            self.assertIsNone(platform_win.is_locked())
        finally:
            platform_win._Win32 = old


class IdleTest(Base):
    def test_idle_seconds(self):
        self.api.last_input, self.api.ticks = 1_000, 91_000
        self.assertEqual(platform_win.get_idle_seconds(), 90.0)

    def test_tick_count_wraps_after_49_days(self):
        self.api.last_input = 0xFFFFFFFF - 999   # 1 s before the wrap
        self.api.ticks = 4_000                    # 4 s after it
        self.assertEqual(platform_win.get_idle_seconds(), 5.0)

    def test_input_stamped_just_after_now_is_no_idle_not_49_days(self):
        self.api.last_input, self.api.ticks = 10_016, 10_000
        self.assertEqual(platform_win.get_idle_seconds(), 0.0)

    def test_failure_is_zero_idle(self):
        self.api.raise_on = {"last_input_tick"}
        self.assertEqual(platform_win.get_idle_seconds(), 0.0)


class GamepadTest(Base):
    """A game played with a controller is input, though GetLastInputInfo never sees it."""

    REST = (0, 0, 0, 300, -500, 120, 80)   # sticks resting a little off centre

    def setUp(self):
        super().setUp()
        self.api.last_input, self.api.ticks = 0, 600_000   # no keyboard or mouse for 10 min
        self.api.ticks64 = 600_000

    def idle_after(self, seconds, pad):
        self.api.ticks += seconds * 1000
        self.api.ticks64 += seconds * 1000
        self.api.pads[0] = pad
        return platform_win.get_idle_seconds()

    def test_a_button_press_is_input(self):
        self.assertEqual(self.idle_after(0, self.REST), 600.0)  # first seen: no input yet
        self.assertEqual(self.idle_after(2, (0x1000, 0, 0, 300, -500, 120, 80)), 0.0)  # A
        self.assertEqual(self.idle_after(2, self.REST), 0.0)    # let go: a change too
        self.assertEqual(self.idle_after(30, self.REST), 30.0)

    def test_moving_a_stick_or_pulling_a_trigger_is_input(self):
        self.idle_after(0, self.REST)
        self.assertEqual(self.idle_after(2, (0, 0, 0, 30000, -500, 120, 80)), 0.0)
        self.idle_after(60, (0, 0, 0, 30000, -500, 120, 80))
        self.assertEqual(self.idle_after(2, (0, 0, 200, 30000, -500, 120, 80)), 0.0)

    def test_a_resting_stick_jittering_inside_its_dead_zone_is_not_input(self):
        self.idle_after(0, self.REST)
        for jitter in ((0, 0, 0, 900, -1200, 40, 300), (0, 0, 10, -600, 200, 500, -90), self.REST):
            idle = self.idle_after(20, jitter)
        self.assertEqual(idle, 660.0)

    def test_a_worn_stick_flickering_on_an_edge_for_two_hours_is_not_input(self):
        # at the edge of the dead zone (7849), and across a line the old cells were cut at
        for a, b in (((0, 0, 0, 7840, 0, 0, 0), (0, 0, 0, 7860, 0, 0, 0)),
                     ((0, 0, 0, 12285, 9000, 0, 0), (0, 0, 0, 12290, 9000, 0, 0))):
            with self.subTest(a=a):
                platform_win._gamepads.__init__()
                self.api.ticks64 = 600_000
                self.idle_after(0, a)
                for i in range(3600):                 # every 2 s for two hours
                    idle = self.idle_after(2, b if i % 2 else a)
                self.assertGreaterEqual(idle, 7200.0)

    def test_a_slow_real_move_counts_once_it_is_far_enough(self):
        self.idle_after(0, self.REST)
        self.assertEqual(self.idle_after(2, (0, 0, 0, 2000, -500, 120, 80)), 602.0)
        self.assertEqual(self.idle_after(2, (0, 0, 0, 3400, -500, 120, 80)), 0.0)

    def test_no_controller_or_no_xinput_leaves_the_keyboard_and_mouse_idle(self):
        self.assertEqual(self.idle_after(0, None), 600.0)
        self.api.raise_on.add("xinput_state")
        self.assertEqual(platform_win.get_idle_seconds(), 600.0)


class FullscreenTest(Base):
    """A window covering its whole monitor (a video or game in fullscreen) is watched."""

    def setUp(self):
        super().setUp()
        self.window(70, 700, "Cat videos - YouTube - Google Chrome", "chrome.exe")
        self.api.foreground = 70

    def test_a_window_covering_the_monitor_is_fullscreen(self):
        self.api.rects[70] = (0, 0, 1920, 1080)
        self.assertIs(platform_win.is_fullscreen(), True)

    def test_on_a_second_monitor_too(self):
        self.api.monitor = (1920, 0, 4480, 1440)
        self.api.rects[70] = (1920, 0, 4480, 1440)
        self.assertIs(platform_win.is_fullscreen(), True)

    def test_a_maximised_window_is_not(self):
        self.api.rects[70] = (-8, -8, 1928, 1040)     # its frame reaches past the monitor
        self.assertIs(platform_win.is_fullscreen(), False)
        self.api.rects[70] = (0, 0, 1920, 1080)       # even one that fills it, if zoomed
        self.api.zoomed.add(70)
        self.assertIs(platform_win.is_fullscreen(), False)

    def test_an_ordinary_window_is_not(self):
        self.api.rects[70] = (100, 100, 1200, 800)
        self.assertIs(platform_win.is_fullscreen(), False)

    def test_the_desktop_and_the_taskbar_are_not(self):
        self.api.rects[70] = (0, 0, 1920, 1080)
        for cls in ("Progman", "WorkerW"):
            self.api.classes[70] = cls
            self.assertIs(platform_win.is_fullscreen(), False)
        self.api.classes.pop(70)
        self.api.shell = 70
        self.assertIs(platform_win.is_fullscreen(), False)

    def test_a_screensaver_is_not(self):
        self.window(71, 710, "", "Bubbles.scr")
        self.api.foreground = 71
        self.api.rects[71] = (0, 0, 1920, 1080)
        self.api.saver = True
        self.assertIs(platform_win.is_fullscreen(), False)

    def test_no_window_or_a_failing_call(self):
        self.api.foreground = 0
        self.assertIs(platform_win.is_fullscreen(), False)
        self.api.foreground = 70
        self.api.raise_on.add("window_rect")
        self.assertIsNone(platform_win.is_fullscreen())


class LockTest(Base):
    def test_session_lock_state(self):
        self.api.foreground = 0
        for state, want in ((True, True), (False, False)):
            with self.subTest(state=state):
                self.api.lock = state
                self.assertIs(platform_win.is_locked(), want)

    def test_lock_app_in_front_counts_as_locked_when_the_session_cannot_tell(self):
        self.window(60, 600, "", "LockApp.exe")
        self.api.foreground = 60
        self.api.lock = None
        self.assertIs(platform_win.is_locked(), True)

    def test_unknown_when_nothing_can_tell(self):
        self.window(61, 610, "notes", "notepad.exe")
        self.api.foreground = 61
        self.api.lock = OSError(5, "WTS failed")
        self.assertIsNone(platform_win.is_locked())


class SessionEndTest(unittest.TestCase):
    """The hidden window's decisions: Windows ends the session (or taskkill asks politely),
    the agent is told once and given a few seconds to write what it has."""

    def make(self, exited=True):
        calls = []
        done = threading.Event()
        if exited:
            done.set()
        watch = platform_win._SessionEnd(lambda reason: calls.append(reason), done, wait=0.2)
        return watch, calls

    def test_query_end_session_says_yes_and_does_nothing_yet(self):
        watch, calls = self.make()
        self.assertEqual(watch.on_message(platform_win.WM_QUERYENDSESSION, 0), 1)
        self.assertEqual(calls, [])

    def test_end_session_stops_the_agent_and_waits_for_it(self):
        watch, calls = self.make(exited=False)
        self.assertEqual(watch.on_message(platform_win.WM_ENDSESSION, 1), 0)
        self.assertEqual(calls, ["session end"])

    def test_restart_manager_closing_the_agent_is_a_stop_not_the_session_ending(self):
        # ENDSESSION_CLOSEAPP in lParam: an installer replacing files the agent holds, not a
        # logoff; recorded as "system", the gap until its restart showed nothing at all
        watch, calls = self.make()
        self.assertEqual(watch.on_message(platform_win.WM_ENDSESSION, 1, platform_win.ENDSESSION_CLOSEAPP), 0)
        self.assertEqual(calls, ["close app"])
        global_reason = platform_win._stop_reason
        try:
            import unittest.mock as mock
            with mock.patch.object(platform_win._thread, "interrupt_main", lambda *a: None):
                platform_win._interrupt_main("close app")
                self.assertEqual(platform_win.stop_reason(), "stopped")
                platform_win._interrupt_main("session end")
                self.assertEqual(platform_win.stop_reason(), "system")
        finally:
            platform_win._stop_reason = global_reason

    def test_signing_out_is_a_logoff_not_the_machine_shutting_down(self):
        # WM_ENDSESSION's lParam: ENDSESSION_LOGOFF (0x80000000) is the user signing out; no
        # flag is the system shutting down or restarting. Both were "system", which excused
        # the quiet after a sign-out however long the PC was then used without recording.
        self.assertEqual(platform_win.ENDSESSION_LOGOFF, 0x80000000)
        self.assertEqual(platform_win.ENDSESSION_CLOSEAPP, 0x00000001)
        critical = 0x40000000   # ENDSESSION_CRITICAL: forced, but still a sign-out
        for lparam in (platform_win.ENDSESSION_LOGOFF, platform_win.ENDSESSION_LOGOFF | critical,
                       -0x80000000):   # a 32-bit LPARAM arrives sign-extended
            with self.subTest(lparam=hex(lparam)):
                watch, calls = self.make()
                self.assertEqual(watch.on_message(platform_win.WM_ENDSESSION, 1, lparam), 0)
                self.assertEqual(calls, ["logoff"])
        watch, calls = self.make()
        watch.on_message(platform_win.WM_ENDSESSION, 1, critical)
        self.assertEqual(calls, ["session end"])
        watch, calls = self.make()
        self.assertTrue(watch.on_console(platform_win.CTRL_LOGOFF_EVENT))
        self.assertEqual(calls, ["logoff"])
        saved = platform_win._stop_reason
        try:
            with unittest.mock.patch.object(platform_win._thread, "interrupt_main", lambda *a: None):
                platform_win._interrupt_main("logoff")
                self.assertEqual(platform_win.stop_reason(), "logoff")
                platform_win._interrupt_main("session end")
                self.assertEqual(platform_win.stop_reason(), "system")
        finally:
            platform_win._stop_reason = saved

    def test_cancelled_end_session_keeps_running(self):
        watch, calls = self.make()
        watch.on_message(platform_win.WM_ENDSESSION, 0)
        self.assertEqual(calls, [])

    def test_close_from_taskkill_stops_once(self):
        watch, calls = self.make()
        self.assertEqual(watch.on_message(platform_win.WM_CLOSE, 0), 0)
        watch.on_message(platform_win.WM_CLOSE, 0)
        watch.on_message(platform_win.WM_ENDSESSION, 1)
        self.assertEqual(calls, ["close"])

    def test_other_messages_go_to_the_default_handler(self):
        watch, calls = self.make()
        self.assertIsNone(watch.on_message(0x0001, 0))  # WM_CREATE
        self.assertEqual(calls, [])

    def test_console_close_logoff_and_shutdown_stop_the_agent(self):
        for event in (platform_win.CTRL_CLOSE_EVENT, platform_win.CTRL_LOGOFF_EVENT,
                      platform_win.CTRL_SHUTDOWN_EVENT):
            with self.subTest(event=event):
                watch, calls = self.make()
                self.assertTrue(watch.on_console(event))
                self.assertEqual(len(calls), 1)

    def test_ctrl_c_is_left_to_python(self):
        watch, calls = self.make()
        self.assertFalse(watch.on_console(platform_win.CTRL_C_EVENT))
        self.assertEqual(calls, [])


class InterruptMainTest(unittest.TestCase):
    """The default stop goes through the agent's own signal handling."""

    def run_in_thread(self, fn):
        t = threading.Thread(target=fn)
        t.start()
        t.join()

    def test_uses_the_agents_sigterm_handler_when_it_has_one(self):
        got = []
        old = signal.signal(signal.SIGTERM, lambda s, f: got.append(s))
        try:
            self.run_in_thread(lambda: platform_win._interrupt_main("test"))
            for _ in range(100):           # the handler runs in this (main) thread
                if got:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(got, [signal.SIGTERM])
        finally:
            signal.signal(signal.SIGTERM, old)

    def test_falls_back_to_keyboard_interrupt(self):
        old = signal.signal(signal.SIGTERM, signal.SIG_DFL)
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.run_in_thread(lambda: platform_win._interrupt_main("test"))
                for _ in range(100):
                    threading.Event().wait(0.01)
        finally:
            signal.signal(signal.SIGTERM, old)


class NoPywin32Test(unittest.TestCase):
    def test_backend_needs_only_ctypes(self):
        # pywin32 was installed on every PC (and into the exe) for three calls; ctypes has them.
        with open(platform_win.__file__, encoding="utf-8") as f:
            self.assertNotRegex(f.read(), r"(?m)^\s*(import|from)\s+(win32\w*|pywintypes)\b")
        with open(os.path.join(ROOT, "agent", "requirements.txt"), encoding="utf-8") as f:
            self.assertNotIn("pywin32", f.read())


class ElapsedTest(Base):
    def test_elapsed_seconds_is_the_64_bit_tick_count(self):
        self.api.ticks64 = 50 * 86400 * 1000 + 500   # past where GetTickCount wraps
        self.assertEqual(50 * 86400 + 0.5, platform_win.elapsed_seconds())

    def test_elapsed_seconds_never_raises(self):
        self.api.raise_on.add("tick_count64")
        self.assertIsInstance(platform_win.elapsed_seconds(), float)


class AwakeTest(Base):
    """The clock that stops in sleep, which tells the agent being paused from a suspend."""

    def test_awake_seconds_is_the_unbiased_interrupt_time(self):
        self.api.unbiased = 3600 * 10_000_000 + 5_000_000
        self.assertEqual(3600.5, platform_win.awake_seconds())

    def test_none_on_modern_standby_or_when_windows_wont_say(self):
        # On Modern Standby Windows pauses desktop programs while this clock runs on, so a
        # closed lid would look like the agent being stopped.
        self.api.unbiased = 10_000_000
        self.api.aoac = True
        self.assertIsNone(platform_win.awake_seconds())
        self.api.aoac = OSError(1, "GetPwrCapabilities failed")
        self.assertIsNone(platform_win.awake_seconds())
        self.api.aoac = False
        self.api.raise_on.add("unbiased_ticks")
        self.assertIsNone(platform_win.awake_seconds())


class StopReasonTest(unittest.TestCase):
    def tearDown(self):
        platform_win._stop_reason = None

    def test_session_end_is_system_and_the_rest_is_stopped(self):
        self.assertEqual("stopped", platform_win.stop_reason())
        with unittest.mock.patch.object(platform_win._thread, "interrupt_main"):
            for reason, want in (("session end", "system"), ("logoff", "logoff"),
                                 ("close", "stopped"), ("console closed", "stopped")):
                platform_win._interrupt_main(reason)
                self.assertEqual(want, platform_win.stop_reason())


class UnprotectTest(Base):
    """The config's sealed secrets (windows\\install.ps1 seals them with DPAPI) are unsealed
    through the same API object, so a failure raises for the agent to report."""

    def test_unprotect_is_dpapi_for_this_account(self):
        self.api.sealed = {b"\x01\x00\x00\x00sealed": b"xrnmoni_token"}
        self.assertEqual(platform_win.unprotect(b"\x01\x00\x00\x00sealed"), b"xrnmoni_token")
        with self.assertRaises(OSError):
            platform_win.unprotect(b"sealed for another account")

    def test_the_ctypes_call_passes_the_blobs_and_frees_the_result(self):
        # CryptUnprotectData and LocalFree as C callbacks, so the structures, pointers and
        # the copy out are the ones Windows gets
        import ctypes
        from ctypes import wintypes as w

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", w.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        seen, freed, keep = {}, [], []

        @ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
        def crypt_unprotect(data_in, descr, entropy, reserved, prompt, flags, data_out):
            blob = ctypes.cast(data_in, ctypes.POINTER(BLOB)).contents
            seen["in"] = ctypes.string_at(blob.pbData, blob.cbData)
            ent = ctypes.cast(entropy, ctypes.POINTER(BLOB)).contents
            seen["entropy"] = (ent.cbData, bool(ent.pbData))
            seen["rest"] = (descr, reserved, prompt, flags)
            plain = ctypes.create_string_buffer(b"xrnmoni_token", 13)
            keep.append(plain)
            out = ctypes.cast(data_out, ctypes.POINTER(BLOB)).contents
            out.cbData, out.pbData = 13, ctypes.cast(plain, ctypes.POINTER(ctypes.c_ubyte))
            return 1

        @ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)
        def local_free(mem):
            freed.append(mem)
            return None

        api = platform_win._Win32.__new__(platform_win._Win32)
        api.w = w
        api.kernel32 = unittest.mock.Mock(LocalFree=local_free)
        crypt32 = unittest.mock.Mock(CryptUnprotectData=crypt_unprotect)
        with unittest.mock.patch.object(ctypes, "WinDLL", lambda name, **kw: crypt32, create=True):
            self.assertEqual(api.unprotect(b"\x01\x00\x00\x00sealed"), b"xrnmoni_token")
        self.assertEqual(seen["in"], b"\x01\x00\x00\x00sealed")
        self.assertEqual(seen["entropy"], (0, False))       # no entropy, as .NET passes it
        self.assertEqual(seen["rest"], (None, None, None, 0x1))   # CRYPTPROTECT_UI_FORBIDDEN
        self.assertEqual(freed, [ctypes.addressof(keep[0])])


class BootTimeTest(Base):
    def test_boot_time_is_the_clock_minus_the_64_bit_tick_count(self):
        # psutil's is the clock minus the uptime in whole seconds, so it moved by up to a
        # second from one start of the agent to the next.
        self.api.ticks64 = 3 * 86400 * 1000 + 250   # 3 days, 0.25 s: past the 32-bit wrap
        with unittest.mock.patch.object(platform_win.time, "time", return_value=1.7e9):
            self.assertAlmostEqual(1.7e9 - 3 * 86400 - 0.25, platform_win.boot_time(), places=3)

    def test_boot_time_falls_back_to_psutil(self):
        self.api.raise_on.add("tick_count64")
        with unittest.mock.patch("psutil.boot_time", return_value=1.6e9):
            self.assertEqual(1.6e9, platform_win.boot_time())


@unittest.skipUnless(sys.platform == "win32", "needs Windows")
class RealWin32Test(unittest.TestCase):
    """One pass over the real API (CI's windows-latest job): right types, no exceptions."""

    def setUp(self):
        platform_win._api = None

    def test_real_calls(self):
        app, title = platform_win.get_active_window()
        self.assertTrue(app is None or isinstance(app, str))
        self.assertTrue(title is None or isinstance(title, str))
        idle = platform_win.get_idle_seconds()
        self.assertIsInstance(idle, float)
        self.assertGreaterEqual(idle, 0.0)
        self.assertIn(platform_win.is_locked(), (True, False, None))
        self.assertIn(platform_win.is_fullscreen(), (True, False, None))
        for slot in range(4):
            state = platform_win._get_api().xinput_state(slot)
            self.assertTrue(state is None or len(state) == 7)
        self.assertIn(platform_win._get_api().modern_standby(), (True, False))
        self.assertGreater(platform_win._get_api().unbiased_ticks(), 0)
        awake = platform_win.awake_seconds()
        self.assertTrue(awake is None or 0 < awake <= platform_win.elapsed_seconds() + 1)
        import psutil
        self.assertLess(abs(platform_win.boot_time() - psutil.boot_time()), 5)
        self.assertGreater(platform_win.elapsed_seconds(), 0.0)
        self.assertLess(abs(platform_win.boot_time() + platform_win.elapsed_seconds() - time.time()), 1)
        # the System log of sleeps, as a standard user reads it through wevtutil
        slept = platform_win.sleep_periods(time.time() - 7 * 86400, time.time())
        self.assertIsInstance(slept, list)
        self.assertTrue(all(a < b for a, b in slept))
        # and its shutdowns: wevtutil takes the query (a refusal would read as "power lost")
        import subprocess
        answers = []

        def run(*a, **kw):
            done = subprocess.run(*a, **kw)
            answers.append((done.returncode, (done.stderr or "")[:200]))
            return done

        ended = platform_win.shutdown_time(time.time() - 30 * 86400, platform_win.boot_time(), run=run)
        self.assertEqual(answers[0][0], 0, answers)
        self.assertTrue(ended is None or ended < platform_win.boot_time())
        print(f"\n[real win32] app={app!r} title={title!r} idle={idle} locked={platform_win.is_locked()}"
              f" slept={len(slept)}")

    def test_dpapi_unseals_what_the_installer_seals(self):
        # windows\\common.ps1's Protect-XrnText ([Security.Cryptography.ProtectedData], this
        # account), unsealed by the agent's ctypes CryptUnprotectData
        import base64
        import subprocess
        common = os.path.join(ROOT, "windows", "common.ps1")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                            f". '{common}'; Protect-XrnText 'xrnmoni_round-trip'"],
                           capture_output=True, text=True, timeout=120)
        sealed = (r.stdout.strip().splitlines() or [""])[-1]
        self.assertTrue(sealed.startswith("dpapi:"), r.stdout + r.stderr)
        self.assertNotIn("round-trip", sealed)
        self.assertEqual(platform_win.unprotect(base64.b64decode(sealed[6:])), b"xrnmoni_round-trip")
        with self.assertRaises(OSError):
            platform_win.unprotect(b"not sealed by DPAPI")

    def test_own_process_name(self):
        name = platform_win._process_name(platform_win._get_api(), os.getpid())
        self.assertTrue(name.lower().startswith("python"), name)

    def test_hidden_window_and_single_instance(self):
        self.assertTrue(platform_win.start_session_watch(on_end=lambda reason: None))
        name = f"xrnmoni-test-{os.getpid()}"
        self.assertTrue(platform_win.claim_single_instance(name))
        self.assertFalse(platform_win.claim_single_instance(name))  # a second claim, as a second agent


if __name__ == "__main__":
    unittest.main()
