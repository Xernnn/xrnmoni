"""Checks on the Windows install scripts that don't need Windows.

What they do on a real Windows is checked by the `windows` job in .github/workflows/ci.yml
(it installs, starts at logon, stops and uninstalls for real). Here: mistakes that read fine
but break, or that the scripts must never do again. If PowerShell (pwsh) is on PATH, every
script is also parsed.

    python -m unittest tests.test_windows_scripts
"""
import base64
import glob
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WINDOWS = os.path.join(ROOT, "windows")
PWSH = shutil.which("pwsh")   # on GitHub's runners; the scripts themselves run in Windows PowerShell 5.1
SCOPES = {"env", "script", "global", "local", "private", "using", "function", "variable", "alias"}


def scripts(*patterns):
    found = []
    for p in patterns:
        found += glob.glob(os.path.join(WINDOWS, p))
    return sorted(found)


def code_lines(path):
    """(number, line) for each line that isn't a comment (good enough for these scripts)."""
    with open(path, encoding="utf-8-sig") as f:
        for n, line in enumerate(f, 1):
            s = line.strip()
            if s and not s.startswith(("#", "REM ", "rem ", "::")):
                yield n, line


def chromium_id():
    """Chrome's id for an extension with a "key": SHA-256 of the key, first 32 hex digits as a-p."""
    with open(os.path.join(ROOT, "extension", "manifest.json"), encoding="utf-8") as f:
        key = json.load(f)["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def read(name):
    with open(os.path.join(WINDOWS, name), encoding="utf-8-sig") as f:
        return f.read()


def read_readme_windows():
    with open(os.path.join(WINDOWS, "README-WINDOWS.md"), encoding="utf-8") as f:
        return f.read()


class PowerShellPitfallsTest(unittest.TestCase):
    def test_no_variable_followed_by_a_colon_in_strings(self):
        # "http://$ip:8000" reads $ip:8000 as a variable in a scope called "ip" (empty), and
        # "in $dir: ..." doesn't parse at all. ${ip}:8000 is what was meant.
        bad = []
        for path in scripts("*.ps1"):
            for n, line in code_lines(path):
                for m in re.finditer(r"\$(?!\{)(\w+):(?!:)", line):
                    if m.group(1).lower() not in SCOPES:
                        bad.append(f"{os.path.basename(path)}:{n}: {line.strip()}")
        self.assertEqual(bad, [])

    def test_text_files_for_python_are_written_without_a_byte_order_mark(self):
        # Windows PowerShell's Set-Content/Out-File write UTF-8 with a BOM (or the ANSI code
        # page), and Python's TOML reader refuses a BOM.
        for path in scripts("*.ps1"):
            for n, line in code_lines(path):
                if re.search(r"config", line, re.I):
                    self.assertNotRegex(line, r"\b(Set-Content|Out-File|Add-Content)\b",
                                        f"{os.path.basename(path)}:{n}")
        self.assertIn("UTF8Encoding($false)", read("common.ps1"))
        self.assertIn("Write-XrnConfig $values", read("install.ps1"))

    @unittest.skipUnless(shutil.which("pwsh"), "pwsh is not installed")
    def test_every_script_parses(self):
        for path in scripts("*.ps1"):
            with self.subTest(script=os.path.basename(path)):
                cmd = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
                       f"'{path}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.ToString() }}")
                r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True,
                                   text=True, timeout=60)
                self.assertEqual(r.stdout.strip(), "")


