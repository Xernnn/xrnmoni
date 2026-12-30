# xrnmoni on Windows 10 and 11

The agent records which app is in front on this PC, and for how long, idle and locked
time, and (with the browser extension) which web pages are open. It sends that to your
hub, which normally runs on another machine and is reached over HTTPS, often under a path
such as `https://hub.example.net/xrnmoni`. It starts by itself at every logon, shows no
window, and runs as the signed-in user. Installing it needs no administrator.

Use it on your own PC, or one whose user knows it is there (see the scope note in the
main [README](../README.md)).

---

## 1. Before you start

- **A setup code for this PC.** On your own device, on the dashboard: **Devices**, type a
  name (`den-pc`), **Add**. It shows a code such as `ABCD-2345`, good for an hour or until
  this PC's first report. The PC takes that name on the dashboard.
- **The hub's address and the device token.** On this PC open `<hub>/get`, type the code,
  **Show**: the page has **Hub** and **Token**, each with **Copy**, for the installer. Leave
  it open. (Or on the hub: `python3 server/xrnmoni.py token add den-pc --data <hub data
  folder>`.)
- **The files**, any of:
  - **Download** on that same page, or the `xrnmoni-windows-<version>.zip` of a release: the
    package below;
  - this repository's folder (the installer finds Python 3.10+, or installs it for the
    user with winget), or
  - the **`xrnmoni-windows`** package, from the Artifacts of a CI run (Actions, the latest
    run on `main`, `windows` job). It holds `xrnmoni-agent.exe` with Python built in, so
    the PC needs no Python. To build it yourself on a Windows machine with Python:
    `powershell -ExecutionPolicy Bypass -File windows\build-exe.ps1`
    (it ends up in `windows\dist\xrnmoni-windows`).

Extract a zip first (right-click it, **Extract All**): opened from inside it, `install.bat`
only says so. The folder can be anywhere (Downloads is fine): the installer copies what it
needs, and it can be deleted afterwards.

## 2. Install

