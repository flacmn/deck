"""The library on the phone: flacmn on the phone finds this player on the home network, pairs once, then streams or
copies any album from the music drive, at home and away from home. There is no server of ours: away from home, the
phone connects straight to the player through the home router (router.py, docs/away-from-home.md).

    python -m piplayer.phone --music /mnt/music          prints the pairing code and the address (also shown on the deck's Home screen)

It speaks the protocol desktop flacmn's Send to phone already uses (the flacmn-mobile repo's docs/receive-from-desktop.md),
offering every album in the library, plus HTTP Range requests on files so the phone can play one while it downloads
and seek in it (docs/phone-streaming.md):

    POST /phone/pair   {"code", "device"} -> {"token", "id", "name"}   the 6-digit code printed here; 401 when wrong, 429 (Retry-After) while paused
    GET  /phone/albums                    -> {"albums": [...]}          every album (Bearer token)
    GET  /phone/file?album=&path=         -> the file's bytes           only listed files; Range gives 206 (Bearer token);
                                          with an ETag and Last-Modified, and an If-Range that no longer matches
                                          gets the whole file: iOS's background downloader resumes only with these
         &format=cd|aac256-adts|aac128-adts -> the song made smaller as it's sent (chunked; the phone's Streaming quality)
         &format=aac256|aac128            -> an AAC .m4a, made whole first (older phones)
    GET  /phone/info                      -> {"id", "name", "cert_sha256", "away", "formats", "receive"}  (Bearer token)

and, at home only, albums sent to the deck from the phone or desktop flacmn, kept in received_dir on the SD card
(docs/receive-albums.md; Bearer token):

    PUT    /phone/receive?album=Artist/Album&path=CD1/01.flac   the file's bytes (Content-Length) -> 201, 200 have, 409, 507
    GET    /phone/receive?album=Artist/Album                     -> {"files": {path: size}}   what the deck has of it
    POST   /phone/receive/done {"album"}                         -> {"ok", "albums"}          the library read again
    DELETE /phone/receive?album=Artist/Album                     -> {"ok"}                    only a received album
    POST   /phone/colours {"colours": [{"album", "artist", "title", "colour"}]}  -> {"ok", "colours"}   album colours
                                                                  chosen by hand on desktop flacmn (colours.py)

and, at home only, the phone as a remote for the deck's player (remote.py; Bearer token; "remote": true in /phone/info):

    GET  /phone/remote                    -> what's playing          POST /phone/remote {"do": ...} -> the same, after it

Two ports:
- **home** (8780, plain HTTP, the protocol above): answers only addresses on the home network, and is the only
  place a phone can pair.
- **away** (8781, HTTPS with the player's own certificate): the port the router is asked to open. Albums, files and
  info for paired phones; no pairing. The phone pins the certificate's fingerprint (`cert_sha256`, given when it
  pairs at home), so nothing else can pose as the player and nothing on the way can read the music or the token.

It's found over Bonjour as _flacmn._tcp (TXT id and name) through avahi-publish (Raspberry Pi OS) or dns-sd (a Mac);
without either, the phone takes the address typed in. A wrong code five times over makes a new one and pauses pairing (30 s, doubled each time, up to 10 min), and each code
pairs one phone. Only a hash of each phone's token is kept, in phones.json. It listens on every network address,
so nothing is served without a token.
"""

from __future__ import annotations

import argparse
import contextlib
import email.utils
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import select
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config
from .config import CODE_FILE
from .colours import FILE as COLOURS, Chosen
from .library import RECEIVED, Album, Library
from .router import LEASE, Opener, make_certificate
from .phonesync import PhonePlays, Playlists
from .verify import NICE, Verifier
from .watch import DriveWatch

SERVICE = "_flacmn._tcp"
CHUNK = 1 << 16  # read and written at a time under TLS
SLICE = 4 << 20  # handed to sendfile at a time on the home port, so the log can say how much went
WRONG_CODES = 5
WAIT_AFTER_WRONG = 30  # seconds no code is taken after WRONG_CODES wrong ones, doubled each time again, up to 10 min
WAIT_MOST = 600
GZIP_OVER = 1 << 14  # /phone/albums is gzipped above this when the phone accepts it (2.8 MB for 2000 albums)
MAX_BODY = 4 << 20  # a pairing request is under 200 bytes; a phone's plays and playlists can run to a few hundred KB
SMALL_BODY = 1 << 16  # a refused upload this small is read and dropped, so the connection stays usable
IDLE = 60  # seconds a connection may sit silent (mid-request, or kept alive between requests)

# The smaller copies a phone can ask for (its Streaming quality setting): the file's extension and ffmpeg's options.
FORMATS = {
    # 16-bit/44.1 kHz, still lossless; triangular dither when 24-bit is cut to 16 (truncating adds distortion)
    "cd": ("flac", ["-c:a", "flac", "-af", "aresample=44100:dither_method=triangular", "-sample_fmt", "s16"]),
    "aac256": ("m4a", ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "256k", "-movflags", "+faststart"]),
    "aac128": ("m4a", ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "128k", "-movflags", "+faststart"]),
    # AAC as ADTS, sent while it's made (LIVE): an .m4a can't be, its index is written last
    "aac256-adts": ("aac", ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "256k"]),
    "aac128-adts": ("aac", ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "128k"]),
}
# The copies sent as ffmpeg makes them, by ffmpeg's muxer for a pipe. Made whole first, a copy started
# only when it was all made: on a Pi 4 a 5-minute 24/96 song took 3.1 s to become CD quality, and AAC 13 s
# (22x real time, one core), while the original's first megabyte is there in a tenth of a second. Sent as they're
# made, the first second of audio leaves within half a second (docs/phone-streaming.md, "How fast each quality
# streams"). The .m4a formats stay for phones from before, which ask for them by name.
LIVE = {"cd": "flac", "aac256-adts": "adts", "aac128-adts": "adts"}
PRIMING = 1024  # silent frames ffmpeg's AAC encoder puts first; an ADTS stream can't say so, so a tag does
AAC_MOST = 48000  # AAC copies of hi-res (88.2 to 192 kHz) are made at 48 kHz: what phones expect, and quicker
# ffmpeg's own AAC encoder runs on one core, about 11x real time on a Pi 4 (22 s for a 4-minute song, measured
# on a Pi 4) with its default coder; "fast" takes about half that (22x, 13 s for 5 minutes).
IMAGE = re.compile(r"\.(jpe?g|png|gif|webp|bmp)$", re.I)
PHONE_CANT = (".ogg", ".opus")
AHEAD = 2  # the album's next songs converted once one is asked for, so they're kept when the phone asks

# Receiving albums (docs/receive-albums.md)
RESERVE = 1 << 30  # left free on the SD card: received albums never fill it
RECV_CHUNK = 1 << 20  # read from the connection and written at a time: an album can be gigabytes
LINGER = 2.0  # seconds the rest of a body refused unread is read and dropped, so the answer reaches the sender
LABELS = ".flacmn.json"  # the phone's labels: the one hidden name taken
RECEIVE_EXT = {
    ".flac",
    ".m4a",
    ".mp3",
    ".wav",
    ".aif",
    ".aiff",
    ".ogg",
    ".opus",
    ".wv",
    ".ape",
    ".dsf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".cue",
    ".log",
    ".txt",
    ".pdf",
}
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class Refused(Exception):
    """A receive request that can't be done: the status and what the sender is told."""

    def __init__(self, status: int, error: str, **more):
        super().__init__(error)
        self.status, self.error, self.more = status, error, more


def names(s: str, album: bool = False) -> list[str]:
    """An album ("Artist/Album": exactly two names) or a file's path inside it, as folder names; Refused (400) when
    it could leave received_dir or be hidden: "." or "..", a leading / or \\, a name starting with "." (but a file
    called .flacmn.json), an empty name, a control character."""
    what = "album" if album else "path"
    if not s or s[0] in "/\\" or CONTROL.search(s):
        raise Refused(400, f"{what} must be relative, with no control characters")
    parts = s.split("/")
    if album and len(parts) != 2:
        raise Refused(400, "album must be two folder names, Artist/Album")
    for i, part in enumerate(parts):
        if not part.strip():
            raise Refused(400, f"{what} has an empty folder name")
        if part.startswith(".") and (album or i < len(parts) - 1 or part != LABELS):
            raise Refused(400, f"{what} has a name starting with a dot (or ..)")
        if len(part.encode("utf-8", "surrogatepass")) > 255:
            raise Refused(400, f"{what} has a name longer than 255 bytes")
    return parts


