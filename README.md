# flacmn deck™

*Repo `flacmn-pi`; package and command `piplayer`. Part of the flacmn family (flacmn desktop, flacmn on the phone, flacmn on the Pi).*

This repo also provides **flacmn server**, the headless version of the Deck's phone-facing streaming service.
Both run `piplayer.phone`. See [the server guide](docs/server.md) for an always-on computer.

The Raspberry Pi library player: a knob-only music player for your own library on a 3.5″ 480 × 320 screen. It shows every album with its quality, and a live oscilloscope of the music in the album's colour. It's product 4 in the spcmn plans.

It's ported from the browser mockup (`spcmn_software_products/reference/pi-player-mockup.html`). It has the same screens (Home, Albums, Album, Now playing, Library stats), the same knob controls, the flacmn ferrofluid logo, and the XY scope (the wave style was taken off in 2026-11).

Its screens follow flacmn's watercolour design, as on desktop and the phone: every album washed in its own colour,
paper and charcoal elsewhere, Heros and Plex Mono. It's open code under the Apache License 2.0 (LICENSE, NOTICE;
third-party parts in THIRD-PARTY-NOTICES.md). **flacmn™, flacmn deck™, flacmn deck pro™** and the mn mark are specmn
studio's trademarks, which the licence doesn't grant: anyone may build and sell a player that runs this software, but
not call it a flacmn deck or put the mark on it ([TRADEMARKS.md](TRADEMARKS.md)).

## How it works

- **Playback: MPD.** It runs as its own service. piplayer talks to it over its socket, so MPD (GPL) stays a separate program.
- **Library:** piplayer scans the music folder itself to get album, quality, format and cover. It reads FLAC headers directly and uses tinytag (MIT) for other formats. Results are cached in `~/.cache/piplayer/library.json`, so later starts only re-read albums that changed.
- **Oscilloscope:** reads MPD's FIFO output (raw 44.1 kHz 16-bit stereo).
- **Display:** pygame (SDL2), straight on the panel through KMS/DRM, with no desktop needed.
- **Knobs:** two rotary encoders on GPIO through gpiozero. Anywhere else, the keyboard stands in.

| Knob | Turn | Push | Hold |
|---|---|---|---|
| Left | volume (5 a click) | play/pause; twice: next track; three times: back (the track before in its first 3 s) | while the right turns: jump by letter |
| Right | scroll (seek ±10 s while playing) | select (Now playing: the cover or the 2D scope) | back |

On the keyboard, the right knob is Up/Down, Enter, and Backspace or Escape (hold). The left knob is `+`/`-` and Space.

After 10 s without a knob, with a song loaded, the screen sleeps to the 2D scope alone, in the album's colour (a still dot while paused; with nothing loaded it doesn't sleep); any knob wakes it to where it was (`idle` under `[display]`, 0 for never).

Spinning the right knob fast through a long album list speeds up the scrolling.

While the library loads it says how far it has got. Home has Now playing, Artists, Albums and Library stats. Artists lists each artist with their album count and opens their albums; the Albums screen lists every album A to Z by title: cover, title with the artist and year under it, and its quality in a word (Hi-res, Lossless or Compressed); the format is on the album's page.

## Run it on a Mac (no Pi or MPD needed)

The quick way: `./run.sh` sets up `.venv` on its first run, then opens the player in a window on `/Volumes/MUSIC` (or `./run.sh <folder>`). By hand:

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

```bash
.venv/bin/python -m piplayer --window --scale 2 --music /Volumes/MUSIC
```

Without MPD running, it uses a simulated player: time passes and tracks advance, but there's no sound, and the scope draws the mockup's stand-in signal.

Other flags:
- `--player mpd` forces MPD.
- `--rescan` ignores the library cache.
- `--shots DIR` saves a PNG of every screen and quits.

Tests:

```bash
.venv/bin/python -m pytest
```

## Stream to the phone

The Pi can serve the whole library to **flacmn on the phone** over the home network, even without a screen,
knobs or MPD:

```bash
.venv/bin/python -m piplayer.phone --music /mnt/music
```

It prints the address and a 6-digit pairing code. On the phone, open Settings › Connect to flacmn deck or server. Only a
paired phone gets anything, and only the library's own files. `deploy/install.sh` installs it as the
`piplayer-phone` service; the code is then in `journalctl -u piplayer-phone`.

