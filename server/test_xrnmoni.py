"""Tests for xrnmoni.py: ingest, dedupe, storage, retention, logins, and starting with no console.

    python3 -m unittest server/test_xrnmoni.py     (from the repo root; needs bcrypt)
"""
import base64
import gzip
import hashlib
import http.client
import importlib.util
import io
import json
import math
import os
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PROGRAM = os.path.join(HERE, "xrnmoni.py")
spec = importlib.util.spec_from_file_location("xrnmoni_server", PROGRAM)
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

RIGHT = "right-password"
GUEST = "guest-password"
T0 = 1780000000.0  # a Thursday in 2026, before the tests' "now"


def ev(kind, start, end=None, **fields):
    """An event as an agent sends it, with a fresh id unless told otherwise."""
    e = {"id": uuid.uuid4().hex, "type": kind, "ts_start": start}
    if end is not None:
        e["ts_end"] = end
        e["duration"] = end - start
    e.update(fields)
    return e


def basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class Listening(unittest.TestCase):
    def test_requests_that_come_together_all_wait_their_turn(self):
        """As many as come at once are let in, also while the server is busy with another."""
        httpd = srv.Server(("127.0.0.1", 0), srv.Handler)  # listening, and not answering yet
        callers = []
        try:
            for _ in range(60):
                callers.append(socket.create_connection(httpd.server_address, timeout=0.5))
        finally:
            for c in callers:
                c.close()
            httpd.server_close()
        self.assertEqual(60, len(callers))


