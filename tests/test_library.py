import os

from conftest import flac_bytes
from piplayer.library import Library, load_cover_bytes, read_flac


def test_read_flac(tmp_path):
    p = tmp_path / "x.flac"
    p.write_bytes(flac_bytes(96000, 24, 12.5, {"title": "Hi", "ARTIST": " Someone "}, picture=b"PNGDATA"))
    m = read_flac(str(p))
    assert m["info"] == {"sr": 96000, "bps": 24, "dur": 12.5}
    assert m["tags"]["TITLE"] == "Hi" and m["tags"]["ARTIST"] == "Someone"
    off, n, ptype = m["pic"]
    assert ptype == 3 and p.read_bytes()[off:off + n] == b"PNGDATA"


def test_not_flac(tmp_path):
    p = tmp_path / "x.flac"
    p.write_bytes(b"ID3 something")
    assert read_flac(str(p)) is None


def test_scan_groups_discs_and_reads_quality(music, tmp_path):
    lib = Library.scan(str(music), str(tmp_path / "cache" / "lib.json"))
    assert [a.artist for a in lib.albums] == ["The Beatles", "Nina Simone"]   # "The" ignored when sorting
    beatles, nina = lib.albums
    assert [t.title for t in beatles.tracks] == ["Song 1-1", "Song 1-2", "Song 2-1", "Song 2-2"]
    assert beatles.quality == "lossless" and beatles.fmt == "FLAC 16/44.1"
    assert beatles.cover == ["file", "The Beatles/White Album/cover.png"]
    assert nina.quality == "hires" and nina.fmt == "FLAC 24/96" and nina.year == "1965"
    assert len(nina.tracks) == 2                                             # the ._ file is skipped
    assert lib.by_uri["Nina Simone/Pastel Blues/02 - Nobody Knows You.flac"] == (1, 1)
    assert nina.colour == ""                         # no cover: no colour (washed in the no-cover indigo)


def test_cache_reused_and_refreshed(music, tmp_path):
    cache = str(tmp_path / "lib.json")
    assert Library.scan(str(music), cache).changed == 2
    assert Library.scan(str(music), cache).changed == 0
    extra = music / "Nina Simone" / "Pastel Blues" / "03 - Tell Me More.flac"
    extra.write_bytes(flac_bytes(96000, 24, 100, {"ALBUM": "Pastel Blues", "TITLE": "Tell Me More"}))
    lib = Library.scan(str(music), cache)
    assert lib.changed == 1 and len(lib.albums[1].tracks) == 3
    os.remove(extra)
    os.remove(music / "Nina Simone" / "Pastel Blues" / "01 - Be My Husband.flac")
    os.remove(music / "Nina Simone" / "Pastel Blues" / "02 - Nobody Knows You.flac")
    lib = Library.scan(str(music), cache)
    assert len(lib.albums) == 1 and lib.changed == 1                         # a removed album counts as a change


def test_embedded_cover(tmp_path):
    root = tmp_path / "m" / "A" / "B"
    root.mkdir(parents=True)
    (root / "1.flac").write_bytes(flac_bytes(picture=b"IMG"))
    lib = Library.scan(str(tmp_path / "m"))
    assert lib.albums[0].cover[0] == "flac"
    assert load_cover_bytes(lib.root, lib.albums[0].cover) == b"IMG"


def test_old_cache_quality_cd_read_as_lossless(music, tmp_path):
    cache = tmp_path / "lib.json"
    Library.scan(str(music), str(cache))
    cache.write_text(cache.read_text().replace('"quality": "lossless"', '"quality": "cd"'))   # a cache from before
    lib = Library.scan(str(music), str(cache))
    assert lib.changed == 0                                                  # read as before, no rescan
    assert [a.quality for a in lib.albums] == ["lossless", "hires"]
    assert '"cd"' not in cache.read_text()                                   # and saved in the new form
    assert lib.stats()["quality"] == {"lossless": 1, "hires": 1, "lossy": 0}


def test_cover_colour_is_desktops_pick(tmp_path):
    import pygame
    from piplayer.library import cover_colour
    s = pygame.Surface((64, 64))
    s.fill((240, 200, 200))                                      # light pink: darkened to 50 % lightness
    pygame.draw.rect(s, (20, 60, 160), (0, 0, 64, 40))          # mostly a strong blue: the pick
    pygame.image.save(s, str(tmp_path / "c.png"))
    r, g, b = (int(cover_colour(str(tmp_path / "c.png"))[i:i + 2], 16) for i in (1, 3, 5))
    assert b > 120 and r < 60
