"""Is the quality real? A light check of each lossless album, so the player can say "verified" next to Hi-res, and
"upsampled" or "from a lossy file" when the files claim more than their audio holds (a proof of quality you can see).

The measurement is flacmn's own (desktop flacmn's spectral.py V3, also in checkmn's lossy detector), in numpy alone
so the Pi stays light: the largest downward step in the average spectrum above 12 kHz. A cliff below 19.5 kHz where
MP3 and AAC encoders cut off: from a lossy file. A hi-res file whose content stops near 22 kHz: upsampled. A 24-bit
file whose low 8 bits are always zero: 16-bit audio. Otherwise, with enough loud enough audio to tell: full spectrum,
so a hi-res album is verified.

Three windows of 12 s (the first, middle and last track, at 55 % of each), decoded with ffmpeg. Results are kept by
the album's files' signature (verify.json beside the library cache), so each album is read once. It runs in the
background after the library loads, ffmpeg at low priority, and never touches the music drive.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import threading

import numpy as np

try:
    import fcntl
except ImportError:  # Windows: each process checks on its own
    fcntl = None

# copied from desktop flacmn's spectral.py (V3) / checkmn's thresholds.py: change them there first
NPERSEG = 8192
FMIN_HZ = 12_000.0
STEP_CLIFF_DB = 30.0
STEP_MILD_DB = 15.0
LOSSY_MAX_CUTOFF_HZ = 19_500.0
CUTOFF_AGREEMENT_HZ = 700.0
MIN_WINDOW_SECONDS = 4.0
MIN_LEVEL_DBFS = -70.0
WINDOW_SECONDS = 12.0
PADDED_ZERO_FRACTION = 0.95  # this share of non-zero samples with the low 8 of 24 bits zero: 16-bit audio
VERSION = 2  # 2: a hi-res file made from a CD caught up to 0.6 of Nyquist (desktop flacmn)
NICE = ["nice", "-n", "10"] if shutil.which("nice") else []  # the music playing comes first

DETAIL = {
    "lossless": "Full spectrum",
    "lossy_source": "Made from an MP3",
    "upsampled": "Upscaled",
    "padded": "Upscaled from 16-bit",
}


def welch_db(x: np.ndarray, fs: int) -> tuple:
    """(frequencies, the average spectrum in dB): Welch's method with a Hann window and half overlap, as scipy's."""
    win = np.hanning(NPERSEG + 1)[:-1]
    step = NPERSEG // 2
    n = 1 + (len(x) - NPERSEG) // step
    acc = np.zeros(NPERSEG // 2 + 1)
    for k in range(n):
        seg = x[k * step : k * step + NPERSEG]
        seg = (seg - seg.mean()) * win
        acc += np.abs(np.fft.rfft(seg)) ** 2
    p = acc / max(n, 1) / (fs * (win**2).sum())
    p[1:-1] *= 2
    return np.fft.rfftfreq(NPERSEG, 1 / fs), 10 * np.log10(p + 1e-24)


def step_detect(x: np.ndarray, fs: int) -> tuple:
    """(frequency, size in dB) of the largest downward step in the average spectrum above 12 kHz."""
    f, db = welch_db(x, fs)
    df = f[1] - f[0]
    w1, w2 = int(200 / df), int(1000 / df)
    idx = np.arange(int(FMIN_HZ / df), len(f) - w2 - 1)
    if len(idx) == 0:
        return 0.0, 0.0
    cs = np.concatenate(([0.0], np.cumsum(db)))
    lo = (cs[idx - w1] - cs[idx - w2]) / (w2 - w1)
    hi = (cs[idx + w2] - cs[idx + w1]) / (w2 - w1)
    step = lo - hi
    k = int(np.argmax(step))
    return float(f[idx[k]]), float(step[k])


def flag_window(x: np.ndarray, fs: int) -> tuple:
    """(flag, cutoff): clean, suspect, lossy, upsampled or unusable, as V3 calls one window."""
    x = x[int(0.5 * fs) :]
    level = 20 * np.log10(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) + 1e-12) if len(x) else -120.0
    if len(x) / fs < MIN_WINDOW_SECONDS or level < MIN_LEVEL_DBFS:
        return "unusable", 0.0
    cutoff, step = step_detect(x, fs)
    if step < STEP_MILD_DB:
        return "clean", cutoff
    if fs > 48_000 and 19_500 < cutoff <= 0.6 * fs / 2 and step >= STEP_CLIFF_DB:
        return "upsampled", cutoff
    if cutoff > fs / 2 - 1_500:
        return "clean", cutoff
    if step >= STEP_CLIFF_DB:
        return ("lossy" if cutoff <= LOSSY_MAX_CUTOFF_HZ else "suspect" if cutoff <= 21_000 else "clean"), cutoff
    return ("suspect" if cutoff <= LOSSY_MAX_CUTOFF_HZ else "clean"), cutoff


def classify(windows: list, bits: list, hires: bool) -> dict:
    """The album's verdict from its windows [(flag, cutoff)] and, for 24-bit files, whether each window's low 8 bits
    were always zero. {} when it can't tell (too little audio, or the windows disagree)."""
    usable = [(f, c) for f, c in windows if f != "unusable"]
    if len(usable) < 2:
        return {}
    lossy = [c for f, c in usable if f == "lossy"]
    if len(lossy) >= 2 and max(lossy) - min(lossy) <= CUTOFF_AGREEMENT_HZ:
        cut = float(np.mean(lossy))  # kept, as for upsampled: "Made from an MP3: sound stops at 16.7 kHz"
        return {
            "verdict": "lossy_source",
            "hires": hires,
            "cutoff_hz": round(cut),
            "detail": f"Made from an MP3: sound stops at {cut / 1000:.1f} kHz",
        }
    ups = [c for f, c in usable if f == "upsampled"]
    if len(ups) >= 2:
        # where the sound stops, kept and sent on with the verdict: under 26.8 kHz (a CD measures about 25.6 here, a 48
        # kHz source about 28) it was a CD, above it a lower resolution than the files say (desktop's line)
        cut = float(np.mean(ups))
        return {
            "verdict": "upsampled",
            "hires": hires,
            "cutoff_hz": round(cut),
            "detail": "Upscaled from a CD"
            if cut < 26_800
            else f"Upscaled from a lower resolution: sound stops at {cut / 1000:.1f} kHz",
        }
    if any(f == "suspect" for f, _ in usable):
        return {}
    if bits and all(bits):
        return {"verdict": "padded", "hires": hires, "detail": "Upscaled from 16-bit"}
    return {"verdict": "lossless", "hires": hires, "detail": "Full spectrum"}


