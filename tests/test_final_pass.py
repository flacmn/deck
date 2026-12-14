"""The deck's findings from the release's final UX pass (lab/docs/release-2026-12/final/report.md, 2026-11-30)."""
import colorsys
import json

import pygame
import pytest

from conftest import flac_bytes
from piplayer import library
from piplayer.library import Album, Library, card_foot, shown
from piplayer.look import CHARCOAL, PAPER, Ink, contrast
from piplayer.player import SimPlayer
from piplayer.scope import SynthSource
from piplayer.ui import App, H, W


def album(**kw) -> Album:
    return Album(**{"dir": "A/B", "artist": "A", "title": "B", "year": "", "quality": "lossless",
                    "fmt": "FLAC 16/44.1", "rate": "", "colour": "", "size": 0, **kw})


# ---- F2: Mixed, as desktop says it

def test_lossless_and_lossy_songs_together_are_mixed(tmp_path):
    root = tmp_path / "m"
    both = root / "A" / "Both"
    both.mkdir(parents=True)
    (both / "01.flac").write_bytes(flac_bytes(44100, 16, 5, {"ALBUM": "Both", "TITLE": "One"}))
    (both / "02.mp3").write_bytes(b"\xff\xfb" + b"\0" * 400)
    res = root / "A" / "Resolutions"
    res.mkdir()
    (res / "01.flac").write_bytes(flac_bytes(44100, 16, 5, {"ALBUM": "Resolutions"}))
    (res / "02.flac").write_bytes(flac_bytes(96000, 24, 5, {"ALBUM": "Resolutions"}))
    by = {a.title: a for a in Library.scan(str(root)).albums}
    assert by["Both"].mixed
    assert not by["Resolutions"].mixed, "16 and 24 bit FLAC are all lossless: not mixed (desktop's rule)"


def test_mixed_is_said_on_the_page_and_card():
    a = album(mixed=True, origin={"label": "CD"})
    assert shown(a) == ("lossy", "Mixed", "CD · lossless and compressed songs")   # grey dot
    assert shown(album(mixed=True)) == ("lossy", "Mixed", "lossless and compressed songs")
    assert card_foot(a) == ("lossy", "Mixed")


def test_a_cache_from_before_mixed_is_read_again(music, tmp_path):
    assert library.CACHE_VERSION >= 8
    cache = tmp_path / "lib.json"
    Library.scan(str(music), str(cache))
    c = json.loads(cache.read_text())
    c["version"] = 7
    cache.write_text(json.dumps(c))
    assert Library.scan(str(music), str(cache)).changed == 2, "a version 7 cache is read in full"


# ---- F3: songs loose in the drive's root aren't an album

def test_loose_root_songs_are_not_an_album(tmp_path):
    root = tmp_path / "m"
    (root / "A" / "Real").mkdir(parents=True)
    (root / "A" / "Real" / "01.flac").write_bytes(flac_bytes(tags={"ALBUM": "Real"}))
    (root / "loose.flac").write_bytes(flac_bytes(tags={"TITLE": "Loose"}))
    (root / "CD1").mkdir()                                   # a disc folder in the root is an album of its own
    (root / "CD1" / "01.flac").write_bytes(flac_bytes())
    lib = Library.scan(str(root) + "/")
    assert sorted(a.dir for a in lib.albums) == ["A/Real", "CD1"]
    assert all(a.title != "." and a.dir != "." for a in lib.albums)
    assert "loose.flac" not in lib.by_uri


def test_loose_songs_alone_are_kept_as_loose_songs(tmp_path):
    root = tmp_path / "stick"                                 # no album folders: they're the only music there
    root.mkdir()
    (root / "a.flac").write_bytes(flac_bytes(tags={"TITLE": "A"}))
    (root / "b.flac").write_bytes(flac_bytes(tags={"TITLE": "B"}))
    (lib_album,) = Library.scan(str(root)).albums
    assert lib_album.title == "Loose songs" and len(lib_album.tracks) == 2


# ---- F4: the knob's row reads at 4.5:1 on every album colour

def sweep():
    for h in range(0, 360, 10):
        for l in (0.15, 0.25, 0.35, 0.45, 0.5, 0.55, 0.65, 0.75, 0.85):
            for s in (0.35, 0.7, 1.0):
                r, g, b = colorsys.hls_to_rgb(h / 360, l, s)
                yield "#%02X%02X%02X" % (round(r * 255), round(g * 255), round(b * 255))
    yield from ("#457B9D", "#EF233C", "#B56576", "#6D597A", "#808080", "#F6F4EE", "#2E2E33")


@pytest.mark.parametrize("ground", [None, PAPER, CHARCOAL])
def test_selected_row_on_paper_and_charcoal(ground):
    ink = Ink(ground)
    on = ink.selected()
    assert contrast(on.ink, ink.sel) >= 4.5 and contrast(on.ink2, ink.sel) >= 4.5


def test_selected_row_reads_on_every_album_colour():
    bad = []
    for c in sweep():
        ink = Ink(c)
        on = ink.selected()
        words, details = contrast(on.ink, ink.sel), contrast(on.ink2, ink.sel)
        if min(words, details) < 4.5:
            bad.append((c, round(words, 2), round(details, 2)))
    assert not bad, bad


