"""Now playing's scrubber: a song's loudness from start to end, as the phone draws it (its waveform.dart): the RMS of
equal slices of the song, scaled so the loudest is 1 on a gentle curve, each bar on screen the loudest slice it covers.

The song is decoded once, in the background, by ffmpeg (at `nice` 10) to 8 kHz mono and measured as it arrives, so a
long song never sits in memory. The shape is kept by the file's signature in `waves/` beside the library cache (one
small .npy a song), never on the music drive. Until it's ready, or without ffmpeg, the screen draws a plain bar.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import threading
import time
from collections import OrderedDict

import numpy as np

from .verify import NICE

RATE = 8000  # enough for loudness, and quick to decode on the Pi
BLOCK = 400  # samples measured at a time (50 ms)
SLICES = 512  # what's kept per song; the screen has room for about 150 bars


def shape(sq: np.ndarray, n: int = SLICES) -> np.ndarray:
    """Mean squares per block -> the song as up to `n` slices, 0 to 1: each slice's RMS over the loudest slice's, on
    the phone's curve (x^0.8) so quiet passages still show. All zeros for silence."""
    sq = np.asarray(sq, np.float64)
    n = min(n, len(sq))
    if n <= 0:
        return np.zeros(0, np.float32)
    edges = np.arange(n + 1) * len(sq) // n
    rms = np.sqrt(np.add.reduceat(sq, edges[:-1]) / np.diff(edges))
    mx = float(rms.max())
    return ((rms / mx) ** 0.8 if mx > 0 else np.zeros(n)).astype(np.float32)


def bars(s: np.ndarray, n: int) -> np.ndarray:
    """`s` as `n` bars, each the loudest slice it covers, so a sharp beat isn't averaged away."""
    if n <= 0 or not len(s):
        return np.zeros(max(0, n), np.float32)
    a = np.arange(n) * len(s) // n
    b = np.maximum(a + 1, (np.arange(n) + 1) * len(s) // n)
    return np.array([s[i:j].max() for i, j in zip(a, b)], np.float32)


def blocks(pcm: np.ndarray) -> np.ndarray:
    """16-bit mono samples -> the mean square of each whole BLOCK."""
    x = pcm[: len(pcm) // BLOCK * BLOCK].astype(np.float32).reshape(-1, BLOCK) / 32768.0
    return (x * x).mean(axis=1)


# below the music on the drive as well as the CPU: idle-class I/O where ionice exists (Linux, the deck)
LOW = (["ionice", "-c3"] if shutil.which("ionice") else []) + NICE
TIMEOUT = 120.0  # s one song's decode may take before it's given up (a stuck drive, say)


def decode(path: str, ffmpeg: str = "ffmpeg", stop=lambda: False, timeout: float = TIMEOUT) -> np.ndarray | None:
    """The song's mean squares per block, read from ffmpeg as it decodes; None when it can't be read, ffmpeg fails
    (a truncated file mustn't keep a partial shape), it takes over `timeout` s, or `stop()`."""
    try:
        p = subprocess.Popen(
            LOW
            + [
                ffmpeg,
                "-v",
                "error",
                "-nostdin",
                "-i",
                path,
                "-map",
                "0:a:0",
                "-ac",
                "1",
                "-ar",
                str(RATE),
                "-f",
                "s16le",
                "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None
    out, rem = [], b""
    gone = time.monotonic() + timeout
    timer = threading.Timer(timeout, p.kill)  # a read blocked on a stuck ffmpeg ends too
    timer.daemon = True
    timer.start()
    try:
        while chunk := p.stdout.read(BLOCK * 2 * 80):  # 4 s of song at a time
            if stop() or time.monotonic() > gone:
                return None
            data = rem + chunk
            n = len(data) // (BLOCK * 2) * BLOCK * 2
            rem = data[n:]
            out.append(blocks(np.frombuffer(data[:n], "<i2")))
        rc = p.wait()
    finally:
        timer.cancel()
        p.kill()
        p.wait()
    if rc != 0 or time.monotonic() > gone:
        return None
    return np.concatenate(out) if out else None


def cache_file(dir_: str, path: str) -> str | None:
    """Where a song's shape is kept: named by its path, size and modified time, so a changed file is read again."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    sig = f"{path}|{st.st_size}|{st.st_mtime_ns}|{SLICES}"
    return os.path.join(dir_, hashlib.sha1(sig.encode()).hexdigest()[:24] + ".npy")


class Waves:
    """Songs' shapes for the scrubber. `get` never waits: it answers from memory, and otherwise asks the one
    background thread for the song (the kept file, else ffmpeg) and says None for now. Only the song asked for last
    is worked on: a decode under way for another song is dropped."""

    def __init__(self, dir_: str | None = None, keep: int = 16):
        self.dir, self.keep = dir_, keep
        self.ffmpeg = shutil.which("ffmpeg")
        self.have: OrderedDict = OrderedDict()  # full path -> shape, or None when it couldn't be read
        self._want: str | None = None
        self._busy = False
        self._lock = threading.Lock()

    def get(self, path: str) -> np.ndarray | None:
        if path in self.have:
            return self.have[path]
        if not self.ffmpeg and not self.dir:
            return None
        with self._lock:
            self._want = path
            if not self._busy:
                self._busy = True
                threading.Thread(target=self._run, name="wave", daemon=True).start()
        return None

    def _run(self):
        try:
            self._loop()
        finally:  # whatever went wrong, a later get() starts a new thread
            with self._lock:
                self._busy = False

    def _loop(self):
        while True:
            with self._lock:
                path, self._want = self._want, None
                if path is None:
                    self._busy = False
                    return
            if path in self.have:
                continue
            s = self.load(path, lambda: self._want not in (None, path))
            if s is None and self._want not in (None, path):
                continue  # dropped for another song, not failed: ask again later
            with self._lock:
                self.have[path] = s
                while len(self.have) > self.keep:
                    self.have.popitem(last=False)

    def load(self, path: str, stop=lambda: False) -> np.ndarray | None:
        """The song's shape from the kept file, else measured now and kept. Runs on the background thread."""
        kept = cache_file(self.dir, path) if self.dir else None
        if kept:
            try:
                return np.load(kept, allow_pickle=False).astype(np.float32) / 255.0
            except FileNotFoundError:
                pass
            except Exception:  # empty or corrupt (EOFError, ValueError...): read it again
                with contextlib.suppress(OSError):
                    os.remove(kept)
        sq = decode(path, self.ffmpeg, stop) if self.ffmpeg else None
        if sq is None or not len(sq):
            return None
        s = shape(sq)
        if kept:
            tmp = f"{kept}.{os.getpid()}.tmp"
            try:
                os.makedirs(self.dir, exist_ok=True)
                with open(tmp, "wb") as f:
                    np.save(f, np.round(s * 255).astype(np.uint8))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, kept)
            except OSError:
                pass
        return s