def decode(path: str, start: float, seconds: float = WINDOW_SECONDS) -> tuple | None:
    """(mono float samples, sample rate, the stereo samples as 32-bit ints) of `seconds` from `start`, or None."""
    try:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels",
                "-of",
                "csv=p=0",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        rate, channels = (int(v) for v in probe.stdout.strip().split(",")[:2])
        raw = subprocess.run(
            NICE
            + [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                f"{start:.2f}",
                "-t",
                f"{seconds:.2f}",
                "-i",
                path,
                "-map",
                "0:a:0",
                "-f",
                "s32le",
                "-acodec",
                "pcm_s32le",
                "-",
            ],
            capture_output=True,
            timeout=120,
        ).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    ints = np.frombuffer(raw[: len(raw) // (4 * channels) * 4 * channels], dtype="<i4").reshape(-1, channels)
    if not len(ints):
        return None
    mono = ints.astype(np.float64).mean(axis=1) / 2**31
    return mono, rate, ints


def low_bits_zero(ints: np.ndarray) -> bool:
    """A 24-bit file's samples (as ffmpeg gives them, shifted to 32 bits) never use their low 8 bits."""
    v = ints[ints != 0].astype(np.int64) >> 8
    if len(v) < 44_100:
        return False
    return float(np.mean((v & 0xFF) == 0)) >= PADDED_ZERO_FRACTION


def check_album(root, album) -> dict:
    """The verdict for a library.Album ({} when it can't tell, or the files are lossy). `root`: the music folder, or
    the Library (which also finds received albums' files)."""
    if album.quality == "lossy" or not album.tracks:
        return {}
    hires = album.quality == "hires"
    picks = sorted({0, len(album.tracks) // 2, len(album.tracks) - 1})
    windows, bits = [], []
    for i in picks:
        t = album.tracks[i]
        start = max(0.0, t.dur * 0.55 - WINDOW_SECONDS / 2)
        got = decode(root.full(t.path) if hasattr(root, "full") else os.path.join(root, t.path), start)
        if got is None:
            windows.append(("unusable", 0.0))
            continue
        mono, rate, ints = got
        windows.append(flag_window(mono, rate))
        if " 24/" in album.fmt:
            bits.append(low_bits_zero(ints))
    return classify(windows, bits, hires)


class Verifier:
    """Checks the library's albums in the background and keeps what it found (verify.json)."""

    def __init__(self, cache_path: str | None):
        self.path = cache_path
        self.known: dict = {}  # album dir -> {"sig", "verdict"}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if cache_path:
            try:
                with open(cache_path) as f:
                    d = json.load(f)
                if d.get("version") == VERSION:
                    self.known = d.get("albums", {})
            except (OSError, ValueError):
                pass

    def apply(self, lib, sigs: dict) -> list:
        """Give each album its known verdict; the albums still to check (indices), checked ones first."""
        todo = []
        for i, a in enumerate(lib.albums):
            k = self.known.get(a.dir)
            if k and k.get("sig") == sigs.get(a.dir):
                a.verdict = k["verdict"]
            elif a.quality != "lossy":
                todo.append(i)
        return todo

    def start(self, lib, sigs: dict, changed=None) -> None:
        """Check what's new in `lib` in the background; `changed()` is called after each album."""
        self.stop()
        todo = self.apply(lib, sigs)
        if not todo:
            return
        self._stop = threading.Event()
        stop = self._stop

        def run():
            for i in todo:
                if stop.is_set():
                    return
                a = lib.albums[i]
                with self._turn():  # the other process (the phone server or the screen) checks the
                    self._reload()  # same albums in the same order: one at a time, each album once
                    k = self.known.get(a.dir)
                    if k and k.get("sig") == sigs.get(a.dir):
                        a.verdict = k["verdict"]
                        continue
                    a.verdict = check_album(lib, a)
                    self.known[a.dir] = {"sig": sigs.get(a.dir), "verdict": a.verdict}
                    self._save()
                if changed:
                    changed()

        self._thread = threading.Thread(target=run, name="verify", daemon=True)
        self._thread.start()

    @contextlib.contextmanager
    def _turn(self):
        """Held while one album is checked and saved: a lock on verify.json.lock, shared by both processes."""
        if not self.path or fcntl is None:
            yield
            return
        try:
            f = open(self.path + ".lock", "a")
        except OSError:
            yield
            return
        with f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def _reload(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path) as f:
                d = json.load(f)
            if d.get("version") == VERSION:
                self.known = {**self.known, **d.get("albums", {})}
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        self._stop.set()

    def _save(self) -> None:
        if not self.path:
            return
        tmp = f"{self.path}.{os.getpid()}.tmp"  # the other process writes it too
        try:
            with open(tmp, "w") as f:
                json.dump({"version": VERSION, "albums": self.known}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass
