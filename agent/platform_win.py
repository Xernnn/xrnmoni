"""Windows backend: foreground window, idle time (keyboard, mouse and gamepad), fullscreen
and lock state.

Talks to user32, kernel32 and wtsapi32 through ctypes, and only through one `_Win32` object
(`_api`), so the logic below can be tested on any OS with a fake one
(tests/test_platform_win.py). The public functions never raise: a call that fails is
logged once and reported as "don't know" (None / 0.0).

Also here, for windows/launcher.py: a hidden window that tells the agent to stop and write
what it has when Windows ends the session (or `taskkill /pid` asks it to close), and a
per-session mutex so a second copy of the agent doesn't count the same time twice.
"""
import _thread
import atexit
import ctypes
import logging
import math
import ntpath
import re
import signal
import threading
import time

NAME = "win32"
log = logging.getLogger("xrnmoni.platform_win")

FRAME_HOST = "applicationframehost.exe"   # hosts the window frame of every UWP app
LOCK_APPS = {"lockapp.exe"}               # the lock screen
GENERIC_HOSTS = {"wwahost.exe"}           # runs JavaScript UWP apps: the app id names the app
# Games in a program named for something else, known by how their window's title starts:
# Minecraft Java runs in Java's own javaw.exe, the Store's Roblox in Windows10Universal.exe.
GAME_TITLES = {("javaw.exe", "Minecraft"), ("java.exe", "Minecraft"), ("windows10universal.exe", "Roblox")}
MAX_TITLE = 1024

ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183

WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004            # about to suspend: some 2 s to act
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013    # a registered power setting changed (lParam says which)
# The display turning off or on. On Modern Standby machines that is how a lid closed shows up
# to a desktop program: Windows may send PBT_APMSUSPEND there only on hibernation, and pauses
# desktop programs soon after the screen goes off.
GUID_CONSOLE_DISPLAY_STATE = "6fe69556-704a-47a0-8f24-c28d936fda47"
DISPLAY_OFF, DISPLAY_ON, DISPLAY_DIMMED = 0, 1, 2
CTRL_C_EVENT, CTRL_BREAK_EVENT, CTRL_CLOSE_EVENT = 0, 1, 2
CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT = 5, 6

_api = None
_warned = set()
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _get_api():
    global _api
    if _api is None:
        _api = _Win32()
    return _api


def _warn_once(what, err):
    key = (what, type(err).__name__, str(err))
    if key not in _warned:
        _warned.add(key)
        log.warning("%s failed: %s", what, err)


def _clean(text):
    """Window titles as text that can be stored: GetWindowTextW is UTF-16, and a title can
    hold half of a surrogate pair (or both halves as separate code points), which UTF-8,
    JSON consumers and SQLite refuse. Rejoin pairs, replace lone halves, drop control
    characters and cap the length."""
    if not text:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return _CONTROL.sub(" ", text).strip()[:MAX_TITLE]


def _is_denied(err):
    return isinstance(err, PermissionError) or getattr(err, "winerror", None) == ERROR_ACCESS_DENIED


def _process_name(api, pid):
    """The exe name of a process. An elevated (or protected) process still answers
    QueryFullProcessImageNameW with limited rights; if even that is refused, the process
    list has its name; failing both, "elevated" (refused) or "unknown" (gone)."""
    refused = False
    try:
        return ntpath.basename(api.process_image(pid)) or "unknown"
    except Exception as e:
        refused = _is_denied(e)
    try:
        name = api.snapshot_name(pid)
        if name:
            return name
    except Exception as e:
        refused = refused or _is_denied(e)
    return "elevated" if refused else "unknown"


def _uwp_app_pid(api, hwnd, host_pid):
    """A UWP app's top-level window belongs to ApplicationFrameHost.exe; the app itself owns
    a child window (its CoreWindow). Return that child's process, if there is one."""
    try:
        children = api.child_windows(hwnd)
    except Exception as e:
        _warn_once("child windows", e)
        return None
    for child in children:
        try:
            pid = api.window_pid(child)
        except Exception:
            continue
        if pid and pid != host_pid:
            return pid
    return None


def _app_name(api, hwnd, pid):
    name = _process_name(api, pid)
    if name.lower() == FRAME_HOST:
        app_pid = _uwp_app_pid(api, hwnd, pid)
        if app_pid:
            pid, name = app_pid, _process_name(api, app_pid)
    if name.lower() in GENERIC_HOSTS:
        aumid = api.process_aumid(pid)   # "Contoso.SomeApp_8wekyb3d8bbwe!App"
        if aumid:
            name = aumid.split("!")[0].rsplit("_", 1)[0] or name
    return name


def _session_locked(api):
    try:
        return api.session_locked()
    except Exception as e:
        _warn_once("session lock state", e)
        return None


def get_active_window():
    """Return (app_name, window_title) for the foreground window, or (None, None) when no
    app is in front: no foreground window, the lock screen, or a locked session."""
    try:
        api = _get_api()
    except Exception as e:
        _warn_once("Win32 API", e)
        return None, None
    if _session_locked(api):
        return None, None
    try:
        hwnd = api.foreground_window()
    except Exception as e:
        _warn_once("foreground window", e)
        return None, None
    if not hwnd:
        return None, None
    try:
        pid = api.window_pid(hwnd)
        app = _app_name(api, hwnd, pid) if pid else "unknown"
    except Exception as e:
        _warn_once("window process", e)
        app = "unknown"
    if app.lower() in LOCK_APPS:
        return None, None
    try:
        title = _clean(api.window_text(hwnd))
    except Exception as e:
        _warn_once("window title", e)
        title = ""
    for exe, game in GAME_TITLES:
        if app.lower() == exe and title.startswith(game):
            app = game
    return app, title


