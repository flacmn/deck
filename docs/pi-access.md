# Reaching the owner's flacmn deck (notes for another machine)

The owner's real flacmn deck, as set up on 2026-11-02: a Raspberry Pi 4 on the home Wi-Fi.

## Network

- Address **192.168.100.116**. `flacmn.local` doesn't resolve from the owner's Mac, so use the address. The router
  also calls it `flacmn.lan`.
- Only a machine on the home network reaches it. A cloud session can't.

## SSH

```bash
ssh spcmn@192.168.100.116
```

- User `spcmn`, key login only, and `sudo` needs no password.
- The Mac holds the key: its `~/.ssh/id_ed25519.pub` is in the Pi's `authorized_keys`, and its known_hosts saves the
  Pi's host key under the name `flacmn.local` (`-o HostKeyAlias=flacmn.local`).
- **A new machine needs its own key added first.** From the Mac:
  `ssh spcmn@192.168.100.116 'cat >> ~/.ssh/authorized_keys' < new_key.pub`

### Keys waiting to be added

Run each from the Mac, then move it to "Added" below.

(none)

### Added

- The Mac's own key (2026-11-02).
- Sam's Linux desktop (owner-Home), `alec@owner-Home (flacmn audit)` (2026-11-03).

## The phone service

- The systemd unit `piplayer-phone` runs `/home/spcmn/flacmn-pi/.venv/bin/python -m piplayer.phone --music /mnt/music`.
- `journalctl -u piplayer-phone -n 30` shows the album count, the pairing code, and one timing line per song sent.
- Home port 8780 is plain HTTP and answers the home network only. Away port 8781 is HTTPS with a pinned
  certificate, opened on the router by UPnP. See [phone-streaming.md](phone-streaming.md) for the API.
- Each pairing code pairs one device. The current one is the last line matching:
  `journalctl -u piplayer-phone --no-pager | grep -o "code [a-z ]*is [0-9]*" | tail -1`

## Code on the Pi

- `/home/spcmn/flacmn-pi` is a **copy, not a git clone**, so `git checkout` doesn't work there.
- **Since 2026-11-25 (afternoon) it's local branch `design/deck-cards`** (feature/deck-remote + card grids and light/dark),
  backup of the copy before it in `~/flacmn-pi.bak-20261125b`. Before that, it was local branch `deploy/deck-2026-11-25` (main at 1d6f368, room tuning phase 4, merged with
  `knob/faster-scroll`), recorded in `~/flacmn-pi/DEPLOYED`. The copy before that is in `~/flacmn-pi.bak-20261125`,
  with `/etc/mpd.conf.bak-20261125` and `~/.config/piplayer/config.toml.bak-20261125`.
- **No DAC on this deck yet** (2026-11-25: no HAT found, no overlay): MPD plays to HDMI ("HDMI (testing)",
  `default:CARD=vc4hdmi1`), and config.toml's `[room]` points the sweep and CamillaDSP there too. When the DAC Pro is
  fitted, run `deploy/install.sh --mpd-conf --audio rpi-dacpro` and drop those two `[room]` lines.
- Room tuning was added by hand, as install.sh does it: snd-aloop (card 7), CamillaDSP 3.0.1 in /usr/local/bin,
  the `camilladsp` and `piplayer-room` services, and MPD's "Room correction" loopback output.
- To update it, copy a checkout over the folder, leaving its `.venv` alone, then restart the service:
  ```bash
  rsync -a --exclude .venv --exclude '*.egg-info' --exclude __pycache__ ./ spcmn@192.168.100.116:flacmn-pi/
  ssh spcmn@192.168.100.116 'sudo systemctl restart piplayer piplayer-phone piplayer-room'
  ```

## The music drive

- A USB stick (`/dev/sda1`, UUID `5CC8-E6B0`, vfat), mounted read-only at `/mnt/music` by `/etc/fstab`. The fstab
  from before that change is in `/etc/fstab.bak-20261102`.
- It holds 176 albums (about 2,685 FLAC files). It is the owner's library: don't write to it unless asked.

## Measured 2026-11-02

- The Pi sends 4–10 MB/s over its Wi-Fi (5 GHz, −56 dBm). The stick reads at 140 MB/s, and the Pi's CPU isn't
  the limit.
- The phone fetched each song whole before playing it, so a new album's first song took 2–12 s to start.
  flacmn-mobile branch `stream/play-partial` plays a FLAC while it arrives instead. It's in progress: Dart tests
  pass, and the on-device test against this Pi was still being run.
- The folder `Almendra/Almendra` holds an MP3 and a FLAC copy of each song, so both get streamed.
