"""The room report: what the same sweeps say about the room besides its bass peaks.

From each position's unwindowed impulse response (measure.Measurement.long):
  decay        how long sound lingers, per octave band (125 Hz-4 kHz): RT60 from Schroeder's backward integration,
               fitted over -5 to -25 dB (T20), or -5 to -15 dB (T10) when the room's quiet allows no more
  echoes       the strongest early reflections: how long after the direct sound each arrives (so how much further it
               travelled) and how loud, per position, and the ones that show at most positions
  size         room dimensions the bass peaks suggest: a peak at f Hz is an axial mode of a length c / 2f, and is
               trusted more when its doubles (2f, 3f, 4f) are peaks too; with the room's real size given, the modes
               it predicts are matched against the peaks instead
  dips         deep dips in the bass at most positions: cancellations the cuts can't fix (moving the seat can)
  tips         plain suggestions from all of the above, each with its numbers

One speaker and one microphone give distances, not directions: an echo 1 m further could be the floor, a wall or a
bookcase, so the report says how much further it travelled, never where it came from. numpy only.
"""

from __future__ import annotations

import numpy as np

from .fit import _peaks
from .measure import BAND, GRID, RATE, TARGET_BAND, level, power_average

C = 343.0  # the speed of sound, m/s (about 20 °C)
BANDS = (125, 250, 500, 1000, 2000, 4000)
DRY, LIVELY = 0.3, 0.6  # seconds of mid-band decay: below = a dry room, above = a lively one
ECHO_WINDOW = (0.0004, 0.010)  # seconds after the direct sound searched for early reflections (later, the
# room's diffuse reverberation takes over)
ECHO_FLOOR = -20.0  # dB below the direct sound: quieter echoes are not reported
STRONG_ECHO = -10.0  # dB: an echo this loud, at most positions, blurs the sound
ECHO_MERGE = 0.0003  # seconds: echoes this close at different positions are the same one
MAX_ECHOES = 4
DIP_DB = 10.0  # dB below the speakers' own level: a dip the cuts can't fix
DIP_BAND = (30.0, 150.0)
SIZE_RANGE = (1.8, 12.0)  # metres: room dimensions considered
HARMONIC = 0.04  # a peak within 4 % of n·f supports f's length


# ---- signal helpers ------------------------------------------------------------------------------------------------


def _band_mask(f: np.ndarray, lo: float, hi: float, soft: float = 2 ** (1 / 6)) -> np.ndarray:
    """A gain from 0 to 1 over [lo, hi] Hz with raised-cosine edges 1/6 octave wide (in log frequency)."""
    g = np.zeros_like(f)
    lf = np.log2(np.maximum(f, 1e-9))
    a, b = np.log2(lo), np.log2(hi)
    w = np.log2(soft)
    g[(lf >= a) & (lf <= b)] = 1.0
    rise = (lf > a - w) & (lf < a)
    g[rise] = 0.5 - 0.5 * np.cos(np.pi * (lf[rise] - (a - w)) / w)
    fall = (lf > b) & (lf < b + w)
    g[fall] = 0.5 + 0.5 * np.cos(np.pi * (lf[fall] - b) / w)
    return g


def bandpass(x: np.ndarray, rate: int, lo: float, hi: float) -> np.ndarray:
    """Zero-phase band-pass by the spectrum, zero-padded so the filter's spread doesn't wrap the start's energy round
    to the end (which would read as a loud room's quiet and cut every decay short)."""
    n = len(x)
    m = 1 << (2 * n - 1).bit_length()
    X = np.fft.rfft(x, m)
    return np.fft.irfft(X * _band_mask(np.fft.rfftfreq(m, 1 / rate), lo, hi), m)[:n]