class HubTest(unittest.TestCase):
    legacy = ""
    viewers = ()

    def setUp(self):
        import bcrypt

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)  # last: on Windows a folder with an open database can't go
        self.data = self.tmp.name
        self.addCleanup(self.assert_nothing_open)  # just before: so a test that leaves one fails here too
        self.users = os.path.join(self.data, "users")
        with open(self.users, "w") as f:
            for name, pw in (("alex", RIGHT), ("guest", GUEST)):
                f.write(f"{name}:" + bcrypt.hashpw(pw.encode(), bcrypt.gensalt(4)).decode() + "\n")
        for name, value in (("FAIL_DELAY_S", 0),):
            patch = unittest.mock.patch.object(srv, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.app = srv.App(self.data, self.users, viewers=self.viewers, legacy_token=self.legacy)
        self.token = self.app.tokens.add("laptop")
        self.pc_token = self.app.tokens.add("pc")
        handler = type("H", (srv.Handler,), {"app": self.app})
        self.httpd = srv.Server(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.app.close()

    def assert_nothing_open(self):
        """Every database a test opened is closed again. Windows can't delete a folder holding an
        open file, so one left to the garbage collector failed only on Windows CI; /proc shows it
        here too."""
        if not os.path.isdir("/proc/self/fd"):
            return
        held = []
        for fd in os.listdir("/proc/self/fd"):
            try:
                target = os.readlink(f"/proc/self/fd/{fd}")
            except OSError:
                continue
            if target.startswith(self.data + os.sep):
                held.append(target)
        self.assertEqual([], held, "still open at the end of the test")

    def call(self, method, path, body=None, headers=None, auth=("alex", RIGHT), raw=False):
        data = body if raw else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, method=method, data=data)
        if isinstance(auth, tuple):
            req.add_header("Authorization", basic(*auth))
        elif auth:
            req.add_header("Authorization", auth)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read(), e.headers

    def post(self, events, token=None, device="laptop", os_name="linux", headers=None, version=None):
        body = {"device": device, "os": os_name, "events": events}
        if version is not None:
            body["version"] = version
        status, raw, _ = self.call("POST", "/api/events", body, headers, auth="Bearer " + (token or self.token))
        return status, (json.loads(raw) if raw.startswith(b"{") else raw)

    def get(self, path, **kw):
        status, raw, headers = self.call("GET", path, **kw)
        self.assertEqual(200, status, raw)
        return json.loads(raw)

    def summary(self, device="laptop", since=T0 - 86400, until=T0 + 86400):
        return self.get(f"/api/summary?device={device}&since={since}&until={until}")

    def rows(self, sql="SELECT type, device, uid FROM events ORDER BY id"):
        with self.app.store.lock:
            return self.app.store.db.execute(sql).fetchall()


class IngestTest(HubTest):
    def test_a_batch_sent_twice_is_counted_once(self):
        # Nothing told one post from another, so a batch the agent sent again (its answer lost on
        # the way back) was stored twice: 120 s for 60 s of work.
        batch = [ev("app", T0, T0 + 60, app="code", title="main.py"), ev("idle", T0 + 60, T0 + 90)]
        self.assertEqual((200, {"ok": True, "inserted": 2, "duplicates": 0, "rejected": [], "device": "laptop"}), self.post(batch))
        self.assertEqual((200, {"ok": True, "inserted": 0, "duplicates": 2, "rejected": [], "device": "laptop"}), self.post(batch))
        self.assertEqual(2, len(self.rows()))
        self.assertEqual(60, self.summary()["totals"]["app_seconds"])

    def test_the_same_id_twice_in_one_batch_is_one_event(self):
        e = ev("app", T0, T0 + 60, app="code")
        self.assertEqual(1, self.post([e, dict(e)])[1]["inserted"])

    def test_an_id_with_dashes_or_capitals_is_the_same_id(self):
        u = uuid.uuid4()
        self.post([ev("app", T0, T0 + 60, app="code", id=str(u).upper())])
        self.assertEqual(1, self.post([ev("app", T0, T0 + 60, app="code", id=u.hex)])[1]["duplicates"])

    def test_events_without_an_id_are_still_taken(self):
        # An agent from before ids. Sent twice, the same interval is two rows, but its time counts once.
        old = {"type": "app", "app": "code", "ts_start": T0, "ts_end": T0 + 60, "duration": 60}
        self.assertEqual(1, self.post([old])[1]["inserted"])
        self.assertEqual(1, self.post([old])[1]["inserted"])
        self.assertEqual(2, len(self.rows()))
        self.assertEqual(60, self.summary()["totals"]["app_seconds"])

    def test_one_bad_event_is_named_and_the_rest_are_kept(self):
        # One event the server didn't like refused the whole batch, and the agent sent the same
        # batch again forever: nothing it recorded afterwards ever arrived.
        bad_id = uuid.uuid4().hex
        batch = [ev("app", T0, T0 + 10, app="a"),
                 ev("app", "abc", app="b", id=bad_id),
                 "not an event",
                 ev("Bad Type!", T0),
                 ev("app", T0 + 10, T0 + 5),
                 ev("idle", T0, T0 + 8 * 86400),
                 ev("app", T0, T0 + 10, app=7),
                 ev("app", time.time() + 3 * 86400),
                 ev("app", 100.0),
                 ev("app", T0, duration=-1),
                 ev("app", T0, id="not-hex"),
                 ev("app", T0, T0 + 10, app="c", title=True),
                 {"type": "app", "ts_end": T0},
                 ev("app", T0 + 20, T0 + 30, app="d")]
        status, answer = self.post(batch)
        self.assertEqual(200, status)
        self.assertEqual(2, answer["inserted"])
        self.assertEqual(list(range(1, 13)), [r["index"] for r in answer["rejected"]])
        self.assertEqual(bad_id, answer["rejected"][0]["id"])
        self.assertEqual("ts_start must be a number", answer["rejected"][0]["error"])
        self.assertEqual(["a", "d"], [r[0] for r in self.rows("SELECT app FROM events ORDER BY id")])

    def test_times_ahead_of_the_hub_and_stretches_over_an_hour_are_refused(self):
        # The device's token is in a file the child can read. One "sleep" from now to tomorrow hid
        # every game played after it, a shutdown dated tomorrow kept a killed agent from ever being
        # "not heard from", and a status "ok" dated tomorrow outranked the real "no posts".
        now = time.time()
        forged = [ev("sleep", now, now + 23 * 3600), ev("shutdown", now + 20 * 3600),
                  ev("status", now + 86400, app="extension", title="ok"), ev("app", T0, T0 + 7 * 86400, app="game.exe"),
                  ev("app", now + 700, now + 760, app="game.exe")]
        real = [ev("app", now - 60, now, app="game.exe"), ev("app", now, now + 300, app="game.exe"),
                ev("app", T0, T0 + 3600, app="code")]  # a clock a few minutes fast is fine
        status, answer = self.post(forged + real)
        self.assertEqual(200, status)
        self.assertEqual([0, 1, 2, 3, 4], [r["index"] for r in answer["rejected"]])
        self.assertEqual(3, answer["inserted"])
        self.assertEqual("longer than an hour", answer["rejected"][3]["error"])

    def test_a_status_is_never_dated_ahead_of_the_hub(self):
        now = time.time()
        extension = lambda store: {st["part"]: st for st in store.statuses("laptop")}["extension"]  # noqa: E731
        self.post([ev("status", now + 300, app="extension", title="ok")])  # a clock 5 minutes fast
        self.assertLessEqual(extension(self.app.store)["ts"], time.time())
        self.post([ev("status", time.time(), app="extension", title="no posts")])
        self.assertEqual("no posts", extension(self.app.store)["state"])
        # One kept from before the hub refused such times is brought back to now when it starts.
        self.app.store.db.execute("UPDATE statuses SET ts = ?", (now + 86400,))
        self.app.store.db.commit()
        again = srv.App(self.data, self.users)
        self.addCleanup(again.close)
        self.assertLessEqual(extension(again.store)["ts"], time.time())

    def test_a_malformed_batch_is_refused_whole(self):
        for body in ([1, 2], {"device": "laptop"}, {"device": "laptop", "events": {"a": 1}},
                     {"device": "laptop", "events": [ev("app", T0)] * (srv.MAX_EVENTS + 1)}):
            status, _, _ = self.call("POST", "/api/events", body, auth="Bearer " + self.token)
            self.assertEqual(400, status, str(body)[:60])
        status, _, _ = self.call("POST", "/api/events", b"{not json", auth="Bearer " + self.token, raw=True)
        self.assertEqual(400, status)
        self.assertEqual([], self.rows())

    def test_an_empty_batch_says_the_device_is_there(self):
        self.assertEqual(200, self.post([])[0])
        self.assertEqual(["laptop"], [d["device"] for d in self.get("/api/devices")["devices"]])

    def test_a_device_token_posts_as_its_own_device(self):
        # A token taken from one machine can't write another's day.
        self.post([ev("app", T0, T0 + 60, app="code")], device="pc")
        self.post([ev("app", T0, T0 + 60, app="game")], token=self.pc_token, device="laptop")
        self.assertEqual([("laptop", "code"), ("pc", "game")],
                         self.rows("SELECT device, app FROM events ORDER BY device"))

    def test_an_agent_without_a_right_token_posts_nothing(self):
        for auth in (None, "Bearer nope", "Bearer " + self.token[:-1] + "x", basic("alex", RIGHT),
                     "Bearer xrnmoni_00000000_" + "a" * 43):
            status, _, headers = self.call("POST", "/api/events", {"device": "x", "events": [ev("app", T0)]},
                                           auth=auth)
            self.assertEqual(401, status, auth)
        self.assertEqual([], self.rows())

    def test_a_revoked_token_is_refused_at_once(self):
        self.assertEqual(200, self.post([])[0])
        self.assertTrue(self.app.tokens.revoke(self.token[8:16]))
        self.assertEqual(401, self.post([])[0])
        self.assertEqual(200, self.post([], token=self.pc_token)[0])

    def test_a_device_token_reads_nothing(self):
        for path in ("/api/devices", "/api/summary?device=laptop", "/api/activity"):
            self.assertEqual(401, self.call("GET", path, auth="Bearer " + self.token)[0], path)

    def test_the_first_agents_type_names_are_stored_as_the_new_ones(self):
        self.post([ev("browser", T0, T0 + 60, url="https://Example.com/a?b=1", title="A"),
                   ev("afk", T0 + 60, T0 + 120), ev("boot", T0 - 600)])
        self.assertEqual([("web", "example.com"), ("idle", None), ("boot", None)],
                         self.rows("SELECT type, domain FROM events ORDER BY id"))

    def test_a_type_this_server_doesnt_know_is_kept_as_it_is(self):
        self.post([ev("screensaver", T0, T0 + 300)])
        self.assertEqual([("screensaver",)], self.rows("SELECT type FROM events"))

    def test_long_text_is_cut_not_refused(self):
        self.post([ev("app", T0, T0 + 1, app="a" * 500, title="t" * 5000)])
        self.assertEqual([(200, 1000)], self.rows("SELECT length(app), length(title) FROM events"))

    def test_half_a_character_is_stored_as_a_mark_and_holds_nothing_up(self):
        # A page that cut its title in the middle of an emoji: the post went unanswered, and the
        # agent sent the same batch again forever.
        half = "Holiday \ud83d"
        batch = [ev("web", T0, T0 + 5, title=half, url="https://a.example/\udc4b", domain="a.example"),
                 ev("app", T0 + 5, T0 + 10, app="code", title="whole \U0001f44b"),
                 ev("app", T0 + 10, T0 + 20, app="code", id=half)]
        status, answer = self.post(batch, os_name="linux\ud83d", version="1.2\ud83d")
        self.assertEqual((200, 2, ["Holiday \ufffd"]),
                         (status, answer["inserted"], [r["id"] for r in answer["rejected"]]))
        self.assertEqual([("Holiday \ufffd", "https://a.example/\ufffd"), ("whole \U0001f44b", None)],
                         self.rows("SELECT title, url FROM events ORDER BY ts_start"))
        self.assertEqual(["linux\ufffd"], [d["os"] for d in self.get("/api/devices")["devices"]])
        # Not escaped, as a client writing UTF-8 itself would send it.
        raw = json.dumps({"events": [ev("app", T0 + 20, T0 + 30, app="x\ud83dy")]}, ensure_ascii=False)
        status, _, _ = self.call("POST", "/api/events", raw.encode("utf-8", "surrogatepass"), raw=True,
                                 auth="Bearer " + self.token)
        self.assertEqual(200, status)
        self.assertEqual([("x\ufffdy",)], self.rows("SELECT app FROM events WHERE ts_start = %f" % (T0 + 20)))

    def test_a_time_too_large_for_a_float_is_refused_like_any_bad_one(self):
        good = ev("app", T0, T0 + 10, app="code")
        status, answer = self.post([ev("app", 10 ** 400), good])
        self.assertEqual((200, 1, ["ts_start must be a number"]),
                         (status, answer["inserted"], [r["error"] for r in answer["rejected"]]))

    def test_an_oversized_body_is_refused(self):
        with unittest.mock.patch.object(srv, "MAX_BODY", 2000):
            status, _ = self.post([ev("app", T0, T0 + 1, title="x" * 3000)])
        self.assertEqual(413, status)

    def test_a_gzip_body_is_read_and_a_gzip_bomb_is_not(self):
        body = gzip.compress(json.dumps({"device": "laptop", "events": [ev("app", T0, T0 + 1, app="z")]}).encode())
        status, _, _ = self.call("POST", "/api/events", body, {"Content-Encoding": "gzip"},
                                 auth="Bearer " + self.token, raw=True)
        self.assertEqual(200, status)
        bomb = gzip.compress(b'{"device": "laptop", "events": [], "pad": "' + b"0" * (srv.MAX_BODY + 10) + b'"}')
        self.assertLess(len(bomb), srv.MAX_BODY)
        status, _, _ = self.call("POST", "/api/events", bomb, {"Content-Encoding": "gzip"},
                                 auth="Bearer " + self.token, raw=True)
        self.assertEqual(413, status)
        self.assertEqual(1, len(self.rows()))

    def cut_upload(self, reset):
        """A post whose body stops half way, then the connection closes; with [reset], hard."""
        body = json.dumps({"device": "laptop", "events": [ev("app", T0, T0 + 1, title="a" * 4000)]}).encode()
        head = (b"POST /api/events HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.token.encode() +
                b"\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n")
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                s.sendall(head + body[:len(body) // 2])
                if reset:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                    answer = b""
                else:
                    s.shutdown(socket.SHUT_WR)
                    answer = b"".join(iter(lambda: s.recv(4096), b""))
            for _ in range(300):  # the handler finishes on its own thread
                if any(word in log.getvalue() for word in ("dropped", "Traceback", '" 400 ')):
                    break
                time.sleep(0.01)
            time.sleep(0.1)
        return answer, log.getvalue()

    def test_an_upload_cut_short_is_answered_as_such_and_stores_nothing(self):
        answer, log = self.cut_upload(reset=False)
        self.assertRegex(answer, rb"^HTTP/1\.[01] 400 ")
        self.assertIn(b"the upload stopped short", answer)
        self.assertNotIn("Traceback", log)
        self.assertEqual([], self.rows())

    @unittest.skipIf(sys.platform == "win32", "a reset reaches the handler differently on Windows")
    def test_a_caller_that_hangs_up_is_one_line_in_the_log_not_a_traceback(self):
        _, log = self.cut_upload(reset=True)
        self.assertNotIn("Traceback", log)
        self.assertIn("connection dropped", log)


class QuotaTest(HubTest):
    """A device's token sits on the device, where it can send anything: 34 MB took 0.7 s, and the
    hub's disk is a phone's."""

    def many(self, n, at=T0):
        return [ev("app", at + i, at + i + 1, app="code") for i in range(n)]

    def test_a_device_sends_so_many_events_a_day_and_waits_with_the_rest(self):
        with unittest.mock.patch.object(srv, "DAY_EVENTS", 100):
            self.assertEqual(200, self.post(self.many(60))[0])
            rest = self.many(60, T0 + 1000)
            status, raw, headers = self.call("POST", "/api/events", {"events": rest}, auth="Bearer " + self.token)
            self.assertEqual(429, status, raw)
            self.assertTrue(0 < int(headers["Retry-After"]) <= 86400, headers["Retry-After"])
            self.assertEqual([(60,)], self.rows("SELECT COUNT(*) FROM events"))
            # What fits is still taken, an empty post (a token check) too, and another device's.
            self.assertEqual(200, self.post(rest[:40])[0])
            self.assertEqual(200, self.post([])[0])
            self.assertEqual(429, self.post(rest[40:41])[0])
            self.assertEqual(200, self.post(self.many(60), token=self.pc_token)[0])
            # The next day it sends the rest: agents keep what a 429 refuses.
            with unittest.mock.patch.object(srv.time, "time", return_value=time.time() + 86400):
                self.assertEqual(200, self.post(rest[40:])[0])
        self.assertEqual([("laptop", 120), ("pc", 60)], self.rows("SELECT device, COUNT(*) FROM events GROUP BY device ORDER BY device"))

    def test_and_so_many_bytes(self):
        with unittest.mock.patch.object(srv, "DAY_BYTES", 20000):
            long = [ev("web", T0, T0 + 1, domain="a.example", url="https://a.example/" + "x" * 3000) for _ in range(5)]
            self.assertEqual([200, 429], [self.post(long)[0], self.post(long[:3])[0]])

    def test_a_packed_post_counts_as_what_it_unpacks_to(self):
        # The size on the wire was counted: 7.5 MB of titles, all alike, packed to 47 KB, so what a
        # device could put on the disk in a day was a hundred times the limit.
        with unittest.mock.patch.object(srv, "DAY_BYTES", 20000):
            long = [ev("web", T0, T0 + 1, domain="a.example", url="https://a.example/" + "x" * 3000) for _ in range(5)]
            packed = [gzip.compress(json.dumps({"events": e}).encode()) for e in (long, long[:3])]
            self.assertLess(sum(map(len, packed)), 2000)
            self.assertEqual([200, 429], [self.call("POST", "/api/events", p, {"Content-Encoding": "gzip"}, raw=True,
                                                    auth="Bearer " + self.token)[0] for p in packed])

    def test_a_post_the_database_couldnt_take_isnt_counted(self):
        # A full disk is answered 503 and tried again for hours; it would use up the day.
        with unittest.mock.patch.object(srv, "DAY_EVENTS", 100):
            events = self.many(60)
            with unittest.mock.patch.object(self.app.store, "insert", side_effect=srv.sqlite3.OperationalError("disk full")):
                for _ in range(3):
                    self.assertEqual(503, self.post(events)[0])
            self.assertEqual(200, self.post(events)[0])

    def test_a_week_of_backlog_fits_in_a_day(self):
        # An agent looks every 2 s and sends a stretch each time a title changes, as an emulator's
        # with its frame rate does: seven hours of that a day, for the week a laptop was away.
        self.assertGreater(srv.DAY_EVENTS, 7 * 7 * 1800)
        batch = [{**ev("app", T0 + i, T0 + i + 2, app="emulator.exe", title="Some Game | 59.9 FPS | a longer name than most of them"),
                  "url": None, "domain": None, "duration": 2.0} for i in range(250)]
        size = len(json.dumps({"device": "laptop", "os": "windows", "version": "1.2.3", "events": batch}))
        self.assertGreater(srv.DAY_BYTES, size / 250 * srv.DAY_EVENTS)


class LegacyTokenTest(HubTest):
    legacy = "the-old-shared-token-123"

    def test_the_old_shared_token_still_posts_under_the_name_sent(self):
        status, answer = self.post([ev("app", T0, T0 + 60, app="code")], token=self.legacy, device=" kids-pc ")
        self.assertEqual((200, 1, "kids-pc"), (status, answer["inserted"], answer["device"]))
        self.assertEqual([("kids-pc",)], self.rows("SELECT device FROM events"))
        status, _ = self.post([ev("app", T0, T0 + 60)], token=self.legacy, device="")
        self.assertEqual(400, status)

    def test_the_old_shared_token_reads_nothing(self):
        self.assertEqual(401, self.call("GET", "/api/devices", auth="Bearer " + self.legacy)[0])

    def test_the_examples_placeholder_token_posts_nothing(self):
        other = os.path.join(self.data, "other")
        os.makedirs(other)
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            app = srv.App(other, self.users, legacy_token="change-me")
        self.addCleanup(app.store.db.close)
        self.assertEqual((False, None), app.tokens.device_for("Bearer change-me"))
        self.assertIn("change-me", log.getvalue())


class StorageTest(HubTest):
    def test_the_database_is_in_wal_mode_with_the_indexes_reads_use(self):
        self.assertEqual("wal", self.rows("PRAGMA journal_mode")[0][0])
        indexes = {r[0]: r[1] for r in self.rows("SELECT name, sql FROM sqlite_master WHERE type='index'")}
        self.assertIn("idx_events_device_ts", indexes)
        self.assertIn("UNIQUE", indexes["idx_events_uid"])
        self.assertNotIn("idx_events_type", indexes)

    def test_old_events_go_after_the_retention_days(self):
        now = time.time()
        self.post([ev("app", now - 401 * 86400, now - 401 * 86400 + 60, app="old"),
                   ev("app", now - 399 * 86400, now - 399 * 86400 + 60, app="kept")], token=self.token)
        self.post([ev("app", now - 500 * 86400, now - 500 * 86400 + 60, app="old")], token=self.pc_token)
        self.assertEqual(2, self.app.prune(now))
        self.assertEqual([("kept",)], self.rows("SELECT app FROM events"))
        self.app.retain_days = 0  # keeps everything
        self.assertEqual(0, self.app.prune(now + 1000 * 86400))
        self.assertEqual(1, len(self.rows()))

    def test_an_old_database_is_brought_up_to_date(self):
        # The first server's xrnmoni.db, copied into the data folder, keeps its events.
        folder = os.path.join(self.data, "old")
        os.makedirs(folder)
        db = sqlite3.connect(os.path.join(folder, "xrnmoni.db"))
        db.executescript("""
            CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, type TEXT NOT NULL,
                app TEXT, title TEXT, url TEXT, domain TEXT, ts_start REAL NOT NULL, ts_end REAL, duration REAL,
                created_at REAL NOT NULL);
            CREATE INDEX idx_events_device_ts ON events(device, ts_start);
            CREATE INDEX idx_events_type ON events(type);
            CREATE TABLE devices (device TEXT PRIMARY KEY, os TEXT, first_seen REAL, last_seen REAL);""")
        db.executemany("INSERT INTO events (device, type, app, domain, ts_start, ts_end, duration, created_at) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       [("pc", "app", "code", None, T0, T0 + 600, 600, T0), ("pc", "browser", None, "a.com", T0, T0 + 60, 60, T0),
                        ("pc", "afk", None, None, T0 + 600, T0 + 900, 300, T0), ("pc", "boot", None, None, T0 - 60, None, None, T0)])
        db.execute("INSERT INTO devices VALUES ('pc', 'windows', ?, ?)", (T0, T0))
        db.commit()
        db.close()
        store = srv.Store(os.path.join(folder, "xrnmoni.db"))
        self.addCleanup(store.db.close)
        with store.lock:
            types = [r[0] for r in store.db.execute("SELECT type FROM events ORDER BY id")]
            index = store.db.execute("SELECT name FROM sqlite_master WHERE name='idx_events_type'").fetchall()
        self.assertEqual(["app", "web", "idle", "boot"], types)
        self.assertEqual([], index)
        self.assertEqual(4, len(store.rows("pc", T0 - 3600, T0 + 3600)))
        self.assertEqual(600, store.spans["pc"])
        store.insert("pc", None, [srv.clean_event(ev("app", T0 + 900, T0 + 960, app="x"), time.time())], time.time())
        self.assertEqual(5, len(store.rows("pc", T0 - 3600, T0 + 3600)))

    def test_a_hub_from_before_statuses_finds_them_in_its_events(self):
        folder = os.path.join(self.data, "v2")
        os.makedirs(folder)
        store = srv.Store(os.path.join(folder, "xrnmoni.db"))
        store.insert("pc", "windows", [srv.clean_event(ev("status", T0, app="extension", title="no posts"), time.time())], time.time())
        with store.lock, store.db:  # as the last hub left it: no versions, no statuses table
            store.db.execute("ALTER TABLE devices DROP COLUMN version")
            store.db.execute("DROP TABLE statuses")
            store.db.execute("PRAGMA user_version=2")
        store.db.close()
        store = srv.Store(os.path.join(folder, "xrnmoni.db"))
        self.addCleanup(store.db.close)
        self.assertEqual([{"part": "extension", "state": "no posts", "ts": T0}], store.statuses("pc"))
        self.assertIsNone(store.devices()[0]["version"])

    def test_an_event_that_began_the_day_before_is_found(self):
        self.post([ev("sleep", T0 - 1800, T0 + 1800), ev("app", T0 + 1800, T0 + 1900, app="code")])
        self.assertEqual(["sleep", "app"], [r[0] for r in self.app.store.rows("laptop", T0, T0 + 86400)])


class SummaryTest(HubTest):
    def test_a_summary_counts_only_its_own_part_of_an_event(self):
        # Intervals were put in the day they began: one running past midnight counted whole there.
        self.post([ev("app", T0 - 1800, T0 + 1800, app="code")])
        totals = self.summary(since=T0, until=T0 + 86400)["totals"]
        self.assertEqual(1800, totals["app_seconds"])
        self.assertEqual(T0, totals["first_ts"])

    def test_time_away_from_the_device_isnt_counted(self):
        # A page left open, or an app the agent still saw in front, while nobody was there.
        self.post([ev("app", T0, T0 + 600, app="zen"),
                   ev("web", T0, T0 + 600, domain="news.example", title="News"),
                   ev("idle", T0 + 300, T0 + 600),
                   ev("app", T0 + 600, T0 + 900, app="code"),
                   ev("locked", T0 + 700, T0 + 800)])
        s = self.summary()
        self.assertEqual([{"name": "zen", "seconds": 300}, {"name": "code", "seconds": 200}], s["apps"])
        self.assertEqual([{"name": "news.example", "seconds": 300}], s["domains"])
        self.assertEqual(300, s["totals"]["afk_seconds"])

    def test_reads_are_checked(self):
        for path in ("/api/summary?device=laptop&since=10&until=5", "/api/summary?device=laptop&since=a",
                     "/api/summary?device=laptop&since=0&until=" + str(63 * 86400), "/api/summary",
                     "/api/activity?since=nan&until=5", "/api/activity?limit=x"):
            self.assertEqual(400, self.call("GET", path)[0], path)

    def test_activity_lists_the_events_newest_first(self):
        self.post([ev("app", T0, T0 + 60, app="a"), ev("app", T0 + 60, T0 + 120, app="b")])
        self.post([ev("app", T0 + 30, T0 + 90, app="c")], token=self.pc_token)
        got = self.get(f"/api/activity?since={T0 - 1}&until={T0 + 3600}")["events"]
        self.assertEqual(["b", "c", "a"], [e["app"] for e in got])
        got = self.get(f"/api/activity?since={T0 - 1}&until={T0 + 3600}&device=pc")["events"]
        self.assertEqual(["c"], [e["app"] for e in got])

    def test_devices_say_when_they_were_last_heard_from(self):
        before = time.time()
        self.post([], os_name="linux")
        self.post([], token=self.pc_token, os_name="windows")
        got = self.get("/api/devices")
        self.assertEqual([("laptop", "linux"), ("pc", "windows")], [(d["device"], d["os"]) for d in got["devices"]])
        self.assertGreaterEqual(got["devices"][0]["last_seen"], before)


class LoginTest(HubTest):
    def test_health_answers_without_a_login_with_and_without_the_prefix(self):
        for path in ("/health", "/xrnmoni/health"):
            self.assertEqual((200, b"ok"), self.call("GET", path, auth=None)[:2], path)
        for path in ("/healthz", "/xrnmoni/healthz"):
            self.assertEqual((200, {"ok": True}), (lambda r: (r[0], json.loads(r[1])))(self.call("GET", path, auth=None)))

    def test_every_read_needs_a_login(self):
        for path in ("/api/devices", "/api/summary?device=laptop", "/api/activity", "/xrnmoni/api/devices"):
            for auth in (None, ("alex", "nope"), ("nobody", RIGHT)):
                status, _, headers = self.call("GET", path, auth=auth)
                self.assertEqual(401, status, (path, auth))
                self.assertIn("Basic", headers["WWW-Authenticate"])

    def test_the_prefixed_and_the_bare_path_reach_the_same_place(self):
        self.post([ev("app", T0, T0 + 60, app="code")])
        status, _, _ = self.call("POST", "/xrnmoni/api/events", {"device": "laptop", "events": [ev("app", T0 + 60, T0 + 70)]},
                                 auth="Bearer " + self.token)
        self.assertEqual(200, status)
        self.assertEqual(self.get("/api/devices")["devices"], self.get("/xrnmoni/api/devices")["devices"])
        self.assertEqual(404, self.call("GET", "/xrnmonix/api/devices")[0])

    def test_only_the_owner_sees_the_data_unless_named(self):
        # The users file can be the one every service on the server shares, with other people in it.
        self.assertEqual(200, self.call("GET", "/api/devices")[0])
        self.assertEqual(403, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])

    def test_docs_and_openapi_are_not_served(self):
        # FastAPI served its own /docs and /openapi.json, every route listed, to anyone.
        for path in ("/docs", "/openapi.json", "/redoc", "/xrnmoni/docs"):
            self.assertEqual(404, self.call("GET", path, auth=None)[0], path)

    def test_a_page_on_another_site_cant_post(self):
        for elsewhere in ({"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"},
                          {"Origin": "https://evil.example"}):
            self.assertEqual(403, self.post([ev("app", T0, T0 + 1)], headers=elsewhere)[0])
        self.assertEqual([], self.rows())
        for ours in ({"Sec-Fetch-Site": "same-origin"}, {"Origin": f"http://127.0.0.1:{self.port}"},
                     {"Origin": "https://Hub.example", "X-Forwarded-Host": "hub.example:443"}, {}):
            self.assertEqual(200, self.post([], headers=ours)[0], ours)

    def test_an_unparseable_request_gets_an_answer(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(b"GARBAGE\r\n\r\n")
            self.assertIn(b"400", s.recv(200))

    def test_the_log_shows_a_callers_control_characters_escaped(self):
        forged = b'2026-11-06_01:09:14.23919 198.51.100.66 "POST /api/events HTTP/1.1" 200 -'
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for raw in (b"GET /a\x1b[2Jb HTTP/1.1\r\nX-Forwarded-For: 203.0.113.70\x1b]0;hi\x07\r\n\r\n",
                        b"GET /a\r" + forged + b" HTTP/1.1\r\n\r\n"):
                with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                    s.sendall(raw)
                    while s.recv(4096):
                        pass
        text = log.getvalue()
        self.assertIn("203.0.113.70\\x1b]0;hi\\x07", text)
        self.assertIn("/a\\x1b[2Jb", text)
        self.assertIn("/a\\x0d2026-11-06", text)
        self.assertEqual([], [c for c in text if c != "\n" and (ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0)])

    def test_no_answer_names_the_python_version(self):
        for method in ("GET", "PATCH"):  # PATCH: http.server's own 501 page
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request(method, "/health")
            res = conn.getresponse()
            res.read()
            conn.close()
            self.assertNotIn("Python", res.getheader("Server"), method)

    def test_head_is_a_get_without_the_body(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(b"HEAD /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            answer = b"".join(iter(lambda: s.recv(4096), b""))
        self.assertRegex(answer, rb"^HTTP/1\.[01] 200 ")
        self.assertIn(b"Content-Length: 2", answer)
        self.assertTrue(answer.endswith(b"\r\n\r\n"), answer[-40:])

    def test_every_answer_carries_the_security_headers(self):
        _, _, headers = self.call("GET", "/api/devices")
        self.assertEqual("no-store", headers["Cache-Control"])
        self.assertEqual("nosniff", headers["X-Content-Type-Options"])
        self.assertEqual("DENY", headers["X-Frame-Options"])
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])

    def guess(self, forwarded, n=0, user="alex"):
        return self.call("GET", "/api/devices", auth=(user, f"guess{n}"), headers={"X-Forwarded-For": forwarded})[0]

    def test_a_made_up_forwarded_hop_is_not_a_new_address(self):
        for i in range(10):
            self.assertEqual(401, self.guess(f"198.51.100.{i}, 203.0.113.20", i))
        self.assertEqual(429, self.guess("198.51.100.200, 203.0.113.20", 10))
        self.assertEqual(401, self.guess("203.0.113.20, 203.0.113.21"))

    def test_an_ipv6_guesser_is_its_64_not_each_address_in_it(self):
        for i in range(10):
            self.assertEqual(401, self.guess(f"2001:db8:1:2::{i + 1:x}", i))
        self.assertEqual(429, self.guess("2001:db8:1:2:aaaa::1", 10))
        self.assertEqual(401, self.guess("2001:db8:1:3::1"))
        self.assertEqual(401, self.guess("::ffff:203.0.113.40"))
        self.assertIn("203.0.113.40", self.app.login.failures)

    def test_a_name_that_isnt_there_costs_a_check_like_one_that_is(self):
        import bcrypt

        def checks(user):
            with unittest.mock.patch.object(bcrypt, "checkpw", wraps=bcrypt.checkpw) as checkpw:
                self.assertIsNone(self.app.login.check_basic(basic(user, "nope")))
            return checkpw.call_count
        self.assertEqual(1, checks("alex"))
        self.assertEqual(1, checks("nobody"))

    def timed(self, addr, auth):
        start = time.monotonic()
        status = self.call("GET", "/api/devices", auth=auth, headers={"X-Forwarded-For": addr})[0]
        return status, time.monotonic() - start

    def test_a_request_with_no_password_isnt_held(self):
        with unittest.mock.patch.object(srv, "FAIL_DELAY_S", 0.5):
            got, took = self.timed("203.0.113.60", None)
            self.assertEqual(401, got)
            self.assertLess(took, 0.4)
            got, took = self.timed("203.0.113.60", ("alex", "nope"))
            self.assertEqual(401, got)
            self.assertGreaterEqual(took, 0.5)

    def test_wrong_passwords_lock_the_address_out(self):
        with unittest.mock.patch.object(srv, "FAIL_LIMIT", 3):
            for wrong in ("nope", "nope2", "nope3"):
                self.assertEqual(401, self.call("GET", "/api/devices", auth=("alex", wrong))[0])
            status, _, headers = self.call("GET", "/api/devices")
            self.assertEqual(429, status)
            self.assertLessEqual(int(headers["Retry-After"]), srv.FAIL_WINDOW_S)
            self.assertGreater(int(headers["Retry-After"]), srv.FAIL_WINDOW_S - 60)

    def lock_alex(self, addr="203.0.113.90"):
        for n in range(srv.FAIL_LIMIT):
            self.assertEqual(401, self.guess(addr, n))
        self.assertEqual(429, self.guess(addr, 99))

    def test_a_childs_wrong_passwords_dont_stop_the_devices_posting(self):
        # Every device at home shares the home's one public address behind the proxy. Ten wrong
        # passwords typed on the sign-in page there used to turn away every device's right token too,
        # for as long as someone kept typing.
        addr = "203.0.113.90"
        self.lock_alex(addr)
        status, raw, _ = self.call("POST", "/api/events", {"device": "laptop", "events": []},
                                   auth="Bearer " + self.token, headers={"X-Forwarded-For": addr})
        self.assertEqual(200, status, raw)

    def test_wrong_passwords_for_one_name_dont_lock_out_another(self):
        self.app.viewers.add("guest")
        addr = "203.0.113.91"
        self.lock_alex(addr)
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("guest", GUEST),
                                        headers={"X-Forwarded-For": addr})[0])
        self.assertEqual(200, self.call("GET", "/api/devices", headers={"X-Forwarded-For": "203.0.113.92"})[0])

    def test_wrong_tokens_dont_lock_out_the_parents(self):
        addr = "203.0.113.93"
        for n in range(srv.FAIL_LIMIT + 2):
            made_up = f"xrnmoni_{n:08x}_{'A' * 43}"
            self.assertIn(self.call("POST", "/api/events", {"events": []}, auth="Bearer " + made_up,
                                    headers={"X-Forwarded-For": addr})[0], (401, 429))
        self.assertEqual(429, self.call("POST", "/api/events", {"events": []}, auth="Bearer xrnmoni_ffffffff_" + "B" * 43,
                                        headers={"X-Forwarded-For": addr})[0])
        self.assertEqual(200, self.call("GET", "/api/devices", headers={"X-Forwarded-For": addr})[0])

    def test_one_address_trying_many_names_meets_the_address_limit(self):
        addr = "203.0.113.94"
        with unittest.mock.patch.object(srv, "FAIL_LIMIT", 2), unittest.mock.patch.object(srv, "ADDRESS_FAIL_LIMIT", 5):
            for n in range(5):
                self.assertEqual(401, self.guess(addr, n, user=f"name{n}"))
            self.assertEqual(429, self.guess(addr, 9, user="name9"))
            self.assertEqual(429, self.guess(addr, 9, user="alex"))
            # ...but it is a limit on guessing, not on devices.
            self.assertEqual(200, self.post([], headers={"X-Forwarded-For": addr})[0])

    def test_a_signed_in_browser_keeps_working_while_its_name_is_locked(self):
        addr = "203.0.113.95"
        status, raw, h = self.call("POST", "/api/session", headers={"X-Xrn-Client": "xrnmoni", "X-Forwarded-For": addr})
        self.assertEqual(200, status, raw)
        cookie = h["Set-Cookie"].split(";")[0]
        self.lock_alex(addr)
        self.assertEqual(200, self.call("GET", "/api/devices", auth=None,
                                        headers={"Cookie": cookie, "X-Xrn-Client": "xrnmoni", "X-Forwarded-For": addr})[0])

    def test_a_run_out_cookie_is_asked_to_sign_in_not_told_to_wait(self):
        # The page took the 429 for "Server unreachable" and never offered the sign-in again.
        addr = "203.0.113.96"
        self.lock_alex(addr)
        status = self.call("GET", "/api/devices", auth=None,
                           headers={"Cookie": "xrnmoni_session=x.1.y", "X-Xrn-Client": "xrnmoni", "X-Forwarded-For": addr})[0]
        self.assertEqual(401, status)

    def test_guesses_sent_all_at_once_are_counted_before_they_are_checked(self):
        real, checked, answers = self.app.login.check_basic, [], []

        def slow(header):
            checked.append(header)
            time.sleep(0.3)
            return real(header)

        with unittest.mock.patch.object(srv, "FAIL_LIMIT", 3), \
                unittest.mock.patch.object(self.app.login, "check_basic", slow):
            burst = [threading.Thread(target=lambda n=n: answers.append(
                self.call("GET", "/api/devices", auth=("alex", f"guess{n}"))[0])) for n in range(12)]
            for t in burst:
                t.start()
            for t in burst:
                t.join()
            self.assertEqual(3, len(checked))
            self.assertEqual([401] * 3 + [429] * 9, sorted(answers))

    def test_a_revoked_token_sent_again_and_again_counts_once(self):
        # An agent keeps posting with the token it has, every few seconds. Counted each time, it
        # locked its machine's address out, the owner's dashboard on it too.
        old = self.token
        self.app.tokens.revoke(old[8:16])
        with unittest.mock.patch.object(srv, "FAIL_LIMIT", 3):
            for _ in range(10):
                self.assertEqual(401, self.post([], token=old)[0])
            self.assertEqual(200, self.call("GET", "/api/devices")[0])

    def test_the_same_wrong_password_again_is_refused_without_another_check(self):
        # Counted once, rightly, the same wrong login still ran bcrypt every time it came: one
        # address sending it over and over kept the server's CPU busy and never met the limit.
        import bcrypt

        header = basic("alex", "wrong-again")
        with unittest.mock.patch.object(bcrypt, "checkpw", wraps=bcrypt.checkpw) as checkpw:
            for _ in range(20):
                self.assertEqual(401, self.call("GET", "/api/devices", auth=header)[0])
        self.assertEqual(1, checkpw.call_count)
        self.assertEqual(200, self.call("GET", "/api/devices")[0])   # counted once: not locked out
        remembered = repr(self.app.login.failures)
        for kept in (header, header[6:], "wrong-again", hashlib.sha256(header.encode()).hexdigest()):
            self.assertNotIn(kept, remembered)
        # A changed users file (here that very password) is worth checking again.
        srv.write_private(self.users, "alex:" + bcrypt.hashpw(b"wrong-again", bcrypt.gensalt(4)).decode() + "\n")
        self.assertEqual(200, self.call("GET", "/api/devices", auth=header)[0])

    def test_a_right_login_clears_only_its_own_names_mistakes(self):
        addr = "203.0.113.80"
        for n in range(srv.FAIL_LIMIT - 1):
            self.assertEqual(401, self.guess(addr, n))
        self.assertEqual(403, self.call("GET", "/api/devices", auth=("guest", GUEST), headers={"X-Forwarded-For": addr})[0])
        self.assertEqual(401, self.guess(addr, 100))
        self.assertEqual(429, self.guess(addr, 101))

    def test_a_connection_that_goes_quiet_is_let_go(self):
        with unittest.mock.patch.object(self.httpd.RequestHandlerClass, "timeout", 0.5):
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                s.sendall(b"POST /api/events HTTP/1.1\r\nContent-Length: 100\r\n\r\n{")
                start = time.monotonic()
                while s.recv(4096):
                    pass
                self.assertLess(time.monotonic() - start, 5)