class PerUserInstallTest(unittest.TestCase):
    """install.ps1 runs without an administrator and opens nothing to the network."""

    def test_needs_no_administrator(self):
        for path in scripts("*.ps1", "*.bat"):
            text = "".join(line for _, line in code_lines(path))
            with self.subTest(script=os.path.basename(path)):
                self.assertNotRegex(text, r"(?i)/rl\s+highest|RunLevel\s+Highest|RunAsAdministrator")
                self.assertNotRegex(text, r"(?i)New-NetFirewallRule|netsh\s+advfirewall")
                self.assertNotRegex(text, r"(?i)HKLM:|\$env:ProgramData|\$env:windir")

    def test_private_windows_are_turned_off_by_machine_policy_in_every_chromium_browser(self):
        # A parent closes private windows on a child's PC (decided 2026-11-27): a private window is
        # where xrnmoni records only "Private" and its time. Machine policy, which a standard
        # account can't change, so this one script needs an administrator and lives apart from
        # the per-user ones the test above holds to that rule.
        with open(os.path.join(WINDOWS, "admin", "private-windows.ps1"), encoding="utf-8-sig") as f:
            text = f.read()
        for key, name in ((r"HKLM:\SOFTWARE\Policies\Google\Chrome", "IncognitoModeAvailability"),
                          (r"HKLM:\SOFTWARE\Policies\Chromium", "IncognitoModeAvailability"),
                          (r"HKLM:\SOFTWARE\Policies\Microsoft\Edge", "InPrivateModeAvailability"),
                          (r"HKLM:\SOFTWARE\Policies\BraveSoftware\Brave", "IncognitoModeAvailability"),
                          (r"HKLM:\SOFTWARE\Policies\BraveSoftware\Brave", "TorDisabled"),
                          (r"HKLM:\SOFTWARE\Policies\Mozilla\Firefox", "DisablePrivateBrowsing")):
            with self.subTest(name=name, key=key):
                self.assertRegex(text, re.escape(f"Key = '{key}';") + r"\s+Name = '" + name + r"';\s+Off = 1 }")
        self.assertIn("WindowsBuiltInRole]::Administrator", text)
        self.assertIn("-PropertyType DWord", text)
        self.assertNotRegex(text, r"(?i)Remove-Item\s+-LiteralPath \$p\.Key")  # never the whole key
        self.assertIn("Private windows are off", text)
        self.assertIn("Firefox", text[text.index("Private windows are off"):])
        self.assertIn("private-windows.ps1", read_readme_windows())

    def test_binds_nothing_to_every_address(self):
        for path in scripts("*.ps1", "*.bat", "*.py"):
            with self.subTest(script=os.path.basename(path)):
                text = "".join(line for _, line in code_lines(path))
                self.assertNotIn("0.0.0.0", text)
        self.assertRegex(read("install.ps1"), r"\[string\]\$HubBind = '127\.0\.0\.1'")

    def test_files_go_to_the_users_own_folders(self):
        common = read("common.ps1")
        self.assertIn("$XrnHome      = Join-Path $env:LOCALAPPDATA 'xrnmoni'", common)
        self.assertIn("$XrnConfDir   = Join-Path $env:APPDATA 'xrnmoni'", common)

    def test_python_found_by_full_path_after_winget(self):
        # winget adds Python to PATH in the registry, not in the running window, so the old
        # installer's next `py -3` failed. Now the PATH is read again and Python is found by
        # its full path (py launcher, PATH, or the per-user install folder).
        text = read("install.ps1")
        winget = text.index("winget.exe")
        self.assertGreater(text.index("Update-PathFromRegistry", winget), winget)
        self.assertIn("'--scope', 'user'", text)
        self.assertIn("Programs\\Python", text)
        self.assertNotRegex(text, r"(?m)^\s*&\s*py\s")   # never run a bare `py` and hope

    def test_asks_for_the_address_then_the_token_and_names_the_pc_as_the_hub_does(self):
        # The README's order (the Get page shows the address, then the token), the token shown
        # as it is pasted on this same PC, and no name to type: the hub's answer to the token
        # check names the device (a token posts under its own device's name whatever is typed).
        text = read("install.ps1")
        for param in ("[string]$HubUrl", "[string]$DeviceToken", "[string]$DeviceName"):
            self.assertIn(param, text)
        self.assertNotIn("-AsSecureString", text)
        self.assertLess(text.index("{ $url = Read-HubUrl $url }"), text.index("$typed = Read-DeviceToken $prompt"))
        name = text.index("Read-Plain 'Name for this PC on the dashboard'")
        self.assertEqual(text.count("Name for this PC on the dashboard"), 1)
        self.assertIn("elseif ($makeToken -and ($ask -or -not $device)) {", text[name - 200:name])
        self.assertIn("if ($check.Device) { $device = $check.Device }", text)
        self.assertIn('Write-Host "  Device:  $device"', text)
        self.assertIn("$name = $d", read("common.ps1"))   # Test-XrnToken: the reply's "device"

    def test_the_address_loses_what_the_browser_adds_to_it(self):
        # The function's own two patterns, read here as well: PowerShell runs it only on CI (AsksAgainTest).
        text = read("install.ps1")
        body = text[text.index("function ConvertTo-HubAddress("):]
        body = body[:body.index("\n}\n")]
        after, page = re.search(r"-replace '(.+?)', ''\)\.TrimEnd\('/'\) -creplace '(.+?)', ''", body).groups()
        for typed, kept in (("https://hub.example/xrnmoni/get#ABCD-2345", "https://hub.example/xrnmoni"),
                            ("https://hub.example/xrnmoni/get/?a=b", "https://hub.example/xrnmoni"),
                            ("https://hub.example/xrnmoni/", "https://hub.example/xrnmoni"),
                            ("https://hub.example/widget", "https://hub.example/widget")):
            self.assertEqual(kept, re.sub(page, "", re.sub(after, "", typed).rstrip("/")).rstrip("/"))
        self.assertIn("""if ($v -and $v -notmatch '://') { $v = "https://$v" }""", body)
        self.assertEqual(3, text.count("ConvertTo-HubAddress"))   # it, the question and -HubUrl

    def test_refuses_run_as_administrator_before_anything_else(self):
        # In a standard account "Run as administrator" runs the installer as the administrator
        # who typed the password, so everything went to that account and the child's recorded
        # nothing. An account with no split token (UAC off) is elevated by default: not that.
        text = read("install.ps1")
        refuse = text.index("if (Test-XrnElevated) { Fail \"Double-click install.bat in the child's account; "
                            "don't use Run as administrator.\" }")
        self.assertLess(refuse, text.index("Step 'Settings'"))
        common = read("common.ps1")
        body = common[common.index("function Test-XrnElevated"):]
        body = body[:body.index("\n}\n") + 3]
        self.assertIn("IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)", body)
        self.assertIn("GetTokenInformation($identity.Token, 18, [ref]$type, 4, [ref]$returned)", body)
        self.assertIn("return $type -eq 2", body)   # TokenElevationTypeFull
        self.assertIn("\n'@\n", body)              # the here-string ends at the line's start

    def test_uninstall_refuses_run_as_administrator_before_it_touches_anything(self):
        # Raised in the child's standard account it ran as the administrator who typed the password:
        # it took the child's logon task away, found nothing else in that administrator's folders,
        # left the program running and said "xrnmoni is removed".
        text = "".join(line for _, line in code_lines(os.path.join(WINDOWS, "uninstall.ps1")))
        start = text.index("if (Test-XrnElevated) {")
        refuse = text[start:text.index("\n}", start)]
        self.assertIn("Double-click uninstall.bat in the child's account; don't use Run as administrator.", refuse)
        self.assertEqual("exit 1", refuse.split("\n")[-1].strip())
        for touches in ("Get-XrnTasks", "Disable-ScheduledTask", "Stop-XrnProcesses", "Remove-Item"):
            self.assertLess(start, text.index(touches), touches)


class TokenCheckTest(unittest.TestCase):
    """install.ps1 and status.ps1 ask the hub whether it takes the token, not just whether it
    answers: a mistyped token used to install "fine" and status.bat said "hub answers: yes"."""

    def test_the_check_posts_an_empty_batch_with_the_token(self):
        common = read("common.ps1")
        body = common[common.index("function Test-XrnToken"):]
        body = body[:body.index("\n}\n") + 3]
        self.assertIn("/api/events", body)
        self.assertIn('Authorization = "Bearer $Token"', body)
        self.assertIn("events = @()", body)
        self.assertIn("-Method Post", body)
        for code in ("401", "403", "429"):
            self.assertIn(code, body)
        self.assertIn("$reply.ok -eq $true", body)   # the hub's own answer, not a portal's 200

    def test_the_token_is_checked_before_anything_is_changed(self):
        # The config was written, Python installed, the tasks turned off, the running agent
        # stopped and the program replaced before the check: a refused token on a first
        # install left a config behind, so the next double-click didn't ask again, and on an
        # update the old settings came back over a program already replaced.
        text = read("install.ps1")
        check = text.index("$check = Test-XrnToken $url $token $device")
        for later in ("$python = Find-Python", "winget.exe", "Disable-ScheduledTask", "Stop-XrnProcesses",
                      "Copy-XrnFolder $extSource $XrnExtension", "-m venv", "Write-XrnConfig $values",
                      "Register-XrnTask $XrnAgentTask"):
            with self.subTest(later=later):
                self.assertLess(check, text.index(later))
        self.assertNotIn("previousConfig", text)
        self.assertNotIn("start.ps1') | Out-Null", text)

    def test_an_address_that_isnt_the_hub_is_told_from_one_that_doesnt_answer(self):
        # A 404 or a page that isn't the hub's answer was "hub not reachable", and the install
        # ended in "Done." with a config pointing nowhere.
        common = read("common.ps1")
        body = common[common.index("function Test-XrnToken"):]
        body = body[:body.index("\n}\n") + 3]
        self.assertIn("} else {\n            $result = 'wrong address'", body)   # a 2xx not from the hub
        self.assertIn("elseif ($code -ge 300 -and $code -lt 500) { $result = 'wrong address' }", body)
        self.assertIn("'wrong address' {", common[common.index("function Show-XrnToken"):])

    def test_done_only_when_the_hub_has_a_post_from_the_agent(self):
        # "Done." meant that a process had appeared: one an antivirus ended a second later counted
        text = read("install.ps1")
        start = text.index("$since = Get-XrnNow\n& (Join-Path $PSScriptRoot 'start.ps1')")
        self.assertEqual(text.count("start.ps1')"), 1)
        wait = text.index("$posted = Wait-XrnPost $since", start)
        done = text.index("$done = $posted -eq 'ok'", wait)
        self.assertLess(done, text.index('if ($done) { Write-Host "`nDone.'))
        self.assertIn("if (-not $done) { exit 1 }", text[done:])

    @unittest.skipUnless(PWSH, "pwsh is not installed")
    def test_waiting_for_the_first_post(self):
        common = read("common.ps1")
        body = common[common.index("function Get-XrnNow"):common.index("function Test-XrnElevated")]
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "wait.ps1")
            with open(script, "w", encoding="utf-8") as f:
                f.write("$XrnHome = $env:CASE_HOME\n"
                        "function Get-XrnProcesses($Role) { if ($env:CASE_RUNS) { 'agent' } }\n"
                        "function Start-Sleep($Seconds) {}\n" + body +
                        "Write-Host (Wait-XrnPost 1800000000.5 1)\n")

            def waited(runs, state):
                path = os.path.join(folder, "hub-state.json")
                if os.path.exists(path):
                    os.remove(path)
                if state:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(state)
                r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", script], text=True, timeout=60,
                                   env=dict(os.environ, CASE_HOME=folder, CASE_RUNS=runs), capture_output=True)
                self.assertEqual("", r.stderr)
                return r.stdout.strip()

            def state(hub, at):
                return json.dumps({"hub": hub, "code": 200, "at": at})

            self.assertEqual("ok", waited("1", state("ok", 1800000003.25)))
            self.assertEqual("silent", waited("1", state("ok", 1799999000.0)))   # the last run's
            self.assertEqual("silent", waited("1", None))
            self.assertEqual("silent", waited("1", '{"hub": "o'))
            self.assertEqual("refused", waited("1", state("refused", 1800000003.25)))
            self.assertEqual("unreachable", waited("1", state("unreachable", 1800000003.25)))
            self.assertEqual("stopped", waited("", state("unreachable", 1800000003.25)))

    def test_a_hub_on_this_pc_is_asked_after_it_starts(self):
        text = read("install.ps1")
        self.assertIn("$checkAfterStart = $WithHub -and $uri.IsLoopback", text)
        after = text.index("if ($checkAfterStart) {")
        self.assertLess(text.index("& (Join-Path $PSScriptRoot 'start.ps1')"), after)
        self.assertIn("Test-XrnToken $url $token $device", text[after:after + 400])
        self.assertIn("Show-XrnToken $check.Result", text[after:after + 600])

    def test_status_shows_how_the_hub_last_answered_the_agent_itself(self):
        text = read("status.ps1")
        self.assertIn("Join-Path $XrnHome 'hub-state.json'", text)
        self.assertIn("ConvertFrom-Json", text)
        self.assertIn("FromUnixTimeSeconds", text)

    def test_status_checks_the_token_not_only_healthz(self):
        text = read("status.ps1")
        self.assertIn("Test-XrnToken $hub $token", text)
        self.assertIn("$token = Read-XrnConfigSecret 'token'", text)
        self.assertNotIn("/healthz", "".join(line for _, line in code_lines(os.path.join(WINDOWS, "status.ps1"))))


