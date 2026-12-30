#!/usr/bin/env python3
"""xrnmoni agent — runs on each monitored machine (your own PC / laptop).

Tracks:
  * boot time (reported once at start)
  * foreground window intervals  -> {app, title, duration}
  * idle intervals (no input for afk_threshold seconds)
  * browser page intervals forwarded from the browser extension

Every event is written to an on-disk spool (SQLite) as soon as it is made, and
deleted only once the server has taken it, so restarts, crashes and server
outages lose nothing that was already recorded.

Usage:
    pip install -r requirements.txt
    cp config.example.toml config.toml   # then edit it
    python agent.py --config config.toml
"""
import argparse
import base64
import datetime
import hashlib
import hmac
import math
import os
import sys
import time
import json
import re
import signal
import socket
import sqlite3
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, urlunsplit

import psutil
import requests

try:
    import tomllib  # py3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

# ---- platform backend ------------------------------------------------------
if sys.platform.startswith("win"):
    import platform_win as backend
    OS_NAME = "windows"
elif sys.platform.startswith("linux"):
    import platform_linux as backend
    OS_NAME = "linux"
else:
    raise SystemExit(f"unsupported platform: {sys.platform}")


# The agent's version, sent with every post (the hub shows it on its Devices page). Keep it
# with the extension's (extension/manifest.json) when releasing.
VERSION = "1.3.0"


def log(msg):
    print(msg, flush=True)


_ID = re.compile(r"[0-9a-f]{32}")


def new_id():
    """An event's id: the server keeps the first event with a given id and ignores
    resends, so a batch delivered twice (answer lost, crash before the delete) isn't
    counted twice."""
    return uuid.uuid4().hex


def derived_id(*parts):
    """The same id for the same parts, shaped like a UUID4 hex."""
    digest = hashlib.sha256("\x1f".join(map(str, parts)).encode()).digest()
    return uuid.UUID(bytes=digest[:16], version=4).hex


def valid_id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def whole(value):
    """Text without halves of a character: a page that cuts its title in the middle of an emoji
    leaves one, and an older hub never answers a post that holds it, so the same batch would be
    sent again for ever."""
    if not isinstance(value, str) or value.isascii():
        return value
    return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


BOOT_ROUND_S = 10


def boot_event(device, boot_time, boot_id=None):
    """The boot the agent runs in: every start reports it, and one id per boot keeps it to
    one row. Linux names each boot (boot_id). Elsewhere the boot time stands for it, to the
    nearest BOOT_ROUND_S: it is the clock minus the uptime, which moves a little from one
    start to the next."""
    key = boot_id or round(boot_time / BOOT_ROUND_S)
    return {"id": derived_id("boot", device, key), "type": "boot", "ts_start": boot_time}


DEVICE_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,64}")

PRIVATE = "Private"
# A private browser window is recorded as its app and its time with PRIVATE for the title, never the
# page it shows. Edge puts "[InPrivate]" in its title, in every language, and Firefox "Private
# Browsing". A page that merely mentions one of these loses its title too, which errs the right way.
# A small window of Edge's (developer tools, a web app) says neither its name nor this.
PRIVATE_TITLE = re.compile(r"private browsing|incognito|inprivate|\(private\)", re.IGNORECASE)
# Chrome and the browsers made from it give a private window the title of an ordinary one, so none of
# their titles is kept: the page and its title come from the extension, which knows. By process
# (Windows; browser.exe is Coc Coc's and Yandex's) or window class (Linux, where an installed web
# app's is "chrome-<site>-<profile>").
CHROMIUM = re.compile(r"(?:(?:com\.google\.|google-)?chrome|(?:org\.chromium\.)?chromium"
                      r"|(?:com\.)?brave(?:\.browser)?|(?:com\.)?vivaldi(?:\.vivaldi)?"
                      r"|(?:com\.)?opera(?:\.opera)?|arc|thorium|whale|browser)(?:-.*)?")
# Firefox and the browsers made from it end an ordinary window's title with their name alone, and a
# private one's with more, in the browser's language ("Mozilla Firefox duyet web rieng tu").
FIREFOX = {"firefox", "firefox-esr", "org.mozilla.firefox", "zen", "zen-alpha", "zen-browser",
           "app.zen_browser.zen", "librewolf", "floorp", "waterfox"}
FIREFOX_NAMES = {"mozilla firefox", "firefox", "mozilla firefox esr", "firefox esr",
                 "firefox developer edition", "firefox nightly", "nightly", "zen browser", "zen",
                 "librewolf", "floorp", "ablaze floorp", "waterfox"}
EDGE = {"msedge", "microsoft-edge", "microsoft-edge-stable", "com.microsoft.edge"}
EDGE_END = re.compile(r"microsoft\u200b? edge(?: \w+)?$")


def browser_name(app):
    """An app as the lists of browsers have it: no folder, no .exe, small letters."""
    name = (app or "").lower().rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    return name[:-4] if name.endswith(".exe") else name


def kept_title(app, title):
    """The title to keep for a window: PRIVATE for a private browser window, "" where the browser
    doesn't say whether it is one, else the title."""
    name = browser_name(app)
    if CHROMIUM.fullmatch(name):
        return ""
    if title and PRIVATE_TITLE.search(title):
        return PRIVATE
    if title and name in EDGE and not EDGE_END.search(title.lower()):
        return ""
    if title and name in FIREFOX and title.lower().rsplit(" \u2014 ", 1)[-1] not in FIREFOX_NAMES:
        return PRIVATE if any(n in title.lower() for n in ("mozilla firefox", "zen browser")) else ""
    return title


def default_spool_path(platform=sys.platform, env=os.environ, home=os.path.expanduser("~")):
    """Where the outbox lives when the config doesn't say: the per-user state folder."""
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    else:
        base = env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
    return os.path.join(base, "xrnmoni", "spool.sqlite")


def extension_version(platform=sys.platform, env=os.environ, home=os.path.expanduser("~")):
    """The version of the extension in the folder the installers keep it in, where the browser
    loads it from (windows/install.ps1, linux/install.sh), or None when there is none."""
    if platform.startswith("win"):
        base = env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    else:
        base = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    try:
        with open(os.path.join(base, "xrnmoni", "extension", "manifest.json"), encoding="utf-8") as f:
            version = json.load(f).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


PROTECTED = "dpapi:"


def reveal(value, name, platform=None):
    """A secret from the config as it is written: plain, or PROTECTED and base64, which
    windows\\install.ps1 writes for the device token and the bridge secret: sealed with DPAPI
    for this Windows account, so opening the file in Notepad shows neither. (Any program run
    in that account can unseal them, as the agent does.)"""
    if not isinstance(value, str) or not value.startswith(PROTECTED):
        return value
    unprotect = getattr(platform or backend, "unprotect", None)
    if unprotect is None:
        raise SystemExit(f"xrnmoni: {name} in the config is sealed for a Windows account; "
                         "write it in plain text on this machine")
    try:
        return unprotect(base64.b64decode(value[len(PROTECTED):], validate=True)).decode("utf-8")
    except Exception as e:
        raise SystemExit(f"xrnmoni: {name} in the config can't be unsealed by this Windows account "
                         f"({e}); run windows\\install.bat -Reconfigure") from None