Sign in to Windows **as the person whose activity is recorded**, then double-click
`windows\install.bat` (in the package too: there it installs the exe). Or in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File windows\install.ps1
```

Double-click it in the account it should record; never **Run as administrator** (it
refuses, as the agent would then run for the administrator). It asks for the hub's address,
then the device token, and checks both with the hub before it changes anything. If the hub
doesn't answer or refuses the token, it asks again on the spot, on an update too. The PC
takes the name the token was made for. Then it:

1. finds Python, or installs Python 3.13 for this user with winget (not with `-UseExe`);
2. copies the agent to `%LOCALAPPDATA%\xrnmoni\app` with a venv beside it (or the exe to
   `...\xrnmoni\bin`), and the extension to `...\xrnmoni\extension`;
3. writes `%APPDATA%\xrnmoni\config.toml`, with a new secret for the browser extension;
   the token and the secret are sealed with DPAPI for this account (`dpapi:...`), so they
   don't show in a text editor;
4. registers the scheduled task **xrnmoni agent**: at this user's logon, as this user,
   only while they are signed in, not elevated, `pythonw.exe` (or the exe) so there is no
   window, no time limit, kept running on battery, and started again within 5 minutes if
   it stops;
5. starts it, waits up to a minute for the hub to take its first report, and prints the
   secret to give the extension.

It ends with **Done. The hub has this PC's first report.** If it says **Installed, but not
recording yet** instead, it says why and shows the end of the log.

Every question can be answered on the command line instead, for example:

```powershell
.\windows\install.ps1 -HubUrl https://hub.example.net/xrnmoni -DeviceToken xrnmoni_...
```

| Option | What it does |
|---|---|
| `-HubUrl`, `-DeviceToken` | the answers to the two questions |
| `-DeviceName` | the PC's name, only for a hub older than 1.2.2 (newer ones name it from the token) |
| `-Reconfigure` | ask both questions again though the hub takes the old answers, to move to another hub or name (otherwise a second run keeps the settings) |
| `-BridgeOrigin <origin>` | let one more browser's extension post (see 3) |
| `-UseExe`, `-ExePath <exe>` | install `xrnmoni-agent.exe` instead of Python and a venv |
| `-Python <python.exe>` | use this Python |
| `-NoStart` | don't start it now (it starts at the next logon) |
| `-WithHub`, `-HubBind`, `-HubPort`, `-HubArgs` | also run a hub on this PC (see 8) |

Several people use the PC? Run the installer once while signed in as each of them; each
gets their own task, config and device token. Two of them signed in at the same time
(**Switch user**) can't share the extension's port: the second one's pages aren't recorded and
the dashboard shows **Browser bridge · port busy** for it, until the first signs out. To avoid that, give one
of them another port (see 9).

**If Windows stops it**

- *SmartScreen, "Windows protected your PC"*: the files aren't signed. **More info**, **Run
  anyway**.
- *Smart App Control* (Windows 11 only: Windows Security, **App & browser control**, **Smart App
  Control settings**): when it is **On**, unsigned programs don't run and there is no "Run
  anyway". xrnmoni needs it **Off**. That lowers the PC's protection for everything, not only for
  xrnmoni. An up-to-date Windows 11 25H2 or later can turn it on again; an older one may have to
  be reset for that.
- *Antivirus*: if it takes `xrnmoni-agent.exe` away, restore it, allow
  `%LOCALAPPDATA%\xrnmoni`, and double-click `install.bat` again; or use the Python install.

## 3. Browser extension (website time)

The extension tells the agent, on `127.0.0.1` only, which page is open. The agent takes
its reports only with the secret from `config.toml` (`bridge_secret`) and only from the
extension origins listed there (`bridge_origins`).

**Chrome, Edge, Brave**

1. Open `chrome://extensions` (Edge: `edge://extensions`) and turn on **Developer mode**.
2. **Load unpacked**, and pick `%LOCALAPPDATA%\xrnmoni\extension` (paste that into the
   folder box's address bar). The installer keeps this folder up to date. The extension's
   id is the same in every Chromium browser and on every PC (its manifest has a public
   key), `jiogollbnlahboaadnimlllpohpmgnaa`, and the installer has already listed its
   origin.
3. **Details**: turn on **Allow in Incognito** (Edge: **Allow in InPrivate**), then open
   **Extension options**.
4. Paste the secret the installer printed into **Secret**, leave **Port** at 8129 unless you
   changed `bridge_port`, and **Save**. (Window closed already? Double-click `install.bat`
   again: it keeps the settings and prints the secret. In `config.toml` it is sealed.)
5. Browse for a minute. **Last post** on the options page should say `200 · hub ok`.

**Origin** on the options page is `chrome-extension://jiogollbnlahboaadnimlllpohpmgnaa`;
it is in `bridge_origins` already. Leave **Developer mode** on: with it off, Chrome turns the
extension off. The browser may ask at startup about developer-mode extensions; keep it.

**A child's Google account.** Chrome signed in with an account supervised by Family Link
doesn't take an unpacked extension. Use Edge on that PC, or a Chrome profile without that
account.

**Firefox**

Release Firefox runs only signed extensions for good, so pick one:

- **For a try:** `about:debugging`, **This Firefox**, **Load Temporary Add-on**, and pick
  `%LOCALAPPDATA%\xrnmoni\extension\manifest.json`. It is gone when Firefox closes.
- **To keep it:** Firefox Developer Edition, Nightly or ESR, with
  `xpinstall.signatures.required` set to `false` in `about:config`, then install the
  extension packed as an `.xpi` (a zip of the extension folder's contents). Or sign it
  for yourself, unlisted, on addons.mozilla.org, and install that in any Firefox.

Then in `about:addons`, xrnmoni: **Run in Private Windows: Allow**, and its **Options**:
paste the secret, **Save**, and copy the **Origin** (`moz-extension://...`, different in
every Firefox profile) into `windows\install.bat -BridgeOrigin moz-extension://...`.

## 3a. Private windows off (a child's PC)

A private window is where xrnmoni records only "Private" and its time. On a child's PC you can
close them in Chrome, Chromium, Edge, Brave and Firefox at once, for every account, as machine
policy that a standard (not administrator) account can't change. Sign in to your own
administrator account on that PC, download **Windows** from `<hub>/get` there, and double-click
`windows\admin\private-windows.bat` in the extracted folder. Never run a copy from the child's
account: the child could have changed it. It runs `private-windows.ps1` as administrator and
shows the result. In a standard account, or if you refuse Windows' question, it says so in one
line and changes nothing. From an administrator PowerShell in your own account instead:

```powershell
powershell -ExecutionPolicy Bypass -File <folder>\windows\admin\private-windows.ps1
```

It turns off Chrome's and Chromium's Incognito, Edge's InPrivate, Brave's private and Tor
windows, and Firefox's private windows; each browser takes it at its next start, and
`chrome://policy` (`edge://policy`, `about:policies`) lists it. `-Status` shows each value,
`-Undo` allows them again. Give the child a standard account, or they can undo it. It doesn't
cover other browsers, such as Opera and Vivaldi, which install without an administrator: look
at the dashboard's apps for a browser you didn't expect.

## 4. Every day

Nothing to do. These are in `%LOCALAPPDATA%\xrnmoni\app\windows`; double-click:

| File | What it does |
|---|---|
| `status.bat` | shows whether it runs and reaches the hub |
| `update.bat` | installs the hub's newer version, if there is one |
| `stop-xrnmoni.bat`, `start-xrnmoni.bat` | stops it, also across logons, until it is started |
| `install.bat` | asks again for what the hub doesn't take, and prints the extension's secret |
| `uninstall.bat` | removes it (see 6) |

While the hub can't be reached, events wait in `%LOCALAPPDATA%\xrnmoni\spool.sqlite`
(up to 30 days) and are sent when it can. Locking the PC, being idle and sleep are
recorded as such, not as time in the last app. Store apps (Calculator, Settings) are named
after their own program, not `ApplicationFrameHost.exe`; Minecraft Java and the Store's
Roblox after the game, not `javaw.exe` and `Windows10Universal.exe`; a window running as
administrator is named after its program too, or `elevated` if Windows won't say.

A browser's window title is kept only where it says whether the window is private: Edge and
Firefox. Chrome, Chromium, Brave, Vivaldi and Opera don't say, so only their time is kept, and
their pages come from the extension, which knows.

## 5. Update

Double-click `%LOCALAPPDATA%\xrnmoni\app\windows\update.bat`. It asks this PC's own hub for
its **Windows** file and, if that is newer, downloads it, checks its SHA-256 and installs it.
Otherwise it says **Up to date**. It takes nothing over plain `http://`, except from a hub on
this PC. The settings and unsent events stay. Under **Devices** the dashboard shows **Update**
and the version when a newer one waits.

Without `update.bat` (1.2.3 and older), or with a newer copy of the folder: run its
`windows\install.bat`.

In Chrome, Edge and Brave the extension then loads its new version by itself within a minute of
browsing. Coming from 1.2.3 or older, press its reload arrow once in `chrome://extensions`. In
Firefox reload it in `about:debugging`, or install the new `.xpi`.

## 6. Uninstall

1. Remove the extension from each browser.
2. Double-click `windows\uninstall.bat` in the account it records; never **Run as
   administrator** (it refuses). It stops xrnmoni, removes its task, program, venv, exe and
   extension folder, and keeps the settings, logs and unsent events.
3. To remove those too:
   `powershell -ExecutionPolicy Bypass -File windows\uninstall.ps1 -RemoveData`.

## 7. Files and logs

| Where | What |
|---|---|
| `%APPDATA%\xrnmoni\config.toml` | hub address, device token and name, extension secret and origins; other settings from `agent\config.example.toml` can be added below them and are kept |
| `%LOCALAPPDATA%\xrnmoni\logs\agent.log` | what the agent did and why it failed; 1 MB, five older files `agent.log.1` ... `.5` |
| `%LOCALAPPDATA%\xrnmoni\logs\agent-crash.log` | a trace if Python itself crashed |
| `%LOCALAPPDATA%\xrnmoni\spool.sqlite` | events not yet taken by the hub |
| `%LOCALAPPDATA%\xrnmoni\app`, `venv`, `bin`, `extension` | the program |
| `%LOCALAPPDATA%\xrnmoni\agent.pid` | the running agent's process id |
| `%LOCALAPPDATA%\xrnmoni\hub\` | with `-WithHub`: the hub's data and `xrnmoni.log` |

To watch the log: `Get-Content $env:LOCALAPPDATA\xrnmoni\logs\agent.log -Tail 30`.

## 8. A hub on this PC instead (`-WithHub`)

`install.ps1 -WithHub` also installs the hub (`server\xrnmoni.py`, Python needed) as the
task **xrnmoni hub**, listening on `127.0.0.1:5240` only, makes this PC's device token
itself and points the agent at it. Make a dashboard sign-in once with the command it
prints (`... xrnmoni.py user add <name> --data ...`), then open `http://127.0.0.1:5240/`.

For other machines to reach it, `-HubBind <this PC's LAN or Tailscale address>`. Windows
Firewall then asks an administrator once; allow private networks only. The hub speaks
plain HTTP: use it over Tailscale or behind an HTTPS proxy. Signing in to its dashboard
works over plain HTTP from another machine as it is (the sign-in cookie isn't marked
Secure then). `-HubArgs` passes more of the hub's options, such as `'--viewer sam'`.

## 9. If something is wrong

Run `windows\status.bat` first. It shows the task, the processes, the settings, whether
the hub takes the token (**token**), how the hub last answered the agent itself (**agent
posts**), whether the extension's port is open, and the end of the log.

**It isn't running**

- *Task "Disabled"*: `stop-xrnmoni.bat` was used. Run `start-xrnmoni.bat`.
- *No task at all*: run the installer again, signed in as that user. On PCs where users
  may not make tasks, the installer uses a shortcut in the Startup folder instead; that
  starts it at logon but doesn't restart it.
- *Result `0x800710E0`*: the task was started while the user wasn't signed in; it starts
  at their next logon. *`0x41301`* means running; *`0x1`* or another number means it
  stopped with an error, which is at the end of `agent.log`.
- *`agent.log` says "another xrnmoni agent is already running in this session"*: it is
  running; see the processes in status.
- *The log ends with an error about `config.toml`*: fix the line it names, or delete the file
  and double-click `install.bat`, which asks for the address and a token again and prints a new
  secret for the extension.
- *With `-UseExe` it never starts*: antivirus may have quarantined the exe (see 2).

**The hub isn't reached**

- *status's **token** line says "hub not reachable"*: open `<hub address>/healthz` in a browser on this PC;
  it should show `{"ok":true}`. If not, the address (with its path) is wrong, or the PC
  can't reach the hub (VPN, firewall, the hub is down). Double-click `install.bat`: it
  asks for the address again.
- *status's **token** line says "token refused", or `agent.log` shows 401 or 403*: the token is wrong or
  revoked. On the dashboard, **Devices**: **New code** beside this PC (**Add**, if it isn't
  there any more). Type the code on the Get page for the token, and double-click
  `install.bat`: it asks for the token again.
- *`agent.log` shows certificate (SSL) errors while the browser opens the hub fine*: an
  antivirus that inspects HTTPS is in the way; turn its HTTPS scanning off for
  `pythonw.exe` / `xrnmoni-agent.exe`.
- Nothing is lost meanwhile: events wait in `spool.sqlite`.

**Websites aren't recorded**

- The options page's **Last post** says what happened to the last report:
  - *no secret set*: double-click `install.bat`, paste the secret it prints, and Save;
  - *agent offline*: the agent isn't running, or **Port** isn't its `bridge_port`;
  - *403*: this browser's origin isn't in `bridge_origins`, or the secret is wrong;
    `agent.log` says which ("refused ..." or "sent no or the wrong X-Xrnmoni-Secret").
    Add the origin with `install.bat -BridgeOrigin <origin>`.
- status says *nothing listens on 127.0.0.1:8129*: the agent isn't running.
- The dashboard shows **Browser bridge · port busy**: another program, or another account's agent, has it.
  Add `bridge_port = 8130` to `config.toml`, put the same port on the options page, and run
  `stop-xrnmoni.bat`, then `start-xrnmoni.bat`.
- The extension is gone or off after a restart: turn **Developer mode** on again (see 3).
- Private windows' time under the site **Private** needs **Allow in Incognito / InPrivate /
  Private Windows** turned on. Without it only the browser's own time is there.

**Moving from the first installer** (the one that needed "Run as administrator"): run the
new one as the user to record. It removes the old elevated task if Windows lets it, and
otherwise prints the command to run in an administrator terminal
(`schtasks /delete /tn xrnmoni /f`), along with the one for the old firewall rule.
