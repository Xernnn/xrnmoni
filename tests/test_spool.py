"""The agent's outbox: events are kept on disk until the server has taken them."""
import contextlib
import io
import os
import sqlite3
import tempfile
import time
import unittest
import unittest.mock

import requests
from agent_helpers import FakeServer, config

import agent


def ev(title, ts=None):
    ts = time.time() if ts is None else ts
    return {"type": "app", "app": "editor", "title": title, "ts_start": ts - 5, "ts_end": ts,
            "duration": 5.0}


class SpoolTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "state", "spool.sqlite")

    def test_events_survive_a_restart(self):
        spool = agent.Spool(self.path)
        spool.add([ev("one"), ev("two")])
        spool.close()
        again = agent.Spool(self.path)
        self.addCleanup(again.close)
        self.assertEqual([e["title"] for _, e in again.peek(10)], ["one", "two"])

    def test_the_spool_is_capped_oldest_first(self):
        spool = agent.Spool(self.path, max_rows=3, max_days=30)
        self.addCleanup(spool.close)
        now = time.time()
        spool.add([ev("too old")], now=now - 31 * 86400)
        spool.add([ev(f"e{i}", now) for i in range(5)], now=now)
        dropped = spool.trim(now)
        self.assertEqual(dropped, 3)
        self.assertEqual([e["title"] for _, e in spool.peek(10)], ["e2", "e3", "e4"])

    def test_a_batch_goes_in_and_comes_out_in_one_write(self):
        # Each row was a commit of its own: taking out the 250 events of one post wrote 1.7 MB,
        # and sending a week of waiting events half a gigabyte.
        spool = agent.Spool(self.path)
        self.addCleanup(spool.close)
        spool.add([ev(f"a title of the usual length {i}") for i in range(250)])
        spool.remove([seq for seq, _ in spool.peek(250)])
        self.assertEqual(0, len(spool))
        self.assertLess(os.path.getsize(self.path + "-wal"), 400_000)   # every page written is in there

    def test_a_batch_that_fails_half_way_changes_nothing_and_the_next_goes_through(self):
        spool = agent.Spool(self.path)
        self.addCleanup(spool.close)
        spool.add([ev("one")])
        with self.assertRaises(sqlite3.Error):
            spool.remove([spool.peek(1)[0][0], {"not": "a number"}])
        spool.add([ev("two")])
        self.assertEqual(["one", "two"], [e["title"] for _, e in spool.peek(10)])

    def test_the_age_cap_counts_time_waited_not_event_time(self):
        spool = agent.Spool(self.path, max_rows=100, max_days=30)
        self.addCleanup(spool.close)
        now = time.time()
        # the boot of a machine up for 40 days: old, but it only just went in
        spool.add([{"type": "boot", "ts_start": now - 40 * 86400}])
        self.assertEqual(spool.trim(now), 0)
        self.assertEqual(spool.trim(now + 31 * 86400), 1)  # 31 days unsent: dropped

    def test_a_damaged_file_is_put_aside_and_a_new_one_started(self):
        # A power cut left the file damaged: every start ended with "file is not a database" (or
        # "malformed"), the logon task tried again every 5 minutes, and nothing was recorded.
        spool = agent.Spool(self.path)
        spool.add([ev(f"e{i}" + "x" * 500) for i in range(200)])
        spool.close()
        with open(self.path, "rb") as f:
            whole = f.read()
        pages = bytearray(whole)
        pages[3 * 4096:5 * 4096] = b"\xa5" * 8192
        for name, damaged in (("random", os.urandom(20000)), ("zeroed", bytes(len(whole))), ("a page", bytes(pages))):
            with self.subTest(name):
                with open(self.path, "wb") as f:
                    f.write(damaged)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    spool = agent.Spool(self.path)
                spool.add([ev("after")])
                self.assertEqual([e["title"] for _, e in spool.peek(10)], ["after"])
                self.assertIsNone(spool.get_state("last_tick"))
                spool.close()
                with open(self.path + ".damaged", "rb") as f:
                    self.assertEqual(f.read(), damaged)          # kept, for whoever wants to look
                self.assertIn("damaged", out.getvalue())
                with contextlib.redirect_stdout(io.StringIO()):
                    agent.Spool(self.path).close()               # and the next start is an ordinary one
                self.assertEqual(sorted(n for n in os.listdir(os.path.dirname(self.path))),
                                 ["spool.sqlite", "spool.sqlite.damaged"])

    def test_a_file_that_is_only_in_use_is_not_put_aside(self):
        agent.Spool(self.path).close()
        with unittest.mock.patch.object(agent.sqlite3, "connect",
                                        side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                agent.Spool(self.path)
        self.assertFalse(os.path.exists(self.path + ".damaged"))

    def test_default_path_follows_the_platform(self):
        self.assertEqual(agent.default_spool_path("linux", {"XDG_STATE_HOME": "/s"}, "/h"),
                         os.path.join("/s", "xrnmoni", "spool.sqlite"))
        self.assertEqual(agent.default_spool_path("linux", {}, "/h"),
                         os.path.join("/h", ".local", "state", "xrnmoni", "spool.sqlite"))
        self.assertEqual(agent.default_spool_path("win32", {"LOCALAPPDATA": r"C:\L"}, r"C:\h"),
                         os.path.join(r"C:\L", "xrnmoni", "spool.sqlite"))


class SenderTest(unittest.TestCase):
    def setUp(self):
        self.spool = agent.Spool(os.path.join(tempfile.mkdtemp(), "spool.sqlite"))
        self.addCleanup(self.spool.close)

    def sender(self, server, **kw):
        return agent.Sender(config(server_url=kw.pop("url", server.url if server else
                                                      "http://127.0.0.1:9"), **kw), self.spool)

    def test_a_hub_that_takes_its_time_is_waited_for(self):
        # An old phone answering in 12 seconds took the batch each time, and the agent, gone after
        # 10, sent the same 250 events again for ever.
        sender = self.sender(None)
        with unittest.mock.patch.object(sender.session, "post", side_effect=requests.ConnectTimeout) as post, \
                contextlib.redirect_stdout(io.StringIO()):
            sender.put(ev("one"))
            self.assertEqual("retry", sender.send_once())
        self.assertEqual(30, post.call_args.kwargs["timeout"])

    def test_events_are_deleted_only_after_the_server_took_them(self):
        status = [503]
        server = FakeServer(lambda body: (status[0], {"ok": status[0] == 200}))
        self.addCleanup(server.close)
        s = self.sender(server)
        s.put(ev("kept"))
        self.assertEqual(s.send_once(), "retry")
        self.assertEqual(len(self.spool), 1)
        status[0] = 200
        self.assertEqual(s.send_once(), "sent")
        self.assertEqual(len(self.spool), 0)
        self.assertEqual([e["title"] for e in server.events()], ["kept", "kept"])

    def test_half_a_character_is_never_sent(self):
        # A page that cut its title in the middle of an emoji: the hub couldn't write it, never
        # answered, and the batch stayed at the head of the spool for ever.
        server = FakeServer()
        self.addCleanup(server.close)
        s = self.sender(server)
        s.put({**ev("Holiday \ud83d"), "url": "https://a.example/\udc4b"})
        s.put(ev("whole \U0001f44b"))
        self.assertEqual("sent", s.send_once())
        self.assertEqual([("Holiday \ufffd", "https://a.example/\ufffd"), ("whole \U0001f44b", None)],
                         [(e["title"], e.get("url")) for e in server.events()])

    def test_one_bad_event_does_not_stall_the_rest(self):
        def reply(body):
            if any(e["title"] == "bad" for e in body["events"]):
                return 422, {"detail": "bad event"}
            return 200, {"ok": True}
        server = FakeServer(reply)
        self.addCleanup(server.close)
        s = self.sender(server)
        for t in ("a", "bad", "b"):
            s.put(ev(t))
        self.assertEqual(s.send_once(), "sent")
        self.assertEqual(len(self.spool), 0)
        accepted = [r[2]["events"] for r in server.requests if r[2]["events"][0]["title"] != "bad"]
        self.assertEqual([e["title"] for batch in accepted[-2:] for e in batch], ["a", "b"])
        s.put(ev("later"))
        self.assertEqual(s.send_once(), "sent")
        self.assertEqual(server.events()[-1]["title"], "later")

    def test_events_the_server_rejects_inside_a_200_are_dropped(self):
        server = FakeServer(lambda body: (200, {"ok": True, "inserted": 1, "rejected": [
            {"index": 1, "id": None, "error": "ts_start missing"}]}))
        self.addCleanup(server.close)
        s = self.sender(server)
        s.put(ev("a"))
        s.put(ev("b"))
        self.assertEqual(s.send_once(), "sent")
        self.assertEqual(len(self.spool), 0)

    def test_auth_and_server_errors_keep_events(self):
        for status in (401, 403, 404, 429, 500, 502):
            with self.subTest(status=status):
                server = FakeServer(lambda body, status=status: (status, {"detail": "no"}))
                self.addCleanup(server.close)
                s = self.sender(server)
                s.put(ev("kept"))
                self.assertEqual(s.send_once(), "retry")
                self.assertGreaterEqual(len(self.spool), 1)

    def test_a_2xx_that_is_not_the_server_keeps_events(self):
        server = FakeServer(lambda body: (200, b"<html>captive portal</html>"))
        self.addCleanup(server.close)
        s = self.sender(server)
        s.put(ev("kept"))
        self.assertEqual(s.send_once(), "retry")
        self.assertEqual(len(self.spool), 1)

    def test_network_errors_keep_events_and_back_off(self):
        s = self.sender(None, url="http://127.0.0.1:9", flush_interval=10.0)
        s.put(ev("kept"))
        self.assertEqual(s.send_once(), "retry")
        self.assertEqual(len(self.spool), 1)
        delays = [s.next_delay(n) for n in range(1, 8)]
        self.assertEqual(delays[0], 10.0)
        self.assertEqual(delays, sorted(delays))
        self.assertEqual(delays[-1], 300.0)

    def test_a_server_url_with_a_path_prefix_keeps_its_prefix(self):
        server = FakeServer()
        self.addCleanup(server.close)
        s = self.sender(server, url=server.url + "/xrnmoni/")
        s.put(ev("a"))
        self.assertEqual(s.send_once(), "sent")
        path, headers, body = server.requests[0]
        self.assertEqual(path, "/xrnmoni/api/events")
        self.assertEqual(headers["Authorization"], "Bearer " + "t" * 20)
        self.assertEqual((body["device"], body["os"]), ("test-pc", agent.OS_NAME))




class SyncTest(unittest.TestCase):
    def test_the_spool_syncs_normally_not_on_every_tick(self):
        import os, shutil, tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        spool = agent.Spool(os.path.join(d, "spool.sqlite"))
        self.addCleanup(spool.close)
        self.assertEqual(spool._db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(spool._db.execute("PRAGMA synchronous").fetchone()[0], 1)   # NORMAL

if __name__ == "__main__":
    unittest.main()
