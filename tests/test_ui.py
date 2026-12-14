import pygame
import pytest

from piplayer.library import Library
from piplayer.player import SimPlayer
from piplayer.scope import SynthSource
from piplayer.ui import App, H, W


@pytest.fixture
def app(music, tmp_path):
    pygame.init()
    pygame.display.set_mode((1, 1))
    lib = Library.scan(str(music), str(tmp_path / "c.json"))
    p = SimPlayer(lib)
    surf = pygame.Surface((W * 2, H * 2))
    yield App(lib, p, SynthSource(), surf, 2)
    pygame.quit()


def views(app):
    return [s["v"] for s in app.stack]


def test_knob_navigation(app):
    app.frame(0)
    app.right_turn(1)
    app.right_turn(1)  # past Artists to Albums
    app.right_push()
    assert views(app) == ["home", "albums"]
    app.right_turn(1)  # A to Z: "The Beatles" (as Beatles), then Pastel Blues
    app.right_push()
    assert views(app) == ["home", "albums", "album"] and app.lib.albums[app.cur["al"]].title == "Pastel Blues"
    app.frame(0)
    app.right_turn(1)  # past Shuffle
    app.right_turn(1)
    app.right_turn(1)  # the second track
    app.right_push()
    assert views(app) == ["home", "albums", "album", "now"]
    assert app.player.album == 1 and app.player.track == 1 and app.player.playing
    app.frame(0)
    app.right_push()
    assert app.scope_tab and app.xy
    app.frame(0)
    app.left_push()
    assert not app.player.playing
    app.left_turn(-1)
    assert app.player.volume == 37  # 42, down 5 a click
    for _ in range(5):
        app.right_hold()
    assert views(app) == ["home"]


def test_list_stops_at_ends(app):
    app.stack.append({"v": "albums", "i": 0})
    app.right_turn(-1)
    assert app.cur["i"] == 0
    for _ in range(10):
        app.right_turn(1)
    assert app.cur["i"] == len(app.lib.albums) - 1


def test_every_screen_draws(app):
    app.player.play_album(0, 0)
    for stack in (
        [{"v": "home", "i": 0}],
        [{"v": "pair", "i": 0}],
        [{"v": "albums", "i": 0}],
        [{"v": "album", "al": 0, "i": 3}],
        [{"v": "artists", "i": 1}],
        [{"v": "artist", "ar": 0, "i": 0}],
        [{"v": "now", "i": 0}],
        [{"v": "stats", "i": 0}],
    ):
        app.stack = stack
        for xy in (False, True):
            app.xy = xy
            app.frame(1.0)


def test_empty_library_draws(tmp_path):
    pygame.init()
    pygame.display.set_mode((1, 1))
    lib = Library(str(tmp_path), [])
    app = App(lib, SimPlayer(lib), SynthSource(), pygame.Surface((W, H)), 1)
    for v in ("home", "albums", "now", "stats"):
        app.stack = [{"v": v, "i": 0}]
        app.frame(0)
        app.right_push()
        app.right_turn(1)
    pygame.quit()


def test_now_playing_tabs_and_nothing_clipped(app):
    from piplayer.library import Track

    a = app.lib.albums[0]
    a.tracks[0] = Track(
        a.tracks[0].path,
        "An Extraordinarily Long Track Title That Would Never Fit On One Line Of "
        "The Little Screen Supercalifragilisticexpialidociousness",
        200.0,
    )
    app.player.play_album(0, 0)
    app.stack = [{"v": "home", "i": 0}, {"v": "now", "i": 0}]
    app.frame(0)
    blocks, total = app._info
    assert total <= 220 and len(blocks[0][0]) >= 2  # wrapped, and fits beside the cover
    for lines, size, _, bold, _ in blocks:
        assert all(app.g.width(ln, size, bold) <= W - 16 - 252 + 0.5 for ln in lines)
        assert "…" not in "".join(lines)
    app.right_push()
    assert app.scope_tab and app.xy  # the 2D scope
    import numpy as np

    loud = (np.sin(np.arange(2048) / 7) * 0.99).astype(np.float32)
    app.scope.latest = lambda n=2048: (loud, loud.copy())
    for _ in range(3):
        app.frame(0)
    pts = app.xyd.points(loud, -loud, 456, 296)
    assert (pts[:, 0] >= 0).all() and (pts[:, 0] <= 456).all() and (pts[:, 1] >= 0).all() and (pts[:, 1] <= 296).all()
    app.right_push()
    assert not app.scope_tab