def mpd_update(mpd: dict, uri: str, timeout: float = 3.0) -> bool:
    """Ask MPD to read `uri` again (a received album arrived or went), so it can play it. False when MPD isn't there."""
    try:
        host = mpd.get("host", "localhost")
        if host.startswith("/"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(host)
        else:
            sock = socket.create_connection((host, int(mpd.get("port", 6600))), timeout=timeout)
        with sock, sock.makefile("rwb") as f:
            if not f.readline().startswith(b"OK MPD"):
                return False
            arg = uri.replace("\\", "\\\\").replace('"', '\\"')
            f.write(f'update "{arg}"\nclose\n'.encode())
            f.flush()
            while line := f.readline():
                if line.startswith(b"ACK"):
                    return False
                if line.startswith(b"OK"):
                    return True
    except OSError:
        pass
    return False


class Gone(Exception):
    """The phone stopped waiting for the copy (it moved on to another song), so it isn't made."""


def source_frames(path: str) -> tuple[int, int] | None:
    """The song's length in frames and its sample rate: from a FLAC's STREAMINFO, else ffprobe's word, else by
    decoding it; None when none of them can tell."""
    try:
        with open(path, "rb") as fh:
            b = fh.read(42)
        if b[:4] == b"fLaC" and b[4] & 0x7F == 0:
            v = int.from_bytes(b[18:26], "big")
            n, sr = v & ((1 << 36) - 1), v >> 44
            if n and sr:
                return n, sr
    except OSError:
        return None
    probe, sr = shutil.which("ffprobe"), 0
    if probe:
        try:
            out = subprocess.run(
                [
                    probe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=sample_rate,duration_ts,time_base",
                    "-of",
                    "json",
                    path,
                ],
                capture_output=True,
                text=True,
                timeout=20,
            ).stdout
            st = json.loads(out)["streams"][0]
            sr = int(st["sample_rate"])
            if st.get("time_base") == f"1/{sr}" and int(st.get("duration_ts") or 0) > 0:
                return int(st["duration_ts"]), sr
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
            pass
        try:  # count them: about a second for a song on a Pi 4
            out = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"],
                capture_output=True,
                timeout=120,
            )
            if out.returncode == 0 and sr:
                return len(out.stdout) // 2, sr
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def out_frames(n: int, rate: int, out_rate: int) -> int:
    """The copy's length in frames at `out_rate` (what ffmpeg's resampler makes: rounded up). The copy is padded or
    cut to exactly this (apad, atrim), so the length in its header is known before the first byte is sent."""
    return -(-n * out_rate // rate)


def id3_smpb(frames: int, priming: int = PRIMING) -> bytes:
    """An ID3v2.3 tag with iTunes' gapless note (TXXX iTunSMPB: the encoder's priming, the padding after the song and
    the song's length in frames), put before an ADTS stream: the phone skips the priming and stops at the song's end,
    so songs follow each other without a gap as from an .m4a."""
    padding = -(-(frames + priming) // 1024) * 1024 - priming - frames
    text = (f" 00000000 {priming:08X} {padding:08X} {frames:016X}" + " 00000000" * 8).encode()
    body = b"\x00iTunSMPB\x00" + text  # encoding Latin-1, description, value
    frame = b"TXXX" + len(body).to_bytes(4, "big") + b"\x00\x00" + body
    size = len(frame)
    return b"ID3\x03\x00\x00" + bytes([(size >> 21) & 127, (size >> 14) & 127, (size >> 7) & 127, size & 127]) + frame


def flac_with_length(head: bytes, frames: int) -> bytes:
    """ffmpeg writing a FLAC to a pipe leaves its length 0 (it fills it in by seeking back, which a pipe can't): set
    it, so the phone knows the song's length from its first bytes. `head` holds at least the first 26 bytes."""
    b = bytearray(head)
    v = int.from_bytes(b[18:26], "big")
    b[18:26] = ((v & ~((1 << 36) - 1)) | frames).to_bytes(8, "big")
    return bytes(b)


class Live:
    """A copy being made by ffmpeg into a hidden file, which the phones asking for it read as it grows (`chunks`).
    Done, it's renamed into the kept copies; stopped (nobody reading, not converted ahead) or failed, it's deleted."""

    def __init__(self, tmp: str, out: str, background: bool):
        self.tmp, self.out, self.background = tmp, out, background
        self.size = 0  # bytes written so far
        self.done = False  # finished, one way or the other
        self.error: str | None = None
        self.readers = 0
        self.slot = not background  # holds the Transcoder's one slot until ffmpeg ends
        self.proc: subprocess.Popen | None = None
        self.cv = threading.Condition()
        self.started = time.monotonic()
        self.convert = 0.0  # seconds ffmpeg took, once done

    def chunks(self, alive=lambda: True, size: int = 1 << 16):
        """The copy's bytes as they come; raises OSError if ffmpeg fails part way, Gone if `alive()` turns false
        while waiting for more."""
        with open(self.tmp, "rb") as fh:  # opened before it's renamed or deleted: still readable
            at = 0
            while True:
                with self.cv:
                    while at >= self.size and not self.done:
                        self.cv.wait(0.25)
                        if at >= self.size and not self.done and not alive():
                            raise Gone()
                    end, done, error = self.size, self.done, self.error
                if error is not None:
                    raise OSError(error)
                if at >= end and done:
                    return
                fh.seek(at)
                data = fh.read(min(size, end - at))
                at += len(data)
                yield data

    def wait(self, alive=lambda: True) -> None:
        """Until the copy is all made; OSError if ffmpeg failed, Gone if `alive()` turns false first."""
        with self.cv:
            while not self.done:
                self.cv.wait(0.25)
                if not self.done and not alive():
                    raise Gone()
            if self.error is not None:
                raise OSError(self.error)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                self.proc.kill()


class Transcoder:
    """Makes the smaller copies with ffmpeg and keeps them in `dir` up to `cap` bytes, those used longest ago going
    first. The LIVE formats are sent as ffmpeg makes them (`live`); the others are made whole before they're sent (so
    Range and resuming work as for any file). Two phones asking for the same copy share one ffmpeg.

    One ffmpeg at a time (`slots`), so the music playing and the song asked for now keep the CPU: a phone skipping
    through songs used to start one ffmpeg per song and leave them all running. A copy whose phone has gone (`alive`
    says no) isn't started, and is stopped if it's running."""

    def __init__(self, dir: str, cap: int = 2 << 30, slots: int = 1):
        self.dir, self.cap = dir, cap
        self.ffmpeg = shutil.which("ffmpeg")
        self._locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(slots)
        self._ahead: list[tuple[Offered, str]] = []  # songs to convert before the phone asks ([ahead])
        self._ahead_cv = threading.Condition()
        self._ahead_thread: threading.Thread | None = None
        self._live: dict[str, Live] = {}  # the LIVE copies being made, by key
        try:  # half-made copies of a service stopped mid-ffmpeg
            for e in os.scandir(dir):
                if e.name.startswith(".") and e.is_file():
                    self._discard(e.path)
        except OSError:
            pass

    @property
    def formats(self) -> list[str]:
        return list(FORMATS) if self.ffmpeg else []

    def get(
        self, f: Offered, fmt: str, alive=lambda: True, timing: dict | None = None, background: bool = False
    ) -> str:
        """The path of `f` in `fmt`, made now if it isn't kept. Raises OSError when ffmpeg fails, Gone when `alive()`
        turns false first. `timing` is given the seconds spent waiting for ffmpeg ("slot") and converting ("convert").
        `background` ([ahead]): low priority, and without taking the slot the songs asked for use."""
        timing = {} if timing is None else timing
        if fmt in LIVE:
            got = self.live(f, fmt, alive, timing, background)
            if isinstance(got, str):
                return got
            try:  # wait for the whole copy (converted ahead, or a Range)
                got.wait(alive)
            finally:
                self.leave(got)
            if not os.path.exists(got.out):
                raise OSError("ffmpeg: the copy wasn't kept")
            return got.out
        key, out = self._key(f, fmt)
        ext, opts = FORMATS[fmt]
        with self._lock:
            lock = self._locks.setdefault(key, threading.Lock())
        while not lock.acquire(timeout=0.25):  # being made for another phone, or ahead
            if not alive():
                raise Gone()
        try:
            if os.path.exists(out):
                os.utime(out)  # just used
                return out
            os.makedirs(self.dir, exist_ok=True)
            tmp = os.path.join(self.dir, f".{key}.{ext}")  # ffmpeg picks the container from the extension
            t = time.monotonic()
            while not background and not self._slots.acquire(timeout=0.25):
                if not alive():
                    raise Gone()
            timing["slot"] = time.monotonic() - t
            t = time.monotonic()
            try:
                if not alive():
                    raise Gone()
                if ext == "m4a" and self.rate(f.full) > AAC_MOST:
                    opts = [*opts, "-ar", str(AAC_MOST)]
                err = self._run(
                    [
                        *(NICE if background else []),
                        self.ffmpeg,
                        "-nostdin",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        f.full,
                        "-map",
                        "0:a:0",
                        "-map_metadata",
                        "0",
                        *opts,
                        tmp,
                    ],
                    alive,
                )
            except BaseException:
                self._discard(tmp)
                raise
            finally:
                if not background:
                    self._slots.release()
                timing["convert"] = time.monotonic() - t
            if err is not None or not os.path.exists(tmp):
                self._discard(tmp)
                raise OSError(f"ffmpeg: {(err or '').strip()[-300:]}")
            os.replace(tmp, out)
        finally:
            lock.release()
            if os.path.exists(out):  # made: whoever comes next finds it (kept otherwise, so
                with self._lock:  # two waiting for a failed copy don't both make it)
                    self._locks.pop(key, None)
        self.trim(keep=out)
        return out

    def _key(self, f: Offered, fmt: str) -> tuple[str, str]:
        st = os.stat(f.full)
        key = hashlib.sha1(f"{f.full}\0{st.st_size}\0{st.st_mtime_ns}\0{fmt}".encode()).hexdigest()
        return key, os.path.join(self.dir, f"{key}.{FORMATS[fmt][0]}")

    def live(
        self, f: Offered, fmt: str, alive=lambda: True, timing: dict | None = None, background: bool = False
    ) -> str | Live:
        """A LIVE copy of `f`: its path when it's kept, else the Live being made, joined (started if need be: in the
        one slot, or at low priority outside it when `background`). Call `leave` with it when done reading: the
        last phone to leave a copy that isn't being converted ahead stops it. Raises Gone when `alive()` turns false
        while waiting for the slot, OSError when ffmpeg can't start."""
        timing = {} if timing is None else timing
        key, out = self._key(f, fmt)
        with self._lock:
            if os.path.exists(out):
                os.utime(out)  # just used
                return out
            job = self._live.get(key)
            if job is not None:
                with job.cv:
                    job.readers += 1
                    job.background = job.background or background
                timing["joined"] = True
                return job
        t = time.monotonic()
        while not background and not self._slots.acquire(timeout=0.25):
            if not alive():
                raise Gone()
        timing["slot"] = time.monotonic() - t
        with self._lock:  # another phone may have started it meanwhile
            if os.path.exists(out) or key in self._live:
                if not background:
                    self._slots.release()
                return self.live(f, fmt, alive, timing, background)
            os.makedirs(self.dir, exist_ok=True)
            job = self._live[key] = Live(os.path.join(self.dir, f".{key}.{FORMATS[fmt][0]}"), out, background)
            job.readers = 1
        try:
            self._start(job, f, fmt)
        except BaseException:
            with self._lock:
                self._live.pop(key, None)
            if job.slot:
                self._slots.release()
            raise
        return job

    def leave(self, job: Live) -> None:
        with job.cv:
            job.readers -= 1
            if job.readers <= 0 and not job.background and not job.done:
                job.stop()  # nobody wants it: the phone moved on

    def _start(self, job: Live, f: Offered, fmt: str) -> None:
        ext, opts = FORMATS[fmt]
        n = source_frames(f.full)
        if n is None:
            raise OSError("ffmpeg: can't tell the song's length")
        frames, rate = n
        out_rate = 44100 if fmt == "cd" else min(rate, AAC_MOST)
        length = out_frames(frames, rate, out_rate)
        trim = f"apad=whole_len={length},atrim=end_sample={length}"  # exactly the length the header says
        if fmt == "cd":  # the dither stays where the bits are cut (checked)
            opts = [
                o
                if o != "aresample=44100:dither_method=triangular"
                else f"aresample=44100:dither_method=triangular,aformat=sample_fmts=s16,{trim}"
                for o in opts
            ]
        else:
            opts = [*opts, "-af", (f"aresample={out_rate}," if out_rate != rate else "") + trim]
        cmd = [
            *(NICE if job.background else []),
            self.ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            f.full,
            "-map",
            "0:a:0",
            "-map_metadata",
            "0",
            *opts,
            "-f",
            LIVE[fmt],
            "-",
        ]
        open(job.tmp, "wb").close()  # there for readers from the start
        job.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        head = id3_smpb(length) if LIVE[fmt] == "adts" else None
        threading.Thread(
            target=self._pump, args=(job, head, length if fmt == "cd" else None), daemon=True, name="convert-live"
        ).start()

    def _pump(self, job: Live, head: bytes | None, flac_length: int | None) -> None:
        """ffmpeg's output into the hidden file, a piece at a time, the FLAC's length or the ADTS tag put in first."""
        proc, err = job.proc, b""
        stderr: list[bytes] = []
        reader = threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True)
        reader.start()
        try:
            with open(job.tmp, "wb") as out:
                pending = head or b""
                fixed = flac_length is None
                while data := proc.stdout.read1(1 << 16):
                    if not fixed:
                        pending += data
                        if len(pending) < 26:
                            continue
                        pending, fixed = flac_with_length(pending, flac_length), True
                        data = b""
                    out.write(pending + data)
                    out.flush()
                    pending = b""
                    with job.cv:
                        job.size = out.tell()
                        job.cv.notify_all()
            proc.wait()
            reader.join(5)
            err = b"".join(stderr)
            ok = proc.returncode == 0 and job.size > 0
        except OSError as e:
            ok, err = False, str(e).encode()
        job.convert = time.monotonic() - job.started
        if ok:
            os.replace(job.tmp, job.out)
        else:
            self._discard(job.tmp)
        with self._lock:
            self._live.pop(os.path.basename(job.out).split(".")[0], None)
        if job.slot:
            self._slots.release()
        with job.cv:
            if not ok:
                job.error = f"ffmpeg: {err.decode(errors='replace').strip()[-300:] or 'stopped'}"
            job.done = True
            job.cv.notify_all()
        if ok:
            self.trim(keep=job.out)

    @staticmethod
    def rate(path: str) -> int:
        """The file's sample rate: from a FLAC's STREAMINFO, else ffprobe's word; 0 when neither can tell."""
        from .library import read_flac

        try:
            info = (read_flac(path) or {}).get("info")
            if info:
                return int(info["sr"])
        except (OSError, IndexError, ValueError):
            pass
        probe = shutil.which("ffprobe")
        if not probe:
            return 0
        try:
            out = subprocess.run(
                [
                    probe,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=sample_rate",
                    "-of",
                    "csv=p=0",
                    path,
                ],
                capture_output=True,
                text=True,
                timeout=20,
            ).stdout
            return int(out.strip().splitlines()[0])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return 0

    def ahead(self, files: list[Offered], fmt: str) -> None:
        """Convert `files` in the background, one at a time on a core of their own (ffmpeg at low priority), so they're
        kept by the time the phone asks: the songs after the one asked for. A newer call replaces what's waiting."""
        with self._ahead_cv:
            self._ahead = [(f, fmt) for f in files]
            if self._ahead_thread is None:
                self._ahead_thread = threading.Thread(target=self._convert_ahead, daemon=True, name="convert-ahead")
                self._ahead_thread.start()
            self._ahead_cv.notify()

    def _convert_ahead(self) -> None:
        while True:
            with self._ahead_cv:
                while not self._ahead:
                    self._ahead_cv.wait()
                f, fmt = self._ahead.pop(0)
            with contextlib.suppress(OSError, Gone):  # the phone asks for it itself, and hears what went wrong
                self.get(f, fmt, background=True)

    @staticmethod
    def _run(cmd: list, alive) -> str | None:
        """Run ffmpeg, stopping it if `alive()` turns false (Gone). None when it worked, else what it said."""
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, start_new_session=True
        )  # its own group: stopped whole
        while True:
            try:
                _, err = proc.communicate(timeout=0.25)
                return None if proc.returncode == 0 else err
            except subprocess.TimeoutExpired:
                if not alive():
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        proc.kill()
                    proc.communicate()
                    raise Gone()

    @staticmethod
    def _discard(path: str) -> None:
        with contextlib.suppress(OSError):
            os.remove(path)

    def trim(self, keep: str = "") -> None:
        try:
            files = [e for e in os.scandir(self.dir) if e.is_file() and not e.name.startswith(".")]
        except OSError:
            return
        total = sum(e.stat().st_size for e in files)
        for e in sorted(files, key=lambda e: e.stat().st_mtime):
            if total <= self.cap:
                break
            if e.path == keep:
                continue
            try:
                total -= e.stat().st_size
                os.remove(e.path)
            except OSError:
                pass