class SessionTest(HubTest):
    """The dashboard signs in once with the password and then carries the xrnmoni_session cookie."""

    def sign_in(self, user="alex", password=RIGHT, headers=None):
        status, body, h = self.call("POST", "/api/session", auth=(user, password),
                                    headers={"X-Xrn-Client": "xrnmoni", **(headers or {})})
        cookie = (h.get("Set-Cookie") or "").split(";")[0]
        return status, cookie, h

    def read_with(self, cookie, client=True):
        headers = {"Cookie": cookie, **({"X-Xrn-Client": "xrnmoni"} if client else {})}
        return self.call("GET", "/api/devices", auth=None, headers=headers)

    def test_a_session_is_made_only_from_the_password(self):
        status, cookie, h = self.sign_in()
        self.assertEqual(200, status)
        self.assertTrue(cookie.startswith("xrnmoni_session="))
        for part in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/", f"Max-Age={srv.SESSION_S}"):
            self.assertIn(part, h["Set-Cookie"])
        self.assertEqual(200, self.read_with(cookie)[0])
        # Not from a cookie (a session would never end), not without the page's header.
        status, _, h = self.call("POST", "/api/session", auth=None, headers={"Cookie": cookie, "X-Xrn-Client": "x"})
        self.assertEqual((401, None), (status, h.get("Set-Cookie")))
        self.assertEqual(400, self.call("POST", "/api/session")[0])
        self.assertEqual(401, self.sign_in(password="nope")[0])

    def test_the_cookie_counts_only_with_the_pages_header(self):
        # A form on another site can make the browser send the cookie, but not the header.
        _, cookie, _ = self.sign_in()
        status, _, h = self.read_with(cookie, client=False)
        self.assertEqual(401, status)
        self.assertIn("Basic", h["WWW-Authenticate"])

    def test_the_pages_own_fetch_sees_a_plain_401(self):
        status, _, h = self.call("GET", "/api/devices", auth=None, headers={"X-Xrn-Client": "xrnmoni"})
        self.assertEqual((401, None), (status, h.get("WWW-Authenticate")))

    def test_signing_out_ends_the_cookie_for_good(self):
        _, cookie, _ = self.sign_in()
        status, _, h = self.call("DELETE", "/api/session", auth=None, headers={"Cookie": cookie})
        self.assertEqual(200, status)
        self.assertIn("Max-Age=0", h["Set-Cookie"])
        self.assertEqual(401, self.read_with(cookie)[0])  # a copy of it, kept elsewhere
        with open(os.path.join(self.data, "signed-out.json")) as f:
            self.assertEqual(1, len(json.load(f)))
        self.assertEqual(200, self.read_with(self.sign_in()[1])[0])

    def test_a_sign_out_on_another_server_sharing_the_users_file_counts_here(self):
        _, cookie, _ = self.sign_in()
        other = srv.Login(self.users)  # another xrn service reading the same users file and key
        self.assertEqual("alex", other.check_session(cookie))
        other.end_session(cookie)
        self.assertEqual(401, self.read_with(cookie)[0])
        made_there = other.make_session("alex")
        self.assertEqual(200, self.read_with(f"xrnmoni_session={made_there}")[0])

    def test_signing_everyone_out_ends_every_cookie_but_the_owners_new_one(self):
        # After a lost phone, or a backup that held session.key: every sign-in, the owner's and the
        # monitors', ends at once, from People.
        import bcrypt

        with open(self.users, "a") as f:
            f.write("gran:" + bcrypt.hashpw(b"grandma-pass-1", bcrypt.gensalt(4)).decode() + "\n")
        self.app.monitors.add("gran")
        _, mine, _ = self.sign_in()
        _, lost_phone, _ = self.sign_in()
        _, grans, _ = self.sign_in("gran", "grandma-pass-1")
        with open(os.path.join(self.data, "session.key"), "rb") as f:
            old_key = f.read()
        for cookie in (mine, lost_phone, grans):
            self.assertEqual(200, self.read_with(cookie)[0])
        # A monitor can't; nor can a page on another site.
        status, _, _ = self.call("DELETE", "/api/sessions", auth=None, headers={"Cookie": grans, "X-Xrn-Client": "xrnmoni"})
        self.assertEqual(403, status)
        status, _, _ = self.call("DELETE", "/api/sessions", auth=None,
                                 headers={"Cookie": mine, "X-Xrn-Client": "xrnmoni", "Origin": "https://elsewhere.example"})
        self.assertEqual(403, status)
        self.assertEqual(200, self.read_with(lost_phone)[0])
        status, body, h = self.call("DELETE", "/api/sessions", auth=None, headers={"Cookie": mine, "X-Xrn-Client": "xrnmoni"})
        self.assertEqual((200, {"ok": True}), (status, json.loads(body)))
        for cookie in (mine, lost_phone, grans):
            self.assertEqual(401, self.read_with(cookie)[0])
        fresh = h["Set-Cookie"].split(";")[0]
        self.assertEqual(200, self.read_with(fresh)[0])  # the page that asked stays signed in
        with open(os.path.join(self.data, "session.key"), "rb") as f:
            new_key = f.read()
        self.assertEqual(32, len(new_key))
        self.assertNotEqual(old_key, new_key)
        if os.name == "posix":
            self.assertEqual(0o600, os.stat(os.path.join(self.data, "session.key")).st_mode & 0o777)
        # The new key is the one a restart reads; passwords still sign in.
        self.assertEqual("alex", srv.Login(self.users).check_session(fresh))
        self.assertEqual(200, self.sign_in("gran", "grandma-pass-1")[0])
        self.assertEqual(200, self.call("GET", "/api/devices")[0])

    def test_its_cookie_has_a_name_of_its_own(self):
        # The other xrn services on the same address keep their sign-in in xrn_session at Path=/.
        # Signed with xrnmoni's own key under that name, signing in here signed the browser out of
        # them (and theirs out of here), and signing out here emptied theirs.
        _, cookie, _ = self.sign_in()
        value = cookie.partition("=")[2]
        self.assertEqual(401, self.read_with(f"xrn_session={value}")[0])
        self.assertEqual(200, self.read_with(f"xrn_session=from-another-service; {cookie}")[0])
        status, _, h = self.call("DELETE", "/api/session", auth=None,
                                 headers={"Cookie": f"xrn_session=from-another-service; {cookie}", "X-Xrn-Client": "xrnmoni"})
        self.assertEqual(200, status)
        self.assertTrue(h["Set-Cookie"].startswith("xrnmoni_session=;"), h["Set-Cookie"])
        self.assertNotIn("xrn_session", h["Set-Cookie"])

    def test_a_new_password_ends_every_session(self):
        import bcrypt

        _, cookie, _ = self.sign_in()
        with open(self.users) as f:
            lines = f.read().splitlines()
        lines[0] = "alex:" + bcrypt.hashpw(b"changed-password", bcrypt.gensalt(4)).decode()
        with open(self.users, "w") as f:
            f.write("\n".join(lines) + "\n")
        self.assertEqual(401, self.read_with(cookie)[0])

    def test_a_cookie_made_up_or_run_out_signs_no_one_in(self):
        _, cookie, _ = self.sign_in()
        who, expires, mac = cookie.partition("=")[2].split(".")
        for bad in (f"{who}.{expires}.{'0' * 64}", f"{who}.{int(expires) + 1}.{mac}", "xrnmoni_session=", "garbage",
                    f"{base64.urlsafe_b64encode(b'guest').decode().rstrip('=')}.{expires}.{mac}"):
            self.assertEqual(401, self.read_with(bad if bad.startswith("xrn") else f"xrnmoni_session={bad}")[0], bad)
        body = f"{who}.{int(time.time()) - 1}"
        old = f"{body}.{self.app.login.session_mac(body, self.app.login.password_tag('alex'))}"
        self.assertEqual(401, self.read_with(f"xrnmoni_session={old}")[0])

    def test_someone_who_cant_see_the_dashboard_gets_no_session(self):
        status, cookie, _ = self.sign_in("guest", GUEST)
        self.assertEqual((403, ""), (status, cookie))
        guest = srv.Login(self.users).make_session("guest")  # from another service on the same address
        self.assertEqual(403, self.read_with(f"xrnmoni_session={guest}")[0])

    def test_a_sign_in_from_another_sites_page_is_refused(self):
        self.assertEqual(403, self.sign_in(headers={"Sec-Fetch-Site": "cross-site"})[0])

    def test_the_cookie_is_secure_but_where_the_browser_would_drop_it(self):
        # A hub on a LAN or tailnet address speaks plain HTTP, and a browser keeps no Secure cookie
        # from that: the sign-in never stuck. Through a proxy on the same machine it is Secure.
        def secure(addr):
            return srv.Handler.secure_cookie(type("H", (), {"client_address": (addr, 1)})())
        self.assertEqual([True, True, False, False],
                         [secure(a) for a in ("127.0.0.1", "::1", "192.168.1.20", "100.64.0.7")])


class FullDiskTest(HubTest):
    """The hub's disk is an old phone's, and fills. What can't be written is said not to be."""

    def files(self):
        out = {}
        for name in os.listdir(self.data):
            if not name.startswith("xrnmoni.db") and not name.endswith(".lock"):
                with open(os.path.join(self.data, name), "rb") as f:
                    out[name] = f.read()
        return out

    def test_a_change_that_cant_be_written_is_answered_503_and_leaves_nothing_behind(self):
        # Saving the rules, revoking a token and removing a monitor were cut off with no answer.
        self.assertEqual(200, self.call("POST", "/api/viewers", {"name": "gran", "password": "a-long-password"})[0])
        page = {"X-Xrn-Client": "xrnmoni"}
        cookie = self.call("POST", "/api/session", headers=page)[2]["Set-Cookie"].split(";")[0]
        before = self.files()
        with unittest.mock.patch.object(srv.os, "fsync", side_effect=OSError(28, "No space left on device")), \
                unittest.mock.patch.object(srv, "log"):
            for method, path, body, said in (
                    ("PUT", "/api/categories", {"rules": []}, b"categories.json can't be written"),
                    ("PUT", "/api/targets", {"targets": []}, b"targets.json can't be written"),
                    ("POST", "/api/tokens", {"device": "new"}, None),
                    ("DELETE", "/api/tokens/" + self.token[8:16], None, b"tokens.json can't be written"),
                    ("DELETE", "/api/devices/laptop", None, None),
                    ("POST", "/api/viewers", {"name": "sis", "password": "a-long-password"}, None),
                    ("DELETE", "/api/viewers/gran", None, b"viewers.json can't be written"),
                    ("DELETE", "/api/sessions", None, None)):
                status, raw, _ = self.call(method, path, body, headers={"If-Match": "*"})
                self.assertEqual(503, status, (method, path, raw))
                if said:
                    self.assertEqual(said, raw)
            # Signing out said OK, and the cookie signed in all the same.
            status, raw, headers = self.call("DELETE", "/api/session", auth=None, headers={**page, "Cookie": cookie})
            self.assertEqual((503, b"signed-out.json can't be written", None), (status, raw, headers.get("Set-Cookie")))
        self.assertEqual(before, self.files())
        self.assertEqual(200, self.post([])[0])
        self.assertEqual(200, self.call("DELETE", "/api/session", auth=None, headers={**page, "Cookie": cookie})[0])
        self.assertEqual(401, self.call("GET", "/api/devices", auth=None, headers={**page, "Cookie": cookie})[0])

    def test_a_session_key_cut_short_is_made_again(self):
        # Written straight to its place, it was left empty by a full disk or a power cut on the very
        # first start, and the hub never started again: "too short to sign with".
        path = os.path.join(self.data, "session.key")
        os.remove(path)
        with unittest.mock.patch.object(srv.os, "fsync", side_effect=OSError(28, "No space left on device")):
            self.assertRaises(OSError, srv.load_session_key, path)
        self.assertFalse(os.path.exists(path))
        with open(path, "wb") as f:
            f.write(b"short")
        made = []
        with unittest.mock.patch.object(srv.time, "sleep"):
            threads = [threading.Thread(target=lambda: made.append(srv.load_session_key(path))) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        with open(path, "rb") as f:
            self.assertEqual({f.read()}, set(made))  # the servers sharing it agree on one
        self.assertEqual(32, len(made[0]))
        self.assertEqual(made[0], srv.load_session_key(path))


class ViewerTest(HubTest):
    viewers = ("guest",)

    def test_someone_named_with_viewer_sees_the_dashboard(self):
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])


