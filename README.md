<p align="center">
  <img src="extension/icons/icon128.png" width="72" height="72" alt="">
</p>

<h1 align="center">xrnmoni</h1>

Self-hosted activity monitor for **machines you own**. Each machine runs a small
agent that records which app is in the foreground (and for how long), idle time,
boot/shutdown, and — via a browser extension — which web pages are open in real
time. An Android phone's app records its app use the same way. Everything streams to one
central server with a web dashboard you open from anywhere on your network.

> **Scope / consent.** This is built for monitoring your own devices, or devices
> whose users know and consent (the parental-controls model). Don't deploy it
> covertly on another adult's machine — that's stalkerware and in many places
> illegal. There is intentionally no stealth/hide mode.

```
Windows PC ─┐                         ┌─ you (one browser tab)
            ├─ agent + extension ──┐  │
Linux laptop┘                      ▼  ▼
                            hub: server (Python + SQLite) + dashboard
                                   ▲
Android phone ─ the app ───────────┘
```

![The dashboard's Day view: a Linux laptop and a Windows PC, each with its sittings, its day's timeline, the day's targets, top apps, sites and categories](docs/screenshots/day.png)

*A day of two made-up devices: active, locked and asleep time, the sittings and the longest,
the timeline (apps and away time above, the browser's pages in the thin strip below; hover for
what each stretch was, click to open it), a stretch the laptop wasn't recording (hatched), a
change of its clock, the day's targets for games and video (both past them, in amber), and the
day's apps, sites and categories.*

## Layout

| Path          | What it is                                            |
|---------------|-------------------------------------------------------|
| `server/`     | The hub: `xrnmoni.py` (ingest + query API, SQLite store), the dashboard in `web/`, `deploy.sh`, `demo_server.py` |
| `agent/`      | Cross-platform agent (Windows + Linux): `agent.py`, `platform_linux.py`, `platform_win.py` |
| `android/`    | The Android agent (Kotlin, Compose): the phone's app use from its usage history, posted like the desktop agent's |
| `extension/`  | MV3 browser extension for live page tracking (Chromium and Firefox/Zen) |
| `linux/`      | `install.sh` and the systemd user unit for the Linux agent |
| `windows/`    | Per-user Windows installer, start/stop/status scripts, the `.exe` build, and its guide |
| `scripts/`    | `package-extension.py` (the `.zip` and `.xpi`), `bundle-linux.py` (the Linux agent as one `.tar.gz`) |
| `tests/`      | Agent, bridge, extension and installer tests (the hub's own are in `server/`) |

## Setting up a child's devices

xrnmoni runs in the open on them: a notification on the phone, a toolbar button in the
browser, a listed task or service on the laptop. Nothing hides it or stops its removal.

**Once:** the hub is deployed (section 1) and its downloads folder holds the release's
files (`server/put-downloads.sh FILE...`).

**For each device:**

1. On your own device, sign in to the dashboard: **Devices**, type a name (`sam-laptop`),
   **Add**. It shows a code such as `ABCD-2345` and a QR code, good for an hour and one device:
   **Waiting** until the device's first post, which ends the code, then **Connected**. An
   install that fails before that starts over with the same code.
2. On the child's device, open `<hub>/get` and type the code, or scan the QR code with a
   phone's camera. The page has that device's download first, and the **Hub** address and the
   **Token**, each with **Copy**. Your password is never typed there.

**Windows laptop** (signed in as the child)

3. Download **Windows**, right-click the zip, **Extract All**, and double-click
   `windows\install.bat` in the new folder (never **Run as administrator**). Paste **Hub**,
   then **Token**, from the Get page. If the hub doesn't answer or refuses the token, it asks
   again. It ends with **Done. The hub has this PC's first report.** SmartScreen: **More
   info**, **Run anyway**. Windows 11 with Smart App Control **On** runs no unsigned program:
   it has to be **Off** (Windows Security, **App & browser control**), which lowers the PC's
   protection for everything.
4. The browser: Edge `edge://extensions` (Chrome `chrome://extensions`), **Developer mode**,
   **Load unpacked**, `%LOCALAPPDATA%\xrnmoni\extension`; **Details**: **Allow in InPrivate**
   (Chrome: **Allow in Incognito**); **Extension options**: paste the secret the installer
   printed, **Save**. Pin it (the puzzle-piece menu) so its button shows. Leave **Developer
   mode** on: with it off, Chrome turns the extension off. At each start the browser may offer
   to **Turn off** extensions in developer mode: show the child to close that with **×**;
   turning it off shows on the dashboard as **Extension · no posts**. Chrome signed in with a
   child's Google account (Family Link) takes no unpacked extension: use Edge.
5. Within a minute the device shows on the dashboard; the extension's **Last post** says
   `200 · hub ok`. `windows\status.bat` checks it all again later: the token, and how the
   hub last answered the agent itself (**agent posts**).
6. To close private windows: sign in to your own administrator account on that PC, download
   **Windows** from `<hub>/get` there, **Extract All**, and double-click
   `windows\admin\private-windows.bat`. Never run a copy from the child's account: the child
   could have changed it. It covers Chrome, Edge, Brave and Firefox (`private-windows.bat -Undo`
   reverses it); the browsers then say they are "managed by your organization". The child's
   own account should be a standard one. Opera and Vivaldi have no such switch and install
   without an administrator.
7. Keep the laptop to two accounts: the child's, and your administrator account with a
   password the child doesn't know. The agent records only the account it was installed in:
   time after the child signs out shows as **Not recording · signed out**, and **Switch user**
   to another account shows as **Locked**. If two accounts with xrnmoni are signed in at once,
   the second one's pages aren't recorded (**Browser bridge · port busy**).
8. To update, when **Devices** shows **Update** for it: double-click
   `%LOCALAPPDATA%\xrnmoni\app\windows\update.bat`. The extension follows by itself.

**Linux laptop** (signed in as the child)

3. Download **Linux**, unpack it where it can stay, and run
   `linux/install.sh --hub <hub> --token <token> --device <name>` in it. It says whether the
   hub took the token, and stops if it refused it.
4. Chromium or Chrome: `chrome://extensions`, **Developer mode**, **Load unpacked**,
   `~/.local/share/xrnmoni/extension`; **Details**: **Allow in Incognito**; options: paste the
   secret install.sh printed, **Save**.
5. Check as for Windows. The app in front is seen on Hyprland and X11 sessions only
   (GNOME and KDE on Wayland show it as "unknown").

**Android phone** (Android 9 or later)

3. Download **Android**, let the browser install apps when it asks, install. Back on the page,
   **Open in app** fills in the hub and the token; **Save**.
4. Then each row: **Usage access** (turn xrnmoni on), **Notifications**, **Battery**
   (unrestricted), and on phones whose maker has one (Xiaomi, Oppo, Vivo, Huawei, OnePlus)
   **Autostart**. If Android 15 or later says **Restricted setting** at Usage access, go back
   to xrnmoni, tap **Restricted setting**, then the three dots, **Allow restricted settings**,
   and turn Usage access on again. That menu item is only there after the refusal.
5. After **Save** it says **Token accepted** (or **Token refused**, **Hub not reachable**),
   and the phone shows on the dashboard. **Last post** keeps the time the hub last took one.
   A refused token is tried again by **Save**, by **Send now** and every six hours. The
   notification stays while xrnmoni runs and comes back when swiped away: **Recording**, or
   what is wrong (**Not set up**, **No usage access**, **Token refused**). After each restart
   the phone first asks the hub for the time, so a clock changed meanwhile can't put made-up
   time on the dashboard; without the hub it waits (up to 12 hours; the phone keeps a week of
   its history).
6. To update: **Version** says **Update** when the hub has a newer app; it downloads in the
   browser and installs over the old one. On Xiaomi, turn **Autostart** on again afterwards.

Firefox only takes an unsigned extension in its ESR, Developer and Nightly builds
(`xpinstall.signatures.required` off, then the **Firefox** `.xpi`). Private windows and
tabs are recorded as time under "Private", never their pages.

**Trying it first.** Set it up on your own devices the same way. Before the child's devices
go on, **Remove** each test device under **Devices**: its token stops at once and everything
it sent is deleted. The same **Remove**, then uninstalling, stops monitoring a device for good;
**Revoke** stops only its token.

**What the dashboard tells you when something is off** (each device's card, in amber):
**Not recording** (the agent was ended, stopped or paused while the device was on), **No data**
(time nothing was heard and the device hadn't said it was going off), **Not heard from since**
(a laptop silent for 10 minutes, a phone for 45, that didn't say it was going to sleep or off;
a laptop says so just before it sleeps or its screen goes off, and takes it back the moment
it wakes; a phone's screen-off is its sleep, unless its Usage access is off, and explains twelve hours
of quiet, no more; a shutdown explains the quiet after it, a sign-out doesn't; a gap with a
boot in it was the device off up to the boot),
the problems a device reports (**Extension · no posts**, **Browser bridge · port busy**, **Usage access · off**,
**Notifications · off**, **Battery · restricted**, **Autostart · off**, and **Clock · ahead**
when a device's clock runs ahead so far that the hub refuses what it sends), and **Clock**
with each change of a device's clock that day. A device whose quiet is explained says **Off
since** or **Asleep since** instead. On top, **Hub not answering since** when the page can't
reach the hub.

### Let another parent watch too

Both parents can watch the same child, each with their own sign-in, and neither has to be
technical. On the dashboard, open **People** → **Add a monitor**, type the other parent a name
and a password, **Add**. They then open the same web address, sign in with that name and
password, and see everything you see — the devices, the day, the week — but can change nothing
and can't add or remove anyone. Take their access away any time with **Remove** on that page.

A monitor's account only opens this dashboard; it reaches none of your other services. Hand them
[docs/for-a-watching-parent.md](docs/for-a-watching-parent.md), a plain page with nothing
technical in it.

(The owner — the first account — is you, made once when the hub was set up. The People page
appears only for you.)

---

## 1. Server (the hub: run once, on whichever machine is always on)

One Python file, `server/xrnmoni.py`, with the dashboard in `server/web/`. It needs
Python 3.10+ and `bcrypt`, nothing else, so it runs on Linux, Windows, or Termux on
an old Android phone (`pkg install python python-bcrypt`).

```bash
pip install -r server/requirements.txt              # just bcrypt
python3 server/xrnmoni.py user add alex --data ~/xrnmoni-data     # asks for a password
python3 server/xrnmoni.py token add laptop --data ~/xrnmoni-data  # prints a device token
python3 server/xrnmoni.py token add pc --data ~/xrnmoni-data
python3 server/xrnmoni.py --data ~/xrnmoni-data     # http://127.0.0.1:5240/
```

`--data DIR` holds everything: the database (`xrnmoni.db`, SQLite in WAL mode),
the device tokens, the category rules (`categories.json`) and targets (`targets.json`),
the users file and its `session.key` and, when there is no console, the log
(`xrnmoni.log`).

| Option | Default | |
|---|---|---|
| `--host` | `127.0.0.1` | `0.0.0.0` (or the machine's Tailscale address) to take other machines' agents directly |
| `--port` | `5240` | |
| `--users FILE` | `DIR/users` | an htpasswd file of bcrypt hashes, such as one other services on the same server already share |
| `--viewer NAME` | | another user in that file who may see the dashboard (give it once per user); the file's first user always may |
| `--prefix` | `/xrnmoni` | the path a reverse proxy publishes the hub under; paths work with or without it |
| `--retain-days` | `400` | events older than this are deleted, once a day; `0` keeps everything |
| `--web DIR` | `web/` beside `xrnmoni.py` | the dashboard's files |

**Logins.** The dashboard asks for a name and password from the users file
(`user add NAME`, `user remove NAME`, `user list`; the password can also be piped in).
It signs in with an `xrnmoni_session` cookie (HttpOnly, SameSite=Strict, 30 days), a name
of its own, so other services on the same address keep their sign-ins. Ten wrong passwords
for one name from one address lock that name out there for 15 minutes (fifty for all names
together); other names, signed-in browsers and device tokens carry on, so a child typing
wrong passwords at home can't stop the devices reporting. Signing out ends that cookie for
good. **Sign out everywhere** on People (the owner) ends every cookie at once, after a lost
phone or a leaked backup: it writes a new `session.key`, and only the browser that asked stays
signed in (with a shared users file, delete `session.key` beside it and restart every service
that reads it instead). The first user is the **owner**, who manages everything.

**People (more than one parent).** The owner can let others watch, each with their own
sign-in, from the dashboard's **People** page — **Add a monitor** with a name and password,
or **Remove** one. A monitor sees everything the owner sees but changes nothing and can't add
or remove anyone. The page works only when xrnmoni keeps its own users file (the default,
`DIR/users`): there a monitor's account opens this dashboard and nothing else. If instead
`--users` points at a file other services share, add people on the server with `user add` and
`--viewer`, and the sign-in is shared with those services — so keep a monitor off a shared file.
An account made on the server with `user add` can sign in but watches nothing until it's added
on People (the same name, a password): People lists it as **no access** until then, and a shared
file's other accounts aren't listed at all. `user remove` takes a monitor off People too.

**Device tokens.** Each agent posts with its own token: put the one `token add NAME`
printed in that machine's agent config as `token`. The owner (the users file's first user)
can also add a device on the dashboard's **Devices** page, which shows a code and a QR code
good for an hour: opened on the new device, the hub's Get page gives it the download, the
hub's address and its token. Each time the code is typed it gives a token of its own. The first
of them to post an event has the device: the others end, and the code answers **Code already
used**. A name is one device: a name in use is refused, and **New code**
beside it (or `token add NAME --again`) gives that device another token. Its old one works
until the new one first posts an event (an installer only asking about it doesn't count). A hub
restart ends the codes still waiting. **Revoke** ends
a device's token, and **Remove** also deletes everything it sent. A right token is taken before any lockout: its 32 random
bytes can't be guessed, so wrong logins from the same address never stop it. A device token only posts events,
always under its own device's name, and reads nothing; `token list` shows them and
`token revoke ID` ends one at once. Only a hash of each is kept. The old single
`XRNMONI_TOKEN` (environment) still posts, under the name the agent sends, so
existing agents keep working until they get their own tokens.

**Reaching it.** The server speaks plain HTTP. On one machine, `127.0.0.1` is enough.
For other machines, either put it behind an HTTPS reverse proxy (it can publish it
under a path such as `/xrnmoni`, stripped or not), or listen on a Tailscale or
WireGuard address and use that. Don't expose the port to the internet without TLS.
A hub reached over plain HTTP from another machine gets a sign-in cookie without
`Secure`, since the browser would drop one with it.

**A Windows PC as the hub.** `pythonw server\xrnmoni.py --data <DIR>` runs it with no
console window; it then logs to `<DIR>\xrnmoni.log`. `windows\install.ps1 -WithHub`
installs it as a logon task beside the agent (section 8 of the
[Windows guide](windows/README-WINDOWS.md)).

**Deploying to a server.** `server/deploy.sh` installs or updates the hub on a
server reached over ssh that runs runit (Termux on Android, or any Linux with runit):
it tests, copies `xrnmoni.py` and `web/` together, writes the run file, restarts the
service and waits for `/health`. Its settings (host, folder, port, users file, a
publish command for the proxy) go in `server/deploy.local`, which git ignores; start
from `server/deploy.local.example`. A `~/` in it is the server's home, even unquoted.
`XRNMONI_SVGUARD` names a guard on the server that the run file calls with the port and
the program first (one that stops a copy left running after its supervisor died).
`server/put-downloads.sh FILE...` puts the installers in the hub's `data/downloads/`
for the Get page (each file whole or not at all; the page offers the newest of each
kind). `server/runit/` has a run file to copy by hand instead. Coming from the first (FastAPI) server, copy its `xrnmoni.db` into the data
folder before the first start: it is brought up to date in place.

**Trying it.** `python3 server/demo_server.py <empty folder> [--port N]` fills a hub with
two weeks of a made-up laptop's and PC's days, prints the address and a sign-in, and
keeps posting as the laptop every few seconds so the live view moves (`--no-live` stops
that). The screenshots in this README come from it. Delete the folder afterwards.

## The dashboard

- **Day**: every device with a timeline of the day (apps, idle, locked, asleep, and
  the browser's pages below), active time (at the top, all of them together: an hour on two
  at once counts once), how many **sittings** and the **longest** (active
  time with no break of five minutes or more), first and last active moment, the day's
  **targets**, top apps and sites, the split by category, and what it's doing now with how
  long ago it was last heard from. It follows new events as agents post them, and moves to the new day at
  midnight. Gaps show too: **Not recording** and **No data** stretches, **Not heard from
  since**, the problems a device reports, and **Clock** when its clock was changed (see
  "What the dashboard tells you when something is off" above).
- **Devices** (the owner): each device's version (**Update** beside it when the Get page has a
  newer one), last heard, problems and token; **Add**, **New code**, **Revoke** and
  **Remove**; and a strip of the last seven days, a column a day filled as far as the device
  recorded it, with **Not recording** and **No data** in amber.

  ![The Devices page: each device with its version, last heard, a problem it reports and its last seven days recorded, and Add, New code, Revoke and Remove](docs/screenshots/devices.png)
- **People** (the owner): the monitors' sign-ins, and as **no access** any other account in the
  hub's own users file; **Sign out everywhere**.
- **Week**: a column per day stacked by device (or by category), the same figures as a
  table, and the week's apps, sites and categories. A day's total counts an hour on two devices
  at once once; each device's, app's and category's own figure has all of its time.
- Any app, site or category opens to the window titles or pages behind it.
- **Rules**: the daily **targets** per category, one time for Monday to Friday and one for
  the weekend; category rules (an app's name or a site, first match wins, `*` and `?`
  allowed, a site matching its subdomains too), with **Starter rules** to add the usual ones
  for a child (Games: Steam, Roblox, Minecraft, Epic, Fortnite; Video: YouTube, Netflix, Twitch; Social:
  TikTok, Instagram, Discord; School: Classroom, Google Docs) after your own; and the week's
  apps and sites without one. Only the owner changes them; a monitor sees them.
- **Targets** are agreed with the child, not enforced: each Day card draws the child's time in
  a category on every device against the target (this device's part solid, the others'
  lighter, the target a line), amber once past it. An hour in a category on two devices at once
  counts once. Nothing is blocked.
- **CSV** of the day or week shown, times in the viewer's time zone.
- One device or all of them (the picker), colours by app or by category, a light and a
  dark theme, and a layout that works at phone width. The view, date, device and colouring
  are in the address, so a link opens the same view. **Add to Home Screen** on a phone
  gives it its own tile. Its text is MiSans Latin by Xiaomi, unmodified, served with the
  page (`web/MiSansLatinVF.woff2`), so a phone without it installed shows it too.

Days are the viewer's own: the page sends its local midnights. Time counts as active
when an app or page is in front and the device isn't idle, locked or asleep, so a page
left open while nobody is there doesn't count; a video playing with sound, a fullscreen
window or a game controller in use counts as somebody there.

What came first stands, so a program posting made-up events with the device's token can't
rewrite what was already shown:
- an idle, locked or asleep stretch never takes away app or page time that reached the hub
  before it, nor any time after its own arrival (a genuine idle stretch the agent dates
  back can then keep up to about half a minute as active each time);
- where app or page stretches overlap, the one that arrived first wins;
- nothing is drawn or counted more than 3 minutes past when it reached the hub;
- a sleep, shutdown or boot sent after what followed it doesn't explain the gap before it.

![The Week view coloured by category: a stacked column per day, the same figures as a table, and the week's apps, sites and categories](docs/screenshots/week.png)

*The week, coloured by category.*

![A detail sheet: the window titles behind one app, with the time in each](docs/screenshots/detail.png)

*Clicking an app opens the window titles behind it; a site opens its pages, a category its
apps and sites.*

![The Rules page: the daily targets for school days and the weekend, an ordered list of app and site patterns with their categories, and the week's apps and sites that have none](docs/screenshots/rules.png)

*Daily targets, one time for Monday to Friday and one for the weekend; category rules, first
match wins, with Starter rules; and the week's apps and sites that have none below, each with a
field to give it one.*

<img src="docs/screenshots/phone.png" width="300" alt="The Day view at phone width in the light theme">

*The same day at phone width, light theme.*

## Security

- The dashboard puts everything agents send in as text, never as HTML (window and page
  titles are chosen by whatever app or website was open), and runs under a
  Content-Security-Policy that allows only its own files and requests to this server.
- Reads need a viewer's password or session; device tokens only post. Wrong
  passwords count towards a lockout per name and address, and writes from another
  site's page are refused. Only the owner changes rules, devices, tokens and people.
- The agent's browser bridge (`127.0.0.1:8129`) accepts posts only from the extension
  origins listed in `bridge_origins` that send the shared `bridge_secret`, so neither
  websites you visit nor other extensions can feed it made-up activity. It checks every
  field and answers 400 to anything malformed. Page addresses are kept without their
  `?query` and `#fragment` unless `keep_url_query = true`.
- The agent runs as the person using the machine. On Windows its device token and
  `bridge_secret` are sealed with DPAPI for that account (`dpapi:` in `config.toml`), so they
  can't be read in Notepad; a program the person writes and runs in their own account could
  still unseal them and post made-up activity for that device. It can't read anything, post
  as another device, or rewrite what was already shown (see the dashboard's rules), but it
  can add made-up app time where nothing was recorded, such as over a stretch the agent was
  stopped. On the phone the token is sealed in the Android Keystore.
- There is no stealth mode: the agent is an ordinary process or service, listed by the
  system like any other, and the extension shows in the browser's extension list.

## 2. Agent (on each monitored machine)

**Linux** (systemd user service):

```bash
linux/install.sh
```

It makes a venv (`agent/.venv`), copies the example config to
`~/.config/xrnmoni/agent.toml` if there is none (with a fresh `bridge_secret`, which it
prints for the extension), and installs and enables the user unit
`xrnmoni-agent.service`. The unit starts with the graphical session and stops with it
(`WantedBy`/`PartOf=graphical-session.target`), so Hyprland's and Wayland's sockets are
there when it starts; it restarts on a crash. Edit the config, then
`systemctl --user start xrnmoni-agent`; the log is
`journalctl --user -u xrnmoni-agent -f`. Run `install.sh` again after pulling to
update; it keeps the config and restarts the agent.

**By hand** (any platform):

```bash
cd agent
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.toml config.toml                # then edit server_url + token + device
python agent.py --config config.toml
```

Set `server_url` to the hub's address (e.g. `http://192.168.1.10:5240`), or a URL with
a path if the hub sits behind a proxy (`https://host/xrnmoni`), and `token` to a device
token from `python3 server/xrnmoni.py token add <device> --data DIR` on the hub.
`device` is the friendly name shown in the dashboard.

**What it records, and how it survives trouble**

- The foreground window (`app`), idle time (`idle`: no input for `afk_threshold`
  seconds), the locked screen (`locked`) and sleep (`sleep`). One at a time: sleep
  beats locked, locked beats idle, idle beats the window.
- Watching is not idle: while the browser in front plays sound (the extension says so),
  the window in front fills its monitor (a video or game in fullscreen; not a maximised
  window, not a screensaver), or an Xbox-style controller (XInput, Windows) is in use,
  no keyboard or mouse input still counts as somebody there, for at most 2 hours (sound)
  or 1 hour (fullscreen) after the last real input: a video left playing all night isn't
  a night of use. A tab going quiet ends it at once, and the screen going off is idle at
  once. Idle then starts `afk_threshold` after the watching ended.
- Time the agent wasn't recording while the machine was on is sent as `stopped` when it
  next runs, titled `ended` (it was killed or crashed), `stopped` (stopped by hand: the
  stop script, `systemctl --user stop`, the task disabled), `paused` (the process was
  suspended) or `signed out` (the person signed out and the machine stayed on). Its
  `shutdown` point says `system` (the machine shutting down or restarting), `logoff`
  (signing out) or `stopped`.
- `status` points say how each part is: `bridge` (`port busy` when another program holds
  the bridge's port: apps are still recorded, and it tries again every minute) and
  `extension` (`no posts` after 5 minutes of a browser in front with nothing from the
  extension: disabled, removed or its secret changed). Sent when one changes and every
  6 hours.
- A private window of Edge or Firefox (its title says so) is kept as its app and its time with
  the title `Private`, never the page. Chrome, Chromium, Brave, Vivaldi and Opera don't say in
  the title whether a window is private, so their window titles are never kept.
  The extension does the same for a private window's tabs when it is allowed in them:
  their time counts under the site `Private`, with no address or title.
- Intervals are sent as closed chunks of at most 60 s while they last, and split at
  local midnight, so a long stay shows up within a minute and day totals add up.
- Every event goes into a SQLite spool (`spool_path`, default
  `~/.local/state/xrnmoni/spool.sqlite`, `%LOCALAPPDATA%\xrnmoni\` on Windows) when it
  is made, and is deleted only after the server took it. A server outage, a restart or
  a crash loses nothing but the current minute; SIGTERM (systemd stop), Ctrl-C and
  SIGHUP close the open interval first. Each event has an id, so a resend is not
  counted twice. Events the server refuses are logged and dropped; the spool is
  capped by `spool_max_days` / `spool_max_rows`, oldest first.
- A suspend is noticed when the loop wakes to more wall time than it slept: the gap is
  recorded as `sleep`, not as time in the last window. A clock that counts through
  suspend but not clock changes (`CLOCK_BOOTTIME` on Linux, `GetTickCount64` on
  Windows) must see the gap too, so setting the clock forward ends the interval without
  inventing a sleep. When a clock that stops in suspend (`CLOCK_MONOTONIC`,
  `QueryUnbiasedInterruptTime`) ran through the gap as well, the machine was awake and
  the agent paused: the gap is `stopped` (`paused`). Modern Standby laptops pause
  desktop programs themselves while the screen is off, so there a gap stays `sleep`.
- Just before a suspend (Windows' suspend notice or its screen going off; logind's
  PrepareForSleep, held for the post with a delay lock), the agent posts a zero-length
  `sleep` point at once, so the dashboard knows the silence that follows is expected.
- A crash or an End task loses nothing but the moment: the agent keeps its last tick and
  the open interval in the spool, and the next start sends both. The gap since then is
  split by the awake clock (or, on Modern Standby laptops, Windows' own log of its sleeps,
  Kernel-Power in the System log) into `stopped` for the time the machine was awake and
  `sleep` for the rest; Fast Startup keeps the same boot across a shutdown, so this is how
  a night after an End task shows as asleep. With neither to go by, at most 10 minutes is
  sent as `stopped`.
- The agent posts through the system's certificate store (`truststore`), as the browser
  and the installers' token check do, so antivirus that inspects HTTPS or a company proxy
  affects them all alike.

**Platform notes**

- **Windows** — foreground app, idle and the lock screen through the Win32 API (no
  extra packages). Install with `windows\install.ps1`; see
  [`windows/README-WINDOWS.md`](windows/README-WINDOWS.md).
- **Linux / Hyprland (Wayland)** — the focused window comes from Hyprland's event
  socket, so even short switches are seen; auto-detected, also when the agent started
  before Hyprland. Idle comes from the Wayland idle protocol (ext-idle-notify): the
  agent asks the compositor to tell it after `afk_threshold` seconds without input. It
  only listens and never keeps the screen awake; a video that keeps the screen on
  counts as being there. The lock screen is seen through logind and Hyprland's
  lock-notify protocol (hyprlock, the Omarchy/Quickshell lock, swaylock), and sleep
  through logind. The log's first lines say which sources are in use.
- **Linux / X11** — active window via python-xlib. For idle detection, install
  `xprintidle` (`sudo pacman -S xprintidle` on CachyOS/Arch); without it the agent
  falls back to logind's idle hint, which many desktops never set.
- **Other Wayland (GNOME/KDE)** — compositors don't expose the active window to
  unprivileged clients; the agent logs "unknown". Use an X11 session, or extend
  `platform_linux.py` with a GNOME-extension / KWin-script bridge. Idle works where
  the compositor has ext-idle-notify (KDE does).

**Run it on boot**

- Linux: `linux/install.sh`, above.
- Windows: `windows\install.ps1` sets up a per-user logon task (see [`windows/README-WINDOWS.md`](windows/README-WINDOWS.md)).

## 3. Browser extension (for live website tracking)

The extension reports the active tab's URL/title/time to the agent on
`127.0.0.1:<bridge_port>` — so the agent must be running on that machine. It
never holds the server URL or token. It follows tab switches, page loads and window
focus, and stops the interval when the browser reports the machine idle (60 s) or
locked, except that a tab playing sound keeps going while the machine is idle (somebody
is watching); it sends `audible` with each stretch, and the agent then doesn't call the
machine idle. It has no toolbar popup: everything is on its options page (*Port*, *Secret*,
the extension's *Origin* to copy into `bridge_origins`, and *Last post*).

**Chrome / Edge / Brave**

1. `chrome://extensions` → enable *Developer mode*.
2. *Load unpacked* → select the `extension/` folder, or where an installer put it:
   `%LOCALAPPDATA%\xrnmoni\extension` on Windows, `~/.local/share/xrnmoni/extension` on Linux.
3. Open the extension's options: set *Secret* to `bridge_secret` from the agent's
   config (and *Port* if you changed `bridge_port`), then *Save*. On Windows it is sealed in
   the config; `install.bat` prints it.
4. The manifest's public `key` gives the extension the same id everywhere,
   `jiogollbnlahboaadnimlllpohpmgnaa`, and the example config already lists
   `chrome-extension://jiogollbnlahboaadnimlllpohpmgnaa` in `bridge_origins`. An origin
   that isn't listed is refused, and the agent logs `[bridge] refused …` once with the
   origin to add. *Last post* on the options page shows what the agent answered
   (200 = recorded) and how the hub last answered the agent (`hub ok`, `hub refused the
   token`, `hub not reachable`).

**Zen / Firefox** — the same folder works: the manifest names both a service
worker (Chromium) and an event-page script (Firefox), and has a fixed add-on id.

- Try it: `about:debugging` → *This Firefox* → *Load Temporary Add-on* → pick
  `extension/manifest.json` (gone after a restart).
- Keep it: `python scripts/package-extension.py` writes
  `dist/xrnmoni-extension-<version>.xpi` (and a `.zip` for Chromium). It is unsigned,
  so set `xpinstall.signatures.required` to `false` in `about:config` (Zen, Firefox
  Developer Edition, Nightly and ESR honour it), then drag the `.xpi` onto the
  browser. A newer version is installed the same way.
- Then set the secret as for Chromium, and add the origin to `bridge_origins`:
  Firefox's is `moz-extension://<uuid>`, different in every profile (the options
  page shows it). The add-on id is `xrnmoni@xrnmoni`.

Tests: `python -m unittest discover tests` covers the manifest and the package;
with Playwright installed, `tests/test_extension_chromium.py` also loads the
extension in headless Chromium and checks its posts reach the agent's bridge.

MV3 service workers can be suspended; a 30-second heartbeat chunks long sessions
so at most ~30s is ever lost on suspension.

## Tests

```bash
pip install -r server/requirements.txt -r agent/requirements.txt
python -m unittest server/test_xrnmoni.py     # the hub: API, logins, tokens, rules, retention
python -m unittest server/test_deploy.py      # deploy.sh and put-downloads.sh against a made-up server
node --test server/test_web.mjs tests/*.mjs   # dashboard dates; the extension's posts and icons
python -m unittest discover tests             # agent, spool, tracker, bridge, extension, installers
cd android && ./gradlew :app:testDebugUnitTest  # the phone: usage history to events, outbox, sender
```

**Android** (`android/`, minSdk 28): `./gradlew :app:assembleDebug` builds a debug APK.
A release, `./gradlew :app:assembleRelease`, is signed with the key that
`xrn-signing.properties` beside the repo's folder names, so it is built from the main
checkout; elsewhere it comes out unsigned. `xrnmoni.hub=<address>` in the git-ignored
`android/local.properties` fills the Hub field in. Text is MiSans Latin by Xiaomi
(https://hyperos.mi.com/font), unmodified.

**Releases:** a `v*` tag runs `.github/workflows/release.yml`: the tests, then a draft
release with the Windows package, the Linux bundle and the extension's `.zip` and `.xpi`.
The signed APK is added to it by hand before it is published.

`tests/test_extension_chromium.py` runs only with Playwright installed. CI
(`.github/workflows/ci.yml`) runs the Python and Node tests on Ubuntu and Windows and the
phone's on Ubuntu, and installs the
Windows agent end to end on a real Windows runner: every PowerShell script parses under
Windows PowerShell 5.1; the per-user install and its logon task; the agent's events and
browser-bridge posts reaching a hub behind a front that strips `/xrnmoni`; stop, start and
uninstall; and the `xrnmoni-agent.exe` build, installed with `-UseExe` and kept as the
`xrnmoni-windows` artifact.

## Limits

- Agents exist for Windows, Linux and Android; there is none for macOS or iOS. The phone
  records apps, the lock screen and the screen being off, not web pages or titles.
- On the phone, a Second space, cloned apps and other users are not recorded: Android gives
  each its own usage history.
- On the phone, the app used last counts when two share the screen, picture-in-picture counts
  as the app behind it, what shows over the lock screen (calls, alarms, the camera) counts as
  Locked, and the home screen counts as an app.
- On Wayland other than Hyprland (GNOME, KDE), the foreground app is "unknown" (see the
  platform notes).
- Web pages are recorded only in browsers with the extension, and only while the agent
  runs on the same machine. Firefox and Zen give the extension a different origin in each
  profile, so each needs adding to `bridge_origins`.
- A device can send 100,000 events or 64 MB a day (UTC). Past that the hub answers `429`, and
  the agent keeps the rest and sends it later.
- The hub speaks plain HTTP; TLS comes from a proxy or a private network in front of it.
- The dashboard reads at most 62 days at a time (400 for the CSV export), and the hub
  keeps 400 days unless `--retain-days` says otherwise.
- Gaps are shown, not prevented: the person on a monitored device can stop the agent or
  the extension, and the dashboard says so (Not recording, No data, Not heard from).
- Only Xbox-style (XInput) controllers count as input; others, such as a PlayStation
  controller without Steam, don't. A fullscreen game left paused counts as active for up
  to an hour, unless the screen goes off, locks or the machine sleeps first.
- Agents before 1.2 don't say they are going to sleep, so their nights show as Not heard
  from and No data: install the newest on every device.
- Opera's and Vivaldi's private windows can't be turned off by policy.
- A program written for it and run in the child's account can unseal the agent's token and
  add made-up app time where nothing was recorded (see Security). A forged "going to sleep"
  followed by stopping the agent looks like a real sleep until the agent runs again; it then
  shows as Not recording.
- A device whose clock runs more than 3 minutes ahead shows nothing live; **Clock · ahead**
  says why. Desktops keep their clock by the internet, and the phone corrects itself by the
  hub's.
- On a Modern Standby laptop whose System log can't be read, an End task followed by sleep
  shows at most 10 minutes as Not recording and the rest as No data until the agent runs.

---

## Data model

All events land in one `events` table. Each carries an `id` (32 hex characters)
that the agent gives it, and intervals are at most 60 s long:

| type       | meaning                                    | fields used                     |
|------------|--------------------------------------------|---------------------------------|
| `app`      | foreground window interval                 | app, title                      |
| `web`      | active-tab interval (from the extension; the agent sends `browser`) | url, title, domain |
| `idle`     | no input for `afk_threshold` s (was `afk`) |                                 |
| `locked`   | the screen locked                          |                                 |
| `sleep`    | machine asleep (or, before 1.2, the agent not running) |                     |
| `stopped`  | the machine on, the agent not recording    | app (`agent`), title: `ended`, `stopped`, `paused` or `signed out` |
| `boot`     | machine boot time (a point: no end)        |                                 |
| `wake`     | the screen came on or the machine woke (a point) |                           |
| `shutdown` | agent stopping (a point)                   | title: `system` (the machine shutting down), `logoff` (signing out) or `stopped` (by hand) |
| `status`   | how one part is (a point)                  | app: the part, title: `ok` or the problem; part `clock` (`ahead`) is set by the hub |
| `clock`    | the device's clock was changed (a point)   | title: the change, e.g. `+2d 3h` |

Each has `ts_start` and `ts_end` (epoch seconds). The first agent's `browser` and
`afk` are stored as `web` and `idle`; any other type is kept and shown under its own name.
A `stopped` stretch never takes time from an app or a page; it fills time nothing else
covers. The hub keeps each device's newest `status` per part (`statuses` table) and the
`version` its agent last posted.

## API

`GET /health` (and `/healthz`) answer without a login. Every path also works under
`/xrnmoni/`.

### Ingest

`POST /api/events` with `Authorization: Bearer <device token>`:

```json
{"device": "laptop", "os": "linux", "version": "1.2.0", "events": [
  {"id": "9b1c0e0d6f2a4b7e8c3d5a1f0e2b4c6d", "type": "app", "app": "code", "title": "main.py",
   "url": null, "domain": null, "ts_start": 1795100000.0, "ts_end": 1795100030.0, "duration": 30.0}
]}
```

- `id` is the agent's UUID (32 hex digits; dashes and capitals are ignored). An event
  whose id is already stored is skipped, so a batch can be sent again safely. Events
  without an id are taken as before.
- Per event: `ts_start` is required, a number, not before 2000; `ts_end` (or
  `ts_start + duration`) not before it and at most an hour later (agents send pieces of at
  most 60 s); neither more than 10 minutes ahead of the hub's clock, so a made-up event
  dated ahead can't hide what comes next;
  `type` lower-case letters, digits, `_` or `-`; text fields are strings (cut to
  200 characters for `app`, 1000 for `title`, 4000 for `url`).
- Up to 10,000 events and 8 MB per post; `Content-Encoding: gzip` is accepted, and counts as
  what it unpacks to, here and against the day's 64 MB.
- `version` (optional, up to 40 characters) is the agent's; the Devices page shows it.
- A post with `"events": []` checks a token: `200` for one the hub takes, `401` for a
  wrong or revoked one. The installers and the phone's Save use it. Every `200` names the
  device the token posts as (`"device"`), which the installers use as the PC's name.
- Events refused for their time (more than 10 minutes ahead, or longer than an hour) set
  the device's `clock` status to `ahead` until a post is taken cleanly.

A well-formed batch is answered `200` even if some events in it fail their check:

```json
{"ok": true, "inserted": 41, "duplicates": 2,
 "rejected": [{"index": 7, "id": "9b1c0e0d6f2a4b7e8c3d5a1f0e2b4c6d", "error": "ts_start must be a number"}]}
```

`rejected` lists the events that were not stored, by their place in the batch; drop
them, don't send them again. A batch is refused whole only when it is malformed:
`400` (not a JSON object, `events` not a list, too many events, no `device` with the
old shared token), `401` (wrong or revoked token), `413` (too large), `429` (locked
out, or past what a device may send in a day; `Retry-After` says for how long).

### Reads

Sign in with `POST /api/session` (Basic auth and an `X-Xrn-Client` header; sets the
cookie), send the cookie with `X-Xrn-Client` afterwards, or send Basic auth with every
request. `DELETE /api/session` signs out; `DELETE /api/sessions` (the owner, with the hub's
own users file) signs everyone out with a new session key and answers the caller with a new
cookie. Times are epoch seconds; each read takes `device=` for one device.

| | |
|---|---|
| `GET /api/devices` | each device, when it was last heard from, its `version`, `now`: what it's doing, `statuses`: each part's newest, `silent`: `{"since"}` when it is not heard from, and `rest`: `{"type": "off" or "asleep", "since"}` when its quiet is explained |
| `DELETE /api/devices/<name>` | the owner only: revokes the device's tokens and deletes everything it sent |
| `GET /api/day?since=&until=` | per device: `active`, `totals` by type, `apps`, `sites`, `categories`, `first`, `last`, `sittings` (stretches of active time with no break of 5 minutes), `longest` (`[start, end]` of the longest, or null), `nodata` (seconds), and the timeline (`segments`, `web`, `marks`, `gaps`; `timeline=0` leaves it out); beside `devices`, `active`: their active time together, an hour on two at once counted once, and `categories`: the same for each category |
| `GET /api/days?bounds=t0,t1,…` | per day (`t0`–`t1`, `t1`–`t2`, …) and device: active time, totals, categories, top apps and sites; and per day `active` and `categories`, the devices' together |
| `GET /api/coverage?bounds=t0,t1,…` | per device and day: `length` (up to now), `recorded` (any event, each moment once), `stopped` and `nodata`, in seconds |
| `GET /api/detail?since=&until=&app=` | an app's window titles with time; `site=` a site's pages; `category=` a category's apps and sites |
| `GET /api/activity?since=&until=` | the events themselves, newest first (`limit=`, up to 20,000) |
| `GET /api/export?since=&until=&tz=` | the same as CSV, times in zone `tz` |
| `GET /api/summary?device=&since=&until=` | the first server's per-device totals |
| `GET /api/categories` | the category rules; `ETag` is their version |
| `PUT /api/categories` | the owner only: `{"rules": [{"kind": "app" or "site", "pattern", "category"}]}`; needs `If-Match` (`428` without, `412` if changed) |
| `GET /api/targets` | the daily targets per category; `ETag` is their version |
| `PUT /api/targets` | the owner only: `{"targets": [{"category", "seconds", "weekend"}]}`, `seconds` for Monday to Friday and `weekend` for Saturday and Sunday (0 to 86400, or null for none those days; without `weekend`, `seconds` holds every day); `If-Match` as for the rules |
| `GET /api/changes?seq=&wait=` | answers `{"seq"}` as soon as an agent posts, or after `wait` seconds (at most 30) |
| `GET /api/tokens` | the owner only: one row per device: its token's `id`, `device`, `created`, the device's `last_seen`, `code`: the `id` answered with the setup code it came from (its own without one), and `used`: whether it has posted an event (never the token) |
| `POST /api/tokens` | the owner only: `{"device"}` makes a token, answered `{"id", "device", "token", "code", "code_s"}` this once; `409` for a name in use, unless `"again": true`, which gives that device another, its old one ending at the new one's first event |
| `DELETE /api/tokens/<id>` | the owner only: revokes that device's token, and one still waiting to be used |
| `POST /api/setup` | `Authorization: Code ABCD-2345`: a setup code's `{"device", "token"}`, another token each time; `410` once one of them has posted an event (or after ten), `401` if wrong or expired, `429` after too many wrong ones |
| `GET /api/viewers` | the owner only: who can sign in (`people`: each `name`, `owner`, when a monitor was `added`, and `watches`: whether they can open the dashboard; from a shared users file, only those who can), and whether the People page may change them (`manageable`: the hub keeps its own users file) |
| `POST /api/viewers` | the owner only: `{"name", "password"}` adds a monitor, or gives one already there that password |
| `DELETE /api/viewers/<name>` | the owner only: removes a monitor's sign-in (never the owner's) |
| `GET /api/downloads` | a viewer, **or a device token**: the files in `DIR/downloads` with `kind`, `version`, `size`, `sha256` and an `href` that fetches it without a login for an hour |

A range is at most 62 days (400 for the export). `GET /get` is the downloads page, which
opens with a viewer's sign-in, with a setup code, or with the device token the new device will
post with, so the owner's password is never typed on a monitored device. A file of the hub's
that can't be read or written (a full disk) is answered `503` with its name, and nothing is
changed. That includes signing out: the cookie still works then.

## Roadmap / easy extensions

- Screenshots on an interval (add a `screenshot` event type + static file store).
- Alerts (notify when a device uses X for more than N minutes).
