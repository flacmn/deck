"""The measurement: the sweep the player plays, and what a recording of it says about the room.

Farina's exponential sine sweep: the sweep's frequency rises exponentially, so convolving the recording with the
sweep's inverse filter (the sweep backwards, rising 6 dB an octave) gives the impulse response of speaker and room.
Harmonic distortion comes out as smaller impulses earlier in time (the k-th harmonic L·ln(k) seconds before the
linear one), so a window that starts just before the linear impulse leaves them out.

The phone and the Pi share no clock. The recording starts at an unknown time, so the impulse is found as the largest
peak of the deconvolved recording; and the phone's clock may run 50-100 ppm off the Pi's, which moves the impulse by
under a millisecond across the whole sweep: nothing that matters in the bass.

Curves are in dB on GRID (20 Hz-20 kHz, 48 points an octave), with fractional-octave smoothing: 1/12 octave for the
decisions (the fit), 1/6 for display. numpy only: the Pi should stay light.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

RATE = 48000                      # the sweep's rate, and the rate the phone records at
F1, F2 = 20.0, 20000.0
BAND = (20.0, 300.0)              # where cuts are made
TARGET_BAND = (200.0, 2000.0)     # the response's own level is taken here
MAX_LEVEL_DB = -6.0               # the sweep's hard cap, in dBFS
GRID = np.geomspace(F1, F2, int(round(np.log2(F2 / F1) * 48)) + 1)
NFFT = 1 << 17                    # the impulse response's spectrum: 0.37 Hz bins at 48 kHz
BEFORE, AFTER = 0.01, 0.6         # seconds of impulse response kept before and after its peak
LONG_BEFORE, LONG = 0.002, 1.2    # the unwindowed response kept for the room report: its echoes and its decay
MIN_SNR_DB = 15.0                 # the sweep over room noise in 20-300 Hz, below which a recording is refused


def _next_pow2(n: int) -> int:
    return 1 << max(0, int(n - 1).bit_length())


@dataclass
class Sweep:
    """The exponential sweep and its inverse filter."""
    signal: np.ndarray             # what the player plays, at `level` dBFS
    inverse: np.ndarray
    rate: int
    seconds: float
    f1: float
    f2: float
    level: float
    _ref: np.ndarray | None = field(default=None, repr=False)

    @property
    def L(self) -> float:
        """The sweep's time constant: frequency f is reached at L·ln(f/f1) seconds."""
        return self.seconds / np.log(self.f2 / self.f1)

    def harmonic_lead(self, k: int) -> float:
        """How many seconds before the linear impulse the k-th harmonic's impulse falls."""
        return self.L * np.log(k)

    def reference(self) -> np.ndarray:
        """The power spectrum the sweep and its inverse give with no room at all (flat in the band, falling at its
        edges). Measurements are divided by it, so the band edges and the fades don't show as part of the room."""
        if self._ref is None:
            h = deconvolve(np.concatenate([self.signal, np.zeros(int(self.rate * AFTER) + 16)]), self)
            self._ref = spectrum(impulse(h, find_peak(h), self.rate), self.rate)
        return self._ref


def sweep(seconds: float = 8.0, rate: int = RATE, f1: float = F1, f2: float = F2, level: float = -12.0,
          fade_in: float = 0.05, fade_out: float = 0.005) -> Sweep:
    """An exponential sweep from f1 to f2 over `seconds`, at `level` dBFS (never above MAX_LEVEL_DB), with short
    raised-cosine fades so it starts and stops without a click. The 50 ms fade-in touches only the first 1/16 of an
    octave above 20 Hz."""
    n = int(round(seconds * rate))
    t = np.arange(n) / rate
    L = seconds / np.log(f2 / f1)
    x = np.sin(2 * np.pi * f1 * L * (np.exp(t / L) - 1))
    env = np.ones(n)
    a, b = int(fade_in * rate), int(fade_out * rate)
    if a:
        env[:a] = 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    if b:
        env[n - b:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(1, b + 1) / b)
    x *= env
    # the inverse: the sweep backwards, its amplitude rising with frequency (6 dB an octave), so that the sweep's
    # extra energy at low frequencies is evened out
    inv = x[::-1] * np.exp(t[::-1] / L)                # exp(t/L) is f/f1 at the time f is reached
    gain = 10 ** (min(level, MAX_LEVEL_DB) / 20)
    sig = (x * gain).astype(np.float64)
    # scale the inverse so that sweep * inverse is 1 in mid band (1 kHz-4 kHz): a measured response is then the
    # system's own gain from the player's samples to the phone's
    m = _next_pow2(2 * n)
    H = np.abs(np.fft.rfft(sig, m) * np.fft.rfft(inv, m))
    fr = np.fft.rfftfreq(m, 1 / rate)
    inv = inv / np.mean(H[(fr >= 1000) & (fr <= 4000)])
    return Sweep(sig, inv, rate, seconds, f1, f2, min(level, MAX_LEVEL_DB))


