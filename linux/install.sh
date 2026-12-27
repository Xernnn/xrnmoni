#!/usr/bin/env bash
# Install the xrnmoni agent for the current user on Linux: a venv with its
# requirements, a config file (copied from the example, with a fresh bridge secret,
# if there is none yet) and a systemd user unit that runs it with the graphical
# session. Run it from a checkout or the unpacked xrnmoni-linux bundle, which it then runs from
# (keep the folder); run it again after pulling or unpacking a newer one to update. The browser
# extension is copied to ~/.local/share/xrnmoni/extension, which stays where it is: load that one.
#
#   linux/install.sh [--hub URL] [--token TOKEN] [--device NAME]
#
# --hub, --token and --device go into the config (new or not): the hub's address with its path,
# the device token made for this machine, and the name the dashboard shows. With all three on a
# first install the agent starts at once.
#
# XRNMONI_CONFIG  the config file (default ~/.config/xrnmoni/agent.toml)
# XRNMONI_VENV    the venv (default <checkout>/agent/.venv)
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
config_home=${XDG_CONFIG_HOME:-$HOME/.config}
config=${XRNMONI_CONFIG:-$config_home/xrnmoni/agent.toml}
venv=${XRNMONI_VENV:-$repo/agent/.venv}
unit=xrnmoni-agent.service
unit_dir=$config_home/systemd/user

settings=()
while [[ $# -gt 0 ]]; do
  case $1 in
    --hub) settings+=(server_url "${2:?--hub needs an address}"); shift 2 ;;
    --token) settings+=(token "${2:?--token needs the device token}"); shift 2 ;;
    --device) settings+=(device "${2:?--device needs a name}"); shift 2 ;;
    *) echo "usage: linux/install.sh [--hub URL] [--token TOKEN] [--device NAME]" >&2; exit 2 ;;
  esac
done

if [[ ! -x $venv/bin/python ]]; then
  python3 -m venv "$venv"
fi
"$venv/bin/pip" install --quiet -r "$repo/agent/requirements.txt"

secret=
if [[ ! -f $config ]]; then
  mkdir -p "$(dirname "$config")"
  secret=$("$venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(24))')
  (umask 077 && sed "s|^bridge_secret = \"\"|bridge_secret = \"$secret\"|" \
    "$repo/agent/config.example.toml" > "$config")
fi

# The settings given, each as a TOML string in place of its line (or added at the top).
if [[ ${#settings[@]} -gt 0 ]]; then
  "$venv/bin/python" - "$config" "${settings[@]}" <<'PY'
import json, re, sys
path, pairs = sys.argv[1], sys.argv[2:]
with open(path, encoding="utf-8") as f:
    text = f.read()
for key, value in zip(pairs[::2], pairs[1::2]):
    line = f"{key} = {json.dumps(value, ensure_ascii=False)}"
    text, found = re.subn(rf"(?m)^{key}\s*=.*$", lambda m: line, text, count=1)
    if not found:
        text = line + "\n" + text
with open(path, "w", encoding="utf-8") as f:
    f.write(text)
PY
fi

# Does the hub take the token? An empty batch posted with it, as the agent posts. A typo used to
# install "fine" and record into a spool the hub refused for ever, which only the journal showed.
# Exit 3 only when the hub refuses it (401, 403); an unreachable hub, or one refusing this
# address for a while (429), is only reported: the agent keeps what it records until it answers.
# Skipped while the config still has the example's token. Python 3.10 has no tomllib: tomli (the
# agent's own requirement there), else the three plain keys read from the file.
check_token() {
  "$venv/bin/python" - "$config" <<'PY'
import json, re, sys, urllib.error, urllib.request
try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None
with open(sys.argv[1], "rb") as f:
    raw = f.read()
if tomllib:
    cfg = tomllib.loads(raw.decode("utf-8"))
else:
    cfg = {}
    for key in ("server_url", "token", "device"):
        m = re.search(rf'(?m)^{key}\s*=\s*("(?:[^"\\]|\\.)*")', raw.decode("utf-8"))
        if m:
            cfg[key] = json.loads(m.group(1))
url, token = str(cfg.get("server_url", "")), str(cfg.get("token", ""))
if not url or not token or token == "change-me":
    sys.exit(0)
body = json.dumps({"device": str(cfg.get("device") or ""), "os": "linux", "events": []}).encode()
req = urllib.request.Request(url.rstrip("/") + "/api/events", data=body, method="POST",
                             headers={"Authorization": f"Bearer {token}",
                                      "Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=15) as r:
        reply = json.loads(r.read() or b"null")
except urllib.error.HTTPError as e:
    if e.code in (401, 403):
        print("token refused by the hub")
        sys.exit(3)
    if e.code == 429:
        print("the hub refuses this address for 15 minutes after too many wrong tries: check again later")
        sys.exit(0)
    print(f"hub not reachable (it said {e.code})")
    sys.exit(0)
except (OSError, ValueError) as e:
    print(f"hub not reachable ({e})")
    sys.exit(0)
if isinstance(reply, dict) and reply.get("ok") is True:
    print("token accepted by the hub")
else:
    print("hub not reachable (something else answers at that address)")
PY
}

check=0
check_token || check=$?
if [[ $check -eq 3 ]]; then
  echo "Not starting with a token the hub refuses: make a new one on the dashboard (Devices)," >&2
  echo "then run linux/install.sh --token <token> again." >&2
  exit 1
elif [[ $check -ne 0 ]]; then
  echo "Could not check the token with the hub (see above); installing anyway." >&2
fi

# systemd reads % as a specifier and the paths are quoted in ExecStart
esc() { local s=${1//%/%%}; printf '%s' "${s//\"/\\\"}"; }
template=$(<"$repo/linux/$unit")
template=${template//@PYTHON@/"$(esc "$venv/bin/python")"}
template=${template//@AGENT@/"$(esc "$repo/agent/agent.py")"}
template=${template//@CONFIG@/"$(esc "$config")"}
mkdir -p "$unit_dir"
printf '%s\n' "$template" > "$unit_dir/$unit"

# The browser goes on loading the extension from the folder it was given, so that has to be one that
# outlives this bundle. In place before the agent starts, which tells an older one of it.
extension=${XDG_DATA_HOME:-$HOME/.local/share}/xrnmoni/extension
mkdir -p "$(dirname "$extension")"
rm -rf "$extension.new"
cp -r "$repo/extension" "$extension.new"
rm -rf "$extension"
mv "$extension.new" "$extension"
echo "Browser extension: $extension"

systemctl --user daemon-reload
systemctl --user enable "$unit"

if [[ -n $secret && ${#settings[@]} -eq 6 ]]; then
  systemctl --user restart "$unit"
  cat <<MSG

Wrote $config and started $unit.
In the browser extension's options, set Secret to: $secret
(Firefox: also add the origin it shows to bridge_origins in the config.)
MSG
elif [[ -n $secret ]]; then
  cat <<MSG

Wrote $config.
1. Set server_url, token and device in it.
2. Start the agent:  systemctl --user start $unit
3. In the browser extension's options, set Secret to: $secret
   and add the origin it shows to bridge_origins in the config.
MSG
else
  systemctl --user restart "$unit"
  echo "Restarted $unit with $config"
fi
echo "Log: journalctl --user -u $unit -f"