SETTINGS = r"""
$ErrorActionPreference = 'Stop'
$HubUrl, $DeviceToken, $DeviceName, $Reconfigure, $WithHub, $HubPort = $null, $null, $null, $false, $false, 5240
$XrnConfig = $env:CASE_CONFIG
$case = $env:CASE | ConvertFrom-Json
if ($case.HubUrl) { $HubUrl = $case.HubUrl }
if ($case.DeviceToken) { $DeviceToken = $case.DeviceToken }
$script:asked = @()
$script:answers = New-Object System.Collections.Queue (, @($case.answers))
function Read-Host($Prompt) {
    $script:asked += "$Prompt"
    if ($script:answers.Count) { $script:answers.Dequeue() } else { '' }
}
function Get-XrnTasks { if ($case.installed) { 'xrnmoni agent' } }
function Read-XrnConfigValue($Key) { if ($case.installed) { $case.installed.$Key } }
function Read-XrnConfigSecret($Key) { Read-XrnConfigValue $Key }
function Show-XrnToken($Result) { Write-Host "said: $Result" }
function Test-XrnToken($Hub, $Token, $Device) {
    # the hub at good.example takes one token; web.example is a web page; nothing else answers
    $result = 'unreachable'
    if ($Hub -eq 'https://web.example') { $result = 'wrong address' }
    if ($Hub -eq 'https://good.example/xrnmoni') {
        $result = 'refused'
        if ($Token -eq 'xrnmoni_good') { $result = 'accepted' }
    }
    [pscustomobject]@{ Result = $result; Device = $(if ($result -eq 'accepted') { 'den-pc' }) }
}
"""


@unittest.skipUnless(PWSH, "pwsh is not installed")
class AsksAgainTest(unittest.TestCase):
    """install.ps1's settings step, run with a made-up hub and typed answers. A double-click can't
    pass -Reconfigure, so what the hub doesn't take has to be asked for again there and then."""

    HUB, GOOD = "https://good.example/xrnmoni", "xrnmoni_good"

    def settle(self, *answers, installed=None, **given):
        text = read("install.ps1")
        step = text[text.index("function Step("):text.index("# --- 1. Python")]
        step = "\n".join(line for line in step.splitlines() if "Test-XrnElevated" not in line)
        script = SETTINGS + step + "\nWrite-Host \"left: $url $token $device; asked $($script:asked.Count)\"\n"
        with tempfile.TemporaryDirectory() as folder:
            config = os.path.join(folder, "config.toml")
            if installed:
                open(config, "w").close()
            path = os.path.join(folder, "settings.ps1")
            with open(path, "w", encoding="utf-8") as f:
                f.write(script)
            env = dict(os.environ, CASE_CONFIG=config, COMPUTERNAME="DESKTOP-1",
                       CASE=json.dumps(dict(given, answers=answers, installed=installed)))
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", path], env=env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual("", r.stderr)
        return r.returncode, r.stdout

    def test_a_first_install_that_gets_it_right(self):
        code, out = self.settle(self.HUB, self.GOOD)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 2"), (code, out.strip().splitlines()[-1]))

    def test_an_address_that_does_not_answer_is_asked_for_again(self):
        # a mistyped name used to be written to config.toml, and "Done." followed
        code, out = self.settle("https://goood.example/xrnmoni", self.GOOD, "", "https://web.example", self.HUB)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 5"), (code, out.strip().splitlines()[-1]))
        self.assertEqual(2, out.count("said: unreachable"))
        self.assertEqual(1, out.count("said: wrong address"))

    def test_the_address_is_taken_as_it_is_copied_from_the_browser_or_typed(self):
        # The Get page's own address was answered with "not an xrnmoni hub: the Get page shows its address".
        for typed in (self.HUB + "/get", self.HUB + "/get#ABCD-2345", self.HUB + "/get/?x=1", self.HUB + "/",
                      "good.example/xrnmoni", " good.example/xrnmoni/get "):
            with self.subTest(typed=typed):
                code, out = self.settle(typed, self.GOOD)
                self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 2"), (code, out.strip().splitlines()[-1]))
                code, out = self.settle(HubUrl=typed, DeviceToken=self.GOOD)
                self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 0"), (code, out.strip().splitlines()[-1]))

    def test_a_refused_token_is_asked_for_again(self):
        code, out = self.settle(self.HUB, "xrnmoni_goo", self.GOOD)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 3"), (code, out.strip().splitlines()[-1]))

    def test_an_update_whose_token_was_revoked_asks_for_a_new_one(self):
        # "run install.bat -Reconfigure", it said, which a double-click can't do
        old = {"server_url": self.HUB, "token": "xrnmoni_old", "device": "den-pc"}
        code, out = self.settle(self.GOOD, installed=old)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 1"), (code, out.strip().splitlines()[-1]))

    def test_an_update_that_is_still_right_asks_nothing(self):
        old = {"server_url": self.HUB, "token": self.GOOD, "device": "den-pc"}
        code, out = self.settle(installed=old)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 0"), (code, out.strip().splitlines()[-1]))

    def test_the_setup_code_is_told_from_the_token(self):
        code, out = self.settle(self.HUB, "abcd-2345", self.GOOD)
        self.assertIn("type it on the Get page", out)
        self.assertEqual((0, f"left: {self.HUB} {self.GOOD} den-pc; asked 3"), (code, out.strip().splitlines()[-1]))

    def test_it_gives_up_with_nothing_changed_and_never_asks_for_what_was_given(self):
        code, out = self.settle(self.HUB, "xrnmoni_goo")          # no other token typed
        self.assertEqual(1, code)
        self.assertIn("Nothing was installed. Copy the token again", out)
        code, out = self.settle(HubUrl="https://goood.example", DeviceToken=self.GOOD)
        self.assertEqual(1, code)
        self.assertIn("Nothing was installed. https://goood.example does not answer", out)
        code, out = self.settle(HubUrl=self.HUB, DeviceToken="xrnmoni_goo")
        self.assertEqual(1, code)
        self.assertNotIn("left:", out)
        old = {"server_url": "https://gone.example", "token": self.GOOD, "device": "den-pc"}
        code, out = self.settle(installed=old)                    # Enter, Enter, ...
        self.assertEqual(1, code)
        self.assertIn("Nothing was changed: xrnmoni goes on as before", out)