def test_the_screen_sleeps_to_the_scope(app):
    app.idle = 10
    app.stack = [{"v": "home", "i": 1}, {"v": "albums", "i": 0}]
    app.touched -= 11  # nobody has touched a knob for 11 s
    app.frame(0)
    assert not app.asleep  # nothing loaded: it never sleeps
    app.player.play_album(0, 0)
    app.frame(0)
    assert app.asleep and app.cur["v"] == "albums"
    app.player.toggle()  # paused: still asleep, on the album's wash with a
    app.frame(0)  # still dot
    assert app.asleep
    app.player.toggle()
    app.right_turn(1)  # a knob wakes it, and does nothing else
    assert not app.asleep and app.cur["i"] == 0
    app.right_turn(1)
    assert app.cur["i"] == 1


def drawn_text(app, stack):
    """Every string the screen draws for this stack."""
    seen, text = [], app.g.text
    app.g.text = lambda s, *a, **k: (seen.append(s), text(s, *a, **k))[1]
    app.stack = stack
    app.frame(0)
    app.g.text = text
    return seen


def test_home_menu(app):
    seen = drawn_text(app, [{"v": "home", "i": 0}])
    assert "player" not in seen and "2 albums" not in seen  # the flacmn mark alone: no count
    assert [s for s in seen if s in ("Now playing", "Artists", "Albums", "Library stats")] == [
        "Now playing",
        "Artists",
        "Albums",
        "Library stats",
    ]


def test_home_without_anything_playing_has_no_bar(app):
    assert app.player.current_album is None
    assert "Nothing playing" not in drawn_text(app, [{"v": "home", "i": 0}])  # the menu and logo fill the screen
    app.player.play_album(0, 0)
    assert "Nothing playing" not in drawn_text(app, [{"v": "home", "i": 0}])
    assert app.lib.albums[0].tracks[0].title in drawn_text(app, [{"v": "home", "i": 0}])


def test_albums_a_to_z(app):
    from piplayer.library import Album, title_key

    mk = lambda t, ar="X": Album("d", ar, t, "", "lossless", "", "", "#000000", 0)
    titles = ["The Wall", "“Awaken, My Love!”", "10 Songs", "2 Songs", "abbey road", "Blonde"]
    assert [a.title for a in sorted(map(mk, titles), key=title_key)] == [
        "2 Songs",
        "10 Songs",
        "abbey road",
        "“Awaken, My Love!”",
        "Blonde",
        "The Wall",
    ]
    assert [app.lib.albums[i].title for i in app.album_order()] == ["The Beatles", "Pastel Blues"]


def test_artists_merge_spellings(app):
    a = app.lib.albums[1]
    app.lib.albums[0].artist = "Nina Simóne"  # the same artist, tagged with an accent
    app._artists_for = None
    ((name, albums),) = app.artists()  # one artist, both albums
    assert albums == [0, 1] and name in ("Nina Simone", "Nina Simóne") and a.artist == "Nina Simone"


def test_artists_lead_to_their_albums(app):
    assert [name for name, _ in app.artists()] == ["The Beatles", "Nina Simone"]
    app.stack = [{"v": "home", "i": 1}]
    app.right_push()
    assert views(app) == ["home", "artists"]
    app.right_turn(1)
    app.right_push()  # Nina Simone
    assert views(app) == ["home", "artists", "artist"] and app.items() == [1]
    app.frame(0)
    app.right_push()
    assert views(app) == ["home", "artists", "artist", "album"] and app.cur["al"] == 1
    seen = drawn_text(app, [{"v": "home", "i": 1}, {"v": "artists", "i": 1}])
    assert {"Artists", "Nina Simone", "1 album", "The Beatles"} <= set(seen)