def lan_addresses() -> list[str]:
    """This machine's IPv4 address on the home network (the one its default route goes out of)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing address
            return [s.getsockname()[0]]
    except OSError:
        return []


DEFAULT_NAME = "Deck"
KINDS = ("deck", "server")  # a flacmn deck, or the same service on an always-on computer (docs/server.md)


def computer_name() -> str:
    """This computer's own name, for a server: the Mac's Computer Name ("Sam's Mac mini"), else the host name."""
    if sys.platform == "darwin" and shutil.which("scutil"):
        try:
            got = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5)
            if got.returncode == 0 and got.stdout.strip():
                return got.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return socket.gethostname().split(".")[0] or "flacmn server"


_TAILNET = (0.0, [])


def tailnet_addresses() -> list[str]:
    """Where a phone on the user's own Tailscale network reaches this player (its MagicDNS name, then its addresses),
    when Tailscale runs here: the way in for homes the router can't open (a shared address, two routers). Uses the
    user's own Tailscale account, no service of ours. Asked at most once a minute."""
    global _TAILNET
    if time.monotonic() - _TAILNET[0] < 60:
        return _TAILNET[1]
    out: list[str] = []
    exe = shutil.which("tailscale") or next(
        (
            p
            for p in (
                "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                r"C:\Program Files\Tailscale\tailscale.exe",
            )
            if os.path.exists(p)
        ),
        None,
    )
    if exe:
        try:
            got = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
            me = json.loads(got.stdout or "{}").get("Self") or {}
            if dns := str(me.get("DNSName") or "").rstrip("."):
                out.append(dns)
            out += [ip for ip in me.get("TailscaleIPs") or [] if isinstance(ip, str) and ":" not in ip]
        except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
            pass
    _TAILNET = (time.monotonic(), out)
    return out


def player_name(name: str | None = None) -> str:
    """What the phone shows: the deck's `name` in config.toml (just the machine's name, such as "Sam's flacmn deck"),
    "flacmn deck" when it isn't set."""
    return ((name or "").strip() or DEFAULT_NAME)[:60]


