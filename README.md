# flacmn deck™

A music player for a Raspberry Pi with a small screen and two knobs. It plays your own music library, shows each
album in a colour taken from its cover, shows the album's quality in one word, and draws an oscilloscope of the music
as it plays. It also streams the library to flacmn on the phone, and receives albums sent from the phone and from
flacmn on the desktop.

This repo also provides **flacmn server**: the deck's streaming service on its own, with no screen or knobs, for any
computer that stays on. Both run `piplayer.phone`. See [the server guide](docs/server.md) for an always-on computer.

| | |
|---|---|
| ![Home](docs/screens/1-home.png) | ![Album](docs/screens/5-album.png) |
| ![Albums, A to Z](docs/screens/4-albums.png) | ![Now playing](docs/screens/2-now-playing.png) |

The repo is `flacmn-pi`; the package and command are `piplayer`. It is one of the flacmn apps, with flacmn for the
desktop and flacmn on the phone.

## How it works

- **Playback** is MPD, running as its own service; piplayer talks to it over its socket.
- **The library** is read by piplayer itself (FLAC headers directly, tinytag for other formats) and cached in
  `~/.cache/piplayer/library.json`, so later starts only read albums that changed.
- **The scope** reads MPD's FIFO output (raw 44.1 kHz 16-bit stereo).
- **The display** is pygame (SDL2) straight on the panel through KMS/DRM, with no desktop needed. The layout is 320
  units high and as wide as the screen is.
- **The knobs** are two rotary encoders on GPIO (gpiozero). On a computer, the keyboard does the same.

| Knob | Turn | Push | Hold |
|---|---|---|---|
| Left | volume | play/pause; twice: next track; three times: back | while the right turns: jump by letter |
| Right | scroll (seek while playing) | select | back; a second hold goes Home |

On the keyboard the right knob is Up/Down, Enter and Backspace or Escape (hold); the left is `+`/`-` and Space.

## Run it on a computer

No Pi or MPD is needed. `./run.sh [music folder]` sets up `.venv` on its first run and opens the player in a window.
By hand:

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m piplayer --window --scale 2 --music ~/Music
```

Without MPD running it uses a simulated player: time passes and tracks advance, with no sound. Other flags:
`--player mpd` forces MPD, `--rescan` ignores the library cache, `--shots DIR` saves a PNG of every screen and quits.

## Test

```bash
.venv/bin/python -m pytest
```

Ruff is configured in `pyproject.toml`: `ruff check` and `ruff format`.

## Install on a Pi

On Raspberry Pi OS Bookworm (Lite is fine), clone this repo and run one of:

```bash
./deploy/install.sh --mpd-conf --audio rpi-dacpro    # a Pi 4 with the Raspberry Pi DAC Pro
./deploy/install.sh --mpd-conf --audio hifiberry     # a Pi with a HiFiBerry DAC+
./deploy/install.sh --mpd-conf --audio dac-zero      # a Zero 2 W with a PCM5102A DAC, no streaming (--no-phone)
./deploy/install.sh --mpd-conf --audio jack          # development: the Pi's own headphone jack
./deploy/install.sh --streamer                       # streaming only: no screen, knobs or audio
```

Reboot once afterwards for the audio settings. The script installs MPD, the Python environment and a systemd service
that starts piplayer at boot. Then edit `~/.config/piplayer/config.toml` (`music_dir`, `received_dir`, knob pins; see
`config.example.toml`) and run `sudo systemctl start piplayer`. A USB drive plugged in is mounted read only at
`/mnt/music` and the library is read again by itself. Parts and screens: [docs/hardware.md](docs/hardware.md).

**From flacmn desktop:** Set up a deck writes the SD card, with the deck's name and Wi-Fi; on first boot the deck
installs itself ([docs/sd-card.md](docs/sd-card.md)). `python tools/make_bundle.py` packs what goes on the card.

## Stream to the phone

The same service runs without a screen, knobs or MPD. It prints its address and a 6-digit pairing code; on the phone,
open Settings › Connect to flacmn deck or server. Only a paired phone gets anything.

```bash
.venv/bin/python -m piplayer.phone --music /mnt/music
```

`deploy/install.sh` installs it as the `piplayer-phone` service. Away from home the phone connects directly to the
player through the home router, encrypted, with no other server involved ([docs/away-from-home.md](docs/away-from-home.md)).
On any computer that stays on, run it as **flacmn server**: `pip install -e ".[server]"`, then
`python -m piplayer.server install --music ~/Music` ([docs/server.md](docs/server.md)). The protocol is in
[docs/phone-streaming.md](docs/phone-streaming.md), sending albums to the deck in
[docs/receive-albums.md](docs/receive-albums.md), the phone as a remote in [docs/phone-remote.md](docs/phone-remote.md).

## Room tuning

The phone measures the room and the deck cuts its bass peaks (20 to 300 Hz, cuts only) with CamillaDSP, then reports
the room's decay by band, early echoes, a likely room dimension and dips the cuts can't fix. Home shows **Tune your
room** once a correction is saved; the right knob's push switches it on and off, and off is bit-perfect again.

```bash
.venv/bin/pip install -e ".[dev,room]"
.venv/bin/python -m piplayer.room.service --simulated --host 127.0.0.1     # prints the pairing code
.venv/bin/python tools/fake_phone.py --code 123456                          # in another terminal
```

## Layout

```
piplayer/       the app: ui*.py (screens), library.py, player.py, scope.py, knobs.py, wave.py, phone.py (the phone
                service), router.py (the away-from-home port), colours.py, room/ (room tuning)
deploy/         install.sh, audio setup, mpd.conf, systemd units, the first-boot scripts for a card from flacmn desktop
docs/           hardware, the phone protocols, setup guides
tests/          pytest, including a fake MPD server
tools/          make_bundle.py, stream_bench.py, fake_phone.py
```

## Licence and trademarks

Apache License 2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)); third-party parts in
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). MPD and CamillaDSP are GPL and run as separate programs.

**flacmn™, flacmn deck™** and the mn mark are trademarks of specmn studio. The licence doesn't grant them: anyone may
build and sell a player that runs this software, but not call it a flacmn deck or put the mark on it
([TRADEMARKS.md](TRADEMARKS.md)).