Away from home, the phone connects straight to the player through the home router, encrypted, with no server in
between: the player asks the router to open a port (UPnP or NAT-PMP) and says in plain words whether that works on
this connection (`python -m piplayer.phone --check`). How it works for owners: [docs/away-from-home.md](docs/away-from-home.md).
The protocol, an end-to-end test and the phone side's plan: [docs/phone-streaming.md](docs/phone-streaming.md).

**On any computer that stays on** (a Mac mini, a Linux box, a NAS, a Windows PC): the same service, without a deck,
as **flacmn server**: `pip install -e ".[server]"`, then `python -m piplayer.server install --music ~/Music`. Guide:
[docs/server.md](docs/server.md).

## Set up a deck from flacmn desktop

The easy way: flacmn desktop's **Settings › flacmn deck › Set up a deck** writes the SD card (Raspberry Pi OS Lite and
this player, with the deck's name and Wi-Fi). Put the card in and turn the deck on: the first time, it installs itself
over the internet (about 10 minutes) and restarts into flacmn deck. How it works: [docs/sd-card.md](docs/sd-card.md).
`python tools/make_bundle.py` packs what goes on the card.

**Sending albums to the deck.** The same service takes albums from the phone and from desktop flacmn (Send Music ›
flacmn deck) at home, and keeps them on the SD card in `received_dir` (`~/flacmn/received`), beside the read-only
drive. The library (knobs and phone) reads both; an album on both shows once. MPD reads them through
its own music folder, `/var/lib/piplayer/music` (`drive` and `received`). Protocol, MPD layout, and the one-time
steps for a deck installed before 2026-11-09: [docs/receive-albums.md](docs/receive-albums.md).

## Install on the Pi

On Raspberry Pi OS Bookworm (Lite is fine). Clone this repo, then:

```bash
./deploy/install.sh --mpd-conf --audio dac-zero --no-phone   # a Zero 2 W and a PCM5102A DAC, no streaming (the old normal model)
./deploy/install.sh --mpd-conf --audio rpi-dacpro            # flacmn deck: a Pi 4 and the Raspberry Pi DAC Pro, with streaming and room tuning
./deploy/install.sh --mpd-conf --audio hifiberry             # a Pi with a HiFiBerry DAC+, with streaming
./deploy/install.sh --mpd-conf --audio jack                  # development: the Pi 4's own jack
./deploy/install.sh --streamer                               # streaming-only module: no screen, knobs or audio
```

Reboot once afterwards for the audio settings. flacmn deck is one model since 2026-11-16, a Pi 4 with the Raspberry Pi DAC Pro (`--audio rpi-dacpro`); the two
earlier models and their parts are in
[docs/hardware.md](docs/hardware.md). The DAC Pro (`rpi-dacpro`) is set up
by its overlay; MPD finds its card at each start (`deploy/audio-card.sh`), as its ALSA name isn't confirmed on a board yet.

The script installs MPD, the Python environment and a systemd service that starts piplayer at boot. Then:
- edit `~/.config/piplayer/config.toml` (`music_dir`, `received_dir`, knob pins);
- with `--mpd-conf`, `/etc/mpd.conf` is ready: its `music_directory` is `/var/lib/piplayer/music`, which the script
  fills with `drive` (a link to `music_dir`) and `received` (`received_dir`, bind-mounted); without it, set that
  `music_directory` yourself, or `drive_uri = ""` under `[mpd]` to keep MPD on the drive (received albums then don't
  play on the knobs);
- run `sudo systemctl start piplayer`.

A USB drive plugged in is mounted read only at `/mnt/music` (`deploy/99-piplayer-usb.rules`), and piplayer reads the
library again by itself, with "Reading the library… n of m albums" under the mark on Home: no restart after adding
albums or changing drives (`piplayer/watch.py`; only albums that changed are read). Not yet tried on a Pi.

Read [docs/hardware.md](docs/hardware.md) before buying a screen: plain SPI 480 × 320 panels are too slow for the scope and clash with a DAC HAT.

## Layout