class Pairings:
    """phones.json: this player's id (so a phone remembers it) and each paired phone, with only a hash of its token.
    The same file layout as desktop flacmn's (libmn.phone.Pairings)."""

    def __init__(self, path: str):
        self.path = os.path.expanduser(path)
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.path)

    def player_id(self) -> str:
        with self._lock:
            data = self._read()
            if not data.get("id"):
                data["id"] = secrets.token_hex(8)
                self._write(data)
            return data["id"]

    def add(self, device: str) -> str:
        token = secrets.token_urlsafe(24)
        with self._lock:
            data = self._read()
            data.setdefault("id", secrets.token_hex(8))
            phones = [p for p in data.get("phones", []) if p.get("device") != device]  # pairing again replaces it
            phones.append({"device": device, "token_hash": _hash(token), "paired": time.time()})
            data["phones"] = phones
            self._write(data)
        return token

    def device_for(self, token: str) -> str | None:
        if not token:
            return None
        h = _hash(token)
        return next(
            (
                p.get("device", "A phone")
                for p in self._read().get("phones", [])
                if secrets.compare_digest(p.get("token_hash", ""), h)
            ),
            None,
        )

    def phones(self) -> list[dict]:
        """The paired phones, for the list a phone shows (with Remove) and `--phones`: an id (the start of the token's
        hash, never the token), the name it gave and when it paired."""
        return [
            {"id": p.get("token_hash", "")[:12], "device": p.get("device", "A phone"), "paired": p.get("paired")}
            for p in self._read().get("phones", [])
            if p.get("token_hash")
        ]

    def phone_id(self, token: str) -> str | None:
        return _hash(token)[:12] if token and self.device_for(token) else None

    def remove(self, pid: str) -> bool:
        """Unpair a phone (a lost one, or one forgetting this player): its token stops working at once."""
        if not pid:
            return False
        with self._lock:
            data = self._read()
            phones = data.get("phones", [])
            kept = [p for p in phones if not p.get("token_hash", "").startswith(pid) or len(pid) < 12]
            if len(kept) == len(phones):
                return False
            data["phones"] = kept
            self._write(data)
            return True


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Offered:
    path: str  # inside the album's folder, with forward slashes ("CD1/01.flac" for a disc subfolder)
    full: str
    size: int