class Config:
    def __init__(self, path):
        with open(path, "rb") as f:
            c = tomllib.load(f)
        self.server_url = c["server_url"].rstrip("/")
        self.token = reveal(c["token"], "token")
        self.device = c.get("device") or socket.gethostname()
        if not DEVICE_NAME.fullmatch(self.device):
            # the server refuses the whole batch for such a name; retried one event at a
            # time, that would drop every event
            raise SystemExit(f"xrnmoni: device {self.device!r} must be 1-64 characters "
                             "with no control characters")
        self.poll_interval = float(c.get("poll_interval", 2.0))
        self.flush_interval = float(c.get("flush_interval", 10.0))
        self.afk_threshold = float(c.get("afk_threshold", 60.0))
        self.bridge_port = int(c.get("bridge_port", 8129))
        self.spool_path = os.path.expanduser(c.get("spool_path") or default_spool_path())
        self.spool_max_days = float(c.get("spool_max_days", 30))
        self.spool_max_rows = int(c.get("spool_max_rows", 200000))
        self.bridge_origins = [str(o) for o in c.get("bridge_origins", [])]
        self.bridge_secret = reveal(str(c.get("bridge_secret", "")), "bridge_secret")
        self.keep_url_query = bool(c.get("keep_url_query", False))


class Spool:
    """The outbox: a SQLite file holding every event the server hasn't taken yet.

    Events go in the moment they're made and come out only after the server answered
    2xx for them, so a crash, a reboot or a week without the server loses nothing.
    The cap (age and row count) drops the oldest first, so a server that is gone for
    good can't fill the disk."""

    def __init__(self, path, max_rows=200000, max_days=30):
        self.path = path
        self.max_rows = max_rows
        self.max_age = max_days * 86400
        self._lock = threading.Lock()
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        try:
            self._open()
        except sqlite3.OperationalError:
            raise                        # in use, no room, no rights: not the file's fault
        except sqlite3.DatabaseError as e:
            self._put_aside(e)
            self._open()

    def _put_aside(self, why):
        """A damaged file (a power cut) must not end every start from here on: it is kept beside a
        new one as .damaged, in place of an earlier one."""
        self._db.close()
        for end in ("-wal", "-shm"):
            if os.path.exists(self.path + end):
                os.remove(self.path + end)
        os.replace(self.path, self.path + ".damaged")
        log(f"[spool] {self.path} is damaged ({why}): kept as {self.path}.damaged, a new one started")

    def _open(self):
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        found = self._db.execute("PRAGMA quick_check(1)").fetchone()[0]
        if found != "ok":
            raise sqlite3.DatabaseError(found)
        self._db.execute("PRAGMA journal_mode=WAL")
        # WAL with NORMAL: a crash of the agent loses nothing committed; only a power cut can
        # lose the last commits. FULL synced every tick's state to disk, ~43,000 times a day.
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS outbox ("
            " seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, event TEXT NOT NULL)")
        # what the agent was doing at its last tick, and whether it stopped cleanly
        self._db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")

    def add(self, events, now=None):
        # the age cap counts from here: how long an event has waited, not how old it is
        now = time.time() if now is None else now
        self._at_once("INSERT INTO outbox (ts, event) VALUES (?, ?)", [(now, json.dumps(e)) for e in events])

    def _at_once(self, sql, rows):
        """[sql] for each of [rows] as one commit: each on its own writes its pages again."""
        with self._lock, self._db:   # commits, or takes all of it back
            self._db.execute("BEGIN")
            self._db.executemany(sql, rows)

    def peek(self, n):
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, event FROM outbox ORDER BY seq LIMIT ?", (n,)).fetchall()
        return [(seq, json.loads(event)) for seq, event in rows]

    def remove(self, seqs):
        self._at_once("DELETE FROM outbox WHERE seq = ?", [(s,) for s in seqs])

    def trim(self, now=None):
        """Apply the cap (spool_max_days unsent, spool_max_rows); returns how many events
        were dropped."""
        now = time.time() if now is None else now
        with self._lock:
            dropped = self._db.execute(
                "DELETE FROM outbox WHERE ts < ?", (now - self.max_age,)).rowcount
            over = self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] - self.max_rows
            if over > 0:
                dropped += self._db.execute(
                    "DELETE FROM outbox WHERE seq IN"
                    " (SELECT seq FROM outbox ORDER BY seq LIMIT ?)", (over,)).rowcount
        return dropped

    def __len__(self):
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    def get_state(self, key):
        with self._lock:
            row = self._db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def set_state(self, key, value):
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
                             (key, json.dumps(value)))

    def close(self):
        with self._lock:
            self._db.close()


HUB_STATE_FILE = "hub-state.json"   # how the hub last answered, for windows\status.ps1
HUB_STATE_EVERY_S = 300.0


def use_system_trust():
    """Check the hub's certificate against the system's own trust store, as Windows and its
    PowerShell (the installers' token check) do, not certifi's list: an antivirus or a school
    proxy that scans HTTPS puts its own root there, and the agent then failed every post with
    SSLError while install.bat said "token accepted". True when it is in use."""
    try:
        import truststore
    except ImportError:
        return False
    try:
        truststore.inject_into_ssl()
        return True
    except Exception as e:
        log(f"[sender] the system trust store can't be used ({e!r}); using certifi's")
        return False


# Answers that say the request, not the events, is wrong (token, address, rate limit):
# keep everything and try again later instead of dropping good data.
KEEP_STATUSES = {401, 403, 404, 405, 407, 408, 409, 425, 429}


