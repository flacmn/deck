"""The phone as a remote for the deck: what's playing, play/pause, previous/next, volume, seek, and playing an album
from one of its songs (docs/phone-remote.md). It lives in the phone service (phone.py), beside streaming, so it uses
the same pairing, Bonjour and token, and answers on the home port only: a remote is no use away from home.

It drives MPD directly. The knob player reads MPD four times a second (MpdPlayer.poll), so its screen follows what the
phone does without being told, and counts the plays as its own.

    GET  /phone/remote                      -> state (below)
    POST /phone/remote {"do": "toggle" | "play" | "pause" | "next" | "previous"}                -> state
                       {"do": "volume", "volume": 0..100}
                       {"do": "seek", "to": seconds}
                       {"do": "album", "album": id, "path": "CD1/01.flac" (optional: the song to start from)}
                       {"do": "queue", "songs": [{"album": id, "path": p}, ...], "at": n, "position": seconds}
                           the phone's queue, played from song n: the song playing goes on uninterrupted when it's
                           songs[n] (a Play Next or a reorder from the phone), else songs[n] starts (at position)
                       {"do": "index", "index": n}                           play the queue's song n

    state: {"state": "play" | "pause" | "stop", "album": id or null, "path": the song's path in the album or null,
            "index": n, "title", "artist", "album_title", "elapsed", "duration", "volume" (null: no volume control),
            "queue": [{"album": id or null, "path": p or null}, ...] (MPD's queue, as the phone names songs)}
"""

from __future__ import annotations

import threading


def mpd_uri(path: str, drive_uri: str = "", received_uri: str = "received") -> str:
    """A track's path in the library -> its URI in MPD. On this deck MPD's music folder is the library's, so they're
    the same (as MpdPlayer has it: lib.by_uri is keyed by MPD's file)."""
    return path


def library_path(uri: str, drive_uri: str = "", received_uri: str = "received") -> str | None:
    """An MPD URI -> the track's path in the library."""
    return uri


PREVIOUS_RESTARTS = 3.0  # seconds into a song past which Previous starts it again, as on the phone and the knobs


class RemoteError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


