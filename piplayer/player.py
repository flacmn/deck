"""Playback. MpdPlayer drives MPD over its socket (MPD stays a separate GPL program); SimPlayer pretends, for development
on a machine without MPD. Both expose the same small interface to the UI."""

from __future__ import annotations

import contextlib
import random
import time

from .library import RECEIVED, Library, _join, is_received


class Player:
    album: int | None = None  # index into library.albums
    track: int = 0
    playing: bool = False
    volume: int = 42
    status: str = "stopped"  # what the now-playing line says: playing, paused, stopped, loading, MPD offline
    order: list[int] = []  # the album's tracks in the order they play (shuffled, or as the album has them)

    def __init__(self, lib: Library):
        self.lib = lib

    @property
    def pos(self) -> float:
        return 0.0

    @property
    def dur(self) -> float:
        a = self.current_album
        return a.tracks[self.track].dur if a and self.track < len(a.tracks) else 0.0

    @property
    def current_album(self):
        return self.lib.albums[self.album] if self.album is not None and self.album < len(self.lib.albums) else None

    def poll(self): ...
    def play_album(self, album: int, track: int = 0, shuffle: bool = False): ...

    @staticmethod
    def shuffled(n: int, first: int | None = None) -> list[int]:
        """0..n-1 in a random order (`first` first, when given)."""
        rest = [i for i in range(n) if i != first]
        random.shuffle(rest)
        return ([first] if first is not None else []) + rest

    def _place(self) -> int:
        return self.order.index(self.track) if self.track in self.order else self.track

    def next(self):
        """The song after this one, in the order it plays (shuffled or not); nothing after the last."""
        k = self._place() + 1
        if self.current_album is not None and k < len(self.order):
            self.play_track(self.order[k])

    def previous(self):
        """Back to the start of this song, or the one before it in its first 3 s."""
        k = self._place()
        if self.current_album is None:
            return
        self.play_track(self.order[k - 1] if self.pos <= 3 and k > 0 else self.track)

    def play_track(self, track: int):
        """Another song of the album playing, keeping its order."""
        order = self.order
        self.play_album(self.album, track)
        self.order = order

    def toggle(self): ...
    def seek_by(self, seconds: float): ...
    def volume_by(self, step: int): ...
    def close(self): ...


class SimPlayer(Player):
    """Keeps time as if it were playing: tracks advance, seeking and volume work. No sound."""

    def __init__(self, lib: Library):
        super().__init__(lib)
        self._pos, self._t = 0.0, time.monotonic()  # nothing chosen at start, as a player just switched on

    @property
    def pos(self) -> float:
        return self._pos

    def poll(self):
        now = time.monotonic()
        dt, self._t = now - self._t, now
        a = self.current_album
        if not (self.playing and a):
            self.status = "paused" if a and self._pos else "stopped"
            return
        self.status = "playing"
        self._pos += dt
        if self.dur and self._pos >= self.dur:
            self._pos = 0.0
            k = self._place() + 1
            if k < len(self.order):
                self.track = self.order[k]
            else:
                self.track, self.playing = self.order[0] if self.order else 0, False

    def play_album(self, album, track=0, shuffle=False):
        n = len(self.lib.albums[album].tracks)
        self.order = self.shuffled(n) if shuffle else list(range(n))
        self.album, self.track, self._pos, self.playing = album, self.order[0] if shuffle else track, 0.0, True

    def toggle(self):
        if self.album is not None:
            self.playing = not self.playing

    def seek_by(self, seconds):
        self._pos = max(0.0, min(max(0.0, self.dur - 1), self._pos + seconds))

    def volume_by(self, step):
        self.volume = max(0, min(100, self.volume + step))


