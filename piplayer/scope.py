"""The live oscilloscope: where the samples come from, and how the 2D (XY) scope is drawn (the wave style was taken off
the deck, owner 2026-11-10).

On the player the samples come from MPD's FIFO output, which MPD writes as raw 44.1 kHz 16-bit stereo (see
deploy/mpd.conf). Without MPD, SynthSource makes the mockup's stand-in signal. Both hand back the newest samples.
"""
from __future__ import annotations

import colorsys
import os
import time

import numpy as np

RATE = 44100
KEEP = 4096                       # newest stereo frames kept; drawing uses up to 2048


class FifoSource:
    """Reads MPD's FIFO without blocking, draining it every frame so the trace is never more than a frame behind."""

    def __init__(self, path: str):
        self.path = path
        self.fd: int | None = None
        self.buf = np.zeros((KEEP, 2), np.float32)
        self.rem = b""
        self.last = 0.0
        self.level = 0.0
        self._retry = 0.0
        self._checked = 0.0

    def _stale(self) -> bool:
        """True when our FIFO is no longer the one at the path: MPD made a new one when it restarted, and the old one
        never gets another byte. Checked at most once a second, and only while nothing arrives."""
        now = time.monotonic()
        if now - self.last < 1.0 or now - self._checked < 1.0:
            return False
        self._checked = now
        try:
            return os.stat(self.path).st_ino != os.fstat(self.fd).st_ino
        except OSError:
            return True

    def _open(self):
        now = time.monotonic()
        if now < self._retry:
            return
        self._retry = now + 1.0
        try:
            self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            self.fd = None

    def pump(self, playing: bool = True):
        if self.fd is None:
            self._open()
        got = []
        if self.fd is not None:
            while True:
                try:
                    chunk = os.read(self.fd, 65536)
                except BlockingIOError:
                    break
                except OSError:
                    os.close(self.fd)
                    self.fd = None
                    break
                if not chunk:
                    break
                got.append(chunk)
            if not got and playing and self._stale():
                os.close(self.fd)
                self.fd = None
                self._open()
        if got:
            data = self.rem + b"".join(got)
            n = len(data) // 4 * 4
            self.rem = data[n:]
            s = np.frombuffer(data[:n], "<i2").reshape(-1, 2).astype(np.float32) / 32768.0
            if len(s) >= KEEP:
                self.buf[:] = s[-KEEP:]
            else:
                self.buf = np.roll(self.buf, -len(s), axis=0)
                self.buf[-len(s):] = s
            self.last = time.monotonic()
        # MPD stops writing when paused: ease the trace down to a flat line rather than freezing it
        live = 1.0 if time.monotonic() - self.last < 0.25 else 0.0
        self.level += (live - self.level) * 0.25

    def latest(self, n: int = 2048):
        b = self.buf[-n:] * self.level
        return b[:, 0], b[:, 1]

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


NOTES = [0, 3, 5, 7, 10, 12, 15]


def rng(seed: int):
    """mulberry32, as in the mockup, so the stand-in chords match it."""
    s = [seed & 0xFFFFFFFF]

    def r() -> float:
        s[0] = (s[0] + 0x6D2B79F5) & 0xFFFFFFFF
        t = s[0]
        t = ((t ^ (t >> 15)) * (1 | t)) & 0xFFFFFFFF
        t = ((t + (((t ^ (t >> 7)) * (61 | t)) & 0xFFFFFFFF)) & 0xFFFFFFFF) ^ t
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296
    return r