class UpdateThatFailsTest(unittest.TestCase):
    """An update turns the logon tasks off while it replaces the program. Whatever ends it halfway
    must turn them on again: they stayed off, and the PC recorded nothing until somebody saw it."""

    STUBS = r"""
$ErrorActionPreference = 'Stop'
$did = New-Object System.Collections.ArrayList
$hadTasks = $true
function Get-XrnTasks { [pscustomobject]@{ TaskName = 'xrnmoni agent' } }
function Enable-ScheduledTask($TaskName) { Write-Host "enabled $TaskName" }
function Start-ScheduledTask($TaskName) { Write-Host "started $TaskName" }
"""

    def stopped_by(self, line):
        text = read("install.ps1")
        head = text[text.index("function Step("):text.index('# "Run as administrator" in the child')]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "stopped.ps1")
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.STUBS + head + "\n" + line + "\nWrite-Host 'went on'\n")
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", path],
                               capture_output=True, text=True, timeout=60)
        self.assertEqual("", r.stderr)
        self.assertNotIn("went on", r.stdout)
        return r.returncode, r.stdout

    @unittest.skipUnless(PWSH, "pwsh is not installed")
    def test_the_tasks_are_turned_on_again(self):
        for line in ("$script:tasksOff = $true; throw 'a file is in use'",
                     "$script:tasksOff = $true; Get-Item -LiteralPath 'no such file'",
                     "$script:tasksOff = $true; Fail 'Installing the Python packages failed'"):
            with self.subTest(line=line):
                code, out = self.stopped_by(line)
                self.assertEqual(1, code)
                self.assertEqual(1, out.count("enabled xrnmoni agent"))
                self.assertEqual(1, out.count("started xrnmoni agent"))
        code, out = self.stopped_by("throw 'before anything was changed'")
        self.assertEqual(1, code)
        self.assertNotIn("enabled", out)
        self.assertNotIn("on again", out)

    def test_every_way_out_goes_through_it(self):
        text = read("install.ps1")
        off = text.index("$script:tasksOff = $true")
        self.assertLess(off, text.index("Disable-ScheduledTask"))
        # registered again, they are on
        self.assertLess(text.index("Register-XrnTask $XrnAgentTask"), text.index("$script:tasksOff = $false   #"))
        middle = text[off:text.index("$script:tasksOff = $false   #")]
        self.assertNotRegex(middle, r"\bexit\b")

    def test_install_bat_opened_inside_the_zip_says_to_extract_it(self):
        # Explorer unpacks only the file double-clicked: PowerShell then said that install.ps1
        # "does not exist", in red, and the window waited for a key.
        lines = [line.strip() for _, line in code_lines(os.path.join(WINDOWS, "install.bat"))]
        self.assertTrue(lines[1].startswith('if not exist "%~dp0install.ps1" (echo Extract the zip first'))
        self.assertTrue(lines[1].endswith("& pause& exit /b 1)"))
        self.assertEqual(1, lines[1].count(")"))      # a ) in the text would end the block
        self.assertIn("install.ps1\" %*", lines[2])

    def test_folders_are_replaced_file_by_file(self):
        # Remove-Item stopped at the first file in use, with the rest of the program already gone
        text = read("install.ps1")
        for folder in ("$XrnApp", "$XrnExtension", "$XrnBin"):
            self.assertNotIn(f"if (Test-Path {folder}) {{ Remove-Item -Recurse -Force {folder} }}", text)
        body = read("common.ps1")
        body = body[body.index("function Copy-XrnFolder"):]
        body = body[:body.index("\n}\n")]
        for part in ("'robocopy.exe'", "'/MIR'", "'/R:5', '/W:2'", "$r.Code -ge 8", "throw ", "| Unblock-File"):
            self.assertIn(part, body)