def get_idle_seconds():
    """Seconds since the last keyboard, mouse or gamepad input in this session.
    GetLastInputInfo sees only the keyboard and mouse, so a game played with a controller
    looked idle after a minute; Xbox-style controllers (XInput) are asked too."""
    try:
        api = _get_api()
        last = api.last_input_tick()
        now = api.tick_count()
    except Exception as e:
        _warn_once("idle time", e)
        return 0.0
    # Both are 32-bit millisecond tick counts that wrap every 49.7 days, so subtract modulo
    # 2**32. A "negative" result (input stamped a tick after we read the clock) is no idle.
    diff = (now - last) & 0xFFFFFFFF
    if diff >= 0x80000000:
        diff = 0
    return min(diff / 1000.0, _gamepads.idle_seconds(api))


# XInput's trigger threshold: a trigger barely touched is not input. A stick counts as moved
# only once it is STICK_MOVE from where it was last counted (a trigger TRIGGER_MOVE): a worn
# stick resting at the edge of its dead zone, or on any other line, flickers by a few units on
# every read, and with fixed cells that flicker was input for ever.
TRIGGER_THRESHOLD = 30
STICK_MOVE, TRIGGER_MOVE = 3000, 32


def _pad_state(state):
    """A controller's (buttons, lt, rt, (lx, ly), (rx, ry)), a trigger under its threshold 0."""
    buttons, lt, rt, lx, ly, rx, ry = state

    def trigger(v):
        return v if v > TRIGGER_THRESHOLD else 0

    return (buttons, trigger(lt), trigger(rt), (lx, ly), (rx, ry))


def _pad_moved(was, now):
    """Whether a controller's state `now` is input since `was`, the state last counted."""
    if was[0] != now[0]:
        return True
    if any(abs(a - b) >= TRIGGER_MOVE for a, b in zip(was[1:3], now[1:3])):
        return True
    return any((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 >= STICK_MOVE ** 2
               for a, b in zip(was[3:], now[3:]))


class _Gamepads:
    """When an XInput controller last moved. Each call reads the four slots; a button, a
    trigger or a stick moved from where it was last counted is input, and that becomes the
    new place to measure from. A controller seen for the first time is not input."""

    SLOTS = 4

    def __init__(self):
        self.seen = {}
        self.last_input = None

    def idle_seconds(self, api):
        try:
            now = api.tick_count64() / 1000.0
            for slot in range(self.SLOTS):
                state = api.xinput_state(slot)
                if state is None:
                    self.seen.pop(slot, None)
                    continue
                state = _pad_state(state)
                if slot not in self.seen:
                    self.seen[slot] = state
                elif _pad_moved(self.seen[slot], state):
                    self.last_input = now
                    self.seen[slot] = state
        except Exception as e:
            _warn_once("gamepad state", e)
            return math.inf
        if self.last_input is None or now < self.last_input:
            return math.inf
        return now - self.last_input


_gamepads = _Gamepads()

# The desktop and the taskbar cover the monitor too, but nobody watches them.
SHELL_CLASSES = {"progman", "workerw", "shell_traywnd"}


def is_fullscreen():
    """True when the window in front covers its whole monitor: a video or a game in
    fullscreen. A maximised window isn't (its frame reaches past the monitor, and Windows
    says it is zoomed); neither are the desktop, the taskbar and a screensaver. None when it
    can't tell."""
    try:
        api = _get_api()
        if api.screensaver_running():   # fullscreen too, but it means nobody is there
            return False
        hwnd = api.foreground_window()
        if not hwnd or hwnd == api.shell_window():
            return False
        if (api.window_class(hwnd) or "").lower() in SHELL_CLASSES or api.is_zoomed(hwnd):
            return False
        window, monitor = api.window_rect(hwnd), api.monitor_rect(hwnd)
    except Exception as e:
        _warn_once("fullscreen check", e)
        return None
    # within a pixel: a program that isn't DPI-aware sees both rounded to its own scale
    return all(abs(a - b) <= 1 for a, b in zip(window, monitor))


def boot_time():
    """When Windows started, to the tick: the clock minus GetTickCount64, which counts on
    through sleep. psutil's is the clock minus the uptime in whole seconds, so it moves by up
    to a second from one start of the agent to the next."""
    try:
        return time.time() - _get_api().tick_count64() / 1000.0
    except Exception as e:
        _warn_once("boot time", e)
        import psutil
        return psutil.boot_time()


def elapsed_seconds():
    """Seconds since Windows started, sleep included, unmoved when the clock is set: what
    CLOCK_BOOTTIME is on Linux. The agent calls a gap in wall time sleep only when this
    clock saw it too, so the time service setting the clock forward isn't sleep."""
    try:
        return _get_api().tick_count64() / 1000.0
    except Exception as e:
        _warn_once("tick count", e)
        return time.time()


def _modern_standby(api):
    """True on a Modern Standby (S0ix, "AoAc") machine, None when Windows won't say."""
    try:
        return api.modern_standby()
    except Exception as e:
        _warn_once("power capabilities", e)
        return None


def awake_seconds():
    """Seconds the machine has been awake (QueryUnbiasedInterruptTime: sleep and hibernation
    left out). With elapsed_seconds the agent tells the agent being paused (both moved) from
    a suspend (only the elapsed one did). None on Modern Standby machines, or when Windows
    won't say: there Windows itself pauses desktop programs while the screen is off and this
    clock runs on, and a lid closed must not look like the agent being stopped."""
    try:
        api = _get_api()
    except Exception as e:
        _warn_once("Win32 API", e)
        return None
    if _modern_standby(api) is not False:
        return None
    try:
        return api.unbiased_ticks() / 1e7
    except Exception as e:
        _warn_once("unbiased interrupt time", e)
        return None


# Windows' own record of its sleeps (Microsoft-Windows-Kernel-Power in the System log, which a
# standard user may read): when each began and ended, each kind with its own end. 42 / 107 a
# sleep or hibernation and the resume from it, 506 / 507 Modern Standby entered and left (a
# standby that hibernates logs 42 inside it, then 107 and 507 on the wake), 109 a shutdown.
# The end of a shutdown is the boot after it, which is Kernel-Boot's event 27, not
# Kernel-Power's, so the query never returns it: a shutdown lasts to the end of the window,
# the agent's start at the sign-in after that boot. (Fast Startup keeps the boot across a
# shutdown, so the agent finds itself in the same one.)
SLEEP_PAIRS = {42: 107, 506: 507, 109: None}
SLEEP_BEGINS = set(SLEEP_PAIRS)
SLEEP_ENDS = {e for e in SLEEP_PAIRS.values() if e is not None}
WEVTUTIL_TIMEOUT_S = 10
CREATE_NO_WINDOW = 0x08000000   # wevtutil is a console program: no window flashing up


def _utc(text):
    """An event's TimeCreated SystemTime ("2026-11-29T10:00:00.1234567Z"), epoch seconds."""
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d+))?Z?", text or "")
    if not m:
        raise ValueError(f"not a time: {text!r}")
    import calendar
    whole = calendar.timegm(tuple(int(g) for g in m.groups()[:6]) + (0, 0, 0))
    return whole + (float("0." + m.group(7)) if m.group(7) else 0.0)


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))


