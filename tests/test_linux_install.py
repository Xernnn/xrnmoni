"""linux/install.sh: venv, config and systemd user unit, against stubbed pip and systemctl."""
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest

from agent_helpers import ROOT, FakeServer

INSTALL = os.path.join(ROOT, "linux", "install.sh")
UNIT = os.path.join(ROOT, "linux", "xrnmoni-agent.service")


def unit_values(text):
    values = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values.setdefault(key.strip(), []).append(value.strip())
    return values


class UnitTest(unittest.TestCase):
    def test_the_unit_runs_with_the_graphical_session(self):
        with open(UNIT, encoding="utf-8") as f:
            v = unit_values(f.read())
        self.assertEqual(v["WantedBy"], ["graphical-session.target"])
        self.assertEqual(v["PartOf"], ["graphical-session.target"])
        self.assertEqual(v["After"], ["graphical-session.target"])
        self.assertEqual(v["Restart"], ["on-failure"])


@unittest.skipIf(sys.platform.startswith("win"), "bash and systemd")
class InstallTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(suffix=" a b&c%")   # spaces and odd characters
        self.bin = os.path.join(self.home, "bin")
        self.venv = os.path.join(self.home, "venv")
        os.makedirs(self.bin)
        os.makedirs(os.path.join(self.venv, "bin"))
        os.symlink(sys.executable, os.path.join(self.venv, "bin", "python"))
        self.log = os.path.join(self.home, "calls.log")
        for name, path in (("systemctl", self.bin), ("pip", os.path.join(self.venv, "bin"))):
            stub = os.path.join(path, name)
            with open(stub, "w") as f:
                f.write(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n')
            os.chmod(stub, stat.S_IRWXU)
        self.config_home = os.path.join(self.home, ".config")

    def install(self, *args, code=0):
        env = dict(os.environ, HOME=self.home, XDG_CONFIG_HOME=self.config_home,
                   XDG_DATA_HOME=os.path.join(self.home, "data"),
                   XRNMONI_VENV=self.venv, PATH=self.bin + os.pathsep + os.environ["PATH"])
        env.pop("XRNMONI_CONFIG", None)
        r = subprocess.run(["bash", INSTALL, *args], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, code, r.stderr)
        return r.stdout + r.stderr

    def hub(self, tokens):
        """A hub on this machine that takes the given device tokens."""
        def reply(body):
            return (200, {"ok": True, "inserted": 0}) if self.seen[-1] in tokens else (401, {"error": "bad token"})
        self.seen = []
        server = FakeServer(reply)
        real = server.httpd.RequestHandlerClass.do_POST

        def do_POST(handler):
            self.seen.append(handler.headers.get("Authorization", "").removeprefix("Bearer "))
            real(handler)

        server.httpd.RequestHandlerClass.do_POST = do_POST
        self.addCleanup(server.close)
        return server.url + "/xrnmoni"

    def calls(self):
        with open(self.log) as f:
            return f.read().splitlines()

    def test_a_first_install_and_a_second(self):
        out = self.install()
        config = os.path.join(self.config_home, "xrnmoni", "agent.toml")
        self.assertEqual(stat.S_IMODE(os.stat(config).st_mode), 0o600)
        with open(config, "rb") as f:
            cfg = tomllib.load(f)
        self.assertRegex(cfg["bridge_secret"], r"^[A-Za-z0-9_-]{32}$")
        self.assertIn(cfg["bridge_secret"], out)

        unit = os.path.join(self.config_home, "systemd", "user", "xrnmoni-agent.service")
        with open(unit, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("@", re.sub(r"(?m)^#.*$", "", text))  # every placeholder filled
        exec_start = unit_values(text)["ExecStart"][0]
        args = [a.replace("%%", "%") for a in shlex.split(exec_start)]
        self.assertEqual(args, [os.path.join(self.venv, "bin", "python"),
                                os.path.join(ROOT, "agent", "agent.py"), "--config", config])
        self.assertEqual(self.calls(), [
            f"pip install --quiet -r {ROOT}/agent/requirements.txt",
            "systemctl --user daemon-reload",
            "systemctl --user enable xrnmoni-agent.service"])  # not started: config unedited

        os.remove(self.log)
        self.install()
        with open(config, "rb") as f:
            self.assertEqual(tomllib.load(f)["bridge_secret"], cfg["bridge_secret"])  # kept
        self.assertEqual(self.calls()[-1], "systemctl --user restart xrnmoni-agent.service")

    def test_the_extension_has_a_folder_that_stays_across_updates(self):
        # The browser loaded it from the unpacked bundle: a newer bundle, in a new folder, left the
        # browser with the old extension, and deleting the old bundle left it with none.
        folder = os.path.join(self.home, "data", "xrnmoni", "extension")
        os.makedirs(folder)
        with open(os.path.join(folder, "gone.js"), "w") as f:
            f.write("// of an older version")
        out = self.install()
        self.assertIn(folder, out)
        for name in ("manifest.json", "background.js", os.path.join("icons", "icon128.png")):
            with open(os.path.join(ROOT, "extension", name), "rb") as a, open(os.path.join(folder, name), "rb") as b:
                self.assertEqual(a.read(), b.read())
        self.assertFalse(os.path.exists(os.path.join(folder, "gone.js")))
        self.assertEqual(["extension"], os.listdir(os.path.dirname(folder)))
        # where the agent looks for the version on disk
        import agent
        self.assertEqual(agent.VERSION, agent.extension_version("linux", {"XDG_DATA_HOME": os.path.join(self.home, "data")}))
        self.install()                      # and again, over itself
        self.assertTrue(os.path.exists(os.path.join(folder, "manifest.json")))

    def test_the_hub_token_and_name_given_start_it_at_once(self):
        token = "xrnmoni_0a1b2c3d_" + "Q" * 43
        hub = self.hub({token, "xrnmoni_99999999_" + "R" * 43})
        out = self.install("--hub", hub, "--token", token,
                           "--device", 'Sam\'s "laptop" \u00e9')
        self.assertIn("token accepted", out)
        self.assertEqual(self.seen, [token])
        config = os.path.join(self.config_home, "xrnmoni", "agent.toml")
        with open(config, "rb") as f:
            cfg = tomllib.load(f)
        self.assertEqual((cfg["server_url"], cfg["token"], cfg["device"]),
                         (hub, token, 'Sam\'s "laptop" \u00e9'))
        self.assertEqual(cfg["poll_interval"], 2.0)  # the rest of the example is kept
        self.assertEqual(self.calls()[-1], "systemctl --user restart xrnmoni-agent.service")
        self.assertIn(cfg["bridge_secret"], out)
        self.assertNotIn("Set server_url", out)
        self.assertEqual(stat.S_IMODE(os.stat(config).st_mode), 0o600)

        # A new token later replaces the old one and keeps everything else.
        os.remove(self.log)
        self.install("--token", "xrnmoni_99999999_" + "R" * 43)
        with open(config, "rb") as f:
            again = tomllib.load(f)
        self.assertEqual(again["token"], "xrnmoni_99999999_" + "R" * 43)
        self.assertEqual((again["server_url"], again["bridge_secret"]), (cfg["server_url"], cfg["bridge_secret"]))

    def test_a_token_the_hub_refuses_is_not_started(self):
        hub = self.hub({"xrnmoni_right_" + "A" * 43})
        out = self.install("--hub", hub, "--token", "xrnmoni_typo_" + "A" * 43, "--device", "sam-laptop",
                           code=1)
        self.assertIn("token refused", out)
        self.assertNotIn("systemctl --user restart xrnmoni-agent.service", self.calls() if os.path.exists(self.log) else [])

    def test_a_hub_that_cant_be_reached_is_said_but_installs(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                              # nothing listens there now
        out = self.install("--hub", f"http://127.0.0.1:{port}/xrnmoni", "--token", "xrnmoni_" + "B" * 43,
                           "--device", "sam-laptop")
        self.assertIn("hub not reachable", out)
        self.assertEqual(self.calls()[-1], "systemctl --user restart xrnmoni-agent.service")

    def test_python_3_10_without_tomllib_still_checks_the_token(self):
        # Ubuntu 22.04's Python has no tomllib: the check died with a traceback, and any exit
        # but 0 was taken for a refusal ("Not starting with a token the hub refuses").
        block = os.path.join(self.home, "no-tomllib")
        os.makedirs(block)
        with open(os.path.join(block, "tomllib.py"), "w") as f:
            f.write("raise ImportError('no tomllib before Python 3.11')\n")
        with open(os.path.join(block, "tomli.py"), "w") as f:
            f.write("raise ImportError('not installed')\n")
        python = os.path.join(self.venv, "bin", "python")
        os.remove(python)
        with open(python, "w") as f:
            f.write(f'#!/bin/sh\nPYTHONPATH="{block}" exec "{sys.executable}" "$@"\n')
        os.chmod(python, stat.S_IRWXU)
        token = "xrnmoni_0a1b2c3d_" + "Q" * 43
        out = self.install("--hub", self.hub({token}), "--token", token, "--device", 'Sam "PC"')
        self.assertIn("token accepted", out)
        self.assertEqual(self.seen, [token])
        out = self.install("--token", "xrnmoni_typo_" + "A" * 43, code=1)
        self.assertIn("token refused", out)

    def test_a_hub_refusing_the_address_for_a_while_warns_and_installs(self):
        server = FakeServer(lambda body: (429, {"error": "too many"}))
        self.addCleanup(server.close)
        out = self.install("--hub", server.url, "--token", "xrnmoni_" + "C" * 43, "--device", "sam-laptop")
        self.assertIn("15 minutes", out)
        self.assertEqual(self.calls()[-1], "systemctl --user restart xrnmoni-agent.service")

    def test_a_check_that_fails_some_other_way_warns_and_installs(self):
        python = os.path.join(self.venv, "bin", "python")
        os.remove(python)
        with open(python, "w") as f:      # a python that runs the rest but dies on the check
            f.write(f'#!/bin/sh\nif [ "$1" = "-" ] && [ "$#" -eq 2 ]; then exit 1; fi\n'
                    f'exec "{sys.executable}" "$@"\n')
        os.chmod(python, stat.S_IRWXU)
        out = self.install("--hub", "http://127.0.0.1:9/xrnmoni", "--token", "xrnmoni_" + "D" * 43,
                           "--device", "sam-laptop")
        self.assertIn("Could not check the token", out)
        self.assertEqual(self.calls()[-1], "systemctl --user restart xrnmoni-agent.service")

    def test_an_unknown_option_changes_nothing(self):
        env = dict(os.environ, HOME=self.home, XDG_CONFIG_HOME=self.config_home,
                   XDG_DATA_HOME=os.path.join(self.home, "data"),
                   XRNMONI_VENV=self.venv, PATH=self.bin + os.pathsep + os.environ["PATH"])
        r = subprocess.run(["bash", INSTALL, "--hubb", "x"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(os.path.join(self.config_home, "xrnmoni")))


if __name__ == "__main__":
    unittest.main()