class Sender(threading.Thread):
    """Sends the spool to the server in batches, oldest first.

    2xx: the batch is deleted (events the server lists as rejected are logged).
    Other 4xx: each event is retried alone once; the ones still refused are dropped and
    logged, so one bad event can't hold up everything after it. 5xx, network errors and
    the statuses in KEEP_STATUSES keep the events and back off exponentially."""

    BATCH = 250
    MAX_DELAY = 300.0

    def __init__(self, cfg, spool):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.spool = spool
        self.url = f"{cfg.server_url.rstrip('/')}/api/events"
        self.headers = {"Authorization": f"Bearer {cfg.token}"}
        self.session = requests.Session()
        self.timeout = 30   # the hub may be an old phone; it takes the batch however late it answers
        self.wake = threading.Event()
        self.stopping = False
        self._send_lock = threading.Lock()   # one batch in flight: the thread's, or flush()'s
        # How the hub last answered: "ok", "refused" (the token: 401, 403, 429),
        # "unreachable" (no answer, a 5xx, or an answer that isn't the hub's), or None before
        # the first post. The bridge passes it to the extension's options page, and it is kept
        # in hub-state.json beside the spool for windows\status.ps1.
        self.hub = None
        self.state_path = (None if spool.path == ":memory:" else
                           os.path.join(os.path.dirname(os.path.abspath(spool.path)), HUB_STATE_FILE))
        self._state_written = None

    def _set_hub(self, state, code=None):
        """Note how the hub answered; write it out when it changes, and every few minutes so
        its time says the agent is still trying."""
        now = time.time()
        changed = state != self.hub
        self.hub = state
        if not self.state_path or not (changed or self._state_written is None
                                       or now - self._state_written >= HUB_STATE_EVERY_S):
            return
        self._state_written = now
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"hub": state, "code": code, "at": now}, f)
            os.replace(tmp, self.state_path)
        except OSError as e:
            self._state_written = None   # Windows: somebody is reading it. Again at the next answer.
            log(f"[sender] could not write {self.state_path}: {e}")

    def put(self, event):
        self.put_many([event])

    def put_many(self, events):
        for e in events:
            if not valid_id(e.get("id")):
                e["id"] = new_id()
        if events:
            self.spool.add(events)

    def next_delay(self, failures):
        return min(self.cfg.flush_interval * 2 ** (failures - 1), self.MAX_DELAY)

    def _post(self, events, timeout=None):
        """POST events; returns "ok", "keep" or "refused"."""
        events = [{key: whole(value) for key, value in e.items()} for e in events]
        body = {"device": self.cfg.device, "os": OS_NAME, "version": VERSION, "events": events}
        try:
            r = self.session.post(self.url, json=body, headers=self.headers,
                                  timeout=timeout or self.timeout)
        except requests.RequestException as e:
            self._set_hub("unreachable")
            log(f"[sender] server unreachable, {len(self.spool)} events kept ({e})")
            return "keep"
        if 200 <= r.status_code < 300:
            try:
                reply = r.json()
            except ValueError:
                reply = None
            if not isinstance(reply, dict) or reply.get("ok") is not True:
                # a proxy or captive portal answered, not the xrnmoni server
                self._set_hub("unreachable", r.status_code)
                log(f"[sender] unexpected answer from {self.url}: {r.text[:120]!r}; events kept")
                return "keep"
            self._set_hub("ok", r.status_code)
            for rej in reply.get("rejected") or []:
                log(f"[sender] server rejected an event, dropped: {rej}")
            return "ok"
        if r.status_code in (401, 403, 429):
            self._set_hub("refused", r.status_code)
        elif r.status_code >= 500 or r.status_code in KEEP_STATUSES:
            self._set_hub("unreachable", r.status_code)
        if r.status_code >= 500 or r.status_code in KEEP_STATUSES:
            log(f"[sender] server said {r.status_code}: {r.text[:120]}; events kept")
            return "keep"
        return "refused"

    def send_once(self):
        """Send one batch. Returns "empty", "sent" or "retry" (back off)."""
        with self._send_lock:
            return self._send_once()

    def flush(self, timeout):
        """Post what waits now, from the calling thread, within about `timeout` seconds:
        the agent's last word before the machine suspends (Windows gives about 2 s after
        its notice). True if the hub took it; False if a post was already in flight, the
        hub didn't answer in time, or nothing waited. What isn't sent stays in the spool."""
        deadline = time.monotonic() + timeout
        if not self._send_lock.acquire(timeout=timeout / 2):
            return False
        try:
            left = deadline - time.monotonic()
            return left > 0.1 and self._send_once(timeout=left) == "sent"
        finally:
            self._send_lock.release()

    def _send_once(self, timeout=None):
        batch = self.spool.peek(self.BATCH)
        if not batch:
            return "empty"
        result = self._post([e for _, e in batch], timeout)
        if result == "ok":
            self.spool.remove([seq for seq, _ in batch])
            return "sent"
        if result == "keep":
            return "retry"
        for seq, event in batch:
            result = self._post([event]) if len(batch) > 1 else "refused"
            if result == "keep":
                return "retry"
            if result == "refused":
                log(f"[sender] server refused an event, dropped: {json.dumps(event)[:200]}")
            self.spool.remove([seq])
        return "sent"

    def run(self):
        failures = 0
        while not self.stopping:
            try:
                dropped = self.spool.trim()
                if dropped:
                    log(f"[sender] spool over its cap, dropped the {dropped} oldest events")
                result = self.send_once()
            except Exception as e:  # never let the sender thread die quietly
                log(f"[sender] error: {e!r}")
                result = "retry"
            if result == "retry":
                failures += 1
                delay = self.next_delay(failures)
            else:
                failures = 0
                delay = 0 if result == "sent" else self.cfg.flush_interval
            if delay:
                self.wake.wait(delay)
                self.wake.clear()

    def stop(self, timeout=5.0):
        """Try once more to deliver what's left (it stays in the spool if that fails)."""
        self.stopping = True
        self.wake.set()
        if self.is_alive():
            self.join(timeout)
        if self.is_alive():  # still waiting on the server; it'll get the rest next start
            return
        self.timeout = 3
        deadline = time.time() + timeout
        while time.time() < deadline and self.send_once() == "sent":
            pass


def status_event(part, state, at):
    """A `status` point: one part of the recording (`app`) and how it is (`title`)."""
    return {"id": new_id(), "type": "status", "app": part, "title": state,
            "ts_start": at, "ts_end": at, "duration": 0.0}


class Status:
    """How each part of the recording is ("ok" or a short problem), sent to the hub as
    `status` points when one changes, and all of them again every RESEND seconds, so the
    hub always has a recent picture."""

    RESEND = 6 * 3600.0

    def __init__(self, put_many, now=time.time):
        self.put_many = put_many
        self.now = now
        self.states = {}
        self.sent_at = None
        self._lock = threading.Lock()

    def set(self, part, state):
        with self._lock:
            if self.states.get(part) == state:
                return
            self.states[part] = state
            at = self.now()
            if self.sent_at is None:
                self.sent_at = at
        self.put_many([status_event(part, state, at)])

    def tick(self):
        with self._lock:
            at = self.now()
            if self.sent_at is None or at - self.sent_at < self.RESEND or not self.states:
                return
            self.sent_at = at
            events = [status_event(p, st, at) for p, st in sorted(self.states.items())]
        self.put_many(events)


def is_browser(app):
    """Whether the extension runs in this app."""
    name = browser_name(app)
    return name in FIREFOX or name in EDGE or bool(CHROMIUM.fullmatch(name))