class SynthSource:
    """The mockup's stand-in: a chord that changes every two bars, a pulse on the beat, a little noise."""

    def __init__(self):
        self.level = 0.0
        self.key = None
        self.chord = [110.0]
        self.pos, self.volume, self.lossy = 0.0, 42, False
        self._noise = np.random.default_rng(1)

    def pump(self, playing: bool = True, album: int = 0, track: int = 0, pos: float = 0.0, volume: int = 42,
             lossy: bool = False):
        self.level += ((1.0 if playing else 0.0) - self.level) * 0.15
        self.pos, self.volume, self.lossy = pos, volume, lossy
        key = (album, track, int(pos // 4))
        if key != self.key:
            self.key = key
            r = rng(album * 1000 + track * 50 + key[2])
            root = 110 * 2 ** (int(r() * 7) / 12)
            self.chord = [root * 2 ** (NOTES[int(r() * len(NOTES))] / 12) for _ in range(3)]

    def latest(self, n: int = 2048):
        beat = 0.55 + 0.45 * np.exp(-((self.pos * 2) % 1) * 5)
        amp = self.level * beat * (0.5 + (0 if self.lossy else 0.12)) * (0.8 + self.volume / 80) / 1.6
        t0 = np.floor(self.pos * self.chord[0]) / self.chord[0]
        t = t0 + np.arange(n) / RATE
        out = []
        for ch, dt in ((0, 0.0), (1, 0.0007)):
            v = np.zeros(n)
            for k, f in enumerate(self.chord):
                v += np.sin(2 * np.pi * f * (t + dt) + k * 1.3 + ch * 0.9) / (k + 1.2)
                v += 0.35 * np.sin(4 * np.pi * f * (t + dt) + k) / (k + 2)
            v = v * 0.62 + (self._noise.random(n) - 0.5) * 0.08
            out.append((v * amp).astype(np.float32))
        return out[0], out[1]


# ---- drawing

def trace_colour(hex_: str) -> tuple[int, int, int]:
    """The album's colour as a mid-dark shade (lightness 40%, saturation at least 45%) that reads on the off-white."""
    r, g, b = (int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, _, s = colorsys.rgb_to_hls(r, g, b)
    mx, mn = max(r, g, b), min(r, g, b)
    d = mx - mn
    s = d / (1 - abs(mx + mn - 1)) if d else 0.0
    rr, gg, bb = colorsys.hls_to_rgb(h, 0.40, min(1.0, max(0.45, s)))
    return round(rr * 255), round(gg * 255), round(bb * 255)


class XY:
    """XY with more life, as in the mockup: x is the mid plus some of the side, y is the mid a quarter-cycle earlier
    (the delay follows the dominant pitch), so a tone draws a circle, chords draw rosettes and drums burst outward.
    The figure is turned 45° clockwise so its long diagonal lies horizontal. One automatic gain scales both axes, so
    the figure keeps its real shape (a wide stereo moment looks wide, a narrow one narrow); it shrinks fast on peaks
    and grows back slowly. The radius is then put on a log curve (LOG_K, same angle), which opens up the quiet middle
    where most music sits, and `glow` keeps the last GLOW_S of frames to fade behind the newest. The owner chose
    log 6 and 100 ms (2026-10-21). Retuned by the owner in the scope tuner (2026-11-14):
    a near-linear radius (LOG_K 0.1), 500 points, less of the side in the figure, a longer, gentler afterglow, and a
    noise floor: below FLOOR_DB (the mid's RMS over the samples read, dBFS) the figure fades out, coming back
    HYST_DB above it (`gate`)."""

    LOG_K = 0.1
    GLOW_S = 0.1
    SIDE_X, SIDE_Y = 0.25, 0.25
    GLOW_START, GLOW_DIV = 0.5, 4.9
    FLOOR_DB, HYST_DB = -78.0, 3.0
    GATE_OPEN, GATE_CLOSE = 0.5, 0.1                                  # per frame

    def __init__(self):
        self.g = 0.0
        self._glow: list[tuple[float, np.ndarray]] = []
        self.level, self._open = 1.0, True

    def gate(self, l: np.ndarray, r: np.ndarray) -> float:
        """The noise floor: how strongly to draw this frame (0 to 1), fading out below FLOOR_DB and back in above
        FLOOR_DB + HYST_DB, so hiss and near-silence don't get blown up by the auto gain."""
        rms = float(np.sqrt(np.mean(((l + r) / 2) ** 2))) if len(l) else 0.0
        db = 20 * np.log10(max(rms, 1e-7))
        if self._open and db < self.FLOOR_DB:
            self._open = False
        elif not self._open and db >= self.FLOOR_DB + self.HYST_DB:
            self._open = True
        self.level += ((1.0 if self._open else 0.0) - self.level) * (self.GATE_OPEN if self._open else self.GATE_CLOSE)
        return self.level

    def points(self, l: np.ndarray, r: np.ndarray, w: float, h: float, n: int = 500):
        s = l + r
        cross = int(np.count_nonzero((s[:-1] < 0) & (s[1:] >= 0)))
        f0 = max(30.0, cross * RATE / len(l))
        d = int(max(6, min(200, round(RATE / (4 * f0)))))
        i = np.arange(n) * 3
        k = i + d

        def at(a, idx):
            idx = np.minimum(len(a) - 2, idx)
            return (a[idx] + a[idx + 1]) / 2
        mid = (at(l, k) + at(r, k)) / 2
        side = (at(l, k) - at(r, k)) / 2
        fx = mid + side * self.SIDE_X
        fy = (at(l, i) + at(r, i)) / 2 - side * self.SIDE_Y
        xs = (fx + fy) * np.sqrt(0.5)                                 # turned 45° clockwise: lies horizontal
        ys = (fy - fx) * np.sqrt(0.5)
        ax, ay = w * 0.47, h * 0.46                                   # half the scope's width and height
        t = min(40.0 * ay, 0.95 * ax / max(1e-4, float(np.abs(xs).max())), 0.95 * ay / max(1e-4, float(np.abs(ys).max())))
        self.g = self.g + (t - self.g) * (0.5 if t < self.g else 0.08) if self.g else t
        g = min(self.g, t)                                            # one gain in pixels, never past this frame's fit
        u, v = xs * g, ys * g
        rad = np.hypot(u / ax, v / ay)                                # within 0.95
        safe = np.maximum(rad, 1e-9)
        sc = np.where(rad > 0, np.arcsinh(self.LOG_K * rad / 0.95) / np.arcsinh(self.LOG_K) * 0.95 / safe, 1.0)
        return np.column_stack([w / 2 + u * sc, h / 2 - v * sc])

    def glow(self, pts: np.ndarray, now: float):
        """The frames to draw, oldest first, each with how strongly: the newest at 1, the last GLOW_S fading behind
        it. Frames are kept at 30 a second whatever the draw rate."""
        if not self._glow or now - self._glow[-1][0] >= 1 / 30:
            self._glow.append((now, pts))
        else:
            self._glow[-1] = (self._glow[-1][0], pts)
        self._glow = [f for f in self._glow[:-1] if now - f[0] < self.GLOW_S] + self._glow[-1:]
        return [(p, 1.0 if j == len(self._glow) - 1 else self.GLOW_START * float(np.exp(-(now - t0) / (self.GLOW_S / self.GLOW_DIV))))
                for j, (t0, p) in enumerate(self._glow)]