class Remote:
    def __init__(self, srv, mpd: dict):
        """srv: the PhoneServer (its library and the albums it offers, by id); mpd: [mpd] of the config."""
        self.srv = srv
        self.host, self.port = mpd.get("host", "localhost"), int(mpd.get("port", 6600))
        self.drive_uri, self.received_uri = mpd.get("drive_uri", ""), mpd.get("received_uri", "received")
        self._lock = threading.Lock()

    def _run(self, fn):
        """fn(client) on a fresh connection to MPD: one at a time, closed after, so nothing is kept between requests."""
        from mpd import CommandError, MPDClient

        c = MPDClient()
        c.timeout = 3
        with self._lock:
            try:
                if self.host.startswith("/"):
                    c.connect(self.host)
                else:
                    c.connect(self.host, self.port)
            except Exception:
                raise RemoteError(503, "the deck's player isn't answering") from None
            try:
                return fn(c)
            except CommandError as e:
                raise RemoteError(409, f"the deck couldn't do that: {e}") from None
            except RemoteError:
                raise
            except Exception:
                raise RemoteError(503, "the deck's player stopped answering") from None
            finally:
                try:
                    c.close()
                    c.disconnect()
                except Exception:  # the connection may already be dead; it is being dropped either way
                    pass

    # -- what's playing

    def _state(self, c) -> dict:
        st, song = c.status(), c.currentsong()
        vol = int(st.get("volume", -1))
        out = {
            "state": st.get("state", "stop"),
            "album": None,
            "path": None,
            "index": int(st.get("song", 0) or 0),
            "title": song.get("title", ""),
            "artist": song.get("artist", ""),
            "album_title": song.get("album", ""),
            "elapsed": round(float(st.get("elapsed", 0) or 0), 2),
            "duration": round(float(st.get("duration", 0) or song.get("duration", 0) or 0), 2),
            "volume": vol if vol >= 0 else None,
        }
        hit = self._song(song.get("file", ""))
        if hit:
            a, t, aid, path = hit
            out.update(title=t.title, artist=a.artist, album_title=a.title, path=path, album=aid)
            if not out["duration"]:
                out["duration"] = round(t.dur, 2)
        out["queue"] = [
            {"album": h[2], "path": h[3]} if (h := self._song(e.get("file", ""))) else {"album": None, "path": None}
            for e in c.playlistinfo()
        ]
        return out

    def _song(self, uri: str):
        """An MPD URI -> (album, track, the album's id as offered or None, the song's path inside the album), or None."""
        from .phone import _shown, album_id

        lib = self.srv.lib
        hit = lib.by_uri.get(library_path(uri, self.drive_uri, self.received_uri) or "")
        if not hit:
            return None
        a, t = lib.albums[hit[0]], lib.albums[hit[0]].tracks[hit[1]]
        aid = album_id(a)
        top = "" if a.dir == "." else a.dir + "/"
        return (
            a,
            t,
            aid if aid in self.srv.offer else None,
            _shown(t.path[len(top) :] if t.path.startswith(top) else t.path),
        )

    def _uri(self, aid: str, path: str) -> str:
        """A song as the phone names it (the album's id, its path inside the album) -> its MPD URI; RemoteError 404."""
        got = self.srv.offer.get(aid)
        if got:
            a = got[0]
            top = "" if a.dir == "." else a.dir + "/"
            from .phone import _shown

            for t in a.tracks:
                if _shown(t.path[len(top) :] if t.path.startswith(top) else t.path) == path:
                    return mpd_uri(t.path, self.drive_uri, self.received_uri)
        raise RemoteError(404, "the deck doesn't have one of those songs")

    def state(self) -> dict:
        return self._run(self._state)

    # -- commands

    def do(self, body: dict) -> dict:
        what = body.get("do")
        if what == "album":
            return self.play_album(str(body.get("album", "")), body.get("path"))
        if what == "queue":
            return self.play_queue(body)

        def act(c):
            st = c.status()
            if what == "toggle":
                if st.get("state") == "play":
                    c.pause(1)
                elif st.get("state") == "pause":
                    c.pause(0)
                else:
                    c.play()
            elif what == "play":
                c.pause(0) if st.get("state") == "pause" else c.play()
            elif what == "pause":
                if st.get("state") == "play":
                    c.pause(1)
            elif what == "next":
                if st.get("state") != "stop":
                    c.next()
            elif what == "previous":
                if st.get("state") != "stop":
                    if float(st.get("elapsed", 0) or 0) > PREVIOUS_RESTARTS or int(st.get("song", 0) or 0) == 0:
                        c.seekcur(0)
                    else:
                        c.previous()
            elif what == "volume":
                if int(st.get("volume", -1)) < 0:
                    raise RemoteError(409, "this deck's volume isn't set from the player")
                c.setvol(max(0, min(100, _number(body.get("volume")))))
            elif what == "index":
                n = _number(body.get("index"))
                if not 0 <= n < int(st.get("playlistlength", 0) or 0):
                    raise RemoteError(404, "there's no such song in the deck's queue")
                c.play(n)
            elif what == "seek":
                if st.get("state") == "stop":
                    raise RemoteError(409, "nothing is playing")
                c.seekcur(f"{max(0.0, float(_number(body.get('to'), float))):.2f}")
            else:
                raise RemoteError(400, "unknown command")
            return self._state(c)

        return self._run(act)

    def play_album(self, aid: str, path=None) -> dict:
        got = self.srv.offer.get(aid)
        if not got:
            raise RemoteError(404, "the deck doesn't have that album")
        a = got[0]
        top = "" if a.dir == "." else a.dir + "/"
        from .phone import _shown

        inside = [_shown(t.path[len(top) :] if t.path.startswith(top) else t.path) for t in a.tracks]
        if path is None:
            start = 0
        elif path in inside:
            start = inside.index(path)
        else:
            raise RemoteError(404, "that song isn't in the album")

        def act(c):
            c.command_list_ok_begin()
            c.clear()
            for t in a.tracks:
                c.add(mpd_uri(t.path, self.drive_uri, self.received_uri))
            c.play(start)
            c.command_list_end()
            return self._state(c)

        return self._run(act)

    def play_queue(self, body: dict) -> dict:
        songs = body.get("songs")
        if not isinstance(songs, list) or not songs or not all(isinstance(x, dict) for x in songs):
            raise RemoteError(400, "songs must be a list of {album, path}")
        at = _number(body.get("at", 0))
        if not 0 <= at < len(songs):
            raise RemoteError(400, "at must be one of the songs")
        position = float(_number(body.get("position", 0), float))
        uris = [self._uri(str(x.get("album", "")), str(x.get("path", ""))) for x in songs]

        def act(c):
            st, cur = c.status(), c.currentsong()
            if st.get("state") in ("play", "pause") and cur.get("file") == uris[at] and "song" in st:
                # the song playing stays as it is: everything else round it is replaced
                p, n = int(st["song"]), int(st.get("playlistlength", 0) or 0)
                c.command_list_ok_begin()
                if p + 1 < n:
                    c.delete(f"{p + 1}:{n}")
                if p > 0:
                    c.delete(f"0:{p}")
                for i, u in enumerate(uris[:at]):
                    c.addid(u, i)
                for u in uris[at + 1 :]:
                    c.add(u)
                c.command_list_end()
            else:
                c.command_list_ok_begin()
                c.clear()
                for u in uris:
                    c.add(u)
                c.play(at)
                c.command_list_end()
                if position > 1:
                    c.seekcur(f"{position:.2f}")
            return self._state(c)

        return self._run(act)


def _number(v, kind=int):
    try:
        return kind(v)
    except (TypeError, ValueError):
        raise RemoteError(400, "that needs a number") from None