def album_id(a: Album) -> str:
    """Stable while the album stays in its folder, so the phone can remember what it streamed."""
    return hashlib.sha1(a.dir.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _shown(name: str) -> str:
    """A name as the phone can send it back: a file name that isn't UTF-8 on the drive (an old drive's Latin-1) has
    its odd bytes as U+FFFD, which the phone keeps as it is (a lone surrogate it changed, so it never matched)."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def offer(lib: Library) -> dict[str, tuple[Album, list[Offered]]]:
    """Album id -> the album and its files: the tracks in play order, then the cover image if it's a file in the
    album's folder. Sizes are taken now; a file that changes size afterwards isn't served until the next start."""
    out = {}
    for a in lib.albums:
        if a.tracks and all(t.path.lower().endswith(PHONE_CANT) for t in a.tracks):
            continue  # an iPhone can't play Ogg or Opus: as the phone leaves them out
        rels = [t.path for t in a.tracks]
        if a.cover and a.cover[0] == "file":
            rels.append(a.cover[1])
        files = []
        for rel in rels:
            if a.dir == ".":  # tracks straight in the music folder
                inside = rel
            elif rel.startswith(a.dir + "/"):
                inside = rel[len(a.dir) + 1 :]
            else:
                continue  # not inside the album's folder: never offered
            full = lib.full(rel)
            try:
                files.append(Offered(_shown(inside), full, os.path.getsize(full)))
            except OSError:
                continue
        if files:
            out[album_id(a)] = (a, files)
    return out


def album_json(aid: str, a: Album, files: list[Offered], colour: str = "") -> dict:
    """The protocol's fields (id, artist, title, dir, files), plus what a streaming phone shows before it has the files."""
    tracks = {_shown(t.path): t for t in a.tracks}
    top = "" if a.dir == "." else _shown(a.dir) + "/"
    return {
        "id": aid,
        "artist": a.artist,
        "title": a.title,
        # the phone refuses "." as a folder; a received album's folder as it was sent (Artist/Album)
        "dir": _shown(a.dir.removeprefix(RECEIVED + "/")) if top else _folder_name(a.title) or "Album",
        "files": [{"path": f.path, "size": f.size} for f in files],
        "year": a.year,
        "quality": a.quality,
        "format": a.fmt,
        "tracks": [
            {"path": f.path, "title": tracks[k].title, "dur": round(tracks[k].dur, 2)}
            for f in files
            if (k := top + f.path) in tracks
        ],
        # where it came from and what the quality check found, as desktop flacmn sends them (the phone's labels.dart)
        **({"origin": a.origin} if a.origin else {}),
        # the cover's colour, picked as desktop flacmn and the phone pick it, so the phone washes the album at once;
        # none without a cover (the phone would take any colour sent as one chosen on the computer)
        # `colour`: one chosen by hand on desktop flacmn and sent to the deck (colours.py), over the cover's
        **({"colour": colour or a.colour} if colour or a.colour else {}),
        **({"verdict": a.verdict} if a.verdict else {}),
        # sent to the deck (received_dir): the sender can delete it (DELETE /phone/receive), docs/receive-albums.md
        **({"received": True} if a.dir.startswith(RECEIVED + "/") else {}),
    }


def _folder_name(s: str) -> str:
    """A title as one safe folder name: no slashes or backslashes, not starting with a dot."""
    return s.replace("/", "-").replace("\\", "-").strip().lstrip(".").strip()


class AwayServer(ThreadingHTTPServer):
    """HTTPS on IPv6 and IPv4 at once where the system allows it. The TLS handshake runs in each connection's own
    thread, so a slow or broken client can't hold up the others."""

    daemon_threads = True

    def __init__(self, port: int, handler_cls, context: ssl.SSLContext, host: str = "::"):
        self.context = context
        if host == "::" and socket.has_ipv6:
            self.address_family = socket.AF_INET6
        else:
            host = "0.0.0.0" if host == "::" else host
        try:
            super().__init__((host, port), handler_cls)
        except OSError:
            if self.address_family != socket.AF_INET6:
                raise
            self.address_family = socket.AF_INET
            super().__init__(("0.0.0.0", port), handler_cls)

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def finish_request(self, request, client_address):
        request.settimeout(15)
        try:
            request = self.context.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        request.settimeout(None)
        super().finish_request(request, client_address)


def on_home_network(address: str) -> bool:
    """A private, link-local, loopback or provider-shared address: never one on the open internet."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not ip.is_global


class PhoneServer:
    def __init__(
        self,
        lib: Library,
        pairings: Pairings,
        port: int = 8780,
        host: str = "0.0.0.0",
        advertise: bool = True,
        say=print,
        away_port: int | None = None,
        opener: Opener | None = None,
        room_port: int | None = None,
        received_dir: str | None = None,
        mpd: dict | None = None,
        name: str | None = None,
        kind: str = "deck",
    ):
        """away_port None: home only. With it, the encrypted away port is opened too, and `opener` (router.Opener,
        made here if not given) keeps it open on the router. room_port: room tuning's service (piplayer.room), told
        to the phone in /phone/info so it needn't look for it; the two share the pairings file. received_dir: albums
        are taken from the phone and desktop flacmn into it (None: not); mpd ([mpd] of the config): told when one
        arrives. name: what the phone shows (config.toml's `name`; player_name). kind: "deck", or "server" for the
        same service on an always-on computer (docs/server.md), which the phone shows as a computer that streams."""
        self.room_port = room_port
        self.kind = kind if kind in KINDS else "deck"
        self.lib, self.pairings, self.advertise, self.say = lib, pairings, advertise, say
        self.received_dir = os.path.abspath(os.path.expanduser(received_dir)) if received_dir else None
        self.mpd = mpd
        self.on_library = None  # called with each library read again here (the verifier)
        self._receiving: set[str] = set()  # files being written now
        self._reread = threading.Lock()
        self.name = player_name(name)
        self.remote = None  # the phone as a remote (remote.py), with MPD only
        if mpd is not None:
            from .remote import Remote

            self.remote = Remote(self, mpd)
        self.timing = True  # a line in the log per song sent (where the time goes)
        self.idle = IDLE
        self.offer = offer(lib)
        self.transcoder = Transcoder(os.path.join(os.path.dirname(pairings.path) or ".", "transcoded"))
        self.plays: PhonePlays | None = None  # the phone's streamed plays, set by main (beside the cache)
        self.playlists = Playlists(os.path.join(os.path.dirname(pairings.path) or ".", "playlists.json"))
        self.chosen = Chosen(os.path.join(os.path.dirname(pairings.path) or ".", COLOURS))  # colours.py
        self.code, self.wrong = "", 0
        self.waits, self.closed_until = 0, 0.0  # wrong-code bursts so far, and no pairing before this
        self.code_file = os.path.join(os.path.dirname(pairings.path) or ".", CODE_FILE)
        self._lock = threading.Lock()
        self.httpd = ThreadingHTTPServer((host, port), handler(self, away=False))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._bonjour: subprocess.Popen | None = None
        self.away_httpd: AwayServer | None = None
        self.cert_sha256 = ""
        self.opener = opener
        self._stop = threading.Event()
        if away_port is not None:
            crt, key = make_certificate(os.path.dirname(pairings.path))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(crt, key)
            with open(crt) as f:
                self.cert_sha256 = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
            self.away_httpd = AwayServer(
                away_port, handler(self, away=True), ctx, host="::" if host == "0.0.0.0" else host
            )
            self.away_port = self.away_httpd.server_address[1]
            if self.opener is None:
                self.opener = Opener(self.away_port, (lan_addresses() or [None])[0])
        self.new_code()

    def away(self) -> dict:
        """What the phone keeps to reach the player away from home, and an explanation in plain words."""
        if self.opener is None:
            return {"status": "off", "public": None, "ipv6": None, "port": None, "message": "Away from home off"}
        return {**self.opener.reach.to_json(), "port": self.away_port, "tailnet": tailnet_addresses()}

    def info(self, away: bool = False) -> dict:
        out = {
            "id": self.pairings.player_id(),
            "name": self.name,
            "kind": self.kind,
            "cert_sha256": self.cert_sha256,
            "away": self.away(),
            "formats": self.transcoder.formats,
            **({"room": {"port": self.room_port}} if self.room_port else {}),
        }
        if self.received_dir and not away:  # albums are sent at home only
            out["receive"] = {"free": self.free()}
        if self.remote and not away:  # the phone's remote, at home only (remote.py)
            out["remote"] = True
        return out

    # -- receiving albums (docs/receive-albums.md)

    def free(self) -> int:
        """Bytes an album may still take on the SD card: what's free less RESERVE."""
        p = self.received_dir or "."
        while not os.path.isdir(p) and os.path.dirname(p) != p:  # received_dir is made with the first file
            p = os.path.dirname(p)
        try:
            return max(0, shutil.disk_usage(p).free - RESERVE)
        except OSError:
            return 0

    def album_dir(self, album: str) -> str:
        """Where a received album is (or goes); Refused when the deck doesn't take albums or the name isn't safe."""
        if not self.received_dir:
            raise Refused(404, "this deck doesn't take albums")
        return self.inside(os.path.join(self.received_dir, *names(album, album=True)))

    def inside(self, path: str) -> str:
        """`path`, if it stays inside received_dir once links are followed."""
        top = os.path.realpath(self.received_dir)
        if not os.path.realpath(path).startswith(top + os.sep):
            raise Refused(400, "that path leaves the deck's received folder")
        return path

    def received_files(self, album: str) -> dict[str, int]:
        """What the deck has of a received album: path inside it -> size (half-received .part files left out)."""
        base, out = self.album_dir(album), {}
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for f in filenames:
                if f.endswith(".part") or (f.startswith(".") and f != LABELS):
                    continue
                full = os.path.join(dirpath, f)
                try:
                    out[_shown(os.path.relpath(full, base).replace(os.sep, "/"))] = os.path.getsize(full)
                except OSError:
                    continue
        return out

    def reread(self, album: str = "") -> int:
        """Read the library again (only what changed is read: the scan's cache), so a received album is offered and
        on the knob player (which watches received_dir too), and have MPD read it. The number of albums offered."""
        with self._reread:
            lib = Library.scan(self.lib.root, self.lib.cache_path, received=self.received_dir)
            self.replace_library(lib)
            if self.on_library:
                self.on_library(lib)
        if self.mpd is not None:
            # the whole received folder, not the album's path: when "received" isn't in MPD's database yet (it was
            # empty), MPD looks for the album's folders at its top and fails (seen with MPD 0.24)
            uri = self.mpd.get("received_uri", "received")
            threading.Thread(target=mpd_update, args=(self.mpd, uri), daemon=True, name="mpd-update").start()
        return len(self.offer)

    def delete_album(self, album: str) -> None:
        base = self.album_dir(album)
        if os.path.islink(base) or not os.path.isdir(base):
            raise Refused(404, "that isn't an album sent to this deck")
        shutil.rmtree(base)
        with contextlib.suppress(OSError):
            os.rmdir(os.path.dirname(base))  # the artist's folder, if that was their last album
        self.say(f"phone: deleted the received album {album}")

    def new_code(self) -> str:
        self.code, self.wrong = f"{secrets.randbelow(10**6):06d}", 0
        try:  # for the deck's screen; only this user may read it
            os.makedirs(os.path.dirname(self.code_file) or ".", exist_ok=True)
            tmp = f"{self.code_file}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"{self.code} {os.getpid()}\n")
            os.replace(tmp, self.code_file)
        except OSError:
            pass
        return self.code

    def wait(self) -> int:
        """Seconds before a code is taken again after too many wrong ones; 0 when pairing is open."""
        return max(0, int(self.closed_until - time.monotonic() + 0.999))

    def pair(self, code: str, device: str) -> dict | None:
        code = "".join(ch for ch in code if ch in "0123456789")  # not isdigit(): "²" isn't one to compare
        with self._lock:
            if self.wait():  # guessing slowed: not even the right code, for now
                return None
            if not secrets.compare_digest(code, self.code):
                self.wrong += 1
                if self.wrong >= WRONG_CODES:
                    secs = min(WAIT_MOST, WAIT_AFTER_WRONG << self.waits)
                    self.waits += 1
                    self.closed_until = time.monotonic() + secs
                    self.new_code()
                    self.say(
                        f"phone: {WRONG_CODES} wrong codes; no pairing for {secs} s, then the new code is {self.code}"
                    )
                return None
            self.waits = 0
            token = self.pairings.add(device)
            self.new_code()  # each code pairs one phone
        self.say(f"phone: paired {device}; the code for the next phone is {self.code}")
        return {"token": token, **self.info()}

    def device(self, auth: str) -> str | None:
        return self.pairings.device_for(auth[7:].strip() if auth.lower().startswith("bearer ") else "")

    def token(self, auth: str) -> str:
        return auth[7:].strip() if auth.lower().startswith("bearer ") else ""

    def replace_library(self, lib: Library) -> None:
        """The library read again (a drive plugged in, albums added): what's offered from the next request on."""
        self.lib, self.offer = lib, offer(lib)
        self._songs = None

    def song(self, dir: str, path: str) -> str | None:
        """The library's path of a song the phone names as an album's `dir` and a file's `path` (as /phone/albums
        offers them), or None when it isn't offered."""
        songs = getattr(self, "_songs", None)
        if songs is None:
            songs = {}
            for aid, (a, files) in self.offer.items():
                j = album_json(aid, a, files)
                top = "" if a.dir == "." else _shown(a.dir) + "/"
                tracks = {_shown(t.path): t.path for t in a.tracks}
                for f in files:
                    if t := tracks.get(top + f.path):
                        songs[f"{j['dir']}/{f.path}"] = t
            self._songs = songs
        return songs.get(f"{dir}/{path}")

    def add_plays(self, device: str, plays: list) -> int:
        if self.plays is None:
            return 0
        got = []
        for p in plays:
            if isinstance(p, dict) and (t := self.song(str(p.get("dir", "")), str(p.get("path", "")))):
                try:
                    got.append((t, int(p.get("at", 0))))
                except (TypeError, ValueError):
                    continue
        return self.plays.add(device, got)

    def file(self, aid: str, path: str) -> Offered | None:
        a = self.offer.get(aid)
        return next((f for f in a[1] if f.path == path), None) if a else None

    def start(self) -> None:
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="phone").start()
        if self.away_httpd:
            threading.Thread(target=self.away_httpd.serve_forever, daemon=True, name="phone-away").start()
            threading.Thread(target=self._keep_open, daemon=True, name="router").start()
        if self.advertise:
            self._register()

    def _keep_open(self) -> None:
        """Ask the router for the port now and every half lease; say so whenever the outcome changes (a new home
        address from the provider, UPnP switched on or off)."""
        last = None
        while True:
            reach = self.opener.check()
            if (reach.status, reach.public) != last:
                last = (reach.status, reach.public)
                self.say(f"away from home: {reach.message}")
            if self._stop.wait(LEASE / 2):
                return

    def _register(self) -> None:
        # kind=deck: the phone tells a deck from desktop flacmn by it, since the name is the machine's own
        txt = [f"id={self.pairings.player_id()}", f"name={self.name}", f"kind={self.kind}"]
        if shutil.which("avahi-publish-service"):
            cmd = ["avahi-publish-service", self.name, SERVICE, str(self.port), *txt]
        elif shutil.which("dns-sd"):
            cmd = ["dns-sd", "-R", self.name, SERVICE, "local", str(self.port), *txt]
        elif self._zeroconf(txt):
            return
        else:
            self.say(
                "phone: Bonjour isn't available here (on the Pi: sudo apt install avahi-utils; elsewhere: "
                "pip install zeroconf); type the address into the phone instead"
            )
            return
        try:
            self._bonjour = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.say(f"phone: Bonjour didn't start ({e}); type the address into the phone instead")

    def _zeroconf(self, txt: list[str]) -> bool:
        """Bonjour through python-zeroconf (the `server` extra), where neither avahi nor dns-sd is: Windows without
        Apple's Bonjour, a Linux box without avahi-utils."""
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            return False
        try:
            addrs = [socket.inet_aton(ip) for ip in lan_addresses()]
            props = dict(t.split("=", 1) for t in txt)
            info = ServiceInfo(
                f"{SERVICE}.local.",
                f"{self.name}.{SERVICE}.local.",
                port=self.port,
                properties=props,
                addresses=addrs or None,
                server=f"{socket.gethostname().split('.')[0]}.local.",
            )
            zc = Zeroconf()
            zc.register_service(info, allow_name_change=True)
            self._zc = (zc, info)
            return True
        except Exception as e:  # noqa: BLE001 (a network without multicast, a name clash)
            self.say(f"phone: Bonjour didn't start ({e}); type the address into the phone instead")
            return True

    def stop(self) -> None:
        self._stop.set()
        if getattr(self, "_zc", None):
            zc, info = self._zc
            try:
                zc.unregister_service(info)
                zc.close()
            except Exception:  # shutting down: the record or the socket may already be gone, and nothing can be done
                pass
            self._zc = None
        with contextlib.suppress(OSError):
            os.remove(self.code_file)
        if self._bonjour:
            self._bonjour.terminate()
            self._bonjour = None
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.away_httpd:
            self.away_httpd.shutdown()
            self.away_httpd.server_close()
            self.opener.close()


def accepts_gzip(header: str) -> bool:
    """Accept-Encoding names gzip (or *) without q=0."""
    for part in header.split(","):
        name, _, params = part.strip().partition(";")
        if name.strip().lower() in ("gzip", "*"):
            q = re.search(r"q\s*=\s*([0-9.]+)", params)
            try:
                return not q or float(q.group(1)) > 0
            except ValueError:
                return False
    return False


def parse_range(header: str | None, size: int) -> tuple[int, int] | None | bool:
    """(start, end) inclusive for "bytes=a-b", "bytes=a-" or "bytes=-n"; None without a usable Range header (the
    whole file); False when it can't be satisfied (416)."""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    a, _, b = header[6:].strip().partition("-")
    try:
        if not a:
            n = int(b)
            return (max(0, size - n), size - 1) if n > 0 and size else False
        start, end = int(a), (int(b) if b else size - 1)
    except ValueError:
        return None
    if start >= size or end < start:
        return False
    return start, min(end, size - 1)


def handler(srv: PhoneServer, away: bool):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # keep-alive, which AVPlayer and ExoPlayer expect

        def log_message(self, *a):
            pass

        def setup(self):
            self.timeout = srv.idle  # a phone gone without closing doesn't hold a thread
            super().setup()

        def body(self) -> bytes | None:
            """The request's body, by its length or chunked (older phones send chunked bodies);
            None when it's too big or its length makes no sense."""
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                out = b""
                while True:
                    try:
                        n = int(self.rfile.readline(100).split(b";")[0].strip(), 16)
                    except ValueError:
                        return None
                    if n < 0 or len(out) + n > MAX_BODY:
                        return None
                    if n == 0:
                        while self.rfile.readline(1000).strip():  # trailers, then the blank line
                            pass
                        return out
                    out += self.rfile.read(n)
                    self.rfile.readline(10)  # the chunk's CRLF
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            return self.rfile.read(n) if 0 <= n <= MAX_BODY else None

        def reply(self, code: int, body: bytes = b"", ctype: str = "application/json", extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, code: int, obj) -> None:
            self.reply(code, json.dumps(obj).encode())

        def authorised(self) -> bool:
            if srv.device(self.headers.get("Authorization", "")):
                return True
            self.json(401, {"detail": "pair this phone first"})
            return False

        def allowed(self) -> bool:
            """The home port answers the home network only, even if someone forwards it on the router."""
            if away or on_home_network(self.client_address[0]):
                return True
            self.json(403, {"detail": "this port is for the home network"})
            return False

        def do_POST(self):
            raw = self.body()  # read first, even to refuse: left unread, it was
            if raw is None:  # taken for the next request on the connection
                self.close_connection = True  # what's left of it can't be told from a request
                return self.json(413, {"detail": "that request is too big"})
            if not self.allowed():
                return
            url = urllib.parse.urlparse(self.path)
            if url.path == "/phone/plays":  # at home and away (phonesync.py)
                return self.post_plays(raw)
            if away:
                return self.json(403, {"detail": "pairing works on the home network only"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self.json(400, {"detail": "not JSON"})
            route = self.POST.get(url.path)
            if route is None or not (isinstance(body, dict) or url.path == "/phone/remote"):
                return self.json(404, {"detail": "not found"})
            route(self, url, body if isinstance(body, dict) else None)

        def post_plays(self, raw: bytes):
            if not self.authorised():
                return
            try:
                plays = json.loads(raw or b"{}").get("plays") or []
            except (ValueError, AttributeError):
                return self.json(400, {"detail": "not JSON"})
            dev = srv.device(self.headers.get("Authorization", "")) or "A phone"
            return self.json(200, {"added": srv.add_plays(dev, plays if isinstance(plays, list) else [])})

        def post_remote(self, url, body: dict | None):
            return self.remote(body)

        def post_receive_done(self, url, body: dict):
            return self.receive(url, "DONE", body)

        def post_colours(self, url, body: dict):  # colours chosen on desktop flacmn
            if not self.authorised():
                return
            n = srv.chosen.put(body.get("colours"))
            srv.say(f"phone: {n} album colours from the computer")
            return self.json(200, {"ok": True, "colours": n})

        def post_pair(self, url, body: dict):
            ok = srv.pair(str(body.get("code", "")), str(body.get("device") or "A phone")[:80])
            if ok:
                return self.json(200, ok)
            if wait := srv.wait():
                return self.reply(
                    429,
                    json.dumps(
                        {"detail": f"too many wrong codes: try again in {wait} s, with the new code the player shows"}
                    ).encode(),
                    extra={"Retry-After": str(wait)},
                )
            return self.json(401, {"detail": "wrong pairing code"})

        def remote(self, body: dict | None = None):
            """GET or POST /phone/remote: the deck's player, from the phone (remote.py). Home port only."""
            if not self.authorised():
                return
            if away:
                return self.json(403, {"detail": "remote works on the home network only"})
            if srv.remote is None:
                return self.json(404, {"detail": "this Deck has no player to control"})
            from .remote import RemoteError

            try:
                return self.json(200, srv.remote.state() if self.command == "GET" else srv.remote.do(body or {}))
            except RemoteError as e:
                return self.json(e.status, {"detail": e.detail})

        def do_HEAD(self):
            self.do_GET()

        # -- receiving albums (docs/receive-albums.md)

        def parse_request(self):
            self.expect = False  # the sender waits for "100 Continue" before the body
            return super().parse_request()

        def handle_expect_100(self):
            self.expect = True  # sent only once the file is taken (go_on), so a refused
            return True  # one's body is never sent

        def go_on(self):
            if self.expect:
                self.expect = False
                self.send_response_only(100)
                self.end_headers()

        def fail(self, e: Refused):
            self.json(e.status, {"error": e.error, "detail": e.error, **e.more})

        def answer_unread(self, status: int, obj: dict, drain: bool = True):
            """Answer a PUT or DELETE without taking its body: a small one is read and dropped (the connection goes
            on); otherwise the connection is closed after the answer, reading what's still coming for LINGER seconds
            first so the sender sees the answer rather than a reset."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            chunked = "chunked" in self.headers.get("Transfer-Encoding", "").lower()
            if drain and not self.expect and not chunked and 0 <= n <= SMALL_BODY:
                self.rfile.read(n)
                return self.json(status, obj)
            self.close_connection = True
            self.reply(status, json.dumps(obj).encode(), extra={"Connection": "close"})
            try:
                self.connection.shutdown(socket.SHUT_WR)
                end = time.monotonic() + LINGER
                self.connection.settimeout(0.5)
                while time.monotonic() < end and self.connection.recv(RECV_CHUNK):
                    pass
            except OSError:
                pass

        def do_PUT(self):
            url = urllib.parse.urlparse(self.path)
            route = self.PUT.get(url.path)
            if route is None:
                return self.answer_unread(404, {"detail": "not found"})
            route(self, url)

        def put_playlists(self, url):
            raw = self.body()
            if raw is None:
                self.close_connection = True
                return self.json(413, {"detail": "that request is too big"})
            if not self.allowed() or not self.authorised():
                return
            try:
                theirs = json.loads(raw or b"{}").get("playlists") or []
            except (ValueError, AttributeError):
                return self.json(400, {"detail": "not JSON"})
            return self.json(200, {"playlists": srv.playlists.merge(theirs if isinstance(theirs, list) else [])})

        def put_receive(self, url):
            self.receive(url, "PUT")

        def do_DELETE(self):
            url = urllib.parse.urlparse(self.path)
            route = self.DELETE.get(url.path)
            if route is None:
                return self.answer_unread(404, {"detail": "not found"})
            route(self, url)

        def delete_phone(self, url):  # unpair a lost phone, or this one (at home and away)
            if not self.allowed() or not self.authorised():
                return
            tok = srv.token(self.headers.get("Authorization", ""))
            pid = (
                urllib.parse.parse_qs(url.query).get("id", [""])[0]
                if url.path == "/phone/phones"
                else srv.pairings.phone_id(tok) or ""
            )
            if not srv.pairings.remove(pid):
                return self.json(404, {"detail": "no phone paired by that id"})
            srv.say(f"phone: unpaired a phone ({pid})")
            return self.json(200, {"ok": True})

        def delete_receive(self, url):
            self.receive(url, "DELETE")

        def receive(self, url, what: str, body: dict | None = None):
            """PUT a file, GET what's there, DONE (POST .../done) or DELETE an album. Errors as {"error"} (and
            "detail", the other endpoints' word)."""
            unread = what in ("PUT", "DELETE")
            try:
                if not away and not on_home_network(self.client_address[0]):
                    raise Refused(403, "this port is for the home network")
                if away:
                    raise Refused(403, "sending works on the home network only")
                if not srv.device(self.headers.get("Authorization", "")):
                    raise Refused(401, "pair first")
                q = urllib.parse.parse_qs(url.query)
                album = str((body or {}).get("album") or "") if what == "DONE" else q.get("album", [""])[0]
                base = srv.album_dir(album)
                if what == "GET":
                    return self.json(200, {"files": srv.received_files(album)})
                if what == "DONE":
                    if not os.path.isdir(base):
                        raise Refused(404, "nothing was received for that album")
                    n = srv.reread(album)
                    srv.say(f"phone: received {album}; {n} albums")
                    return self.json(200, {"ok": True, "albums": n})
                if what == "DELETE":
                    srv.delete_album(album)
                    srv.reread()
                    return self.answer_unread(200, {"ok": True})
                return self.put(base, q.get("path", [""])[0])
            except Refused as e:
                if unread:
                    return self.answer_unread(e.status, {"error": e.error, "detail": e.error, **e.more})
                return self.fail(e)

        def put(self, base: str, path: str):
            parts = names(path)
            target = srv.inside(os.path.join(base, *parts))
            name = parts[-1]
            if name != LABELS and os.path.splitext(name)[1].lower() not in RECEIVE_EXT:
                raise Refused(415, "the deck takes audio, images, cue, log, txt and pdf files only")
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                raise Refused(400, "send the file with a Content-Length, not chunked")
            try:
                n = int(self.headers["Content-Length"])
            except (KeyError, TypeError, ValueError):
                n = -1
            if n < 0:
                raise Refused(400, "Content-Length is required")
            with srv._lock:
                if target in srv._receiving:
                    raise Refused(409, "that file is being received already")
                srv._receiving.add(target)
            try:
                if os.path.isdir(target):
                    raise Refused(409, "there's a folder of that name")
                if os.path.exists(target):
                    if os.path.getsize(target) == n:
                        return self.answer_unread(200, {"have": True})
                    raise Refused(409, "a different file has that name: delete the album first")
                if n > (free := srv.free()):
                    raise Refused(507, f"SD card full: {free / 1e9:.1f} GB free", free=free)
                try:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                except OSError:
                    raise Refused(409, "a file is in the way of that folder")
                srv.inside(target)  # again, now the folders are there
                self.go_on()
                return self.write(target, n)
            finally:
                with srv._lock:
                    srv._receiving.discard(target)

        def write(self, target: str, n: int):
            """The body to `target`.part a chunk at a time, then renamed into place (never over a file)."""
            part, left = target + ".part", n
            try:
                with open(part, "wb") as f:
                    while left:
                        try:
                            chunk = self.rfile.read(min(RECV_CHUNK, left))
                        except OSError:  # silent for IDLE seconds, or gone
                            chunk = b""
                        if not chunk:
                            self.close_connection = True
                            srv.say(f"phone: {target} was cut off {n - left} bytes in; not kept")
                            return
                        f.write(chunk)
                        left -= len(chunk)
                    f.flush()
                    os.fsync(f.fileno())  # on the SD card before it's called received
                try:
                    os.link(part, target)  # fails if the file is there: nothing is written over
                except FileExistsError:
                    return self.fail(Refused(409, "the file arrived from elsewhere meanwhile"))
                except OSError:  # a file system without hard links
                    if os.path.exists(target):
                        return self.fail(Refused(409, "the file arrived from elsewhere meanwhile"))
                    os.rename(part, target)
                os.chmod(target, 0o644)  # MPD (its own user) reads it
            except OSError as e:  # the card full after all, or failing
                err = {"error": f"the deck couldn't write the file: {e.strerror}", "free": srv.free()}
                if left:  # the rest of the body is still coming
                    return self.answer_unread(507, err, drain=False)
                return self.json(507, err)
            finally:
                with contextlib.suppress(OSError):
                    os.remove(part)
            self.json(201, {"ok": True})

        def do_GET(self):
            if not self.allowed():
                return
            url = urllib.parse.urlparse(self.path)
            route = self.GET.get(url.path)
            if route is None:
                return self.json(404, {"detail": "not found"})
            route(self, url)

        def get_info(self, url):
            if self.authorised():
                self.json(200, srv.info(away))

        def get_receive(self, url):
            return self.receive(url, "GET")

        def get_phones(self, url):  # the phones paired, for Remove (a lost phone)
            if self.authorised():
                mine = srv.pairings.phone_id(srv.token(self.headers.get("Authorization", "")))
                self.json(200, {"phones": [{**p, "you": p["id"] == mine} for p in srv.pairings.phones()]})

        def get_playlists(self, url):
            if self.authorised():
                self.json(200, {"playlists": srv.playlists.all()})

        def get_remote(self, url):
            return self.remote()

        def get_albums(self, url):
            if self.authorised():
                body = json.dumps(
                    {"albums": [album_json(i, a, fs, srv.chosen.colour(a)) for i, (a, fs) in srv.offer.items()]}
                ).encode()
                if len(body) > GZIP_OVER and accepts_gzip(self.headers.get("Accept-Encoding", "")):
                    import gzip

                    self.reply(
                        200, gzip.compress(body, 6), extra={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
                    )
                else:
                    self.reply(200, body, extra={"Vary": "Accept-Encoding"})

        def get_file(self, url):
            if not self.authorised():
                return
            q = urllib.parse.parse_qs(url.query)
            f = srv.file(q.get("album", [""])[0], q.get("path", [""])[0])
            if f is None:
                return self.json(404, {"detail": "not on offer"})
            fmt = q.get("format", [""])[0]
            timing = {"start": time.monotonic()}
            if not fmt:
                self.send_file(f, timing=timing)
                return self.say_timing(f, fmt, timing)
            if fmt not in srv.transcoder.formats:
                return self.json(400, {"detail": f"{fmt} not supported"})
            files = srv.offer.get(q["album"][0], (None, []))[1]  # (the library may have been read again)
            after = files[files.index(f) + 1 :] if f in files else []
            after = [x for x in after if not IMAGE.search(x.path)][:AHEAD]
            if fmt in LIVE and self.command == "GET" and not self.headers.get("Range"):
                return self.send_live(f, fmt, after, timing)
            try:
                copy = srv.transcoder.get(f, fmt, alive=self.waiting, timing=timing)
            except Gone:
                self.close_connection = True  # the phone has gone on to another song
                timing["gone"] = True
                return self.say_timing(f, fmt, timing)
            except OSError as e:
                srv.say(f"phone: couldn't make {fmt} of {f.full}: {e}")
                return self.json(500, {"detail": "conversion failed"})
            # the next songs start converting while this one is sent (on another core), not after
            srv.transcoder.ahead(after, fmt)
            self.send_file(f, copy, timing=timing)
            return self.say_timing(f, fmt, timing)

        def waiting(self) -> bool:
            """The phone is still waiting for the answer: its side of the connection isn't closed. (It sends nothing
            while it waits, so anything to read is the connection closing.)"""
            try:
                if not select.select([self.connection], [], [], 0)[0]:
                    return True
                if not away:  # an empty read is the phone closing it
                    return socket.socket.recv(self.connection, 1, socket.MSG_PEEK | socket.MSG_DONTWAIT) != b""
                # Under TLS the phone closing sends close_notify first, which is bytes to read (and under TLS 1.3
                # looks like any other record), so it's read through TLS: empty once the phone has said it's closing.
                self.connection.setblocking(False)
                try:
                    if self.connection.recv(1) == b"":
                        return False
                    self.close_connection = True  # a byte of something it shouldn't have sent: last answer
                    return True
                except ssl.SSLWantReadError:
                    return True  # part of a record
                finally:
                    self.connection.settimeout(self.timeout)
            except BlockingIOError:
                return True
            except (OSError, ValueError):
                return False

        def send_live(self, f: Offered, fmt: str, after: list[Offered], timing: dict) -> None:
            """A LIVE copy, chunked, as ffmpeg makes it (or the kept copy, whole, with its length). Cut off without
            the last chunk if ffmpeg fails part way, so the phone knows the copy is incomplete."""
            try:
                got = srv.transcoder.live(f, fmt, alive=self.waiting, timing=timing)
            except Gone:
                self.close_connection = True
                timing["gone"] = True
                return self.say_timing(f, fmt, timing)
            except OSError as e:
                srv.say(f"phone: couldn't make {fmt} of {f.full}: {e}")
                return self.json(500, {"detail": "conversion failed"})
            srv.transcoder.ahead(after, fmt)  # the next songs on another core, at low priority
            if isinstance(got, str):
                return self.send_file(f, got, timing=timing) or self.say_timing(f, fmt, timing)
            timing.update(live=True, size=0, range="", sent=0, whole=False)
            t = time.monotonic()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "audio/flac" if fmt == "cd" else "audio/aac")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for data in got.chunks(self.waiting):
                    if "first" not in timing:
                        timing["first"] = time.monotonic() - t
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    timing["sent"] += len(data)
                self.wfile.write(b"0\r\n\r\n")
                timing["whole"] = True
            except (OSError, Gone) as e:  # the phone moved on, or ffmpeg failed: cut off
                if isinstance(e, OSError) and e.args and str(e.args[0]).startswith("ffmpeg"):
                    srv.say(f"phone: couldn't make {fmt} of {f.full}: {e}")
                self.close_connection = True
            finally:
                srv.transcoder.leave(got)
                timing["send"] = time.monotonic() - t
                timing["size"] = timing["sent"]
                timing["convert"] = got.convert if got.done else timing.get("convert", 0)
            self.say_timing(f, fmt, timing)

        def say_timing(self, f: Offered, fmt: str, t: dict) -> None:
            """One line per song asked for, to find where the time goes while streaming is slow: waiting for ffmpeg,
            converting, sending (and how fast), and whether the phone hung up first."""
            if not srv.timing:
                return
            parts = [f"phone: {'away' if away else 'home'} {self.command} {f.path} {fmt or 'original'}"]
            if t.get("live"):
                parts.append(
                    f"sent as made ({'joined, ' if t.get('joined') else ''}slot {t.get('slot', 0):.1f} s, "
                    f"first bytes {t.get('first', 0):.1f} s, convert {t.get('convert', 0):.1f} s)"
                )
            elif "slot" in t:
                parts.append(f"slot {t['slot']:.1f} s, convert {t.get('convert', 0):.1f} s")
            elif fmt:
                parts.append("kept copy")
            if t.get("gone"):
                parts.append("phone moved on before it was sent")
            elif "sent" in t:
                mb, secs = t["sent"] / 1e6, t["send"]
                parts.append(
                    f"{t['range']}{mb:.1f} of {t['size'] / 1e6:.1f} MB in {secs:.1f} s "
                    f"({mb / secs if secs > 0 else 0:.1f} MB/s)"
                )
                parts.append("whole" if t["whole"] else "phone closed it early")
            parts.append(f"total {time.monotonic() - t['start']:.1f} s")
            srv.say(", ".join(parts))

        def send_file(self, f: Offered, copy: str | None = None, timing: dict | None = None):
            """The listed file, or `copy`, a smaller copy of it made for the phone."""
            timing = {} if timing is None else timing
            try:
                fh = open(copy or f.full, "rb")
            except OSError:
                return self.json(404, {"detail": "the file is gone"})
            with fh:
                size = os.fstat(fh.fileno()).st_size
                if copy is None and size != f.size:
                    return self.json(404, {"detail": "file changed since start: restart the Deck"})
                mtime = os.fstat(fh.fileno()).st_mtime_ns
                marks = {"ETag": f'"{size}-{mtime}"', "Last-Modified": email.utils.formatdate(mtime / 1e9, usegmt=True)}
                header = self.headers.get("Range")
                if_range = self.headers.get("If-Range")  # the phone's part is of another version: all of it
                if if_range and if_range not in marks.values():
                    header = None
                rng = parse_range(header, size)
                if rng is False:
                    return self.reply(416, extra={"Content-Range": f"bytes */{size}", **marks})
                start, end = rng or (0, size - 1)
                name = (copy or f.path).lower()
                ctype = (
                    "audio/flac"
                    if name.endswith(".flac")
                    else "audio/mp4"
                    if copy and name.endswith(".m4a")
                    else "audio/aac"
                    if copy and name.endswith(".aac")
                    else "application/octet-stream"
                )
                self.send_response(206 if rng else 200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                for k, v in marks.items():
                    self.send_header(k, v)
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                fh.seek(start)
                left = end - start + 1
                t = time.monotonic()
                timing.update(size=size, range=f"from {start / 1e6:.1f} MB, " if start else "", sent=0, whole=False)
                try:
                    if not away:  # the kernel copies it: no trip through Python (sendfile)
                        while left > 0 and (n := self.connection.sendfile(fh, fh.tell(), min(SLICE, left))):
                            left -= n
                            timing["sent"] += n
                    while left > 0 and (chunk := fh.read(min(CHUNK, left))):  # TLS
                        self.wfile.write(chunk)
                        left -= len(chunk)
                        timing["sent"] += len(chunk)
                    timing["whole"] = left == 0
                except OSError:  # the phone seeked or stopped: normal while streaming (over
                    self.close_connection = True  # TLS an SSLError; a TimeoutError if it went silent)
                finally:
                    timing["send"] = time.monotonic() - t
                    if not away:
                        timing["sent"] = fh.tell() - start  # sendfile moves it by what went, even when cut off

    # path -> method, for each verb
    H.GET = {
        "/phone/info": H.get_info,
        "/phone/receive": H.get_receive,
        "/phone/phones": H.get_phones,
        "/phone/playlists": H.get_playlists,
        "/phone/remote": H.get_remote,
        "/phone/albums": H.get_albums,
        "/phone/file": H.get_file,
    }
    H.POST = {
        "/phone/remote": H.post_remote,
        "/phone/receive/done": H.post_receive_done,
        "/phone/colours": H.post_colours,
        "/phone/pair": H.post_pair,
    }
    H.PUT = {"/phone/playlists": H.put_playlists, "/phone/receive": H.put_receive}
    H.DELETE = {"/phone/phones": H.delete_phone, "/phone/pair": H.delete_phone, "/phone/receive": H.delete_receive}
    return H


def main(argv=None):
    ap = argparse.ArgumentParser(prog="piplayer.phone", description="Stream the library to flacmn on the phone.")
    ap.add_argument("--music", help="music folder (overrides music_dir)")
    ap.add_argument("--config")
    ap.add_argument("--port", type=int, help="port to listen on (default 8780, from [phone] port)")
    ap.add_argument("--rescan", action="store_true", help="ignore the library cache and read every album again")
    ap.add_argument(
        "--check", action="store_true", help="say whether phones can reach this player away from home, then quit"
    )
    ap.add_argument(
        "--server",
        action="store_true",
        help="run as a streaming server on an always-on computer, not a "
        'deck (no MPD or room tuning; kind = "server" in the config)',
    )
    ap.add_argument("--phones", action="store_true", help="list the paired phones, then quit")
    ap.add_argument("--unpair", metavar="ID", help="unpair a phone (a lost one) by the id --phones shows, then quit")
    a = ap.parse_args(argv)
    cfg = config.load(a.config)
    ph = cfg["phone"]
    server = a.server or cfg.get("kind") == "server"
    if a.phones or a.unpair:
        pairings = Pairings(ph["pairings"])
        if a.unpair:
            print("Unpaired." if pairings.remove(a.unpair) else f"No phone paired with the id {a.unpair}.")
            return
        for p in pairings.phones():
            when = time.strftime("%Y-%m-%d", time.localtime(p["paired"])) if p.get("paired") else "?"
            print(f"{p['id']}  {p['device']}  (paired {when})")
        return
    if a.check:
        op = Opener(
            ph["away_port"], (lan_addresses() or [None])[0], ph["away_address"], public_port=ph["away_public_port"]
        )
        r = op.check()
        op.close()
        print(r.message)
        if r.ipv6:
            print(
                f"This player also has an IPv6 address ({r.ipv6}); phones on IPv6 networks may reach it there "
                f"if your router lets them."
            )
        return
    root = os.path.abspath(os.path.expanduser(a.music or cfg["music_dir"]))
    if server and not a.music and cfg["music_dir"] == config.DEFAULTS["music_dir"] and not os.path.isdir(root):
        root = os.path.abspath(os.path.expanduser("~/Music"))  # a computer's usual music folder
    received = os.path.abspath(os.path.expanduser(cfg["received_dir"]))  # albums sent to the deck
    if not os.path.isdir(root):
        print(f"piplayer.phone: no music folder at {root} yet; albums sent to the deck are offered", flush=True)
    cache = os.path.join(os.path.expanduser(cfg["cache_dir"]), "library.json")
    if a.rescan and os.path.exists(cache):
        os.remove(cache)
    print(f"piplayer.phone: reading {root} and {received}", flush=True)
    watch = DriveWatch(root, cache, received=received)  # looks now, so a drive mounted during the scan is noticed
    lib = Library.scan(root, cache, received=received)
    verifier = Verifier(os.path.join(os.path.dirname(cache), "verify.json"))
    verifier.start(lib, lib.sigs)  # "verified" for the phone
    say = lambda s: print(s, flush=True)  # noqa: E731
    away = ph["away"]
    name = cfg.get("name")
    if server and (not name or name == config.DEFAULTS["name"]):
        name = computer_name()  # a server shows by the computer's own name
    srv = PhoneServer(
        lib,
        Pairings(ph["pairings"]),
        a.port or ph["port"],
        say=say,
        away_port=ph["away_port"] if away else None,
        opener=Opener(
            ph["away_port"], (lan_addresses() or [None])[0], ph["away_address"], public_port=ph["away_public_port"]
        )
        if away
        else None,
        received_dir=received,
        mpd=None if server else cfg["mpd"],
        name=name,
        room_port=int(cfg["room"]["port"]) if not server and not cfg["room"].get("pairings") else None,
        kind="server" if server else "deck",
    )
    srv.plays = PhonePlays(os.path.join(os.path.dirname(cache), "phone-plays.json"))
    srv.on_library = lambda fresh: verifier.start(fresh, fresh.sigs)
    srv.start()
    watch.start()  # the drive mounted after the service started, albums added
    addrs = ", ".join(f"{ip}:{srv.port}" for ip in lan_addresses()) or f"port {srv.port}"
    say(f'piplayer.phone: {len(srv.offer)} albums, as "{srv.name}" at {addrs}')
    say(f"piplayer.phone: on the phone: flacmn, Settings > Devices > Add a device; the code is {srv.code}")
    try:
        while True:
            time.sleep(1)
            if fresh := watch.take():
                srv.replace_library(fresh)
                verifier.start(fresh, fresh.sigs)
                say(f"piplayer.phone: the library was read again: {len(srv.offer)} albums")
    except KeyboardInterrupt:
        watch.stop()
        srv.stop()


if __name__ == "__main__":
    main()