class MonitorsTest(HubTest):
    """The People page: the owner adds another parent as a monitor, who then watches the same child's
    devices but changes nothing. The users file is in the data dir, so the server owns it."""

    GRAN = "grandma-pass-1"

    def add_monitor(self, name="gran", password=None, auth=("alex", RIGHT), headers=None):
        body = {"name": name, "password": self.GRAN if password is None else password}
        status, raw, _ = self.call("POST", "/api/viewers", body, headers, auth=auth)
        return status, (json.loads(raw) if raw.startswith(b"{") else raw)

    def test_a_monitor_the_owner_adds_can_watch_but_not_manage(self):
        self.post([ev("app", T0, T0 + 60, app="YouTube")])  # some data on the child's "laptop"
        status, made = self.add_monitor()
        self.assertEqual(200, status, made)
        self.assertEqual("gran", made["name"])
        # Gran can sign in and see the same devices as the owner.
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("gran", self.GRAN))[0])
        self.assertEqual(self.get("/api/day?since=%d&until=%d" % (T0 - 86400, T0 + 86400))["devices"],
                         self.get("/api/day?since=%d&until=%d" % (T0 - 86400, T0 + 86400), auth=("gran", self.GRAN))["devices"])
        # ...but manages nothing: no devices, no people.
        self.assertEqual(403, self.call("GET", "/api/tokens", auth=("gran", self.GRAN))[0])
        self.assertEqual(403, self.call("POST", "/api/tokens", {"device": "x"}, auth=("gran", self.GRAN))[0])
        self.assertEqual(403, self.call("GET", "/api/viewers", auth=("gran", self.GRAN))[0])
        self.assertEqual(403, self.add_monitor("eve", auth=("gran", self.GRAN))[0])
        self.assertEqual(403, self.call("DELETE", "/api/viewers/gran", auth=("gran", self.GRAN))[0])

    def test_a_monitor_cant_change_the_category_rules(self):
        # The People page promised a monitor changes nothing, but the rules took their PUT.
        self.add_monitor()
        rule = {"rules": [{"kind": "app", "pattern": "*", "category": "Homework"}]}
        status, raw, _ = self.call("PUT", "/api/categories", rule, {"If-Match": "*"}, auth=("gran", self.GRAN))
        self.assertEqual(403, status, raw)
        self.assertEqual([], self.get("/api/categories")["rules"])
        self.assertEqual(200, self.call("GET", "/api/categories", auth=("gran", self.GRAN))[0])
        self.assertEqual(200, self.call("PUT", "/api/categories", rule, {"If-Match": "*"})[0])

    def test_the_people_list_names_the_owner_and_each_monitor(self):
        self.add_monitor("gran")
        people = self.get("/api/viewers")
        self.assertTrue(people["manageable"])
        byname = {p["name"]: p for p in people["people"]}
        self.assertTrue(byname["alex"]["owner"])
        self.assertIsNone(byname["alex"]["added"])
        self.assertFalse(byname["gran"]["owner"])
        self.assertIsNotNone(byname["gran"]["added"])
        # "guest" is in the users file but was never made a monitor, so it isn't a viewer.
        self.assertEqual(403, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])

    def test_the_people_list_says_who_can_watch(self):
        # Every name in the users file was listed as a monitor, so an account made on the server with
        # `user add` and never added on People read "monitor", while signing in it got "No access".
        self.add_monitor("gran")
        byname = {p["name"]: p for p in self.get("/api/viewers")["people"]}
        self.assertEqual({"alex": True, "gran": True, "guest": False},
                         {name: p["watches"] for name, p in byname.items()})
        self.assertEqual(403, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])
        # Adding them on People gives them the dashboard, and the list says so.
        self.assertEqual(200, self.add_monitor("guest", GUEST)[0])
        self.assertTrue({p["name"]: p for p in self.get("/api/viewers")["people"]}["guest"]["watches"])
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])

    def test_removing_a_monitor_stops_them_seeing_anything(self):
        self.add_monitor("gran")
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("gran", self.GRAN))[0])
        self.assertEqual(200, self.call("DELETE", "/api/viewers/gran")[0])
        for code in (self.call("GET", "/api/devices", auth=("gran", self.GRAN))[0],):
            self.assertIn(code, (401, 403))
        self.assertNotIn("gran", [p["name"] for p in self.get("/api/viewers")["people"]])

    def test_a_monitor_survives_a_restart(self):
        self.add_monitor("gran")
        again = srv.App(self.data, self.users)
        self.assertTrue(again.is_viewer("gran"))
        self.assertFalse(again.is_viewer("guest"))
        again.close()

    def test_the_owner_account_is_protected(self):
        self.assertEqual(400, self.add_monitor("alex")[0])          # can't re-add the owner as a monitor
        self.assertEqual(400, self.call("DELETE", "/api/viewers/alex")[0])  # can't remove the owner
        self.assertEqual(200, self.call("GET", "/api/devices")[0])  # owner still signs in

    def test_a_bad_name_or_short_password_is_refused(self):
        self.assertEqual(400, self.add_monitor("has space", "longenough")[0])
        self.assertEqual(400, self.add_monitor("gran", "short")[0])
        self.assertEqual(400, self.call("POST", "/api/viewers", {"name": "gran"}, auth=("alex", RIGHT))[0])
        again = srv.App(self.data, self.users)
        self.addCleanup(again.close)
        self.assertEqual([], again.monitors.read())

    def test_another_site_cant_add_a_monitor(self):
        status, _ = self.add_monitor("eve", headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(403, status)

    def test_the_owner_flag_tells_the_page_who_may_manage(self):
        self.add_monitor("gran")
        self.assertTrue(self.get("/api/devices")["owner"])
        self.assertFalse(self.get("/api/devices", auth=("gran", self.GRAN))["owner"])


class SharedUsersMonitorsTest(HubTest):
    """When the dashboard signs in with a shared users file (outside the data dir), it never writes
    accounts from the web: monitors are managed on the server."""

    def setUp(self):
        super().setUp()
        elsewhere = os.path.join(self.tmp.name, "elsewhere")  # a users file outside the data dir
        os.makedirs(elsewhere, exist_ok=True)
        shared = os.path.join(elsewhere, "users")
        os.replace(self.users, shared)
        self.app.store.db.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.users = shared
        self.app = srv.App(self.data, shared)
        handler = type("H", (srv.Handler,), {"app": self.app})
        self.httpd = srv.Server(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def test_the_web_refuses_to_add_or_remove_accounts(self):
        self.assertFalse(self.app.owns_users)
        self.assertFalse(self.get("/api/viewers")["manageable"])
        self.assertEqual(409, self.call("POST", "/api/viewers", {"name": "gran", "password": "longenough"})[0])
        self.assertEqual(409, self.call("DELETE", "/api/viewers/gran")[0])

    def test_the_web_cant_sign_out_the_other_services(self):
        # Their key is shared and kept in their memory: a new one here would sign this hub out of step.
        with open(os.path.join(os.path.dirname(self.users), "session.key"), "rb") as f:
            key = f.read()
        self.assertEqual(409, self.call("DELETE", "/api/sessions")[0])
        with open(os.path.join(os.path.dirname(self.users), "session.key"), "rb") as f:
            self.assertEqual(key, f.read())

    def test_people_lists_only_who_watches_from_a_shared_file(self):
        # The other services' accounts in a shared file were each listed as a monitor of this
        # dashboard, though none of them can open it and the page can't remove them.
        people = lambda: [(p["name"], p["watches"]) for p in self.get("/api/viewers")["people"]]
        self.assertEqual([("alex", True)], people())
        self.app.viewers.add("guest")  # as --viewer guest
        self.assertEqual([("alex", True), ("guest", True)], people())


class DeviceTokenTest(HubTest):
    """The dashboard's Devices page: the owner makes a token for a new device there, without ssh."""

    viewers = ("guest",)

    def make(self, device, auth=("alex", RIGHT), headers=None):
        status, raw, _ = self.call("POST", "/api/tokens", {"device": device}, headers, auth=auth)
        return status, (json.loads(raw) if raw.startswith(b"{") else raw)

    def test_the_owner_makes_a_token_that_posts_as_that_device_and_is_shown_once(self):
        status, made = self.make("kid-phone")
        self.assertEqual(200, status, made)
        self.assertEqual("kid-phone", made["device"])
        self.assertRegex(made["token"], srv.TOKEN)
        self.assertEqual(made["id"], made["token"][8:16])
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="YouTube")], token=made["token"], device="x")[0])
        self.assertEqual({"kid-phone"}, {d["device"] for d in self.get("/api/devices")["devices"]} - {"laptop", "pc"})
        listed = self.get("/api/tokens")["tokens"]
        mine = [t for t in listed if t["id"] == made["id"]]
        self.assertEqual(1, len(mine))
        self.assertEqual({"id", "device", "created", "last_seen", "code", "used"}, set(mine[0]))
        self.assertIsNotNone(mine[0]["last_seen"])
        self.assertNotIn(made["token"][17:], json.dumps(listed))

    def test_the_dashboard_makes_one_with_its_cookie(self):
        status, _, h = self.call("POST", "/api/session", auth=("alex", RIGHT), headers={"X-Xrn-Client": "xrnmoni"})
        cookie = h["Set-Cookie"].split(";")[0]
        status, made = self.make("kid-laptop", auth=None, headers={"Cookie": cookie, "X-Xrn-Client": "xrnmoni"})
        self.assertEqual(200, status, made)
        # Not with the cookie alone, which another site's form could make the browser send.
        self.assertEqual(401, self.make("x", auth=None, headers={"Cookie": cookie})[0])

    def test_only_the_owner_makes_lists_or_revokes_them(self):
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("guest", GUEST))[0])
        self.assertEqual(403, self.make("kid-phone", auth=("guest", GUEST))[0])
        self.assertEqual(403, self.call("GET", "/api/tokens", auth=("guest", GUEST))[0])
        laptop_id = self.token[8:16]
        self.assertEqual(403, self.call("DELETE", f"/api/tokens/{laptop_id}", auth=("guest", GUEST))[0])
        for auth in ("Bearer " + self.token, None):
            self.assertEqual(401, self.make("kid-phone", auth=auth)[0])
        self.assertEqual(2, len(self.app.tokens.read()))

    def test_a_page_on_another_site_cant_make_one(self):
        status, _ = self.make("evil", headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(403, status)
        self.assertEqual(2, len(self.app.tokens.read()))

    def test_a_post_is_answered_with_the_hubs_time(self):
        # The phone compares its own clock with this Date to see the clock was changed on it.
        status, _, headers = self.call("POST", "/api/events", {"events": []}, auth="Bearer " + self.token)
        self.assertEqual(200, status)
        from email.utils import parsedate_to_datetime
        self.assertAlmostEqual(time.time(), parsedate_to_datetime(headers["Date"]).timestamp(), delta=5)

    def test_an_empty_post_says_whether_a_token_is_right(self):
        # What an installer or a phone's setup screen sends to say "token accepted" or "refused".
        status, doc = self.post([], device="anything")
        self.assertEqual(200, status, doc)
        self.assertEqual((True, 0), (doc["ok"], doc["inserted"]))
        self.assertIn("laptop", [d["device"] for d in self.get("/api/devices")["devices"]])
        # It names the device the token posts as, so an installer needn't ask for a name that
        # could differ from the one on the dashboard.
        self.assertEqual("laptop", doc["device"])
        self.assertEqual("pc", self.post([ev("app", T0, T0 + 60)], token=self.pc_token, device="x")[1]["device"])
        self.assertEqual(401, self.post([], token="xrnmoni_00000000_" + "A" * 43)[0])
        self.app.tokens.revoke(self.pc_token[8:16])
        self.assertEqual(401, self.post([], token=self.pc_token)[0])

    def test_a_revoked_token_posts_nothing_more(self):
        laptop_id = self.token[8:16]
        self.assertEqual(200, self.call("DELETE", f"/api/tokens/{laptop_id}")[0])
        self.assertEqual(401, self.post([ev("app", T0, T0 + 60, app="code")])[0])
        self.assertEqual(["pc"], [t["device"] for t in self.get("/api/tokens")["tokens"]])
        for bad in (laptop_id, "nothing1", "../x"):
            self.assertEqual(404, self.call("DELETE", f"/api/tokens/{bad}")[0], bad)

    def test_a_bad_name_is_refused(self):
        for bad in ("", "   ", "a\nb", "x" * 65, 7, None):
            self.assertEqual(400, self.make(bad)[0], bad)
        self.assertEqual(400, self.call("POST", "/api/tokens", [1], auth=("alex", RIGHT))[0])

    def test_tokens_made_at_once_are_all_kept(self):
        made = []
        threads = [threading.Thread(target=lambda i=i: made.append(self.make(f"d{i}")[1]["id"])) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(set(made), {t["id"] for t in self.app.tokens.read()} - {self.token[8:16], self.pc_token[8:16]})


class DamagedListsTest(HubTest):
    """tokens.json and viewers.json, damaged by a bad disk or a bad restore."""

    def damage(self, name, text):
        path = os.path.join(self.data, name)
        with open(path, encoding="utf-8") as f:
            whole = f.read()
        with open(path, "w") as f:
            f.write(whole[:len(whole) // 2] if text is None else text)
        return path, whole

    def test_damaged_tokens_at_the_start_turn_no_device_away_and_arent_written_over(self):
        # After a restart every agent was told 401, which stops a phone posting until a token is
        # saved on it again, and the next Add left its own token as the only one in the file.
        made = json.loads(self.call("POST", "/api/tokens", {"device": "sam"})[1])
        for text in (None, "", "[]", '{"tokens": null}'):
            path, whole = self.damage("tokens.json", text)
            with open(path) as f:
                left = f.read()
            self.app.tokens = srv.Tokens(path)
            with unittest.mock.patch.object(srv, "log"):
                for _ in range(srv.FAIL_LIMIT + 1):  # no wrong login, so no lockout either
                    self.assertEqual(503, self.post([])[0], text)
                    self.assertEqual((503, b"tokens.json can't be read"), self.call("POST", "/api/setup", auth="Code " + made["code"])[:2])
                for method, where, body in (("GET", "/api/tokens", None), ("POST", "/api/tokens", {"device": "new"}),
                                            ("POST", "/api/tokens", {"device": "laptop", "again": True}),
                                            ("DELETE", "/api/tokens/" + self.token[8:16], None), ("DELETE", "/api/devices/laptop", None)):
                    self.assertEqual((503, b"tokens.json can't be read"), self.call(method, where, body)[:2], (method, where))
            with open(path) as f:
                self.assertEqual(left, f.read())
            with open(path, "w") as f:
                f.write(whole)
            self.assertEqual(200, self.post([])[0])  # put right, without a restart

    def test_tokens_read_before_the_damage_hold(self):
        self.assertEqual(200, self.post([])[0])
        self.damage("tokens.json", None)
        with unittest.mock.patch.object(srv, "log"):
            self.assertEqual(200, self.post([])[0])
            self.assertEqual(401, self.post([], token="xrnmoni_00000000_" + "A" * 43)[0])
            self.assertEqual(200, self.call("POST", "/api/tokens", {"device": "new"})[0])
        self.assertEqual({"laptop", "pc", "new"}, {t["device"] for t in srv.Tokens(os.path.join(self.data, "tokens.json")).read()})

    def test_a_damaged_monitors_list_isnt_written_over_and_the_owner_still_sees_the_day(self):
        self.app.monitors.add("guest")
        path, _ = self.damage("viewers.json", None)
        with open(path) as f:
            left = f.read()
        self.app.monitors = srv.Monitors(path)
        with unittest.mock.patch.object(srv, "log"):
            self.assertEqual(200, self.call("GET", "/api/devices")[0])
            self.assertEqual((503, b"viewers.json can't be read"), self.call("GET", "/api/devices", auth=("guest", GUEST))[:2])
            self.assertEqual(503, self.call("POST", "/api/viewers", {"name": "gran", "password": "a-long-password"})[0])
            self.assertEqual(503, self.call("DELETE", "/api/viewers/guest")[0])
        with open(path) as f:
            self.assertEqual(left, f.read())
        with open(self.users) as f:
            self.assertEqual(["alex", "guest"], [line.split(":")[0] for line in f])  # nor half done


class NewCodeTest(HubTest):
    """One device, one name, one token: Add refuses a name in use, and New code gives the device there
    another token, its old one going on until the new one works."""

    def make(self, device, **more):
        status, raw, _ = self.call("POST", "/api/tokens", {"device": device, **more}, auth=("alex", RIGHT))
        return status, (json.loads(raw) if raw.startswith(b"{") else raw.decode())

    def tokens_of(self, device):
        return [t["id"] for t in self.app.tokens.read() if t["device"] == device]

    def row(self, device):
        rows = [t for t in self.get("/api/tokens")["tokens"] if t["device"] == device]
        self.assertEqual(1, len(rows), rows)
        return rows[0]

    def test_a_name_in_use_is_refused(self):
        # Two phones both added as "sam" were one device on the hub: 120 minutes used showed as 112,
        # and neither card said why.
        self.assertEqual((409, "laptop is in use"), self.make("laptop"))
        self.assertEqual((409, "laptop is in use"), self.make(" Laptop "))
        self.assertEqual(1, len(self.tokens_of("laptop")))
        # A device whose token was revoked still has its days here.
        self.post([ev("app", T0, T0 + 60, app="code")], token=self.pc_token)
        self.app.tokens.revoke(self.pc_token[8:16])
        self.assertEqual((409, "pc is in use"), self.make("pc"))
        self.assertEqual(200, self.make("pc", again=True)[0])
        # Removed with everything it sent, the name is free.
        self.assertEqual(200, self.call("DELETE", "/api/devices/pc")[0])
        self.assertEqual(200, self.make("pc")[0])

    def test_two_adds_of_a_name_at_once_make_one_device(self):
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(self.make("sam")[0])) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([200, 409, 409, 409, 409, 409], sorted(answers))
        self.assertEqual(1, len(self.tokens_of("sam")))

    def test_the_old_token_works_until_the_new_one_posts(self):
        status, made = self.make("laptop", again=True)
        self.assertEqual((200, "laptop"), (status, made["device"]))
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="code")])[0])
        self.assertEqual(self.token[8:16], self.row("laptop")["id"])
        # Typing the code and opening the Get page is not the device working yet, nor is the empty
        # post an installer checks a token with: it used to end the old one, and an install that
        # failed after it left the copy that was there refused.
        new = json.loads(self.call("POST", "/api/setup", auth="Code " + made["code"])[1])["token"]
        self.assertEqual(200, self.call("GET", "/api/downloads", auth="Bearer " + new)[0])
        self.assertEqual(200, self.post([], token=new)[0])
        self.assertEqual(200, self.post([ev("app", T0 + 60, T0 + 120, app="code")])[0])
        self.assertEqual(self.token[8:16], self.row("laptop")["id"])
        self.assertEqual(200, self.post([ev("boot", T0 + 120)], token=new)[0])
        self.assertEqual(401, self.post([ev("app", T0 + 120, T0 + 180, app="code")])[0])
        self.assertEqual(new[8:16], self.row("laptop")["id"])
        self.assertEqual([new[8:16]], self.tokens_of("laptop"))
        self.assertEqual(200, self.post([], token=self.pc_token)[0])  # another device's stays

    def test_a_code_not_used_goes_when_another_is_made(self):
        first, second = self.make("laptop", again=True)[1], self.make("laptop", again=True)[1]
        self.assertEqual([self.token[8:16], second["id"]], self.tokens_of("laptop"))
        self.assertEqual(401, self.call("POST", "/api/setup", auth="Code " + first["code"])[0])
        self.assertEqual(200, self.post([])[0])
        self.assertEqual(200, self.post([ev("boot", T0)], token=second["token"])[0])
        self.assertEqual([second["id"]], self.tokens_of("laptop"))

    def test_revoke_ends_the_one_waiting_too(self):
        made = self.make("laptop", again=True)[1]
        self.assertEqual(200, self.call("DELETE", "/api/tokens/" + self.row("laptop")["id"])[0])
        for token in (self.token, made["token"]):
            self.assertEqual(401, self.post([], token=token)[0])
        self.assertEqual(401, self.call("POST", "/api/setup", auth="Code " + made["code"])[0])

    def test_new_codes_and_posts_at_once_leave_one_token(self):
        made, answers = [], []
        def again():
            made.append(self.make("laptop", again=True)[1])
        def post(token):
            answers.append(self.post([ev("boot", T0)], token=token)[0])
        for t in [threading.Thread(target=again) for _ in range(6)] + [threading.Thread(target=post, args=(self.token,)) for _ in range(6)]:
            t.start()
            self.addCleanup(t.join)
        while len(made) < 6 or len(answers) < 6:
            time.sleep(0.01)
        self.assertEqual([200] * 6, answers)
        self.assertEqual(2, len(self.tokens_of("laptop")))
        newest = next(m["token"] for m in made if m["id"] == self.tokens_of("laptop")[1])
        answers.clear()
        threads = [threading.Thread(target=post, args=(newest,)) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([200] * 6, answers)
        self.assertEqual([newest[8:16]], self.tokens_of("laptop"))
        self.assertEqual(200, self.post([], token=self.pc_token)[0])

    def test_a_full_disk_leaves_both_until_the_next_post(self):
        made = self.make("laptop", again=True)[1]
        with unittest.mock.patch.object(srv, "write_private", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(200, self.post([ev("boot", T0)], token=made["token"])[0])
        self.assertEqual(2, len(self.tokens_of("laptop")))
        self.assertEqual(200, self.post([ev("boot", T0 + 60)], token=made["token"])[0])
        self.assertEqual([made["id"]], self.tokens_of("laptop"))


class RemoveDeviceTest(HubTest):
    """The parents try xrnmoni on their own devices first, then remove those before the child's."""

    def test_the_owner_removes_a_device_its_tokens_and_everything_it_sent(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("status", T0, app="extension", title="no posts")], version="1.2.0")
        self.post([ev("app", T0, T0 + 60, app="game.exe")], token=self.pc_token)
        status, raw, _ = self.call("DELETE", "/api/devices/laptop")
        self.assertEqual(200, status, raw)
        self.assertEqual(["pc"], [d["device"] for d in self.get("/api/devices")["devices"]])
        self.assertEqual([("pc",)], self.rows("SELECT DISTINCT device FROM events"))
        self.assertEqual([], self.app.store.statuses("laptop"))
        self.assertEqual(["pc"], [t["device"] for t in self.get("/api/tokens")["tokens"]])
        self.assertEqual(401, self.post([])[0])
        self.assertEqual(404, self.call("DELETE", "/api/devices/laptop")[0])

    def test_a_name_with_spaces_is_found(self):
        token = self.app.tokens.add("Sam's laptop")
        self.post([ev("app", T0, T0 + 60, app="code")], token=token)
        self.assertEqual(200, self.call("DELETE", "/api/devices/Sam%27s%20laptop")[0])
        self.assertNotIn("Sam's laptop", [d["device"] for d in self.get("/api/devices")["devices"]])

    def test_only_the_owner_removes_one(self):
        self.post([ev("app", T0, T0 + 60, app="code")])
        self.app.viewers.add("guest")
        self.assertEqual(403, self.call("DELETE", "/api/devices/laptop", auth=("guest", GUEST))[0])
        self.assertEqual(403, self.call("DELETE", "/api/devices/laptop", headers={"Sec-Fetch-Site": "cross-site"})[0])
        self.assertEqual(["laptop"], [d["device"] for d in self.get("/api/devices")["devices"]])


class SetupCodeTest(HubTest):
    """A short code typed on the device being set up, traded there for a token, until that device posts."""

    def make(self, device="kid-phone", again=False):
        status, raw, _ = self.call("POST", "/api/tokens", {"device": device, "again": again}, auth=("alex", RIGHT))
        self.assertEqual(200, status, raw)
        return json.loads(raw)

    def tokens_of(self, device="kid-phone"):
        return [t["id"] for t in self.app.tokens.read() if t["device"] == device]

    def row(self, device="kid-phone"):
        return next(t for t in self.get("/api/tokens")["tokens"] if t["device"] == device)

    def trade(self, code):
        status, raw, headers = self.call("POST", "/api/setup", auth="Code " + code)
        return status, (json.loads(raw) if status == 200 else raw), headers

    def test_a_new_device_gets_a_code_that_is_traded_for_a_token(self):
        made = self.make()
        self.assertRegex(made["code"], srv.CODE)
        self.assertEqual(srv.CODE_S, made["code_s"])
        # As it is shown, as it may be typed, and again after the page was closed by mistake.
        dashed = made["code"][:4] + "-" + made["code"][4:]
        for typed in (made["code"], dashed, dashed.lower(), " " + dashed.replace("-", " ") + " "):
            status, got, _ = self.trade(typed)
            self.assertEqual((200, "kid-phone"), (status, got["device"]))
            status, said = self.post([], token=got["token"], device="x")
            self.assertEqual((200, "kid-phone"), (status, said["device"]))
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="YouTube")], token=got["token"])[0])

    def test_a_code_works_for_a_second_try_until_the_device_posts(self):
        made = self.make()
        first = self.trade(made["code"])[1]["token"]
        # The installer asks whether the hub takes the token, then finds no Python, or the antivirus
        # takes the agent: the owner is away, and the code on the paper must open the page again.
        self.assertEqual(200, self.post([], token=first)[0])
        self.assertFalse(self.row()["used"])
        second = self.trade(made["code"])[1]["token"]
        self.assertEqual(200, self.post([], token=second)[0])
        self.assertEqual(200, self.post([ev("boot", T0)], token=second)[0])
        row = self.row()
        self.assertEqual((second[8:16], made["id"], True), (row["id"], row["code"], row["used"]))
        # Set up: the code is over, well within its hour, and says so rather than "wrong".
        self.assertEqual((410, b"code already used"), self.trade(made["code"])[:2])
        self.assertEqual([second[8:16]], self.tokens_of())
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="YouTube")], token=second)[0])

    def test_of_two_devices_given_one_code_the_first_to_post_has_the_name(self):
        made = self.make()
        pc, tablet = (self.trade(made["code"])[1]["token"] for _ in range(2))
        self.assertNotEqual(pc, tablet)
        self.assertEqual([200, 200], [self.post([], token=t)[0] for t in (pc, tablet)])
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="code")], token=pc)[0])
        # The other's token was for the same code: it neither posts as the first nor ends it.
        for events in ([], [ev("app", T0, T0 + 600, app="game")]):
            self.assertEqual(401, self.post(events, token=tablet)[0])
        self.assertEqual(401, self.post([ev("boot", T0)], token=made["token"])[0])
        self.assertEqual(410, self.trade(made["code"])[0])
        self.assertEqual(200, self.post([ev("app", T0 + 60, T0 + 120, app="code")], token=pc)[0])
        self.assertEqual([("app", 2)], self.rows("SELECT type, COUNT(*) FROM events WHERE device='kid-phone' GROUP BY type"))

    def test_a_used_code_is_no_wrong_one(self):
        made = self.make()
        self.assertEqual(200, self.post([ev("boot", T0)], token=self.trade(made["code"])[1]["token"])[0])
        for _ in range(srv.FAIL_LIMIT + 1):
            self.assertEqual(410, self.trade(made["code"])[0])
        self.assertEqual(200, self.trade(self.make("kid-pc")["code"])[0])

    def test_a_new_code_leaves_the_token_a_device_was_just_given(self):
        # Set up but not heard from yet, and the owner, seeing Waiting, made another code: the
        # device's token holds until the new one is used, as an older device's does.
        first = self.trade(self.make()["code"])[1]["token"]
        again = self.make(again=True)
        self.assertEqual(200, self.post([ev("boot", T0)], token=first)[0])
        self.assertEqual(200, self.post([ev("boot", T0 + 60)], token=self.trade(again["code"])[1]["token"])[0])
        self.assertEqual(401, self.post([], token=first)[0])
        self.assertEqual(1, len(self.tokens_of()))

    def test_revoke_by_the_id_it_was_made_with_ends_the_one_its_code_gave(self):
        made = self.make()
        got = self.trade(made["code"])[1]["token"]
        self.assertEqual(200, self.post([ev("boot", T0)], token=got)[0])
        self.assertEqual(200, self.call("DELETE", "/api/tokens/" + made["id"])[0])
        self.assertEqual(401, self.post([], token=got)[0])
        with unittest.mock.patch.object(srv, "FAIL_DELAY_S", 0):
            self.assertEqual(401, self.trade(made["code"])[0])

    def test_a_code_typed_over_and_over_doesnt_fill_the_list(self):
        made = self.make()
        got = [self.trade(made["code"]) for _ in range(srv.CODE_TOKENS + 2)]
        self.assertEqual([200] * srv.CODE_TOKENS + [410] * 2, [status for status, _, _ in got])
        self.assertEqual(200, self.post([ev("boot", T0)], token=got[0][1]["token"])[0])  # the first still holds
        self.assertEqual(1, len(self.tokens_of()))

    def test_codes_typed_and_posts_at_once_leave_one_token(self):
        made = self.make()
        tokens = [self.trade(made["code"])[1]["token"] for _ in range(4)]
        answers = []
        threads = [threading.Thread(target=lambda t=t: answers.append(self.post([ev("boot", T0)], token=t)[0])) for t in tokens]
        threads += [threading.Thread(target=lambda: self.trade(made["code"])) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        left = self.tokens_of()
        self.assertEqual(1, len(left), left)
        self.assertIn(left[0], [t[8:16] for t in tokens])
        self.assertIn(200, answers)
        self.assertEqual(410, self.trade(made["code"])[0])

    def test_tokens_kept_by_an_older_hub_go_on(self):
        # tokens.json as 1.2.3 and older wrote it: a device's token, and one waiting beside another's.
        old = [{k: t[k] for k in ("id", "device", "sha256", "created")} for t in self.app.tokens.read()]
        waiting = self.app.tokens.add("laptop", again=True)
        old.append({k: v for k, v in self.app.tokens.read()[-1].items() if k in ("id", "device", "sha256", "created")})
        srv.write_private(self.app.tokens.path, json.dumps({"tokens": old}))
        self.assertEqual([200, 200, 200], [self.post([ev("boot", T0)], token=t)[0] for t in (self.token, self.pc_token, waiting)])
        self.assertEqual(401, self.post([ev("boot", T0 + 60)])[0])
        self.assertEqual([200, 200], [self.post([ev("boot", T0 + 60)], token=t)[0] for t in (self.pc_token, waiting)])
        with unittest.mock.patch.object(srv, "write_private", side_effect=AssertionError("written again")):
            self.assertEqual(200, self.post([ev("boot", T0 + 120)], token=waiting)[0])

    def test_a_code_runs_out_and_dies_with_its_token(self):
        made = self.make()
        now = time.time()
        self.assertEqual(made["id"], self.app.codes.token_id(made["code"], now + srv.CODE_S - 5))
        self.assertIsNone(self.app.codes.token_id(made["code"], now + srv.CODE_S + 5))
        self.assertEqual(200, self.call("DELETE", "/api/tokens/" + made["id"], auth=("alex", RIGHT))[0])
        with unittest.mock.patch.object(srv, "FAIL_DELAY_S", 0):
            self.assertEqual(401, self.trade(made["code"])[0])

    def restarted(self):
        """The hub, started again on the same folder."""
        self.app.close()
        self.app = srv.App(self.data, self.users, viewers=self.viewers, legacy_token=self.legacy)
        self.httpd.RequestHandlerClass.app = self.app

    def test_a_hub_that_restarts_halfway_through_a_setup_goes_on_with_it(self):
        # The hub is an old phone: it started again between Add on the dashboard, which went on showing
        # the code, and typing it on the new PC, which was told it is wrong.
        folder = os.path.join(self.data, "downloads")
        os.makedirs(folder)
        with open(os.path.join(folder, "xrnmoni-windows-1.3.0.zip"), "wb") as f:
            f.write(b"win")
        made = self.make()
        self.restarted()
        status, got, _ = self.trade(made["code"])
        self.assertEqual((200, "kid-phone"), (status, got["device"]))
        # And between opening the Get page and Download on it.
        files = json.loads(self.call("GET", "/api/downloads", auth="Bearer " + got["token"])[1])["files"]
        self.restarted()
        self.assertEqual((200, b"win"), self.call("GET", "/" + files[0]["href"])[:2])
        self.assertEqual(200, self.post([ev("boot", T0)], token=got["token"])[0])
        self.restarted()
        self.assertEqual(410, self.trade(made["code"])[0])

    def test_a_restart_keeps_a_codes_hour_and_a_damaged_file_only_ends_the_codes(self):
        made = self.make()
        self.restarted()
        now = time.time()
        self.assertEqual(made["id"], self.app.codes.token_id(made["code"], now + srv.CODE_S - 5))
        self.assertIsNone(self.app.codes.token_id(made["code"], now + srv.CODE_S + 5))
        for damaged in ("", "[]", '{"codes": [{"mac": 1}]}', '{"codes": [{"mac": "a", "id": "b", "until": "soon"}]}'):
            with open(self.app.codes.path, "w") as f:
                f.write(damaged)
            self.restarted()
            self.assertIsNone(self.app.codes.token_id(made["code"]))
        self.assertEqual(200, self.trade(self.make("kid-pc")["code"])[0])

    def test_a_code_the_disk_has_no_room_for_works_until_a_restart(self):
        real = srv.write_private
        def full(path, text):
            if path == self.app.codes.path:
                raise srv.Unwritable(path, OSError(28, "No space left on device"))
            real(path, text)
        with unittest.mock.patch.object(srv, "write_private", full):
            made = self.make()
        self.assertEqual(200, self.trade(made["code"])[0])

    def test_wrong_codes_lock_out_codes_only(self):
        made = self.make()
        with unittest.mock.patch.object(srv, "FAIL_DELAY_S", 0):
            for i in range(srv.FAIL_LIMIT):
                self.assertEqual(401, self.trade("2222222" + srv.CODE_LETTERS[i])[0])
            status, _, headers = self.trade(made["code"])
        self.assertEqual(429, status)
        self.assertGreater(int(headers["Retry-After"]), 0)
        # A child guessing codes at home stops neither the parents' sign-in nor a device's posts.
        self.assertEqual(200, self.call("GET", "/api/devices", auth=("alex", RIGHT))[0])
        self.assertEqual(200, self.post([ev("app", T0, T0 + 60, app="code")], token=made["token"])[0])

    def test_no_file_keeps_a_code_or_its_token(self):
        made = self.make()
        got = self.trade(made["code"])[1]["token"]
        for folder, _, names in os.walk(self.data):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    held = f.read()
                self.assertNotIn(made["code"].encode(), held, name)
                for token in (made["token"], got):
                    self.assertNotIn(token[17:].encode(), held, name)

    def test_nothing_but_a_code_is_traded(self):
        self.assertEqual(401, self.call("POST", "/api/setup")[0])
        self.assertEqual(401, self.call("POST", "/api/setup", auth=("alex", RIGHT))[0])
        status, _, _ = self.call("POST", "/api/setup", auth="Code 22222222",
                                 headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(403, status)


class DownloadsTest(HubTest):
    """The Get page: the agents' installers, the extension and the phone app, from DIR/downloads."""

    FILES = {"xrnmoni-1.1.0.apk": b"apk" * 1000, "xrnmoni-windows-1.1.0.zip": b"win" * 2000,
             "xrnmoni-linux-1.1.0.tar.gz": b"lin" * 300, "xrnmoni-extension-1.1.0.zip": b"zip" * 10,
             "xrnmoni-extension-1.1.0.xpi": b"xpi" * 10, "notes.txt": b"not offered", ".partial.apk": b"half"}

    def setUp(self):
        super().setUp()
        folder = os.path.join(self.data, "downloads")
        os.makedirs(folder)
        for name, data in self.FILES.items():
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)

    def listing(self, auth=("alex", RIGHT)):
        status, raw, _ = self.call("GET", "/api/downloads", auth=auth)
        return status, (json.loads(raw)["files"] if status == 200 else raw)

    def test_the_list_says_what_each_is_for_with_its_size_and_sha256(self):
        status, files = self.listing()
        self.assertEqual(200, status, files)
        self.assertEqual([("Windows", "xrnmoni-windows-1.1.0.zip"), ("Linux", "xrnmoni-linux-1.1.0.tar.gz"),
                          ("Android", "xrnmoni-1.1.0.apk"), ("Chrome, Edge", "xrnmoni-extension-1.1.0.zip"),
                          ("Firefox", "xrnmoni-extension-1.1.0.xpi")], [(f["kind"], f["name"]) for f in files])
        self.assertEqual({"1.1.0"}, {f["version"] for f in files})  # a device compares its own with it
        for f in files:
            data = self.FILES[f["name"]]
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (f["size"], f["sha256"]))

    def test_only_the_newest_of_each_kind_is_offered(self):
        folder = os.path.join(self.data, "downloads")
        with open(os.path.join(folder, "xrnmoni-1.2.0.apk"), "wb") as f:
            f.write(b"newer")
        old = time.time() - 86400
        os.utime(os.path.join(folder, "xrnmoni-1.1.0.apk"), (old, old))
        apks = [f["name"] for f in self.listing()[1] if f["kind"] == "Android"]
        self.assertEqual(["xrnmoni-1.2.0.apk"], apks)

    def test_a_device_token_lists_them_so_the_owners_password_never_goes_on_a_childs_device(self):
        self.assertEqual(200, self.listing(auth="Bearer " + self.token)[0])
        self.assertEqual(401, self.listing(auth="Bearer xrnmoni_00000000_" + "A" * 43)[0])
        self.assertEqual(401, self.listing(auth=None)[0])
        self.assertEqual(401, self.listing(auth=("alex", "wrong"))[0])

    def test_a_link_fetches_the_file_without_a_login_until_it_runs_out(self):
        apk = next(f for f in self.listing()[1] if f["kind"] == "Android")
        status, body, headers = self.call("GET", "/" + apk["href"], auth=None)
        self.assertEqual(200, status)
        self.assertEqual(self.FILES["xrnmoni-1.1.0.apk"], body)
        self.assertEqual("application/vnd.android.package-archive", headers["Content-Type"])
        self.assertEqual('attachment; filename="xrnmoni-1.1.0.apk"', headers["Content-Disposition"])
        self.assertEqual("nosniff", headers["X-Content-Type-Options"])
        status, body, headers = self.call("HEAD", "/xrnmoni/" + apk["href"], auth=None)
        self.assertEqual((200, b"", str(len(self.FILES["xrnmoni-1.1.0.apk"]))), (status, body, headers["Content-Length"]))
        later = time.time() + srv.LINK_S + 5
        with unittest.mock.patch.object(srv.time, "time", return_value=later):
            self.assertEqual(403, self.call("GET", "/" + apk["href"], auth=None)[0])

    def test_a_made_up_or_changed_link_opens_nothing(self):
        href = next(f for f in self.listing()[1] if f["kind"] == "Android")["href"]
        name, _, key = href.partition("?k=")
        expires, _, mac = key.partition(".")
        later = int(expires) + 86400
        for bad in (name, f"{name}?k={later}.{mac}", f"{name}?k={expires}.{'0' * 32}",
                    f"downloads/xrnmoni-windows-1.1.0.zip?k={key}", f"downloads/notes.txt?k={key}",
                    f"downloads/..%2Fxrnmoni.db?k={key}", f"downloads/.partial.apk?k={key}"):
            self.assertIn(self.call("GET", "/" + bad, auth=None)[0], (403, 404), bad)

    def test_a_link_with_a_key_that_couldnt_be_one_is_answered_like_any_wrong_one(self):
        # Anyone can ask: each of these left a traceback in the log and the caller without an answer.
        name = "/downloads/xrnmoni-1.1.0.apk"
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            for key in (f"{int(time.time()) + 60}.%C3%A9", "%C2%B2.x", "9" * 5000 + ".x", ".", ""):
                self.assertEqual(403, self.call("GET", f"{name}?k={key}", auth=None)[0], key[:30])
        self.assertNotIn("Traceback", log.getvalue())

    def test_no_downloads_folder_is_an_empty_list(self):
        import shutil
        shutil.rmtree(os.path.join(self.data, "downloads"))
        self.assertEqual((200, []), self.listing())

    def test_the_get_page_is_served_under_the_prefix(self):
        for path in ("/get", "/xrnmoni/get"):
            status, body, _ = self.call("GET", path, auth=None)
            self.assertEqual(200, status, path)
            self.assertIn(b'<base href="/xrnmoni/">', body)
            self.assertIn(b'src="get.js"', body)


