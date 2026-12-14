"""Plays on the deck, for Most listened (as desktop flacmn and the phone: Albums opens on the most
listened album, Artists on the most listened artist, and Home is washed in the album playing or else the most played).

A song counts as played after 30 s of listening, or half its length if it's shorter, as on the phone
(`Collection._notePlay`); playing it again from the start counts again, and seeking forward doesn't count as
listening. Kept in plays.json beside the library's cache: each play is the song's path in the music folder and when
(seconds since 1970), the newest 5000.
"""

from __future__ import annotations

import json
import os
import threading
import time

KEEP = 5000
LEAST = 30.0


class Plays:
    def __init__(self, path: str | None, phone: str | None = None):
        """phone: phone-plays.json, the plays of songs a phone streamed from here (phonesync.PhonePlays, written by
        the phone service), counted in Most listened with the deck's own; read again whenever it changes."""
        self.path = path
        self.phone = phone
        self._phone: tuple[float, list] = (-1.0, [])
        self.plays: list[dict] = []
        self._lock = threading.Lock()
        if path:
            try:
                with open(path) as f:
                    d = json.load(f)
                self.plays = [p for p in d.get("plays", []) if isinstance(p, dict) and isinstance(p.get("path"), str)]
            except (OSError, ValueError, AttributeError):
                self.plays = []
        self._heard = {"key": None, "secs": 0.0, "pos": 0.0, "counted": False}

    def add(self, path: str, at: float | None = None) -> None:
        with self._lock:
            self.plays.append({"path": path, "at": int(at if at is not None else time.time())})
            self.plays = self.plays[-KEEP:]
            if self.path:
                try:
                    os.makedirs(os.path.dirname(self.path), exist_ok=True)
                    tmp = self.path + ".tmp"
                    with open(tmp, "w") as f:
                        json.dump({"version": 1, "plays": self.plays}, f)
                    os.replace(tmp, self.path)
                except OSError:
                    pass  # a read-only card: the plays still count until a restart

    def listen(self, path: str | None, pos: float, dur: float, playing: bool) -> bool:
        """Called every frame with the song playing (its path, how far in, its length): True when it has just counted.
        Only steps of under 2 s count as listening, so a seek forward doesn't; going back to its first 2 s starts it
        over, so playing it again counts again."""
        h = self._heard
        if path != h["key"]:
            h.update(key=path, secs=0.0, pos=pos, counted=False)
            return False
        step, h["pos"] = pos - h["pos"], pos
        if step < -2 and pos < 2:
            h.update(secs=0.0, counted=False)
        elif playing and 0 < step < 2:
            h["secs"] += step
        if path and not h["counted"] and h["secs"] >= min(LEAST, dur / 2 if dur else LEAST):
            h["counted"] = True
            self.add(path)
            return True
        return False

    def phone_plays(self) -> list:
        if not self.phone:
            return []
        try:
            m = os.path.getmtime(self.phone)
        except OSError:
            return []
        if m != self._phone[0]:
            try:
                with open(self.phone) as f:
                    got = [
                        p
                        for p in json.load(f).get("plays", [])
                        if isinstance(p, dict) and isinstance(p.get("path"), str)
                    ]
            except (OSError, ValueError, AttributeError):
                got = []
            self._phone = (m, got)
        return self._phone[1]

    def by_album(self, lib) -> dict:
        """Album index -> (plays, the newest play's time), for the albums played, the phone's streamed plays too."""
        out: dict = {}
        for p in self.plays + self.phone_plays():
            hit = lib.by_uri.get(p["path"])
            if hit:
                n, last = out.get(hit[0], (0, 0))
                out[hit[0]] = (n + 1, max(last, p.get("at", 0)))
        return out

    def most_played(self, lib) -> int | None:
        """The most listened album (ties to the one played last), or None before anything has been played."""
        counts = self.by_album(lib)
        return max(counts, key=lambda i: counts[i]) if counts else None