def test_quality_labels(app):
    from piplayer.ui import Q

    assert {q: v[0] for q, v in Q.items()} == {"lossless": "Lossless", "hires": "Hi-res", "lossy": "Compressed"}
    from piplayer.look import Ink

    assert Ink().good("lossless") == Ink().good("hires") != Ink().good("lossy")  # shown alike, neither ranked higher
    seen = drawn_text(app, [{"v": "stats", "i": 0}])
    assert {"Lossless", "Hi-res", "Compressed"} <= set(seen)
    assert not any("CD" in s for s in seen)


def test_logo_is_the_static_charcoal_mark():
    pygame.init()
    from piplayer.logo import Logo

    logo = Logo(204)
    a, b = pygame.Surface((204, 70), pygame.SRCALPHA), pygame.Surface((204, 70), pygame.SRCALPHA)
    logo.draw(a, 0, 0, 0.0)
    logo.draw(b, 0, 0, 5.3)
    assert pygame.image.tobytes(a, "RGBA") == pygame.image.tobytes(b, "RGBA")  # it doesn't move
    px = pygame.surfarray.pixels3d(logo.img)[pygame.surfarray.pixels_alpha(logo.img) > 0]
    assert len(px) and (px == (0x2E, 0x2E, 0x33)).all()  # charcoal
    pygame.quit()


def test_albums_are_cards(app):
    seen = drawn_text(app, [{"v": "home", "i": 1}, {"v": "albums", "i": 1}])
    assert {"Pastel Blues", "Nina Simone   1965"} <= set(seen)
    assert {"Hi-res", "Lossless"} & set(seen)  # the quality word on the card
    assert not any("kHz" in s or s.startswith("FLAC") for s in seen)  # the format is on the album's page only
    assert "ARTIST" not in seen


def test_card_foot_is_the_quality_word():
    """Hi-res · Lossless · Compressed on every flacmn app's cards, honest by the check."""
    from piplayer.library import Album, card_foot

    a = lambda **k: Album(
        **{"dir": "x", "artist": "a", "title": "t", "year": "", "rate": "", "colour": "", "size": 0, **k}
    )
    assert card_foot(a(quality="lossless", fmt="FLAC 16/44.1")) == ("lossless", "Lossless")
    assert card_foot(a(quality="hires", fmt="FLAC 24/96")) == ("hires", "Hi-res")
    assert card_foot(a(quality="lossy", fmt="MP3 320")) == ("lossy", "Compressed")
    assert card_foot(a(quality="lossless", fmt="FLAC 16/44.1", mixed=True)) == ("lossy", "Mixed")
    assert card_foot(a(quality="lossless", fmt="FLAC 16/44.1", origin={"label": "CD"})) == ("lossless", "Lossless")
    assert card_foot(a(quality="hires", fmt="FLAC 24/96", verdict={"verdict": "upsampled"})) == ("lossless", "Lossless")
    assert card_foot(a(quality="lossless", fmt="FLAC 16/44.1", verdict={"verdict": "lossy_source"})) == (
        "lossy",
        "Compressed",
    )


def test_most_listened_first_and_the_ground(app):
    assert app.home_colour() is None and app.ground() == "#F6F4EE"  # nothing loaded: off-white
    nina = app.lib.albums[1]
    for _ in range(3):
        app.plays.add(nina.tracks[0].path)
    assert app.most_listened() == 1 and app.home_colour() is None  # no most-listened wash
    app.player.play_album(1, 0)
    assert app.ground() == (nina.colour or "#F6F4EE")  # a song loaded: its album's colour (no cover: the appearance's)
    app.player.toggle()
    assert app.ground() == (nina.colour or "#F6F4EE")  # paused keeps it
    app.stack = [{"v": "home", "i": 2}]
    app.right_push()  # Albums opens on Nina Simone's, A to Z
    assert app.cur["v"] == "albums" and app.album_order()[app.cur["i"]] == 1
    app.right_hold()
    app.right_push()  # the second time, at the top
    assert app.cur["i"] == 0