class UneraseTest(unittest.TestCase):
    def test_a_long_stored_stretch_doesnt_make_every_lookup_scan_the_range(self):
        # Each away stretch looked back as far as the longest active one. One week-long row (made
        # up, or from an old agent) made every lookup walk every stretch before it: a week's view
        # took minutes on the server phone. Counted here by the end comparisons the scan makes.
        calls = [0]

        class End(float):
            def __gt__(self, other):
                calls[0] += 1
                return float.__gt__(self, other)

        n = 1500
        active = [(T0 + i * 120, End(T0 + i * 120 + 60), T0 + i * 120 + 60) for i in range(n)]
        active.append((T0, T0 + 7 * 86400, T0 + 7 * 86400))  # received after the idle minutes: it erases none
        aways = [(T0 + i * 120 + 60, T0 + i * 120 + 120, "idle", T0 + i * 120 + 120) for i in range(n)]
        out = srv.unerased(aways, active)
        self.assertEqual(n, len(out))  # each idle minute stands: it came with the app time
        self.assertLess(calls[0], 10 * n)


class DayTest(HubTest):
    """What the dashboard draws a day from."""

    def day(self, since=T0, until=T0 + 86400, extra=""):
        return {d["device"]: d for d in self.get(f"/api/day?since={since}&until={until}{extra}")["devices"]}

    def test_each_device_has_its_day(self):
        self.post([ev("boot", T0 + 3600), ev("app", T0 + 3600, T0 + 7200, app="code"),
                   ev("web", T0 + 3600, T0 + 3700, domain="docs.example", title="Docs")])
        self.post([ev("app", T0 + 7200, T0 + 9000, app="game.exe")], token=self.pc_token, os_name="windows")
        days = self.day()
        self.assertEqual({"laptop", "pc"}, set(days))
        laptop = days["laptop"]
        self.assertEqual(3600, laptop["active"])
        self.assertEqual([["code", 3600, None]], laptop["apps"])
        self.assertEqual([["docs.example", 100, None]], laptop["sites"])
        self.assertEqual([[T0 + 3600, "boot"]], laptop["marks"])
        self.assertEqual([[T0 + 3600, T0 + 3700, "docs.example", None]], laptop["web"])
        self.assertEqual("windows", days["pc"]["os"])
        self.assertEqual(["pc"], [d["device"] for d in self.get(f"/api/day?since={T0}&until={T0 + 86400}&device=pc")["devices"]])

    def test_heartbeat_chunks_are_one_stretch_on_the_timeline(self):
        chunks = [ev("app", T0 + i * 30, T0 + (i + 1) * 30, app="code", title=f"file{i % 3}") for i in range(20)]
        chunks += [ev("idle", T0 + 600, T0 + 900), ev("app", T0 + 902, T0 + 960, app="zen")]
        self.post(chunks)
        segments = self.day()["laptop"]["segments"]
        self.assertEqual([[T0, T0 + 600, "app", "code", None], [T0 + 600, T0 + 900, "idle", "", None],
                          [T0 + 902, T0 + 960, "app", "zen", None]], segments)

    def test_page_time_while_away_isnt_on_the_page_track(self):
        self.post([ev("app", T0, T0 + 600, app="zen"), ev("web", T0, T0 + 600, domain="news.example"),
                   ev("locked", T0 + 300, T0 + 600)])
        laptop = self.day()["laptop"]
        self.assertEqual([[T0, T0 + 300, "news.example", None]], laptop["web"])
        self.assertEqual({"app": 300, "web": 300, "locked": 300}, laptop["totals"])
        self.assertEqual(300, laptop["active"])

    def stored(self, events, at):
        """[events] as if they had reached the hub at [at]."""
        self.app.store.insert("laptop", "windows", [srv.clean_event(e, at) for e in events], at)

    def test_an_away_stretch_sent_long_after_cant_erase_what_was_shown(self):
        # The device's token is in a file the child can read. Two hours of a game already on the
        # dashboard, then one "sleep" over them posted two hours later: Active fell to nothing.
        self.stored([ev("app", T0 + i * 60, T0 + (i + 1) * 60, app="game.exe") for i in range(120)], T0 + 7200)
        self.stored([ev("sleep", T0, T0 + 3600), ev("sleep", T0 + 3600, T0 + 7200)], T0 + 4 * 3600)
        laptop = self.day()["laptop"]
        self.assertEqual(7200, laptop["active"])
        self.assertEqual([["game.exe", 7200, None]], laptop["apps"])
        self.assertNotIn("sleep", laptop["totals"])

    def test_an_away_stretch_sent_minutes_after_cant_erase_what_was_shown_either(self):
        # An away stretch reaching the hub more than 10 minutes after the app time it lay over
        # couldn't erase it, but one sent sooner could: a script posting a "sleep" over the last
        # 9 minutes every 5 minutes made an evening of Minecraft show as asleep.
        evening = T0 + 10 * 3600
        for i in range(40):
            at = evening + (i + 1) * 60
            self.stored([ev("app", at - 60, at, app="Minecraft.exe")], at)
            if i % 5 == 4:
                self.stored([ev("sleep", at - 540, at)], at + 2)
        laptop = self.day()["laptop"]
        self.assertEqual(2400, laptop["active"])
        self.assertEqual([["Minecraft.exe", 2400, None]], laptop["apps"])
        self.assertEqual(240, laptop["totals"]["sleep"])  # only before the game, where nothing else was

    def test_a_sleep_dated_ahead_cant_erase_what_is_sent_after_it(self):
        # A script posting every three minutes a "sleep" over the next three: each reached the hub
        # before the game's minutes it lay over, so it kept their time, and the evening's game
        # showed as asleep however the hub ordered what it had already shown.
        evening = T0 + 10 * 3600
        for i in range(30):
            at = evening + (i + 1) * 60
            if i % 3 == 0:
                self.stored([ev("sleep", at - 60, at + 540)], at - 60)
            self.stored([ev("app", at - 60, at, app="Minecraft.exe")], at)
        self.stored([ev("sleep", evening + 1800, evening + 2400)], evening + 1800)
        laptop = self.day()["laptop"]
        self.assertEqual(1800, laptop["active"])
        self.assertEqual([["Minecraft.exe", 1800, None]], laptop["apps"])
        self.assertEqual(180, laptop["totals"]["sleep"])  # the last one's 3 minutes, where nothing else came

    def test_an_away_stretch_that_comes_with_the_app_time_still_wins(self):
        # One back from days offline sends its app and sleep time together. An agent also dates
        # idle back to the last input, over app time it posted a minute before: that time stays
        # active, as anything already shown does.
        self.stored([ev("app", T0, T0 + 600, app="zen")], T0 + 600)
        self.stored([ev("idle", T0 + 300, T0 + 900)], T0 + 900)
        self.stored([ev("app", T0 + 3600, T0 + 4200, app="zen"), ev("sleep", T0 + 3900, T0 + 4200)], T0 + 9 * 3600)
        laptop = self.day()["laptop"]
        self.assertEqual(900, laptop["active"])
        self.assertEqual({"app": 900, "idle": 300, "sleep": 300}, laptop["totals"])

    def test_app_time_made_up_over_time_already_shown_cant_take_it(self):
        # A script with the device's token posted hour-long "WINWORD.EXE" stretches over Monday's
        # game, each beginning a little before it: the one that began first kept the time, so the
        # game became homework. Now what reached the hub first keeps it; a made-up stretch has only
        # time nothing else had.
        self.stored([ev("app", T0 + i * 60, T0 + (i + 1) * 60, app="game.exe") for i in range(120)]
                    + [ev("web", T0 + i * 30, T0 + (i + 1) * 30, domain="games.example") for i in range(240)], T0 + 7200)
        self.stored([ev("app", T0 - 1800 + h * 3600, T0 + 1800 + h * 3600, app="WINWORD.EXE") for h in range(3)]
                    + [ev("web", T0 - 1800, T0 + 1800, domain="homework.example")], T0 + 5 * 3600)
        laptop = self.day()["laptop"]
        self.assertEqual([["game.exe", 7200, None], ["WINWORD.EXE", 1800, None]], laptop["apps"])
        self.assertEqual([["games.example", 7200, None]], laptop["sites"])
        self.assertEqual(9000, laptop["active"])
        self.assertEqual([T0, T0 + 7200, "app", "game.exe", None], laptop["segments"][0])

    def test_nothing_is_drawn_further_ahead_than_3_minutes_past_when_it_came(self):
        # The hub takes events dated up to 10 minutes ahead of its clock. A "sleep" over the next
        # nine minutes showed the laptop asleep before it was, and the card said so.
        self.stored([ev("app", T0, T0 + 60, app="game.exe"), ev("sleep", T0 + 90, T0 + 590),
                     ev("locked", T0 + 300, T0 + 400), ev("shutdown", T0 + 500)], T0 + 60)
        laptop = self.day()["laptop"]
        self.assertEqual({"app": 60, "sleep": 150}, laptop["totals"])
        self.assertEqual([[T0 + 240, "shutdown"]], laptop["marks"])
        now = time.time()
        self.stored([ev("app", now - 60, now, app="game.exe"), ev("sleep", now + 30, now + 590)], now)
        doing = {d["device"]: d["now"] for d in self.get("/api/devices")["devices"]}["laptop"]
        self.assertEqual("sleep", doing["type"])
        self.assertLessEqual(doing["until"], now + 180)

    def test_first_and_last_are_when_someone_was_there(self):
        # A night asleep made the day start at midnight.
        self.post([*(ev("sleep", T0 + h * 3600, T0 + (h + 1) * 3600) for h in range(-1, 8)),
                   ev("app", T0 + 8 * 3600, T0 + 9 * 3600, app="code"),
                   ev("idle", T0 + 9 * 3600, T0 + 10 * 3600)])
        laptop = self.day()["laptop"]
        self.assertEqual((T0 + 8 * 3600, T0 + 9 * 3600), (laptop["first"], laptop["last"]))
        self.assertEqual(8 * 3600, laptop["totals"]["sleep"])

    def test_sittings_are_counted_and_the_longest_is_named(self):
        # A game from 10:00 to 11:30 with a three-minute break in it is one sitting; the hour
        # locked after it ends that one, and twenty minutes of pages at noon are a second.
        ten = T0 + 10 * 3600
        self.post([*(ev("app", ten + i * 60, ten + (i + 1) * 60, app="game.exe") for i in range(50)),
                   ev("idle", ten + 3000, ten + 3180),
                   *(ev("app", ten + 3180 + i * 60, ten + 3180 + (i + 1) * 60, app="game.exe") for i in range(37)),
                   ev("locked", ten + 5400, ten + 7200),
                   ev("web", ten + 7200, ten + 8400, domain="video.example")])
        laptop = self.day()["laptop"]
        self.assertEqual(2, laptop["sittings"])
        self.assertEqual([ten, ten + 5400], laptop["longest"])
        # A break of five minutes or more ends a sitting, and the figures come without the timeline too.
        self.post([ev("app", ten + 8700, ten + 9000, app="game.exe")])
        laptop = self.day(extra="&timeline=0")["laptop"]
        self.assertEqual((3, [ten, ten + 5400]), (laptop["sittings"], laptop["longest"]))

    def test_a_day_with_no_one_at_it_has_no_sitting(self):
        self.post([ev("idle", T0, T0 + 600)])
        laptop = self.day()["laptop"]
        self.assertEqual((0, None), (laptop["sittings"], laptop["longest"]))

    def test_a_day_is_the_range_the_viewer_sends(self):
        # The viewer's own midnights: an evening running past one is split between the two days.
        self.post([ev("app", T0 - 1800, T0 + 1800, app="code")])
        self.assertEqual(1800, self.day(T0 - 86400, T0)["laptop"]["active"])
        after = self.day(T0, T0 + 86400)["laptop"]
        self.assertEqual((1800, T0), (after["active"], after["segments"][0][0]))

    def test_a_type_this_server_doesnt_know_is_shown_as_itself(self):
        self.post([ev("screensaver", T0, T0 + 300), ev("app", T0 + 300, T0 + 400, app="code")])
        laptop = self.day()["laptop"]
        self.assertEqual(300, laptop["totals"]["screensaver"])
        self.assertEqual(100, laptop["active"])

    def test_the_figures_can_come_without_the_timeline(self):
        self.post([ev("app", T0, T0 + 60, app="code")])
        laptop = self.day(extra="&timeline=0")["laptop"]
        self.assertNotIn("segments", laptop)
        self.assertEqual(60, laptop["active"])

    def test_the_week_is_each_day_by_device(self):
        for d in range(3):
            self.post([ev("app", T0 + d * 86400 + 3600, T0 + d * 86400 + 3600 + 600 * (d + 1), app="code")])
        self.post([ev("app", T0 + 86400 + 100, T0 + 86400 + 200, app="game.exe")], token=self.pc_token)
        bounds = ",".join(str(T0 + i * 86400) for i in range(4))
        days = self.get(f"/api/days?bounds={bounds}")["days"]
        self.assertEqual([600, 1200, 1800], [d["devices"]["laptop"]["active"] for d in days])
        self.assertEqual([{}, {"active": 100}, {}], [{k: v for k, v in d["devices"].get("pc", {}).items() if k == "active"} for d in days])
        self.assertEqual([["code", 600, None]], days[0]["devices"]["laptop"]["apps"])
        for bad in ("", "1", "a,b", f"{T0},{T0}", f"{T0 + 10},{T0}", f"{T0},{T0 + 63 * 86400}",
                    ",".join(str(T0 + i) for i in range(srv.MAX_DAYS + 2))):
            self.assertEqual(400, self.call("GET", f"/api/days?bounds={bad}")[0], bad)

    def test_an_hour_on_two_devices_at_once_is_one_hour(self):
        self.post([ev("app", T0 + 3600, T0 + 7200, app="code"), ev("idle", T0 + 7200, T0 + 9000), ev("app", T0 + 9000, T0 + 9600, app="code")])
        self.post([ev("app", T0 + 5400, T0 + 8100, app="game.exe")], token=self.pc_token)  # half of it beside the laptop, and past it
        doc = self.get(f"/api/day?since={T0}&until={T0 + 86400}")
        self.assertEqual({"laptop": 4200, "pc": 2700}, {d["device"]: d["active"] for d in doc["devices"]})
        self.assertEqual(4500 + 600, doc["active"])
        self.assertEqual(2700, self.get(f"/api/day?since={T0}&until={T0 + 86400}&device=pc&timeline=0")["active"])
        self.assertEqual(0, self.get(f"/api/day?since={T0 - 86400}&until={T0}")["active"])

    def test_the_weeks_days_count_shared_time_once_on_either_side_of_midnight(self):
        # The viewer's days: the second here is the 25 hours of one on which the clocks go back.
        bounds = [T0, T0 + 86400, T0 + 86400 + 25 * 3600, T0 + 3 * 86400 + 3600]
        midnight = bounds[1]
        self.post([ev("app", midnight - 1200, midnight + 1800, app="code"), ev("app", bounds[2] - 3600, bounds[2] - 1800, app="code")])
        self.post([ev("app", midnight - 600, midnight + 2400, app="game.exe"), ev("app", bounds[2] - 2700, bounds[2] + 300, app="game.exe")],
                  token=self.pc_token)
        days = self.get("/api/days?bounds=" + ",".join(map(str, bounds)))["days"]
        self.assertEqual([1200, 2400 + 3600, 300], [d["active"] for d in days])
        self.assertEqual([1200 + 600, 3600 + 2400 + 2700, 300], [sum(d["active"] for d in day["devices"].values()) for day in days])
        self.assertEqual(sum(d["active"] for d in days), self.get(f"/api/day?since={bounds[0]}&until={bounds[-1]}&timeline=0")["active"])

    def test_a_row_opens_to_its_titles_or_pages(self):
        self.post([ev("app", T0, T0 + 600, app="code", title="a.py"), ev("app", T0 + 600, T0 + 700, app="code", title="b.py"),
                   ev("app", T0 + 700, T0 + 800, app="code", title="a.py"),
                   ev("web", T0, T0 + 120, domain="docs.example", title="Intro", url="https://docs.example/intro"),
                   ev("web", T0 + 120, T0 + 150, domain="docs.example", title="Intro", url="https://docs.example/intro?x=2")])
        self.post([ev("app", T0, T0 + 50, app="code", title="c.py")], token=self.pc_token)
        span = f"since={T0}&until={T0 + 86400}"
        got = self.get(f"/api/detail?{span}&app=code&device=laptop")
        self.assertEqual((800, [["a.py", "", 700], ["b.py", "", 100]]), (got["total"], got["rows"]))
        self.assertEqual(850, self.get(f"/api/detail?{span}&app=code")["total"])
        got = self.get(f"/api/detail?{span}&site=docs.example")
        self.assertEqual([["Intro", "https://docs.example/intro", 150]], got["rows"])
        self.assertEqual(400, self.call("GET", f"/api/detail?{span}")[0])

    def test_a_private_tabs_time_is_the_site_private(self):
        # The agent sends a private window's tab with no address and the title Private.
        self.post([ev("app", T0, T0 + 300, app="firefox", title="Private"),
                   ev("web", T0, T0 + 200, title="Private"), ev("web", T0 + 200, T0 + 300, title="")])
        laptop = self.day()["laptop"]
        self.assertEqual([["Private", 200, None], ["?", 100, None]], laptop["sites"])
        self.assertEqual([[T0, T0 + 200, "Private", None], [T0 + 200, T0 + 300, "?", None]], laptop["web"])

    def test_now_is_what_each_device_last_said(self):
        now = time.time()
        self.post([ev("app", now - 120, now - 60, app="zen"), ev("web", now - 120, now - 60, domain="news.example", title="News"),
                   ev("app", now - 60, now - 5, app="code", title="main.py")])
        self.post([ev("app", now - 900, now - 600, app="game.exe"), ev("idle", now - 600, now - 30)], token=self.pc_token)
        got = {d["device"]: d["now"] for d in self.get("/api/devices")["devices"]}
        # The browser's last page stays its newest page long after another app is in front.
        self.assertEqual(("app", "code", "main.py", None), (got["laptop"]["type"], got["laptop"]["app"], got["laptop"]["title"],
                                                             got["laptop"].get("domain")))
        self.assertEqual("idle", got["pc"]["type"])
        self.post([ev("app", now - 5, now, app="zen"), ev("web", now - 5, now, domain="mail.example", title="Inbox")])
        got = {d["device"]: d["now"] for d in self.get("/api/devices")["devices"]}
        self.assertEqual(("zen", "mail.example", "Inbox"), (got["laptop"]["app"], got["laptop"]["domain"], got["laptop"]["page"]))

    def test_a_long_poll_answers_when_an_agent_posts(self):
        seq = self.get("/api/devices")["seq"]
        self.assertEqual(seq, self.get(f"/api/changes?seq={seq}&wait=0.2")["seq"])
        got = []
        waiter = threading.Thread(target=lambda: got.append(self.get(f"/api/changes?seq={seq}&wait=20")))
        start = time.monotonic()
        waiter.start()
        time.sleep(0.3)
        self.post([])
        waiter.join(10)
        self.assertLess(time.monotonic() - start, 5)
        self.assertNotEqual(seq, got[0]["seq"])
        self.assertEqual(got[0]["seq"], self.get(f"/api/changes?seq={seq}&wait=20")["seq"])  # already moved: at once
        self.assertEqual(400, self.call("GET", "/api/changes?seq=x")[0])

    def test_a_long_poll_whose_caller_left_ends(self):
        # A proxy closes this side when the page's request times out; the thread mustn't wait on.
        seq = self.get("/api/devices")["seq"]
        real, ended = self.app.changes.wait, []
        with unittest.mock.patch.object(self.app.changes, "wait",
                                        lambda *a: ended.append(real(*a)) or ended[-1]):
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                s.sendall(f"GET /api/changes?seq={seq}&wait=30 HTTP/1.1\r\nAuthorization: {basic('alex', RIGHT)}\r\n\r\n".encode())
                time.sleep(0.3)
            for _ in range(50):
                if ended:
                    break
                time.sleep(0.1)
        self.assertEqual([None], ended)  # well before its 30 s, and unanswered


