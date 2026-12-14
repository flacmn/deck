import pygame

from conftest import flac_bytes
from piplayer.library import Library
from piplayer.player import SimPlayer
from piplayer.scope import SynthSource
from piplayer.ui import App, H, W
from piplayer.watch import DriveWatch, signature


def add_album(root, artist, title):
    d = root / artist / title
    d.mkdir(parents=True)
    (d / "01.flac").write_bytes(flac_bytes(44100, 16, 3.0, {"TITLE": "One", "ARTIST": artist, "ALBUM": title}))


def test_new_albums_are_read_without_a_restart(music, tmp_path):
    cache = str(tmp_path / "c.json")
    Library.scan(str(music), cache)                             # as read at start-up
    w = DriveWatch(str(music), cache, settle=0.01)
    assert not w.check() and w.take() is None                   # nothing changed: nothing read
    add_album(music, "Aphex Twin", "Drukqs")
    assert w.check()
    lib = w.take()
    assert [a.title for a in lib.albums if a.artist == "Aphex Twin"] == ["Drukqs"]
    assert lib.changed == 1                                     # only the new album was read; the rest from the cache
    assert w.take() is None and w.status == ""


def test_a_drive_mounted_on_the_folder_changes_its_signature(tmp_path):
    (tmp_path / "music").mkdir()
    empty = signature(str(tmp_path / "music"))
    add_album(tmp_path / "music", "Nina Simone", "Pastel Blues")
    assert signature(str(tmp_path / "music")) != empty
    assert signature(str(tmp_path / "gone")) == ("missing",)


def test_the_library_is_swapped_and_what_plays_carries_on(music, tmp_path):
    pygame.init()
    pygame.display.set_mode((1, 1))
    lib = Library.scan(str(music), str(tmp_path / "c.json"))
    player = SimPlayer(lib)
    app = App(lib, player, SynthSource(), pygame.Surface((W * 2, H * 2)), 2)
    playing = next(i for i, a in enumerate(lib.albums) if a.title == "Pastel Blues")
    player.play_album(playing, 0)
    app.stack = [{"v": "home", "i": 2}, {"v": "albums", "i": 1}]
    add_album(music, "Aphex Twin", "Drukqs")                    # sorts first: every index moves
    app.reading = "Reading 1 of 3 albums…"
    app.frame(0)
    app.replace_library(Library.scan(str(music), str(tmp_path / "c.json")))
    assert app.player.current_album.title == "Pastel Blues"
    assert [s["v"] for s in app.stack] == ["home"]              # the albums list changed under it
    app.frame(0)
    pygame.quit()
