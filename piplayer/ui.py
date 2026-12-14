"""The screens, ported from the mockup: Home, Albums, Album, Now playing and Library stats, on a 480 x 320 canvas.

Everything is laid out in the mockup's CSS pixels and multiplied by `k` when drawn, so the same layout renders crisply
at 1x on the player's panel and at 2x in a development window on a Retina Mac.
"""

from __future__ import annotations

import contextlib
import time

import pygame

from .library import Library
from .logo import Logo
from .look import (
    PLAIN,
    Ink,
    Washes,
    album_colour,
    hexc,
    paper,
    read_appearance,
    set_no_cover,
    write_appearance,
)
from .player import Player
from .plays import Plays
from .scope import XY
from .wave import Waves

from . import layout
from .gfx import Art, Gfx, Q  # noqa: F401  (Gfx and Q are imported from here by the app and its tests)
from .layout import H, set_width  # noqa: F401  (likewise)
from .ui_album import AlbumMixin
from .ui_home import HomeMixin
from .ui_knobs import KnobsMixin
from .ui_library import LibraryMixin
from .ui_now import NowMixin
from .ui_stats import StatsMixin


def __getattr__(name):  # ui.W is layout.W, which set_width changes
    if name == "W":
        return layout.W
    raise AttributeError(name)


