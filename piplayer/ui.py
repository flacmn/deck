"""The screens, ported from the mockup: Home, Albums, Album, Now playing and Library stats, on a 480 x 320 canvas.

Everything is laid out in the mockup's CSS pixels and multiplied by `k` when drawn, so the same layout renders crisply
at 1x on the player's panel and at 2x in a development window on a Retina Mac.
"""
from __future__ import annotations

import io
import math
import os
import socket
import subprocess
import threading
import time
from collections import OrderedDict

import numpy as np
import pygame

from .library import Library, load_cover_bytes, human_size, shown, title_key, card_foot
from .logo import Logo
from .look import (contrast, HEROS, HEROS_BOLD, MONO, PAPER, CHARCOAL, PLAIN, Ink, Washes, album_colour, hexc, ink_on,
                   paper, read_appearance, set_no_cover, with_units, write_appearance)
from .player import Player
from .plays import Plays
from .scope import XY
from .wave import Waves, bars

W, H = 480, 320


def set_width(w: float):
    """Lay out at this many units across (H stays 320), so a wider screen than 3:2 (the deck's 800 x 480 is 5:3) is
    filled rather than letterboxed. Every screen reads W when it draws."""
    global W
    W = max(480, round(w))

# lossless and hi-res are both high quality, and shown alike: neither is ranked above the other. A dot and a word
# (owner, 2026-10-27), green for lossless and hi-res, grey for lossy (look.Ink.good)
Q = {"lossless": ("Lossless",), "hires": ("Hi-res",), "lossy": ("Compressed",)}


def fmt_time(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def initials(s: str) -> str:
    return "".join(w[0] for w in s.split() if w)[:2].upper()


class Gfx:
    """Drawing in layout pixels. Text is placed by the vertical centre of its line, which is how the mockup's
    flex rows line it up. Words are TeX Gyre Heros; `mono` sets IBM Plex Mono, for labels, formats, times and counts."""

    def __init__(self, surf: pygame.Surface, k: float, fonts: dict | None = None):
        self.s, self.k = surf, k
        self._fonts: dict = {} if fonts is None else fonts

    def font(self, size: float, bold=False, mono=False) -> pygame.font.Font:
        key = (size, bold, mono)
        if key not in self._fonts:
            path = MONO if mono else HEROS_BOLD if bold else HEROS
            try:
                self._fonts[key] = pygame.font.Font(path, max(1, round(size * self.k)))
            except (OSError, pygame.error):                        # the bundled fonts are missing: the system's
                self._fonts[key] = pygame.font.SysFont(None, max(1, round(size * self.k * 1.3)), bold=bold)
        return self._fonts[key]

    def P(self, v: float) -> int:
        return round(v * self.k)

    def rect(self, x, y, w, h, c, r=0, line=0):
        """A filled rectangle, or with `line` an outline that many units thick."""
        pygame.draw.rect(self.s, c, (self.P(x), self.P(y), max(1, self.P(x + w) - self.P(x)),
                                     max(1, self.P(y + h) - self.P(y))), max(1, self.P(line)) if line else 0,
                         border_radius=self.P(r))

    def hline(self, x0, x1, y, c):
        self.rect(x0, y, x1 - x0, 1 / self.k, c)

    def vline(self, x, y0, y1, c):
        self.rect(x, y0, 1 / self.k, y1 - y0, c)

    def dot(self, x, cy, r, c, ring=False):
        pygame.draw.circle(self.s, c, (self.P(x), self.P(cy)), max(1, self.P(r)), max(1, self.P(1.2)) if ring else 0)

    def blit_at(self, surf, x, y):
        self.s.blit(surf, (self.P(x), self.P(y)))

    def fit(self, text: str, size, maxw, bold=False, mono=False) -> str:
        f = self.font(size, bold, mono)
        lim = maxw * self.k
        if f.size(text)[0] <= lim:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if f.size(text[:mid].rstrip() + "…")[0] <= lim:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo].rstrip() + "…"

    def width(self, text, size, bold=False, mono=False) -> float:
        return self.font(size, bold, mono).size(text)[0] / self.k

    def text(self, text, x, cy, size, c=CHARCOAL, bold=False, maxw=None, align="left", mono=False) -> float:
        if maxw is not None:
            text = self.fit(text, size, maxw, bold, mono)
        img = self.font(size, bold, mono).render(text, True, c)
        w = img.get_width() / self.k
        if align == "right":
            x -= w
        elif align == "center":
            x -= w / 2
        self.s.blit(img, (self.P(x), round(cy * self.k - img.get_height() / 2)))
        return w

    # small icons in 24-unit boxes drawn at `size`, strokes 1.75 as desktop's (js/ui.js); play and pause filled
    def icon(self, name, x, cy, c=CHARCOAL, size=18):
        u = size / 24
        y = cy - size / 2
        p = lambda a, b: (self.P(x + a * u), self.P(y + b * u))
        if name == "play":
            pygame.draw.polygon(self.s, c, [p(8, 5), p(8, 19), p(19, 12)])
        elif name == "pause":
            self.rect(x + 7 * u, y + 5 * u, 4 * u, 14 * u, c)
            self.rect(x + 13 * u, y + 5 * u, 4 * u, 14 * u, c)
        elif name == "disc":
            pygame.draw.circle(self.s, c, p(12, 12), self.P(9 * u), max(1, self.P(1.75 * u)))
            pygame.draw.circle(self.s, c, p(12, 12), self.P(2.5 * u), max(1, self.P(1.75 * u)))
        elif name == "stats":
            for bx, top in ((5, 11), (12, 5), (19, 14)):
                pygame.draw.line(self.s, c, p(bx, 20), p(bx, top), max(1, self.P(1.75 * u)))
        elif name == "room":                        # a curve with its peak cut: room correction
            pts = [p(2 + i * 2, 12 - 6 * math.sin(i * 0.9) * (0.4 if 2 <= i <= 4 else 1)) for i in range(11)]
            pygame.draw.lines(self.s, c, False, pts, max(1, self.P(1.75 * u)))
        elif name == "look":                        # a circle half filled: light and dark
            pygame.draw.circle(self.s, c, p(12, 12), self.P(8 * u), max(1, self.P(1.75 * u)))
            pygame.draw.circle(self.s, c, p(12, 12), self.P(8 * u), 0, draw_top_right=True, draw_bottom_right=True)
        elif name == "power":                       # the power symbol: a ring open at the top, a bar through the gap
            w = max(1, self.P(1.75 * u))
            pygame.draw.arc(self.s, c, (self.P(x + 4 * u), self.P(y + 5 * u), self.P(16 * u), self.P(16 * u)),
                            math.radians(125), math.radians(415), w)
            pygame.draw.line(self.s, c, p(12, 3), p(12, 12), w)
        elif name == "image":                       # desktop's outline image icon: an album without a cover
            w = max(1, self.P(1.75 * u))
            pygame.draw.rect(self.s, c, (self.P(x + 3 * u), self.P(y + 3 * u), self.P(18 * u), self.P(18 * u)), w,
                             border_radius=self.P(2 * u))
            pygame.draw.circle(self.s, c, p(9, 9), self.P(2 * u), w)
            pygame.draw.lines(self.s, c, False, [p(21, 15), p(16, 10), p(5, 21)], w)
        elif name == "shuffle":                     # desktop's shuffle: two crossing arrows
            w = max(1, self.P(1.75 * u))
            pygame.draw.lines(self.s, c, False, [p(4, 7), p(8, 7), p(16, 17), p(20, 17)], w)
            pygame.draw.lines(self.s, c, False, [p(4, 17), p(8, 17), p(16, 7), p(20, 7)], w)
            pygame.draw.lines(self.s, c, False, [p(17, 4), p(20, 7), p(17, 10)], w)
            pygame.draw.lines(self.s, c, False, [p(17, 14), p(20, 17), p(17, 20)], w)
        elif name == "artist":                      # a head and shoulders
            pygame.draw.circle(self.s, c, p(12, 8), self.P(4 * u), max(1, self.P(1.75 * u)))
            pygame.draw.arc(self.s, c, (self.P(x + 4 * u), self.P(y + 14 * u), self.P(16 * u), self.P(14 * u)),
                            0.05, 3.09, max(1, self.P(1.75 * u)))

    def quality(self, a, x, cy, ink: Ink, align="left", size=10, fmt=True, maxw=None) -> float:
        """An album's quality as a dot and its word (Hi-res, Lossless or Compressed: `shown`), in mono, with its format
        (and units) after it, then where it came from and what the check found: "Lossless · FLAC 24 bit 96 kHz ·
        Upscaled from a CD"."""
        q, word, note = shown(a)
        text = " · ".join(t for t in (word, with_units(a.fmt) if fmt else "", note) if t)
        if maxw is not None:
            text = self.fit(text, size, maxw - 10, mono=True)
        w = self.width(text, size, mono=True) + 10
        x0 = x - w if align == "right" else x
        self.dot(x0 + 3, cy, 3, ink.good(q))
        self.text(text, x0 + 10, cy, size, ink.ink2, mono=True)
        return w


