"""The correction: a few peaking cuts for the room's bass peaks, fitted to the measured positions. Cuts only.

    target   the averaged response's own level over 200 Hz-2 kHz
    peaks    in 20-300 Hz, 3 dB or more above the target, and showing at most of the positions
    cuts     RBJ cookbook peaking biquads, gain -1 to -12 dB, Q 1 to 10, at most 8, never a boost; fitted together by
             least squares on the log-frequency grid, to the part of the average above the target
    checks   above 300 Hz the cuts together move nothing by more than 1 dB; and every position ends up as flat as before
             or flatter (RMS distance from its own target over 20-300 Hz), else the cut that hurts it is halved, or
             dropped once it is under 1 dB

Responses are worked out at 48 kHz. CamillaDSP makes its own coefficients from freq, gain and q at its rate, which
in the bass gives the same curve at 44.1 or 96 kHz.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .measure import BAND, GRID, LOW_BANDS, RATE, TARGET_BAND, level, power_average

GAIN = (-12.0, -1.0)
Q = (1.0, 10.0)
MAX_FILTERS = 8
THRESHOLD = 3.0                   # dB above the target before a peak is cut
ABOVE_LIMIT = 1.0                 # dB the cuts may move anything at or above 300 Hz
NEAR = 2 ** (1 / 12)              # a peak at a position counts if it's within 1/12 octave of the average's
LOW_FLOOR = 30.0                  # Hz: no correction below this whatever the phone hears
LOW_CEILING = 80.0                # Hz: a phone that hears no bass below this can't tune the room
LOW_SNR = 20.0                    # dB over the quiet a third octave needs at most positions to be trusted
LOW_DROP = 15.0                   # dB below the target where the average curve counts as rolled off
FIT_TOP = 1000.0                  # the fit also holds the cuts' skirts at 0 dB from 300 Hz up to here


@dataclass
class Peaking:
    freq: float
    gain: float
    q: float

    def coeffs(self, rate: int = RATE):
        """RBJ Audio EQ Cookbook peaking EQ: (b0, b1, b2), (a0, a1, a2), normalised so a0 = 1."""
        A = 10 ** (self.gain / 40)
        w0 = 2 * np.pi * self.freq / rate
        alpha = np.sin(w0) / (2 * self.q)
        b = np.array([1 + alpha * A, -2 * np.cos(w0), 1 - alpha * A])
        a = np.array([1 + alpha / A, -2 * np.cos(w0), 1 - alpha / A])
        return b / a[0], a / a[0]

    def db(self, f: np.ndarray, rate: int = RATE) -> np.ndarray:
        b, a = self.coeffs(rate)
        return biquad_db(b, a, f, rate)

    def as_dict(self) -> dict:
        return {"freq": round(self.freq, 1), "gain": round(self.gain, 2), "q": round(self.q, 2)}


def biquad_response(b, a, f: np.ndarray, rate: int = RATE) -> np.ndarray:
    """A biquad's complex response at frequencies f."""
    z = np.exp(-1j * 2 * np.pi * np.asarray(f, float) / rate)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def biquad_db(b, a, f, rate: int = RATE) -> np.ndarray:
    return 20 * np.log10(np.maximum(np.abs(biquad_response(b, a, f, rate)), 1e-12))


def cascade_db(filters, f: np.ndarray, rate: int = RATE) -> np.ndarray:
    out = np.zeros(len(f))
    for p in filters:
        out += p.db(f, rate)
    return out


@dataclass
class Fit:
    filters: list                  # [Peaking], lowest first
    target: float                  # dB: the average's level over 200 Hz-2 kHz
    average: np.ndarray            # the positions' power average (1/12 octave), dB on GRID
    before: list                   # each position's flatness (dB RMS from its own target over 20-300 Hz)
    after: list
    notes: list = field(default_factory=list)
    low: float = BAND[0]           # Hz: no cut centred below this (the phone's low limit)

    def as_dict(self) -> dict:
        return {"filters": [p.as_dict() for p in self.filters], "target": round(self.target, 2),
                "low_hz": round(self.low, 1),
                "flatness": [{"before": round(b, 2), "after": round(a, 2)} for b, a in zip(self.before, self.after)],
                "notes": self.notes}


def low_limit(measured, grid: np.ndarray = GRID) -> float:
    """The lowest frequency this session's cuts may touch: LOW_FLOOR, or higher where this phone (with these speakers)
    doesn't clearly hear the bass. Two signs, the higher wins:
      - the sweep stands less than LOW_SNR dB over the room's quiet in a third octave (the median over the positions),
        walking up from the bottom until every band from there to 100 Hz has it;
      - the average curve sits more than LOW_DROP dB under its own level, walking down from 100 Hz until it does.
    Never above LOW_CEILING."""
    low = LOW_FLOOR
    snrs = [m.low_snr for m in measured if getattr(m, "low_snr", None) is not None]
    if snrs:
        med = np.median(np.array(snrs), axis=0)
        ok = med >= LOW_SNR
        for k in range(len(LOW_BANDS)):
            if ok[k:].all():
                low = max(low, float(LOW_BANDS[k] / 2 ** (1 / 6)))
                break
        else:
            low = LOW_CEILING
    curves = [m.decide for m in measured]
    if curves:
        avg = power_average(curves)
        below = avg - level(avg, grid, TARGET_BAND) < -LOW_DROP
        for i in np.nonzero((grid <= 100.0) & (grid >= BAND[0]))[0][::-1]:
            if below[i]:
                low = max(low, float(grid[min(i + 1, len(grid) - 1)]))
                break
    return float(min(round(low, 1), LOW_CEILING))