def _events(xml_text):
    """(time, provider, event id) of each Event in wevtutil's /f:xml output (Event elements one
    after another), earliest first; ones without a time or an id are left out."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring("<Events>" + (xml_text or "") + "</Events>")
    out = []
    for ev in root:
        ident = ev.find("./{*}System/{*}EventID")
        when = ev.find("./{*}System/{*}TimeCreated")
        provider = ev.find("./{*}System/{*}Provider")
        if ident is None or when is None:
            continue
        try:
            out.append((_utc(when.get("SystemTime")), provider.get("Name") if provider is not None else None,
                        int(ident.text)))
        except (TypeError, ValueError):
            continue
    return sorted(out, key=lambda m: (m[0], m[2]))


def _system_log(query, run=None):
    """wevtutil's XML for the System log events `query` selects (an XPath filter). A standard
    user may read the System log. Raises when wevtutil fails or takes too long."""
    import subprocess
    run = run or subprocess.run
    done = run(["wevtutil", "qe", "System", f"/q:{query}", "/f:xml", "/c:2000"],
               capture_output=True, text=True, errors="replace", timeout=WEVTUTIL_TIMEOUT_S,
               creationflags=CREATE_NO_WINDOW)
    if done.returncode != 0:
        raise OSError(f"wevtutil said {done.returncode}: {(done.stderr or '').strip()[:200]}")
    return done.stdout


def parse_sleep_events(xml_text, start, end):
    """(from, to) sleeps within [start, end], earliest first and none overlapping, from
    wevtutil's /f:xml output (Event elements one after another). Each begin is closed only by
    its own kind's end (SLEEP_PAIRS). An end seen first of all closes a sleep that was going on
    before the window, from `start`; any other end with no begin of its kind before it says
    nothing (when the standby a 507 ends began isn't in the log, after a sleep and a wake, it
    was not the whole time since `start`). A sleep never seen to end ends at `end`."""
    marks = [(t, ident) for t, _, ident in _events(xml_text)]
    ends = {e: b for b, e in SLEEP_PAIRS.items() if e is not None}
    out, began = [], {}     # began: begin id -> when the sleep of that kind began
    for n, (t, ident) in enumerate(marks):
        if ident in SLEEP_PAIRS:
            began.setdefault(ident, t)
        elif ident in ends:
            if ends[ident] in began:
                out.append((began.pop(ends[ident]), t))
            elif n == 0:
                out.append((start, t))
    out += [(t, end) for t in began.values()]
    merged = []
    for a, b in sorted((max(a, start), min(b, end)) for a, b in out):
        if b <= a:
            continue
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def sleep_periods(start, end, run=None):
    """When Windows slept between `start` and `end` (epoch seconds), from its System log:
    [(from, to), ...], or None when the log can't be read. The agent uses it where the awake
    clock can't be trusted (Modern Standby), to tell a night asleep from a night the agent
    wasn't running."""
    ids = " or ".join(f"EventID={i}" for i in sorted(SLEEP_BEGINS | SLEEP_ENDS))
    query = ("*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and (" + ids + ")"
             f" and TimeCreated[@SystemTime>='{_iso(start - 600)}']"
             f" and TimeCreated[@SystemTime<='{_iso(end + 60)}']]]")
    try:
        return parse_sleep_events(_system_log(query, run), start, end)
    except Exception as e:
        _warn_once("system sleep log", e)
        return None