def deconvolve(recording: np.ndarray, sw: Sweep) -> np.ndarray:
    """The recording convolved with the inverse filter (full length). A recording that began `d` samples before
    the sound reached the microphone has its linear impulse at index d + len(inverse) - 1."""
    n = len(recording) + len(sw.inverse) - 1
    m = _next_pow2(n)
    return np.fft.irfft(np.fft.rfft(recording, m) * np.fft.rfft(sw.inverse, m), m)[:n]


def find_peak(h: np.ndarray) -> int:
    """The linear impulse: the largest peak. The harmonics' impulses are smaller and earlier."""
    return int(np.argmax(np.abs(h)))


def impulse(h: np.ndarray, peak: int, rate: int, before: float = BEFORE, after: float = AFTER) -> np.ndarray:
    """The impulse response around its peak, windowed: a raised-cosine rise over `before` seconds (which also cuts
    away everything earlier, the harmonic distortion included) and a raised-cosine fall over the last third."""
    a, b = int(before * rate), int(after * rate)
    seg = h[max(0, peak - a):peak + b]
    pad_front = a - (peak - max(0, peak - a))
    seg = np.concatenate([np.zeros(pad_front), seg, np.zeros(max(0, a + b - pad_front - len(seg)))])
    w = np.ones(a + b)
    w[:a] = 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    c = b // 3
    w[a + b - c:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(c) / c)
    return seg * w


def spectrum(ir: np.ndarray, rate: int, nfft: int = NFFT) -> np.ndarray:
    """Power |H|² on the linear bins of an nfft-point transform."""
    return np.abs(np.fft.rfft(ir, max(nfft, _next_pow2(len(ir))))) ** 2


def smooth(power: np.ndarray, rate: int, fraction: float, grid: np.ndarray = GRID) -> np.ndarray:
    """Fractional-octave smoothing: at each grid frequency, the mean power over the band 1/fraction of an octave wide
    centred on it (integrated, so it works when a band holds only a bin or two). Returned in dB."""
    nfft = (len(power) - 1) * 2
    df = rate / nfft
    cum = np.concatenate([[0.0], np.cumsum((power[1:] + power[:-1]) / 2) * df])  # ∫ power df, at each bin
    f = np.arange(len(power)) * df
    half = 2 ** (1 / (2 * fraction))
    lo, hi = grid / half, grid * half
    mean = (np.interp(hi, f, cum) - np.interp(lo, f, cum)) / (hi - lo)
    return 10 * np.log10(np.maximum(mean, 1e-30))


def power_average(curves_db) -> np.ndarray:
    """Average of several curves in dB, as powers (a loud peak at one spot counts more than a quiet one)."""
    c = np.asarray(curves_db, float)
    return 10 * np.log10(np.mean(10 ** (c / 10), axis=0))


def level(curve_db: np.ndarray, grid: np.ndarray = GRID, band=TARGET_BAND) -> float:
    """A curve's own level over a band: its mean in dB over the log-spaced grid points there."""
    m = (grid >= band[0]) & (grid <= band[1])
    return float(np.mean(curve_db[m]))


def band_power(x: np.ndarray, rate: int, lo: float, hi: float) -> float:
    """Mean-square of x in the band lo-hi Hz (from its spectrum)."""
    if not len(x):
        return 0.0
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / rate)
    m = (f >= lo) & (f <= hi)
    return float(2 * np.sum(np.abs(X[m]) ** 2) / len(x) ** 2)


