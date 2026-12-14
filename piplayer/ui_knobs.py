"""The knobs: turns, pushes, holds and clicks on each screen, the letter jump, and the small notes they show."""

from __future__ import annotations

import time


from .look import (
    PAPER,
    CHARCOAL,
)

from . import layout
from .layout import H


class KnobsMixin:
    """The knobs: turns, pushes, holds and clicks on each screen, the letter jump, and the small notes they show. (mixed into ui.App)"""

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
        if t["v"] == "now":  # the cover, or the 2D scope
            self.scope_tab = self.xy = not self.scope_tab
        elif t["v"] == "home" and it[t["i"]] == "room":
            self.room_toggle()
        elif t["v"] == "home" and it[t["i"]] == "look":
            self.appearance = "dark" if self.appearance == "light" else "light"
            if self.home_colour():  # the album's wash hides the change: say what it does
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
            if x == "shuffle":  # the album in a random order
                self.player.play_album(t["al"], 0, shuffle=True)
            else:
                self.player.play_album(t["al"], 0 if x == "play" else x)
            self.scope_tab = self.xy = False  # a song started opens on the cover and scrubber
            self.stack.append({"v": "now", "i": 0})

    HOME_HOLD = 2.0  # s: a second hold of the right knob within this goes straight Home

    def right_hold(self):
        """Back one screen; a second hold soon after (within HOME_HOLD) goes straight to Home, from however deep."""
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
        self.player.volume_by(d * 5)  # 5 points a click
        self._vol_at = time.monotonic()  # "Volume 42", big for a moment (draw_volume)

    def left_push(self):
        if self.wake():
            return
        self.player.toggle()

    def left_down_(self):
        """The left knob pressed (the GPIO knobs and the keyboard's Space say when it goes down and up). Play/pause
        waits for the release, so that holding it while turning the right knob can jump by letter instead."""
        self.left_down, self._chorded = True, False

    def left_up(self):
        """The left knob's click, counted: once is play/pause, twice the next track, three times
        back (to the start of the track, or the one before in its first 3 seconds). A single click waits click_gap
        to see whether another follows; a third acts at once."""
        was, self.left_down = self.left_down, False
        if was and not self._chorded:
            if self.asleep and not self._clicks:
                self.wake()  # the first touch only wakes the screen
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
        p.next() if d > 0 else p.previous()  # in the order it plays: shuffled, or the phone's queue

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

        plain = lambda s: re.sub(r"^the\s+", "", re.sub(r"^[^\w]+", "", s.strip()), flags=re.I)  # as title_key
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
            while j > 0 and ls[j - 1] == ls[i]:  # back to this letter's first row
                j -= 1
            if j == i and j > 0:  # already there: the previous letter's first row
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
        g.rect(layout.W / 2 - 50, H / 2 - 50, 100, 100, CHARCOAL, r=2)
        g.text(self.letter, layout.W / 2, H / 2, 72, PAPER, bold=True, align="center")

    def draw_volume(self):
        """ "Volume 42 %", big in the middle for a moment after the left knob turns: readable across the room."""
        if time.monotonic() - self._vol_at > 1.5 or not getattr(self.player, "has_mixer", True):
            return
        g = self.g
        g.rect(layout.W / 2 - 130, H / 2 - 40, 260, 80, CHARCOAL, r=2)  # "Volume 100 %" fits
        g.text(f"Volume {self.player.volume} %", layout.W / 2, H / 2, 34, PAPER, bold=True, align="center")

    def draw_look_note(self):
        """Appearance pushed while an album is loaded: its wash covers the screens, so only the small word changed and
        it looked broken. Says what the setting is for, big, for a moment."""
        if time.monotonic() - self._look_at > 2.5:
            return
        g = self.g
        g.rect(30, H / 2 - 45, layout.W - 60, 90, CHARCOAL, r=2)
        g.text(self.appearance.capitalize(), layout.W / 2, H / 2 - 14, 26, PAPER, bold=True, align="center")
        g.text("With no album loaded", layout.W / 2, H / 2 + 20, 15, PAPER, align="center")