def test_a_song_counts_after_30_seconds(tmp_path):
    from piplayer.plays import Plays

    p = Plays(str(tmp_path / "plays.json"))
    t = 0.0
    while t < 29:
        assert not p.listen("a.flac", t, 200, True)
        t += 0.5
    p.listen("a.flac", 120, 200, True)  # a seek forward isn't listening
    assert not p.plays
    for t in range(121, 135):
        p.listen("a.flac", t, 200, True)
    assert len(Plays(str(tmp_path / "plays.json")).plays) == 1


def test_home_has_no_recently_added(app):
    assert "Recently added" not in drawn_text(app, [{"v": "home", "i": 0}])
    assert app.items()[:4] == ["now", "artists", "albums", "stats"] and "recent" not in app.items()


def test_a_song_started_opens_on_the_cover_and_scrubber(app):
    import numpy as np

    app.waves.ffmpeg = None  # no real ffmpeg: the shape is given below
    app.stack = [{"v": "home", "i": 0}, {"v": "album", "al": 0, "i": 1}]
    app.scope_tab = app.xy = True  # the scope was showing for the last song
    app.right_push()
    assert app.cur["v"] == "now" and not app.scope_tab and not app.xy
    a = app.player.current_album
    path = app.lib.full(a.tracks[app.player.track].path)
    app.frame(0)  # a plain bar until the song's shape is read
    app.waves.have[path] = np.linspace(0.1, 1, 512).astype(np.float32)
    seen = []
    rect = app.g.rect
    app.g.rect = lambda *a, **k: (seen.append(a), rect(*a, **k))[1]
    app.frame(0)
    app.g.rect = rect
    assert sum(1 for r in seen if r[2] == 2) == (W - 32) // 3  # the scrubber's bars, the width of the screen
    blocks, total = app._info
    assert total <= 220 - 34  # the song, album and artist clear the quality line


def big_library(app, titles):
    from dataclasses import replace
    from piplayer.library import Library

    a = app.lib.albums[0]
    app.lib = Library(app.lib.root, [replace(a, title=t, dir=f"d{k}") for k, t in enumerate(titles)])
    app.art = type(app.art)(app.lib, app.g)


def test_hold_left_turn_right_jumps_by_letter(app):
    big_library(app, ["Abbey Road", "Aja", "The Bends", "Blue", "Blonde", "Café Tacvba", "Kid A", "1999", "'Zeppelin'"])
    app.stack = [{"v": "albums", "i": 0}]
    letters = app.letters()
    assert letters == ["#", "A", "A", "B", "B", "B", "C", "K", "Z"]  # A to Z, numbers first; "The" ignored
    app.cur["i"] = 1
    app.left_down_()
    app.right_turn(1)
    assert letters[app.cur["i"]] == "B" and app.letter == "B" and app.cur["i"] == 3
    app.right_turn(1)
    assert app.letter == "C"
    app.right_turn(-1)
    app.right_turn(-1)
    assert app.cur["i"] == 1 and app.letter == "A"
    assert "A" in drawn_text(app, app.stack)  # shown big while held
    playing = app.player.playing
    app.left_up()
    assert app.player.playing == playing  # the chord was not a play/pause


def click(app, times):
    for _ in range(times):
        app.left_down_()
        app.left_up()


def settle_clicks(app):
    app._click_at -= app.click_gap + 0.01  # no further click came
    app.clicks_due()


def test_left_release_without_a_turn_is_play_pause(app):
    app.player.play_album(0, 0)
    was = app.player.playing
    app.left_down_()
    assert app.player.playing == was  # waits for the release
    app.left_up()
    assert app.player.playing == was  # and for a second click that doesn't come
    settle_clicks(app)
    assert app.player.playing != was


def test_left_double_click_skips_triple_goes_back(app):
    app.player.play_album(1, 0)
    playing = app.player.playing
    click(app, 2)
    settle_clicks(app)
    assert (app.player.album, app.player.track) == (1, 1) and app.player.playing == playing
    click(app, 3)  # in the first 3 s: the track before
    assert (app.player.album, app.player.track) == (1, 0)
    app.player.seek_by(10)
    click(app, 3)  # later on: back to the start of this one
    assert (app.player.album, app.player.track) == (1, 0) and app.player.pos < 1
    settle_clicks(app)
    assert app.player.playing == playing  # the triple left nothing behind
    last = len(app.player.current_album.tracks) - 1
    app.player.play_album(1, last)
    click(app, 2)
    settle_clicks(app)
    assert app.player.track == last  # nothing after the last track


