"""Now playing, its scope, and the sleep screen."""

from __future__ import annotations

import time

import numpy as np
import pygame

from .library import shown
from .look import (
    contrast,
    PAPER,
    CHARCOAL,
    Ink,
    album_colour,
    hexc,
    with_units,
)
from .wave import bars

from . import layout
from .gfx import fmt_time
from .layout import H


class NowMixin:
    """Now playing, its scope, and the sleep screen. (mixed into ui.App)"""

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

    def draw_sleep(self):
        """The sleep screen, only with a song loaded: the 2D scope alone on its album's colour, a
        still dot while paused. Any knob wakes it to the screen it was on."""
        a = self.player.current_album
        if a is None:
            return
        if not self.player.playing:
            # paused: the album's wash stays, with a still dot in the trace's colour (pausing must not
            # turn the screen off-white)
            ground = hexc(album_colour(a))
            self.wash(album_colour(a), 0, 0, layout.W, H)
            self.g.dot(
                layout.W / 2, H / 2, 3, PAPER if contrast(PAPER, ground) >= contrast(CHARCOAL, ground) else CHARCOAL
            )
            return
        self.draw_scope(a, 12, 12, layout.W - 24, H - 24)

    def draw_now(self, t):
        """Two views, both on the album's wash: the cover with the song, album and artist and the waveform scrubber
        (where a song started from the knobs always opens), or the 2D scope alone (the right knob's push)."""
        g, p = self.g, self.player
        a = p.current_album
        if not a:
            ink = self.ground_ink()
            g.text("Nothing playing", 16, 50, 15, ink.ink, bold=True)  # left-aligned: heading, then one grey line
            g.text("Push the right knob on an album", 16, 74, 12, ink.ink2, maxw=layout.W - 32)
            return
        if self.scope_tab:
            self.draw_scope(a, 12, 12, layout.W - 24, H - 24)
            return
        colour = album_colour(a)
        ink = Ink(colour)
        self.wash(colour, 0, 0, layout.W, H)
        self.art.draw(p.album, 16, 16, 220)
        q, word, note = shown(a)
        long = bool(note) and self.g.width(f"{word}   {note}", 10, mono=True) + 10 > layout.W - 16 - 252
        notes = self._wrap(note, 10, layout.W - 16 - 252, False, 2, mono=True) if long else []
        self.draw_info(a, p, 252, 16, layout.W - 16 - 252, 220 - 34 - 13 * len(notes), ink)
        if not p.playing:  # paused: a large pause sign over the cover, readable across the room
            g.rect(16 + 110 - 40, 16 + 110 - 40, 80, 80, ink.ground, r=2)
            g.rect(16 + 110 - 40, 16 + 110 - 40, 80, 80, ink.ink, r=2, line=1.5)
            g.rect(16 + 110 - 17, 16 + 110 - 22, 12, 44, ink.ink, r=1)
            g.rect(16 + 110 + 5, 16 + 110 - 22, 12, 44, ink.ink, r=1)
        if notes:  # the measure kept whole: the note on lines of its own
            top = 16 + 220 - 20 - 13 * len(notes)
            g.dot(252 + 3, top, 3, ink.good(q))
            g.text(word, 252 + 10, top, 10, ink.ink2, mono=True)
            for i, ln in enumerate(notes):
                g.text(ln, 252, top + 13 * (i + 1), 10, ink.ink2, mono=True)
        else:
            g.quality(a, 252, 16 + 220 - 20, ink, fmt=False, maxw=layout.W - 16 - 252)
        g.text(with_units(a.fmt), 252, 16 + 220 - 7, 10, ink.ink2, maxw=layout.W - 16 - 252, mono=True)
        # the scrubber: the song's loudness from start to end as bars, the phone's, what has
        # played in the wash's ink and the rest faint; a plain bar until the song's shape has been read (wave.py, in
        # the background), then the time and status under it
        dur = p.dur
        done = min(1, p.pos / dur) if dur else 0
        wy, wh = 246, 36
        song = self.lib.full(a.tracks[p.track].path)
        shape = self.waves.get(song)
        if shape is not None and len(shape):
            n = int((layout.W - 32) // 3)
            key = (song, n, len(shape))  # the bars, made once per song and width, not every frame
            if getattr(self, "_bars_key", None) != key:
                self._bars_key, self._bars = key, bars(shape, n).tolist()
            for i, v in enumerate(self._bars):
                bh = max(2, v * wh)
                g.rect(16 + i * 3, wy + (wh - bh) / 2, 2, bh, ink.ink if (i + 0.5) / n <= done else ink.track, r=1)
        else:
            g.rect(16, wy + wh / 2 - 2, layout.W - 32, 4, ink.track, r=2)  # desktop's bar: 4, round ends
            if done > 0:
                g.rect(16, wy + wh / 2 - 2, max(4, (layout.W - 32) * done), 4, ink.ink, r=2)
        ty = wy + wh + 4 + 8
        g.text(fmt_time(p.pos), 16, ty, 10, ink.ink2, mono=True)
        status = (
            p.status[:1].upper() + p.status[1:] + (f" · Volume {p.volume} %" if getattr(p, "has_mixer", True) else "")
        )
        g.text(status, layout.W / 2, ty, 10, ink.ink2, align="center", mono=True)
        g.text(fmt_time(dur), layout.W - 16, ty, 10, ink.ink2, align="right", mono=True)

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
        parts = [
            (a.tracks[p.track].title, 22, 1, True, 1.2),
            (a.title, 15, 1, False, 1.25),
            (a.artist + (f"   {a.year}" if a.year else ""), 15, 2, False, 1.25),
        ]
        for s in [1 - 0.04 * i for i in range(13)]:  # 100% down to 52%
            blocks = [
                (self._wrap(txt, size * s, w, bold, 99), size * s, c, bold, lh) for txt, size, c, bold, lh in parts
            ]
            total = sum(len(ls) * sz * lh for ls, sz, _, _, lh in blocks) + 6 * (len(blocks) - 1)
            if total <= h:
                break
        return blocks, total

    def draw_scope(self, a, sx, sy, sw, sh):
        """The 2D (XY) scope, filling the screen: the album's colour behind, the trace off-white or charcoal,
        whichever reads better. The gain never takes the trace past the edges: no clipping."""
        g = self.g
        l, r = self.scope.latest(2048)
        ground = hexc(album_colour(a))  # on the album's wash, the trace off-white or charcoal
        self.wash(album_colour(a), 0, 0, layout.W, H)
        colour = PAPER if contrast(PAPER, ground) >= contrast(CHARCOAL, ground) else CHARCOAL
        k = g.k
        # the 2D scope only
        fade = self.xyd.gate(l, r)  # the noise floor
        pts = self.xyd.points(l, r, sw * k, sh * k)
        for pts, mul in self.xyd.glow(pts, time.monotonic()):  # afterglow: earlier frames fade behind
            mul *= fade
            if mul < 0.003:
                continue
            parts, n = 16, len(pts)
            per = -(-n // parts)
            for q in range(parts):
                alpha = mul * (0.4 + 0.6 * ((q + 1) / parts) ** 1.6)  # phosphor: older parts fade
                c = tuple(round(ground[i] + (colour[i] - ground[i]) * alpha) for i in range(3))
                seg = pts[q * per : min(n, (q + 1) * per + 1)]
                if len(seg) > 1:
                    self._polyline(seg, sx * k, sy * k, c, max(1, round(2 * k)))

    def _polyline(self, pts, ox, oy, c, width):
        pl = (pts + (ox, oy)).tolist()  # plain floats: pygame rejects numpy float32
        if width <= 1:
            pygame.draw.aalines(self.g.s, c, False, pl)
        else:
            pygame.draw.lines(self.g.s, c, False, pl, width)
