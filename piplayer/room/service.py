"""Room tuning, the network side: a small server on the home network that flacmn on the phone talks to while it
measures the room ("Tune your room").

    POST /room/pair    {"code", "device"} -> {"token"}         the 6-digit code shown by the player; 401 when wrong
    POST /room/session {"positions"?, "room"?, "phone"?: {"model", "source"}, "repeat"?}
                                          -> the sweep, and what to record        (all below need the Bearer token)
    POST /room/recording?kind=quiet   WAV -> {"noise_db"}       3 s of the room's quiet, first
    POST /room/play?kind=level            -> {"kind"}           the level check: a 2 s sweep (optional, before the rest)
    POST /room/recording?kind=level   WAV -> {"verdict": up|down|good, "snr_db", "peak_db", "message"}
    POST /room/play                       -> {"position", "of", "repeat"?} plays the sweep for the next position, and
                                                                answers when it (and the room's echo) has ended; with
                                                                "repeat" in the session the first spot comes twice
    POST /room/recording?kind=sweep   WAV -> {"position", "snr_db", "repeat"?}   or 422 when the room is too loud, or
                                                                the first spot's two sweeps differ (it starts again)
    GET  /room/result                     -> the curves and the proposed cuts (from 3 positions on), "low_hz" (no cut
                                             below: where this phone stops hearing the bass), "measured_after", and
                                             the room report
    POST /room/play?kind=after            -> {"kind", "filters"}  the sweep through the proposed cuts, at the seat
    POST /room/recording?kind=after   WAV -> {"flatness": {"before", "after"}}   the seat measured with the cuts
    POST /room/ab/start                   -> {"sides": ["A", "B"]}   a blind A/B (the cuts applied first): which side
    POST /room/ab/play {"side"}           -> {"side"}                has the cuts is kept here until one is picked
    POST /room/ab/pick {"side"}           -> {"picked", "corrected", "kept", "message"}   on only if it was the cuts
    GET  /room/report                     -> the room report alone: decay, echoes, size, dips, tips (report.py)
    POST /room/apply                      -> {"applied", "path", "message"}   writes the CamillaDSP config, switches it on
    POST /room/off                        -> {"applied": false, "message"}
    GET  /room/current                    -> the correction the deck keeps: {"saved", "on", "measured", "filters",
                                             "result"} (the result as /room/result gave it when it was applied; null
                                             for a correction applied before the deck kept it, with its cuts only)
    POST /room/on                         -> {"applied", "message"}   the kept correction switched on again
    POST /room/remove                     -> {"saved": false, "message"}   off, and the kept correction forgotten
  simulated only (no speaker, no phone):
    GET  /room/sim/recording?kind=quiet|sweep -> WAV            what a phone would have recorded in a simulated room

Recordings are WAV, mono, 48 kHz, 16- or 24-bit PCM; the phone starts recording just before it calls /room/play and
stops when the call returns. Errors are {"detail": "..."}, as flacmn library's phone link sends them.

It's found over Bonjour as _flacmn-player._tcp with TXT id (this player's, kept) and name. A wrong code five times
over makes a new one. Only a hash of each phone's token is kept on disk. Each paired phone has its own session.

    python -m piplayer.room.service --simulated       a simulated room, so the whole exchange can be tried on a Mac

On the deck (not simulated), the audio path is chain.py's: the sweep pauses MPD and frees the DAC (MPD's outputs
off, CamillaDSP stopped) and plays straight to it at no more than the knob's volume; apply checks the config with
`camilladsp --check` and switches MPD to the loopback and CamillaDSP; off puts MPD straight back on the DAC.
Run by deploy/piplayer-room.service.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections.abc import Callable

import numpy as np

from .. import config
from . import camilla, measure, wav
from .chain import Chain, ChainError, Mpd
from .chain import device as alsa_device
from .fit import Fit, biquad_response, cascade_db, fit, flatness, low_limit
from .report import room_report
from .sim import SimRoom

SERVICE = "_flacmn-player._tcp.local."
WRONG_CODES = 5
MIN_POSITIONS = 3
MAX_BODY = 32 << 20  # a 12 s recording at 48 kHz, 24-bit, is under 2 MB
QUIET_SECONDS = 3.0
LEAD = 0.3  # seconds of silence the player plays before the sweep
TAIL = 1.2  # and after it, for the room's echo
DISPLAY = measure.GRID[::2]  # 24 points an octave
LEVEL_SECONDS = 2.0  # the level check's short sweep
LEVEL_GOOD = 25.0  # dB over the quiet in the bass the level check wants (MIN_SNR_DB is the refusal)
LEVEL_PEAK = -1.0  # dBFS: a recording peaking above this may have overloaded the phone's microphone
REPEAT_LIMIT = 1.5  # dB: the first spot measured twice may differ by this much in the bass (90th pct.)


class Refused(Exception):
    def __init__(self, code: int, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


def _sentence(exc: Exception) -> str:
    s = str(exc)
    return s[:1].upper() + s[1:]


def lan_addresses() -> list:
    """This player's IPv4 addresses on its networks (not loopback)."""
    try:
        import ifaddr

        out = [
            ip.ip
            for a in ifaddr.get_adapters()
            for ip in a.ips
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254."))
        ]
    except Exception:
        out = []
    if not out:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing address
                out = [s.getsockname()[0]]
        except OSError:
            out = []
    return list(dict.fromkeys(out))