class GapTest(HubTest):
    """What the parent sees when a device stopped recording, went quiet, or says something is off."""

    def day(self, since=T0, until=T0 + 86400, device="laptop"):
        doc = self.get(f"/api/day?since={since}&until={until}")
        return {d["device"]: d for d in doc["devices"]}[device]

    def stored(self, events, at, device="laptop", os_name="windows", version=None):
        self.app.store.insert(device, os_name, [srv.clean_event(e, at) for e in events], at, version)

    def device(self, name="laptop"):
        return {d["device"]: d for d in self.get("/api/devices")["devices"]}[name]

    def coverage(self, days=2, start=T0):
        bounds = ",".join(str(start + i * 86400) for i in range(days + 1))
        return {d["device"]: d["days"] for d in self.get(f"/api/coverage?bounds={bounds}")["devices"]}

    def test_coverage_says_how_much_of_each_day_was_recorded(self):
        # Day one: an hour of the game, then the agent stopped for half an hour, then a gap of 20
        # minutes nobody explains, then an hour locked and shut down. Day two: off all day.
        self.post([ev("app", T0, T0 + 3600, app="game.exe"), ev("idle", T0 + 3000, T0 + 3600),
                   ev("stopped", T0 + 3600, T0 + 5400, app="agent", title="paused"),
                   ev("app", T0 + 6600, T0 + 7200, app="game.exe"), ev("locked", T0 + 7200, T0 + 10800),
                   ev("shutdown", T0 + 10800)])
        self.post([ev("app", T0, T0 + 600, app="chrome.exe")], token=self.pc_token, os_name="windows")
        laptop = self.coverage()["laptop"]
        self.assertEqual([{"length": 86400, "recorded": 3600 + 600 + 3600, "stopped": 1800, "nodata": 1200},
                          {"length": 86400, "recorded": 0, "stopped": 0, "nodata": 0}], laptop)
        self.assertEqual(600, self.coverage()["pc"][0]["recorded"])
        self.assertEqual(["pc"], [d["device"] for d in self.get(f"/api/coverage?bounds={T0},{T0 + 86400}&device=pc")["devices"]])
        # A day still going counts only up to now.
        now = time.time()
        today = self.coverage(1, now - 3600)["laptop"][0]
        self.assertAlmostEqual(3600, today["length"], delta=5)
        for bad in ("", "1", f"{T0},{T0}", ",".join(str(T0 + i) for i in range(srv.MAX_DAYS + 2))):
            self.assertEqual(400, self.call("GET", f"/api/coverage?bounds={bad}")[0], bad)
        self.assertEqual(401, self.call("GET", f"/api/coverage?bounds={T0},{T0 + 1}", auth=None)[0])

    def test_coverage_matches_the_day_view(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("app", T0 + 1800, T0 + 2400, app="code"),
                   ev("web", T0 + 1800, T0 + 2000, domain="docs.example"), ev("shutdown", T0 + 2400)])
        day = self.day()
        cover = self.coverage(1)["laptop"][0]
        self.assertEqual((day["nodata"], 1200), (cover["nodata"], cover["recorded"]))

    def test_a_stopped_stretch_is_not_recording_and_never_erases_activity(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("stopped", T0 + 300, T0 + 1800, app="agent", title="ended"),
                   ev("shutdown", T0 + 1800)])
        laptop = self.day()
        self.assertEqual(600, laptop["active"])
        self.assertEqual(1200, laptop["totals"]["stopped"])
        self.assertIn([T0 + 600, T0 + 1800, "stopped", "ended", None], laptop["segments"])
        self.assertEqual([], laptop["gaps"])

    def test_unaccounted_time_inside_a_day_is_no_data(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("app", T0 + 1800, T0 + 2400, app="code"),
                   ev("shutdown", T0 + 2400)])
        laptop = self.day(T0 - 3600)
        self.assertEqual([[T0 + 600, T0 + 1800]], laptop["gaps"])  # not the hour before its first event
        self.assertEqual(1200, laptop["nodata"])

    def test_a_few_minutes_without_events_are_not_no_data(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("app", T0 + 800, T0 + 900, app="code"), ev("shutdown", T0 + 900)])
        self.assertEqual([], self.day()["gaps"])

    def test_time_after_a_shutdown_is_not_no_data_but_after_a_stop_by_hand_it_is(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("shutdown", T0 + 600),
                   ev("boot", T0 + 7200), ev("app", T0 + 7200, T0 + 7800, app="code"),
                   ev("shutdown", T0 + 7800, title="stopped"), ev("app", T0 + 9000, T0 + 9600, app="code"),
                   ev("shutdown", T0 + 9600)])
        self.assertEqual([[T0 + 7800, T0 + 9000]], self.day()["gaps"])

    def test_a_shutdown_said_a_few_seconds_after_the_last_stretch_still_counts(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("shutdown", T0 + 630, title="system"),
                   ev("boot", T0 + 7200), ev("app", T0 + 7200, T0 + 7800, app="code"), ev("shutdown", T0 + 7805)])
        self.assertEqual([], self.day()["gaps"])

    def test_the_gap_from_midnight_depends_on_what_came_before(self):
        self.post([ev("app", T0 - 600, T0 - 300, app="code"), ev("shutdown", T0 - 300),
                   ev("app", T0 + 3600, T0 + 4200, app="code"), ev("shutdown", T0 + 4200)])
        self.assertEqual([], self.day()["gaps"])
        self.post([ev("app", T0 + 86400 - 600, T0 + 86400 - 300, app="code"),
                   ev("app", T0 + 86400 + 3600, T0 + 86400 + 4200, app="code"), ev("shutdown", T0 + 86400 + 4200)])
        self.assertEqual([[T0 + 86400, T0 + 86400 + 3600]], self.day(T0 + 86400, T0 + 2 * 86400)["gaps"])

    def test_a_device_not_heard_from_says_since_when_and_its_day_ends_in_no_data(self):
        now = time.time()
        self.stored([ev("app", now - 4000, now - 3600, app="game.exe")], now - 3600)
        silent = self.device()["silent"]
        self.assertAlmostEqual(now - 3600, silent["since"], delta=2)
        gaps = self.day(now - 7200, now + 600)["gaps"]
        self.assertEqual(1, len(gaps))
        self.assertAlmostEqual(now - 3600, gaps[0][0], delta=2)
        self.assertAlmostEqual(time.time(), gaps[0][1], delta=5)

    def test_a_device_heard_from_lately_or_asleep_or_locked_is_not_silent(self):
        now = time.time()
        self.stored([ev("app", now - 400, now - 300, app="code")], now - 300)
        self.assertIsNone(self.device()["silent"])
        self.assertEqual([], self.day(now - 3600, now + 600)["gaps"])
        # The words that explain a desktop's quiet: going to sleep (a point said just before) and a
        # shutdown. A sleep stretch ending at a wake, or a locked minute, says it was there after.
        cases = (("asleep", ev("sleep", now - 3700, now - 3700), False), ("off", ev("shutdown", now - 3700), False),
                 ("stopped", ev("shutdown", now - 3700, title="stopped"), True),
                 ("woke", ev("sleep", now - 7200, now - 3700), True), ("locked", ev("locked", now - 3760, now - 3700), True))
        for name, last, silent in cases:
            self.stored([ev("app", now - 4000, now - 3760, app="code"), last], now - 3600, device=name)
            self.assertEqual(silent, self.device(name)["silent"] is not None, name)

    def test_idle_minutes_after_the_word_it_was_going_to_sleep_are_not_silence(self):
        # A Modern Standby laptop says it sleeps when its screen goes off, then may post idle
        # minutes before Windows pauses its agent; that must not read as "not heard from".
        now = time.time()
        self.stored([ev("app", now - 4000, now - 3700, app="code"), ev("sleep", now - 3700, now - 3700),
                     ev("idle", now - 3700, now - 3640), ev("idle", now - 3640, now - 3580)], now - 3580)
        self.assertIsNone(self.device()["silent"])
        # Without that word, idle minutes then silence are still silence.
        self.stored([ev("app", now - 4000, now - 3700, app="code"), ev("idle", now - 3700, now - 3640)],
                    now - 3640, device="quiet")
        self.assertIsNotNone(self.device("quiet")["silent"])

    def test_locked_minutes_after_the_word_it_was_going_to_sleep_are_not_silence(self):
        # Win+L, the display times out a minute later (the agent's sleep point), locked minutes
        # follow, then the laptop suspends with no second point. A Modern Standby laptop locks when
        # its screen goes off and posts locked minutes until Windows pauses its agent. Both showed
        # "Not heard from" and No data all night.
        now = time.time()
        lock = now - 4000
        locked = [ev("locked", lock + i * 60, lock + (i + 1) * 60) for i in range(10)]
        self.stored([ev("app", lock - 300, lock, app="code"), *locked, ev("sleep", lock + 60, lock + 60)], lock + 600)
        self.assertIsNone(self.device()["silent"])
        night = T0 + 22 * 3600
        self.stored([ev("app", night - 600, night, app="game.exe"), ev("sleep", night + 60, night + 60),
                     *(ev("locked", night + i * 60, night + (i + 1) * 60) for i in range(10))], night + 600)
        self.assertEqual([], self.day()["gaps"])
        self.assertEqual([], self.day(T0 + 86400, T0 + 2 * 86400)["gaps"])
        # Without that word, locked minutes then silence are still silence.
        self.stored([ev("app", lock - 300, lock, app="code"), *(ev("locked", e["ts_start"], e["ts_end"]) for e in locked)],
                    lock + 600, device="quiet")
        self.assertIsNotNone(self.device("quiet")["silent"])
        self.stored([ev("app", night - 600, night, app="game.exe"),
                     *(ev("locked", night + i * 60, night + (i + 1) * 60) for i in range(10))], night + 600, device="quiet")
        self.assertEqual([[night + 600, T0 + 86400]], self.day(device="quiet")["gaps"])

    def test_a_wake_takes_back_the_word_it_was_going_to_sleep(self):
        # The display goes off (the agent's sleep point), the child moves the mouse (the display
        # comes on: a wake point) and ends the agent in Task Manager. The sleep point was the newest
        # word, so the laptop looked asleep: no "Not heard from", no No data.
        now = time.time()
        self.stored([ev("app", now - 4000, now - 3700, app="code"), ev("sleep", now - 3700, now - 3700),
                     ev("idle", now - 3700, now - 3640), ev("wake", now - 3640), ev("idle", now - 3640, now - 3600)], now - 3600)
        self.assertIsNotNone(self.device()["silent"])
        night = T0 + 22 * 3600
        self.stored([ev("app", night - 600, night - 60, app="game.exe"), ev("sleep", night - 60, night - 60),
                     ev("wake", night - 20), ev("app", night - 20, night, app="Taskmgr.exe")], night + 5)
        day = self.day()
        self.assertEqual([[night, T0 + 86400]], day["gaps"])
        self.assertEqual([], [m for m in day["marks"] if m[1] == "wake"])  # never drawn
        self.assertNotIn("wake", day["totals"])
        # Asleep, then woken with nothing more: asleep up to the wake, No data after it.
        self.stored([ev("app", night - 600, night, app="game.exe"), ev("sleep", night, night), ev("wake", night + 3600)],
                    night + 3600, device="pc")
        self.assertEqual([[night + 3600, T0 + 86400]], self.day(device="pc")["gaps"])
        # A wake with a length is still a point: it counts no time.
        self.post([ev("wake", T0, T0 + 600)])
        self.assertNotIn("wake", self.day()["totals"])

    def test_a_sign_out_explains_no_quiet_but_a_boot_after_it_does(self):
        # The child disables the agent's logon task, signs out and back in: the agent's last word
        # is a shutdown titled "logoff", and it doesn't start again. That quiet isn't expected.
        now = time.time()
        self.stored([ev("app", now - 4000, now - 3700, app="code"), ev("shutdown", now - 3700, title="logoff")], now - 3700)
        self.assertIsNotNone(self.device()["silent"])
        self.stored([ev("app", T0, T0 + 600, app="code"), ev("shutdown", T0 + 600, title="logoff"),
                     ev("app", T0 + 7200, T0 + 7800, app="code"), ev("shutdown", T0 + 7800)], T0 + 7800)
        self.assertEqual([[T0 + 600, T0 + 7200]], self.day()["gaps"])
        # Signed out, then the machine was shut down from the sign-in screen and started again:
        # off up to the boot, as after any gap with a boot in it.
        self.stored([ev("app", T0, T0 + 600, app="code"), ev("shutdown", T0 + 600, title="logoff"), ev("boot", T0 + 7000),
                     ev("app", T0 + 7200, T0 + 7800, app="code"), ev("shutdown", T0 + 7800)], T0 + 7800, device="pc")
        self.assertEqual([], self.day(device="pc")["gaps"])
        # A shutdown said "system" or, by an older agent, nothing, still explains the quiet; any
        # other reason doesn't.
        for title, silent in (("system", False), (None, False), ("logoff", True), ("something new", True)):
            name = f"t-{title}"
            self.stored([ev("app", now - 4000, now - 3700, app="code"),
                         ev("shutdown", now - 3700, **({"title": title} if title else {}))], now - 3700, device=name)
            self.assertEqual(silent, self.device(name)["silent"] is not None, title)
        # The machine started again after a shutdown, and its agent said nothing more: it is on.
        self.stored([ev("app", now - 9000, now - 8700, app="code"), ev("shutdown", now - 8700, title="system"),
                     ev("boot", now - 4000)], now - 3900, device="booted")
        self.assertIsNotNone(self.device("booted")["silent"])

    def test_a_day_ending_after_the_word_it_went_to_sleep_has_no_no_data(self):
        # The laptop says it is going to sleep at 22:00 and posts the sleep itself only when it
        # wakes. Each morning, before it woke, the evening before showed "No data 2h".
        night = T0 + 22 * 3600
        self.stored([ev("app", night - 600, night, app="game.exe"), ev("sleep", night, night)], night + 5)
        self.assertEqual([], self.day()["gaps"])
        # Idle minutes a Modern Standby laptop posts after that word don't undo it, today or tomorrow.
        self.stored([ev("idle", night, night + 60), ev("idle", night + 60, night + 120)], night + 120)
        self.assertEqual([], self.day()["gaps"])
        self.assertEqual([], self.day(T0 + 86400, T0 + 2 * 86400)["gaps"])
        # Without that word the same evening is missing.
        self.stored([ev("app", night - 600, night, app="game.exe")], night + 5, device="pc")
        self.assertEqual([[night, T0 + 86400]], self.day(device="pc")["gaps"])

    def test_a_word_that_came_after_what_followed_it_doesnt_explain_the_gap(self):
        # The agent was ended at 1 h and started again at 2 h, and the hour between showed No data.
        # Days later a script with the device's token posted a sleep point, or a boot, at its start:
        # the hour was then asleep, or off. An agent's own word reaches the hub no later than what
        # it sent after it (its spool sends the oldest first), so a word that came later is made up.
        later = T0 + 3 * 86400
        for name, word in (("laptop", ev("sleep", T0 + 3630, T0 + 3630)), ("pc", ev("boot", T0 + 7100)),
                           ("tablet", ev("shutdown", T0 + 3630, title="system"))):
            self.stored([ev("app", T0 + 3000, T0 + 3600, app="game.exe")], T0 + 3600, device=name)
            self.stored([ev("app", T0 + 7200, T0 + 7800, app="game.exe"), ev("shutdown", T0 + 7800)], T0 + 7800, device=name)
            self.stored([word], later, device=name)
            self.assertEqual([[T0 + 3600, T0 + 7200]], self.day(device=name)["gaps"], name)
        # Nor after midnight, from the word the day before.
        night = T0 + 86400 - 600
        self.stored([ev("app", night - 600, night, app="game.exe")], night, device="old")
        self.stored([ev("app", T0 + 86400 + 3600, T0 + 86400 + 4200, app="game.exe"), ev("shutdown", T0 + 86400 + 4200)],
                    T0 + 86400 + 4200, device="old")
        self.stored([ev("sleep", night + 30, night + 30)], later, device="old")
        self.assertEqual([[night, T0 + 86400]], self.day(device="old")["gaps"])
        self.assertEqual([[T0 + 86400, T0 + 86400 + 3600]], self.day(T0 + 86400, T0 + 2 * 86400, device="old")["gaps"])
        # A word kept in the spool while the hub was out of reach comes with what follows it, or
        # before: it still counts.
        self.stored([ev("app", T0 + 3000, T0 + 3600, app="game.exe")], T0 + 3600, device="away")
        self.stored([ev("sleep", T0 + 3630, T0 + 3630), ev("boot", T0 + 7100), ev("app", T0 + 7200, T0 + 7800, app="game.exe"),
                     ev("shutdown", T0 + 7800)], T0 + 7800, device="away")
        self.assertEqual([], self.day(device="away")["gaps"])

    def test_a_gap_with_a_boot_in_it_was_the_device_off_up_to_the_boot(self):
        # The battery ran out at T0 + 600 with no shutdown said; the machine started again at 2 h.
        self.stored([ev("app", T0, T0 + 600, app="code"), ev("boot", T0 + 7200),
                     ev("app", T0 + 7260, T0 + 7800, app="code"), ev("shutdown", T0 + 7800)], T0 + 7800)
        self.assertEqual([], self.day()["gaps"])
        # Ten minutes from the boot to the first word is the device on and saying nothing.
        self.stored([ev("app", T0, T0 + 600, app="code"), ev("boot", T0 + 7200),
                     ev("app", T0 + 7800, T0 + 8400, app="code"), ev("shutdown", T0 + 8400)], T0 + 8400, device="pc")
        self.assertEqual([[T0 + 7200, T0 + 7800]], self.day(device="pc")["gaps"])

    def test_nothing_is_missing_from_before_a_device_was_first_heard_from(self):
        # The PC started at 7:00 and xrnmoni was put on it at 9:00. Its agent says when the PC
        # started, and those two hours, before there was anything to record them, showed as No data;
        # a PC left on for four days showed 16 hours of it on each.
        nine = T0 + 9 * 3600
        for name, boot in (("laptop", nine - 7200), ("pc", nine - 4 * 86400)):
            self.stored([ev("boot", boot), ev("app", nine, nine + 600, app="game.exe"), ev("shutdown", nine + 600, title="system")],
                        nine + 600, device=name)
            for back in range(5):
                since = T0 - back * 86400
                self.assertEqual([], self.day(since, since + 86400, device=name)["gaps"], (name, back))
        # The next morning the same quiet after a start is.
        self.stored([ev("boot", nine + 79200), ev("app", nine + 86400, nine + 87000, app="game.exe"),
                     ev("shutdown", nine + 87000, title="system")], nine + 87000)
        self.assertEqual([[nine + 79200, nine + 86400]], self.day(T0 + 86400, T0 + 2 * 86400)["gaps"])

    def test_a_phone_asleep_overnight_is_neither_no_data_nor_silent(self):
        # Android holds a phone's posts back while its screen is off: its last word is a stretch
        # asleep, and nothing more comes until morning.
        night = T0 + 22 * 3600
        self.stored([ev("app", night - 600, night, app="com.example.game"),
                     ev("sleep", night, night + 60), ev("sleep", night + 60, night + 120)], night + 120,
                    device="phone", os_name="android")
        self.assertEqual([], self.day(device="phone")["gaps"])
        now = time.time()
        self.stored([ev("app", now - 4 * 3600, now - 4 * 3600 + 60, app="com.example.game"),
                     ev("locked", now - 4 * 3600 + 60, now - 4 * 3600 + 120)], now - 4 * 3600 + 120,
                    device="tablet", os_name="android")
        self.assertIsNone(self.device("tablet")["silent"])

    def test_a_second_of_a_phones_sleep_says_as_much_as_a_minute_of_it(self):
        # The phone sends its sleep's first second within seconds of the screen going off, and is then
        # let go; until 0.3.0 it was held awake until a whole minute of it was over. The rest comes
        # when the phone is next awake.
        now = time.time()
        for hours, silent in ((3, False), (12.1, True)):
            off = now - hours * 3600
            for name, word in (("second", 1), ("minute", 60)):
                name = f"{name}-{hours}"
                self.stored([ev("app", off - 600, off, app="com.example.game"), ev("sleep", off, off + word)], off + word + 6,
                            device=name, os_name="android")
                got = self.device(name)
                self.assertEqual(silent, got["silent"] is not None, name)
                if silent:
                    self.assertIsNone(got["rest"], name)
                else:
                    self.assertEqual("asleep", got["rest"]["type"], name)
                    self.assertAlmostEqual(off, got["rest"]["since"], delta=0.2, msg=name)
        night, woken = T0 + 22 * 3600, T0 + 86400 + 7 * 3600
        cuts = {"minute": [night + 60 * i for i in range(9 * 60 + 1)]}
        cuts["second"] = sorted([*cuts["minute"], night + 1])
        for name, at in cuts.items():
            phone = {"device": name, "os_name": "android"}
            sleep = [ev("sleep", a, b) for a, b in zip(at, at[1:])]
            self.stored([ev("app", night - 600, night, app="com.example.game"), sleep[0]], at[1] + 6, **phone)
            self.assertEqual([], self.day(device=name)["gaps"])
            self.stored([ev("wake", woken), *sleep[1:], ev("app", woken, woken + 300, app="com.example.chat")], woken + 302, **phone)
        for since in (T0, T0 + 86400):
            days = [self.day(since, since + 86400, device=name) for name in cuts]
            for key in ("active", "totals", "apps", "first", "last", "sittings", "longest", "segments", "gaps"):
                self.assertEqual(days[0][key], days[1][key], key)
        self.assertEqual(7 * 3600, days[1]["totals"]["sleep"])

    def test_a_device_whose_quiet_is_explained_says_since_when_it_is_off_or_asleep(self):
        now = time.time()
        on = [ev("app", now - 9000, now - 7200, app="game.exe")]
        cases = {"off": (on + [ev("shutdown", now - 7200, title="system")], "windows", ("off", now - 7200)),
                 "lid shut": (on + [ev("sleep", now - 7000, now - 7000), ev("idle", now - 7000, now - 6940)], "windows", ("asleep", now - 7000)),
                 # A phone's sleep comes in minutes, the lock screen among them: since it was put down.
                 "phone": ([ev("app", now - 9000, now - 7200, app="com.example.game"),
                            *(ev("locked" if i % 7 == 3 else "sleep", now - 7200 + i * 60, now - 7140 + i * 60) for i in range(20))],
                           "android", ("asleep", now - 7200)),
                 "in use": (on, "windows", None), "signed out": (on + [ev("shutdown", now - 7200, title="logoff")], "windows", None),
                 "started again": (on + [ev("shutdown", now - 7200, title="system"), ev("boot", now - 7000)], "windows", None)}
        for name, (events, os_name, rest) in cases.items():
            self.stored(events, now - 5900, device=name, os_name=os_name)
            got = self.device(name)["rest"]
            if rest is None:
                self.assertIsNone(got, name)
            else:
                self.assertEqual(rest[0], got["type"], name)
                self.assertAlmostEqual(rest[1], got["since"], delta=0.2, msg=name)
        # Past the time a sleep explains, it is silent instead.
        self.stored([ev("sleep", now - 50000, now - 49940)], now - 49940, device="gone", os_name="android")
        self.assertIsNone(self.device("gone")["rest"])
        self.assertIsNotNone(self.device("gone")["silent"])

    def test_a_phones_sleep_explains_half_a_day_and_no_more(self):
        # xrnmoni was uninstalled with the screen off: the phone's last word was a stretch asleep, and
        # nearly 59 hours later the card was still quiet and its days showed no No data.
        phone = {"device": "phone", "os_name": "android"}
        now = time.time()
        for hours, silent in ((11.9, False), (12.1, True), (58.7, True)):
            for kind in ("sleep", "locked"):
                name = f"{kind}-{hours}"
                at = now - hours * 3600
                self.stored([ev("app", at - 600, at - 60, app="com.example.game"), ev(kind, at - 60, at)], at, device=name, os_name="android")
                self.assertEqual(silent, self.device(name)["silent"] is not None, name)
        # Asleep from 21:00: a night, and No data from 9:00 until it is heard from again.
        night = T0 + 21 * 3600
        self.stored([ev("app", night - 600, night, app="com.example.game"), ev("sleep", night, night + 60)], night + 60, **phone)
        day = 86400
        self.assertEqual([], self.day(device="phone")["gaps"])
        self.assertEqual([[night + 60 + 12 * 3600, T0 + 2 * day]], self.day(T0 + day, T0 + 2 * day, device="phone")["gaps"])
        self.assertEqual([[T0 + 2 * day, T0 + 3 * day]], self.day(T0 + 2 * day, T0 + 3 * day, device="phone")["gaps"])
        # Inside one day too. A shutdown, or a boot after it (the battery ran out), explains any length.
        self.stored([ev("sleep", T0, T0 + 60), ev("app", T0 + 50000, T0 + 50060, app="com.example.game"),
                     ev("shutdown", T0 + 50060, title="system")], T0 + 50060, device="tablet", os_name="android")
        self.assertEqual([[T0 + 60 + 12 * 3600, T0 + 50000]], self.day(device="tablet")["gaps"])
        self.stored([ev("sleep", T0, T0 + 60), ev("boot", T0 + 49900), ev("app", T0 + 50000, T0 + 50060, app="com.example.game"),
                     ev("shutdown", T0 + 50060, title="system")], T0 + 50060, device="flat", os_name="android")
        self.assertEqual([], self.day(device="flat")["gaps"])
        self.assertEqual([], self.day(T0 + day, T0 + 2 * day, device="flat")["gaps"])

    def test_a_phone_that_cant_read_its_history_isnt_excused_by_its_last_stretch(self):
        # Usage access turned off: the phone reads nothing more of what it does, so it posts nothing
        # more, and its last word was a stretch locked or asleep. 46 minutes on, the card showed no
        # "Not heard from", and the timeline no No data.
        now = time.time()
        phone = {"device": "phone", "os_name": "android"}
        self.stored([ev("app", now - 4000, now - 3700, app="com.example.game"), ev("locked", now - 3700, now - 3640),
                     ev("status", now - 3640, app="usage access", title="off")], now - 3640, **phone)
        self.assertIsNotNone(self.device("phone")["silent"])
        gaps = self.day(now - 7200, now + 600, device="phone")["gaps"]
        self.assertEqual(1, len(gaps))
        self.assertAlmostEqual(now - 3640, gaps[0][0], delta=1)
        # Before it went off, the same stretch still explained the night.
        night = T0 + 22 * 3600
        self.stored([ev("app", night - 600, night, app="com.example.game"), ev("sleep", night, night + 60)], night + 60, **phone)
        self.assertEqual([], self.day(device="phone")["gaps"])
        # Back on: the stretch asleep or locked explains the quiet again.
        self.stored([ev("status", now - 3630, app="usage access", title="ok")], now - 3630, **phone)
        self.assertIsNone(self.device("phone")["silent"])
        # A wake from the phone (its screen came on) takes back its stretch asleep.
        self.stored([ev("app", now - 4000, now - 3700, app="com.example.game"), ev("sleep", now - 3700, now - 3640),
                     ev("wake", now - 3640)], now - 3640, device="tablet", os_name="android")
        self.assertIsNotNone(self.device("tablet")["silent"])

    def test_a_phone_is_given_longer(self):
        now = time.time()
        self.stored([ev("app", now - 1500, now - 1200, app="com.example.game")], now - 1200, device="phone", os_name="android")
        self.assertIsNone(self.device("phone")["silent"])
        self.stored([ev("app", now - 4000, now - 3600, app="com.example.game")], now - 3600, device="tablet", os_name="android")
        self.assertIsNotNone(self.device("tablet")["silent"])

    def test_each_parts_newest_status_is_kept_and_none_is_a_mark(self):
        self.post([ev("status", T0 + 100, app="extension", title="no posts"),
                   ev("status", T0 + 50, app="usage access", title="off"), ev("app", T0, T0 + 600, app="code")])
        self.post([ev("status", T0 + 200, app="extension", title="ok")])
        self.post([ev("status", T0 + 150, app="extension", title="no posts")])  # older, sent late
        statuses = {s["part"]: s["state"] for s in self.device()["statuses"]}
        self.assertEqual({"extension": "ok", "usage access": "off"}, statuses)
        self.assertEqual([], self.day()["marks"])
        again = srv.App(self.data, self.users)  # kept across a restart
        self.addCleanup(again.close)
        self.assertEqual({"extension", "usage access"}, {s["part"] for s in again.store.statuses("laptop")})

    def test_a_clock_change_is_a_mark_with_its_jump(self):
        self.post([ev("app", T0, T0 + 600, app="code"), ev("clock", T0 + 600, title="+2d 3h"), ev("boot", T0 + 10)])
        self.assertEqual([[T0 + 10, "boot"], [T0 + 600, "clock", "+2d 3h"]], self.day()["marks"])

    def test_events_refused_for_their_time_show_as_a_problem(self):
        # A clock set a day ahead: everything the agent sent was refused, each post was answered
        # 200 and moved "last heard", and the card showed an empty day with nothing amber.
        now = time.time()
        clock = lambda name="laptop": {s["part"]: s["state"] for s in self.device(name)["statuses"]}.get("clock")  # noqa: E731
        status, answer = self.post([ev("app", now + 86400, now + 86460, app="game.exe"), ev("status", now, app="bridge", title="ok")])
        self.assertEqual((200, 1, 1), (status, answer["inserted"], len(answer["rejected"])))
        self.assertEqual("ahead", clock())
        self.post([ev("status", now, app="bridge", title="ok")])  # a post with nothing refused...
        self.assertEqual("ahead", clock())
        self.post([])  # ...or nothing in it says nothing about the clock
        self.assertEqual("ahead", clock())
        self.post([ev("app", now - 60, now, app="game.exe")])  # taken again
        self.assertEqual("ok", clock())
        # A stretch longer than an hour is refused for its time too (a clock moved mid-stretch).
        self.post([ev("app", now - 7200, now, app="game.exe")], token=self.pc_token)
        self.assertEqual("ahead", clock("pc"))
        # A clock 5 minutes fast: what it sends is taken, but drawn only up to 3 minutes past when
        # it came, so the day showed nothing at all, and nothing said why.
        self.post([ev("app", now + 240, now + 300, app="game.exe")], token=self.app.tokens.add("fast"))
        self.assertEqual("ahead", clock("fast"))
        # Anything else wrong with an event isn't the clock.
        self.post([ev("app", "soon")], token=self.app.tokens.add("tablet"))
        self.assertIsNone(clock("tablet"))

    def test_each_device_keeps_the_version_it_last_sent(self):
        self.post([], version="1.2.0")
        self.assertEqual("1.2.0", self.device()["version"])
        self.post([])
        self.assertEqual("1.2.0", self.device()["version"])
        self.post([], version=["not", "text"])
        self.post([], version="9" * 100)
        self.assertEqual("9" * 40, self.device()["version"])
        self.assertIsNone(self.device("pc")["version"] if "pc" in [d["device"] for d in self.get("/api/devices")["devices"]] else None)