```
piplayer/
  __main__.py   start-up, main loop, --shots
  config.py     TOML settings (config.example.toml)
  library.py    folder scan, FLAC header reader, cache, stats
  player.py     MpdPlayer (python-mpd2) and SimPlayer
  scope.py      FIFO reader, stand-in signal, XY drawing
  logo.py       the flacmn logo (static, charcoal)
  knobs.py      GPIO encoders and keyboard
  ui.py         the screens
  wave.py       a song's loudness shape, for Now playing's scrubber (read in the background, kept)
  room/         room tuning: the sweep, the cut-only fit, the CamillaDSP config, the phone's service
  phone.py      streaming the library to flacmn on the phone, and albums sent to the deck
  router.py     opening the away-from-home port on the router, and explaining the result
  colours.py    album colours chosen on desktop flacmn (POST /phone/colours)
deploy/         install.sh, audio.sh (the audio output for each model), mpd.conf, piplayer.service, piplayer-phone.service;
                firstrun.sh, deck-setup.sh and flacmn-deck-setup.service (a card written by flacmn desktop)
docs/           hardware notes, phone streaming
tests/          pytest, including a fake MPD server
tools/          make_bundle.py (the SD card's bundle), stream_bench.py, and fake_phone.py (the phone's side of room tuning)
```

## Room tuning (in progress)

The phone measures the room and the player cuts its bass peaks (20–300 Hz, cuts only) with CamillaDSP. The plan is
`spcmn/plans/room-tuning.md` in the repo. Built so far: the maths and the service the phone talks to, both tried on a Mac
with a simulated room. Nothing is played or recorded for real yet.

```bash
.venv/bin/pip install -e ".[dev,room]"
.venv/bin/python -m piplayer.room.service --simulated --host 127.0.0.1     # prints the pairing code
.venv/bin/python tools/fake_phone.py --code 123456                          # in another terminal
```

The fake phone finds the service over Bonjour (`_flacmn-player._tcp`), pairs, measures 5 positions in the simulated
room, prints the proposed cuts, and applies them (which only writes the CamillaDSP config, here).

On the deck (phase 4, `piplayer/room/chain.py`; not yet tried on a Pi): `install.sh` loads the ALSA loopback at
boot, installs CamillaDSP 3.0.1 (a separate GPL-3 program, like MPD) as `camilladsp.service`, idle until it's given a
correction, and starts `piplayer-room.service`. The sweep pauses the music and has the DAC to itself; Keep the cuts on
the phone switches MPD to its "Room correction" output, into the loopback and through CamillaDSP to the DAC; off sends
it straight to the DAC again, bit-perfect. Home shows **Tune your room  On/Off** once the room has been tuned; push
the right knob on it to switch.

With the cuts comes a **room report** from the same sweeps: how long sound lingers by band, the strongest early
echo (how much further it travelled), a room dimension the bass peaks suggest, deep dips the cuts can't fix, and
plain tips. Try it with a reverberant simulated room: `python -m piplayer.room.service --simulated --sim-reverb 0.7,0.45`
and `tools/fake_phone.py`.
## Licences

All of piplayer's dependencies allow closed-source or open release, so the product's licence is still open:
- pygame-ce: LGPL-2.1, dynamically linked
- python-mpd2: LGPL-3.0
- numpy: BSD
- tinytag: MIT
- gpiozero: BSD
- zeroconf: LGPL-2.1+ (room tuning only; with ifaddr, MIT)
- CamillaDSP 3.0.1 (room tuning): GPL-3.0, a separate program like MPD, installed by install.sh and reached only over its websocket

MPD is GPL-2 and runs as a separate program. Shipping it inside an SD-card image brings source-offer obligations; see PLANS.md, product 4. These are planning notes, not legal advice.

## Screens

Rendered with `--shots` at 2× (the panel shows them at 1×), from the lab's test library (flacmn-lab `personas/ruth/music`) since 2026-11-30:

| | |
|---|---|
| ![Home](docs/screens/1-home.png) | |
| ![Artists](docs/screens/4a-artists.png) | ![An artist's albums](docs/screens/4a-artist.png) |
| ![Albums, A to Z](docs/screens/4-albums.png) | |
| ![Album](docs/screens/5-album.png) | ![Now playing](docs/screens/2-now-playing.png) |
| ![Now playing, the scope tab](docs/screens/3-now-playing-scope.png) | ![Library stats](docs/screens/6-stats.png) |
