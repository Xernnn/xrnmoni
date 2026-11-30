"""The agent's config is checked when it starts, not when the server first refuses it."""
import base64
import os
import tempfile
import types
import unittest
import unittest.mock

from agent_helpers import config  # noqa: F401  (puts agent/ on sys.path)

import agent


def write(text, token="t" * 20):
    path = os.path.join(tempfile.mkdtemp(), "config.toml")
    with open(path, "w", encoding="utf-8") as f:
        f.write('server_url = "http://127.0.0.1:9"\ntoken = "' + token + '"\n' + text)
    return path


class ConfigTest(unittest.TestCase):
    def test_a_device_name_the_server_would_refuse_stops_the_agent(self):
        # the server answers 400 to the whole batch for such a name; retried one by one
        # that would drop every event, so refuse to start instead
        for name in ("x" * 65, "tab\\there", "new\\nline"):
            with self.subTest(name=name):
                with self.assertRaises(SystemExit) as cm:
                    agent.Config(write(f'device = "{name}"\n'))
                self.assertIn("device", str(cm.exception))

    def test_a_normal_device_name(self):
        self.assertEqual(agent.Config(write('device = "Alex\\u2019s laptop"\n')).device,
                         "Alex\u2019s laptop")


def sealed(text):
    """What the fake DPAPI below unseals: base64 of the text reversed."""
    return "dpapi:" + base64.b64encode(text[::-1].encode()).decode()


class SealedSecretsTest(unittest.TestCase):
    """windows\\install.ps1 writes the device token and the bridge secret sealed with DPAPI for
    the Windows account ("dpapi:" and base64), so opening the config in Notepad shows neither.
    Before, both were plain text in %APPDATA%\\xrnmoni\\config.toml."""

    def windows(self, unprotect=lambda blob: blob[::-1]):
        return unittest.mock.patch.object(agent, "backend", types.SimpleNamespace(unprotect=unprotect))

    def test_sealed_token_and_bridge_secret_are_unsealed(self):
        path = write(f'bridge_secret = "{sealed("bridge-secret-1")}"\n',
                     token=sealed("xrnmoni_" + "a" * 40))
        with self.windows():
            cfg = agent.Config(path)
        self.assertEqual(cfg.token, "xrnmoni_" + "a" * 40)
        self.assertEqual(cfg.bridge_secret, "bridge-secret-1")

    def test_plain_ones_still_work(self):
        # older configs, Linux, and settings written by hand
        with self.windows(unprotect=lambda blob: 1 / 0):
            cfg = agent.Config(write('bridge_secret = "plain-secret"\n'))
        self.assertEqual((cfg.token, cfg.bridge_secret), ("t" * 20, "plain-secret"))

    def test_one_this_account_cant_unseal_stops_the_agent_saying_so(self):
        def refuse(blob):
            raise OSError(13, "The data is invalid")

        for token, backend in ((sealed("x" * 20), refuse), ("dpapi:not base64!", None)):
            with self.subTest(token=token), self.windows(unprotect=backend or (lambda b: b)):
                with self.assertRaises(SystemExit) as cm:
                    agent.Config(write("", token=token))
                self.assertIn("token", str(cm.exception))
                self.assertIn("-Reconfigure", str(cm.exception))

    def test_without_dpapi_a_sealed_one_says_where_it_was_sealed(self):
        with unittest.mock.patch.object(agent, "backend", types.SimpleNamespace()):
            with self.assertRaises(SystemExit) as cm:
                agent.Config(write("", token=sealed("x" * 20)))
        self.assertIn("Windows", str(cm.exception))
