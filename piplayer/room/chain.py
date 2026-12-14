"""Room correction on the deck's audio path: switching it on and off, and
freeing the DAC for the measurement sweep.

    off:  MPD ──"DAC Pro" output──> the DAC                                      (as before: nothing in between)
    on:   MPD ──"Room correction" output──> hw:Loopback,0 ··· hw:Loopback,1 ──> CamillaDSP ──> the DAC
    both: MPD ──fifo──> /tmp/mpd.fifo (the scope, unchanged)

MPD has both outputs (deploy/mpd.conf); only one is enabled at a time, switched over MPD's own protocol, so nothing
is rewritten or restarted. CamillaDSP (GPL-3, a separate program like MPD, reached only over its websocket) runs as
a service in wait mode (`camilladsp -w -p 1234`, deploy/camilladsp.service): idle, holding no device, until it is
given a config. On: the DAC output off (the DAC freed), CamillaDSP given the config and started, the loopback output
on. Off: the loopback output off, CamillaDSP stopped (the DAC freed), the DAC output on again.

The state (on or off, the config, how many cuts) is kept in room-correction.json, read by the deck's screen and
written by whichever process switches it: the room service (the phone's Keep the cuts / Switch it off) or the screen
(Home › Room correction). A start puts the path back as the file says (`restore`).

Not yet run on a Pi: the websocket client follows CamillaDSP v3's websocket.md, and is tested against a stand-in.
"""

from __future__ import annotations

import base64
import contextlib
import json
import math
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable

import numpy as np

from . import wav

ROOM_OUTPUT = "Room correction"  # MPD's loopback output (deploy/mpd.conf)
SCOPE_OUTPUT = "scope"
NOT_DAC = re.compile(r"^(vc4hdmi|hdmi|headphones|loopback|b1|b2)", re.I)  # as deploy/audio-card.sh


class ChainError(Exception):
    """Something on the audio path didn't do what it was asked; the message is for the user."""


