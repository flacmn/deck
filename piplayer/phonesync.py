"""The phone's plays and playlists, kept here so one listening history follows the owner (2026-11-26, the streaming
review against Navidrome): the same calls the phone already makes to desktop flacmn (the flacmn-mobile repo's
docs/receive-from-desktop.md, "Keeping the phone in step"), answered for the songs this player streams.

- `POST /phone/plays` {"plays": [{"dir", "path", "at"}]} -> {"added": n}: the phone's plays of songs streamed from
  here. Kept in phone-plays.json beside the library's cache, as the song's path in the library, so the deck's Most
  listened counts them (plays.Plays reads the file beside its own).
- `GET /phone/playlists` and `PUT /phone/playlists`: the phone's playlists of songs streamed from here, merged as
  desktop flacmn merges them (the newer edit wins; a deletion newer than the last change deletes). Every song a
  phone streams from here is here, so there are no songs only one side has to keep in place.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time

KEEP = 20000


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


class PhonePlays:
    """phone-plays.json: {"version": 1, "plays": [{"path", "at", "device"}]}, path as plays.Plays keeps it."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        return [p for p in _read(self.path).get("plays", []) if isinstance(p, dict) and isinstance(p.get("path"), str)]

    def add(self, device: str, plays: list[tuple[str, int]]) -> int:
        """Keep these (path, at) plays; those already kept are ignored. How many were new."""
        with self._lock:
            have = self.all()
            seen = {(p["path"], int(p.get("at", 0))) for p in have}
            new = []
            for path, at in plays:
                if (path, at) not in seen:
                    seen.add((path, at))
                    new.append({"path": path, "at": at, "device": device})
            if new:
                kept = sorted(have + new, key=lambda p: p.get("at", 0))[-KEEP:]
                _write(self.path, {"version": 1, "plays": kept})
            return len(new)


class Playlists:
    """playlists.json beside phones.json: {"playlists": [{"id", "name", "updated", "tracks": [{"dir", "path"}]}],
    "deleted": {id: [updated, when deleted here]}} (deletions kept so a phone that hasn't heard doesn't bring one back)."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        return [p for p in _read(self.path).get("playlists", []) if isinstance(p, dict) and p.get("id")]

    def merge(self, theirs: list) -> list[dict]:
        """The phone's playlists (docs/receive-from-desktop.md: no id = new; newer `updated` wins; `deleted` newer than
        the last change deletes), then all of this side's after the merge."""
        with self._lock:
            data = _read(self.path)
            mine = {p["id"]: p for p in data.get("playlists", []) if isinstance(p, dict) and p.get("id")}
            deleted = {k: v for k, v in (data.get("deleted") or {}).items()           # id -> [updated, told since]
                       if isinstance(v, list) and len(v) == 2}
            for t in theirs:
                if not isinstance(t, dict):
                    continue
                updated = int(t.get("updated") or time.time())
                pid = str(t.get("id") or "")
                if t.get("deleted"):
                    if pid in mine and updated >= int(mine[pid].get("updated", 0)):
                        del mine[pid]
                        deleted[pid] = [updated, time.time()]
                    continue
                tracks = [{"dir": str(s.get("dir", "")), "path": str(s.get("path", ""))}
                          for s in t.get("tracks") or [] if isinstance(s, dict)]
                name = str(t.get("name") or "Playlist")[:200]
                if not pid:
                    pid = secrets.token_hex(4)
                    while pid in mine:
                        pid = secrets.token_hex(4)
                elif pid in deleted and pid not in mine and updated <= deleted[pid][0]:
                    continue                                        # deleted here after the phone's last change
                elif pid in mine and updated < int(mine[pid].get("updated", 0)):
                    continue                                        # this side's is newer: it stands
                mine[pid] = {"id": pid, "name": name, "updated": updated, "tracks": tracks}
            out = sorted(mine.values(), key=lambda p: p["name"].lower())
            cutoff = time.time() - 90 * 86400                       # deletions are told for 90 days
            _write(self.path, {"version": 1, "playlists": out,
                               "deleted": {k: v for k, v in deleted.items() if v[1] > cutoff}})
            return out
