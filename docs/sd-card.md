# A deck's SD card, written by flacmn desktop

Setting up a deck needs no Raspberry Pi Imager, SSH or install.sh by hand: flacmn desktop's **Settings › flacmn deck ›
Set up a deck** writes the card (flacmn-desktop `libmn/deck/`, on macOS and Windows). The owner chooses the card,
the kind of deck, its name and the Wi-Fi; the card is then ready to go in the deck. This was the "ready SD-card
image" approved on 2026-10-22 (docs/phone-streaming.md), built 2026-11-12.

## What's on the card

Raspberry Pi OS Lite (64-bit), the newest in Raspberry Pi's own list (the one Raspberry Pi Imager reads), downloaded
by flacmn desktop, checked against its SHA-256 and kept for the next card. On its boot partition flacmn desktop adds:

| File | What |
|---|---|
| `firstrun.sh` | this repo's `deploy/firstrun.sh` |
| `flacmn.env` | the owner's choices, as shell variables, each value single-quoted |
| `flacmn.tgz` | this repo, packed by `tools/make_bundle.py` (no tests, docs or tools; `BUNDLE.json` says which commit) |

and to `cmdline.txt`: `cfg80211.ieee80211_regdom=<country>` (with Wi-Fi) and
`systemd.run=/boot/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target`, the
way Raspberry Pi Imager starts its own firstrun.sh. The rest of the image is written as Raspberry Pi made it.

`flacmn.env` holds `FLACMN_HOSTNAME` (default `flacmn`), `FLACMN_USER` (`flacmn`), `FLACMN_MODEL`,
`FLACMN_WIFI_SSID`, `FLACMN_WIFI_PASSWORD`, `FLACMN_WIFI_COUNTRY` (two capital letters), `FLACMN_SSH_KEY` (only
when the owner asked for SSH from that computer) and `FLACMN_TIMEZONE` (the computer's). firstrun.sh checks each
before using it and falls back to the default for one it doesn't accept.

`FLACMN_MODEL` is what `deploy/deck-setup.sh` installs:

| Model | install.sh |
|---|---|
| `deck` | `--mpd-conf --audio rpi-dacpro` (flacmn deck: the Raspberry Pi DAC Pro on a Pi 4; one deck since 2026-11-16) |
| `pro` | the same as `deck` (cards written before 2026-11-16) |
| `hifiberry` | `--mpd-conf --audio hifiberry` |
| `jack` | `--mpd-conf --audio jack` (a Pi 4's jack, for trying it out) |
| `streamer` | `--streamer` (streaming to the phone only) |

flacmn desktop offers `deck`, `jack` and `streamer`. Every model streams to the phone, and the deck tunes the room.

## The first start

1. **`firstrun.sh`**, once, as root, before the network: the name (`/etc/hostname`, `/etc/hosts`); the account
   (Raspberry Pi's `userconf` renames the image's first user, else `useradd`; no password, sudo without one); the
   Wi-Fi as a NetworkManager connection (`flacmn-wifi`, the name as bytes so any name works) and its country; SSH
   with the key only, if asked; this repo unpacked into `~/flacmn-pi`; `flacmn-deck-setup.service` enabled. Then it
   deletes `flacmn.env` (the Wi-Fi password), `flacmn.tgz` and itself from the boot partition, takes `systemd.run`
   off `cmdline.txt`, and the Pi restarts. Log: `/var/log/flacmn-firstrun.log`.
2. **`deck-setup.sh`** (`flacmn-deck-setup.service`, once online): waits up to 5 minutes for the internet, then runs
   `install.sh` for the model as the deck's account (apt packages, the Python environment, the services; about 10
   minutes, longer on a Zero). On success it removes `/etc/flacmn-deck/setup.conf`, disables itself and restarts into
   flacmn deck, whose Home shows the phone's pairing code. On a failure (no internet, a mirror down) the unit tries
   again a minute later, and on every start until it works. What it's doing is written on the screen (tty1); the log
   is `/var/log/flacmn-setup.log`.

## Tested

`tests/test_firstrun.py` runs both scripts against a folder standing in for the Pi's root (the system commands
stubbed), with awkward Wi-Fi names and passwords and bad values. flacmn desktop's `tests/test_deck.py` builds a
Raspberry Pi OS-like image, adds the files, and checks the boot partition with `fsck.fat` and mtools; on 2026-11-12 a
card written by it was unpacked and this firstrun.sh run on it. **Not yet on a real Pi or a real card**: that the
current Raspberry Pi OS runs `systemd.run=` as Imager's systemd path does (newer images use cloud-init or
rpi-preseed in Imager), the Wi-Fi joining, and the whole install on a Zero 2 W.
