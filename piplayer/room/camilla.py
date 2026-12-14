"""The correction as a CamillaDSP config: capture from the ALSA loopback MPD plays into, the cuts on both channels,
playback to the DAC.

    MPD ──alsa──> snd-aloop (hw:Loopback,0) ··· hw:Loopback,1 ──> CamillaDSP ──> the DAC

Written by hand (no YAML library on the Pi). Field names follow CamillaDSP's README:
  v2   sample formats S32LE etc.; a Filter step per channel ("channel: 0")
  v3   a Filter step takes a list ("channels: [0, 1]")
  v4   sample formats renamed to ALSA's own (S32_LE)

Not yet run against a real CamillaDSP: check it with `camilladsp --check` on the Pi (phase 4) before relying on it.
"""

from __future__ import annotations

import os

FORMATS = {2: "S32LE", 3: "S32LE", 4: "S32_LE"}


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _num(x: float, places: int) -> str:
    s = f"{x:.{places}f}".rstrip("0").rstrip(".")
    return s if "." in s else s + ".0"


def config_yaml(
    filters,
    playback: str = "hw:sndrpihifiberry",
    capture: str = "hw:Loopback,1",
    samplerate: int = 44100,
    chunksize: int = 1024,
    version: int = 3,
    channels: int = 2,
    fmt: str | None = None,
    title: str = "flacmn deck room correction",
) -> str:
    """The config text. `filters` are fit.Peaking (or anything with freq, gain and q)."""
    if version not in FORMATS:
        raise ValueError(f"CamillaDSP version {version} is not one this writer knows (2, 3 or 4)")
    fmt = fmt or FORMATS[version]
    names = [f"room_{i + 1}" for i in range(len(filters))]
    out = [
        f"# {title}: {len(filters)} peaking cut{'s' if len(filters) != 1 else ''} below 300 Hz.",
        "# Made by flacmn deck's room tuning; written again each time a correction is applied.",
        "devices:",
        f"  samplerate: {int(samplerate)}",
        f"  chunksize: {int(chunksize)}",
        "  enable_rate_adjust: true          # the loopback and the DAC run on different clocks",
        "  capture:",
        "    type: Alsa",
        f"    channels: {channels}",
        f"    device: {_q(capture)}",
        f"    format: {fmt}",
        "  playback:",
        "    type: Alsa",
        f"    channels: {channels}",
        f"    device: {_q(playback)}",
        f"    format: {fmt}",
    ]
    if filters:
        out.append("filters:")
        for name, p in zip(names, filters):
            if p.gain > 0:
                raise ValueError("room correction only cuts")
            out += [
                f"  {name}:",
                "    type: Biquad",
                "    parameters:",
                "      type: Peaking",
                f"      freq: {_num(p.freq, 2)}",
                f"      gain: {_num(p.gain, 2)}",
                f"      q: {_num(p.q, 3)}",
            ]
        out.append("pipeline:")
        steps = [[c] for c in range(channels)] if version == 2 else [list(range(channels))]
        for chans in steps:
            out.append("  - type: Filter")
            out.append(f"    channel: {chans[0]}" if version == 2 else f"    channels: [{', '.join(map(str, chans))}]")
            out.append("    names:")
            out += [f"      - {n}" for n in names]
    else:
        out += ["filters: {}", "pipeline: []"]
    return "\n".join(out) + "\n"


def write_config(path: str, filters, **kw) -> str:
    """Write the config (atomically: a half-written file is never left for CamillaDSP to read). Returns the path."""
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(config_yaml(filters, **kw))
    os.replace(tmp, path)
    return path
