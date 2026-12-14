"""The watercolour design, as desktop flacmn and the phone have it (owner, 2026-11-02; spcmn brand/design-research):
every album is washed in its own colour (its band in Albums and Artists, its page, Now playing), taken from its cover
(library.cover_colour, the same pick as desktop's and the phone's) unless one was chosen by hand on desktop flacmn
(colours.py); everything that isn't an album (list heads,
Library stats) is paper and charcoal. Words in TeX Gyre Heros, labels, formats, times and counts in IBM Plex Mono
(both bundled in assets/fonts with their licences). On the deck the paper and the washes are plain colour: no grain,
no blooms (owner, 2026-11-14).
"""
from __future__ import annotations

import os
import re
from collections import OrderedDict

import pygame

ASSETS = os.path.join(os.path.dirname(__file__), "assets")
FONTS = os.path.join(ASSETS, "fonts")
HEROS, HEROS_BOLD, MONO = (os.path.join(FONTS, n) for n in
                           ("texgyreheros-regular.otf", "texgyreheros-bold.otf", "IBMPlexMono-Medium.otf"))


def hexc(s: str):
    return tuple(int(s[i:i + 2], 16) for i in (1, 3, 5))


PAPER = hexc("#F6F4EE")
CHARCOAL = hexc("#2E2E33")
TEXT = hexc("#0F0D1A")                 # near-black: words on a light wash
STONE = hexc("#E6E2D8")                # a quiet fill (the selected row on paper)
TINT25 = hexc("#C4C2BF")               # hairlines on paper
TINT70 = hexc("#6A696B")               # secondary text on paper
GOOD = hexc("#1A634E")                 # the darker text green, for state words
DOT_GOOD = hexc("#20A76B")             # the quality dot, lossless and hi-res: desktop's --green, on every ground
WARN = hexc("#F4B73E")                 # what Check quality found (desktop's --amber)
LOSSY = hexc("#A3A1A8")                # lossy stays grey, not red (owner, 2026-10-22, kept 2026-11-02)
# an album without a cover follows the appearance, as desktop's NO_COVER (js/wash.js): off-white in light, charcoal in
# dark (2026-11-30, desktop is the design reference; was always charcoal, 2026-11-18). The App sets it.
NO_COVER = "#F6F4EE"


def set_no_cover(mode: str) -> None:
    global NO_COVER
    NO_COVER = "#2E2E33" if mode == "dark" else "#F6F4EE"


# ---- words on a wash: near-black or paper, whichever reads better (the phone's inkOn after its UX audit)

def _lum(c) -> float:
    lin = [(v / 255) / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in c[:3]]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def mix(a, b, t: float):
    """a blended toward b by t (0: a, 1: b)."""
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def ink_on(c):
    """Near-black or paper, whichever contrasts more; where neither reaches 4.5:1, pure black or white (desktop's
    inkOn, js/wash.js)."""
    d, l = contrast(TEXT, c), contrast(PAPER, c)
    if max(d, l) >= 4.5:
        return TEXT if d >= l else PAPER
    return (0, 0, 0) if contrast((0, 0, 0), c) >= contrast((255, 255, 255), c) else (255, 255, 255)


def detail_on(c):
    """Details on a wash: its ink at 82 %, or stronger where that would read under 4.5:1 (desktop's detailOn)."""
    ink = ink_on(c)
    for a in (0.82, 0.85, 0.9, 0.95):
        if contrast(mix(c, ink, a), c) >= 4.5:
            return mix(c, ink, a)
    return ink