class ExtensionWatch:
    """Notices the extension gone quiet: a browser in front (and in use) for LIMIT seconds
    with no accepted post from the extension sets the "extension" status to "no posts"
    (disabled, removed, or its secret changed); its next accepted post sets "ok". A private
    window doesn't count: the extension may not be allowed there."""

    LIMIT = 300.0
    MAX_STEP = 10.0   # one tick never counts for more (a gap was no browser time)
    # Only time with real input counts: the extension stops posting when the browser says
    # the machine is idle, while the agent may still count a silent fullscreen video or a
    # game played with a controller as somebody there.
    INPUT_S = 60.0

    def __init__(self, status):
        self.status = status
        self.front = 0.0
        self.last = None
        self._lock = threading.Lock()

    def tick(self, now, part, idle=None):
        browsing = bool(part and part.get("type") == "app" and is_browser(part.get("app"))
                        and part.get("title") != PRIVATE and (idle is None or idle < self.INPUT_S))
        with self._lock:
            if browsing and self.last is not None and now > self.last:
                self.front += min(now - self.last, self.MAX_STEP)
            self.last = now
            silent = self.front >= self.LIMIT
        if silent:
            self.status.set("extension", "no posts")

    def posted(self):
        with self._lock:
            self.front = 0.0
        self.status.set("extension", "ok")


class BrowserBridge(ThreadingHTTPServer):
    """Tiny localhost HTTP server the browser extension posts page intervals to.

    The extension never sees the server URL or token — it only talks to
    127.0.0.1, and we tag + forward. Bound to loopback only.

    A post is taken only from an origin listed in bridge_origins that sends
    bridge_secret in X-Xrnmoni-Secret. Page time that falls in an idle, locked or
    sleep interval of the agent is cut out (the tracker passed in knows them).
    """

    # Elsewhere it lets a restarted agent have its port back at once; on Windows, which does that
    # anyway, it would let another account's agent have the port at the same time.
    allow_reuse_address = not sys.platform.startswith("win")

    def __init__(self, cfg, sender, tracker=None, watch=None, extension=None):
        self.cfg = cfg
        self.extension = extension   # the version on disk: an older one in the browser reloads
        self.sender = sender
        self.tracker = tracker
        self.watch = watch   # an ExtensionWatch, told of each accepted post
        self.origins = set(getattr(cfg, "bridge_origins", None) or [])
        self.secret = getattr(cfg, "bridge_secret", "") or ""
        self.keep_query = bool(getattr(cfg, "keep_url_query", False))
        self.logged = set()
        super().__init__(("127.0.0.1", cfg.bridge_port), _BridgeHandler)

    def log_once(self, key, msg):
        if key not in self.logged and len(self.logged) < 50:
            self.logged.add(key)
            log(msg)


# Only our own browser extension may post. Browsers always send the real Origin, and a web
# page can't claim an extension's, so without this any website you open could feed the
# agent made-up activity (and, before the dashboard escaped it, script for the dashboard).
# The origin must also be one listed in bridge_origins, so another extension can't post,
# and the shared secret keeps out local programs, which can send any Origin they like.
EXTENSION_ORIGIN = re.compile(r"^(chrome-extension|moz-extension)://[A-Za-z0-9._-]+$")
SECRET_HEADER = "X-Xrnmoni-Secret"
MAX_BODY = 256 * 1024
# A refused post's body is read and dropped up to this much before answering: a socket closed
# with unread data is reset on Windows, and the sender may lose the answer.
DRAIN_LIMIT = 4 * 1024 * 1024
MAX_ITEMS = 100
MAX_URL = 8192   # an address longer than this loses its query first, then its end
MAX_SPAN = 86400.0
EARLIEST = 946684800.0  # 2000-01-01


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clean_url(url, keep_query=False):
    """Drop user:password@ always, and the ?query and #fragment unless keep_query: they
    carry search terms, session tokens and message ids, not which site it was."""
    parts = urlsplit(url)
    netloc = parts.netloc.rpartition("@")[2]
    if keep_query:
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def browser_item(it, now, keep_query=False):
    """Check one posted interval; returns the event, or raises ValueError."""
    if not isinstance(it, dict):
        raise ValueError("an interval must be an object")
    start, end = it.get("ts_start"), it.get("ts_end")
    if not (_number(start) and _number(end)):
        raise ValueError("ts_start and ts_end must be numbers")
    if not EARLIEST <= start <= end <= now + 300 or end - start > MAX_SPAN:
        raise ValueError("ts_start/ts_end out of range")
    url, title = it.get("url"), it.get("title")
    if url is not None and not isinstance(url, str):
        raise ValueError("url must be a string")
    if title is not None and not isinstance(title, str):
        raise ValueError("title must be a string")
    if "audible" in it and not isinstance(it["audible"], bool):
        raise ValueError("audible must be true or false")
    if it.get("private") is True:
        # A private window's tab: its time, never its address or title.
        url, title = None, PRIVATE
    domain = None
    if url:
        url = clean_url(url, keep_query and len(url) <= MAX_URL)[:MAX_URL]
        domain = (urlsplit(url).hostname or "").lower() or None
    return {"id": it.get("id") if valid_id(it.get("id")) else new_id(), "type": "browser",
            "url": url, "title": (title or "")[:1000], "domain": domain,
            "ts_start": float(start), "ts_end": float(end)}


def subtract(start, end, periods):
    """[start, end] minus the (from, to) periods, as a list of (a, b)."""
    out = [(start, end)]
    for p0, p1 in periods:
        out = [piece for a, b in out
               for piece in ((a, min(b, p0)), (max(a, p1), b)) if piece[1] > piece[0]]
    return out