@unittest.skipUnless(PWSH, "pwsh is not installed")
class UpdaterTest(unittest.TestCase):
    """update.ps1 against a made-up hub and a package whose install.ps1 only says it ran."""

    TOKEN = "xrnmoni_good"

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.temp = os.path.join(self.dir, "temp")
        self.package = self.zip({"xrnmoni-windows/windows/install.ps1":
                                 "Write-Host \"installer ran in $PSScriptRoot\"; exit [int]$env:CASE_INSTALL\n"})
        self.files, self.seen = [self.file("xrnmoni-windows-1.10.0.zip")], []
        test = self

        class Hub(BaseHTTPRequestHandler):
            def do_GET(self):
                test.seen.append(self.path)
                status, body = 404, b"no"
                if self.path == "/xrnmoni/api/downloads":
                    status, body = 401, b"bad token"
                    if self.headers["Authorization"] == f"Bearer {test.TOKEN}":
                        status = 200
                        body = json.dumps(test.files if isinstance(test.files, dict) else {"files": test.files}).encode()
                elif self.path.startswith("/xrnmoni/downloads/xrnmoni-windows"):
                    status, body = 200, test.package
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream" if "?k=" in self.path else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.hub = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
        threading.Thread(target=self.hub.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.hub.server_close)
        self.addCleanup(self.hub.shutdown)

    def zip(self, files):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for name, text in files.items():
                z.writestr(name, text)
        return out.getvalue()

    def file(self, name, **changed):
        return dict({"name": name, "kind": "Windows", "size": len(self.package),
                     "sha256": hashlib.sha256(self.package).hexdigest(),
                     "href": f"downloads/{name}?k=1830000000.0123456789abcdef"}, **changed)

    def update(self, token=TOKEN, have="1.9.0", install=0, url=None):
        scripts_dir = os.path.join(self.dir, "windows")
        config, home = os.path.join(self.dir, "config.toml"), os.path.join(self.dir, "home")
        for folder in (scripts_dir, self.temp, os.path.join(home, "extension")):
            os.makedirs(folder, exist_ok=True)
        url = url or f"http://127.0.0.1:{self.hub.server_address[1]}/xrnmoni"
        with open(config, "w", encoding="utf-8") as f:
            f.write(f'server_url = "{url}"\ntoken = "{token}"\n')
        with open(os.path.join(home, "extension", "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"version": have}, f)
        shutil.copy(os.path.join(WINDOWS, "update.ps1"), scripts_dir)
        with open(os.path.join(scripts_dir, "common.ps1"), "w", encoding="utf-8") as f:
            f.write("\n".join(line for line in read("common.ps1").splitlines() if not line.startswith("$XrnStartup")) +
                    "\n$XrnConfig, $XrnExtension = $env:CASE_CONFIG, (Join-Path $env:CASE_HOME 'extension')\n"
                    "$XrnHubScript = Join-Path $env:CASE_HOME 'no-hub'\n"
                    "function Test-XrnElevated { $false }\n")
        env = dict(os.environ, CASE_CONFIG=config, CASE_HOME=home, CASE_INSTALL=str(install),
                   LOCALAPPDATA=self.dir, APPDATA=self.dir, TMPDIR=self.temp, TEMP=self.temp, TMP=self.temp)
        if os.name != "nt":   # its installer runs in powershell.exe, which is pwsh here
            bin_dir = os.path.join(self.dir, "bin")
            os.makedirs(bin_dir, exist_ok=True)
            with open(os.path.join(bin_dir, "powershell.exe"), "w", encoding="utf-8") as f:
                f.write(f'#!/bin/sh\nexec "{PWSH}" "$@"\n')
            os.chmod(f.name, 0o755)
            env["PATH"] = bin_dir + os.pathsep + env["PATH"]
        r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", os.path.join(scripts_dir, "update.ps1")],
                           env=env, capture_output=True, text=True, timeout=90)
        self.assertEqual("", r.stderr)
        self.assertEqual([], [n for n in os.listdir(self.temp) if n.startswith("xrnmoni")])   # nothing left behind
        return r.returncode, r.stdout

    def test_a_newer_package_is_fetched_checked_and_installed(self):
        code, out = self.update()          # 1.10.0 is newer than 1.9.0
        self.assertEqual(0, code, out)
        self.assertIn("installer ran in", out)
        self.assertIn("xrnmoni 1.10.0 is on this PC.", out)

    def test_the_same_or_an_older_one_is_left(self):
        for have in ("1.10.0", "2.0.0"):
            code, out = self.update(have=have)
            self.assertEqual((0, f"Up to date: xrnmoni {have}."), (code, out.strip()))
        self.assertEqual({"/xrnmoni/api/downloads"}, set(self.seen))

    def test_a_download_that_is_not_the_listed_file_is_not_run(self):
        self.files = [self.file("xrnmoni-windows-1.10.0.zip", sha256="0" * 64)]
        code, out = self.update()
        self.assertEqual(1, code)
        self.assertIn("SHA-256 differs", out)
        self.assertNotIn("installer ran", out)

    def test_nothing_is_fetched_from_anywhere_else(self):
        for href in ("https://other.example/downloads/xrnmoni-windows-1.10.0.zip?k=1.a",
                     "//other.example/xrnmoni-windows-1.10.0.zip?k=1.a", "downloads/../../x.zip?k=1.a"):
            self.files = [self.file("xrnmoni-windows-1.10.0.zip", href=href)]
            code, out = self.update()
            self.assertEqual(1, code)
            self.assertIn("not one this version understands", out)
        self.assertEqual({"/xrnmoni/api/downloads"}, set(self.seen))

    def test_a_plain_http_hub_that_isnt_this_pc_is_asked_nothing(self):
        for url in ("http://192.0.2.7:5240/xrnmoni", "HTTP://hub.invalid/xrnmoni", "http://localhost.hub.invalid"):
            code, out = self.update(url=url)
            self.assertEqual((1, 1), (code, len(out.strip().splitlines())), out)
            self.assertIn("is plain HTTP", out)
        # https is never held up by it, whatever the address; nor is a hub on this PC
        for url in ("https://hub.invalid/xrnmoni", "HTTPS://127.0.0.1:9/xrnmoni", "http://localhost:9", "http://[::1]:9"):
            self.assertNotIn("plain HTTP", self.update(url=url)[1])

    def test_what_it_says_when_it_cannot(self):
        self.assertIn("refuses this PC's token", self.update(token="xrnmoni_old")[1])
        self.assertIn("No answer from the hub", self.update(url="http://127.0.0.1:9/xrnmoni")[1])
        code, out = self.update(install=1)
        self.assertEqual(1, code)
        self.assertIn("The update is not finished", out)
        self.files = [self.file("xrnmoni-windows.zip")]
        self.assertIn("has no version in its name", self.update()[1])
        self.files = []
        self.assertIn("no Windows file", self.update()[1])
        self.files = {"hello": "a page of something else"}
        self.assertIn("not as an xrnmoni hub", self.update()[1])


class PlainHttpTest(unittest.TestCase):
    def test_the_updater_refuses_plain_http_before_it_asks_anything(self):
        # The package and the SHA-256 it is checked against came over the same plain connection:
        # anyone on the way could swap both, and the update ran.
        code = "".join(line for _, line in code_lines(os.path.join(WINDOWS, "update.ps1")))
        rule = "if ($url -match '^\\s*http:' -and -not ([Uri]$url).IsLoopback) {\n    Fail "
        self.assertIn(rule, code)
        for later in ("Read-XrnConfigSecret", "Invoke-WebRequest"):
            self.assertLess(code.index(rule), code.index(later))
        self.assertNotRegex("https://hub.example/xrnmoni", r"(?i)^\s*http:")   # an https hub never meets the rest
        self.assertIn("if ($uri.Scheme -eq 'http' -and -not $uri.IsLoopback)", read("install.ps1"))   # the same rule


class UpdateBatTest(unittest.TestCase):
    def test_one_line_away_from_the_folder_it_replaces(self):
        # cmd reads a .bat on from where it was after each command, and this one is replaced meanwhile
        lines = [line.strip() for _, line in code_lines(os.path.join(WINDOWS, "update.bat"))]
        self.assertEqual(2, len(lines))
        # and it looks for a bare "powershell" in the folder it is in first: %TEMP%, where anything lands
        self.assertTrue(lines[1].startswith('cd /d "%TEMP%" & "%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '))
        self.assertTrue(lines[1].endswith('-File "%~dp0update.ps1" & pause & exit /b'))


class TokenAtRestTest(unittest.TestCase):
    """The device token and the bridge secret are written sealed with DPAPI for the child's
    Windows account, "dpapi:" and base64, so opening config.toml in Notepad shows neither. They
    were plain text there. (A program run in that account can still unseal them.)"""

    def function(self, name):
        common = read("common.ps1")
        body = common[common.index(f"function {name}"):]
        return body[:body.index("\n}\n") + 3]

    def test_common_seals_and_unseals_for_this_account_in_powershell_5_1(self):
        for name, call in (("Protect-XrnText", "[Security.Cryptography.ProtectedData]::Protect("),
                           ("Unprotect-XrnText", "[Security.Cryptography.ProtectedData]::Unprotect(")):
            with self.subTest(name=name):
                body = self.function(name)
                # Windows PowerShell 5.1 has ProtectedData only once System.Security is loaded
                self.assertLess(body.index("Add-Type -AssemblyName System.Security"), body.index(call))
                self.assertIn("[Security.Cryptography.DataProtectionScope]::CurrentUser", body)
                self.assertIn("'dpapi:'", body)
        self.assertIn("StartsWith('dpapi:', [StringComparison]::Ordinal)", self.function("Unprotect-XrnText"))
        self.assertIn("Unprotect-XrnText (Read-XrnConfigValue $Key)", self.function("Read-XrnConfigSecret"))

    def test_the_agent_reads_the_same_prefix(self):
        sys.path.insert(0, os.path.join(ROOT, "agent"))
        import agent
        self.assertEqual(agent.PROTECTED, "dpapi:")

    def test_install_writes_both_sealed_and_reads_them_unsealed(self):
        text = read("install.ps1")
        self.assertIn("token = ConvertTo-TomlString (Protect-XrnText $token)", text)
        self.assertIn("bridge_secret = ConvertTo-TomlString (Protect-XrnText $secret)", text)
        self.assertIn("$token = Read-XrnConfigSecret 'token'", text)
        self.assertIn("$secret = Read-XrnConfigSecret 'bridge_secret'", text)
        # the secret to paste into the extension is the plain one, not what the file holds
        self.assertIn("as the Secret:  $secret", text)

    def test_no_script_reads_them_as_plain_values(self):
        for path in scripts("*.ps1"):
            text = "".join(line for _, line in code_lines(path))
            with self.subTest(script=os.path.basename(path)):
                self.assertNotRegex(text, r"Read-XrnConfigValue\s+'(token|bridge_secret)'")


class BrowserBridgeTest(unittest.TestCase):
    """The agent takes the extension's posts only with bridge_secret and from bridge_origins,
    so the installer has to write both, or website time is never recorded."""

    def test_installer_writes_a_secret_and_the_origins(self):
        text = read("install.ps1")
        self.assertIn("if (-not $secret) { $secret = New-XrnSecret }", text)
        self.assertIn("bridge_secret = ConvertTo-TomlString (Protect-XrnText $secret)", text)
        self.assertIn("bridge_origins = '[' +", text)
        self.assertIn("[string[]]$BridgeOrigin", text)

    def test_extension_is_loaded_from_a_folder_that_stays_put(self):
        self.assertIn("$XrnExtension = Join-Path $XrnHome 'extension'", read("common.ps1"))
        text = read("install.ps1")
        self.assertIn("Copy-XrnFolder $extSource $XrnExtension", text)

    def test_installer_lists_the_id_the_manifest_key_gives(self):
        # The manifest has a "key", so Chrome, Edge and Brave name the extension after that
        # key wherever its folder is. The installer listed a hash of the folder's path
        # instead, an origin the browser never uses, and every post was refused with 403.
        common = read("common.ps1")
        body = common[common.index("function Get-XrnExtensionId"):]
        body = body[:body.index("\n}") + 2]
        self.assertIn("ConvertFrom-Json", body)
        self.assertIn("[Convert]::FromBase64String($manifest.key)", body)
        self.assertIn("SHA256", body)
        self.assertNotIn("GetFullPath", body)           # not the folder's path
        text = read("install.ps1")
        self.assertIn("$chromium = 'chrome-extension://' + (Get-XrnExtensionId $XrnExtension)", text)
        self.assertNotIn("Get-UnpackedExtensionId", common + text)
        self.assertIn(f"`chrome-extension://{chromium_id()}`", read("README-WINDOWS.md"))

    def test_ci_posts_from_the_origin_chrome_really_uses(self):
        # The windows job used to pass the origin it then posted from (-BridgeOrigin), so it
        # passed whatever the installer listed for the extension itself.
        spec = importlib.util.spec_from_file_location("ci_check", os.path.join(WINDOWS, "ci", "check.py"))
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        self.assertEqual(check.chromium_origin(), "chrome-extension://" + chromium_id())
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            ci = f.read()
        self.assertNotRegex(ci, r"-BridgeOrigin\s+['\"]?chrome-extension://")
        self.assertIn("check.py bridge", ci)


with open(os.path.join(ROOT, "server", "xrnmoni.py"), encoding="utf-8") as f:
    HUB_REFUSES_A_NAME_IN_USE = "is in use" in f.read()   # and has --again for it


class HubTokenTest(unittest.TestCase):
    """-WithHub makes this PC's token on its own hub."""

    @unittest.skipUnless(HUB_REFUSES_A_NAME_IN_USE, "this hub takes any name again")
    def test_a_reinstall_that_kept_the_hubs_data_gets_a_token(self):
        # uninstall.ps1 can leave the hub's data with no config: the name is in use there, and the
        # install stopped at "Could not make a device token".
        call = re.search(r"Invoke-Native \$XrnVenvPy @\((\$XrnHubScript, 'token', 'add'.*?)\)", read("install.ps1"))[1]
        with tempfile.TemporaryDirectory() as data:
            values = {"$XrnHubScript": os.path.join(ROOT, "server", "xrnmoni.py"), "$device": "den-pc", "$XrnHubData": data}
            args = [values.get(a.strip()) or a.strip().strip("'") for a in call.split(",")]
            tokens = []
            for _ in range(2):
                r = subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=60)
                self.assertEqual(0, r.returncode, r.stdout + r.stderr)
                tokens += [line for line in r.stdout.splitlines() if line.startswith("xrnmoni_")]
        self.assertEqual(2, len(set(tokens)))

    def test_it_asks_for_a_token_though_the_name_is_in_use(self):
        self.assertIn("@($XrnHubScript, 'token', 'add', $device, '--again', '--data', $XrnHubData)", read("install.ps1"))