class Ink:
    """The colours for words and lines on a ground: paper (charcoal words) or an album's wash (its ink)."""

    def __init__(self, ground=None):
        self.wash = ground is not None
        self.ground = hexc(ground) if isinstance(ground, str) else (ground or PAPER)
        if self.wash:
            self.ink = ink_on(self.ground)
            self.ink2 = detail_on(self.ground)
            self.line = mix(self.ground, self.ink, 0.14)         # hairlines, as between an album's songs
            self.sel = mix(self.ground, self.ink, 0.12)          # the knob's row
            if min(contrast(self.ink, self.sel), contrast(self.ink2, self.sel)) < 4.5:
                # a mid-tone wash: its ink would fall under 4.5:1 on a fill toward it, so the fill goes the other way
                # (darker under light words, lighter under dark ones), which only adds contrast (final UX pass)
                away = (0, 0, 0) if _lum(self.ink) > _lum(self.ground) else (255, 255, 255)
                self.sel = mix(self.ground, away, 0.12)
            # the progress bar's rest, and the scrubber's unplayed bars: 15 % keeps played against unplayed at 3:1 or
            # more on every wash (25 % fell to 2.87:1 on #886677; wording audit K2, 2026-12-01)
            self.track = mix(self.ground, self.ink, 0.15)
        else:
            self.ink, self.ink2, self.line, self.sel, self.track = CHARCOAL, TINT70, TINT25, STONE, TINT25

    def selected(self) -> "Ink":
        """The knob's row: its words and details read against the row's own fill (`sel`), not the ground. The ground's
        pair is kept where both reach 4.5:1 on the fill; else both are picked on it as on any wash (final UX pass,
        2026-11-30: a mid-tone album's ink was 3.7:1 on its 12 % fill, paper's grey details 4.2:1 on stone)."""
        s = Ink(self.sel)
        if contrast(self.ink, self.sel) >= 4.5 and contrast(self.ink2, self.sel) >= 4.5:
            s.ink, s.ink2 = self.ink, self.ink2
        s.sel = self.sel
        return s

    def good(self, q: str):
        """A quality dot's colour: green for lossless and hi-res, grey for lossy, on every ground (desktop's)."""
        return WARN if q == "warn" else DOT_GOOD if q != "lossy" else LOSSY


chosen = None       # colours.Chosen: colours picked by hand on desktop flacmn, over the cover's (set by the app)


def album_colour(a) -> str:
    """The album's wash: a colour chosen for it on desktop flacmn (owner, 2026-11-10), else its cover's, else
    the appearance's plain colour (NO_COVER)."""
    return (chosen.colour(a) if chosen is not None else "") or a.colour or NO_COVER


# ---- formats with their units (desktop's and the phone's withUnits)

def with_units(fmt: str) -> str:
    """"FLAC 16/44.1" -> "FLAC 16 bit 44.1 kHz", "MP3 320" -> "MP3 320 kbps", "M4A 226" (a lossy M4A in a cache
    from before 2026-12-01) -> "AAC 226 kbps": any bitrate gets kbps."""
    fmt = re.sub(r"\bM4A (\d{2,4})\b", r"AAC \1", fmt or "")
    fmt = re.sub(r"\b(\d{1,2})/(\d{2,3}(?:\.\d+)?)\b", r"\1 bit \2 kHz", fmt)
    return re.sub(r"\b([A-Za-z][A-Za-z0-9]*) (\d{2,4})\b(?![.\d]| (?:bit|kbps|kHz))", r"\1 \2 kbps", fmt)


# ---- the paper and the washes: plain colour (the owner took the watercolour texture off the deck, 2026-11-14)

def paper(size: tuple) -> pygame.Surface:
    s = pygame.Surface(size)
    s.fill(PAPER)
    return s


class Washes:
    """An album's colour as a plain fill at a size. Made once per colour and size and kept, so a list of bands costs
    a blit a row."""

    def __init__(self, keep: int = 48):
        self.keep = keep
        self.cache: OrderedDict = OrderedDict()

    def get(self, colour: str, w: int, h: int) -> pygame.Surface:
        key = (colour, w, h)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        s = pygame.Surface((w, h))
        s.fill(hexc(colour))
        self.cache[key] = s
        if len(self.cache) > self.keep:
            self.cache.popitem(last=False)
        return s


# ---- light and dark (owner, 2026-11-25): with nothing playing, every screen that isn't an album's own is off-white
# (light) or charcoal (dark), as desktop's Settings › Appearance; once a song is loaded (playing or paused) those
# screens take its album's colour instead. Kept in a small JSON file so the choice survives a restart and the phone
# service can set it too.

PLAIN = {"light": "#F6F4EE", "dark": "#2E2E33"}


def read_appearance(path: str | None, default: str = "light") -> str:
    import json
    if path:
        try:
            with open(path) as f:
                v = json.load(f).get("appearance")
            if v in PLAIN:
                return v
        except (OSError, ValueError, AttributeError):
            pass
    return default if default in PLAIN else "light"


def write_appearance(path: str | None, mode: str) -> None:
    import json
    if not path or mode not in PLAIN:
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"appearance": mode}, f)
    os.replace(tmp, path)
