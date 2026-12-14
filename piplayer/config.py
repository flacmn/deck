"""Settings, from a TOML file (see config.example.toml), overridden by command-line flags."""

from __future__ import annotations

import os
import tomllib

# beside phones.json: "123456 <pid>", written by the phone service (phone.py) for the deck's screen to show
# (ui.pairing_code); here so the screen needn't import phone.py
CODE_FILE = "pairing-code"

PAIR_SENTENCE = "Type this code on your phone: flacmn › Devices."


def spaced_code(code: str) -> str:
    """ "316408" as "316 408"."""
    return f"{code[:3]} {code[3:]}"


def pairing_lines(name: str, code: str, address: str = "") -> list[str]:
    """What the deck's Pair a device page and the server's terminal both say: the name, the code, the address, then the
    sentence."""
    return [name, spaced_code(code), *([address] if address else []), PAIR_SENTENCE]


DEFAULTS = {
    # what the phone shows for this deck, such as "Sam's flacmn deck"
    "name": "Deck",
    # "deck", or "server": the streaming service alone on an always-on computer (docs/server.md; --server)
    "kind": "deck",
    "music_dir": "/mnt/music",
    "cache_dir": "~/.cache/piplayer",
    # albums sent to the deck from the phone or desktop flacmn, on the SD card (docs/receive-albums.md); read with music_dir
    "received_dir": "~/flacmn/received",
    # drive_uri and received_uri: where MPD finds music_dir and received_dir inside its music_directory (deploy/mpd.conf:
    # /var/lib/piplayer/music, holding the links "drive" and "received"); drive_uri "" if music_directory is music_dir
    "mpd": {
        "host": "localhost",
        "port": 6600,
        "fifo": "/tmp/mpd.fifo",
        "drive_uri": "drive",
        "received_uri": "received",
    },
    "display": {
        "scale": 0,
        "fullscreen": True,
        "fps": 60,
        "idle": 10,
        "appearance": "light",  # light or dark until a song is loaded; Home's Appearance changes it
        "width": 0,
    },  # layout units across (0: fill the screen's shape; 533 for 800 x 480)
    # flacmn on the phone streams and copies albums from here (python -m piplayer.phone); phones.json keeps the pairings
    # away: phones reach it from anywhere, straight through the home router (no server); see docs/away-from-home.md
    "phone": {
        "port": 8780,
        "pairings": "~/.local/share/piplayer/phones.json",
        "away": True,
        "away_port": 8781,
        "away_address": "",
        # the port asked for on the router first: 443 gets through Wi-Fi that lets only web traffic out (0: away_port)
        "away_public_port": 443,
    },
    # BCM pin numbers. These avoid I2S (18-21) and I2C (2, 3), which a HiFiBerry DAC uses, and the SPI pins.
    "knobs": {"gpio": True, "flip": False, "left": {"a": 5, "b": 6, "sw": 13}, "right": {"a": 22, "b": 23, "sw": 27}},
    # room tuning (piplayer/room): the service the phone measures the room with, and the CamillaDSP config it writes
    "room": {
        "simulated": False,
        "port": 8791,
        "name": "",
        "positions": 5,
        "sweep": 8.0,
        "level": -12.0,  # seconds, and dBFS (never above -6)
        "device": "auto",  # what the sweep plays through ("auto": the DAC, as plughw:)
        "hdmi_for_testing": False,  # no DAC fitted: "auto" uses HDMI (testing only, never a feature)
        "pairings": "",  # "": the phone link's (phone.pairings), so one pairing serves both
        "camilladsp_config": "~/.config/piplayer/camilladsp.yml",
        "camilladsp_version": 3,
        "camilladsp_capture": "hw:Loopback,1",
        "camilladsp_playback": "auto",  # "auto": the DAC
        # MPD's "Room correction" output sends everything at this rate (deploy/mpd.conf), so CamillaDSP has one
        "samplerate": 96000,
        "camilladsp": "camilladsp",
        "camilladsp_port": 1234,
        "state": "~/.local/share/piplayer/room-correction.json",  # on or off, read by the screen too
        "kept": "",  # "": room-result.json beside camilladsp_config
        "sim_delay": 0.0,
    },
}

SEARCH = ["~/.config/piplayer/config.toml", "/etc/piplayer.toml"]


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(a[k], v) if isinstance(v, dict) and isinstance(a.get(k), dict) else v
    return out


def load(path: str | None = None) -> dict:
    cfg = DEFAULTS
    for p in [path] if path else SEARCH:
        p = os.path.expanduser(p)
        if os.path.exists(p):
            with open(p, "rb") as f:
                cfg = _merge(cfg, tomllib.load(f))
            cfg["_file"] = p
            break
    else:
        if path:
            raise FileNotFoundError(path)
    return cfg