class Pairings:
    """A JSON file: this player's id (so a phone remembers it) and each paired phone's token hash."""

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

    def phones(self) -> list:
        return [
            {"device": p.get("device", "A phone"), "paired": p.get("paired", 0)} for p in self._read().get("phones", [])
        ]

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


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()  # only a hash is kept on disk


@dataclass
class Session:
    device: str
    positions: int
    sweep: measure.Sweep
    quiet: np.ndarray | None = None
    noise: float | None = None
    measured: list = field(default_factory=list)  # [measure.Measurement], one a position
    playing: int | None = None  # the position just played, waiting for its recording
    fit: Fit | None = None
    sim_recording: np.ndarray | None = None  # simulated: what the phone would have recorded
    room: dict | None = None  # the room's size if given: {"length", "width", "height"} in m
    report: dict | None = None
    phone: dict | None = None  # {"model", "source"}: which phone and microphone source measured
    repeat: bool = False  # the first spot is measured twice, to check the hold
    repeated: bool = False  # ... and the second time agreed
    kind: str = "sweep"  # what was just played: sweep, repeat, level or after
    after: measure.Measurement | None = None  # the seat measured again with the cuts in the sweep


def aplay(dev: str) -> Callable:
    """Plays the sweep with ALSA's aplay, as it is (MPD not paused): for trying the sweep alone. The deck uses
    chain.Chain.play_sweep, which frees the DAC first. "auto" is the DAC found now (plughw:, so ALSA converts)."""
    from .chain import _aplay

    def play(signal: np.ndarray, rate: int):
        _aplay(signal, rate, alsa_device(dev, plug=True))

    return play


def _through(signal: np.ndarray, filters: list, rate: int) -> np.ndarray:
    """The signal through the cuts: their biquads' response applied in the frequency domain, with a second of room
    for their tails. The same cuts CamillaDSP would apply, so a sweep played this way measures what they do."""
    if not filters:
        return np.asarray(signal, float)
    n = len(signal) + rate
    m = 1 << (n - 1).bit_length()
    f = np.fft.rfftfreq(m, 1 / rate)
    h = np.ones(len(f), complex)
    for p in filters:
        b, a = p.coeffs(rate)
        h *= biquad_response(b, a, f, rate)
    return np.fft.irfft(np.fft.rfft(signal, m) * h, m)[: len(signal)]