class _BridgeHandler(BaseHTTPRequestHandler):
    def _origin(self):
        return self.headers.get("Origin", "")

    def _origin_ok(self):
        origin = self._origin()
        if not EXTENSION_ORIGIN.match(origin):
            return False
        if origin not in self.server.origins:
            self.server.log_once(origin, f"[bridge] refused {origin}: if that is the xrnmoni "
                                         "extension, add it to bridge_origins in the config")
            return False
        return True

    def _secret_ok(self):
        secret = self.server.secret
        given = self.headers.get(SECRET_HEADER, "")
        if secret and hmac.compare_digest(given.encode(), secret.encode()):
            return True
        self.server.log_once(("secret", self._origin()),
                             f"[bridge] {self._origin()} sent no or the wrong {SECRET_HEADER};"
                             " set the extension's Secret to " +
                             ("the one install.bat prints (run it again)" if sys.platform.startswith("win")
                              else "bridge_secret in the config"))   # sealed there on Windows
        return False

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", self._origin())
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, " + SECRET_HEADER)
        self.send_header("Vary", "Origin")

    def _drain(self, length):
        if not 0 < length <= DRAIN_LIMIT:
            return
        try:
            self.connection.settimeout(2)
            while length > 0:
                chunk = self.rfile.read(min(length, 65536))
                if not chunk:
                    break
                length -= len(chunk)
        except OSError:
            pass

    def _refuse(self, code, cors=False, msg=None):
        self.send_response(code)
        if cors:
            self._cors()
        body = json.dumps({"ok": False, "error": msg}).encode() if msg else b""
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if self.path != "/browser":
            return self._refuse(404)
        if not self._origin_ok():
            return self._refuse(403)
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        if self.path != "/browser":
            return self._refuse(404)
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            return self._refuse(400)
        if length > MAX_BODY:
            self._drain(length)
            return self._refuse(413)
        if not self._origin_ok() or not self._secret_ok():
            self._drain(length)
            return self._refuse(403)
        try:
            data = json.loads(self.rfile.read(length) or b"null",
                              parse_constant=lambda c: float("nan"))
            # one interval, or a list of them
            items = data if isinstance(data, list) else [data]
            if not items or len(items) > MAX_ITEMS:
                raise ValueError(f"send 1 to {MAX_ITEMS} intervals")
            now = time.time()
            events = [browser_item(it, now, self.server.keep_query) for it in items]
        except (ValueError, TypeError, RecursionError) as e:
            return self._refuse(400, cors=True, msg=str(e)[:200])
        if self.server.watch:
            self.server.watch.posted()
        n = 0
        tracker = self.server.tracker
        # A tab playing sound in the browser in front: someone is watching or listening, so
        # the agent doesn't call the machine idle (and doesn't cut this page time) for it. The
        # newest stretch that says decides: a tab gone quiet ends the hold at once.
        said = [it for it in items if "audible" in it]
        if tracker and hasattr(tracker, "note_audible") and said:
            newest = max(said, key=lambda it: it["ts_end"])
            if newest["audible"] is False:
                tracker.note_audible(now, False)
            elif now - newest["ts_end"] <= AUDIBLE_FRESH:
                tracker.note_audible(now)
        for e in events:
            away = tracker.away_periods(e["ts_start"]) if tracker else []
            kept = subtract(e["ts_start"], e["ts_end"], away)
            parts = [p for a, b in kept for p in pieces(a, b)]
            for i, (a, b) in enumerate(parts):
                piece = dict(e, ts_start=a, ts_end=b, duration=b - a)
                if parts != [(e["ts_start"], e["ts_end"])]:
                    piece["id"] = derived_id(e["id"], i)
                self.server.sender.put(piece)
                n += 1
        body = json.dumps({"ok": True, "accepted": n,
                           "hub": getattr(self.server.sender, "hub", None),
                           "extension": self.server.extension}).encode()
        self.send_response(200)
        self._cors()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # silence per-request logging
        pass


CHUNK = 60.0  # the longest interval the agent sends
AWAY = ("idle", "locked", "sleep")  # no app or page time is counted in these
# An audible-tab report from the extension holds idle off for this long. The extension
# reports every 30 s while a tab plays, so this allows two missed reports.
AUDIBLE_FRESH = 90.0
# Watching stands in for input only this long after the last real input: a child asleep with
# autoplay running, or a game left at its pause menu, isn't hours of use. After that it is
# idle, dated from when the cap ran out.
AUDIBLE_CAP = 2 * 3600.0
FULLSCREEN_CAP = 3600.0


def next_midnight(ts):
    """The first local midnight after ts (mktime settles DST)."""
    d = datetime.date.fromtimestamp(ts) + datetime.timedelta(days=1)
    return time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))


def pieces(start, end):
    """[start, end] cut into consecutive pieces of at most CHUNK seconds, and at every
    local midnight, so each piece belongs to one day and day totals add up."""
    out = []
    while start < end:
        stop = min(end, start + CHUNK, next_midnight(start))
        out.append((start, stop))
        start = stop
    return out


def elapsed_clock(platform=backend):
    """Seconds that keep counting while the machine is suspended and stay put when the
    clock is set. Windows: GetTickCount64 (the backend's elapsed_seconds). Linux:
    CLOCK_BOOTTIME (its monotonic clock stops during suspend). Elsewhere wall time, where
    setting the clock forward looks like a sleep."""
    ticks = getattr(platform, "elapsed_seconds", None)
    if ticks:
        return ticks()
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.time()


def awake_clock(platform=backend):
    """Seconds that stop while the machine is suspended (and stay put when the clock is
    set), or None where that can't be trusted. With elapsed_clock it tells a suspend (only
    the elapsed clock moved) from the agent being paused or starved while the machine was
    awake (both moved). Windows: QueryUnbiasedInterruptTime, but not on Modern Standby
    machines, where Windows pauses desktop programs while the clock runs on (the backend's
    awake_seconds says None there). Linux: CLOCK_MONOTONIC."""
    ticks = getattr(platform, "awake_seconds", None)
    if ticks:
        return ticks()
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.monotonic()
    return None


def same_boot(saved, boot_id, boot_at):
    """Whether a saved tick is from the boot running now: the kernel's boot id where there
    is one, else the boot time (the clock minus the elapsed clock) to within a minute."""
    if saved.get("boot_id") and boot_id:
        return saved["boot_id"] == boot_id
    at = saved.get("boot_at")
    return _number(at) and abs(at - boot_at) < 60


def stopped_events(start, end, why):
    """`stopped` intervals (the device on, the agent not recording) in CHUNK pieces."""
    return [{"id": new_id(), "type": "stopped", "app": "agent", "title": why,
             "ts_start": a, "ts_end": b, "duration": b - a} for a, b in pieces(start, end)]


def sleep_events(start, end):
    return [{"id": new_id(), "type": "sleep", "ts_start": a, "ts_end": b, "duration": b - a}
            for a, b in pieces(start, end)]


# With no way to tell how much of a gap the machine was awake, at most this much of it is
# sent as not recording: a killed agent is restarted within 5 minutes while the machine is on.
ENDED_UNKNOWN_S = 600.0


def _gap(start, end, why, limit, awake_for=None, slept=None):
    """The events for [start, end], a gap in the same boot that the agent wasn't running:

    - `awake_for` (the awake clock's move, which stops in suspend): that much of it is
      `stopped`, from its start (the 5-minute restart comes soon after a wake), and the rest
      `sleep`;
    - else `slept` (Windows' own log of its sleeps, where the awake clock can't be trusted):
      the time between those sleeps is `stopped`, the sleeps `sleep`;
    - else at most ENDED_UNKNOWN_S of it, from its start, and nothing about the rest: a lid
      closed overnight just after the agent was ended isn't a night "not recording"."""
    if awake_for is not None:
        up = min(max(awake_for, 0.0), end - start)
        out = stopped_events(start, start + up, why) if up > limit else []
        return out + sleep_events(start + up, end)
    if slept is not None:
        slept = sorted((max(a, start), min(b, end)) for a, b in slept if b > start and a < end)
        out = []
        for a, b in subtract(start, end, slept):
            if b - a > limit:
                out += stopped_events(a, b, why)
        for a, b in slept:
            if b > a:
                out += sleep_events(a, b)
        return sorted(out, key=lambda e: e["ts_start"])
    return stopped_events(start, min(end, start + ENDED_UNKNOWN_S), why)