def flatness(curve_db: np.ndarray, grid: np.ndarray = GRID, band=BAND) -> float:
    """How far a position is from flat in the bass: RMS of its distance from its own level, over 20-300 Hz."""
    m = (grid >= band[0]) & (grid <= band[1])
    return float(np.sqrt(np.mean((curve_db[m] - level(curve_db, grid)) ** 2)))


def _peaks(c: np.ndarray, grid: np.ndarray, min_db: float, low: float = BAND[0]):
    """Local maxima of c inside BAND (from `low`) at least min_db high, highest first: [(index, height)]."""
    m = (grid >= max(BAND[0], low)) & (grid <= BAND[1])
    out = []
    for i in np.nonzero(m)[0]:
        left = c[i - 1] if i > 0 else -np.inf
        right = c[i + 1] if i + 1 < len(c) else -np.inf
        if c[i] >= min_db and c[i] >= left and c[i] > right:
            out.append((int(i), float(c[i])))
    return sorted(out, key=lambda p: -p[1])


def _span(c: np.ndarray, i: int) -> tuple[int, int]:
    """Where the peak at i falls to half its height either side, or to a valley before that (grid indices)."""
    half = c[i] / 2
    lo = i
    while lo > 0 and c[lo] > half and c[lo - 1] <= c[lo]:
        lo -= 1
    hi = i
    while hi < len(c) - 1 and c[hi] > half and c[hi + 1] <= c[hi]:
        hi += 1
    return lo, hi


def _width_q(c: np.ndarray, grid: np.ndarray, i: int) -> float:
    """A first guess at Q from the peak's width where it falls to half its height (the cookbook's bandwidth is
    measured between the half-gain points). The narrower side counts, doubled: the other may run into a neighbour."""
    lo, hi = _span(c, i)
    r = min(grid[i] / grid[lo], grid[hi] / grid[i])
    return float(np.clip(1 / (r - 1 / r) if r > 1 else Q[1], *Q))


def _refine(filters: list, anchors: list, desired: np.ndarray, weights: np.ndarray, f: np.ndarray,
            iters: int = 40, low: float = BAND[0]) -> list:
    """Least squares on all the cuts at once (Levenberg-Marquardt, kept inside the bounds): each cut's frequency,
    gain and Q. Each cut stays on its own peak (`anchors`: the peak's frequency and its first-guess Q): within 1/12
    octave of it, and no more than twice as wide, so one wide cut can't take over the shallow ground between two."""
    if not filters:
        return filters
    fa = np.array([a[0] for a in anchors])
    qa = np.array([a[1] for a in anchors])
    lo = np.column_stack([np.log(np.maximum(max(BAND[0], low), fa / NEAR)), np.full(len(fa), GAIN[0]),
                          np.log(np.maximum(Q[0], np.minimum(qa / 2, Q[1])))]).ravel()
    hi = np.column_stack([np.log(np.minimum(BAND[1], fa * NEAR)), np.full(len(fa), GAIN[1]),
                          np.full(len(fa), np.log(Q[1]))]).ravel()
    x = np.column_stack([np.log([p.freq for p in filters]), [p.gain for p in filters], np.log([p.q for p in filters])]).ravel()
    x = np.clip(x, lo, hi)
    sw = np.sqrt(weights)

    def unpack(v):
        return [Peaking(float(np.clip(np.exp(v[k]), *BAND)), float(v[k + 1]), float(np.clip(np.exp(v[k + 2]), *Q)))
                for k in range(0, len(v), 3)]

    def resid(v):
        return sw * (cascade_db(unpack(v), f) - desired)

    r = resid(x)
    cost, lam = float(r @ r), 1e-2
    step = np.tile([1e-4, 1e-3, 1e-3], len(filters))
    for _ in range(iters):
        J = np.empty((len(r), len(x)))
        for k in range(len(x)):
            v = x.copy()
            v[k] += step[k]
            J[:, k] = (resid(v) - r) / step[k]
        g = J.T @ r
        Hm = J.T @ J
        improved = False
        for _ in range(8):
            dx = np.linalg.solve(Hm + lam * np.diag(np.diag(Hm) + 1e-9), -g)
            xn = np.clip(x + dx, lo, hi)
            rn = resid(xn)
            cn = float(rn @ rn)
            if cn < cost:
                x, r, cost, lam, improved = xn, rn, cn, max(lam / 3, 1e-7), True
                break
            lam *= 4
        if not improved or cost < 1e-6:
            break
    return unpack(x)