class CategoryTest(HubTest):
    def put_rules(self, rules, match):
        headers = {"If-Match": match} if match else {}
        return self.call("PUT", "/api/categories", {"rules": rules}, headers)

    def test_rules_need_the_version_they_replace(self):
        status, body, headers = self.call("GET", "/api/categories")
        self.assertEqual((200, {"version": 0, "rules": []}, '"0"'), (status, json.loads(body), headers["ETag"]))
        rule = [{"kind": "app", "pattern": "code", "category": "Work"}]
        self.assertEqual(428, self.put_rules(rule, None)[0])
        status, _, headers = self.put_rules(rule, '"0"')
        self.assertEqual((200, '"1"'), (status, headers["ETag"]))
        status, _, headers = self.put_rules([], '"0"')
        self.assertEqual((412, '"1"'), (status, headers["ETag"]))
        self.assertEqual(200, self.put_rules(rule * 2, "*")[0])
        self.assertEqual(304, self.call("GET", "/api/categories", headers={"If-None-Match": '"2"'})[0])

    def test_bad_rules_are_refused(self):
        for rules in ("x", [{"kind": "window", "pattern": "a", "category": "b"}], [{"kind": "app", "pattern": "", "category": "b"}],
                      [{"kind": "app", "pattern": "a", "category": "x" * 41}], [{"kind": "app", "pattern": "a", "category": "\x00"}],
                      [{"kind": "app", "pattern": "a", "category": "b"}] * (srv.MAX_RULES + 1)):
            self.assertEqual(400, self.put_rules(rules, "*")[0], str(rules)[:60])
        self.assertEqual({"version": 0, "rules": []}, self.get("/api/categories"))

    def test_rules_put_apps_and_sites_into_categories(self):
        self.put_rules([{"kind": "site", "pattern": "youtube.com", "category": "Video"},
                        {"kind": "app", "pattern": "*.exe", "category": "Windows"},
                        {"kind": "app", "pattern": "CODE", "category": "Work"},
                        {"kind": "app", "pattern": "zen", "category": "Browsing"}], "*")
        self.post([ev("app", T0, T0 + 100, app="code"), ev("app", T0 + 100, T0 + 400, app="zen"),
                   ev("web", T0 + 100, T0 + 300, domain="m.youtube.com"), ev("web", T0 + 300, T0 + 400, domain="notyoutube.com"),
                   ev("app", T0 + 400, T0 + 450, app="game.exe"), ev("app", T0 + 450, T0 + 460, app="other")])
        laptop = self.get(f"/api/day?since={T0}&until={T0 + 86400}")["devices"][0]
        # A page's category says more than the browser's.
        self.assertEqual([["Video", 200], ["Browsing", 100], ["Work", 100], ["Windows", 50], ["", 10]], laptop["categories"])
        self.assertEqual("Video", laptop["sites"][0][2])
        self.assertEqual([[200, "Video"]], [[s[1] - s[0], s[3]] for s in laptop["web"] if s[2] == "m.youtube.com"])
        got = self.get(f"/api/detail?since={T0}&until={T0 + 86400}&category=Video")
        self.assertEqual([["m.youtube.com", "site", 200]], got["rows"])
        got = self.get(f"/api/detail?since={T0}&until={T0 + 86400}&category=")
        self.assertEqual([["other", "app", 10]], got["rows"])

    def test_damaged_rules_are_never_answered_as_none(self):
        # Read as "no rules", the page would offer to save its empty list over them.
        self.put_rules([{"kind": "app", "pattern": "code", "category": "Work"}], "*")
        path = os.path.join(self.data, "categories.json")
        with open(path, "w") as f:
            f.write('{"version": 1, "rules": [{"ki')
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            self.assertEqual(503, self.call("GET", "/api/categories")[0])
            self.assertEqual(503, self.put_rules([], "*")[0])
            self.post([ev("app", T0, T0 + 60, app="code")])
            self.assertEqual(200, self.call("GET", f"/api/day?since={T0}&until={T0 + 86400}")[0])
        self.assertIn("can't be read", log.getvalue())
        with open(path) as f:
            self.assertEqual('{"version": 1, "rules": [{"ki', f.read())

    def test_a_category_on_two_devices_at_once_is_that_time_once(self):
        # Videos on the laptop from 0 to 60 minutes and on the phone from 30 to 90: an hour and a half
        # of the child's day. The target's bar, and the week's categories, had two hours.
        self.call("PUT", "/api/categories", {"rules": [{"kind": "app", "pattern": "vlc.exe", "category": "Video"},
                                                       {"kind": "site", "pattern": "video.example", "category": "Video"}]}, {"If-Match": "*"})
        self.post([ev("app", T0, T0 + 3600, app="vlc.exe"), ev("app", T0 + 7200, T0 + 7500, app="code")])
        self.post([ev("web", T0 + 1800, T0 + 5400, domain="video.example")], token=self.pc_token)
        day = self.get(f"/api/day?since={T0}&until={T0 + 86400}")
        self.assertEqual([["Video", 5400.0], ["", 300.0]], day["categories"])
        self.assertEqual([["Video", 3600.0]], [c for d in day["devices"] for c in d["categories"] if d["device"] == "pc"])
        self.assertEqual([["Video", 3600.0], ["", 300.0]], self.get(f"/api/day?since={T0}&until={T0 + 86400}&device=laptop")["categories"])
        days = self.get(f"/api/days?bounds={T0 - 86400},{T0},{T0 + 86400}")["days"]
        self.assertEqual([[], [["Video", 5400.0], ["", 300.0]]], [d["categories"] for d in days])