class HubOptionsTest(unittest.TestCase):
    """-WithHub runs server/xrnmoni.py with options the scripts and the guide name."""

    def hub_options(self):
        found = set()
        for sub in ([], ["user"], ["token"]):
            r = subprocess.run([sys.executable, os.path.join(ROOT, "server", "xrnmoni.py"), *sub, "--help"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(0, r.returncode, r.stderr)
            found |= set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", r.stdout))
        return found

    def test_every_hub_option_mentioned_exists(self):
        # install.ps1 and the guide told people to add -HubArgs '--insecure-cookie', which the
        # hub doesn't have: argparse exits with 2, so the hub task never came up.
        mentioned = {}
        paths = scripts("*.ps1", "*.bat", "*.md") + [os.path.join(ROOT, ".github", "workflows", "ci.yml")]
        for path in paths:
            with open(path, encoding="utf-8-sig") as f:
                for n, line in enumerate(f, 1):
                    if re.search(r"(?i)xrnmoni\.py|XrnHubScript|HubArgs", line):
                        for opt in re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", line):
                            mentioned.setdefault(opt, []).append(f"{os.path.basename(path)}:{n}")
        self.assertIn("--data", mentioned)   # the scan sees them
        if not HUB_REFUSES_A_NAME_IN_USE:
            mentioned.pop("--again", None)
        known = self.hub_options()
        self.assertEqual({}, {o: where for o, where in mentioned.items() if o not in known})


class LogonTaskTest(unittest.TestCase):
    """The logon task: this user only, not elevated, no window, no time limit, restarts."""

    def setUp(self):
        text = read("install.ps1")
        self.task = text[text.index("function Register-XrnTask"):]

    def test_runs_as_this_user_when_logged_on_without_elevation(self):
        self.assertIn("-LogonType Interactive -RunLevel Limited", self.task)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn -User $user", self.task)

    def test_no_time_limit_and_comes_back_after_a_crash(self):
        for setting in ("-ExecutionTimeLimit ([TimeSpan]::Zero)", "-RestartCount 999",
                        "-MultipleInstances IgnoreNew", "-RepetitionInterval (New-TimeSpan -Minutes 5)",
                        "-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries"):
            self.assertIn(setting, self.task)

    def test_starts_pythonw_with_the_launcher_not_a_console(self):
        self.assertIn("$agentExe = $XrnPythonw", self.task)
        self.assertIn("$XrnPythonw   = Join-Path $XrnVenv 'Scripts\\pythonw.exe'", read("common.ps1"))
        self.assertIn("$agentArgs = \"`\"$XrnLauncher`\" --config `\"$XrnConfig`\"\"", self.task)
        self.assertNotRegex(self.task, r"(?i)-Execute\s+['\"]?powershell")


class StopOnlyOurOwnTest(unittest.TestCase):
    """stop and uninstall end xrnmoni's processes and nothing else."""

    def test_never_by_image_name(self):
        # `taskkill /f /im pythonw.exe` ended every Python program on the PC.
        for path in scripts("*.ps1", "*.bat"):
            text = "".join(line for _, line in code_lines(path))
            with self.subTest(script=os.path.basename(path)):
                self.assertNotRegex(text, r"(?i)taskkill[^\n]*/im\b")
                self.assertNotRegex(text, r"(?i)Stop-Process\s+-Name|Get-Process\s+[\w*]*python[^\n]*\|\s*Stop-Process")

    def test_processes_are_ours_by_exact_path(self):
        common = read("common.ps1")
        body = common[common.index("function Get-XrnProcesses"):common.index("function Test-SameProcess")]
        self.assertIn("$exe -ieq $XrnExe", body)
        self.assertIn("Test-XrnPath $cmd $XrnLauncher", body)
        self.assertIn("Test-XrnPath $cmd $XrnHubScript", body)
        stop = common[common.index("function Stop-XrnProcesses"):]
        self.assertIn("'taskkill.exe' @('/pid'", stop)          # politely, by id
        self.assertIn("if (Test-SameProcess $p)", stop)         # never a reused id
        for name in ("stop.ps1", "uninstall.ps1"):
            self.assertIn("Stop-XrnProcesses", read(name))

    def test_stop_keeps_the_task_from_starting_it_again(self):
        text = read("stop.ps1")
        self.assertLess(text.index("Disable-ScheduledTask"), text.index("Stop-XrnProcesses"))
        self.assertIn("Enable-ScheduledTask", read("start.ps1"))

    def test_uninstall_removes_tasks_program_and_venv_and_data_only_when_asked(self):
        text = read("uninstall.ps1")
        self.assertIn("Unregister-ScheduledTask", text)
        self.assertIn("$gone = @($XrnApp, $XrnVenv, $XrnBin, $XrnExtension, $XrnAgentPid)", text)
        self.assertIn("if ($RemoveData) { $gone = @($XrnHome, $XrnConfDir) }", text)
        self.assertIn("Set-Location $env:TEMP", text)

    def test_scripts_are_ascii(self):
        # Windows PowerShell 5.1 reads a script without a BOM in the ANSI code page.
        for path in scripts("*.ps1", "*.bat"):
            with self.subTest(script=os.path.basename(path)):
                with open(path, "rb") as f:
                    f.read().decode("ascii")


class ExeTest(unittest.TestCase):
    """xrnmoni-agent.exe: the agent with Python inside, so the PC needs none. CI builds it."""

    def test_spec_builds_a_windowed_launcher(self):
        spec = read("xrnmoni-agent.spec")
        compile(spec, "xrnmoni-agent.spec", "exec")
        self.assertIn('[os.path.join(SPECPATH, "launcher.py")]', spec)   # logs, pid, clean stop
        self.assertIn('pathex=[os.path.join(ROOT, "agent")]', spec)
        self.assertIn("console=False", spec)
        self.assertIn('name="xrnmoni-agent"', spec)
        self.assertIn("COLLECT(", spec)   # one folder: no unpacking to %TEMP%, one process

    def test_build_script_runs_pyinstaller_on_the_spec(self):
        text = read("build-exe.ps1")
        self.assertIn("-m PyInstaller", text)
        self.assertIn("'xrnmoni-agent.spec'", text)

    def test_the_package_carries_the_admin_scripts(self):
        # private-windows.ps1 lives in windows/admin/, so the package a parent copies to the child's
        # PC must include it; the top-level file copy above would miss the subfolder.
        self.assertTrue(os.path.isfile(os.path.join(WINDOWS, "admin", "private-windows.ps1")))
        self.assertTrue(os.path.isfile(os.path.join(WINDOWS, "admin", "private-windows.bat")))
        text = read("build-exe.ps1")
        self.assertRegex(text, r"Join-Path \$PSScriptRoot 'admin'")
        self.assertRegex(text, r"Copy-Item -Recurse \$admin")

    def test_the_private_windows_step_raises_itself_and_is_not_installed(self):
        # The step needs an administrator, and the guide said to open PowerShell with Run as
        # administrator and type a path into the package. A double-click does it; but installed
        # in the child's folder, as it was, it could be changed there before a parent ran it.
        path = os.path.join(WINDOWS, "admin", "private-windows.bat")
        with open(path, "rb") as f:
            raw = f.read()
        raw.decode("ascii")
        bat = raw.decode("ascii")
        lines = [line for _, line in code_lines(path)]
        self.assertEqual(lines[0].strip(), "@echo off")
        self.assertIn('set "XRN_PS1=%~dp0private-windows.ps1"', bat)      # its own folder
        self.assertIn('set "XRN_ARGS=%*"', bat)                           # -Undo, -Status
        elevate = next(line for line in lines if "-Verb RunAs" in line)
        self.assertIn("Start-Process -FilePath powershell.exe -Verb RunAs -Wait", elevate)
        self.assertIn("'-NoProfile -ExecutionPolicy Bypass -File ' + $q + $env:XRN_PS1 + $q", elevate)
        self.assertIn("catch {", elevate)                                 # UAC said no
        self.assertNotIn('\\"', elevate)   # no quotes inside cmd's quotes: [char]34 instead
        self.assertEqual(elevate.count('"'), 2)
        self.assertIn('powershell -NoProfile -ExecutionPolicy Bypass -File "%XRN_PS1%" -Status', bat)
        self.assertEqual(lines[-1].strip(), "pause")
        self.assertNotRegex(bat, r"(?im)^\s*(goto|:\w)")   # LF line endings: no labels to miss
        ps1 = read(os.path.join("admin", "private-windows.ps1"))
        self.assertIn("private-windows.bat", ps1)
        text = "".join(line for _, line in code_lines(os.path.join(WINDOWS, "install.ps1")))
        self.assertIn(self.leftovers(), text)                  # the only place it is named in:
        self.assertNotRegex(text.replace(self.leftovers(), ""), r"windows\\admin|private-windows")
        # and the folder it lies in is copied without the folders in it
        self.assertIn("Copy-XrnFolder (Join-Path $src $d) (Join-Path $XrnApp $d) @('/LEV:1',", text)

    def test_the_private_windows_step_stops_in_one_line_without_an_administrator(self):
        # In the child's standard account Windows asked for an administrator's password, and with it
        # ran the file lying there, which the child could have changed. Refusing the question went on
        # to list every browser, as if something had been done.
        path = os.path.join(WINDOWS, "admin", "private-windows.bat")
        lines = [line.strip() for _, line in code_lines(path)]
        change = lines.index('if /i not "%~1"=="-Status" (')
        groups, standard = lines[change + 1:change + 3]
        # Listed for an administrator who isn't raised too (used to deny only), so by number and not
        # by IsInRole; by full path, not whatever whoami lies in the folder.
        self.assertEqual(r'"%SystemRoot%\System32\whoami.exe" /groups /fo csv /nh | '
                         r'"%SystemRoot%\System32\findstr.exe" /l /c:"S-1-5-32-544" >nul', groups)
        self.assertEqual("if errorlevel 1 (", standard)
        self.assertEqual(["echo Nothing changed: sign in to your own administrator account and run this there.",
                          "pause", "exit /b 1", ")"], lines[change + 3:change + 7])
        asks = next(n for n, line in enumerate(lines) if "-Verb RunAs" in line)
        self.assertLess(change + 6, asks)
        self.assertRegex(lines[asks], r"catch \{ Write-Host 'Nothing changed: [^']+' -ForegroundColor Red; exit 1223 \}\"$")
        self.assertEqual(["if errorlevel 1223 (", "pause", "exit /b 1", ")", ")"], lines[asks + 1:asks + 6])
        # -Status is past all that: it asks for no rights, and is shown after a change.
        self.assertEqual(['powershell -NoProfile -ExecutionPolicy Bypass -File "%XRN_PS1%" -Status', "pause"],
                         lines[asks + 6:])
        # A bracket in what a block echoes would end the block.
        for line in lines[change:]:
            if line.startswith("echo "):
                self.assertNotRegex(line, r"[()]")

    @staticmethod
    def leftovers():
        """install.ps1's part that takes away what an earlier installer left."""
        text = read("install.ps1")
        start = text.index("foreach ($name in 'private-windows.bat', 'private-windows.ps1') {")
        return text[start:text.index("\n}\n", start) + 3]

    @unittest.skipUnless(PWSH, "pwsh is not installed")
    def test_an_update_takes_away_the_private_windows_step_an_earlier_one_left(self):
        app = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, app, True)
        admin = os.path.join(app, "windows", "admin")
        run = [PWSH, "-NoProfile", "-NonInteractive", "-Command",
               "$ErrorActionPreference = 'Stop'; $XrnApp = $env:CASE_APP\n" + self.leftovers()]
        for left in (("private-windows.bat", "private-windows.ps1", "mine.txt"), ("private-windows.ps1",), (), None):
            shutil.rmtree(admin, True)
            if left is not None:      # None: not even the folder
                os.makedirs(admin)
            for name in left or ():
                with open(os.path.join(admin, name), "w", encoding="utf-8") as f:
                    f.write("changed\n")
            r = subprocess.run(run, env=dict(os.environ, CASE_APP=app), capture_output=True, text=True, timeout=60)
            self.assertEqual((0, "", ""), (r.returncode, r.stdout, r.stderr), left)
            there = os.listdir(admin) if os.path.isdir(admin) else None
            self.assertEqual(None if left is None else [n for n in left if n == "mine.txt"], there)

    def test_nothing_the_childs_account_can_write_is_ever_told_to_be_run_as_administrator(self):
        # Whatever lies in the child's profile may have been changed by the child, and is run with
        # an administrator's rights by whoever does as they are told.
        childs = r"(?i)%LOCALAPPDATA%|%APPDATA%|\$env:(LOCAL)?APPDATA|\$Xrn(Home|App|Bin|Extension)\b|\$privateBat"
        raised = r"(?i)administrator|elevat|\bRunAs\b"
        # The guides: no step or paragraph that has something run names such a folder and an
        # administrator's rights together, but to say never to, or that none is needed.
        for path in (os.path.join(ROOT, "README.md"), os.path.join(WINDOWS, "README-WINDOWS.md")):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for part in re.split(r"\n\s*\n|\n(?=\d+\. |- |\|)", text):
                said = re.sub(r"(?i)never \*\*Run as administrator\*\*|needs no administrator", "", part)
                if re.search(raised, said) and re.search(r"(?i)double-click|\.bat\b|\.ps1\b", said):
                    self.assertNotRegex(said, childs, os.path.basename(path))
                if re.search(r"double-click\s+`windows\\admin", part):
                    self.assertRegex(part, r"your own\s+administrator account")
                    self.assertRegex(part, r"Never run a copy from the child's\s+account")
        # The scripts: none says it, and only the parent's own step asks Windows for those rights.
        asks = []
        for path in scripts("*.ps1", "*.bat", "admin/*"):
            for n, line in code_lines(path):
                if re.search(r"(?i)-Verb\s+RunAs", line):
                    asks.append(os.path.basename(path))
                if re.search(r"Write-Host|echo|Fail ", line) and re.search(raised, line):
                    self.assertNotRegex(line, childs, f"{os.path.basename(path)}:{n}")
        self.assertEqual(["private-windows.bat"], asks)

    def test_installer_can_use_the_exe_instead_of_python(self):
        text = read("install.ps1")
        self.assertIn("[switch]$UseExe", text)
        self.assertIn("$needPython = (-not $UseExe) -or $WithHub", text)
        self.assertIn("$agentExe = $XrnExe", text)
        self.assertIn("$agentArgs = \"--config `\"$XrnConfig`\"\"", text)
        self.assertIn("$XrnExe       = Join-Path $XrnBin 'xrnmoni-agent.exe'", read("common.ps1"))


if __name__ == "__main__":
    unittest.main()