# ---- the DAC ----------------------------------------------------------------------------------------------------------
def dac_card(cards: str = "/proc/asound/cards") -> str | None:
    """The DAC's ALSA card id: the first card that isn't HDMI, the Pi's own jack or a loopback (as audio-card.sh
    picks it for MPD). None without one."""
    try:
        with open(cards, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    for m in re.finditer(r"^\s*\d+\s+\[(\S+)\s*\]:", text, re.M):
        if not NOT_DAC.match(m.group(1)):
            return m.group(1)
    return None


def hdmi_card(cards: str = "/proc/asound/cards") -> str | None:
    """The Pi's first HDMI output's ALSA card id (vc4hdmi0 on a Pi 4), or None."""
    try:
        with open(cards, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    for m in re.finditer(r"^\s*\d+\s+\[(\S+)\s*\]:", text, re.M):
        if re.match(r"^(vc4hdmi|hdmi)", m.group(1), re.I):
            return m.group(1)
    return None


def device(setting: str, plug: bool = False, cards: str = "/proc/asound/cards", hdmi: bool = False) -> str:
    """An ALSA device from the config: "auto" is the DAC found now (plughw: for the sweep, so ALSA converts it).
    With `hdmi` (the [room] setting hdmi_for_testing) a deck with no DAC fitted uses its HDMI output instead, through
    ALSA's hdmi: plugin (the Pi 4's vc4hdmi takes only IEC958 frames). For testing only: HDMI is never a feature."""
    if setting and setting != "auto":
        return setting
    card = dac_card(cards)
    if card is None and hdmi:
        h = hdmi_card(cards)
        if h is not None:
            return f"{'plug:' if plug else ''}hdmi:CARD={h},DEV=0"
    if card is None:
        raise ChainError("No DAC found")
    return f"{'plughw' if plug else 'hw'}:CARD={card}"


def software_volume(percent: int) -> float:
    """MPD's software mixer's gain for a volume of `percent` (its PercentVolumeToSoftwareVolume: e^(v/25) - 1, scaled
    to 1 at 100), so the sweep is never louder than music would be at the knob's setting."""
    v = max(0, min(100, int(percent)))
    return 1.0 if v >= 100 else (math.exp(v / 25.0) - 1) / (math.exp(4.0) - 1)


# ---- CamillaDSP's websocket (stdlib only) ------------------------------------------------------------------------------
class Camilla:
    """A small client for CamillaDSP's websocket: one connection per command (they're rare), text frames only."""

    def __init__(self, host: str = "127.0.0.1", port: int = 1234, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, port, timeout

    def command(self, name: str, arg=None):
        msg = json.dumps(name if arg is None else {name: arg})
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
                key = base64.b64encode(secrets.token_bytes(16)).decode()
                s.sendall(
                    (
                        f"GET / HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                    ).encode()
                )
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = s.recv(1024)
                    if not chunk:
                        raise ChainError("CamillaDSP closed the connection")
                    head += chunk
                head, rest = head.split(b"\r\n\r\n", 1)
                if b" 101 " not in head.split(b"\r\n", 1)[0]:
                    raise ChainError("CamillaDSP closed the connection")
                s.sendall(_frame(msg.encode()))
                reply = json.loads(_read_text(s, rest))
        except OSError:
            raise ChainError(f"CamillaDSP not answering on port {self.port}")
        out = reply.get(name, {}) if isinstance(reply, dict) else {}
        if out.get("result") != "Ok":
            raise ChainError(f"CamillaDSP refused {name}: {out.get('value') or out.get('result') or reply}")
        return out.get("value")

    def start(self, config_path: str) -> None:
        self.command("SetConfigFilePath", config_path)
        self.command("Reload")

    def stop(self) -> None:
        self.command("Stop")

    def state(self) -> str:
        return str(self.command("GetState"))


def _frame(payload: bytes, opcode: int = 1) -> bytes:
    """A masked client frame (clients must mask, RFC 6455 5.3)."""
    mask = secrets.token_bytes(4)
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def _read_text(s: socket.socket, buf: bytes = b"") -> str:
    """The next text message (fragments joined; pings and other control frames skipped)."""

    def need(n):
        nonlocal buf
        while len(buf) < n:
            chunk = s.recv(4096)
            if not chunk:
                raise ChainError("CamillaDSP closed the connection")
            buf += chunk
        out, buf = buf[:n], buf[n:]
        return out

    parts = []
    while True:
        b0, b1 = need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", need(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", need(8))[0]
        mask = need(4) if b1 & 0x80 else b""
        data = need(n)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        op = b0 & 0x0F
        if op == 8:
            raise ChainError("CamillaDSP closed the connection")
        if op in (0, 1, 2):
            parts.append(data)
            if b0 & 0x80:
                return b"".join(parts).decode()


# ---- MPD's outputs ---------------------------------------------------------------------------------------------------
class Mpd:
    """The few MPD commands the chain needs, over python-mpd2 (LGPL-3; MPD is reached over its socket)."""

    def __init__(self, host: str = "localhost", port: int = 6600):
        self.host, self.port = host, port

    def _client(self):
        from mpd import MPDClient

        c = MPDClient()
        c.timeout = 10
        try:
            c.connect(self.host, self.port)
        except OSError as exc:
            raise ChainError(f"MPD isn't answering ({exc}).")
        return c

    def run(self, fn: Callable):
        c = self._client()
        try:
            return fn(c)
        finally:
            with contextlib.suppress(Exception):  # the connection is being dropped, whatever state it is in
                c.disconnect()

    def outputs(self) -> list[dict]:
        return self.run(lambda c: c.outputs())

    def kinds(self) -> tuple[list[str], list[str]]:
        """MPD's output ids: (the DAC's, the loopback's). The DAC's are the ALSA outputs other than the loopback."""
        outs = self.outputs()
        loop = [o["outputid"] for o in outs if o.get("outputname") == ROOM_OUTPUT]
        dac = [
            o["outputid"]
            for o in outs
            if o.get("outputname") not in (ROOM_OUTPUT, SCOPE_OUTPUT) and o.get("plugin", "alsa") == "alsa"
        ]
        return dac, loop

    def enable(self, ids: list[str], on: bool = True) -> None:
        self.run(lambda c: [(c.enableoutput if on else c.disableoutput)(i) for i in ids])

    def release(self) -> dict:
        """Pause, and turn every ALSA output off so the DAC is free. Returns what to put back."""

        def go(c):
            st = c.status()
            outs = c.outputs()
            on = [
                o["outputid"]
                for o in outs
                if o.get("outputenabled") == "1"
                and o.get("outputname") != SCOPE_OUTPUT
                and o.get("plugin", "alsa") == "alsa"
            ]
            if st.get("state") == "play":
                c.pause(1)
            for i in on:
                c.disableoutput(i)
            return {"outputs": on, "volume": int(st.get("volume", -1) or -1)}

        return self.run(go)

    def restore(self, held: dict) -> None:
        """The outputs back as they were (the music stays paused: the user is measuring)."""
        self.run(lambda c: [c.enableoutput(i) for i in held.get("outputs", [])])


# ---- the switch ------------------------------------------------------------------------------------------------------
class Chain:
    """Room correction on or off, and the DAC lent to the sweep. Safe to call from two processes: each step reads
    MPD's and CamillaDSP's state as it is, and the state file is written atomically."""

    def __init__(
        self,
        cfg: dict,
        state_path: str,
        mpd: Mpd | None = None,
        camilla: Camilla | None = None,
        aplay: Callable | None = None,
        cards: str = "/proc/asound/cards",
    ):
        self.cfg = cfg  # the [room] settings
        self.state_path = os.path.expanduser(state_path)
        self.mpd = mpd or Mpd()
        self.camilla = camilla or Camilla(port=int(cfg.get("camilladsp_port", 1234)))
        self._aplay = aplay or _aplay
        self.cards = cards
        self._lock = threading.Lock()

    # the state file
    def state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **kw) -> dict:
        data = {**self.state(), **kw, "changed": time.time()}
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.state_path) or ".", prefix=".room-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.state_path)
        return data

    @property
    def on(self) -> bool:
        return bool(self.state().get("on"))

    def saved(self) -> bool:
        """A correction has been made (so the screen offers the switch)."""
        cfg = self.state().get("config")
        return bool(cfg) and os.path.exists(cfg)

    # switching
    def check(self, path: str) -> None:
        """`camilladsp --check` on the config, when the program is here; a config it refuses is never loaded."""
        exe = self.cfg.get("camilladsp", "camilladsp")
        try:
            r = subprocess.run([exe, "--check", path], capture_output=True, text=True, timeout=20)
        except FileNotFoundError:
            raise ChainError("CamillaDSP not installed")
        except subprocess.TimeoutExpired:
            raise ChainError("Correction check timed out (20 s)")
        if r.returncode != 0:
            raise ChainError("Correction rejected: " + (r.stderr or r.stdout).strip()[:300])

    def switch_on(self, path: str | None = None, filters: int | None = None) -> str:
        with self._lock:
            path = path or self.state().get("config")
            if not path or not os.path.exists(path):
                raise ChainError("No correction saved")
            self.check(path)
            dac, loop = self.mpd.kinds()
            if not loop:
                raise ChainError(f'MPD output "{ROOM_OUTPUT}" missing')
            self.mpd.enable(dac, False)  # the DAC freed for CamillaDSP
            try:
                self.camilla.start(path)
            except ChainError:
                self.mpd.enable(dac)  # straight to the DAC again: never left silent
                raise
            self.mpd.enable(loop)
            n = filters if filters is not None else self.state().get("filters")
            self._save(on=True, config=path, **({"filters": int(n)} if n is not None else {}))
        return "Room correction on: not bit-perfect"

    def switch_off(self) -> str:
        with self._lock:
            dac, loop = self.mpd.kinds()
            self.mpd.enable(loop, False)
            with contextlib.suppress(ChainError):  # not running: the DAC is free anyway
                self.camilla.stop()
            self._save(on=False)
            self.mpd.enable(dac)
        return "Room correction off: bit-perfect"

    def forget(self) -> None:
        """The saved correction forgotten (switched off first by the caller): Home's switch goes until the room is
        tuned again. CamillaDSP's config file stays, to be written over by the next correction."""
        with self._lock:
            self._save(on=False, config=None, filters=None)

    def toggle(self) -> str:
        return self.switch_off() if self.on else self.switch_on()

    def restore(self, tries: int = 10, wait: float = 2.0) -> str | None:
        """At start: put the path back as the state file says (CamillaDSP starts idle after a reboot). MPD and
        CamillaDSP may still be starting, so it tries for a while; until it works the music goes straight to the DAC."""
        if not (self.on and self.saved()):
            return None
        for k in range(tries):
            try:
                return self.switch_on()
            except ChainError as exc:
                last = exc
                if k + 1 < tries:
                    time.sleep(wait)
        self._save(on=False)
        return f"Room correction not restored: {last}"

    # the sweep
    def play_sweep(self, signal: np.ndarray, rate: int) -> None:
        """Pause the music, free the DAC (MPD's outputs off, CamillaDSP stopped), play the sweep straight to the DAC
        at no more than the knob's volume, then put the path back as it was. Measured without the correction, so the
        cuts are fitted to the room itself."""
        with self._lock:
            held = self.mpd.release()
            was_on = self.on
            try:
                if was_on:
                    with contextlib.suppress(ChainError):
                        self.camilla.stop()
                gain = software_volume(held["volume"]) if held.get("volume", -1) >= 0 else 1.0
                dev = device(
                    self.cfg.get("device", "auto"),
                    plug=True,
                    cards=self.cards,
                    hdmi=bool(self.cfg.get("hdmi_for_testing")),
                )
                self._aplay(signal * gain, rate, dev)
            finally:
                if was_on and self.state().get("config"):
                    try:
                        self.camilla.start(self.state()["config"])
                    except ChainError:  # straight to the DAC rather than silent
                        self._save(on=False)
                        held = {"outputs": self.mpd.kinds()[0]}
                self.mpd.restore(held)


def _aplay(signal: np.ndarray, rate: int, dev: str) -> None:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        f.write(wav.write(signal, rate, 16))
        f.flush()
        try:
            subprocess.run(
                ["aplay", "-q", "-D", dev, f.name], check=True, capture_output=True, timeout=len(signal) / rate + 30
            )
        except FileNotFoundError:
            raise ChainError("aplay isn't installed (sudo apt install alsa-utils).")
        except subprocess.CalledProcessError as exc:
            raise ChainError(f"The sweep didn't play on {dev}: {exc.stderr.decode(errors='replace').strip()[:200]}")
