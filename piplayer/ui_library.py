"""Albums, Artists and an artist's albums: the card grid and the order the cards come in."""

from __future__ import annotations


from .library import title_key, card_foot
from .look import (
    Ink,
    album_colour,
    hexc,
)

from . import layout
from .layout import H


class LibraryMixin:
    """Albums, Artists and an artist's albums: the card grid and the order the cards come in. (mixed into ui.App)"""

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
        """Where Albums or Artists opens the first time: on the most listened album or artist."""
        most = self.most_listened()
        if most is None:
            return 0
        if view == "albums":
            return self.album_order().index(most)
        counts = self.plays.by_album(self.lib)
        ar = self.artists()
        return max(range(len(ar)), key=lambda k: sum(counts.get(i, (0, 0))[0] for i in ar[k][1]))

    # -- the card grid (as desktop's and the phone's album cards): three to a row, each the cover
    # square with square corners, then its title, a line under it and a mono foot. The knob walks the cards left to
    # right, row by row; the knob's card is framed in the ground's ink, and its row is kept at the top with the next
    # row showing under it.
    COLS = 3  # cards across

    def card_layout(self) -> tuple[float, float, float, float]:
        """(the cover's side, the gap between cards, the left edge, a row's height), from the screen's size: as big as
        lets COLS cards across, and a row and a peek of the next under the head."""
        n, pad, gap, words, peek = self.COLS, 16, 14, 48, 34
        words += 15  # a title may take two lines
        side = min((layout.W - 2 * pad - (n - 1) * gap) / n, H - self.HEAD - 8 - words - peek)
        return side, gap, (layout.W - n * side - (n - 1) * gap) / 2, side + words + 14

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
                    if k == sel:  # the knob's card: a frame of ink round its cover
                        for fx, fy, fw, fh in (
                            (x - 5, y - 5, side + 10, 2),
                            (x - 5, y + side + 3, side + 10, 2),
                            (x - 5, y - 5, 2, side + 10),
                            (x + side + 3, y - 5, 2, side + 10),
                        ):
                            self.g.rect(fx, fy, fw, fh, ink.ink)
        self.g.rect(0, 0, layout.W, self.HEAD, hexc(self.ground()))  # the head over a row scrolled under it
        self.head(title, f"{sel + 1} of {n}" if n else sub, x0)

    def card(
        self,
        ai: int,
        x,
        y,
        side,
        ink: Ink,
        title: str,
        sub: str,
        foot: str | None = None,
        cover: int | None = None,
        playing: bool | None = None,
    ):
        """One card. `foot` None: the album's quality, a dot and a word with its format; else that mono line."""
        g, a = self.g, self.lib.albums[ai]
        ci = ai if cover is None else cover
        drawn = self.art.draw(ci, x, y, side)
        if not drawn and hexc(album_colour(self.lib.albums[ci])) == hexc(self.ground()):
            # a tile (no cover, or one that won't load) the colour of its ground would vanish: its edge, faintly
            for fx, fy, fw, fh in (
                (x, y, side, 1),
                (x, y + side - 1, side, 1),
                (x, y, 1, side),
                (x + side - 1, y, 1, side),
            ):
                g.rect(fx, fy, fw, fh, ink.line)
        ty = y + side + 14
        if playing is None:
            playing = self.player.album == ai and self.player.current_album is not None
        lines = self._wrap(title, 13, side - (18 if playing else 0), True, 2)  # two lines, then cut
        for ln in lines:
            w = g.text(ln, x, ty, 13, ink.ink, bold=True)
            ty += 15
        ty -= 15
        if playing:
            self.mini_scope(x + w + 5, ty, ink.ink)
        g.text(sub, x, ty + 16, 11, ink.ink2, maxw=side)
        if foot is None:
            key, text = card_foot(a)  # the quality word alone, as every flacmn app's cards
            if text:
                g.dot(x + 3, ty + 31, 3, ink.good(key))
                g.text(g.fit(text, 9, side - 10, mono=True), x + 10, ty + 31, 9, ink.ink2, mono=True)
        else:
            g.text(foot, x, ty + 31, 9, ink.ink2, maxw=side, mono=True)

    def empty(self, y0):
        g = self.g
        ink = self.ground_ink()
        g.text("No music found", 14, y0 + 30, 15, ink.ink, bold=True)  # heading, one grey line, the way to fill it
        g.text(f"Nothing in {self.lib.root}", 14, y0 + 54, 11, ink.ink2, maxw=layout.W - 28)
        g.text("Send albums from flacmn on your computer or phone", 14, y0 + 76, 12, ink.ink, maxw=layout.W - 28)

    def draw_albums(self, t):
        A = self.lib.albums
        n = len(A)
        if not n:
            self.head("Albums")
            return self.empty(self.HEAD)
        order = self.album_order()

        def card(k, x, y, side, ink):
            a = A[order[k]]
            self.card(order[k], x, y, side, ink, a.title, "   ".join(v for v in (a.artist, a.year) if v))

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

            plain = lambda s: "".join(
                c for c in unicodedata.normalize("NFKD", s.casefold().strip()) if not unicodedata.combining(c)
            )
            groups: dict = {}
            for i, a in enumerate(self.lib.albums):
                groups.setdefault(plain(a.artist), []).append(i)
            A = self.lib.albums
            out = [(Counter(A[i].artist for i in idx).most_common(1)[0][0], idx) for idx in groups.values()]
            out.sort(key=lambda e: min(e[1]))  # where the artist first appears in the library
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
            self.card(
                self.artist_album(albums),
                x,
                y,
                side,
                ink,
                name,
                f"{m} album{'s' if m != 1 else ''}",
                foot=", ".join(self.lib.albums[i].title for i in albums),
                playing=here in albums,
            )

        self.cards("Artists", "", n, card)

    def draw_artist(self, t):
        name, albums = self.artists()[self.cur["ar"]]

        def card(k, x, y, side, ink):
            a = self.lib.albums[albums[k]]
            self.card(albums[k], x, y, side, ink, a.title, a.year or a.artist)

        self.cards(name, "", len(albums), card)
