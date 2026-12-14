# flacmn server: streaming from a computer that stays on

*For anyone with a computer that's always on (a Mac mini, a Linux box, a NAS, a Windows PC). It's the same streaming
service a flacmn deck runs, without the deck's screen, knobs, DAC or room tuning (owner, 2026-11-26: "allow streaming
from a user's always on machine").*

flacmn on the phone finds it on the home Wi-Fi, pairs once with a 6-digit code, and then streams any album in the
music folder, at home and away from home, exactly as it streams from a deck. Nothing of ours sits in between.

## Install

You need Python 3.11 or newer. ffmpeg is optional: with it, the phone can ask for smaller copies (CD quality, AAC)
away from home.

```bash
git clone <this repo> flacmn-pi && cd flacmn-pi
python3 -m venv .venv
.venv/bin/pip install -e ".[server]"          # Windows: .venv\Scripts\pip install -e ".[server]"
```

Try it by hand first:

```bash
.venv/bin/python -m piplayer.server --music ~/Music
```

It prints its address and the pairing code. On the phone: **Settings › Connect to flacmn deck or server**, tap the
computer's name and type the code. If it isn't listed (some Wi-Fi hides devices), choose **Type an address…** and
type the address it printed, such as `192.168.1.20:8780`.

Then make it start by itself:

```bash
.venv/bin/python -m piplayer.server install --music ~/Music
.venv/bin/python -m piplayer.server code       # the pairing code of the one running
```

| | What `install` does | To know |
|---|---|---|
| **Mac** | A launch agent (`~/Library/LaunchAgents/studio.specmn.flacmn-server.plist`) that starts at log-in, kept running, with `caffeinate -s` so the Mac doesn't sleep while it serves | For it to run with nobody logged in, turn on automatic log-in. Allow incoming connections for Python when macOS asks. Log: `~/.local/share/piplayer/server.log` |
| **Linux** | A systemd user service, `flacmn-server`, started now and at boot | `sudo loginctl enable-linger $USER` keeps it running logged out (install tries it). Log: `journalctl --user -u flacmn-server` |
| **Windows** | A scheduled task, `flacmn-server`, started at log-on with no window | Set the PC never to sleep while plugged in, and allow Python through Windows Firewall when asked. Bonjour comes from the `zeroconf` package (or Apple's Bonjour, if installed) |

`python -m piplayer.server uninstall` takes it off.

## Away from home

As on a deck ([away-from-home.md](away-from-home.md)): the server asks the router to open a port for it (UPnP or
NAT-PMP), on **443** outside when the router allows it, since Wi-Fi at a campus, hotel or office often lets only web
traffic out, else 8781. The phone pins the server's own certificate when it pairs, so nothing else can pose as it.

Where the router can't be opened (an internet provider that shares your address, two routers), **Tailscale** works:
install it on the computer and on the phone, signed in to your own account. The server tells the phone its Tailscale
name when it's next at home, and the phone tries it after the other ways.

## Phones

```bash
python -m piplayer.server phones           # the phones paired
python -m piplayer.server unpair <id>      # a lost phone stops working at once
```

The phone can do the same: Settings › Connect to flacmn deck or server lists the phones paired, with Remove. Forget on
the phone unpairs it on the server too.

## Settings

`~/.config/piplayer/config.toml` (all optional; [config.example.toml](../config.example.toml)):

```toml
kind = "server"            # the same as --server
music_dir = "~/Music"
name = "Living room Mac"   # what the phone shows; the computer's own name when unset
[phone]
port = 8780
away = true                # false: home only
away_public_port = 443     # 0: ask the router for away_port itself
away_address = ""          # a dynamic-DNS name and port, if you forward the port by hand
```

Albums the phone or desktop flacmn send to it land in `received_dir` (`~/flacmn/received`), beside the music folder,
never in it: the music folder is only read.
