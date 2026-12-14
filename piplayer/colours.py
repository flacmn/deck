"""Album colours chosen by hand on desktop flacmn (the swatches under an album's cover), sent to the deck so it washes
those albums the same, and sends the same colour on to a phone that streams from it (owner, 2026-11-10).

Desktop flacmn posts every colour it has chosen whenever it reaches the deck (`POST /phone/colours`,
docs/receive-albums.md): the list replaces the last one, so a colour taken off on the computer goes here too. It is
kept in colours.json beside phones.json, which the screen (piplayer) and the phone's server (piplayer.phone) both read:
the screen looks at the file's time at most once a second, so a new colour shows without a restart.

An album is found by its folder as the computer names it ("Artist/Album", as an album sent to the deck is filed), or
else by its artist and title (case, accents, punctuation and a leading "The" ignored), since the deck's drive needn't
be laid out as the computer's library is.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time

from .library import RECEIVED, Album, _fold

FILE = "colours.json"
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
MOST = 5000                        # albums kept from one post


def clean(entries) -> list:
    """What a post may hold: [{"album": "Artist/Album", "artist", "title", "colour": "#rrggbb"}]; anything else in it
    is dropped."""
    out = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("colour"), str) or not COLOUR.fullmatch(e["colour"]):
            continue
        row = {k: str(e.get(k) or "")[:300] for k in ("album", "artist", "title")}
        if row["album"] or (row["artist"] and row["title"]):
            out.append({**row, "colour": e["colour"].lower()})
        if len(out) >= MOST:
            break
    return out


class Chosen:
    def __init__(self, path: str | None):
        self.path = path
        self._at, self._sig = -1.0, None
        self._lock = threading.Lock()           # two posts at once write one after the other
        self._by_dir: dict = {}
        self._by_name: dict = {}

    def put(self, entries) -> int:
        """Keep `entries` (as clean() leaves them) in place of the last list. How many were kept."""
        rows = clean(entries)
        with self._lock:
            if self.path:
                d = os.path.dirname(self.path) or "."
                os.makedirs(d, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".colours-", suffix=".tmp", dir=d)   # its own name per post
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump({"version": 1, "albums": rows}, f, indent=1)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, self.path)
                except BaseException:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise
                self._sig = self._stat()
            self._index(rows)                   # this process has them at once, without reading the file back
        return len(rows)

    def _stat(self):
        """The file's (inode, modified time, size): a replaced file within one mtime tick still differs."""
        try:
            st = os.stat(self.path)
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _index(self, rows: list) -> None:
        self._by_dir = {r["album"].strip("/"): r["colour"] for r in rows if r["album"]}
        self._by_name = {(_fold(r["artist"]), _fold(r["title"])): r["colour"] for r in rows if r["artist"] and r["title"]}

    def _load(self) -> None:
        now = time.monotonic()
        if not self.path or now - self._at < 1:
            return
        self._at = now
        sig = self._stat()
        if sig == self._sig:
            return
        self._sig = sig
        rows = []
        if sig is not None:
            try:
                with open(self.path, encoding="utf-8") as f:
                    rows = clean((json.load(f) or {}).get("albums"))
            except (OSError, ValueError, AttributeError):
                rows = []
        self._index(rows)

    def colour(self, a: Album) -> str:
        """The colour chosen for this album on the computer, "" when none was."""
        self._load()
        if not self._by_dir and not self._by_name:
            return ""
        d = a.dir[len(RECEIVED) + 1:] if a.dir.startswith(RECEIVED + "/") else a.dir
        return self._by_dir.get(d) or self._by_name.get((_fold(a.artist), _fold(a.title)), "")
