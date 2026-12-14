"""An album's page."""

from __future__ import annotations


from .library import shown
from .look import (
    Ink,
    album_colour,
    with_units,
)

from . import layout
from .gfx import fmt_time
from .layout import H


class AlbumMixin:
    """An album's page. (mixed into ui.App)"""

    def draw_album(self, t):
        """The album on its wash: the cover, a mono line (year, songs, time), the title, the artist, its quality; its
        songs on the right without numbers, a hairline between them ("Disc 2" over a box set's next disc), Play first
        as desktop's outlined square button."""
        g = self.g
        a = self.lib.albums[self.cur["al"]]
        colour = album_colour(a)
        ink = Ink(colour)
        self.wash(colour, 0, 0, layout.W, H)
        g.vline(176, 0, H, ink.line)
        self.art.draw(self.cur["al"], 14, 14, 120)
        y = 14 + 120 + 8
        n = len(a.tracks)
        eyebrow = " · ".join(
            x for x in (a.year, f"{n} song{'s' if n != 1 else ''}", f"{max(1, round(a.total / 60))} min") if x
        )  # desktop's "41 min"
        g.text(eyebrow, 14, y + 6, 9.5, ink.ink2, maxw=148, mono=True)
        y += 14
        for ln in self._wrap(a.title, 15, 148, True, 2):
            g.text(ln, 14, y + 9, 15, ink.ink, bold=True)
            y += 18
        for ln in self._wrap(a.artist, 12, 148, False, 2):  # two lines, as the title
            g.text(ln, 14, y + 9, 12, ink.ink2)
            y += 15
        y += 7
        q, word, note = shown(a)
        g.dot(17, y + 6, 3, ink.good(q))
        g.text(word, 24, y + 6, 10, ink.ink2, maxw=138, mono=True)
        y += 15
        g.text(with_units(a.fmt), 14, y + 6, 10, ink.ink2, maxw=148, mono=True)
        for ln in self._wrap(note, 10, 148, False, 3, mono=True) if note else []:  # under the format; three lines, for
            # "…: sound stops at 28.0 kHz"
            y += 15
            g.text(ln, 14, y + 6, 10, ink.ink2, mono=True)
        self.rx0, self.rx1 = 177, layout.W
        it = self.items()
        playing = self.player.album == self.cur["al"] and self.player.current_album is not None
        discs = len({getattr(tr, "disc", 0) for tr in a.tracks}) > 1

        def row(k, y, cy, ink):
            x = it[k]
            if k and x != "shuffle":  # Play and Shuffle sit together
                g.hline(191, layout.W - 14, y, ink.line)
            if x in ("play", "shuffle"):  # desktop's Play: a 2-unit-cornered outline in the ink
                g.rect(191, cy - 11, 22, 22, ink.ink, r=2, line=1.2)
                g.icon(x, 191 + 2, cy, ink.ink, size=18)
                g.text(x.capitalize(), 223, cy, 14, ink.ink, bold=True)
                return
            tr = a.tracks[x]
            if discs and (x == 0 or a.tracks[x - 1].disc != tr.disc):  # a box set's next disc
                g.text(f"Disc {tr.disc or 1}", 191, y + 6, 8, ink.ink2, mono=True)
                cy += 4
            now = playing and self.player.track == x
            dw = g.text(fmt_time(tr.dur), layout.W - 14, cy, 10, ink.ink2, align="right", mono=True)
            right = layout.W - 14 - dw - 10
            if now:
                self.mini_scope(right - 12, cy, ink.ink)
                right -= 18
            g.text(tr.title, 191, cy, 13, ink.ink, bold=now, maxw=right - 191)

        self.rows(len(it), self.cur["i"], 6, 33.5, 9, row, ink)

    def _wrap(self, text, size, maxw, bold, lines, mono=False):
        words, out, cur = [], [], ""
        for w in text.split():  # a word wider than the line is broken across lines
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
            out = out[: lines - 1] + [self.g.fit(" ".join(out[lines - 1 :]), size, maxw, bold, mono)]
        return out