def test_jump_on_artists_and_not_elsewhere(app):
    app.stack = [{"v": "artists", "i": 0}]
    assert app.letters() == [app.initial(n.removeprefix("The ")) for n, _ in app.artists()]
    app.stack = [{"v": "home", "i": 0}]
    app.left_down_()
    app.right_turn(1)  # no letters on Home: an ordinary turn
    assert app.cur["i"] == 1


def test_the_pairing_code_on_home(app, tmp_path):
    import os

    f = tmp_path / "pairing-code"
    app.code_file = str(f)
    assert "Pair your phone" not in drawn_text(app, [{"v": "home", "i": 0}])
    f.write_text(f"123456 {os.getpid()}\n")
    app._code_at = -1
    app._addr, app._addr_at, app.phone_port = "192.168.1.20:8780", 1e18, 8780
    seen = drawn_text(app, [{"v": "home", "i": 0}])
    assert "123 456" in seen and "Pair your phone" in seen and "Ready at 192.168.1.20:8780" in seen
    f.write_text("123456 999999999\n")  # the service died: not shown
    app._code_at = -1
    assert app.pairing_code() == ""


def test_pair_a_device(app, tmp_path):
    import json
    import os

    f = tmp_path / "pairing-code"
    app.code_file, app.name = str(f), "Kitchen deck"
    app.pairings_file = str(tmp_path / "phones.json")
    app._addr, app._addr_at, app.phone_port = "192.168.1.20:8780", 1e18, 8780
    assert "pair" not in app.items()  # no phone service running: no row
    f.write_text(f"316408 {os.getpid()}\n")
    app._code_at = app._paired_at = -1
    assert app.items()[:5] == ["now", "artists", "albums", "stats", "pair"]
    home = drawn_text(app, [{"v": "home", "i": 4}])
    assert "Pair a device" in home and "Pair your phone" in home and "316 408" in home  # first run: under the logo
    app.right_push()  # the row opens the page
    assert app.cur["v"] == "pair"
    seen = drawn_text(app, app.stack)
    assert seen[1:5] == [
        "Kitchen deck",
        "316 408",
        "192.168.1.20:8780",
        "Type this code on your phone: flacmn › Devices.",
    ]
    app.right_turn(1)  # knob on a page with no rows: nothing breaks
    app.right_hold()
    assert app.cur["v"] == "home"
    (tmp_path / "phones.json").write_text(json.dumps({"id": "x", "phones": [{"device": "iPhone"}]}))
    app._paired_at = -1
    home = drawn_text(app, [{"v": "home", "i": 0}])
    assert "Pair a device" in home and "Pair your phone" not in home
    assert "192.168.1.20:8780" not in home  # once paired, only under Pair a device


def test_space_goes_down_and_up():
    import pygame
    from piplayer.knobs import from_key

    down = from_key(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_SPACE))
    up = from_key(pygame.event.Event(pygame.KEYUP, key=pygame.K_SPACE))
    assert (down.knob, down.action) == ("L", "down") and (up.knob, up.action) == ("L", "up")
    assert from_key(pygame.event.Event(pygame.KEYUP, key=pygame.K_DOWN)) is None


class FakeRoom:
    def __init__(self, saved=True, on=False, fail=""):
        self._saved, self._on, self.fail = saved, on, fail

    def saved(self):
        return self._saved

    @property
    def on(self):
        return self._on

    def toggle(self):
        if self.fail:
            raise RuntimeError(self.fail)
        self._on = not self._on