def envelope(x: np.ndarray) -> np.ndarray:
    """The amplitude envelope: the magnitude of the analytic signal."""
    n = len(x)
    X = np.fft.fft(x)
    h = np.zeros(n)
    h[0] = 1
    if n % 2 == 0:
        h[n // 2] = 1
        h[1 : n // 2] = 2
    else:
        h[1 : (n + 1) // 2] = 2
    return np.abs(np.fft.ifft(X * h))


def _moving_mean(x: np.ndarray, k: int) -> np.ndarray:
    k = max(1, k)
    c = np.concatenate([[0.0], np.cumsum(x)])
    out = (c[k:] - c[:-k]) / k
    return np.concatenate([out, np.full(k - 1, out[-1])])


# ---- decay (RT60) ----------------------------------------------------------------------------------------------------


def decay_time(h: np.ndarray, rate: int, fc: float) -> dict | None:
    """RT60 in the octave band around fc: {"band", "rt60", "method", "range_db"}, or None when the band's decay can't
    be read (too short, or lost in the room's quiet)."""
    x = bandpass(h, rate, fc / np.sqrt(2), fc * np.sqrt(2))
    e = x**2
    tail = max(int(0.15 * rate), 1)
    if len(e) < 3 * tail:
        return None
    noise = float(np.mean(e[-tail:]))
    es = _moving_mean(e, int(0.01 * rate))
    i0 = int(np.argmax(es[: len(es) // 2]))
    above = np.nonzero(es[i0:] <= noise * 10**0.5)[0]  # where the decay meets the quiet + 5 dB
    icut = i0 + (int(above[0]) if len(above) else len(es) - i0 - tail)
    if icut - i0 < int(0.05 * rate):
        return None
    seg = np.maximum(e[i0:icut] - noise, 0.0)
    sch = np.cumsum(seg[::-1])[::-1]
    if sch[0] <= 0:
        return None
    db = 10 * np.log10(np.maximum(sch / sch[0], 1e-12))
    t = np.arange(len(db)) / rate
    reach = float(db.min())
    for lo, hi, name in ((-5.0, -25.0, "T20"), (-5.0, -15.0, "T10")):
        if reach <= hi - 3:
            m = (db <= lo) & (db >= hi)
            if m.sum() < 10:
                continue
            slope = np.polyfit(t[m], db[m], 1)[0]  # dB a second
            if slope >= 0:
                return None
            return {"band": fc, "rt60": round(float(-60.0 / slope), 3), "method": name, "range_db": round(-reach, 1)}
    return None


def decay(measurements: list, rate: int = RATE) -> list:
    """Per band, the median RT60 over the positions where it could be read."""
    out = []
    for fc in BANDS:
        vals = [d for m in measurements if m.long is not None and (d := decay_time(m.long, rate, fc))]
        if vals:
            out.append(
                {
                    "band": fc,
                    "rt60": round(float(np.median([v["rt60"] for v in vals])), 2),
                    "positions": len(vals),
                    "method": vals[0]["method"],
                }
            )
    return out


# ---- early reflections ------------------------------------------------------------------------------------------------


def echoes(h: np.ndarray, rate: int, direct: int | None = None) -> list:
    """The strongest early reflections in one impulse response: [{"delay_ms", "extra_m", "level_db"}], loudest
    first. Read above 500 Hz, where the direct sound is a sharp spike."""
    x = bandpass(h, rate, 500.0, min(16000.0, rate / 2.4))
    env = envelope(x)
    if direct is None:
        d = int(np.argmax(env[: int(0.01 * rate)]))
    else:  # the direct sound's spike, within a millisecond of where it was
        w = int(0.001 * rate)
        d = max(0, direct - w) + int(np.argmax(env[max(0, direct - w) : direct + w]))
    top = env[d]
    if top <= 0:
        return []
    lo, hi = d + int(ECHO_WINDOW[0] * rate), min(len(env) - 1, d + int(ECHO_WINDOW[1] * rate))
    seg = env[lo:hi]
    floor = top * 10 ** (ECHO_FLOOR / 20)
    cand = [i for i in range(1, len(seg) - 1) if seg[i] >= seg[i - 1] and seg[i] > seg[i + 1] and seg[i] >= floor]
    cand.sort(key=lambda i: -seg[i])
    picked, gap = [], int(0.0004 * rate)
    for i in cand:
        if all(abs(i - j) >= gap for j in picked):
            picked.append(i)
        if len(picked) == MAX_ECHOES:
            break
    out = []
    for i in picked:
        delay = (lo + i - d) / rate
        out.append(
            {
                "delay_ms": round(delay * 1000, 2),
                "extra_m": round(delay * C, 2),
                "level_db": round(float(20 * np.log10(seg[i] / top)), 1),
            }
        )
    return out


def shared_echoes(per_position: list) -> list:
    """Echoes that arrive at about the same delay at most positions (a surface near the seat or the speakers)."""
    n = len(per_position)
    flat = sorted((e["delay_ms"], e["level_db"], k) for k, es in enumerate(per_position) for e in es)
    groups, used = [], set()
    for delay, _lev, k in flat:
        if (delay, k) in used:
            continue
        g = [(dd, ll, kk) for dd, ll, kk in flat if abs(dd - delay) <= ECHO_MERGE * 1000 and (dd, kk) not in used]
        ks = {kk for _, _, kk in g}
        if len(ks) * 2 > n:
            for dd, _, kk in g:
                used.add((dd, kk))
            dm = float(np.mean([dd for dd, _, _ in g]))
            groups.append(
                {
                    "delay_ms": round(dm, 2),
                    "extra_m": round(dm / 1000 * C, 2),
                    "level_db": round(float(np.mean([ll for _, ll, _ in g])), 1),
                    "positions": len(ks),
                }
            )
    return sorted(groups, key=lambda g: g["delay_ms"])


# ---- size from the bass peaks ------------------------------------------------------------------------------------------


def bass_peaks(fit_result, grid: np.ndarray = GRID, min_db: float = 6.0) -> list:
    """The room's bass peaks, Hz, lowest first: the ones the fit cuts (they show at most positions), and any other
    peak of the average at least `min_db` above the speakers' own level (small ripples are not modes worth naming)."""
    excess = fit_result.average - fit_result.target
    out = [float(p.freq) for p in fit_result.filters]
    for i, _ in _peaks(excess, grid, min_db):
        f = float(grid[i])
        if BAND[0] <= f <= BAND[1] and all(abs(f - g) > HARMONIC * g for g in out):
            out.append(f)
    return sorted(out)


def sizes(peaks: list) -> list:
    """Room dimensions the peaks suggest: [{"metres", "from_hz", "supported_by"}], best supported first."""
    out = []
    for f in peaks:
        length = C / (2 * f)
        if not SIZE_RANGE[0] <= length <= SIZE_RANGE[1]:
            continue
        sup = [p for p in peaks if p != f and any(abs(p - n * f) <= HARMONIC * n * f for n in (2, 3, 4))]
        out.append({"metres": round(length, 2), "from_hz": round(f, 1), "supported_by": [round(p, 1) for p in sup]})
    return sorted(out, key=lambda s: (-len(s["supported_by"]), s["from_hz"]))


def predicted_modes(room: dict, top: float = BAND[1]) -> list:
    """The axial modes a box room of the given size has: [{"hz", "dimension", "order"}]."""
    out = []
    for name in ("length", "width", "height"):
        d = float(room.get(name) or 0)
        if d <= 0:
            continue
        n = 1
        while (f := n * C / (2 * d)) <= top:
            out.append({"hz": round(f, 1), "dimension": name, "order": n})
            n += 1
    return sorted(out, key=lambda m: m["hz"])


def match_modes(peaks: list, modes: list, tolerance: float = 0.05) -> list:
    """Each found peak with the predicted mode it sits on, if any."""
    out = []
    for p in peaks:
        near = [m for m in modes if abs(m["hz"] - p) <= tolerance * p]
        best = min(near, key=lambda m: abs(m["hz"] - p)) if near else None
        out.append({"hz": round(p, 1), "mode": best})
    return out


# ---- dips -------------------------------------------------------------------------------------------------------------


def dips(curves: list, grid: np.ndarray = GRID) -> list:
    """Deep dips in the bass at most positions: [{"hz", "depth_db", "positions"}]."""
    m = (grid >= DIP_BAND[0]) & (grid <= DIP_BAND[1])
    rel = [c - level(c, grid, TARGET_BAND) for c in curves]
    avg = power_average(curves)
    avg_rel = avg - level(avg, grid, TARGET_BAND)
    out = []
    for i, _h in _peaks(-avg_rel, grid, DIP_DB):
        if not m[i]:
            continue
        near = (grid >= grid[i] / 2 ** (1 / 12)) & (grid <= grid[i] * 2 ** (1 / 12))
        k = sum(1 for r in rel if r[near].min() <= -DIP_DB)
        if k * 5 >= 3 * len(curves):
            out.append({"hz": round(float(grid[i]), 1), "depth_db": round(float(-avg_rel[i]), 1), "positions": k})
    return out


# ---- the report -------------------------------------------------------------------------------------------------------


def character(bands: list) -> dict:
    mids = [b["rt60"] for b in bands if b["band"] in (500, 1000)]
    if not mids:
        return {"word": "", "rt60": None, "text": "The decay couldn't be read: the room may be too noisy."}
    rt = float(np.mean(mids))
    word = "dry" if rt < DRY else "lively" if rt > LIVELY else "balanced"
    text = {
        "dry": "a dry room: little echo, clear detail; music can sound a little flat",
        "balanced": "a balanced room: some liveliness without blurring",
        "lively": "a lively room: sound lingers, which can blur detail and voices",
    }[word]
    return {"word": word, "rt60": round(rt, 2), "text": f"Sound fades in {rt:.2f} s in the mid-range: {text}."}


def tips(bands: list, shared: list, per_position: list, found_dips: list, peaks_hz: list, fit_result) -> list:
    """Plain suggestions, each with the numbers behind it."""
    out = []
    ch = character(bands)
    if ch["word"] == "lively":
        out.append(
            {
                "kind": "lively",
                "text": f"Sound lingers for {ch['rt60']:.2f} s. Soft things (a rug, curtains, a "
                "sofa, full bookshelves) shorten it and make voices clearer.",
            }
        )
    if ch["word"] == "dry":
        out.append(
            {
                "kind": "dry",
                "text": f"The room is very dry ({ch['rt60']:.2f} s). Fine for detail; if music "
                "sounds flat, fewer soft surfaces near the speakers liven it.",
            }
        )
    low = next((b for b in bands if b["band"] == 125), None)
    if low and ch["rt60"] and low["rt60"] > 1.5 * ch["rt60"]:
        out.append(
            {
                "kind": "bass-lingers",
                "text": f"Bass lingers longer than the rest ({low['rt60']:.2f} s at 125 Hz "
                f"against {ch['rt60']:.2f} s). The cuts help; bass traps in the corners help more.",
            }
        )
    strong = [e for e in shared if e["level_db"] >= STRONG_ECHO]
    for e in strong[:2]:
        out.append(
            {
                "kind": "echo",
                "text": f"A strong echo arrives {e['delay_ms']:.1f} ms after the sound "
                f"({-e['level_db']:.0f} dB quieter), having travelled about {e['extra_m']:.1f} m further: a surface near you "
                "or the speakers (a wall, the floor, a desk). Something soft there, or angling the speakers, "
                "softens it.",
            }
        )
    for d in found_dips[:2]:
        out.append(
            {
                "kind": "dip",
                "text": f"A deep dip near {d['hz']:.0f} Hz ({d['depth_db']:.0f} dB down at "
                f"{d['positions']} positions): the room cancels that note at your seat. Cuts can't fix a dip; "
                "moving the seat or the speakers 30-60 cm usually does.",
            }
        )
    if fit_result.filters:
        big = max(fit_result.filters, key=lambda p: -p.gain)
        if big.gain <= -8:
            out.append(
                {
                    "kind": "boom",
                    "text": f"The biggest boom is at {big.freq:.0f} Hz (cut by {-big.gain:.0f} dB). "
                    "Speakers close to a wall or in a corner make booms stronger; 20-30 cm further out may "
                    "help.",
                }
            )
    return out


def room_report(
    measurements: list, fit_result, rate: int = RATE, room: dict | None = None, grid: np.ndarray = GRID
) -> dict:
    """The whole report for a session's positions and its fit."""
    bands = decay(measurements, rate)
    per = [echoes(m.long, rate, int(round(0.002 * rate))) if m.long is not None else [] for m in measurements]
    shared = shared_echoes(per)
    curves = [m.decide for m in measurements]
    found_dips = dips(curves, grid)
    peaks_hz = bass_peaks(fit_result, grid)
    out = {
        "character": character(bands),
        "decay": bands,
        "echoes": {"shared": shared, "each": per},
        "dips": found_dips,
        "bass_peaks": [round(p, 1) for p in peaks_hz],
        "sizes": sizes(peaks_hz),
        "tips": tips(bands, shared, per, found_dips, peaks_hz, fit_result),
        "note": "Distances are how much further an echo travelled than the direct sound, not where it came from.",
    }
    if room:
        modes = predicted_modes(room)
        out["room"] = {k: room.get(k) for k in ("length", "width", "height")}
        out["modes"] = {"predicted": modes, "matched": match_modes(peaks_hz, modes)}
    return out
