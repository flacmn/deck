"""Library stats."""

from __future__ import annotations


from .library import human_size
from .look import (
    with_units,
)

from . import layout
from .gfx import Q
from .layout import H


class StatsMixin:
    """Library stats. (mixed into ui.App)"""

    def draw_stats(self, t):
        """Paper and charcoal: how many albums are lossless, hi-res and lossy (a dot and a word, a thin bar), and the
        formats, with their units."""
        g = self.g
        ink = self.ground_ink()
        st = self.lib.stats()
        tot = st["total"] or 1
        y0 = self.head("Library stats", f"{st['total']} albums   {human_size(st['size'])}")
        g.hline(0, layout.W, y0 - 1, ink.line)
        g.vline(layout.W - 190, y0, H, ink.line)
        y = y0 + 14
        for q in ("lossless", "hires", "lossy"):
            n = st["quality"].get(q, 0)
            g.dot(19, y + 9, 3.5, ink.good(q))
            g.text(Q[q][0], 28, y + 9, 11, ink.ink, mono=True)
            g.text(
                f"{n} album{'s' if n != 1 else ''}", layout.W - 190 - 16, y + 9, 11, ink.ink2, align="right", mono=True
            )
            y += 18 + 5
            g.rect(16, y, layout.W - 190 - 32, 4, ink.line)
            if n:
                g.rect(16, y, max(4, (layout.W - 190 - 32) * n / tot), 4, ink.good(q))
            y += 4 + 16
        y = y0 + 10
        for name, n in st["formats"][:11]:
            g.text(with_units(name), layout.W - 190 + 16, y + 11, 10, ink.ink2, maxw=136, mono=True)
            g.text(str(n), layout.W - 16, y + 11, 10, ink.ink, align="right", mono=True)
            y += 22