def noise_db(quiet: np.ndarray, rate: int = RATE, band=BAND) -> float:
    """The room's quiet, in dB (re full scale) over the band."""
    return float(10 * np.log10(max(band_power(quiet, rate, *band), 1e-20)))


@dataclass
class Measurement:
    """One position: the impulse response found in the recording and its smoothed response (dB, on GRID)."""
    ir: np.ndarray
    peak: int                      # where the linear impulse is in the deconvolved recording
    start: int                     # where the sweep starts in the recording (about)
    decide: np.ndarray             # 1/12-octave smoothed
    display: np.ndarray            # 1/6-octave smoothed
    snr: float | None = None       # dB over the room's quiet in 20-300 Hz, when a quiet recording was given
    long: np.ndarray | None = None # the unwindowed response from just before the direct sound, for the room report
    low_snr: np.ndarray | None = None  # dB over the quiet in each of LOW_BANDS (third octaves), with a quiet recording


LOW_BANDS = np.array([20.0, 25.0, 31.5, 40.0, 50.0, 63.0, 80.0, 100.0])   # third-octave centres for the low limit


def low_snr(recording: np.ndarray, start: int, quiet: np.ndarray, sw: Sweep, bands=LOW_BANDS) -> np.ndarray:
    """The sweep over the room's quiet in each third octave of `bands`: the recording while the sweep passes through
    the band, against the quiet in the same band (both mean-square). Where the phone's microphone stops hearing the
    bass, this falls towards 0 dB however loud the speakers play."""
    out = []
    for fc in bands:
        lo, hi = fc / 2 ** (1 / 6), fc * 2 ** (1 / 6)
        t0, t1 = sw.L * np.log(max(lo, sw.f1) / sw.f1), sw.L * np.log(hi / sw.f1)
        a, b = max(0, start + int(t0 * sw.rate)), max(0, start + int(t1 * sw.rate))
        seg = recording[a:max(b, a + int(0.05 * sw.rate))]
        out.append(10 * np.log10(max(band_power(seg, sw.rate, lo, hi), 1e-30) /
                                 max(band_power(quiet, sw.rate, lo, hi), 1e-30)))
    return np.array(out)


class TooNoisy(ValueError):
    pass


def snr_db(recording: np.ndarray, start: int, quiet: np.ndarray, sw: Sweep, band=BAND) -> float:
    """The sweep's part in the band against the room's quiet in the same band: the mean power of the recording while
    the sweep is in 20-300 Hz, over the quiet recording's (both mean-square, so their lengths don't matter)."""
    t = sw.L * np.log(band[1] / sw.f1)
    seg = recording[max(0, start):max(0, start) + int(t * sw.rate)]
    return float(10 * np.log10(max(band_power(seg, sw.rate, *band), 1e-30) /
                               max(band_power(quiet, sw.rate, *band), 1e-30)))


def analyse(recording: np.ndarray, sw: Sweep, quiet: np.ndarray | None = None, min_snr: float = MIN_SNR_DB,
            grid: np.ndarray = GRID) -> Measurement:
    """A recording of the sweep (mono, at the sweep's rate, starting any time before it) to a Measurement. With a
    quiet recording of the room, refuses (TooNoisy) when the sweep is less than `min_snr` dB over the noise."""
    rec = np.asarray(recording, float)
    if len(rec) < len(sw.signal):
        raise ValueError("the recording is shorter than the sweep")
    h = deconvolve(rec, sw)
    peak = find_peak(h)
    start = peak - (len(sw.inverse) - 1)
    snr = lows = None
    if quiet is not None:
        lows = low_snr(rec, start, np.asarray(quiet, float), sw)
        snr = snr_db(rec, start, np.asarray(quiet, float), sw)
        if snr < min_snr:
            raise TooNoisy(f"the room is too loud: the sweep is only {snr:.0f} dB above the quiet in the bass "
                           f"(it needs {min_snr:.0f})")
    ir = impulse(h, peak, sw.rate)
    p = spectrum(ir, sw.rate) / np.maximum(sw.reference(), 1e-30)
    long = h[max(0, peak - int(LONG_BEFORE * sw.rate)):peak + int(LONG * sw.rate)].copy()
    return Measurement(ir, peak, start, smooth(p, sw.rate, 12, grid), smooth(p, sw.rate, 6, grid), snr, long, lows)