# When a boot shut down, from the same System log: User32's 1074 when a program or the user asked
# for it, then Kernel-Power's 109 as the kernel begins it, EventLog's 6006 as the event log stops
# and Kernel-General's 13 at the very end. A 1074 alone is a shutdown called off (or the power gone
# before Windows went down). A power cut writes none of them, only Kernel-Power's 41 at the boot
# after it.
SHUTDOWN_ASKED = ("User32", 1074)
SHUTDOWN_DONE = {("Microsoft-Windows-Kernel-Power", 109), ("EventLog", 6006),
                 ("Microsoft-Windows-Kernel-General", 13)}
SHUTDOWN_STEPS_S = 600   # from a shutdown asked for to its last step, at most


def parse_shutdown(xml_text, start, end):
    """When the first shutdown within [start, end] began, from wevtutil's /f:xml output: the
    earliest of its marks (the 1074 that asked for it, when there is one) within
    SHUTDOWN_STEPS_S before the first mark only a shutdown that happened writes. None when there
    is no such mark."""
    marks = [(t, (p, i)) for t, p, i in _events(xml_text)
             if start <= t <= end and ((p, i) in SHUTDOWN_DONE or (p, i) == SHUTDOWN_ASKED)]
    done = [t for t, key in marks if key in SHUTDOWN_DONE]
    if not done:
        return None
    return min(t for t, _ in marks if done[0] - SHUTDOWN_STEPS_S <= t <= done[0])


def shutdown_time(start, end, run=None):
    """When the boot that was running at `start` shut down, before `end` (the start of this
    one), from the System log: epoch seconds, or None when the log has no shutdown there (the
    power was lost) or can't be read. The agent sends the awake time from its last tick in
    that boot to this as not recording, when it wasn't stopped by the shutdown itself."""
    kinds = SHUTDOWN_DONE | {SHUTDOWN_ASKED}
    names = " or ".join(f"@Name='{p}'" for p in sorted({p for p, _ in kinds}))
    ids = " or ".join(f"EventID={i}" for i in sorted({i for _, i in kinds}))
    query = (f"*[System[Provider[{names}] and ({ids})"
             f" and TimeCreated[@SystemTime>='{_iso(start)}']"
             f" and TimeCreated[@SystemTime<='{_iso(end + 60)}']]]")
    try:
        return parse_shutdown(_system_log(query, run), start, end)
    except Exception as e:
        _warn_once("system shutdown log", e)
        return None


_stop_reason = None


def stop_reason(signum=None):
    """Why the agent was asked to stop: "system" when Windows shuts down or restarts,
    "logoff" when the user signs out, "stopped" for anything else (windows\\stop.ps1,
    taskkill, a closed console, Restart Manager)."""
    return _stop_reason or "stopped"


def is_locked():
    """True when the session is locked (or switched away from), False when it is in use,
    None when Windows can't tell us."""
    try:
        api = _get_api()
    except Exception as e:
        _warn_once("Win32 API", e)
        return None
    state = _session_locked(api)
    if state is not None:
        return bool(state)
    try:
        hwnd = api.foreground_window()
        if hwnd:
            pid = api.window_pid(hwnd)
            if pid and _process_name(api, pid).lower() in LOCK_APPS:
                return True
    except Exception as e:
        _warn_once("lock screen check", e)
    return None


# ---- stopping cleanly when the session ends ----------------------------------------------

def _interrupt_main(reason):
    """Stop the agent the way Ctrl-C or SIGTERM would: its own handler (SIGTERM if it
    installed one, else KeyboardInterrupt) runs in the main thread and writes what it has.
    Windows sends no signals to a windowed process, so this is the only way to reach it."""
    global _stop_reason
    log.info("stopping: %s", reason)
    _stop_reason = {"session end": "system", "logoff": "logoff"}.get(reason, "stopped")
    sig = signal.SIGTERM if callable(signal.getsignal(signal.SIGTERM)) else signal.SIGINT
    try:
        _thread.interrupt_main(sig)
    except TypeError:  # Python < 3.10 takes no signal number
        _thread.interrupt_main()


# WM_ENDSESSION's lParam (WinUser.h): no flag is the system shutting down or restarting.
ENDSESSION_CLOSEAPP = 0x00000001   # Restart Manager closing this program
ENDSESSION_LOGOFF = 0x80000000     # the user signing out
_power ={"suspend": None, "resume": None, "display_off": None, "display_on": None}


def watch_power(on_suspend=None, on_resume=None, on_display_off=None, on_display_on=None):
    """The agent's callbacks for the hidden window's power notices: on_suspend when the
    machine is about to suspend, on_resume when it is back, on_display_off / on_display_on
    for the display (without those, the display's notices go to on_suspend / on_resume).
    They run on the window's thread; on_suspend may take up to ~1.5 s (Windows waits ~2 s)."""
    _power.update(suspend=on_suspend, resume=on_resume, display_off=on_display_off,
                  display_on=on_display_on)