class RoomService:
    """The server, its pairing code and the sessions. `play(signal, rate)` plays a sweep (with its silences) and
    returns when it has ended; `apply(path)` and `off()` switch the correction on and off and return a message."""

    def __init__(
        self,
        cfg: dict,
        pairings: Pairings | None = None,
        simulated: bool = False,
        play: Callable | None = None,
        apply: Callable | None = None,
        off: Callable | None = None,
        events: Callable[[dict], None] | None = None,
        advertise: bool = True,
        host: str = "0.0.0.0",
        port: int | None = None,
        room: SimRoom | None = None,
        state: Callable[[], dict] | None = None,
        forget: Callable[[], None] | None = None,
    ):
        self.cfg = cfg
        self.pairings = pairings or Pairings(cfg["pairings"])
        self.simulated = simulated
        self.sim = room or (SimRoom(positions=int(cfg["positions"])) if simulated else None)
        self.played: list = []  # simulated: what was "played", for tests
        self.applied: list = []  # simulated: each apply's config path, None for off
        self._play = play or (self._sim_play if simulated else aplay(cfg["device"]))
        self._apply = apply or (self._sim_apply if simulated else None)  # (config path, number of cuts) -> message
        self._off = off or (self._sim_off if simulated else None)
        self._state = state or self._sim_state  # () -> {"on", "saved"}: the deck's switch, as it is now
        self._forget = forget or self._sim_forget  # the switch's saved correction forgotten
        self._sim = {"on": False, "saved": False}
        self.kept_path = os.path.expanduser(
            cfg.get("kept")
            or os.path.join(os.path.dirname(os.path.expanduser(cfg["camilladsp_config"])) or ".", "room-result.json")
        )
        self.events = events or (lambda e: None)
        self.advertise = advertise
        self.host = host
        self.port = int(cfg["port"]) if port is None else port
        self.name = (cfg.get("name") or f"Deck on {socket.gethostname().split('.')[0]}")[:60]
        self.code = ""
        self.wrong = 0
        self.sessions: dict = {}  # device -> Session
        self.ab: dict = {}  # device -> the corrected side of its blind A/B
        self._sweeps: dict = {}
        self._server: ThreadingHTTPServer | None = None
        self._zc = None
        self._lock = threading.Lock()
        self._play_lock = threading.Lock()  # one sweep at a time, whoever asks

    # ---- running ---------------------------------------------------------------------------------------------------
    def new_code(self) -> str:
        self.code, self.wrong = f"{secrets.randbelow(10**6):06d}", 0
        self.events({"event": "code", "code": self.code})
        return self.code

    def start(self) -> dict:
        with self._lock:
            if self._server is None:
                self.new_code()
                self._server = ThreadingHTTPServer((self.host, self.port), handler(self))
                self._server.daemon_threads = True
                self.port = self._server.server_address[1]
                threading.Thread(target=self._server.serve_forever, daemon=True, name="room-service").start()
                if self.advertise:
                    self._register()
        return self.status()

    def _register(self) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf

            addrs = ["127.0.0.1"] if self.host.startswith("127.") else lan_addresses()
            pid = self.pairings.player_id()
            info = ServiceInfo(
                SERVICE,
                f"{self.name.replace('.', ' ')}.{SERVICE}",
                addresses=[socket.inet_aton(a) for a in addrs],
                port=self.port,
                properties={"id": pid, "name": self.name},
                server=f"flacmn-player-{pid}.local.",
            )
            self._zc = Zeroconf()
            self._zc.register_service(info, allow_name_change=True)
        except Exception as exc:  # the phone can still be pointed at the address by hand
            self._zc = None
            self.events({"event": "error", "message": f"Bonjour failed: {exc}"})

    def stop(self) -> None:
        with self._lock:
            if self._zc is not None:
                try:
                    self._zc.unregister_all_services()
                    self._zc.close()
                except Exception:  # shutting down: the record may already be gone
                    pass
                self._zc = None
            if self._server is not None:
                self._server.shutdown()
                self._server.server_close()
                self._server = None

    def status(self) -> dict:
        """For the player's screen: the code to show, and how far each phone has got."""
        return {
            "running": self._server is not None,
            "name": self.name,
            "code": self.code,
            "port": self.port,
            "simulated": self.simulated,
            "addresses": lan_addresses(),
            "phones": self.pairings.phones(),
            "sessions": {d: {"measured": len(s.measured), "of": s.positions} for d, s in self.sessions.items()},
        }

    # ---- the simulated room ----------------------------------------------------------------------------------------
    def _sim_play(self, signal: np.ndarray, rate: int):
        self.played.append(len(signal) / rate)
        delay = float(self.cfg.get("sim_delay", 0.0))  # 0: answer at once; the real thing takes the sweep's length
        if delay:
            time.sleep(delay)

    def _sim_apply(self, path: str, n: int = 0) -> str:
        self.applied.append(path)
        self._sim.update(on=True, saved=True)
        return "Simulated: the correction would be on now."

    def _sim_off(self) -> str:
        self.applied.append(None)
        self._sim["on"] = False
        return "Simulated: the correction would be off now."

    def _sim_state(self) -> dict:
        return dict(self._sim)

    def _sim_forget(self) -> None:
        self._sim.update(on=False, saved=False)

    # ---- the steps -------------------------------------------------------------------------------------------------
    def sweep(self) -> measure.Sweep:
        key = (float(self.cfg["sweep"]), float(self.cfg["level"]))
        if key not in self._sweeps:
            self._sweeps[key] = measure.sweep(seconds=key[0], level=key[1])
        return self._sweeps[key]

    def pair(self, body: dict) -> dict:
        code = "".join(ch for ch in str(body.get("code", "")) if ch.isdigit())
        if not self.code or not secrets.compare_digest(code, self.code):
            self.wrong += 1
            if self.wrong >= WRONG_CODES:
                self.new_code()
            raise Refused(401, "Wrong pairing code")
        device = str(body.get("device") or "A phone")[:80]
        token = self.pairings.add(device)
        self.new_code()  # each code pairs one phone
        self.events({"event": "paired", "device": device})
        return {"token": token}

    def device_of(self, headers) -> str:
        auth = headers.get("Authorization", "")
        device = self.pairings.device_for(auth[7:].strip() if auth.lower().startswith("bearer ") else "")
        if device is None:
            raise Refused(401, "Pair this phone with the Deck first")
        return device

    def session(self, device: str, body: dict) -> dict:
        n = int(body.get("positions") or self.cfg["positions"])
        if not 1 <= n <= 9:
            raise Refused(400, "Measure at 1 to 9 positions.")
        sw = self.sweep()
        room = body.get("room") if isinstance(body.get("room"), dict) else None
        if room:
            try:
                room = {k: float(room[k]) for k in ("length", "width", "height") if room.get(k)}
            except (TypeError, ValueError):
                raise Refused(400, "The room's size is in metres: length, width and height.")
        phone = body.get("phone") if isinstance(body.get("phone"), dict) else None
        if phone:
            phone = {k: str(phone[k])[:80] for k in ("model", "source") if phone.get(k)}
        self.sessions[device] = Session(
            device, n, sw, room=room or None, phone=phone or None, repeat=bool(body.get("repeat"))
        )
        self.events({"event": "session", "device": device, "positions": n, **({"phone": phone} if phone else {})})
        return {
            "positions": n,
            "rate": sw.rate,
            "channels": 1,
            "quiet_seconds": QUIET_SECONDS,
            "sweep": {"seconds": sw.seconds, "f1": sw.f1, "f2": sw.f2, "level_db": sw.level},
            "play_seconds": round(LEAD + sw.seconds + TAIL, 2),
            "band": list(measure.BAND),
            "level_seconds": round(LEAD + LEVEL_SECONDS + TAIL, 2),
            "repeat": bool(body.get("repeat")),
            "simulated": self.simulated,
        }

    def _current(self, device: str) -> Session:
        s = self.sessions.get(device)
        if s is None:
            raise Refused(409, "Start a session first.")
        return s

    def short_sweep(self) -> measure.Sweep:
        key = ("level", float(self.cfg["level"]))
        if key not in self._sweeps:
            self._sweeps[key] = measure.sweep(seconds=LEVEL_SECONDS, level=key[1])
        return self._sweeps[key]

    def play(self, device: str, kind: str = "sweep") -> dict:
        """Plays the next thing to record: the level check's short sweep (kind=level), the sweep at the next position
        (or the first spot again, when the session checks the hold), or the sweep through the cuts at the seat
        (kind=after: the cuts applied to the sweep as CamillaDSP would apply them, so it measures what they do)."""
        s = self._current(device)
        if s.quiet is None:
            raise Refused(409, "Record the room's quiet first.")
        if kind == "level":
            sw, k, out = self.short_sweep(), 0, {"kind": "level"}
            signal = sw.signal
        elif kind == "after":
            if len(s.measured) < s.positions:
                raise Refused(409, "Measure every position first.")
            if s.fit is None:
                self.result(device)
            sw, k, out = s.sweep, 0, {"kind": "after", "filters": len(s.fit.filters)}
            signal = _through(sw.signal, s.fit.filters, sw.rate)
        elif kind == "sweep":
            if len(s.measured) >= s.positions:
                raise Refused(409, "Every position is measured.")
            sw, k = s.sweep, len(s.measured)
            again = s.repeat and k == 1 and not s.repeated
            if again:
                k = 0
            out = {"position": k + 1, "of": s.positions, **({"repeat": True} if again else {})}
            kind = "repeat" if again else "sweep"
            signal = sw.signal
        else:
            raise Refused(400, "kind is sweep, level or after.")
        with self._play_lock:
            padded = np.concatenate([np.zeros(int(LEAD * sw.rate)), signal, np.zeros(int(TAIL * sw.rate))])
            try:
                self._play(padded, sw.rate)
            except ChainError as exc:
                raise Refused(503, f"The sweep didn't play: {exc}")
            if self.sim is not None:
                s.sim_recording = self.sim.record(signal, k)
        s.playing, s.kind = k, kind
        self.events({"event": "played", "device": device, "kind": kind, "position": k + 1, "of": s.positions})
        return out

    def recording(self, device: str, kind: str, data: bytes) -> dict:
        s = self._current(device)
        try:
            x = wav.read_mono(data, s.sweep.rate)
        except wav.WavError as exc:
            raise Refused(415, _sentence(exc) + ".")
        if kind == "quiet":
            if len(x) < 0.5 * QUIET_SECONDS * s.sweep.rate:
                raise Refused(422, f"Record {QUIET_SECONDS:.0f} seconds of quiet.")
            s.quiet, s.noise = x, measure.noise_db(x, s.sweep.rate)
            return {"kind": "quiet", "noise_db": round(s.noise, 1)}
        if kind not in ("sweep", "level", "after"):
            raise Refused(400, "kind is quiet, level, sweep or after.")
        if (
            s.playing is None
            or (kind == "sweep") != (s.kind in ("sweep", "repeat"))
            or (kind != "sweep" and kind != s.kind)
        ):
            raise Refused(409, "Play the sweep first.")
        if kind == "level":
            s.playing = None
            return self._level(x, s)
        try:
            m = measure.analyse(x, s.sweep, s.quiet)
        except measure.TooNoisy as exc:
            s.playing = None
            raise Refused(422, _sentence(exc) + ". Wait for it to be quieter and try that position again.")
        except ValueError as exc:
            s.playing = None
            raise Refused(422, _sentence(exc) + ".")
        if kind == "after":
            s.playing, s.after = None, m
            seat = s.measured[0]
            return {
                "kind": "after",
                "snr_db": round(m.snr, 1),
                "flatness": {"before": round(flatness(seat.decide), 2), "after": round(flatness(m.decide), 2)},
            }
        if s.kind == "repeat":
            s.playing = None
            return self._repeat(device, s, m)
        s.measured.append(m)
        s.playing, s.fit, s.report, s.after = None, None, None, None
        self.events({"event": "measured", "device": device, "position": len(s.measured), "of": s.positions})
        return {"kind": "sweep", "position": len(s.measured), "of": s.positions, "snr_db": round(m.snr, 1)}

    def _level(self, x: np.ndarray, s: Session) -> dict:
        """The level check: the short sweep over the room's quiet in the bass, and the recording's peak."""
        peak = float(20 * np.log10(max(np.abs(x).max() if len(x) else 0.0, 1e-9)))
        try:
            snr = measure.analyse(x, self.short_sweep(), s.quiet, min_snr=-1e9).snr
        except ValueError as exc:
            raise Refused(422, _sentence(exc) + ".")
        if peak > LEVEL_PEAK:
            verdict, msg = "down", f"Too loud for the microphone: peaks at {peak:.1f} dBFS. Turn the Deck down."
        elif snr < LEVEL_GOOD:
            verdict, msg = (
                "up",
                (f"Too quiet: {snr:.0f} dB over the room in the bass, {LEVEL_GOOD:.0f} dB needed. Turn the Deck up."),
            )
        else:
            verdict, msg = "good", f"Level good: {snr:.0f} dB over the room in the bass."
        return {"kind": "level", "verdict": verdict, "snr_db": round(snr, 1), "peak_db": round(peak, 1), "message": msg}

    def _repeat(self, device: str, s: Session, m: measure.Measurement) -> dict:
        """The first spot measured again: the two curves (each at its own level) in the bass, from the phone's low
        limit to 300 Hz, must agree within REPEAT_LIMIT dB (90th percentile), else the first spot is measured again."""
        a, grid = s.measured[0], measure.GRID
        low = low_limit([a, m])
        band = (grid >= low) & (grid <= measure.BAND[1])
        diff = (a.decide - measure.level(a.decide)) - (m.decide - measure.level(m.decide))
        d = float(np.percentile(np.abs(diff[band]), 90))
        self.events({"event": "repeat", "device": device, "diff_db": round(d, 2), "ok": d <= REPEAT_LIMIT})
        if d > REPEAT_LIMIT:
            s.measured, s.repeated = [], False
            raise Refused(
                422,
                f"The first spot differs by {d:.1f} dB in the bass between two sweeps "
                f"({REPEAT_LIMIT:.1f} dB allowed). Hold the phone still, or rest it on something, "
                "and measure the first spot again.",
            )
        s.repeated = True
        return {
            "kind": "sweep",
            "position": 1,
            "of": s.positions,
            "snr_db": round(m.snr, 1),
            "repeat": {"diff_db": round(d, 2), "ok": True},
        }

    def result(self, device: str) -> dict:
        s = self._current(device)
        if len(s.measured) < MIN_POSITIONS:
            raise Refused(409, f"Measure at least {MIN_POSITIONS} positions first.")
        if s.fit is None:
            s.fit = fit([m.decide for m in s.measured], low=low_limit(s.measured))
        if s.report is None:
            s.report = room_report(s.measured, s.fit, s.sweep.rate, s.room)
        r = s.fit
        # display curves: 1/6 octave, 0 dB at the target (the speakers' own level in 200 Hz-2 kHz)
        idx = np.arange(0, len(measure.GRID), 2)
        cut = cascade_db(r.filters, DISPLAY)
        before = measure.power_average([m.display for m in s.measured])[idx] - r.target
        each = [m.display[idx] - r.target for m in s.measured]

        def rnd(a):
            return [round(float(v), 2) for v in a]

        measured_after = None
        if s.after is not None:  # the seat before and with the cuts, each at its own level
            seat, aft = s.measured[0].display, s.after.display
            measured_after = {
                "before": rnd((seat - measure.level(seat))[idx]),
                "after": rnd((aft - measure.level(aft))[idx]),
                "flatness": {
                    "before": round(flatness(s.measured[0].decide), 2),
                    "after": round(flatness(s.after.decide), 2),
                },
            }
        return {
            "measured_after": measured_after,
            "positions": len(s.measured),
            "of": s.positions,
            "complete": len(s.measured) >= s.positions,
            "band": list(measure.BAND),
            "freqs": [round(float(f), 1) for f in DISPLAY],
            "before": rnd(before),
            "after": rnd(before + cut),
            "cut": rnd(cut),
            "each": [{"before": rnd(e), "after": rnd(e + cut)} for e in each],
            **r.as_dict(),
            "report": s.report,
            "phone": s.phone,
            "simulated": self.simulated,
        }

    def report(self, device: str) -> dict:
        return self.result(device)["report"]

    def apply_(self, device: str) -> dict:
        s = self._current(device)
        if s.fit is None:
            self.result(device)
        cfg = self.cfg
        try:
            playback = alsa_device(cfg["camilladsp_playback"], hdmi=bool(cfg.get("hdmi_for_testing")))
        except ChainError as exc:
            if not self.simulated:
                raise Refused(503, str(exc))
            playback = "hw:CARD=DACPro"  # simulated: no sound card to look for
        path = camilla.write_config(
            cfg["camilladsp_config"],
            s.fit.filters,
            playback=playback,
            capture=cfg["camilladsp_capture"],
            samplerate=int(cfg["samplerate"]),
            version=int(cfg["camilladsp_version"]),
        )
        if self._apply is None:
            msg, on = "Saved. Switching on needs a newer Deck build.", False
        else:
            try:
                msg, on = self._apply(path, len(s.fit.filters)), True
            except ChainError as exc:
                raise Refused(503, f"Cuts saved, not switched on: {exc}")
        self._keep(self.result(device))
        self.events({"event": "applied", "device": device, "path": path, "on": on})
        return {"applied": on, "path": path, "filters": len(s.fit.filters), "message": msg}

    # ---- the kept correction ---------------------------------------------------------------------------------------
    def _keep(self, result: dict) -> None:
        """The result of the correction just applied, kept on disk so the phone can show it again later."""
        os.makedirs(os.path.dirname(self.kept_path) or ".", exist_ok=True)
        tmp = self.kept_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"measured": time.time(), "result": result}, f)
        os.replace(tmp, self.kept_path)

    def _kept(self) -> dict | None:
        try:
            with open(self.kept_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) and isinstance(data.get("result"), dict) else None
        except (OSError, ValueError):
            return None

    def _config_filters(self) -> list:
        """The cuts in the CamillaDSP config, for a correction applied before the result was kept."""
        try:
            text = open(os.path.expanduser(self.cfg["camilladsp_config"]), encoding="utf-8").read()
        except OSError:
            return []
        out = []
        for block in text.split("type: Peaking")[1:]:
            v = dict(re.findall(r"^\s*(freq|gain|q):\s*(-?[\d.]+)", block, re.M))
            if {"freq", "gain", "q"} <= v.keys():
                out.append({"freq": float(v["freq"]), "gain": float(v["gain"]), "q": float(v["q"])})
        return out

    def current(self, device: str) -> dict:
        st = self._state()
        if not st.get("saved"):
            return {"saved": False, "on": False, "measured": None, "filters": [], "result": None}
        kept = self._kept()
        result = kept["result"] if kept else None
        filters = result.get("filters", []) if result else self._config_filters()
        return {
            "saved": True,
            "on": bool(st.get("on")),
            "measured": kept.get("measured") if kept else None,
            "filters": filters,
            "result": result,
        }

    def on(self, device: str) -> dict:
        if not self._state().get("saved"):
            raise Refused(409, "There's no room correction to switch on. Tune the room first.")
        if self._apply is None:
            raise Refused(503, "Switching on needs a newer Deck build.")
        try:
            msg = self._apply(os.path.expanduser(self.cfg["camilladsp_config"]))
        except ChainError as exc:
            raise Refused(503, f"Switch-on failed: {exc}")
        self.events({"event": "on", "device": device})
        return {"applied": True, "message": msg}

    def remove(self, device: str) -> dict:
        if self._state().get("on"):
            self.off(device)
        try:
            self._forget()
        except ChainError as exc:
            raise Refused(503, f"Switch-off failed: {exc}")
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.kept_path)
        self.events({"event": "removed", "device": device})
        return {"saved": False, "on": False, "message": "Room correction removed: bit-perfect"}

    def off(self, device: str) -> dict:
        try:
            msg = self._off() if self._off else "Correction already off"
        except ChainError as exc:
            raise Refused(503, f"Switch-off failed: {exc}")
        self.events({"event": "off", "device": device})
        return {"applied": False, "message": msg}

    # ---- the blind A/B ------------------------------------------------------------------------------------------------
    def ab_start(self, device: str) -> dict:
        """A blind choice between the music with and without the cuts. A and B are assigned at random here and only
        told once a side is picked. The cuts don't move anything above 300 Hz by more than 1 dB, so the two are
        level-matched at 200 Hz-2 kHz as they are."""
        if not self._state().get("saved"):
            raise Refused(409, "Apply the cuts first.")
        self.ab[device] = secrets.choice(["A", "B"])
        self.events({"event": "ab", "device": device})
        return {"sides": ["A", "B"]}

    def _ab_side(self, device: str, body: dict) -> tuple:
        corrected = self.ab.get(device)
        if corrected is None:
            raise Refused(409, "Start the A/B first.")
        side = str(body.get("side", "")).upper()
        if side not in ("A", "B"):
            raise Refused(400, "side is A or B.")
        return side, corrected

    def ab_play(self, device: str, body: dict) -> dict:
        side, corrected = self._ab_side(device, body)
        (self.on if side == corrected else self.off)(device)
        return {"side": side}  # nothing more: the answer would give it away

    def ab_pick(self, device: str, body: dict) -> dict:
        side, corrected = self._ab_side(device, body)
        kept = side == corrected
        (self.on if kept else self.off)(device)
        del self.ab[device]
        self.events({"event": "ab-picked", "device": device, "kept": kept})
        return {
            "picked": side,
            "corrected": corrected,
            "kept": kept,
            "message": "You picked the corrected sound: correction on."
            if kept
            else "You picked the sound without the cuts: correction off. Switch it on from Home any time.",
        }

    def sim_recording(self, device: str, kind: str) -> bytes:
        if self.sim is None:
            raise Refused(404, "Not found.")
        s = self._current(device)
        if kind == "quiet":
            return wav.write(self.sim.quiet(QUIET_SECONDS), s.sweep.rate)
        if s.sim_recording is None:
            raise Refused(409, "Play the sweep first.")
        return wav.write(s.sim_recording, s.sweep.rate)