def test_room_correction_switch_on_home(app):
    assert "Tune your room" not in drawn_text(app, [{"v": "home", "i": 0}])  # nothing tuned: no switch
    app.room = FakeRoom()
    app._room = None
    seen = drawn_text(app, [{"v": "home", "i": 0}])
    assert "Tune your room" in seen and "Off" in seen
    app.stack = [{"v": "home", "i": app.items().index("room")}]
    app.right_push()
    for _ in range(100):
        if not app.room_busy:
            break
        import time

        time.sleep(0.01)
    assert app.room.on and views(app) == ["home"]  # switched, without leaving Home
    assert "On" in drawn_text(app, [{"v": "home", "i": app.items().index("room")}])
    app.room.fail = "CamillaDSP isn't answering"
    app.right_push()
    while app.room_busy:
        pass
    assert "CamillaDSP isn't answering" in drawn_text(app, [{"v": "home", "i": 0}])


def test_light_and_dark_from_home(app, tmp_path):
    from piplayer.look import read_appearance

    app.look_file = str(tmp_path / "look.json")
    app.stack = [{"v": "home", "i": app.items().index("look")}]
    assert "Light" in drawn_text(app, [dict(app.cur)])
    app.right_push()
    assert app.appearance == "dark" and app.ground() == "#2E2E33" and views(app) == ["home"]
    assert read_appearance(app.look_file) == "dark"  # kept for the next start
    assert "Dark" in drawn_text(app, [{"v": "home", "i": 0}])
    with open(app.look_file, "w") as f:  # the phone service may write it too
        f.write('{"appearance": "light"}')
    app._appearance_at = -10
    assert app.appearance == "light"


def test_appearance_says_what_it_does_while_an_album_covers_it(app, tmp_path):
    # with an album loaded its wash hides the change, so the push looked broken
    app.look_file = str(tmp_path / "look.json")
    home = [{"v": "home", "i": app.items().index("look")}]
    app.stack = [dict(home[0])]
    app.right_push()
    assert "With no album loaded" not in drawn_text(app, home)  # nothing loaded: the change is seen
    app.player.play_album(1, 0)
    app.stack = [{"v": "home", "i": app.items().index("look")}]
    app.right_push()
    assert "With no album loaded" in drawn_text(app, [{"v": "home", "i": app.items().index("look")}])


def test_cards_three_to_a_row(app):
    side, gap, x0, rh = app.card_layout()
    assert app.COLS == 3 and x0 >= 0 and x0 + 3 * side + 2 * gap <= 480 + 0.01
    assert app.HEAD + 6 + side + 50 <= 320  # a whole row fits under the head


class FakeProc:
    def __init__(self, rc):
        self.rc = rc

    def wait(self, timeout=None):
        return self.rc


def wait_for(cond):
    import time

    for _ in range(200):
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_switch_off_asks_then_powers_off(app, monkeypatch):
    calls = []
    monkeypatch.setattr("piplayer.ui_home.subprocess.Popen", lambda cmd, **k: (calls.append(cmd), FakeProc(0))[1])
    app.off_grace = 60
    assert app.items()[-1] == "off"
    app.stack = [{"v": "home", "i": app.items().index("off")}]
    assert "Switch off" in drawn_text(app, [dict(app.cur)])
    app.right_push()  # the first push only asks
    assert calls == [] and not app.switching_off
    assert "Push again" in drawn_text(app, [dict(app.cur)])
    app.right_push()
    assert calls == [["sudo", "-n", "systemctl", "poweroff"]] and app.switching_off
    assert wait_for(lambda: app.off_accepted)  # systemctl took it: now "Unplug"
    seen = drawn_text(app, [dict(app.cur)])
    assert "Switching off" in seen and "Unplug when the green light stops" in seen


def test_switch_off_that_fails_says_so_and_never_sleeps(app, monkeypatch):
    monkeypatch.setattr("piplayer.ui_home.subprocess.Popen", lambda cmd, **k: FakeProc(1))  # sudo refused
    app.player.play_album(0, 0)
    app.idle = 0.01
    app.stack = [{"v": "home", "i": app.items().index("off")}]
    app.right_push()
    app.right_push()
    assert wait_for(lambda: not app.switching_off)
    seen = drawn_text(app, [dict(app.cur)])
    assert "Couldn't switch off" in seen and "Leave it plugged in" in seen
    assert not any("Unplug" in s for s in seen) and app.cur["v"] == "home"
    # while it is switching off the screen never sleeps
    app.switching_off, app.touched = True, 0
    app.frame(0)
    assert not app.asleep
    app.switching_off = False