def _power_event(kind):
    fn = _power.get(kind)
    if fn:
        try:
            fn()
        except Exception as e:
            log.warning("%s handler failed: %s", kind, e)


class _SessionEnd:
    """What the hidden window and the console handler do with each message, kept apart
    from the Win32 plumbing so it can be tested anywhere. `read_setting(lparam)` reads a
    PBT_POWERSETTINGCHANGE's (setting GUID, value)."""

    def __init__(self, on_end, exited, wait=5.0, read_setting=None):
        self.on_end = on_end
        self.exited = exited
        self.wait = wait
        self.read_setting = read_setting
        self._stopping = False
        self._lock = threading.Lock()

    def _stop(self, reason):
        with self._lock:
            if self._stopping:
                return
            self._stopping = True
        try:
            self.on_end(reason)
        except Exception as e:
            log.warning("stop handler failed: %s", e)

    def on_power(self, wparam, lparam):
        if wparam == PBT_APMSUSPEND:
            _power_event("suspend")
        elif wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
            _power_event("resume")
        elif wparam == PBT_POWERSETTINGCHANGE and self.read_setting:
            try:
                guid, value = self.read_setting(lparam)
            except Exception as e:
                _warn_once("power setting", e)
                return 1
            if guid == GUID_CONSOLE_DISPLAY_STATE:
                if value == DISPLAY_OFF:
                    _power_event("display_off" if _power.get("display_off") else "suspend")
                elif value == DISPLAY_ON:
                    _power_event("display_on" if _power.get("display_on") else "resume")
        return 1   # TRUE: nothing here refuses a suspend

    def on_message(self, msg, wparam, lparam=0):
        """Return the window procedure's result, or None for DefWindowProc."""
        if msg == WM_POWERBROADCAST:
            return self.on_power(wparam, lparam)
        if msg == WM_QUERYENDSESSION:
            return 1      # yes, the session may end; WM_ENDSESSION follows if it does
        if msg == WM_ENDSESSION:
            if wparam:    # it is ending: once we return, Windows may end the process
                # ENDSESSION_CLOSEAPP: not the session, Restart Manager closing this program
                # (an installer replacing files it holds); it is a stop, and a gap follows.
                # ENDSESSION_LOGOFF: the user signing out, while the machine stays on.
                if lparam & ENDSESSION_CLOSEAPP:
                    self._stop("close app")
                elif lparam & ENDSESSION_LOGOFF:
                    self._stop("logoff")
                else:
                    self._stop("session end")
                self.exited.wait(self.wait)
            return 0
        if msg == WM_CLOSE:   # taskkill /pid (without /f), windows/stop.ps1
            self._stop("close")
            return 0
        return None

    def on_console(self, event):
        """Console control events (only when run from a console). Ctrl-C and Ctrl-Break are
        Python's own; closing the console, logoff and shutdown end the process as soon as
        this returns, so stop the agent and wait for it first."""
        if event in (CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT):
            self._stop({CTRL_CLOSE_EVENT: "console closed",
                        CTRL_LOGOFF_EVENT: "logoff"}.get(event, "session end"))
            self.exited.wait(self.wait)
            return True
        return False


_exited = threading.Event()
atexit.register(_exited.set)
_watching = False
_keep = []  # ctypes callbacks and handles that must outlive the call that made them


def start_session_watch(on_end=_interrupt_main, wait=5.0):
    """Create the hidden top-level window (message-only windows don't get WM_ENDSESSION) on
    a thread of its own, and a console handler if there is a console. Returns True when the
    window is up."""
    global _watching
    if _watching:   # one window per process: the class keeps the first window procedure
        return True
    try:
        api = _get_api()
        watch = _SessionEnd(on_end, _exited, wait, read_setting=api.read_power_setting)
        _watching = api.start_session_watch(watch)
    except Exception as e:
        _warn_once("session watch", e)
    return _watching


def unprotect(blob):
    """The bytes DPAPI sealed for this Windows account (windows\\install.ps1 seals the device
    token and the bridge secret so). Raises OSError when this account can't unseal them."""
    return _get_api().unprotect(blob)


def claim_single_instance(name):
    """True if no other process in this logon session holds `name`; keeps holding it."""
    try:
        return _get_api().claim_mutex("Local\\" + name)
    except Exception as e:
        _warn_once("single-instance mutex", e)
        return True


# ---- the real Win32 API ------------------------------------------------------------------