class App(KnobsMixin, HomeMixin, LibraryMixin, AlbumMixin, NowMixin, StatsMixin):
    """Navigation and drawing. The knobs, as in the mockup:
    left: turn = volume, push = play/pause, twice = next track, three times = back; held while the right turns: jump
    by letter in a long list;
    right: turn = scroll (seek while playing), push = select (scope style while playing), hold = back.

    The screens in the watercolour design (look.py): Albums and Artists are cards, each its album's cover; an album's
    page and Now playing are washed in its colour; everything else (Home, the card grids, Library stats) is on the
    ground: the loaded album's colour, else off-white or charcoal (light or dark). Albums opens on the most listened
    album and Artists on the most listened artist, once, as on desktop flacmn (plays.py)."""

    BAND = 55.2  # five bands under a list's head

    def __init__(
        self,
        lib: Library,
        player: Player,
        scope,
        surf: pygame.Surface,
        k: float,
        idle: float = 30,
        plays: Plays | None = None,
        code_file: str | None = None,
        room=None,
        look_file: str | None = None,
        appearance: str = "light",
        waves: Waves | None = None,
    ):
        self.lib, self.player, self.scope = lib, player, scope
        self.waves = waves if waves is not None else Waves(None)  # songs' shapes for Now playing's scrubber
        self.plays = plays if plays is not None else Plays(None)
        self.g = Gfx(surf, k)
        self.art = Art(lib, self.g)
        self.washes = Washes()
        self.paper = paper(surf.get_size())
        self._logos: dict = {}
        self.stack = [{"v": "home", "i": 0}]
        self.opened: set = set()  # Albums and Artists open on the most listened once, then where left
        self.xy = False  # kept equal to scope_tab (the 2D scope is the only scope now)
        self.scope_tab = False  # now playing: the cover and scrubber, or the 2D (XY) scope
        self.asleep = False  # the sleep screen: the XY scope alone, after `idle` s untouched
        self.idle = idle  # seconds without a knob before the screen sleeps to the scope (0: never)
        self.touched = time.monotonic()
        self.xyd = XY()
        self.note = ""
        self.reading = ""  # what DriveWatch is doing ("Reading the library… 3 of 40 albums"), if anything
        self._turned = 0.0
        self._streak = 0
        self.left_down = False  # the left knob held (a chord with the right: jump by letter)
        self._chorded = False  # the right turned while it was held: its release isn't a push
        self._clicks, self._click_at = 0, 0.0  # the left knob's clicks so far: 1 play/pause, 2 next, 3 back
        self.click_gap = 0.35  # seconds between clicks that make a double or triple click
        self.letter, self._letter_at = "", 0.0  # the letter jumped to, shown big for a moment
        self.code_file = code_file  # where piplayer.phone writes the pairing code ("123456 <pid>")
        self._code, self._code_at = "", -1.0
        self.room = room  # room/chain.Chain: Home's Room correction switch, once a correction is saved
        self._room, self._room_at = None, -1.0  # (saved, on), read at most once a second
        self.room_busy = False  # switching in the background (CamillaDSP and MPD take a moment)
        self.room_said, self._room_said_at = "", 0.0
        # Switch off: a first push asks, a second within OFF_WAIT
        # switches the Pi off cleanly, so unplugging it can't leave a file half saved (its Wi-Fi was lost that way)
        self._off_asked = -100.0
        self.switching_off = False
        self.power_off = ["sudo", "-n", "systemctl", "poweroff"]
        self.off_accepted = False  # systemctl took it: only now is "Unplug" said
        self.off_wait, self.off_grace = 20.0, 90.0  # s for the command to answer, then for the Pi to go down
        self._off_failed_at = -100.0  # "Couldn't switch off", shown large on Home for a while
        self._held_at = -100.0  # the right knob's last hold: a second within HOME_HOLD goes Home
        self._vol_at = -100.0  # the volume last turned: "Volume 42" shown big for a moment
        self._look_at = -100.0  # Appearance pushed while an album's wash covers it: said for a moment
        self.phone_port = 8780  # the phone service's port, said on Home with the address
        self.name = ""  # this deck's name as the phone shows it (config.toml's name)
        self.pairings_file = ""  # phones.json: no phone in it yet means Home still shows the code
        self._paired, self._paired_at = False, -100.0
        self._addr, self._addr_at = "", -100.0
        self.look_file = look_file  # light or dark, kept between starts (look.read_appearance)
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
            # the Home menu
            return (
                ["now", "artists", "albums", "stats"]
                + (["pair"] if self.pairing_code() else [])
                + ["look"]
                + (["room"] if self.room_state()[0] else [])
                + ["off"]
            )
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

    # -- light and dark, and the ground every screen but an album's own is drawn on
    @property
    def appearance(self) -> str:
        """ "light" or "dark": read again from its file at most once a second, so the phone service can change it."""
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
            with contextlib.suppress(OSError):
                write_appearance(self.look_file, mode)

    def home_colour(self) -> str | None:
        """The wash behind Home, Albums, Artists and the rest: the album loaded (playing or paused); None with
        nothing loaded, when the ground is off-white or charcoal ."""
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

    HEAD = 34  # a card grid's head: its name and where the knob is

    def head(self, title, sub="", x0: float = 14) -> float:
        """A screen's head on the ground: its name, and on the right a mono line (where the knob is in the list)."""
        g, ink = self.g, self.ground_ink()
        g.text(title, x0, 19, 15, ink.ink, bold=True, maxw=layout.W - 2 * x0 - 120)
        if sub:
            g.text(sub, layout.W - x0, 19.5, 10, ink.ink2, align="right", mono=True)
        return self.HEAD

    def rows(self, n, sel, y0, rh, vis, draw, ink: Ink):
        """`draw(k, y, cy, ink)` for the rows on screen; the knob's row is filled, its words picked on that fill, with a
        2-unit bar in the ink at its left edge: the fill alone is 1.0 to 1.4:1 on its ground, the bar at least 4.5:1."""
        st = max(0, min(sel - 2, n - vis))
        on = ink.selected()
        for k in range(st, min(n, st + vis)):
            y = y0 + (k - st) * rh
            if k == sel:
                self.g.rect(self.rx0, y, self.rx1 - self.rx0, rh, ink.sel)
                self.g.rect(self.rx0, y, 2, rh, ink.ink)
            draw(k, y, y + rh / 2, on if k == sel else ink)

    # -- the screens
    def frame(self, t: float):
        g = self.g
        self.clicks_due()
        if self.player.current_album is None or self.switching_off:
            self.asleep = False  # nothing loaded: no sleep screen, it stays where it is;
            # never while switching off, which would hide what to do
        elif self.idle and not self.asleep and time.monotonic() - self.touched > self.idle:
            self.asleep = True  # left alone: the screen sleeps to the scope
        self.listen()
        g.s.fill(hexc(self.ground()))  # off-white or charcoal, or the album loaded's colour
        if self.switching_off:
            return self.draw_switching_off()
        if self.asleep:
            return self.draw_sleep()
        getattr(self, "draw_" + self.cur["v"])(t)
        self.draw_letter()
        self.draw_volume()
        self.draw_look_note()
        self.draw_off_failed()