class Art:
    """Album covers, decoded on first use and kept at the sizes the screens ask for, with square corners (as on the
    phone and desktop). Albums without a cover get a tile in their colour (off-white or charcoal, as the appearance)
    with desktop's image icon."""

    def __init__(self, lib: Library, g: Gfx, keep: int = 200):
        self.lib, self.g, self.keep = lib, g, keep
        self.cache: OrderedDict = OrderedDict()
        self.raw: OrderedDict = OrderedDict()

    def _image(self, ai):
        if ai in self.raw:
            self.raw.move_to_end(ai)
            return self.raw[ai]
        a = self.lib.albums[ai]
        img = None
        data = load_cover_bytes(self.lib, a.cover)
        if data:
            try:
                img = pygame.image.load(io.BytesIO(data))
                w, h = img.get_size()
                m = max(256, round(120 * self.g.k)) / max(w, h)
                if m < 1:                                   # keep a modest master copy: the largest cover is 120 units
                    size = (max(1, round(w * m)), max(1, round(h * m)))
                    try:
                        img = pygame.transform.smoothscale(img, size)
                    except ValueError:                      # palette images can't be smoothscaled
                        img = pygame.transform.scale(img, size)
            except Exception:
                img = None
        self.raw[ai] = img
        if len(self.raw) > 24:
            self.raw.popitem(last=False)
        return img

    def draw(self, ai, x, y, size) -> bool:
        """The album's cover, or its tile; True when a cover image was drawn."""
        g = self.g
        a = self.lib.albums[ai]
        # a tile without a cover is its album's colour, which can change (a colour chosen on desktop flacmn arrives)
        key = (ai, size, album_colour(a))
        if key not in self.cache:
            px = g.P(size)
            tile = pygame.Surface((px, px), pygame.SRCALPHA)
            img = self._image(ai)
            if img is not None:
                w, h = img.get_size()
                side = min(w, h)                             # object-fit: cover
                crop = img.subsurface(((w - side) // 2, (h - side) // 2, side, side))
                try:
                    tile.blit(pygame.transform.smoothscale(crop, (px, px)), (0, 0))
                except ValueError:
                    tile.blit(pygame.transform.scale(crop, (px, px)), (0, 0))
            else:                                            # desktop's outline image icon, in the tile's ink
                colour = hexc(album_colour(a))
                tile.fill((*colour, 255))
                Gfx(tile, g.k, g._fonts).icon("image", size * 0.35, size / 2, ink_on(colour), size=size * 0.3)
            self.cache[key] = (tile, img is not None)
            if len(self.cache) > self.keep:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(key)
        tile, drawn = self.cache[key]
        g.s.blit(tile, (g.P(x), g.P(y)))
        return drawn


class App:
    """Navigation and drawing. The knobs, as in the mockup:
    left: turn = volume, push = play/pause, twice = next track, three times = back; held while the right turns: jump
    by letter in a long list;
    right: turn = scroll (seek while playing), push = select (scope style while playing), hold = back.

    The screens in the watercolour design (look.py): Albums and Artists are cards, each its album's cover; an album's
    page and Now playing are washed in its colour; everything else (Home, the card grids, Library stats) is on the
    ground: the loaded album's colour, else off-white or charcoal (light or dark). Albums opens on the most listened
    album and Artists on the most listened artist, once, as on desktop flacmn (plays.py)."""

    BAND = 55.2                                 # five bands under a list's head

    def __init__(self, lib: Library, player: Player, scope, surf: pygame.Surface, k: float, idle: float = 30, plays: Plays | None = None, code_file: str | None = None, room=None,
                 look_file: str | None = None, appearance: str = "light", waves: Waves | None = None):
        self.lib, self.player, self.scope = lib, player, scope
        self.waves = waves if waves is not None else Waves(None)   # songs' shapes for Now playing's scrubber
        self.plays = plays if plays is not None else Plays(None)
        self.g = Gfx(surf, k)
        self.art = Art(lib, self.g)
        self.washes = Washes()
        self.paper = paper(surf.get_size())
        self._logos: dict = {}
        self.stack = [{"v": "home", "i": 0}]
        self.opened: set = set()                # Albums and Artists open on the most listened once, then where left
        self.xy = False                         # kept equal to scope_tab (the 2D scope is the only scope now)
        self.scope_tab = False                  # now playing: the cover and scrubber, or the 2D (XY) scope
        self.asleep = False                     # the sleep screen: the XY scope alone, after `idle` s untouched
        self.idle = idle                        # seconds without a knob before the screen sleeps to the scope (0: never)
        self.touched = time.monotonic()
        self.xyd = XY()
        self.note = ""
        self.reading = ""                       # what DriveWatch is doing ("Reading the library… 3 of 40 albums"), if anything
        self._turned = 0.0
        self._streak = 0
        self.left_down = False                  # the left knob held (a chord with the right: jump by letter)
        self._chorded = False                   # the right turned while it was held: its release isn't a push
        self._clicks, self._click_at = 0, 0.0   # the left knob's clicks so far: 1 play/pause, 2 next, 3 back
        self.click_gap = 0.35                   # seconds between clicks that make a double or triple click
        self.letter, self._letter_at = "", 0.0  # the letter jumped to, shown big for a moment
        self.code_file = code_file              # where piplayer.phone writes the pairing code ("123456 <pid>")
        self._code, self._code_at = "", -1.0
        self.room = room                        # room/chain.Chain: Home's Room correction switch, once a correction is saved
        self._room, self._room_at = None, -1.0  # (saved, on), read at most once a second
        self.room_busy = False                  # switching in the background (CamillaDSP and MPD take a moment)
        self.room_said, self._room_said_at = "", 0.0
        # Switch off (owner, 2026-11-27: "can we add a switch off"): a first push asks, a second within OFF_WAIT
        # switches the Pi off cleanly, so unplugging it can't leave a file half saved (its Wi-Fi was lost that way)
        self._off_asked = -100.0
        self.switching_off = False
        self.power_off = ["sudo", "-n", "systemctl", "poweroff"]
        self.off_accepted = False               # systemctl took it: only now is "Unplug" said
        self.off_wait, self.off_grace = 20.0, 90.0   # s for the command to answer, then for the Pi to go down
        self._off_failed_at = -100.0            # "Couldn't switch off", shown large on Home for a while
        self._held_at = -100.0                  # the right knob's last hold: a second within HOME_HOLD goes Home
        self._vol_at = -100.0                   # the volume last turned: "Volume 42" shown big for a moment
        self._look_at = -100.0                  # Appearance pushed while an album's wash covers it: said for a moment
        self.phone_port = 8780                  # the phone service's port, said on Home with the address
        self._addr, self._addr_at = "", -100.0
        self.look_file = look_file              # light or dark, kept between starts (look.read_appearance)
        self._appearance_default = appearance
        self._appearance, self._appearance_at = read_appearance(look_file, appearance), time.monotonic()
        set_no_cover(self._appearance)

    def replace_library(self, lib: Library):
        """Use a library read again (a drive plugged in, albums added). What's playing carries on, found by its folder;
        a screen of albums or artists goes back to Home, since the lists have changed under it."""
        playing = self.player.current_album
        self.lib = self.player.lib = lib
        self.art = Art(lib, self.g)
        if playing is not None:
            self.player.album = next((i for i, a in enumerate(lib.albums) if a.dir == playing.dir), None)
        self.stack = [s for s in self.stack if s["v"] in ("home", "now", "stats")] or [{"v": "home", "i": 0}]

    @property
    def cur(self):
        return self.stack[-1]

    def items(self):
        v = self.cur["v"]
        if v == "home":
            # no Recently added (owner, 2026-11-10: "get rid of the recently added")
            return (["now", "artists", "albums", "stats", "look"] + (["room"] if self.room_state()[0] else [])
                    + ["off"])
        if v == "albums":
            return self.album_order()
        if v == "artists":
            return self.artists()
        if v == "artist":
            return self.artists()[self.cur["ar"]][1]
        if v == "album":
            n = len(self.lib.albums[self.cur["al"]].tracks)
            return ["play"] + (["shuffle"] if n > 1 else []) + list(range(n))
        return []

    # -- most listened
    def most_listened(self) -> int | None:
        if getattr(self, "_most_for", None) != (len(self.plays.plays), id(self.lib.albums)):
            self._most = self.plays.most_played(self.lib)
            self._most_for = (len(self.plays.plays), id(self.lib.albums))
        return self._most

    def artist_album(self, albums: list) -> int:
        """The album an artist is shown by: their most listened, else their first."""
        counts = self.plays.by_album(self.lib) if self.plays.plays else {}
        return max(albums, key=lambda i: (counts.get(i, (0, 0)), -albums.index(i)))

    def first_place(self, view: str) -> int:
        """Where Albums or Artists opens the first time: on the most listened album or artist (owner, 2026-11-03)."""
        most = self.most_listened()
        if most is None:
            return 0
        if view == "albums":
            return self.album_order().index(most)
        counts = self.plays.by_album(self.lib)
        ar = self.artists()
        return max(range(len(ar)), key=lambda k: sum(counts.get(i, (0, 0))[0] for i in ar[k][1]))

    # -- light and dark, and the ground every screen but an album's own is drawn on
    @property
    def appearance(self) -> str:
        """"light" or "dark": read again from its file at most once a second, so the phone service can change it."""
        now = time.monotonic()
        if self.look_file and now - self._appearance_at >= 1:
            self._appearance_at = now
            self._appearance = read_appearance(self.look_file, self._appearance)
            set_no_cover(self._appearance)
        return self._appearance

    @appearance.setter
    def appearance(self, mode: str):
        if mode in PLAIN:
            self._appearance, self._appearance_at = mode, time.monotonic()
            set_no_cover(mode)
            try:
                write_appearance(self.look_file, mode)
            except OSError:
                pass

    def home_colour(self) -> str | None:
        """The wash behind Home, Albums, Artists and the rest: the album loaded (playing or paused); None with
        nothing loaded, when the ground is off-white or charcoal (owner, 2026-11-25: no most-listened fallback)."""
        a = self.player.current_album
        return album_colour(a) if a is not None else None

    def ground(self) -> str:
        return self.home_colour() or PLAIN[self.appearance]

    def ground_ink(self) -> Ink:
        """Words and lines on the ground: charcoal on off-white, else the ground's own ink."""
        colour = self.home_colour()
        if colour is None and self.appearance == "light":
            return Ink()
        return Ink(self.ground())

    def listen(self):
        """Count the song playing as played once it has been listened to long enough (plays.py)."""
        a = self.player.current_album
        path = a.tracks[self.player.track].path if a is not None and 0 <= self.player.track < len(a.tracks) else None
        self.plays.listen(path, self.player.pos, self.player.dur, self.player.playing)

    # -- the knobs
    def wake(self) -> bool:
        """A knob touched: True when it only woke the screen (that touch does nothing else)."""
        self.touched = time.monotonic()
        if self.asleep:
            self.asleep = False
            return True
        return False

    def right_turn(self, d: int):
        if self.wake():
            return
        if self.left_down and self.letter_jump(d):
            self._chorded = True
            return
        now = time.monotonic()
        gap, self._turned = now - self._turned, now
        # a click within 150 ms of the last builds the spin up; a slower one eases it down (a pause ends it), so speed
        # follows how fast the knob turns (it took 6 clicks under 80 ms each before, which felt slow)
        self._streak = self._streak + 1 if gap < 0.15 else (self._streak // 2 if gap < 0.4 else 0)
        t = self.cur
        if t["v"] == "now":
            self.player.seek_by(d * 10)
            return
        n = len(self.items())
        if not n:
            return
        # turned slowly, one at a time; spun, 2, 4 then 8 a click to fly through a long list
        step = 1 if self._streak < 3 or n < 40 else (2 if self._streak < 6 else 4 if self._streak < 12 else 8)
        t["i"] = max(0, min(n - 1, t["i"] + d * step))

    def right_push(self):
        if self.wake():
            return
        t, it = self.cur, self.items()
        if t["v"] == "now":                     # the cover, or the 2D scope (owner, 2026-11-06)
            self.scope_tab = self.xy = not self.scope_tab
        elif t["v"] == "home" and it[t["i"]] == "room":
            self.room_toggle()
        elif t["v"] == "home" and it[t["i"]] == "look":
            self.appearance = "dark" if self.appearance == "light" else "light"
            if self.home_colour():              # the album's wash hides the change: say what it does (a tester, 8)
                self._look_at = time.monotonic()
        elif t["v"] == "home" and it[t["i"]] == "off":
            self.switch_off()
        elif t["v"] == "home":
            v = it[t["i"]]
            i = 0
            if v in ("albums", "artists") and v not in self.opened:
                self.opened.add(v)
                i = self.first_place(v)
            self.stack.append({"v": v, "i": i})
        elif t["v"] == "albums" and it:
            self.stack.append({"v": "album", "al": it[t["i"]], "i": 0})
        elif t["v"] == "artists" and it:
            self.stack.append({"v": "artist", "ar": t["i"], "i": 0})
        elif t["v"] == "artist" and it:
            self.stack.append({"v": "album", "al": it[t["i"]], "i": 0})
        elif t["v"] == "album":
            x = it[t["i"]]
            if x == "shuffle":                  # the album in a random order (2026-12-09)
                self.player.play_album(t["al"], 0, shuffle=True)
            else:
                self.player.play_album(t["al"], 0 if x == "play" else x)
            self.scope_tab = self.xy = False    # a song started opens on the cover and scrubber (owner, 2026-11-10)
            self.stack.append({"v": "now", "i": 0})

    HOME_HOLD = 2.0                             # s: a second hold of the right knob within this goes straight Home

    def right_hold(self):
        """Back one screen; a second hold soon after (within HOME_HOLD) goes straight to Home, from however deep
        (a user test, 2026-11-30: four holds from Now playing)."""
        if self.wake():
            return
        now = time.monotonic()
        again, self._held_at = now - self._held_at < self.HOME_HOLD, now
        if again:
            self.stack = self.stack[:1]
        elif len(self.stack) > 1:
            self.stack.pop()

    def left_turn(self, d: int):
        if self.wake():
            return
        self.player.volume_by(d * 5)                # 5 points a click (owner, 2026-11-14)
        self._vol_at = time.monotonic()             # "Volume 42", big for a moment (draw_volume)

    def left_push(self):
        if self.wake():
            return
        self.player.toggle()

    def left_down_(self):
        """The left knob pressed (the GPIO knobs and the keyboard's Space say when it goes down and up). Play/pause
        waits for the release, so that holding it while turning the right knob can jump by letter instead."""
        self.left_down, self._chorded = True, False

    def left_up(self):
        """The left knob's click, counted (owner, 2026-11-14): once is play/pause, twice the next track, three times
        back (to the start of the track, or the one before in its first 3 seconds). A single click waits click_gap
        to see whether another follows; a third acts at once."""
        was, self.left_down = self.left_down, False
        if was and not self._chorded:
            if self.asleep and not self._clicks:
                self.wake()                         # the first touch only wakes the screen
            else:
                self.touched = time.monotonic()
                self._clicks, self._click_at = self._clicks + 1, self.touched
                if self._clicks >= 3:
                    self._clicks = 0
                    self.skip(-1)
        self._chorded = False

    def clicks_due(self):
        """Acts on the left knob's clicks once no other follows (called every frame)."""
        if self._clicks and not self.left_down and time.monotonic() - self._click_at > self.click_gap:
            n, self._clicks = self._clicks, 0
            if n == 1:
                self.left_push()
            else:
                self.skip(1)

    def skip(self, d: int):
        """The next track (d 1), or back (d -1): to the start of this one, or the one before in its first 3 s."""
        p = self.player
        if p.current_album is None:
            return
        p.next() if d > 0 else p.previous()          # in the order it plays: shuffled, or the phone's queue

    # -- jump by letter (hold the left knob, turn the right)
    @staticmethod
    def initial(s: str) -> str:
        """The letter a name is filed under: A to Z (accents dropped), "#" for numbers and anything else."""
        import unicodedata
        for ch in unicodedata.normalize("NFKD", s):
            if ch.isalnum():
                c = ch.upper()
                return c if "A" <= c <= "Z" else "#"
        return "#"

    def letters(self) -> list[str] | None:
        """Each row's letter on a list that jumps by letter (Albums by title, Artists by name), else None."""
        import re
        plain = lambda s: re.sub(r"^the\s+", "", re.sub(r"^[^\w]+", "", s.strip()), flags=re.I)   # as title_key
        v = self.cur["v"]
        if v == "albums":
            A = self.lib.albums
            return [self.initial(plain(A[i].title)) for i in self.album_order()]
        if v == "artists":
            return [self.initial(plain(name)) for name, _ in self.artists()]
        return None

    def letter_jump(self, d: int) -> bool:
        """Move to the first row of the next (d > 0) or previous letter. False on a screen without letters."""
        ls = self.letters()
        if not ls:
            return False
        t = self.cur
        i = max(0, min(len(ls) - 1, t["i"]))
        if d > 0:
            j = next((k for k in range(i + 1, len(ls)) if ls[k] != ls[i]), i)
        else:
            j = i
            while j > 0 and ls[j - 1] == ls[i]:            # back to this letter's first row
                j -= 1
            if j == i and j > 0:                          # already there: the previous letter's first row
                j -= 1
                while j > 0 and ls[j - 1] == ls[j]:
                    j -= 1
        t["i"] = j
        self.letter, self._letter_at = ls[j], time.monotonic()
        return True

    def draw_letter(self):
        """The letter jumped to, big in the middle, while the left knob is held and for a moment after."""
        if not self.letter or (not self.left_down and time.monotonic() - self._letter_at > 0.8):
            return
        g = self.g
        g.rect(W / 2 - 50, H / 2 - 50, 100, 100, CHARCOAL, r=2)
        g.text(self.letter, W / 2, H / 2, 72, PAPER, bold=True, align="center")

    def draw_volume(self):
        """"Volume 42 %", big in the middle for a moment after the left knob turns: readable across the room."""
        if time.monotonic() - self._vol_at > 1.5 or not getattr(self.player, "has_mixer", True):
            return
        g = self.g
        g.rect(W / 2 - 130, H / 2 - 40, 260, 80, CHARCOAL, r=2)      # "Volume 100 %" fits
        g.text(f"Volume {self.player.volume} %", W / 2, H / 2, 34, PAPER, bold=True, align="center")

    def draw_look_note(self):
        """Appearance pushed while an album is loaded: its wash covers the screens, so only the small word changed and
        it looked broken (a tester, release 2026-12 test, 8). Says what the setting is for, big, for a moment."""
        if time.monotonic() - self._look_at > 2.5:
            return
        g = self.g
        g.rect(30, H / 2 - 45, W - 60, 90, CHARCOAL, r=2)
        g.text(self.appearance.capitalize(), W / 2, H / 2 - 14, 26, PAPER, bold=True, align="center")
        g.text("With no album loaded", W / 2, H / 2 + 20, 15, PAPER, align="center")

    def draw_off_failed(self):
        """Switching off failed: said large on Home for a while, so nobody unplugs a running Pi."""
        if time.monotonic() - self._off_failed_at > 10:
            return
        g = self.g
        g.rect(30, H / 2 - 45, W - 60, 90, CHARCOAL, r=2)
        g.text("Couldn't switch off", W / 2, H / 2 - 14, 26, PAPER, bold=True, align="center")
        g.text("Leave it plugged in", W / 2, H / 2 + 20, 15, PAPER, align="center")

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
                os.kill(int(pid), 0)                       # a service that died leaves its file behind
            if len(code) == 6 and code.isdigit():
                self._code = code
        except (OSError, ValueError):
            pass
        return self._code

    def address(self) -> str:
        """This deck's address on the home network and the phone service's port ("192.168.1.20:8780"), for desktop
        flacmn's "Type its address"; read at most every 30 s."""
        now = time.monotonic()
        if now - self._addr_at >= 30:
            self._addr_at, self._addr = now, ""
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.connect(("192.0.2.1", 9))         # no packet is sent: this only picks the outgoing address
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

    OFF_WAIT = 5.0                              # seconds the "Push again" stays for

    def off_asked(self) -> bool:
        return time.monotonic() - self._off_asked < self.OFF_WAIT

    def switch_off(self):
        """The first push asks; the second (within OFF_WAIT) stops the music and switches the Pi off. The command is
        watched (a user test, 2026-11-30): "Unplug" is said only once systemctl has taken it; if it fails, doesn't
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
        except Exception:
            pass
        try:
            proc = subprocess.Popen(self.power_off, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        except OSError:
            return self.off_failed()

        def watch():
            try:
                rc = proc.wait(timeout=self.off_wait)
            except Exception:                            # no answer in time (or no process to wait on)
                rc = None
            if rc != 0:
                return self.off_failed()
            self.off_accepted = True
            time.sleep(self.off_grace)                   # the Pi going down ends this program long before
            if self.switching_off:
                self.off_failed()
        threading.Thread(target=watch, daemon=True, name="switch-off").start()

    def off_failed(self):
        self.switching_off = self.off_accepted = False
        self._off_asked = -100.0
        self._off_failed_at = self.touched = time.monotonic()
        self.stack = [{"v": "home", "i": self.items().index("off") if "off" in self.items() else 0}] \
            if self.stack[0]["v"] == "home" else self.stack[:1]

    def room_toggle(self):
        """Switch it in the background: CamillaDSP and MPD each take a moment, and the screen keeps drawing."""
        if self.room is None or self.room_busy:
            return
        self.room_busy = True

        def go():
            try:
                self.room.toggle()
                self.room_said = ""
            except Exception as exc:                     # chain.ChainError, or MPD gone: said on Home for a while
                self.room_said = str(exc)
            finally:
                self._room, self.room_busy = None, False
                self._room_said_at = time.monotonic()
        threading.Thread(target=go, daemon=True, name="room-switch").start()

    # -- drawing helpers
    def wash(self, colour: str, x, y, w, h):
        g = self.g
        pw, ph = g.P(x + w) - g.P(x), g.P(y + h) - g.P(y)
        if pw > 0 and ph > 0:
            g.s.blit(self.washes.get(colour, pw, ph), (g.P(x), g.P(y)))

    def logo(self, colour) -> Logo:
        if colour not in self._logos:
            self._logos[colour] = Logo(204 * self.g.k, colour)
        return self._logos[colour]

    HEAD = 34                                   # a card grid's head: its name and where the knob is

    def head(self, title, sub="", x0: float = 14) -> float:
        """A screen's head on the ground: its name, and on the right a mono line (where the knob is in the list)."""
        g, ink = self.g, self.ground_ink()
        g.text(title, x0, 19, 15, ink.ink, bold=True, maxw=W - 2 * x0 - 120)
        if sub:
            g.text(sub, W - x0, 19.5, 10, ink.ink2, align="right", mono=True)
        return self.HEAD

    def rows(self, n, sel, y0, rh, vis, draw, ink: Ink):
        """`draw(k, y, cy, ink)` for the rows on screen; the knob's row is filled, its words picked on that fill, with a
        2-unit bar in the ink at its left edge: the fill alone is 1.0 to 1.4:1 on its ground, the bar at least 4.5:1
        (wording audit K1, 2026-12-01)."""
        st = max(0, min(sel - 2, n - vis))
        on = ink.selected()
        for k in range(st, min(n, st + vis)):
            y = y0 + (k - st) * rh
            if k == sel:
                self.g.rect(self.rx0, y, self.rx1 - self.rx0, rh, ink.sel)
                self.g.rect(self.rx0, y, 2, rh, ink.ink)
            draw(k, y, y + rh / 2, on if k == sel else ink)

    def mini_scope(self, x, cy, colour, size=12):
        """The song playing's small live scope (the phone's MiniScope): a thin line in one colour; a dot while
        paused."""
        g = self.g
        if not self.player.playing:
            g.dot(x + size / 2, cy, 2.5, colour)
            return
        l, r = self.scope.latest(256)
        if not len(l):
            return
        m = max(float(np.abs(l).max()), float(np.abs(r).max()), 1e-4)
        px = (x + size / 2 + (l - r) / m * size * 0.35) * g.k
        py = (cy - (l + r) / m * size * 0.35) * g.k
        pygame.draw.aalines(g.s, colour, False, np.stack([px, py], 1).tolist())

    # -- the card grid (owner, 2026-11-25, as desktop's and the phone's album cards): three to a row (two at first,
    # three asked for the same day), each the cover
    # square with square corners, then its title, a line under it and a mono foot. The knob walks the cards left to
    # right, row by row; the knob's card is framed in the ground's ink, and its row is kept at the top with the next
    # row showing under it.
    COLS = 3                                    # cards across

    def card_layout(self) -> tuple[float, float, float, float]:
        """(the cover's side, the gap between cards, the left edge, a row's height), from the screen's size: as big as
        lets COLS cards across, and a row and a peek of the next under the head."""
        n, pad, gap, words, peek = self.COLS, 16, 14, 48, 34
        words += 15                             # a title may take two lines (a user test, 2026-11-30)
        side = min((W - 2 * pad - (n - 1) * gap) / n, H - self.HEAD - 8 - words - peek)
        return side, gap, (W - n * side - (n - 1) * gap) / 2, side + words + 14

    def cards(self, title, sub, n, draw):
        """`draw(k, x, y, side, ink)` for the cards on screen; the head over them."""
        side, gap, x0, rh = self.card_layout()
        ink = self.ground_ink()
        sel = self.cur["i"]
        cols = self.COLS
        top = sel // cols
        for r in range(top, -(-n // cols)):
            y = self.HEAD + 6 + (r - top) * rh
            if y >= H:
                break
            for c in range(cols):
                k = r * cols + c
                if k < n:
                    x = x0 + c * (side + gap)
                    draw(k, x, y, side, ink)
                    if k == sel:                                  # the knob's card: a frame of ink round its cover
                        for (fx, fy, fw, fh) in ((x - 5, y - 5, side + 10, 2), (x - 5, y + side + 3, side + 10, 2),
                                                 (x - 5, y - 5, 2, side + 10), (x + side + 3, y - 5, 2, side + 10)):
                            self.g.rect(fx, fy, fw, fh, ink.ink)
        self.g.rect(0, 0, W, self.HEAD, hexc(self.ground()))  # the head over a row scrolled under it
        self.head(title, f"{sel + 1} of {n}" if n else sub, x0)

    def card(self, ai: int, x, y, side, ink: Ink, title: str, sub: str, foot: str | None = None,
             cover: int | None = None, playing: bool | None = None):
        """One card. `foot` None: the album's quality, a dot and a word with its format; else that mono line."""
        g, a = self.g, self.lib.albums[ai]
        ci = ai if cover is None else cover
        drawn = self.art.draw(ci, x, y, side)
        if not drawn and hexc(album_colour(self.lib.albums[ci])) == hexc(self.ground()):
            # a tile (no cover, or one that won't load) the colour of its ground would vanish: its edge, faintly
            for (fx, fy, fw, fh) in ((x, y, side, 1), (x, y + side - 1, side, 1), (x, y, 1, side), (x + side - 1, y, 1, side)):
                g.rect(fx, fy, fw, fh, ink.line)
        ty = y + side + 14
        if playing is None:
            playing = self.player.album == ai and self.player.current_album is not None
        lines = self._wrap(title, 13, side - (18 if playing else 0), True, 2)   # two lines, then cut
        for ln in lines:
            w = g.text(ln, x, ty, 13, ink.ink, bold=True)
            ty += 15
        ty -= 15
        if playing:
            self.mini_scope(x + w + 5, ty, ink.ink)
        g.text(sub, x, ty + 16, 11, ink.ink2, maxw=side)
        if foot is None:
            key, text = card_foot(a)       # the quality word alone, as every flacmn app's cards (owner, 2026-11-30)
            if text:
                g.dot(x + 3, ty + 31, 3, ink.good(key))
                g.text(g.fit(text, 9, side - 10, mono=True), x + 10, ty + 31, 9, ink.ink2, mono=True)
        else:
            g.text(foot, x, ty + 31, 9, ink.ink2, maxw=side, mono=True)

    # -- the screens
    def frame(self, t: float):
        g = self.g
        self.clicks_due()
        if self.player.current_album is None or self.switching_off:
            self.asleep = False                 # nothing loaded: no sleep screen, it stays where it is (owner, 2026-11-10);
                                                # never while switching off, which would hide what to do
        elif self.idle and not self.asleep and time.monotonic() - self.touched > self.idle:
            self.asleep = True                  # left alone: the screen sleeps to the scope (owner, 2026-11-06)
        self.listen()
        g.s.fill(hexc(self.ground()))          # off-white or charcoal, or the album loaded's colour
        if self.switching_off:
            return self.draw_switching_off()
        if self.asleep:
            return self.draw_sleep()
        getattr(self, "draw_" + self.cur["v"])(t)
        self.draw_letter()
        self.draw_volume()
        self.draw_look_note()
        self.draw_off_failed()

    def draw_switching_off(self):
        """The last screen. "Unplug" only once systemctl has taken the command (switch_off)."""
        g, ink = self.g, self.ground_ink()
        g.text("Switching off", W / 2, H / 2 - 14, 26, ink.ink, bold=True, align="center")
        g.text("Unplug when the green light stops" if self.off_accepted else "One moment…",
               W / 2, H / 2 + 18, 14, ink.ink2, align="center")

    def draw_sleep(self):
        """The sleep screen, only with a song loaded (owner, 2026-11-10): the 2D scope alone on its album's colour, a
        still dot while paused. Any knob wakes it to the screen it was on."""
        a = self.player.current_album
        if a is None:
            return
        if not self.player.playing:
            # paused: the album's wash stays, with a still dot in the trace's colour (owner, 2026-11-25: pausing
            # turned the screen off-white)
            ground = hexc(album_colour(a))
            self.wash(album_colour(a), 0, 0, W, H)
            self.g.dot(W / 2, H / 2, 3, PAPER if contrast(PAPER, ground) >= contrast(CHARCOAL, ground) else CHARCOAL)
            return
        self.draw_scope(a, 12, 12, W - 24, H - 24)

    def now_bar(self, ink: Ink):
        g, p = self.g, self.player
        a = p.current_album
        y = H - 51
        g.hline(0, W, y, ink.line)
        cy = y + 25
        if not a:
            g.text("Nothing playing", 14, cy, 12, ink.ink2)
            return
        self.art.draw(p.album, 14, cy - 17, 34)
        right = W - 14 - 18
        g.icon("pause" if p.playing else "play", right, cy, ink.ink)
        qw = g.quality(a, right - 10, cy, ink, align="right", fmt=False)
        tw = right - 10 - qw - 10 - 58
        g.text(a.tracks[p.track].title, 58, cy - 8, 13, ink.ink, maxw=tw)
        g.text(f"{a.artist} · {a.title}", 58, cy + 8, 11, ink.ink2, maxw=tw)

    def draw_home(self, t):
        g = self.g
        colour = self.home_colour()
        ink = self.ground_ink()
        idle = self.player.current_album is None             # nothing playing: no bar, the logo and menu fill the screen
        mid = H / 2 if idle else 135
        half = W / 2                                         # the logo's half and the menu's, however wide the screen
        g.vline(half, 0, H if idle else 270, ink.line)
        logo = self.logo(ink.ink)
        lh = logo.h / g.k
        # the flacmn mark alone, centred on the middle line (above the now-playing bar when there is one): no albums
        # count under it (owner, 2026-11-10); only what a drive being read is doing is said there
        top = mid - lh / 2
        logo.draw(g.s, g.P(half / 2 - logo.w / g.k / 2), g.P(top), t)
        if self.reading:
            g.text(self.reading, half / 2, top + lh + 10 + 8, 11, ink.ink2, align="center", maxw=220)
        if code := self.pairing_code():                     # desktop's words: its Send Music asks for both
            cy = H - 34 if idle else H - 82
            g.text(f"Pairing code {code[:3]} {code[3:]}", half / 2, cy, 11, ink.ink2, align="center", mono=True)
            if addr := self.address():
                g.text(addr, half / 2, cy + 15, 11, ink.ink2, align="center", mono=True)
        names = {"now": ("Now playing", "play"), "artists": ("Artists", "artist"), "albums": ("Albums", "disc"),
                 "stats": ("Library stats", "stats"),
                 "room": ("Tune your room", "room"), "look": ("Appearance", "look"),
                 "off": ("Switch off", "power")}
        self.rx0, self.rx1 = half + 1, W
        mx = half + 15
        it, rh = self.items(), 37
        y0 = mid - rh * min(len(it), 7) / 2                  # seven rows show; the rest scroll

        def row(k, y, cy, ink):
            name, ic = names[it[k]]
            g.icon(ic, mx, cy, ink.ink2)
            if it[k] in ("room", "look"):                # a setting: its state on the right, in mono
                if it[k] == "room":
                    state = "…" if self.room_busy else ("On" if self.room_state()[1] else "Off")
                else:
                    state = self.appearance.capitalize()
                g.text(state, W - 14, cy, 11, ink.ink, align="right", mono=True)
                g.text(name, mx + 28, cy, 16, ink.ink, maxw=W - 14 - mx - 28 - 46)
            elif it[k] == "off" and self.off_asked() and k == self.cur["i"]:
                g.text("Push again", W - 14, cy, 11, ink.ink, align="right", mono=True)
                g.text(name, mx + 28, cy, 16, ink.ink, maxw=W - 14 - mx - 28 - 90)
            else:
                g.text(name, mx + 28, cy, 16, ink.ink)
        self.rows(len(it), self.cur["i"], y0, rh, 7, row, ink)
        if self.room_said and time.monotonic() - self._room_said_at < 8:      # why it didn't switch
            g.text(self.room_said, half + half / 2, H - 10 if idle else 262, 9, ink.ink2, align="center", maxw=232)
        if not idle:
            self.now_bar(ink)

    def empty(self, y0):
        g = self.g
        ink = self.ground_ink()
        g.text("No music found", W / 2, 150, 13, ink.ink, align="center")
        g.text(self.lib.root, W / 2, 170, 10, ink.ink2, align="center", maxw=W - 40, mono=True)

    def draw_albums(self, t):
        A = self.lib.albums
        n = len(A)
        if not n:
            self.head("Albums")
            return self.empty(self.HEAD)
        order = self.album_order()

        def card(k, x, y, side, ink):
            a = A[order[k]]
            self.card(order[k], x, y, side, ink, a.title, " · ".join(v for v in (a.artist, a.year) if v))
        self.cards("Albums", "", n, card)

    def album_order(self) -> list:
        """The Albums screen's order, A to Z by title, as indices into the library (which is sorted by artist)."""
        if getattr(self, "_order_for", None) is not self.lib.albums:
            A = self.lib.albums
            self._order, self._order_for = sorted(range(len(A)), key=lambda i: title_key(A[i])), A
        return self._order

    # -- artists
    def artists(self) -> list:
        """[(name, [album indices])] in the library's order (by artist, "The" ignored); one entry per artist, however
        its name is capitalised or accented in the tags (Bjork and Björk), named as most of its albums spell it.
        Rebuilt only when the library changes."""
        if getattr(self, "_artists_for", None) is not self.lib.albums:
            import unicodedata
            from collections import Counter
            plain = lambda s: "".join(c for c in unicodedata.normalize("NFKD", s.casefold().strip()) if not unicodedata.combining(c))
            groups: dict = {}
            for i, a in enumerate(self.lib.albums):
                groups.setdefault(plain(a.artist), []).append(i)
            A = self.lib.albums
            out = [(Counter(A[i].artist for i in idx).most_common(1)[0][0], idx) for idx in groups.values()]
            out.sort(key=lambda e: min(e[1]))                    # where the artist first appears in the library
            self._artists, self._artists_for = out, self.lib.albums
        return self._artists

    def draw_artists(self, t):
        ar = self.artists()
        n = len(ar)
        if not n:
            self.head("Artists")
            return self.empty(self.HEAD)
        here = self.player.album if self.player.current_album is not None else None

        def card(k, x, y, side, ink):
            name, albums = ar[k]
            m = len(albums)
            self.card(self.artist_album(albums), x, y, side, ink, name, f"{m} album{'s' if m != 1 else ''}",
                      foot=", ".join(self.lib.albums[i].title for i in albums),
                      playing=here in albums)
        self.cards("Artists", "", n, card)

    def draw_artist(self, t):
        name, albums = self.artists()[self.cur["ar"]]

        def card(k, x, y, side, ink):
            a = self.lib.albums[albums[k]]
            self.card(albums[k], x, y, side, ink, a.title, a.year or a.artist)
        self.cards(name, "", len(albums), card)

    def draw_album(self, t):
        """The album on its wash: the cover, a mono line (year, songs, time), the title, the artist, its quality; its
        songs on the right without numbers, a hairline between them ("Disc 2" over a box set's next disc), Play first
        as desktop's outlined square button."""
        g = self.g
        a = self.lib.albums[self.cur["al"]]
        colour = album_colour(a)
        ink = Ink(colour)
        self.wash(colour, 0, 0, W, H)
        g.vline(176, 0, H, ink.line)
        self.art.draw(self.cur["al"], 14, 14, 120)
        y = 14 + 120 + 8
        n = len(a.tracks)
        eyebrow = " · ".join(x for x in (a.year, f"{n} song{'s' if n != 1 else ''}",
                                         f"{max(1, round(a.total / 60))} min") if x)     # desktop's "41 min"
        g.text(eyebrow, 14, y + 6, 9.5, ink.ink2, maxw=148, mono=True)
        y += 14
        for ln in self._wrap(a.title, 15, 148, True, 2):
            g.text(ln, 14, y + 9, 15, ink.ink, bold=True)
            y += 18
        for ln in self._wrap(a.artist, 12, 148, False, 2):       # two lines, as the title (a user test)
            g.text(ln, 14, y + 9, 12, ink.ink2)
            y += 15
        y += 7
        q, word, note = shown(a)
        g.dot(17, y + 6, 3, ink.good(q))
        g.text(word, 24, y + 6, 10, ink.ink2, maxw=138, mono=True)
        y += 15
        g.text(with_units(a.fmt), 14, y + 6, 10, ink.ink2, maxw=148, mono=True)
        for ln in self._wrap(note, 10, 148, False, 3, mono=True) if note else []:   # under the format: it was cut beside
            # the word (final check 2026-11-30); three lines, for "…: sound stops at 28.0 kHz" (2026-12-01)
            y += 15
            g.text(ln, 14, y + 6, 10, ink.ink2, mono=True)
        self.rx0, self.rx1 = 177, W
        it = self.items()
        playing = self.player.album == self.cur["al"] and self.player.current_album is not None
        discs = len({getattr(tr, "disc", 0) for tr in a.tracks}) > 1

        def row(k, y, cy, ink):
            x = it[k]
            if k and x != "shuffle":                         # Play and Shuffle sit together
                g.hline(191, W - 14, y, ink.line)
            if x in ("play", "shuffle"):                     # desktop's Play: a 2-unit-cornered outline in the ink
                g.rect(191, cy - 11, 22, 22, ink.ink, r=2, line=1.2)
                g.icon(x, 191 + 2, cy, ink.ink, size=18)
                g.text(x.capitalize(), 223, cy, 14, ink.ink, bold=True)
                return
            tr = a.tracks[x]
            if discs and (x == 0 or a.tracks[x - 1].disc != tr.disc):   # a box set's next disc
                g.text(f"Disc {tr.disc or 1}", 191, y + 6, 8, ink.ink2, mono=True)
                cy += 4
            now = playing and self.player.track == x
            dw = g.text(fmt_time(tr.dur), W - 14, cy, 10, ink.ink2, align="right", mono=True)
            right = W - 14 - dw - 10
            if now:
                self.mini_scope(right - 12, cy, ink.ink)
                right -= 18
            g.text(tr.title, 191, cy, 13, ink.ink, bold=now, maxw=right - 191)
        self.rows(len(it), self.cur["i"], 6, 33.5, 9, row, ink)

    def _wrap(self, text, size, maxw, bold, lines, mono=False):
        words, out, cur = [], [], ""
        for w in text.split():                                   # a word wider than the line is broken across lines
            while self.g.width(w, size, bold, mono) > maxw and len(w) > 1:
                n = len(w) - 1
                while n > 1 and self.g.width(w[:n], size, bold, mono) > maxw:
                    n -= 1
                words.append(w[:n])
                w = w[n:]
            words.append(w)
        for w in words:
            trial = (cur + " " + w).strip()
            if self.g.width(trial, size, bold, mono) <= maxw or not cur:
                cur = trial
            else:
                out.append(cur)
                cur = w
        out.append(cur)
        if len(out) > lines:
            out = out[:lines - 1] + [self.g.fit(" ".join(out[lines - 1:]), size, maxw, bold, mono)]
        return out

    def draw_now(self, t):
        """Two views, both on the album's wash: the cover with the song, album and artist and the waveform scrubber
        (where a song started from the knobs always opens), or the 2D scope alone (the right knob's push)."""
        g, p = self.g, self.player
        a = p.current_album
        if not a:
            ink = self.ground_ink()
            g.text("Nothing playing", W / 2, 140, 15, ink.ink, align="center")
            g.text("Push the right knob on an album", W / 2, 164, 12, ink.ink2, align="center")
            return
        if self.scope_tab:
            self.draw_scope(a, 12, 12, W - 24, H - 24)
            return
        colour = album_colour(a)
        ink = Ink(colour)
        self.wash(colour, 0, 0, W, H)
        self.art.draw(p.album, 16, 16, 220)
        q, word, note = shown(a)
        long = bool(note) and self.g.width(f"{word} · {note}", 10, mono=True) + 10 > W - 16 - 252
        notes = self._wrap(note, 10, W - 16 - 252, False, 2, mono=True) if long else []
        self.draw_info(a, p, 252, 16, W - 16 - 252, 220 - 34 - 13 * len(notes), ink)
        if not p.playing:                    # paused: a large pause sign over the cover, readable across the room
            g.rect(16 + 110 - 40, 16 + 110 - 40, 80, 80, ink.ground, r=2)
            g.rect(16 + 110 - 40, 16 + 110 - 40, 80, 80, ink.ink, r=2, line=1.5)
            g.rect(16 + 110 - 17, 16 + 110 - 22, 12, 44, ink.ink, r=1)
            g.rect(16 + 110 + 5, 16 + 110 - 22, 12, 44, ink.ink, r=1)
        if notes:                            # the measure kept whole (2026-12-01): the note on lines of its own
            top = 16 + 220 - 20 - 13 * len(notes)
            g.dot(252 + 3, top, 3, ink.good(q))
            g.text(word, 252 + 10, top, 10, ink.ink2, mono=True)
            for i, ln in enumerate(notes):
                g.text(ln, 252, top + 13 * (i + 1), 10, ink.ink2, mono=True)
        else:
            g.quality(a, 252, 16 + 220 - 20, ink, fmt=False, maxw=W - 16 - 252)
        g.text(with_units(a.fmt), 252, 16 + 220 - 7, 10, ink.ink2, maxw=W - 16 - 252, mono=True)
        # the scrubber (owner, 2026-11-10): the song's loudness from start to end as bars, the phone's, what has
        # played in the wash's ink and the rest faint; a plain bar until the song's shape has been read (wave.py, in
        # the background), then the time and status under it
        dur = p.dur
        done = min(1, p.pos / dur) if dur else 0
        wy, wh = 246, 36
        song = self.lib.full(a.tracks[p.track].path)
        shape = self.waves.get(song)
        if shape is not None and len(shape):
            n = int((W - 32) // 3)
            key = (song, n, len(shape))                   # the bars, made once per song and width, not every frame
            if getattr(self, "_bars_key", None) != key:
                self._bars_key, self._bars = key, bars(shape, n).tolist()
            for i, v in enumerate(self._bars):
                bh = max(2, v * wh)
                g.rect(16 + i * 3, wy + (wh - bh) / 2, 2, bh, ink.ink if (i + 0.5) / n <= done else ink.track, r=1)
        else:
            g.rect(16, wy + wh / 2 - 2, W - 32, 4, ink.track, r=2)          # desktop's bar: 4, round ends
            if done > 0:
                g.rect(16, wy + wh / 2 - 2, max(4, (W - 32) * done), 4, ink.ink, r=2)
        ty = wy + wh + 4 + 8
        g.text(fmt_time(p.pos), 16, ty, 10, ink.ink2, mono=True)
        status = p.status[:1].upper() + p.status[1:] + (f" · Volume {p.volume} %" if getattr(p, "has_mixer", True) else "")
        g.text(status, W / 2, ty, 10, ink.ink2, align="center", mono=True)
        g.text(fmt_time(dur), W - 16, ty, 10, ink.ink2, align="right", mono=True)

    def draw_info(self, a, p, x, y, w, h, ink: Ink):
        """The song, album and artist beside the cover: wrapped, never cut off, and shrunk together until they fit."""
        g = self.g
        key = (p.album, p.track, w, h)
        if getattr(self, "_info_key", None) == key:
            blocks, total = self._info
        else:
            blocks, total = self._fit_info(a, p, w, h)
            self._info_key, self._info = key, (blocks, total)
        yy = y + max(0, (h - total) / 2)
        for lines, sz, role, bold, lh in blocks:
            c = ink.ink if role == 1 else ink.ink2
            for ln in lines:
                g.text(ln, x, yy + sz * lh / 2, sz, c, bold=bold)
                yy += sz * lh
            yy += 6

    def _fit_info(self, a, p, w, h):
        parts = [(a.tracks[p.track].title, 22, 1, True, 1.2),
                 (a.title, 15, 1, False, 1.25),
                 (a.artist + (f" · {a.year}" if a.year else ""), 15, 2, False, 1.25)]
        for s in [1 - 0.04 * i for i in range(13)]:                  # 100% down to 52%
            blocks = [(self._wrap(txt, size * s, w, bold, 99), size * s, c, bold, lh) for txt, size, c, bold, lh in parts]
            total = sum(len(ls) * sz * lh for ls, sz, _, _, lh in blocks) + 6 * (len(blocks) - 1)
            if total <= h:
                break
        return blocks, total

    def draw_scope(self, a, sx, sy, sw, sh):
        """The 2D (XY) scope, filling the screen: the album's colour behind, the trace off-white or charcoal,
        whichever reads better. The gain never takes the trace past the edges: no clipping."""
        g = self.g
        l, r = self.scope.latest(2048)
        ground = hexc(album_colour(a))           # on the album's wash, the trace off-white or charcoal (owner, 2026-11-06)
        self.wash(album_colour(a), 0, 0, W, H)
        colour = PAPER if contrast(PAPER, ground) >= contrast(CHARCOAL, ground) else CHARCOAL
        k = g.k
        # the 2D scope only: the live wave view is gone (owner, 2026-11-10: "get rid of the live waveform view")
        fade = self.xyd.gate(l, r)                                        # the noise floor (owner, 2026-11-14)
        pts = self.xyd.points(l, r, sw * k, sh * k)
        for pts, mul in self.xyd.glow(pts, time.monotonic()):         # afterglow: earlier frames fade behind
            mul *= fade
            if mul < 0.003:
                continue
            parts, n = 16, len(pts)
            per = -(-n // parts)
            for q in range(parts):
                alpha = mul * (0.4 + 0.6 * ((q + 1) / parts) ** 1.6)   # phosphor: older parts fade
                c = tuple(round(ground[i] + (colour[i] - ground[i]) * alpha) for i in range(3))
                seg = pts[q * per:min(n, (q + 1) * per + 1)]
                if len(seg) > 1:
                    self._polyline(seg, sx * k, sy * k, c, max(1, round(2 * k)))

    def _polyline(self, pts, ox, oy, c, width):
        pl = (pts + (ox, oy)).tolist()                          # plain floats: pygame rejects numpy float32
        if width <= 1:
            pygame.draw.aalines(self.g.s, c, False, pl)
        else:
            pygame.draw.lines(self.g.s, c, False, pl, width)

    def draw_stats(self, t):
        """Paper and charcoal: how many albums are lossless, hi-res and lossy (a dot and a word, a thin bar), and the
        formats, with their units."""
        g = self.g
        ink = self.ground_ink()
        st = self.lib.stats()
        tot = st["total"] or 1
        y0 = self.head("Library stats", f"{st['total']} albums · {human_size(st['size'])}")
        g.hline(0, W, y0 - 1, ink.line)
        g.vline(W - 190, y0, H, ink.line)
        y = y0 + 14
        for q in ("lossless", "hires", "lossy"):
            n = st["quality"].get(q, 0)
            g.dot(19, y + 9, 3.5, ink.good(q))
            g.text(Q[q][0], 28, y + 9, 11, ink.ink, mono=True)
            g.text(f"{n} album{'s' if n != 1 else ''}", W - 190 - 16, y + 9, 11, ink.ink2, align="right", mono=True)
            y += 18 + 5
            g.rect(16, y, W - 190 - 32, 4, ink.line)
            if n:
                g.rect(16, y, max(4, (W - 190 - 32) * n / tot), 4, ink.good(q))
            y += 4 + 16
        # the trademark, once on the deck (TRADEMARKS.md), at the foot of the left column
        g.text("flacmn™ is a trademark of specmn studio", 16, H - 14, 9, ink.ink2, maxw=W - 190 - 32, mono=True)
        y = y0 + 10
        for name, n in st["formats"][:11]:
            g.text(with_units(name), W - 190 + 16, y + 11, 10, ink.ink2, maxw=136, mono=True)
            g.text(str(n), W - 16, y + 11, 10, ink.ink, align="right", mono=True)
            y += 22