def fit(curves, grid: np.ndarray = GRID, max_filters: int = MAX_FILTERS, threshold: float = THRESHOLD,
        low: float = BAND[0]) -> Fit:
    """The cuts for these positions' responses (each 1/12-octave smoothed, dB on grid), none centred below `low`
    (the session's low_limit: where the phone stops hearing the bass clearly)."""
    curves = [np.asarray(c, float) for c in curves]
    if not curves:
        raise ValueError("no positions measured")
    avg = power_average(curves)
    target = level(avg, grid, TARGET_BAND)
    excess = avg - target
    pos_excess = [c - level(c, grid, TARGET_BAND) for c in curves]
    notes = []

    m = (grid >= BAND[0]) & (grid <= FIT_TOP)
    f = grid[m]
    inband = f <= BAND[1]
    desired = np.where(inband, -np.maximum(excess[m], 0.0), 0.0)     # cut what is above the target, nothing else
    desired[f < low] = 0.0                                             # nor where the phone can't be trusted
    weights = np.where(inband, 1.0, 4.0)

    def shows_at(i: int) -> int:
        near = (grid >= grid[i] / NEAR) & (grid <= grid[i] * NEAR)
        return sum(1 for e in pos_excess if e[near].max() >= threshold)

    # peaks that show at only a few positions are left alone, and the fit is kept off them
    for i, h in _peaks(excess, grid, threshold, low):
        n = shows_at(i)
        if n * 2 <= len(curves):
            notes.append(f"A peak at {grid[i]:.0f} Hz shows at only {n} of {len(curves)} positions: left alone.")
            a, b = _span(excess, i)
            desired[(f >= grid[a]) & (f <= grid[b])] = 0.0
    shared = [grid[i] for i, _ in _peaks(excess, grid, threshold, low) if shows_at(i) * 2 > len(curves)]

    filters: list = []
    anchors: list = []
    tried: list = []
    while len(filters) < max_filters:
        corrected = excess + cascade_db(filters, grid)
        pick = None
        for i, h in _peaks(corrected, grid, threshold, low):
            fi = grid[i]
            if any(fi / NEAR <= t <= fi * NEAR for t in tried) or not any(fi / NEAR <= s <= fi * NEAR for s in shared):
                continue
            tried.append(fi)
            pick = (i, h)
            break
        if pick is None:
            break
        i, h = pick
        q = _width_q(corrected, grid, i)
        filters.append(Peaking(float(grid[i]), float(np.clip(-h, *GAIN)), q))
        anchors.append((float(grid[i]), q))
        filters = _refine(filters, anchors, desired, weights, f, low=low)

    filters = _limit_above(filters, notes)
    before = [flatness(c, grid) for c in curves]
    filters = _check_positions(filters, curves, before, grid, notes)
    filters.sort(key=lambda p: p.freq)
    after = [flatness(c + cascade_db(filters, grid), grid) for c in curves]
    return Fit(filters, target, avg, before, after, notes, low)


def _shrink(filters: list, k: int, notes: list, why: str) -> list:
    p = filters[k]
    g = p.gain / 2
    if g > GAIN[1]:
        notes.append(f"The cut at {p.freq:.0f} Hz was dropped: {why}.")
        return filters[:k] + filters[k + 1:]
    notes.append(f"The cut at {p.freq:.0f} Hz was halved to {g:.1f} dB: {why}.")
    return filters[:k] + [Peaking(p.freq, g, p.q)] + filters[k + 1:]


def _limit_above(filters: list, notes: list) -> list:
    """Nothing at or above 300 Hz moves by more than ABOVE_LIMIT dB."""
    f = np.geomspace(BAND[1], 20000, 400)
    for _ in range(64):
        if not filters or np.abs(cascade_db(filters, f)).max() <= ABOVE_LIMIT:
            break
        k = int(np.argmax([np.abs(p.db(f)).max() for p in filters]))
        filters = _shrink(filters, k, notes, "it reached above 300 Hz")
    return filters


def _check_positions(filters: list, curves: list, before: list, grid: np.ndarray, notes: list) -> list:
    """Every position as flat as before or flatter; else halve (or drop) the cut that hurts the worst one most."""
    for _ in range(64):
        after = [flatness(c + cascade_db(filters, grid), grid) for c in curves]
        worse = [j for j in range(len(curves)) if after[j] > before[j] + 1e-3]
        if not filters or not worse:
            break
        j = max(worse, key=lambda j: after[j] - before[j])
        without = [flatness(curves[j] + cascade_db(filters[:k] + filters[k + 1:], grid), grid)
                   for k in range(len(filters))]
        k = int(np.argmin(without))
        filters = _shrink(filters, k, notes, f"it made position {j + 1} less even")
    return filters