def recover(saved, now, boot_id, boot_at, limit, awake=None, sleeps=None, shutdowns=None):
    """What to send at start for the time since the last run, from its saved last tick:

    - the open interval's unsent part, up to that tick, when it didn't stop cleanly (a crash
      or End task lost it; it was what the machine was doing);
    - in the same boot, the time since that tick (_gap): `stopped` for the part the machine
      was awake, "ended" when it didn't stop cleanly, "stopped" when it was stopped by hand,
      "signed out" after a logoff (the machine stayed on, maybe in another account, and the
      agent ran again only at this sign-in), and `sleep` for the part it wasn't. A shutdown
      or restart ("system") is no gap: the machine was off. The awake clock now (`awake`)
      against the saved one says how much was awake;
      `sleeps(start, end)` (Windows' log of its sleeps) says when it slept, where that clock
      can't be trusted (Modern Standby). Windows' Fast Startup keeps the boot across a
      "shutdown", so this is how a night after an End task isn't all "ended";
    - in another boot, the time from that tick to the shutdown that ended its boot, where
      `shutdowns(start, end)` (Windows' System log) says when that was: `stopped` for the part
      it was awake (`sleeps` says when it slept; the awake clock is the old boot's), titled as
      above. The hub takes a boot inside a gap as the device off up to it, so after End task,
      hours of use and a shutdown, those hours showed nothing. With no shutdown in the log (the
      power was lost) or no log, nothing: its boot says when it came back.
    """
    if not isinstance(saved, dict) or not _number(saved.get("wall")) or saved["wall"] > now:
        return []
    out = []
    wall, clean = saved["wall"], saved.get("clean")
    part = saved.get("open")
    if clean is None and isinstance(part, dict) and _number(part.get("start")) \
            and part.get("type") in ("app", "idle", "locked") and part["start"] < wall:
        for a, b in pieces(part["start"], wall):
            e = {"id": new_id(), "type": part["type"], "ts_start": a, "ts_end": b, "duration": b - a}
            if part["type"] == "app":
                e["app"], e["title"] = part.get("app"), part.get("title")
            out.append(e)
    if same_boot(saved, boot_id, boot_at) and now - wall > limit and clean != "system":
        was = saved.get("awake")
        awake_for = awake - was if _number(was) and _number(awake) and awake >= was else None
        slept = None
        if awake_for is None and sleeps:
            try:
                slept = sleeps(wall, now)
            except Exception as e:
                log(f"[agent] the system's sleep log is unreadable: {e!r}")
        out += _gap(wall, now, _gap_title(clean), limit, awake_for, slept)
    elif shutdowns and clean != "system" and not same_boot(saved, boot_id, boot_at) \
            and min(boot_at, now) - wall > limit:
        try:
            ended = shutdowns(wall, min(boot_at, now))
        except Exception as e:
            ended = None
            log(f"[agent] the system's shutdown log is unreadable: {e!r}")
        if _number(ended) and ended - wall > limit:
            slept = None
            if sleeps:
                try:
                    slept = sleeps(wall, ended)
                except Exception as e:
                    log(f"[agent] the system's sleep log is unreadable: {e!r}")
            out += _gap(wall, ended, _gap_title(clean), limit, None, slept)
    return out


def _gap_title(clean):
    """A gap's `stopped` title from how the run before it stopped."""
    return {None: "ended", "logoff": "signed out"}.get(clean, "stopped")