class _Win32:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    WTS_CURRENT_SESSION = 0xFFFFFFFF
    WTSSessionInfoEx = 25
    WTS_SESSIONSTATE_LOCK = 0
    WTS_SESSIONSTATE_UNLOCK = 1
    WTSDisconnected = 4

    def __init__(self):
        from ctypes import wintypes as w

        self.w = w
        self.user32 = u = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.wtsapi32 = t = ctypes.WinDLL("wtsapi32", use_last_error=True)
        LRESULT = ctypes.c_ssize_t

        def proto(fn, restype, *argtypes):
            fn.restype, fn.argtypes = restype, list(argtypes)

        self.ENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.CTRLPROC = ctypes.WINFUNCTYPE(w.BOOL, w.DWORD)

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]

        class WTSINFOEX_LEVEL1_W(ctypes.Structure):
            _fields_ = [("SessionId", w.ULONG), ("SessionState", ctypes.c_int),
                        ("SessionFlags", w.LONG), ("WinStationName", w.WCHAR * 33),
                        ("UserName", w.WCHAR * 21), ("DomainName", w.WCHAR * 18),
                        ("LogonTime", ctypes.c_longlong), ("ConnectTime", ctypes.c_longlong),
                        ("DisconnectTime", ctypes.c_longlong),
                        ("LastInputTime", ctypes.c_longlong), ("CurrentTime", ctypes.c_longlong),
                        ("IncomingBytes", w.DWORD), ("OutgoingBytes", w.DWORD),
                        ("IncomingFrames", w.DWORD), ("OutgoingFrames", w.DWORD),
                        ("IncomingCompressedBytes", w.DWORD), ("OutgoingCompressedBytes", w.DWORD)]

        class WTSINFOEXW(ctypes.Structure):
            _fields_ = [("Level", w.DWORD), ("Data", WTSINFOEX_LEVEL1_W)]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT),
                        ("dwFlags", w.DWORD)]

        class XINPUT_GAMEPAD(ctypes.Structure):
            _fields_ = [("wButtons", w.WORD), ("bLeftTrigger", w.BYTE), ("bRightTrigger", w.BYTE),
                        ("sThumbLX", w.SHORT), ("sThumbLY", w.SHORT),
                        ("sThumbRX", w.SHORT), ("sThumbRY", w.SHORT)]

        class XINPUT_STATE(ctypes.Structure):
            _fields_ = [("dwPacketNumber", w.DWORD), ("Gamepad", XINPUT_GAMEPAD)]

        self.MONITORINFO, self.XINPUT_STATE = MONITORINFO, XINPUT_STATE
        self._xinput = False  # not loaded yet; None when there is no XInput

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [("style", w.UINT), ("lpfnWndProc", self.WNDPROC),
                        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                        ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HANDLE),
                        ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                        ("lpszClassName", w.LPCWSTR)]

        self.LASTINPUTINFO, self.WTSINFOEXW, self.WNDCLASSW = LASTINPUTINFO, WTSINFOEXW, WNDCLASSW

        proto(u.GetForegroundWindow, w.HWND)
        proto(u.GetWindowTextLengthW, ctypes.c_int, w.HWND)
        proto(u.GetWindowTextW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
        proto(u.GetWindowThreadProcessId, w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
        proto(u.EnumChildWindows, w.BOOL, w.HWND, self.ENUMPROC, w.LPARAM)
        proto(u.GetLastInputInfo, w.BOOL, ctypes.POINTER(LASTINPUTINFO))
        proto(u.GetClassNameW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
        proto(u.SystemParametersInfoW, w.BOOL, w.UINT, w.UINT, w.LPVOID, w.UINT)
        self.RegisterPowerSettingNotification = getattr(u, "RegisterPowerSettingNotification", None)
        if self.RegisterPowerSettingNotification:   # Vista and later
            proto(self.RegisterPowerSettingNotification, w.HANDLE, w.HANDLE, ctypes.c_void_p, w.DWORD)
        proto(u.GetShellWindow, w.HWND)
        proto(u.IsZoomed, w.BOOL, w.HWND)
        proto(u.GetWindowRect, w.BOOL, w.HWND, ctypes.POINTER(w.RECT))
        proto(u.MonitorFromWindow, w.HMONITOR, w.HWND, w.DWORD)
        proto(u.GetMonitorInfoW, w.BOOL, w.HMONITOR, ctypes.POINTER(MONITORINFO))
        proto(u.RegisterClassW, w.ATOM, ctypes.POINTER(WNDCLASSW))
        proto(u.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
              ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
        proto(u.DefWindowProcW, LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        proto(u.GetMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
        proto(u.TranslateMessage, w.BOOL, ctypes.POINTER(w.MSG))
        proto(u.DispatchMessageW, LRESULT, ctypes.POINTER(w.MSG))
        proto(k.GetTickCount, w.DWORD)
        proto(k.QueryUnbiasedInterruptTime, w.BOOL, ctypes.POINTER(ctypes.c_uint64))
        try:  # optional: without it the agent just can't tell a pause from a suspend
            self.powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
            proto(self.powrprof.GetPwrCapabilities, w.BOOLEAN, ctypes.c_void_p)
        except (OSError, AttributeError):
            self.powrprof = None
        proto(k.GetTickCount64, ctypes.c_uint64)
        proto(k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        proto(k.CloseHandle, w.BOOL, w.HANDLE)
        proto(k.QueryFullProcessImageNameW, w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR,
              ctypes.POINTER(w.DWORD))
        proto(k.GetModuleHandleW, w.HMODULE, w.LPCWSTR)
        proto(k.GetConsoleWindow, w.HWND)
        proto(k.SetConsoleCtrlHandler, w.BOOL, self.CTRLPROC, w.BOOL)
        proto(k.CreateMutexW, w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
        self.GetApplicationUserModelId = getattr(k, "GetApplicationUserModelId", None)  # Win8+
        if self.GetApplicationUserModelId:
            proto(self.GetApplicationUserModelId, w.LONG, w.HANDLE,
                  ctypes.POINTER(ctypes.c_uint32), w.LPWSTR)
        proto(t.WTSQuerySessionInformationW, w.BOOL, w.HANDLE, w.DWORD, ctypes.c_int,
              ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD))
        proto(t.WTSFreeMemory, None, ctypes.c_void_p)

    def _error(self):
        return ctypes.WinError(ctypes.get_last_error())

    # windows
    def foreground_window(self):
        return self.user32.GetForegroundWindow() or 0

    def window_text(self, hwnd):
        n = self.user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        got = self.user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf[:max(got, 0)]  # by length, not .value, so a NUL inside doesn't cut it short

    def window_pid(self, hwnd):
        pid = self.w.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    def window_class(self, hwnd):
        buf = ctypes.create_unicode_buffer(256)
        n = self.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value if n > 0 else ""

    def screensaver_running(self):
        SPI_GETSCREENSAVERRUNNING = 0x0072
        running = self.w.BOOL()
        if not self.user32.SystemParametersInfoW(SPI_GETSCREENSAVERRUNNING, 0,
                                                 ctypes.byref(running), 0):
            raise self._error()
        return bool(running.value)

    def shell_window(self):
        return self.user32.GetShellWindow() or 0

    def is_zoomed(self, hwnd):
        return bool(self.user32.IsZoomed(hwnd))

    def window_rect(self, hwnd):
        r = self.w.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            raise self._error()
        return r.left, r.top, r.right, r.bottom

    def monitor_rect(self, hwnd):
        MONITOR_DEFAULTTONEAREST = 2
        mon = self.user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        info = self.MONITORINFO(cbSize=ctypes.sizeof(self.MONITORINFO))
        if not mon or not self.user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            raise self._error()
        r = info.rcMonitor
        return r.left, r.top, r.right, r.bottom

    def xinput_state(self, slot):
        """A connected controller's (buttons, lt, rt, lx, ly, rx, ry), else None."""
        if self._xinput is False:
            self._xinput = None
            for dll in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
                try:
                    lib = ctypes.WinDLL(dll)
                except OSError:
                    continue
                lib.XInputGetState.restype = self.w.DWORD
                lib.XInputGetState.argtypes = [self.w.DWORD, ctypes.POINTER(self.XINPUT_STATE)]
                self._xinput = lib
                break
        if self._xinput is None:
            return None
        st = self.XINPUT_STATE()
        if self._xinput.XInputGetState(slot, ctypes.byref(st)) != 0:  # not connected
            return None
        g = st.Gamepad
        return (g.wButtons, g.bLeftTrigger & 0xFF, g.bRightTrigger & 0xFF,
                g.sThumbLX, g.sThumbLY, g.sThumbRX, g.sThumbRY)

    def child_windows(self, hwnd):
        found = []

        def add(child, _):
            found.append(child)
            return True

        self.user32.EnumChildWindows(hwnd, self.ENUMPROC(add), 0)
        return found

    # processes
    def _open(self, pid):
        h = self.kernel32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            raise self._error()
        return h

    def process_image(self, pid):
        h = self._open(pid)
        try:
            size = self.w.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if not self.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                raise self._error()
            return buf.value
        finally:
            self.kernel32.CloseHandle(h)

    def snapshot_name(self, pid):
        import psutil  # the process list: names even processes we may not open
        return psutil.Process(pid).name()

    def process_aumid(self, pid):
        if not self.GetApplicationUserModelId:
            return None
        try:
            h = self._open(pid)
        except OSError:
            return None
        try:
            n = ctypes.c_uint32(256)
            buf = ctypes.create_unicode_buffer(n.value)
            if self.GetApplicationUserModelId(h, ctypes.byref(n), buf) != 0:
                return None  # APPMODEL_ERROR_NO_APPLICATION: not a packaged app
            return buf.value
        finally:
            self.kernel32.CloseHandle(h)

    # input and session
    def last_input_tick(self):
        info = self.LASTINPUTINFO(cbSize=ctypes.sizeof(self.LASTINPUTINFO))
        if not self.user32.GetLastInputInfo(ctypes.byref(info)):
            raise self._error()
        return info.dwTime

    def tick_count(self):
        return self.kernel32.GetTickCount()

    def tick_count64(self):
        return self.kernel32.GetTickCount64()   # ms since boot, sleep included; never wraps

    def unbiased_ticks(self):
        """100 ns units since boot, sleep and hibernation left out."""
        t = ctypes.c_uint64()
        if not self.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(t)):
            raise self._error()
        return t.value

    def modern_standby(self):
        """SYSTEM_POWER_CAPABILITIES.AoAc: the BOOLEAN at byte 20 of the structure (76 bytes;
        read into a larger buffer)."""
        if self.powrprof is None:
            raise OSError("powrprof.dll not loaded")
        buf = (ctypes.c_ubyte * 128)()
        if not self.powrprof.GetPwrCapabilities(buf):
            raise self._error()
        return bool(buf[20])

    def unprotect(self, blob):
        """CryptUnprotectData (crypt32) on what [Security.Cryptography.ProtectedData]::Protect
        sealed with CurrentUser scope and no entropy. .NET passes that as an empty DATA_BLOB,
        so the same goes here. The result is LocalAlloc'd: LocalFree after copying it."""
        w = self.w

        class DATA_BLOB(ctypes.Structure):   # CRYPT_INTEGER_BLOB: DWORD cbData; BYTE *pbData
            _fields_ = [("cbData", w.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        fn = crypt32.CryptUnprotectData
        fn.restype = w.BOOL
        fn.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.POINTER(w.LPWSTR), ctypes.POINTER(DATA_BLOB),
                       w.LPVOID, w.LPVOID, w.DWORD, ctypes.POINTER(DATA_BLOB)]
        self.kernel32.LocalFree.restype = w.HLOCAL
        self.kernel32.LocalFree.argtypes = [w.HLOCAL]
        CRYPTPROTECT_UI_FORBIDDEN = 0x1
        blob = bytes(blob)
        buf = (ctypes.c_ubyte * max(len(blob), 1)).from_buffer_copy(blob.ljust(1, b"\0"))
        sealed = DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
        entropy, out = DATA_BLOB(0, None), DATA_BLOB()
        if not fn(ctypes.byref(sealed), None, ctypes.byref(entropy), None, None,
                  CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)):
            raise self._error()
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            self.kernel32.LocalFree(ctypes.cast(out.pbData, w.HLOCAL))

    def session_locked(self):
        buf, size = ctypes.c_void_p(), self.w.DWORD()
        if not self.wtsapi32.WTSQuerySessionInformationW(
                None, self.WTS_CURRENT_SESSION, self.WTSSessionInfoEx,
                ctypes.byref(buf), ctypes.byref(size)):
            raise self._error()
        try:
            info = ctypes.cast(buf, ctypes.POINTER(self.WTSINFOEXW)).contents
            if info.Level != 1:
                return None
            data = info.Data
            if data.SessionState == self.WTSDisconnected:   # another user switched in
                return True
            # (Windows 7 reported these two the wrong way round; 10 and 11 don't.)
            if data.SessionFlags == self.WTS_SESSIONSTATE_LOCK:
                return True
            if data.SessionFlags == self.WTS_SESSIONSTATE_UNLOCK:
                return False
            return None
        finally:
            self.wtsapi32.WTSFreeMemory(buf)

    @staticmethod
    def _guid_bytes(text):
        import uuid
        return uuid.UUID(text).bytes_le    # GUID's in-memory layout

    def read_power_setting(self, lparam):
        """A PBT_POWERSETTINGCHANGE's POWERBROADCAST_SETTING: GUID PowerSetting, DWORD
        DataLength, then the data (a DWORD for the display state). (guid text, value)."""
        import uuid
        raw = ctypes.string_at(lparam, 20)
        guid = str(uuid.UUID(bytes_le=raw[:16]))
        length = int.from_bytes(raw[16:20], "little")
        if length < 4:
            return guid, None
        return guid, int.from_bytes(ctypes.string_at(lparam + 20, 4), "little")

    def register_display_notice(self, hwnd):
        if not self.RegisterPowerSettingNotification:
            return False
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(self._guid_bytes(GUID_CONSOLE_DISPLAY_STATE))
        _keep.append(guid)
        DEVICE_NOTIFY_WINDOW_HANDLE = 0
        return bool(self.RegisterPowerSettingNotification(hwnd, ctypes.byref(guid),
                                                          DEVICE_NOTIFY_WINDOW_HANDLE))

    # the hidden window
    def start_session_watch(self, watch):
        ready = threading.Event()
        result = []

        def wndproc(hwnd, msg, wparam, lparam):
            try:
                r = watch.on_message(msg, wparam, lparam)
            except Exception:
                r = None
            if r is None:
                return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)
            return r

        def run():
            proc = self.WNDPROC(wndproc)
            _keep.append(proc)
            hinst = self.kernel32.GetModuleHandleW(None)
            cls = self.WNDCLASSW(lpfnWndProc=proc, hInstance=hinst,
                                 lpszClassName="xrnmoni-session-watch")
            self.user32.RegisterClassW(ctypes.byref(cls))
            hwnd = self.user32.CreateWindowExW(0, "xrnmoni-session-watch", "xrnmoni", 0,
                                               0, 0, 0, 0, None, None, hinst, None)
            result.append(bool(hwnd))
            if not hwnd:
                log.warning("hidden window not created: %s", self._error())
            else:
                try:
                    if not self.register_display_notice(hwnd):
                        log.warning("display on/off notices not available")
                except Exception as e:
                    log.warning("display on/off notices not available: %s", e)
            ready.set()
            if not hwnd:
                return
            msg = self.w.MSG()
            while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                self.user32.TranslateMessage(ctypes.byref(msg))
                self.user32.DispatchMessageW(ctypes.byref(msg))

        threading.Thread(target=run, name="xrnmoni-session-watch", daemon=True).start()
        ready.wait(5)

        if self.kernel32.GetConsoleWindow():
            handler = self.CTRLPROC(lambda event: bool(watch.on_console(event)))
            _keep.append(handler)
            self.kernel32.SetConsoleCtrlHandler(handler, True)
        return bool(result and result[0])

    def claim_mutex(self, name):
        h = self.kernel32.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if not h:
            raise self._error()
        _keep.append(h)
        return err != ERROR_ALREADY_EXISTS
