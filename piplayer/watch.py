"""Notice new music without a restart: the music folder is looked at every few seconds (a drive plugged in or taken
out, albums copied on or deleted), and once it has stopped changing the library is read again on a background thread.
Only albums that changed are read (the scan's cache), so a second look at a big drive is quick. The main loop takes
the new library with `take()` and hands it to the App (`App.replace_library`). received_dir, where albums sent to the
deck land (docs/receive-albums.md), is watched the same way.

Mounting the drive is the system's job: deploy/99-piplayer-usb.rules mounts a USB drive's first partition at the
music folder as it's plugged in.
"""

from __future__ import annotations

import os
import threading

from .library import Library


def signature(root: str) -> tuple:
    """What changes when music arrives or leaves: the folder's device (a drive mounted or unmounted on it), and each
    folder down two levels (Artist/Album) with its modification time. Cheap: no file is opened."""
    try:
        top = os.stat(root)
    except OSError:
        return ("missing",)
    seen = [top.st_dev, top.st_mtime_ns]
    try:
        with os.scandir(root) as it:
            for e in sorted(it, key=lambda e: e.name):
                if e.name.startswith(".") or not e.is_dir(follow_symlinks=False):
                    continue
                seen.append((e.name, e.stat().st_mtime_ns))
                try:
                    with os.scandir(e.path) as sub:
                        seen.extend(
                            (e.name, s.name, s.stat().st_mtime_ns)
                            for s in sub
                            if not s.name.startswith(".") and s.is_dir(follow_symlinks=False)
                        )
                except OSError:
                    continue
    except OSError:
        pass
    return tuple(seen)


class DriveWatch:
    """Reads the library again when the music folder changes. `status` is what to show meanwhile ("" when idle)."""

    def __init__(
        self, root: str, cache: str | None, every: float = 5.0, settle: float = 3.0, received: str | None = None
    ):
        self.root, self.cache, self.every, self.settle, self.received = root, cache, every, settle, received
        self.status = ""
        self._fresh: Library | None = None
        self._last = self.signature()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="drive-watch", daemon=True)

    def start(self) -> DriveWatch:
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def take(self) -> Library | None:
        """The library read since the last call, or None."""
        with self._lock:
            lib, self._fresh = self._fresh, None
        return lib

    def signature(self) -> tuple:
        return (signature(self.root), signature(self.received) if self.received else ())

    def check(self) -> bool:
        """Look once; read the library again if the folder changed and has settled. True if it was read."""
        now = self.signature()
        if now == self._last:
            return False
        while not self._stop.wait(self.settle):  # still copying: wait until two looks agree
            later = self.signature()
            if later == now:
                break
            now = later
        if self._stop.is_set():
            return False
        self._last = now
        self.status = "Reading albums…"

        def progress(n, total):
            self.status = f"Reading {n} of {total} albums…"

        try:
            if os.path.isdir(self.root) or (self.received and os.path.isdir(self.received)):
                lib = Library.scan(self.root, self.cache, progress, self.received)
            else:
                lib = Library(self.root, [], received=self.received)
        finally:
            self.status = ""
        with self._lock:
            self._fresh = lib
        return True

    def _run(self):
        while not self._stop.wait(self.every):
            try:
                self.check()
            except Exception as e:  # a drive pulled out mid-read: try again next time
                self.status = ""
                print(f"piplayer: couldn't read the library again ({e})", flush=True)