def test_a_second_hold_goes_home(app):
    app.stack = [
        {"v": "home", "i": 0},
        {"v": "artists", "i": 0},
        {"v": "artist", "ar": 0, "i": 0},
        {"v": "album", "al": 0, "i": 0},
        {"v": "now", "i": 0},
    ]
    app.right_hold()
    assert app.cur["v"] == "album"
    app.right_hold()  # soon after: straight Home
    assert [s["v"] for s in app.stack] == ["home"]


def test_volume_and_pause_shown_big(app):
    app.player.play_album(0, 0)
    app.left_turn(1)
    seen = drawn_text(app, [{"v": "home", "i": 0}, {"v": "now", "i": 0}])
    assert f"Volume {app.player.volume} %" in seen
    assert any(s.endswith(f"· Volume {app.player.volume} %") for s in seen)


def test_switch_off_needs_a_second_push_soon(app, monkeypatch):
    calls = []
    monkeypatch.setattr("piplayer.ui_home.subprocess.Popen", lambda cmd, **k: calls.append(cmd))
    app.stack = [{"v": "home", "i": app.items().index("off")}]
    app.right_push()
    app._off_asked -= app.OFF_WAIT + 1  # too late: asks again
    app.right_push()
    assert calls == [] and app.off_asked()


def test_shuffle_plays_the_album_in_a_random_order_and_the_knob_follows_it(app):
    """Shuffle under Play on an album's page: every song once, then the knob skips in that order."""
    import random

    random.seed(3)
    al = next(i for i, a in enumerate(app.lib.albums) if len(a.tracks) > 2)
    app.stack = [{"v": "home", "i": 0}, {"v": "album", "al": al, "i": 1}]
    assert app.items()[:2] == ["play", "shuffle"]
    assert "Shuffle" in drawn_text(app, app.stack)
    app.right_push()
    p = app.player
    assert sorted(p.order) == list(range(len(app.lib.albums[al].tracks))) and p.track == p.order[0]
    app.skip(1)
    assert p.track == p.order[1]
    app.skip(-1)  # in its first 3 s: the song before, in the shuffled order
    assert p.track == p.order[0]


def test_home_has_no_eq(app):
    """The listener's EQ was taken out: Home offers no EQ row."""
    assert "eq" not in app.items() and not hasattr(app, "eq_state")


def test_album_facts_are_labelled_or_plain_words(app, monkeypatch):
    """Year, songs and length: a small grey label over each value; with no room, spaced words and no middots."""
    seen = drawn_text(app, [{"v": "home", "i": 0}, {"v": "album", "al": 0, "i": 0}])
    assert {"Songs", "Length"} <= set(seen) and not any("·" in s for s in seen)
    from piplayer import ui_album

    monkeypatch.setattr(ui_album, "shown", lambda a: ("lossy", "Compressed", "word " * 60))  # three lines of note
    app.lib.albums[0].title = "A very long album title " * 8
    app.lib.albums[0].artist = "An artist with a very long name indeed " * 4
    seen = drawn_text(app, [{"v": "home", "i": 0}, {"v": "album", "al": 0, "i": 0}])
    assert "Songs" not in seen and any("song" in s and "min" in s for s in seen)


def test_empty_states_are_left_aligned(tmp_path):
    """Heading, one grey line, the way to fill it: no centred block."""
    pygame.init()
    pygame.display.set_mode((1, 1))
    lib = Library(str(tmp_path), [])
    app = App(lib, SimPlayer(lib), SynthSource(), pygame.Surface((W, H)), 1)
    calls = []
    text = app.g.text
    app.g.text = lambda s, *a, **k: (calls.append((s, k.get("align", "left"))), text(s, *a, **k))[1]
    for v in ("albums", "now"):
        app.stack = [{"v": v, "i": 0}]
        app.frame(0)
    heads = {"No music found", "Nothing playing"}
    assert heads <= {s for s, _ in calls} and all(al == "left" for s, al in calls if s in heads)
    pygame.quit()