class TargetTest(HubTest):
    """The daily targets per category the owner agrees with the child: kept as the rules are."""
    viewers = ("guest",)

    def put_targets(self, targets, match="*", auth=("alex", RIGHT)):
        headers = {"If-Match": match} if match else {}
        return self.call("PUT", "/api/targets", {"targets": targets}, headers, auth=auth)

    def test_targets_need_the_version_they_replace(self):
        status, body, headers = self.call("GET", "/api/targets")
        self.assertEqual((200, {"version": 0, "targets": []}, '"0"'), (status, json.loads(body), headers["ETag"]))
        games = [{"category": " Games ", "seconds": 3600}, {"category": "Video", "seconds": 5400}]
        self.assertEqual(428, self.put_targets(games, None)[0])
        status, body, headers = self.put_targets(games, '"0"')
        self.assertEqual((200, '"1"'), (status, headers["ETag"]))
        kept = [{"category": "Games", "seconds": 3600}, {"category": "Video", "seconds": 5400}]
        self.assertEqual({"version": 1, "targets": kept}, json.loads(body))
        self.assertEqual((412, '"1"'), (lambda r: (r[0], r[2]["ETag"]))(self.put_targets([], '"0"')))
        self.assertEqual({"version": 1, "targets": kept}, self.get("/api/targets"))
        self.assertEqual(304, self.call("GET", "/api/targets", headers={"If-None-Match": '"1"'})[0])
        # The rules keep their own version.
        self.assertEqual(0, self.get("/api/categories")["version"])

    def test_a_monitor_sees_the_targets_but_only_the_owner_sets_them(self):
        self.put_targets([{"category": "Games", "seconds": 3600}])
        self.assertEqual(200, self.call("GET", "/api/targets", auth=("guest", GUEST))[0])
        self.assertEqual(403, self.put_targets([], auth=("guest", GUEST))[0])
        self.assertEqual(1, len(self.get("/api/targets")["targets"]))
        self.assertEqual(401, self.call("GET", "/api/targets", auth=None)[0])

    def test_bad_targets_are_refused(self):
        for targets in ("x", [{"seconds": 60}], [{"category": "", "seconds": 60}], [{"category": "x" * 41, "seconds": 60}],
                        [{"category": "Games"}], [{"category": "Games", "seconds": -1}],
                        [{"category": "Games", "seconds": 86401}], [{"category": "Games", "seconds": 60.5}],
                        [{"category": "Games", "seconds": True}], [{"category": "Games", "seconds": "60"}],
                        [{"category": "Games", "seconds": 60}, {"category": "Games ", "seconds": 120}],
                        [{"category": f"c{i}", "seconds": 60} for i in range(srv.MAX_TARGETS + 1)]):
            self.assertEqual(400, self.put_targets(targets)[0], str(targets)[:60])
        self.assertEqual({"version": 0, "targets": []}, self.get("/api/targets"))
        # Nothing at all is a target too: no games on a school day.
        self.assertEqual(200, self.put_targets([{"category": "Games", "seconds": 0}])[0])

    def test_school_days_and_the_weekend_have_targets_of_their_own(self):
        week = [{"category": "Games", "seconds": 1800, "weekend": 7200},
                {"category": "School", "seconds": None, "weekend": 0},
                {"category": "Video", "seconds": 5400, "weekend": None},
                {"category": "Social", "seconds": 600}]  # as the first targets were kept: every day
        self.assertEqual(200, self.put_targets(week)[0])
        self.assertEqual(week, self.get("/api/targets")["targets"])
        for bad in ({"category": "Games", "weekend": 60}, {"category": "Games", "seconds": None},
                    {"category": "Games", "seconds": None, "weekend": None}, {"category": "Games", "seconds": 60, "weekend": 86401},
                    {"category": "Games", "seconds": 60, "weekend": "1h"}):
            self.assertEqual(400, self.put_targets([bad])[0], bad)
        self.assertEqual(week, self.get("/api/targets")["targets"])

    def test_damaged_targets_are_never_answered_as_none(self):
        self.put_targets([{"category": "Games", "seconds": 3600}])
        path = os.path.join(self.data, "targets.json")
        with open(path, "w") as f:
            f.write('{"version": 1, "targets": [{"ca')
        with unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as log:
            status, body, _ = self.call("GET", "/api/targets")
            self.assertEqual((503, b"targets.json can't be read"), (status, body))
            self.assertEqual(503, self.put_targets([])[0])
            self.assertEqual(200, self.call("GET", "/api/categories")[0])
        self.assertIn("can't be read", log.getvalue())
        with open(path) as f:
            self.assertEqual('{"version": 1, "targets": [{"ca', f.read())


class ExportTest(HubTest):
    def test_the_range_comes_out_as_csv_in_the_viewers_zone(self):
        self.post([ev("app", T0, T0 + 60, app="code", title="=HYPERLINK(\"http://evil.example\")"),
                   ev("web", T0 + 60, T0 + 90, url="https://a.example/x", title="+1"), ev("boot", T0 - 10)])
        self.post([ev("app", T0, T0 + 30, app="game.exe")], token=self.pc_token)
        status, body, headers = self.call("GET", f"/api/export?since={T0 - 60}&until={T0 + 3600}&tz=Pacific/Auckland")
        self.assertEqual(200, status)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn('attachment; filename="xrnmoni-', headers["Content-Disposition"])
        rows = list(__import__("csv").reader(io.StringIO(body.decode())))
        self.assertEqual(["device", "type", "start", "end", "seconds", "app", "title", "domain", "url", "id"], rows[0])
        self.assertEqual(5, len(rows))
        code = next(r for r in rows if r[5] == "code")
        self.assertEqual(("laptop", "app", "60.0"), (code[0], code[1], code[4]))
        if code[2].endswith("+12:00") or code[2].endswith("+13:00"):  # Auckland's zone is known here
            self.assertEqual("2026-05-29T08:26:40+12:00", code[2])
        self.assertTrue(code[6].startswith("'="), code[6])  # a spreadsheet won't run it
        self.assertEqual("'+1", next(r for r in rows if r[1] == "web")[6])
        status, body, _ = self.call("GET", f"/api/export?since={T0 - 60}&until={T0 + 3600}&device=pc")
        self.assertEqual(2, len(body.decode().strip().splitlines()))
        self.assertEqual(400, self.call("GET", f"/api/export?since=0&until={401 * 86400}")[0])

    def test_a_long_export_comes_in_pages(self):
        with unittest.mock.patch.object(srv, "EXPORT_PAGE", 3):
            self.post([ev("app", T0 + i, T0 + i + 1, app=f"a{i}") for i in range(10)])
            _, body, _ = self.call("GET", f"/api/export?since={T0 - 1}&until={T0 + 3600}")
        apps = [r.split(",")[5] for r in body.decode().strip().splitlines()[1:]]
        self.assertEqual([f"a{i}" for i in range(10)], apps)


    def test_each_page_starts_where_the_last_ended(self):
        # The cursor wasn't a bound the index could use, so each page read the range from its start:
        # on a year of events the last page cost many times the first, with the store's lock held.
        self.post([ev("app", T0 + i, T0 + i + 1, app="code") for i in range(6000)])
        store, steps = self.app.store, [0]

        def counted(after):
            steps[0] = 0
            store.db.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1) or 0, 100)
            try:
                rows = store.page(["laptop"], T0 - 1, T0 + 86400, after, 500)
            finally:
                store.db.set_progress_handler(None, 0)
            return rows, steps[0]
        first, cost_first = counted((-math.inf, 0))
        last_start = (T0 + 5499, 10 ** 9)  # past every row that began then
        last, cost_last = counted(last_start)
        self.assertEqual(500, len(first))
        self.assertEqual(T0 + 5500, last[0][8])
        self.assertLess(cost_last, cost_first * 3)


class WebTest(HubTest):
    def page(self, path="/"):
        status, body, headers = self.call("GET", path, auth=None)
        self.assertEqual(200, status, path)
        return body.decode(), headers

    def test_the_page_works_under_any_prefix(self):
        # The page asked for /api/... from the root: behind a proxy publishing it under /xrnmoni
        # those went to whatever else the proxy serves at the root.
        for path in ("/", "/xrnmoni", "/xrnmoni/"):
            html, _ = self.page(path)
            self.assertIn('<base href="/xrnmoni/">', html)
        self.app.prefix = "/moni"
        self.app.pages.clear()
        self.assertIn('<base href="/moni/">', self.page("/moni/")[0])
        self.app.prefix = ""
        self.app.pages.clear()
        self.assertIn('<base href="/">', self.page("/")[0])

    def test_every_path_the_page_uses_is_relative(self):
        web = os.path.join(HERE, "web")
        for name in os.listdir(web):
            if name.endswith((".png", ".woff2")):
                continue
            with open(os.path.join(web, name), encoding="utf-8") as f:
                text = f.read().replace('<base href="/xrnmoni/">', "")
            for absolute in ('"/api', "'/api", "`/api", 'fetch("/', 'href="/', 'src="/', "url(/"):
                self.assertNotIn(absolute, text, name)
        self.assertEqual(200, self.call("GET", "/xrnmoni/app.js", auth=None)[0])

    def test_it_can_be_added_to_a_home_screen(self):
        # The guide for the other parent says "Add to Home Screen"; with no manifest or touch icon
        # a phone put a screenshot of the page there, and the CSP refused a manifest anyway.
        html, headers = self.page()
        self.assertIn('<link rel="manifest" href="manifest.webmanifest">', html)
        self.assertIn('<link rel="apple-touch-icon" href="apple-touch-icon.png">', html)
        self.assertIn("manifest-src 'self'", headers["Content-Security-Policy"])
        status, body, h = self.call("GET", "/xrnmoni/manifest.webmanifest", auth=None)
        self.assertEqual((200, "application/manifest+json"), (status, h["Content-Type"]))
        manifest = json.loads(body)
        self.assertEqual(("xrnmoni", "standalone", "./"), (manifest["name"], manifest["display"], manifest["start_url"]))
        for icon in [*manifest["icons"], {"src": "apple-touch-icon.png", "type": "image/png"}]:
            status, body, h = self.call("GET", "/xrnmoni/" + icon["src"], auth=None)
            self.assertEqual((200, icon["type"]), (status, h["Content-Type"]), icon)
            if icon["type"] == "image/png":
                self.assertEqual(b"\x89PNG", body[:4])
                width, height = struct.unpack(">II", body[16:24])
                want = icon.get("sizes", "180x180").split("x")
                self.assertEqual((int(want[0]), int(want[1])), (width, height), icon)

    def test_the_page_brings_its_own_misans(self):
        # Its text asked for a MiSans installed on the viewer's machine, which the other parent's
        # phone hasn't, so it fell back to the system's font; the CSP would have refused one anyway.
        css, headers = self.page("/style.css")
        self.assertIn("font-src 'self';", headers["Content-Security-Policy"])
        faces = re.findall(r'@font-face\s*{[^}]*font-family:\s*"([^"]+)"[^}]*url\("([^"]+)"\)', css)
        self.assertTrue(faces, "no @font-face")
        body_font = re.search(r"\n\s*font: [^;]*?\d+px/[\d.]+ ([^;]+);", css).group(1)
        for family, url in faces:
            self.assertTrue(body_font.startswith(f'"{family}"'), (family, body_font))
            status, body, h = self.call("GET", "/xrnmoni/" + url, auth=None)
            self.assertEqual((200, "font/woff2"), (status, h["Content-Type"]), url)
            self.assertEqual(b"wOF2", body[:4])

    def test_the_page_runs_only_its_own_files(self):
        html, headers = self.page()
        csp = headers["Content-Security-Policy"]
        self.assertIn("script-src 'self';", csp)
        self.assertIn("style-src 'self';", csp)
        self.assertNotIn("unsafe", csp)
        self.assertNotIn("<script>", html)
        self.assertNotIn("style=", html)

    def test_text_from_agents_never_goes_in_as_html(self):
        # Window and page titles are chosen by whatever was open; the first dashboard's innerHTML
        # let a page titled with markup run script in it.
        for name in ("app.js", "get.js"):
            with open(os.path.join(HERE, "web", name), encoding="utf-8") as f:
                script = f.read()
            for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
                self.assertNotIn(sink, script, name)

    def test_the_page_is_revalidated_not_kept(self):
        _, headers = self.page("/app.js")
        self.assertEqual("no-cache", headers["Cache-Control"])
        status, _, _ = self.call("GET", "/app.js", auth=None, headers={"If-None-Match": headers["ETag"]})
        self.assertEqual(304, status)

    def test_answers_are_gzipped_for_a_caller_that_takes_it(self):
        self.post([ev("app", T0 + 60 * i, T0 + 60 * i + 50, app="code", title=f"file {i}.py") for i in range(200)])
        takes = {"Accept-Encoding": "gzip, deflate, br"}
        font = next(n for n in sorted(os.listdir(self.app.web)) if n.endswith(".woff2"))
        for path in (f"/api/day?since={T0 - 60}&until={T0 + 86400}", "/app.js", "/style.css"):
            plain, packed = self.call("GET", path)[1:], self.call("GET", path, headers=takes)[1:]
            self.assertEqual((None, "gzip"), (plain[1]["Content-Encoding"], packed[1]["Content-Encoding"]), path)
            self.assertEqual(plain[0], gzip.decompress(packed[0]), path)
            self.assertLess(len(packed[0]) * 2, len(plain[0]), path)
            self.assertEqual("Accept-Encoding", packed[1]["Vary"], path)
            _, nothing, head = self.call("HEAD", path, headers=takes)
            self.assertEqual((b"", str(len(packed[0]))), (nothing, head["Content-Length"]), path)
        for path in ("/" + font, "/api/health"):  # packed already, and too small to be worth it
            self.assertIsNone(self.call("GET", path, headers=takes)[2]["Content-Encoding"], path)
        tag = self.call("GET", "/app.js", headers=takes)[2]["ETag"]
        self.assertEqual(304, self.call("GET", "/app.js", headers={**takes, "If-None-Match": tag})[0])

    def test_nothing_outside_the_page_is_served(self):
        for path in ("/../xrnmoni.py", "/%2e%2e/xrnmoni.py", "/xrnmoni.py", "/.hidden.js", "/test/x.js",
                     "/users", "/xrnmoni.db", "/tokens.json", "/app.js.map"):
            self.assertEqual(404, self.call("GET", path, auth=None)[0], path)


class LogFileTest(HubTest):
    """With no console the log is a file; nothing that goes wrong with it may stop the hub."""

    def logging_to_a_file(self):
        path = os.path.join(self.data, "xrnmoni.log")
        logfile = srv.LogFile(path)
        self.addCleanup(lambda: logfile.f.close())
        patch = unittest.mock.patch.object(sys, "stderr", logfile)
        patch.start()
        self.addCleanup(patch.stop)
        return path, logfile

    def test_a_log_that_cant_be_renamed_keeps_the_hub_answering(self):
        # On Windows the log can't be renamed while another program holds it open (an editor,
        # Get-Content -Wait). The file had been closed already, so every later line, and every
        # later request with it, failed with "I/O operation on closed file".
        path, _ = self.logging_to_a_file()
        real_replace = os.replace

        def replace(src, dst):
            if src == path:
                raise PermissionError(13, "The process cannot access the file", src)
            return real_replace(src, dst)
        with unittest.mock.patch.object(srv, "LOG_MAX", 200):
            with unittest.mock.patch.object(srv.os, "replace", replace):
                for _ in range(5):
                    self.assertEqual(200, self.call("GET", "/healthz", auth=None)[0])
            self.assertEqual(200, self.call("GET", "/healthz", auth=None)[0])   # it rotates once it can
        with open(path + ".1", encoding="utf-8") as f:
            self.assertEqual(6, f.read().count('"GET /healthz HTTP/1.1" 200'))

    def test_a_full_disk_doesnt_stop_the_hub(self):
        _, logfile = self.logging_to_a_file()
        with unittest.mock.patch.object(logfile.f, "write", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(200, self.call("GET", "/healthz", auth=None)[0])


class ProcessTest(unittest.TestCase):
    """The program as it's run: under pythonw on Windows there is no console at all."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def free_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def wait_for_health(self, proc, port):
        for _ in range(100):
            if proc.poll() is not None:
                self.fail(f"it stopped with {proc.returncode}")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                    return r.read()
            except OSError:
                time.sleep(0.1)
        self.fail("it never answered")

    def run_server(self, starter, **popen):
        data = os.path.join(self.tmp.name, "data")
        port = self.free_port()
        proc = subprocess.Popen([sys.executable, "-c", starter, PROGRAM, "--port", str(port), "--data", data],
                                stdin=subprocess.DEVNULL, **popen)
        try:
            self.assertEqual(b"ok", self.wait_for_health(proc, port))
            # A request is logged too: the first line written used to end it.
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5).read()
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait(10)
        with open(os.path.join(data, "xrnmoni.log"), encoding="utf-8") as f:
            return f.read()

    def test_it_starts_and_logs_to_a_file_with_no_console(self):
        # As pythonw starts it: sys.stdout and sys.stderr are None. The FastAPI server died on its
        # first log line ("Unable to configure formatter 'default'"), so the PC's never came up.
        starter = ("import runpy, sys; sys.stdout = sys.stderr = None; "
                   "path = sys.argv[1]; sys.argv = sys.argv[1:]; runpy.run_path(path, run_name='__main__')")
        log = self.run_server(starter, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertIn("xrnmoni on http://127.0.0.1", log)
        self.assertIn('"GET /healthz HTTP/1.1" 200', log)

    @unittest.skipIf(sys.platform == "win32", "file descriptors are closed differently there")
    def test_it_starts_with_its_output_closed(self):
        starter = "import runpy, sys; path = sys.argv[1]; sys.argv = sys.argv[1:]; runpy.run_path(path, run_name='__main__')"

        def close_output():
            os.close(1)
            os.close(2)
        log = self.run_server(starter, preexec_fn=close_output)
        self.assertIn("xrnmoni on http://127.0.0.1", log)

    def cli(self, *args, stdin=""):
        return subprocess.run([sys.executable, PROGRAM, *args, "--data", os.path.join(self.tmp.name, "data")],
                              input=stdin, capture_output=True, text=True, timeout=60)

    def test_users_and_tokens_are_made_from_the_command_line(self):
        import bcrypt

        r = self.cli("user", "add", "alex", stdin="a-long-password\n")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(0, self.cli("user", "add", "sam", stdin="another-password\n").returncode)
        self.assertEqual(0, self.cli("user", "add", "alex", stdin="a-new-password\n").returncode)
        with open(os.path.join(self.tmp.name, "data", "users")) as f:
            lines = f.read().splitlines()
        self.assertEqual(["alex", "sam"], [line.partition(":")[0] for line in lines])
        self.assertTrue(bcrypt.checkpw(b"a-new-password", lines[0].partition(":")[2].encode()))
        self.assertEqual("alex  (owner)\nsam\n", self.cli("user", "list").stdout)
        self.assertNotEqual(0, self.cli("user", "add", "short", stdin="abc\n").returncode)
        self.assertNotEqual(0, self.cli("user", "add", "../x", stdin="a-long-password\n").returncode)
        self.assertEqual(0, self.cli("user", "remove", "sam").returncode)
        self.assertEqual("alex  (owner)\n", self.cli("user", "list").stdout)

        r = self.cli("token", "add", "laptop")
        self.assertEqual(0, r.returncode, r.stderr)
        token = r.stdout.strip()
        self.assertRegex(token, srv.TOKEN.pattern)
        listed = self.cli("token", "list").stdout
        self.assertIn(token[8:16], listed)
        self.assertIn("laptop", listed)
        with open(os.path.join(self.tmp.name, "data", "tokens.json")) as f:
            self.assertNotIn(token[17:], f.read())
        # The name is that device's: another token for it is asked for, and the first works until then.
        r = self.cli("token", "add", "laptop")
        self.assertNotEqual(0, r.returncode)
        self.assertIn("laptop is in use", r.stderr)
        self.assertEqual(listed, self.cli("token", "list").stdout)
        again = self.cli("token", "add", "laptop", "--again").stdout.strip()
        self.assertRegex(again, srv.TOKEN.pattern)
        self.assertIn(token[8:16], self.cli("token", "list").stdout)
        # So is one that only has data here, its token revoked.
        store = srv.Store(os.path.join(self.tmp.name, "data", "xrnmoni.db"))
        store.insert("old-pc", "windows", [], time.time())
        store.db.close()
        self.assertIn("old-pc is in use", self.cli("token", "add", "old-pc").stderr)
        self.assertEqual(0, self.cli("token", "revoke", token[8:16]).returncode)
        self.assertNotIn("laptop", self.cli("token", "list").stdout)

    def test_removing_a_user_on_the_server_ends_their_place_as_a_monitor(self):
        # `user remove` dropped the account but left the name on the monitors' list, so whoever was
        # next made with that name watched the child's devices without being added on People.
        data = os.path.join(self.tmp.name, "data")
        for name in ("alex", "gran"):
            self.assertEqual(0, self.cli("user", "add", name, stdin="a-long-password\n").returncode)
        srv.Monitors(os.path.join(data, "viewers.json")).add("gran")  # added on People
        self.assertEqual(0, self.cli("user", "remove", "gran").returncode)
        r = self.cli("user", "add", "gran", stdin="someone-else-now\n")
        self.assertIn("once added as a monitor", r.stderr)
        app = srv.App(data)
        self.addCleanup(app.close)
        self.assertFalse(app.is_viewer("gran"))


if __name__ == "__main__":
    unittest.main()
