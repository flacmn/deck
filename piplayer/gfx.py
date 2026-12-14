"""Drawing: the canvas helpers (Gfx) and the cover cache (Art), and the words and times the screens share."""

from __future__ import annotations

import io
import math
from collections import OrderedDict

import pygame

from .library import Library, load_cover_bytes, shown
from .look import (
    HEROS,
    HEROS_BOLD,
    MONO,
    CHARCOAL,
    Ink,
    album_colour,
    hexc,
    ink_on,
    with_units,
)

# lossless and hi-res are both high quality, and shown alike: neither is ranked above the other. A dot and a word
# green for lossless and hi-res, grey for lossy (look.Ink.good)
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
            except (OSError, pygame.error):  # the bundled fonts are missing: the system's
                self._fonts[key] = pygame.font.SysFont(None, max(1, round(size * self.k * 1.3)), bold=bold)
        return self._fonts[key]

    def P(self, v: float) -> int:
        return round(v * self.k)

    def rect(self, x, y, w, h, c, r=0, line=0):
        """A filled rectangle, or with `line` an outline that many units thick."""
        pygame.draw.rect(
            self.s,
            c,
            (self.P(x), self.P(y), max(1, self.P(x + w) - self.P(x)), max(1, self.P(y + h) - self.P(y))),
            max(1, self.P(line)) if line else 0,
            border_radius=self.P(r),
        )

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
        elif name == "pair":  # two rings linked: a phone and the deck
            w = max(1, self.P(1.75 * u))
            pygame.draw.circle(self.s, c, p(8, 12), self.P(5 * u), w)
            pygame.draw.circle(self.s, c, p(16, 12), self.P(5 * u), w)
        elif name == "room":  # a curve with its peak cut: room correction
            pts = [p(2 + i * 2, 12 - 6 * math.sin(i * 0.9) * (0.4 if 2 <= i <= 4 else 1)) for i in range(11)]
            pygame.draw.lines(self.s, c, False, pts, max(1, self.P(1.75 * u)))
        elif name == "look":  # a circle half filled: light and dark
            pygame.draw.circle(self.s, c, p(12, 12), self.P(8 * u), max(1, self.P(1.75 * u)))
            pygame.draw.circle(self.s, c, p(12, 12), self.P(8 * u), 0, draw_top_right=True, draw_bottom_right=True)
        elif name == "power":  # the power symbol: a ring open at the top, a bar through the gap
            w = max(1, self.P(1.75 * u))
            pygame.draw.arc(
                self.s,
                c,
                (self.P(x + 4 * u), self.P(y + 5 * u), self.P(16 * u), self.P(16 * u)),
                math.radians(125),
                math.radians(415),
                w,
            )
            pygame.draw.line(self.s, c, p(12, 3), p(12, 12), w)
        elif name == "image":  # desktop's outline image icon: an album without a cover
            w = max(1, self.P(1.75 * u))
            pygame.draw.rect(
                self.s,
                c,
                (self.P(x + 3 * u), self.P(y + 3 * u), self.P(18 * u), self.P(18 * u)),
                w,
                border_radius=self.P(2 * u),
            )
            pygame.draw.circle(self.s, c, p(9, 9), self.P(2 * u), w)
            pygame.draw.lines(self.s, c, False, [p(21, 15), p(16, 10), p(5, 21)], w)
        elif name == "shuffle":  # desktop's shuffle: two crossing arrows
            w = max(1, self.P(1.75 * u))
            pygame.draw.lines(self.s, c, False, [p(4, 7), p(8, 7), p(16, 17), p(20, 17)], w)
            pygame.draw.lines(self.s, c, False, [p(4, 17), p(8, 17), p(16, 7), p(20, 7)], w)
            pygame.draw.lines(self.s, c, False, [p(17, 4), p(20, 7), p(17, 10)], w)
            pygame.draw.lines(self.s, c, False, [p(17, 14), p(20, 17), p(17, 20)], w)
        elif name == "artist":  # a head and shoulders
            pygame.draw.circle(self.s, c, p(12, 8), self.P(4 * u), max(1, self.P(1.75 * u)))
            pygame.draw.arc(
                self.s,
                c,
                (self.P(x + 4 * u), self.P(y + 14 * u), self.P(16 * u), self.P(14 * u)),
                0.05,
                3.09,
                max(1, self.P(1.75 * u)),
            )

    def quality(self, a, x, cy, ink: Ink, align="left", size=10, fmt=True, maxw=None) -> float:
        """An album's quality as a dot and its word (Hi-res, Lossless or Compressed: `shown`), in mono, with its format
        (and units) after it, then where it came from and what the check found, as spaced words: "Lossless   FLAC 24 bit
        96 kHz   Upscaled from a CD"."""
        q, word, note = shown(a)
        text = "   ".join(t for t in (word, with_units(a.fmt) if fmt else "", note) if t)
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
                if m < 1:  # keep a modest master copy: the largest cover is 120 units
                    size = (max(1, round(w * m)), max(1, round(h * m)))
                    try:
                        img = pygame.transform.smoothscale(img, size)
                    except ValueError:  # palette images can't be smoothscaled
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
                side = min(w, h)  # object-fit: cover
                crop = img.subsurface(((w - side) // 2, (h - side) // 2, side, side))
                try:
                    tile.blit(pygame.transform.smoothscale(crop, (px, px)), (0, 0))
                except ValueError:
                    tile.blit(pygame.transform.scale(crop, (px, px)), (0, 0))
            else:  # desktop's outline image icon, in the tile's ink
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
