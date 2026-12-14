"""A simulated room, for working on room tuning without a speaker or a phone: what a phone at each position would
have recorded of the sweep.

The room is a speaker (rolling off below 35 Hz and above 18 kHz), a few room modes (resonant peaks: a peaking
biquad's boost, so each rings and decays like a real mode), and one early reflection, which differ a little from
position to position; optionally (rt60) a diffuse reverberant tail that decays in a known time, for the room report. A recording through it has the speaker's harmonic distortion, the room's noise (pink, so most
of it is in the bass, as in a real room), an unknown start (the phone starts recording before the sweep) and the
phone's clock running a little off the Pi's.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .fit import Peaking, biquad_response
from .measure import RATE

IR_SECONDS = 1.5
NFFT = 1 << 17


@dataclass
class Mode:
    freq: float
    gain: float                   # dB above the rest, at an average position
    q: float


DEFAULT_MODES = [Mode(42.0, 10.0, 6.0), Mode(67.0, 7.0, 8.0), Mode(110.0, 6.0, 5.0), Mode(165.0, 6.0, 7.0)]


def _rbj(kind: str, f0: float, q: float, rate: int):
    w0 = 2 * np.pi * f0 / rate
    c, alpha = np.cos(w0), np.sin(w0) / (2 * q)
    if kind == "hp":
        b = [(1 + c) / 2, -(1 + c), (1 + c) / 2]
    else:
        b = [(1 - c) / 2, 1 - c, (1 - c) / 2]
    a = [1 + alpha, -2 * c, 1 - alpha]
    return np.array(b) / a[0], np.array(a) / a[0]


@dataclass
class SimRoom:
    modes: list = field(default_factory=lambda: list(DEFAULT_MODES))
    positions: int = 5
    rate: int = RATE
    seed: int = 1
    spread: float = 1.5                    # dB each mode's height varies by, position to position
    only_at: dict = field(default_factory=dict)  # {position: Mode}: a peak that shows at that position only
    noise: float = -70.0                   # the room's quiet, dBFS RMS (pink)
    distortion: float = 0.03               # the 2nd harmonic at 3 % of the sweep's level, the 3rd at 1.5 %
    drift_ppm: tuple = (50.0, 100.0)       # the phone's clock against the Pi's (either way)
    lead: tuple = (0.2, 1.0)               # seconds the phone records before the sound arrives
    tail: float = 1.2                      # seconds it records after the sweep ends
    rt60: tuple | None = None              # (100-250 Hz, above) seconds: a reverberant tail decaying in that time
    reverb_db: float = -18.0               # the tail's level at its start, against the direct sound's peak
    reflection: tuple | None = None        # (gain, delay s) at every position, instead of random ones

    def __post_init__(self):
        rng = np.random.default_rng(self.seed)
        self._gains = [[m.gain + rng.uniform(-self.spread, self.spread) for m in self.modes]
                       for _ in range(self.positions)]
        self._refl = [(rng.uniform(0.15, 0.25), rng.uniform(0.004, 0.009)) for _ in range(self.positions)]
        if self.reflection is not None:
            self._refl = [tuple(self.reflection)] * self.positions
        self._rng = np.random.default_rng(self.seed + 1000)
        self.last_lead, self.last_drift = 0, 0.0         # of the latest recording, for tests

    def filters(self, position: int) -> list:
        """The room's peaks at a position, as boosts (0-based position)."""
        out = [Peaking(m.freq, g, m.q) for m, g in zip(self.modes, self._gains[position % self.positions])]
        extra = self.only_at.get(position)
        if extra:
            out.append(Peaking(extra.freq, extra.gain, extra.q))
        return out

    def response(self, position: int, f: np.ndarray) -> np.ndarray:
        """The complex response at frequencies f: speaker, modes and reflection, with 2 ms of travel."""
        f = np.asarray(f, float)
        H = biquad_response(*_rbj("hp", 35.0, 0.71, self.rate), f, self.rate)
        H = H * biquad_response(*_rbj("lp", 18000.0, 0.71, self.rate), f, self.rate)
        for p in self.filters(position):
            H = H * biquad_response(*p.coeffs(self.rate), f, self.rate)
        g, d = self._refl[position % self.positions]
        return H * (1 + g * np.exp(-2j * np.pi * f * d)) * np.exp(-2j * np.pi * f * 0.002)

    def response_db(self, position: int, f: np.ndarray) -> np.ndarray:
        return 20 * np.log10(np.abs(self.response(position, f)))

    def ir(self, position: int) -> np.ndarray:
        H = self.response(position, np.fft.rfftfreq(NFFT, 1 / self.rate))
        h = np.fft.irfft(H, NFFT)[:int(IR_SECONDS * self.rate)]
        if self.rt60:
            h = h + self._reverb(position, len(h), float(np.abs(h).max()))
        n = int(0.1 * self.rate)
        h[-n:] *= 0.5 + 0.5 * np.cos(np.pi * np.arange(n) / n)
        return h

    def _reverb(self, position: int, n: int, peak: float) -> np.ndarray:
        """A diffuse tail from 10 ms on: noise whose amplitude falls 60 dB in rt60 seconds, below and above 250 Hz."""
        rng = np.random.default_rng(self.seed * 100 + position)
        t = np.arange(n) / self.rate
        start = int(0.012 * self.rate)
        f = np.fft.rfftfreq(n, 1 / self.rate)
        out = np.zeros(n)
        # below about 100 Hz a small room's decay is its modes ringing (they are in the response already), so the
        # random tail starts at 100 Hz, and is 6 dB quieter up to 250 Hz
        for rt, lo_band in zip(self.rt60, (True, False)):
            x = rng.standard_normal(n) * np.exp(-np.log(1000.0) * t / rt)
            X = np.fft.rfft(x)
            X *= ((f >= 100) & (f < 250)) * 0.5 if lo_band else (f >= 250)
            out += np.fft.irfft(X, n)
        out[:start] = 0
        out[start:start + 48] *= np.linspace(0, 1, 48)
        scale = peak * 10 ** (self.reverb_db / 20) / max(np.abs(out[start:start + int(0.01 * self.rate)]).max(), 1e-12)
        return out * scale

    def pink(self, n: int, db: float) -> np.ndarray:
        """Pink noise (power falling 3 dB an octave above 10 Hz) at `db` dBFS RMS."""
        f = np.fft.rfftfreq(n, 1 / self.rate)
        X = (self._rng.standard_normal(len(f)) + 1j * self._rng.standard_normal(len(f))) / np.sqrt(np.maximum(f, 10.0))
        X[f < 5] = 0
        x = np.fft.irfft(X, n)
        return x * (10 ** (db / 20) / max(np.sqrt(np.mean(x ** 2)), 1e-30))

    def quiet(self, seconds: float = 3.0, noise: float | None = None) -> np.ndarray:
        return self.pink(int(seconds * self.rate), self.noise if noise is None else noise)

    def record(self, sweep: np.ndarray, position: int, noise: float | None = None) -> np.ndarray:
        """What the phone records at a position (0-based) while the Pi plays `sweep`."""
        x = np.asarray(sweep, float)
        a = max(np.abs(x).max(), 1e-12)
        if self.distortion:
            u = x / a                      # Chebyshev polynomials: pure 2nd and 3rd harmonics of a sine at full level
            x = x + self.distortion * a * ((2 * u ** 2 - 1) + 0.5 * (4 * u ** 3 - 3 * u))
        h = self.ir(position)
        n = len(x) + len(h) - 1
        m = 1 << (n - 1).bit_length()
        y = np.fft.irfft(np.fft.rfft(x, m) * np.fft.rfft(h, m), m)[:n]
        lead = self.last_lead = int(self._rng.uniform(*self.lead) * self.rate)
        y = np.concatenate([np.zeros(lead), y])[:lead + len(x) + int(self.tail * self.rate)]
        # the phone's clock: it takes its samples at rate·(1 + e) by the Pi's clock
        e = self.last_drift = self._rng.uniform(*self.drift_ppm) * 1e-6 * self._rng.choice([-1, 1])
        t = np.arange(int(len(y) * (1 + e))) / (1 + e)
        y = np.interp(t, np.arange(len(y)), y, right=0.0)
        return y + self.pink(len(y), self.noise if noise is None else noise)