class MpdPlayer(Player):
    """MPD client. Polls status a few times a second and interpolates the position in between. Seeks and volume
    changes from a fast-turning knob are coalesced into at most one command per short interval."""

    POLL = 0.25
    FLUSH = 0.12

    def __init__(
        self,
        lib: Library,
        host: str = "localhost",
        port: int = 6600,
        drive_uri: str = "",
        received_uri: str = "received",
    ):
        """drive_uri, received_uri: where music_dir and received_dir are inside MPD's music_directory ("" for
        music_dir: MPD's music_directory is music_dir itself). See deploy/mpd.conf."""
        super().__init__(lib)
        self.drive_uri, self.received_uri = drive_uri.strip("/"), received_uri.strip("/")
        from mpd import MPDClient

        self.host, self.port = host, port
        self.c = MPDClient()
        self.c.timeout = 2
        self.connected = False
        self._retry = 0.0
        self._polled = 0.0
        self._elapsed, self._at = 0.0, time.monotonic()
        self._dur = 0.0
        self._seek_to: float | None = None
        self._vol_to: int | None = None
        self._sent = 0.0
        self.has_mixer = True
        self.error = ""
        self.connect()

    # -- connection
    def connect(self) -> bool:
        if self.connected:
            return True
        now = time.monotonic()
        if now < self._retry:
            return False
        try:
            if self.host.startswith("/"):
                self.c.connect(self.host)  # a unix socket path
            else:
                self.c.connect(self.host, self.port)
            self.connected, self.error = True, ""
            return True
        except Exception as e:  # OSError, or mpd.ConnectionError
            self._drop(e)
            return False

    def _drop(self, e: Exception | None = None):
        with contextlib.suppress(Exception):  # the connection is being dropped, whatever state it is in
            self.c.disconnect()
        self.connected = False
        self.status = "Player offline"
        self.error = str(e) if e else ""
        self._retry = time.monotonic() + 2.0

    def _call(self, fn, *args):
        if not self.connect():
            return None
        try:
            return getattr(self.c, fn)(*args)
        except Exception as e:
            from mpd import CommandError

            if isinstance(e, CommandError):
                self.error = str(e)
                return None
            self._drop(e)
            return None

    def update_database(self):
        self._call("update")

    def uri(self, path: str) -> str:
        """A track's path in the library -> its URI in MPD."""
        if is_received(path):
            return _join(self.received_uri, path[len(RECEIVED) + 1 :])
        return _join(self.drive_uri, path)

    def path(self, uri: str) -> str | None:
        """An MPD URI -> the track's path in the library (None when it's neither music_dir's nor received_dir's)."""
        if self.received_uri and uri.startswith(self.received_uri + "/"):
            return _join(RECEIVED, uri[len(self.received_uri) + 1 :])
        if not self.drive_uri:
            return uri
        return uri[len(self.drive_uri) + 1 :] if uri.startswith(self.drive_uri + "/") else None

    # -- state
    @property
    def pos(self) -> float:
        if self._seek_to is not None:
            return self._seek_to
        if self.playing:
            return min(self._elapsed + time.monotonic() - self._at, self._dur or 1e9)
        return self._elapsed

    @property
    def dur(self) -> float:
        return self._dur or super().dur

    def poll(self):
        now = time.monotonic()
        if now - self._sent >= self.FLUSH and (self._seek_to is not None or self._vol_to is not None):
            self._flush()
        if now - self._polled < self.POLL:
            return
        self._polled = now
        st = self._call("status")
        if st is None:
            self.playing = False
            if not self.connected:
                self.status = "Player offline"
            return
        self.playing = st.get("state") == "play"
        self.status = {"play": "playing", "pause": "paused"}.get(st.get("state"), "stopped")
        vol = int(st.get("volume", -1))
        self.has_mixer = vol >= 0
        if self.has_mixer and self._vol_to is None:
            self.volume = vol
        if self._seek_to is None:
            self._elapsed, self._at = float(st.get("elapsed", 0.0)), now
        self._dur = float(st.get("duration", 0.0))
        song = self._call("currentsong") or {}
        hit = self.lib.by_uri.get(self.path(song.get("file", "")) or "")
        if hit:
            self.album, self.track = hit
        elif "file" in song:
            self.album = None  # playing something outside the scanned library

    def _flush(self):
        self._sent = time.monotonic()
        if self._seek_to is not None:
            target, self._seek_to = self._seek_to, None
            self._call("seekcur", f"{target:.2f}")
            self._elapsed, self._at = target, time.monotonic()
        if self._vol_to is not None:
            v, self._vol_to = self._vol_to, None
            if self.has_mixer:
                self._call("setvol", v)

    # -- commands
    def play_album(self, album, track=0, shuffle=False):
        """The album as MPD's queue, from `track`; shuffled, its songs added in a random order and played from the
        first. MPD plays one song into the next gaplessly (deploy/mpd.conf)."""
        a = self.lib.albums[album]
        if not self.connect():
            return
        order = self.shuffled(len(a.tracks)) if shuffle else list(range(len(a.tracks)))
        if shuffle:
            track = order[0]
        try:
            self.c.command_list_ok_begin()
            self.c.clear()
            for i in order:
                self.c.add(self.uri(a.tracks[i].path))
            self.c.play(order.index(track))
            self.c.command_list_end()
        except Exception as e:
            from mpd import CommandError

            if isinstance(e, CommandError):
                # most often: the music folder isn't in MPD's database yet, or MPD's music_directory differs
                self.error = str(e)
                self.status = "Song not found"  # python-mpd2 has already reset its command list
                return
            self._drop(e)
            return
        self.album, self.track, self.playing, self.order = album, track, True, order
        self._elapsed, self._at, self._dur = 0.0, time.monotonic(), a.tracks[track].dur
        self.status = "loading"
        self._polled = 0.0

    def next(self):
        """MPD's own next: its queue may be shuffled, or the phone's (remote.py)."""
        if self.status in ("playing", "paused", "loading"):
            self._call("next")
            self._elapsed, self._at, self._polled = 0.0, time.monotonic(), 0.0

    def previous(self):
        if self.status not in ("playing", "paused", "loading"):
            return
        st = self._call("status") or {}
        if self.pos > 3 or int(st.get("song", 0) or 0) == 0:
            self._call("seekcur", "0")
        else:
            self._call("previous")
        self._elapsed, self._at, self._polled = 0.0, time.monotonic(), 0.0

    def toggle(self):
        if self.status == "stopped":
            if self.album is not None and not self._call("playlistinfo"):
                self.play_album(self.album, self.track)
            else:
                self._call("play")
        else:
            self._call("pause", 1 if self.playing else 0)
            self._elapsed, self._at = self.pos, time.monotonic()
            self.playing = not self.playing
        self._polled = 0.0

    def seek_by(self, seconds):
        if self.status in ("playing", "paused"):
            self._seek_to = max(0.0, min(max(0.0, self.dur - 1), self.pos + seconds))

    def volume_by(self, step):
        self._vol_to = max(0, min(100, (self._vol_to if self._vol_to is not None else self.volume) + step))
        self.volume = self._vol_to

    def close(self):
        if self.connected:
            self._flush()
            try:
                self.c.close()
                self.c.disconnect()
            except Exception:  # the connection may already be dead; it is being dropped either way
                pass


def make_player(
    kind: str, lib: Library, host: str, port: int, drive_uri: str = "", received_uri: str = "received"
) -> Player:
    """kind: "mpd", "sim", or "auto" (MPD when it answers, otherwise the simulator)."""
    if kind == "sim":
        return SimPlayer(lib)
    try:
        p = MpdPlayer(lib, host, port, drive_uri, received_uri)
    except ImportError:
        if kind == "mpd":
            raise
        return SimPlayer(lib)
    if kind == "auto" and not p.connected:
        return SimPlayer(lib)
    return p