class Tracker:
    """Samples the foreground window, idle time, lock and sleep and turns them into
    intervals: app, idle, locked, sleep.

    The open interval is sent in closed chunks of CHUNK seconds as it goes, so an
    hour in one window shows up minute by minute, and a crash loses at most the
    current minute. close() ends it at "now" (on shutdown).

    If the loop wakes to find more wall time gone than it slept (poll_interval + 10 s),
    the machine was suspended or the agent stopped: the open interval ends where it was
    last seen and the gap is recorded as "sleep", instead of counting it as app time, or as
    "stopped" ("paused") when the awake clock ran through it too (the machine was on, the
    agent wasn't running). A jump of the wall clock alone (the time was set) ends the
    interval the same way without inventing either.

    Watching counts as input: while the browser in front plays sound (the extension's
    `audible` reports, note_audible) or the window in front covers its whole monitor (a
    video or game in fullscreen; the backend's optional is_fullscreen), no input for
    afk_threshold seconds is not idle. Idle then starts afk_threshold after the watching
    ended, as if that had been the last input. Watching holds for at most AUDIBLE_CAP
    (sound) or FULLSCREEN_CAP (fullscreen) after the last real input, and not at all while
    the display is off (display_off): then it is idle, or locked."""

    def __init__(self, cfg, put_many, backend, now=time.time, clock=None, awake=None,
                 on_tick=None):
        self.cfg = cfg
        self.put_many = put_many
        self.backend = backend
        self.now = now
        self.clock = clock or (lambda: elapsed_clock(backend))
        self.awake = awake or (lambda: awake_clock(backend))
        self.on_tick = on_tick   # (now, elapsed, open part or None, awake) after every tick
        # the open interval; "start" is where its unsent part begins
        self.cur = None  # {"type", "app", "title", "start"}
        self.last = None  # (wall, elapsed, awake) at the previous tick
        self.wake = threading.Event()
        self._away = []   # closed (start, end) idle/locked/sleep periods, last day
        self._lock = threading.Lock()
        self._audible_at = None   # when the extension last said its tab in front plays sound
        self._watched_at = None   # the last tick at which watching stood in for input
        self._display_off_at = None   # when the display went off (Windows' notice), until on
        self.input_idle = None   # seconds since real input at the last tick

    def _emit(self, cur, end):
        events = []
        for a, b in pieces(cur["start"], end):
            e = {"id": new_id(), "type": cur["type"], "ts_start": a, "ts_end": b,
                 "duration": b - a}
            if cur["type"] == "app":
                e["app"], e["title"] = cur["app"], cur["title"]
            events.append(e)
        if events:
            self.put_many(events)

    def _close(self, end):
        with self._lock:
            cur, self.cur = self.cur, None
            if cur and cur["type"] in AWAY and end > cur["since"]:
                self._away = [p for p in self._away if p[1] > end - 86400]
                self._away.append((cur["since"], end))
        if cur and end > cur["start"]:
            self._emit(cur, end)

    def _open(self, kind, start, app=None, title=None):
        with self._lock:
            self.cur = {"type": kind, "app": app, "title": title, "start": start,
                        "since": start}

    def note_audible(self, at, audible=True):
        """The extension reported the tab in front audible, or gone quiet (bridge thread)."""
        self._audible_at = at if audible else None
        self.wake.set()

    def display_off(self, at):
        """The display went off (window thread): nobody is watching it, whatever plays."""
        self._display_off_at = at
        self.wake.set()

    def display_on(self):
        self._display_off_at = None
        self.wake.set()

    def _watching(self, now, idle):
        """Whether watching stands in for input, `idle` seconds after the last real input."""
        audible = self._audible_at
        if audible is not None and 0 <= now - audible <= AUDIBLE_FRESH and idle < AUDIBLE_CAP:
            return True
        return idle < FULLSCREEN_CAP and bool(self._probe("is_fullscreen"))

    def away_periods(self, after):
        """Idle, locked and sleep periods ending after `after`, the open one included
        (to infinity): the bridge cuts browser time that falls in them."""
        with self._lock:
            periods = [p for p in self._away if p[1] > after]
            if self.cur and self.cur["type"] in AWAY:
                periods.append((self.cur["since"], math.inf))
        return periods

    def _check_gap(self, now, elapsed, awake):
        if self.last is None:
            return
        last_wall, last_elapsed, last_awake = self.last
        limit = self.cfg.poll_interval + 10
        if self.cur and self.cur["type"] == "sleep":
            return  # logind said we were going to sleep; that interval covers the gap
        if now - last_wall > limit and elapsed - last_elapsed > limit:
            self._close(last_wall)
            if awake is not None and last_awake is not None and awake - last_awake > limit:
                self.put_many(stopped_events(last_wall, now, "paused"))
            else:
                self._open("sleep", last_wall)
                self._close(now)
        elif now - last_wall > limit or now < last_wall:
            self._close(last_wall)

    def _probe(self, name):
        """An optional backend call (is_locked, sleep_started); None if absent or failing."""
        fn = getattr(self.backend, name, None)
        try:
            return fn() if fn else None
        except Exception:
            return None

    def _want(self, now):
        """What the machine is doing now: (type, since, app, title), or None for no
        window. Sleep beats locked beats idle beats the foreground window."""
        sleeping = self._probe("sleep_started")
        if sleeping:
            return "sleep", min(sleeping, now), None, None
        if self._probe("is_locked"):
            return "locked", now, None, None
        try:
            idle = self.backend.get_idle_seconds()
        except Exception:
            idle = 0.0
        self.input_idle = idle   # before watching stands in: for ExtensionWatch
        if self._watched_at is not None and now < self._watched_at:
            self._watched_at = None          # the clock was set back
        off = self._display_off_at
        if off is not None and (now < off or now - idle > off + 1):
            off = self._display_off_at = None   # input since: the display is on (notice missed)
        if off is None and idle >= self.cfg.afk_threshold and self._watching(now, idle):
            self._watched_at = now
        if self._watched_at is not None:
            idle = min(idle, now - self._watched_at)
        if off is not None:
            return "idle", min(off, now - idle), None, None   # the display is off: nobody there
        if idle >= self.cfg.afk_threshold:
            return "idle", now - idle, None, None  # since input (or watching) stopped
        try:
            app, title = self.backend.get_active_window()
        except Exception as e:
            app, title = None, None
            log(f"[tracker] active-window error: {e}")
        return ("app", now, app, kept_title(app, title)) if app is not None else None

    def tick(self):
        now = self.now()
        elapsed = self.clock()
        try:
            awake = self.awake()
        except Exception:
            awake = None
        self._check_gap(now, elapsed, awake)
        self.last = (now, elapsed, awake)
        cur, want = self.cur, self._want(now)
        if want is None:
            self._close(now)
        elif not cur or (cur["type"], cur["app"], cur["title"]) != (want[0], want[2], want[3]):
            # idle and sleep start in the past (when input stopped / sleep was announced):
            # what was open ends there, or where its unsent part begins if that is later
            self._close(max(want[1], cur["start"]) if cur else want[1])
            self._open(*want)

        cur = self.cur
        if cur and now - cur["start"] >= CHUNK:
            end = cur["start"] + (now - cur["start"]) // CHUNK * CHUNK
            self._emit(cur, end)
            cur["start"] = end
        if self.on_tick:
            part = {k: cur[k] for k in ("type", "app", "title", "start")} if cur else None
            self.on_tick(now, elapsed, part, awake)

    def close(self):
        self._close(self.now())

    def run(self, stop):
        while not stop.is_set():
            self.wake.clear()
            try:
                self.tick()
            except Exception as e:
                log(f"[tracker] error: {e!r}")
            self.wake.wait(self.cfg.poll_interval)


BRIDGE_RETRY_S = 60.0


def start_bridge(cfg, sender, tracker, watch, status, stop):
    """Start the browser bridge. A port already taken (another program, or a copy of the
    agent from another user) no longer ends the agent: app time goes on, the "bridge" status
    says "port busy", and it tries again every BRIDGE_RETRY_S. Returns a list holding the
    bridge once it is up (empty until then)."""
    holder = []

    def bind():
        try:
            bridge = BrowserBridge(cfg, sender, tracker, watch, extension_version())
        except OSError as e:
            return e
        holder.append(bridge)
        threading.Thread(target=bridge.serve_forever, daemon=True).start()
        status.set("bridge", "ok")
        return None

    err = bind()
    if err is not None:
        log(f"[bridge] port {cfg.bridge_port} not available ({err}); recording apps without "
            f"the browser extension, trying again every {BRIDGE_RETRY_S:.0f} s")
        status.set("bridge", "port busy")

        def retry():
            while not stop.wait(BRIDGE_RETRY_S):
                if bind() is None:
                    log(f"[bridge] listening on port {cfg.bridge_port} now")
                    return

        threading.Thread(target=retry, name="bridge-retry", daemon=True).start()
    return holder


def describe_backend(platform):
    """The backend in use, for the banner (NAME alone is set only once detected)."""
    describe = getattr(platform, "describe", None)
    return describe() if describe else platform.NAME


SUSPEND_FLUSH_S = 1.5   # Windows suspends about 2 s after its notice; logind waits for us


def on_suspend(sender, tracker, now=time.time):
    """The machine is about to suspend: say so to the hub now. A `sleep` point (no length)
    goes out at once, so the hub sees a machine asleep, not one gone silent: before, nothing
    was posted until the wake (Windows noticed the gap only then; on Linux the open sleep
    interval wasn't sent until it closed), and the dashboard said "Not heard from" all night.
    The sleep interval itself is still sent on the wake, over this point."""
    at = now()
    sender.put({"type": "sleep", "ts_start": at, "ts_end": at, "duration": 0.0})
    tracker.wake.set()
    return sender.flush(SUSPEND_FLUSH_S)


def on_resume(sender, tracker):
    """Back from a suspend: look at once (the gap becomes sleep) and post without waiting
    out a back-off left from the network being down."""
    tracker.wake.set()
    sender.wake.set()