@pytest.fixture
def app(music, tmp_path):
    pygame.init()
    pygame.display.set_mode((1, 1))
    lib = Library.scan(str(music), str(tmp_path / "c.json"))
    yield App(lib, SimPlayer(lib), SynthSource(), pygame.Surface((W * 2, H * 2)), 2)
    pygame.quit()


def test_the_album_page_selected_row_uses_its_own_ink(app):
    a = app.lib.albums[0]
    a.colour = "#457B9D"                                     # 3.68:1 before
    seen, text = [], app.g.text
    app.g.text = lambda s, x, y, size, colour, *r, **k: (seen.append((s, colour)), text(s, x, y, size, colour, *r, **k))[1]
    app.stack = [{"v": "home", "i": 0}, {"v": "album", "al": 0, "i": 0}]
    app.frame(0)
    app.g.text = text
    ink = Ink("#457B9D")
    play = dict(seen)["Play"]                                # the knob's row
    assert play == ink.selected().ink and contrast(play, ink.sel) >= 4.5
    assert dict(seen)[a.tracks[0].title] == ink.ink          # the rest keep the wash's ink


# ---- F8: a tile's edge only where it would vanish, and whenever no image was drawn

def edges(app, ai):
    calls, rect = [], app.g.rect
    app.g.rect = lambda x, y, w, h, *r, **k: (calls.append((w, h)), rect(x, y, w, h, *r, **k))[1]
    app.card(ai, 20, 40, 80, app.ground_ink(), "T", "S")
    app.g.rect = rect
    return sum(1 for w, h in calls if 1 in (w, h))


def test_tile_edge_only_where_it_would_vanish(app):
    app.stack = [{"v": "home", "i": 0}, {"v": "albums", "i": 0}]
    ground = app.ground()
    a = app.lib.albums[1]                                    # Nina Simone: no cover
    a.colour = ground
    assert edges(app, 1) == 4
    a.colour = "#457B9D"
    assert edges(app, 1) == 0, "a tile that stands out from its ground has no edge"
    b = app.lib.albums[0]                                    # a cover that won't load: a tile like any other
    b.cover, b.colour = ["file", "nowhere.png"], ground
    app.art.cache.clear()
    app.art.raw.clear()
    assert edges(app, 0) == 4


def test_upscaled_from_a_cd_or_a_lower_resolution_by_the_cutoff():
    """F6: as desktop, "upscaled from a CD" when the measured cut-off is under 26.8 kHz (2026-11-30)."""
    from piplayer.library import Album, shown
    from piplayer.verify import classify
    a = lambda **k: Album(**{"dir": "x", "artist": "a", "title": "t", "year": "", "rate": "", "colour": "", "size": 0,
                             "quality": "hires", "fmt": "FLAC 24/96", **k})
    assert shown(a(verdict={"verdict": "upsampled", "cutoff_hz": 21_800}))[2] == "Upscaled from a CD"
    assert shown(a(verdict={"verdict": "upsampled", "cutoff_hz": 25_700}))[2] == "Upscaled from a CD"     # a CD measures so
    assert shown(a(verdict={"verdict": "upsampled", "cutoff_hz": 28_000}))[2] == "Upscaled from a lower resolution: sound stops at 28.0 kHz"
    assert shown(a(verdict={"verdict": "upsampled"}))[2] == "Upscaled from a CD"          # kept before the cut-off was
    v = classify([("upsampled", 25_600), ("upsampled", 25_800), ("upsampled", 25_700)], [], True)
    assert v["verdict"] == "upsampled" and v["cutoff_hz"] == 25_700


# ---- the user re-check's N6 (2026-12-01): a lossy M4A is AAC with its kbps, as desktop

@pytest.mark.parametrize("kbps, fmt, shown_as", [(226, "AAC 226", "AAC 226 kbps"), (1411, "ALAC 16/44.1", "ALAC 16 bit 44.1 kHz")])
def test_an_m4a_is_named_by_its_codec(tmp_path, monkeypatch, kbps, fmt, shown_as):
    from piplayer.look import with_units
    adir = tmp_path / "Artist" / "Album"
    adir.mkdir(parents=True)
    (adir / "01.m4a").write_bytes(b"\0" * 64)
    info = {"sr": 44100, "bps": 16 if kbps > 600 else 0, "dur": 200.0, "kbps": kbps}
    monkeypatch.setattr(library, "_tinytag", lambda p: {"info": info, "tags": {"ALBUM": "Album"}, "pic": None})
    a = library._read_album(str(tmp_path), str(adir), [str(adir / "01.m4a")])
    assert a.fmt == fmt and with_units(a.fmt) == shown_as


@pytest.mark.parametrize("fmt, shown_as", [("M4A 226", "AAC 226 kbps"), ("MP3 320", "MP3 320 kbps"),
                                           ("WMA 128", "WMA 128 kbps"), ("FLAC 24/96", "FLAC 24 bit 96 kHz"),
                                           ("AAC 256 kbps", "AAC 256 kbps"), ("Mixed", "Mixed")])
def test_every_bitrate_has_kbps(fmt, shown_as):
    from piplayer.look import with_units
    assert with_units(fmt) == shown_as