def handler(svc: RoomService):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code: int, body, ctype: str = "application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise Refused(413, "That is too big for a recording.")
            return self.rfile.read(n) if n else b""

        def json_body(self) -> dict:
            raw = self.body()
            try:
                data = json.loads(raw or b"{}")
            except ValueError:
                raise Refused(400, "Send JSON.")
            if not isinstance(data, dict):
                raise Refused(400, "Send a JSON object.")
            return data

        def route(self, method: str):
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            try:
                if method == "POST" and u.path == "/room/pair":
                    return self.send(200, svc.pair(self.json_body()))
                if not u.path.startswith("/room/"):
                    raise Refused(404, "Not found.")
                device = svc.device_of(self.headers)
                if method == "POST" and u.path == "/room/session":
                    return self.send(200, svc.session(device, self.json_body()))
                if method == "POST" and u.path == "/room/play":
                    self.body()
                    return self.send(200, svc.play(device, q.get("kind", "sweep")))
                if method == "POST" and u.path == "/room/ab/start":
                    self.body()
                    return self.send(200, svc.ab_start(device))
                if method == "POST" and u.path == "/room/ab/play":
                    return self.send(200, svc.ab_play(device, self.json_body()))
                if method == "POST" and u.path == "/room/ab/pick":
                    return self.send(200, svc.ab_pick(device, self.json_body()))
                if method == "POST" and u.path == "/room/recording":
                    return self.send(200, svc.recording(device, q.get("kind", "sweep"), self.body()))
                if method == "GET" and u.path == "/room/report":
                    return self.send(200, svc.report(device))
                if method == "GET" and u.path == "/room/result":
                    return self.send(200, svc.result(device))
                if method == "POST" and u.path == "/room/apply":
                    self.body()
                    return self.send(200, svc.apply_(device))
                if method == "POST" and u.path == "/room/off":
                    self.body()
                    return self.send(200, svc.off(device))
                if method == "GET" and u.path == "/room/current":
                    return self.send(200, svc.current(device))
                if method == "POST" and u.path == "/room/on":
                    self.body()
                    return self.send(200, svc.on(device))
                if method == "POST" and u.path == "/room/remove":
                    self.body()
                    return self.send(200, svc.remove(device))
                if method == "GET" and u.path == "/room/sim/recording":
                    return self.send(200, svc.sim_recording(device, q.get("kind", "sweep")), "audio/wav")
                raise Refused(404, "Not found.")
            except Refused as r:
                self.send(r.code, {"detail": r.detail})
            except Exception as exc:  # say so, rather than drop the connection
                self.send(500, {"detail": f"Something went wrong on the Deck: {exc}"})

        def do_GET(self):
            self.route("GET")

        def do_POST(self):
            self.route("POST")

    return H


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="piplayer.room.service", description="Room tuning: the service the phone talks to."
    )
    ap.add_argument("--config")
    ap.add_argument(
        "--simulated",
        action="store_true",
        help="a simulated room: nothing is played, and the phone can fetch what it would have recorded",
    )
    ap.add_argument("--host", default="0.0.0.0", help="address to listen on (default: every network)")
    ap.add_argument("--port", type=int, help="port (default: room.port, 8791)")
    ap.add_argument("--no-bonjour", action="store_true", help="don't advertise over Bonjour")
    ap.add_argument(
        "--sim-reverb",
        metavar="BASS,MID",
        help="simulated room: give it a reverberant tail decaying in these seconds (e.g. 0.7,0.45) and a "
        "6 ms echo at every position, so the room report has something to find",
    )
    a = ap.parse_args(argv)
    full = config.load(a.config)
    cfg = dict(full["room"])
    if not cfg.get("pairings"):  # one pairing for streaming and room tuning: the phone link's file
        cfg["pairings"] = full["phone"]["pairings"]
    simulated = a.simulated or bool(cfg.get("simulated")) or os.environ.get("PIPLAYER_ROOM_SIM") == "1"

    def log(e: dict):
        if e["event"] == "code":
            print(f"piplayer.room: pairing code {e['code']}", flush=True)
        else:
            print("piplayer.room: " + " ".join(f"{k}={v}" for k, v in e.items()), flush=True)

    room = None
    if simulated and a.sim_reverb:
        from .sim import SimRoom

        bass, mid = (float(v) for v in a.sim_reverb.split(","))
        room = SimRoom(positions=int(cfg["positions"]), rt60=(bass, mid), reflection=(0.35, 0.006))
    hooks = {}
    if not simulated:
        chain = Chain(cfg, cfg["state"], mpd=Mpd(full["mpd"]["host"], int(full["mpd"]["port"])))
        hooks = {
            "play": chain.play_sweep,
            "apply": chain.switch_on,
            "off": chain.switch_off,
            "state": lambda: {"on": chain.on, "saved": chain.saved()},
            "forget": chain.forget,
        }
        if msg := chain.restore():  # after a reboot CamillaDSP starts idle: put the path back
            print(f"piplayer.room: {msg}", flush=True)
    svc = RoomService(
        cfg, simulated=simulated, events=log, advertise=not a.no_bonjour, host=a.host, port=a.port, room=room, **hooks
    )
    st = svc.start()
    print(
        f"piplayer.room: {st['name']} on {a.host}:{st['port']}" + (" (simulated room)" if simulated else ""), flush=True
    )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        svc.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