class PowerNotices:
    """The power notices, as the agent's hidden window or logind gives them.

    One `sleep` point per suspend: Windows may say the display went off and then that it
    suspends, and each used to post a point. The display going off also ends watching (the
    tracker is idle, or locked, until it is on again), and posts its point without holding
    up the window's thread: a suspend notice that follows must answer within about 2 s.

    One `wake` point after each sleep point, the moment the machine resumes or the display
    comes on (whichever Windows says first; logind's PrepareForSleep(false) on Linux), posted
    at once: the hub excuses a desktop's quiet while its newest word is a sleep point, and
    before this that stayed the newest word until the next minute's post, so an agent ended
    just after the wake looked asleep all night."""

    def __init__(self, sender, tracker, now=time.time):
        self.sender, self.tracker, self.now = sender, tracker, now
        self._said = False
        self._lock = threading.Lock()

    def _point(self):
        """Put the sleep point unless one went since the last resume; True if it did now."""
        with self._lock:
            first, self._said = not self._said, True
        if first:
            at = self.now()
            self.sender.put({"type": "sleep", "ts_start": at, "ts_end": at, "duration": 0.0})
        self.tracker.wake.set()
        return first

    def _flush_soon(self, name):
        """Post what waits on a thread of its own: the window's thread must not wait on it."""
        threading.Thread(target=self.sender.flush, args=(SUSPEND_FLUSH_S,), daemon=True,
                         name=name).start()

    def suspend(self):
        self._point()
        return self.sender.flush(SUSPEND_FLUSH_S)

    def display_off(self):
        self.tracker.display_off(self.now())
        if self._point():
            self._flush_soon("display-off-flush")

    def resume(self):
        with self._lock:
            said, self._said = self._said, False
        if said:
            at = self.now()
            self.sender.put({"type": "wake", "ts_start": at, "ts_end": at, "duration": 0.0})
        on_resume(self.sender, self.tracker)
        if said:
            self._flush_soon("wake-flush")

    def display_on(self):
        self.tracker.display_on()
        self.resume()


def stop_reason(platform, signum):
    """Why the agent is stopping, for its shutdown event and the next start: "system" when
    the machine is shutting down or restarting, "logoff" when the user signs out (the
    machine stays on), else "stopped" (by hand: the stop script, a service stop, Ctrl-C).
    The backend may know better (Windows' session-end message, systemd's state)."""
    fn = getattr(platform, "stop_reason", None)
    try:
        why = fn(signum) if fn else None
    except Exception:
        why = None
    return why if why in ("system", "logoff", "stopped") else "stopped"


class TickState:
    """The agent's last tick in the spool, and how it stopped. The next start reads it back
    (recover). Written when what is open changes, else every SAVE_S: a kill loses at most that
    much, and nothing already sent is sent again."""

    KEY = "last_tick"
    SAVE_S = 10.0

    def __init__(self, spool, boot_id, boot_at):
        self.spool, self.boot_id, self.boot_at = spool, boot_id, boot_at
        self.last = None   # (wall, open part) as last written

    def saved(self):
        return self.spool.get_state(self.KEY)

    def tick(self, now, elapsed, part, clean=None, awake=None):
        if clean is None and self.last and part == self.last[1] and 0 <= now - self.last[0] < self.SAVE_S:
            return
        self.last = (now, part)
        self.spool.set_state(self.KEY, {"wall": now, "elapsed": elapsed, "awake": awake,
                                        "boot_id": self.boot_id, "boot_at": self.boot_at,
                                        "open": part, "clean": clean})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "config.toml"))
    args = ap.parse_args()
    cfg = Config(args.config)
    trust = "system" if use_system_trust() else "certifi"

    spool = Spool(cfg.spool_path, cfg.spool_max_rows, cfg.spool_max_days)
    sender = Sender(cfg, spool)
    sender.start()

    # report real boot time once
    boot_id = getattr(backend, "boot_id", lambda: None)()
    sender.put(boot_event(cfg.device, getattr(backend, "boot_time", psutil.boot_time)(), boot_id))

    # the time since the last run: what a crash lost, and a gap while this boot went on
    start = time.time()
    state = TickState(spool, boot_id, start - elapsed_clock(backend))

    def awake_now():
        try:
            return awake_clock(backend)
        except Exception:
            return None

    try:
        missed = recover(state.saved(), start, boot_id, state.boot_at, cfg.poll_interval + 10,
                         awake=awake_now(), sleeps=getattr(backend, "sleep_periods", None),
                         shutdowns=getattr(backend, "shutdown_time", None))
    except Exception as e:
        missed = []
        log(f"[agent] last run's state unreadable: {e!r}")
    if missed:
        sender.put_many(missed)
        gap = [e for e in missed if e["type"] == "stopped"]
        if gap:
            log(f"[agent] not running for {gap[-1]['ts_end'] - gap[0]['ts_start']:.0f} s "
                f"before this start ({gap[0]['title']})")
    state.tick(start, None, None, awake=awake_now())

    status = Status(sender.put_many)
    watch = ExtensionWatch(status)

    def on_tick(now, elapsed, part, awake=None):
        state.tick(now, elapsed, part, awake=awake)
        watch.tick(now, part, tracker.input_idle)
        status.tick()

    tracker = Tracker(cfg, sender.put_many, backend, on_tick=on_tick)
    stop = threading.Event()
    bridge = start_bridge(cfg, sender, tracker, watch, status, stop)
    if not cfg.bridge_secret:
        log("[bridge] bridge_secret is not set in the config: the browser extension's "
            "posts will be refused")
    configure = getattr(backend, "configure", None)
    if configure:  # Linux: idle threshold for the Wayland notification, wake-ups on changes
        configure(afk_threshold=cfg.afk_threshold, on_change=tracker.wake.set)
    watch_power = getattr(backend, "watch_power", None)
    if watch_power:  # the notices before a suspend and after the wake, and the display's
        power = PowerNotices(sender, tracker)
        watch_power(on_suspend=power.suspend, on_resume=power.resume,
                    on_display_off=power.display_off, on_display_on=power.display_on)

    signals = []

    def on_signal(signum, frame):
        signals.append(signum)
        stop.set()
        tracker.wake.set()

    # systemd stops with SIGTERM, a terminal with SIGINT/SIGHUP: in every case close the
    # open interval at "now" and put it in the spool before exiting
    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)

    port = bridge[0].server_address[1] if bridge else f"{cfg.bridge_port} busy, retrying"
    print(
        f"[xrnmoni] device={cfg.device} os={OS_NAME} version={VERSION} "
        f"backend={describe_backend(backend)} -> {cfg.server_url} (bridge :{port}, trust {trust})",
        flush=True,
    )
    try:
        tracker.run(stop)
    finally:
        tracker.close()   # the open interval is in the spool now, so it isn't saved again
        end = time.time()
        why = None
        if stop.is_set():   # a stop, not a crash: say why, so the next start knows
            why = stop_reason(backend, signals[0] if signals else None)
            sender.put({"type": "shutdown", "title": why, "ts_start": end})
        try:
            state.tick(end, None, None, clean=why, awake=awake_now())
        except Exception as e:
            log(f"[agent] could not save the stop: {e!r}")
        sender.stop()


if __name__ == "__main__":
    main()
