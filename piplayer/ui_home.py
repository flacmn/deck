"""Home, and what hangs off it: switching off, room correction, the pairing code."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time


from .look import (
    PAPER,
    CHARCOAL,
    Ink,
)

from . import layout
from .config import PAIR_SENTENCE, spaced_code
from .layout import H


class HomeMixin:
    """Home, and what hangs off it: switching off, room correction, the pairing code. (mixed into ui.App)"""

    def draw_pair(self, t):
        """Pair a device: the deck's name, the code large, the address, and what to do with them. Plain text."""
        g = self.g
        ink = self.ground_ink()
        y0 = self.head("Pair a device")
        g.hline(0, layout.W, y0 - 1, ink.line)
        code = self.pairing_code()
        if not code:
            g.text("The phone service isn't running", layout.W / 2, H / 2, 15, ink.ink, align="center")
            return
        cx = layout.W / 2
        g.text(self.name.strip() or "Deck", cx, y0 + 34, 18, ink.ink, bold=True, align="center", maxw=layout.W - 40)
        g.text(spaced_code(code), cx, y0 + 98, 64, ink.ink, bold=True, align="center")
        if addr := self.address():
            g.text(addr, cx, y0 + 160, 16, ink.ink2, align="center", maxw=layout.W - 40)
        g.text(PAIR_SENTENCE, cx, y0 + 200, 14, ink.ink, align="center", maxw=layout.W - 40)

    def draw_off_failed(self):
        """Switching off failed: said large on Home for a while, so nobody unplugs a running Pi."""
        if time.monotonic() - self._off_failed_at > 10:
            return
        g = self.g
        g.rect(30, H / 2 - 45, layout.W - 60, 90, CHARCOAL, r=2)
        g.text("Couldn't switch off", layout.W / 2, H / 2 - 14, 26, PAPER, bold=True, align="center")
        g.text("Leave it plugged in", layout.W / 2, H / 2 + 20, 15, PAPER, align="center")

    # -- the pairing code piplayer.phone shows, so a phone can pair without a computer to read the log
    def pairing_code(self) -> str:
        """The code, while piplayer.phone runs; "" otherwise. Read at most once a second."""
        now = time.monotonic()
        if not self.code_file or now - self._code_at < 1:
            return self._code
        self._code_at, self._code = now, ""
        try:
            with open(self.code_file) as f:
                code, _, pid = f.read().strip().partition(" ")
            if pid:
                os.kill(int(pid), 0)  # a service that died leaves its file behind
            if len(code) == 6 and code.isdigit():
                self._code = code
        except (OSError, ValueError):
            pass
        return self._code

    def paired(self) -> bool:
        """A phone is paired (phones.json lists one); read at most every 2 s. False when the file can't be read."""
        now = time.monotonic()
        if self.pairings_file and now - self._paired_at >= 2:
            self._paired_at, self._paired = now, False
            try:
                with open(self.pairings_file, encoding="utf-8") as f:
                    self._paired = bool(json.load(f).get("phones"))
            except (OSError, ValueError, AttributeError):
                pass
        return self._paired

    def address(self) -> str:
        """This deck's address on the home network and the phone service's port ("192.168.1.20:8780"), for desktop
        flacmn's "Type its address"; read at most every 30 s."""
        now = time.monotonic()
        if now - self._addr_at >= 30:
            self._addr_at, self._addr = now, ""
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing address
                    self._addr = f"{s.getsockname()[0]}:{self.phone_port}"
            except OSError:
                pass
        return self._addr

    # -- room correction (piplayer/room/chain.py): on or off from Home, once the phone has tuned the room
    def room_state(self) -> tuple[bool, bool]:
        """(a correction is saved, it is on), from the state file the room service and this screen share."""
        if self.room is None:
            return False, False
        now = time.monotonic()
        if self._room is None or now - self._room_at >= 1:
            self._room_at = now
            try:
                self._room = (self.room.saved(), self.room.on)
            except Exception:
                self._room = (False, False)
        return self._room

    OFF_WAIT = 5.0  # seconds the "Push again" stays for

    def off_asked(self) -> bool:
        return time.monotonic() - self._off_asked < self.OFF_WAIT

    def switch_off(self):
        """The first push asks; the second (within OFF_WAIT) stops the music and switches the Pi off. The command is
        watched: "Unplug" is said only once systemctl has taken it; if it fails, doesn't
        answer within off_wait, or the Pi is still up off_grace after, the deck goes back to Home and says "Couldn't
        switch off" large."""
        if self.switching_off:
            return
        if not self.off_asked():
            self._off_asked = time.monotonic()
            return
        self.switching_off, self.off_accepted = True, False
        try:
            if self.player.playing:
                self.player.toggle()
        except Exception:  # a player that isn't answering shouldn't stop the Pi switching off
            pass
        try:
            proc = subprocess.Popen(
                self.power_off, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError:
            return self.off_failed()

        def watch():
            try:
                rc = proc.wait(timeout=self.off_wait)
            except Exception:  # no answer in time (or no process to wait on)
                rc = None
            if rc != 0:
                return self.off_failed()
            self.off_accepted = True
            time.sleep(self.off_grace)  # the Pi going down ends this program long before
            if self.switching_off:
                self.off_failed()

        threading.Thread(target=watch, daemon=True, name="switch-off").start()

    def off_failed(self):
        self.switching_off = self.off_accepted = False
        self._off_asked = -100.0
        self._off_failed_at = self.touched = time.monotonic()
        self.stack = (
            [{"v": "home", "i": self.items().index("off") if "off" in self.items() else 0}]
            if self.stack[0]["v"] == "home"
            else self.stack[:1]
        )

    def room_toggle(self):
        """Switch it in the background: CamillaDSP and MPD each take a moment, and the screen keeps drawing."""
        if self.room is None or self.room_busy:
            return
        self.room_busy = True

        def go():
            try:
                self.room.toggle()
                self.room_said = ""
            except Exception as exc:  # chain.ChainError, or MPD gone: said on Home for a while
                self.room_said = str(exc)
            finally:
                self._room, self.room_busy = None, False
                self._room_said_at = time.monotonic()

        threading.Thread(target=go, daemon=True, name="room-switch").start()

    def draw_switching_off(self):
        """The last screen. "Unplug" only once systemctl has taken the command (switch_off)."""
        g, ink = self.g, self.ground_ink()
        g.text("Switching off", layout.W / 2, H / 2 - 14, 26, ink.ink, bold=True, align="center")
        g.text(
            "Unplug when the green light stops" if self.off_accepted else "One moment…",
            layout.W / 2,
            H / 2 + 18,
            14,
            ink.ink2,
            align="center",
        )

    def now_bar(self, ink: Ink):
        g, p = self.g, self.player
        a = p.current_album
        y = H - 51
        g.hline(0, layout.W, y, ink.line)
        cy = y + 25
        if not a:
            g.text("Nothing playing", 14, cy, 12, ink.ink2)
            return
        self.art.draw(p.album, 14, cy - 17, 34)
        right = layout.W - 14 - 18
        g.icon("pause" if p.playing else "play", right, cy, ink.ink)
        qw = g.quality(a, right - 10, cy, ink, align="right", fmt=False)
        tw = right - 10 - qw - 10 - 58
        g.text(a.tracks[p.track].title, 58, cy - 8, 13, ink.ink, maxw=tw)
        g.text(f"{a.artist} · {a.title}", 58, cy + 8, 11, ink.ink2, maxw=tw)

    def draw_home(self, t):
        g = self.g
        ink = self.ground_ink()
        idle = self.player.current_album is None  # nothing playing: no bar, the logo and menu fill the screen
        mid = H / 2 if idle else 135
        half = layout.W / 2  # the logo's half and the menu's, however wide the screen
        g.vline(half, 0, H if idle else 270, ink.line)
        logo = self.logo(ink.ink)
        lh = logo.h / g.k
        # the flacmn mark alone, centred on the middle line (above the now-playing bar when there is one): no albums
        # count under it; only what a drive being read is doing is said there
        top = mid - lh / 2
        logo.draw(g.s, g.P(half / 2 - logo.w / g.k / 2), g.P(top), t)
        if self.reading:
            g.text(self.reading, half / 2, top + lh + 10 + 8, 11, ink.ink2, align="center", maxw=220)
        if (code := self.pairing_code()) and not self.paired():  # first run only; after, it lives in Pair a device
            cy = H - 90 if idle else 190
            w = half - 28
            g.text("Pair your phone", 14, cy, 12, ink.ink, bold=True, maxw=w)
            g.text("Type this code on your phone: flacmn › Devices.", 14, cy + 17, 10, ink.ink2, maxw=w)
            g.text(f"{code[:3]} {code[3:]}", 14, cy + 38, 16, ink.ink, bold=True, mono=True)
            addr = self.address()  # desktop's Send Music asks for the address as well
            g.text(f"Ready at {addr}" if addr else "Ready", 14, cy + 58, 10, ink.ink2, maxw=w)
        names = {
            "now": ("Now playing", "play"),
            "artists": ("Artists", "artist"),
            "albums": ("Albums", "disc"),
            "stats": ("Library stats", "stats"),
            "pair": ("Pair a device", "pair"),
            "room": ("Tune your room", "room"),
            "look": ("Appearance", "look"),
            "off": ("Switch off", "power"),
        }
        self.rx0, self.rx1 = half + 1, layout.W
        mx = half + 15
        it, rh = self.items(), 37
        y0 = mid - rh * min(len(it), 7) / 2  # seven rows show; the rest scroll

        def row(k, y, cy, ink):
            name, ic = names[it[k]]
            g.icon(ic, mx, cy, ink.ink2)
            if it[k] in ("room", "look"):  # a setting: its state on the right, in mono
                if it[k] == "room":
                    state = "…" if self.room_busy else ("On" if self.room_state()[1] else "Off")
                else:
                    state = self.appearance.capitalize()
                g.text(state, layout.W - 14, cy, 11, ink.ink, align="right", mono=True)
                g.text(name, mx + 28, cy, 16, ink.ink, maxw=layout.W - 14 - mx - 28 - 46)
            elif it[k] == "off" and self.off_asked() and k == self.cur["i"]:
                g.text("Push again", layout.W - 14, cy, 11, ink.ink, align="right", mono=True)
                g.text(name, mx + 28, cy, 16, ink.ink, maxw=layout.W - 14 - mx - 28 - 90)
            else:
                g.text(name, mx + 28, cy, 16, ink.ink)

        self.rows(len(it), self.cur["i"], y0, rh, 7, row, ink)
        if self.room_said and time.monotonic() - self._room_said_at < 8:  # why it didn't switch
            g.text(self.room_said, half + half / 2, H - 10 if idle else 262, 9, ink.ink2, align="center", maxw=232)
        if not idle:
            self.now_bar(ink)
