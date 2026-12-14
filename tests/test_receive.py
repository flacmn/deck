"""Albums sent to the deck (docs/receive-albums.md): PUT, GET, done and DELETE on the phone service, the library read
from music_dir and received_dir together, and MPD finding received albums."""
import http.client
import json
import os
import socket
import time
import urllib.parse

import pytest

from conftest import flac_bytes
from piplayer import phone
from piplayer.library import RECEIVED, Library
from piplayer.phone import Pairings, PhoneServer, mpd_update, names, Refused
from piplayer.player import MpdPlayer
from piplayer.watch import DriveWatch
from test_mpd import FakeMPD, settle
from test_phone import away, call_away  # noqa: F401  (the away port's fixture)


def song(title, artist="Alice Coltrane", album="Journey in Satchidananda", n=1, year="1971"):
    return flac_bytes(44100, 16, 60, {"ARTIST": artist, "ALBUM": album, "TITLE": title, "TRACKNUMBER": str(n),
                                      "DATE": year})


@pytest.fixture
def rx(music, tmp_path):
    received = tmp_path / "sd" / "received"                      # made by the first file
    cache = str(tmp_path / "c.json")
    s = PhoneServer(Library.scan(str(music), cache, received=str(received)), Pairings(str(tmp_path / "phones.json")),
                    port=0, host="127.0.0.1", advertise=False, say=lambda m: None, received_dir=str(received))
    s.start()
    st, _, data = call(s, "POST", "/phone/pair", json.dumps({"code": s.code, "device": "Mac"}).encode())
    s.token = json.loads(data)["token"]
    s.dir = received
    yield s
    s.stop()


def call(srv, method, path, body=None, token=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    c.request(method, path, body, h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict(r.getheaders()), data


def url(album, path=None):
    q = {"album": album, **({"path": path} if path is not None else {})}
    return "/phone/receive?" + urllib.parse.urlencode(q)


def put(srv, album, path, data, token=True):
    return call(srv, "PUT", url(album, path), data, srv.token if token else None)


def raw(srv, head: bytes, body: bytes = b"", wait=True) -> bytes:
    """Send a request by hand (no Content-Length, a body cut off...) and read what comes back until it closes."""
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=10)
    s.sendall(head + body)
    out = b""
    if wait:
        try:
            while chunk := s.recv(65536):
                out += chunk
        except OSError:
            pass
    s.close()
    return out


def head(srv, album, path, extra=""):
    return (f"PUT {url(album, path)} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {srv.token}\r\n{extra}\r\n").encode()


# ---- the phone service

def test_info_says_how_much_room(rx, music, tmp_path):
    _, _, data = call(rx, "GET", "/phone/info", token=rx.token)
    free = json.loads(data)["receive"]["free"]
    import shutil
    assert 0 <= free <= shutil.disk_usage(tmp_path).free - phone.RESERVE + (1 << 24)
    assert "receive" not in rx.info(away=True)                  # albums are sent at home only
    plain = PhoneServer(Library.scan(str(music)), Pairings(str(tmp_path / "p2.json")), port=0, host="127.0.0.1",
                        advertise=False, say=lambda m: None)
    assert "receive" not in plain.info()                         # a deck without received_dir doesn't offer it
    plain.httpd.server_close()


def test_a_file_is_received_listed_and_not_written_twice(rx):
    data = song("Shiva-Loka")
    st, _, body = put(rx, "Alice Coltrane/Journey", "01 Shiva-Loka.flac", data)
    assert st == 201 and json.loads(body) == {"ok": True}
    f = rx.dir / "Alice Coltrane" / "Journey" / "01 Shiva-Loka.flac"
    assert f.read_bytes() == data and not os.path.exists(str(f) + ".part")
    assert put(rx, "Alice Coltrane/Journey", "Scans/front cover.jpg", b"jpeg")[0] == 201
    assert put(rx, "Alice Coltrane/Journey", ".flacmn.json", b"{}")[0] == 201      # the phone's labels
    st, _, body = call(rx, "GET", url("Alice Coltrane/Journey"), token=rx.token)
    assert st == 200 and json.loads(body) == {"files": {"01 Shiva-Loka.flac": len(data), "Scans/front cover.jpg": 4,
                                                        ".flacmn.json": 2}}
    st, _, body = put(rx, "Alice Coltrane/Journey", "01 Shiva-Loka.flac", data)     # sent again: kept as it is
    assert st == 200 and json.loads(body) == {"have": True}
    st, _, body = put(rx, "Alice Coltrane/Journey", "01 Shiva-Loka.flac", data + b"x")
    assert st == 409 and "error" in json.loads(body)
    assert f.read_bytes() == data                                # never written over
    assert json.loads(call(rx, "GET", url("Nobody/Nothing"), token=rx.token)[2]) == {"files": {}}


def test_a_large_file_is_written_in_chunks(rx, monkeypatch):
    monkeypatch.setattr(phone, "RECV_CHUNK", 1000)
    data = os.urandom(123_457)
    assert put(rx, "A/B", "big.wav", data)[0] == 201
    assert (rx.dir / "A" / "B" / "big.wav").read_bytes() == data


@pytest.mark.parametrize("album,path", [
    ("Alice Coltrane", "01.flac"),                               # one name
    ("A/B/C", "01.flac"),                                        # three
    ("A/", "01.flac"),
    ("/A/B", "01.flac"),
    ("\\A/B", "01.flac"),
    ("../B", "01.flac"),
    ("A/..", "01.flac"),
    ("A/.hidden", "01.flac"),
    ("A/B\x07", "01.flac"),
    ("A/B", "../../escape.flac"),
    ("A/B", "CD1/../../x.flac"),
    ("A/B", "/etc/x.flac"),
    ("A/B", ".DS_Store.flac"),
    ("A/B", ".flacmn/x.flac"),
    ("A/B", "CD1//01.flac"),
    ("A/B", "01\n.flac"),
    ("A/B", ""),
    ("A/B", "x" * 300 + ".flac"),
])
def test_unsafe_names_are_refused(rx, album, path):
    st, _, body = put(rx, album, path, b"data")
    assert st == 400 and json.loads(body)["error"]
    assert not any(p.is_file() for p in rx.dir.parent.rglob("*")) if rx.dir.parent.exists() else True


def test_names():
    assert names("Artist/Album", album=True) == ["Artist", "Album"]
    assert names("CD1/01 x..y.flac") == ["CD1", "01 x..y.flac"]  # dots inside a name are only dots
    with pytest.raises(Refused):
        names("CD1/.flacmn.json/x.flac")


def test_other_kinds_of_file_are_refused(rx):
    for path in ("setup.exe", "run.sh", "01.flac.part", "noextension"):
        st, _, body = put(rx, "A/B", path, b"data")
        assert st == 415 and json.loads(body)["error"], path


def test_no_room(rx, monkeypatch):
    monkeypatch.setattr(PhoneServer, "free", lambda self: 3)
    st, _, body = put(rx, "A/B", "01.flac", b"four")
    assert st == 507 and json.loads(body)["free"] == 3 and json.loads(body)["error"]
    assert put(rx, "A/B", "02.flac", b"abc")[0] == 201          # exactly what's free fits


def test_free_keeps_a_reserve(rx, monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10 << 30, 0, (1 << 30) + 500))
    assert rx.free() == 500
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10 << 30, 0, 1 << 29))
    assert rx.free() == 0


def test_nothing_without_a_token(rx):
    assert put(rx, "A/B", "01.flac", b"data", token=False)[0] == 401
    assert call(rx, "GET", url("A/B"))[0] == 401
    assert call(rx, "DELETE", url("A/B"))[0] == 401
    assert call(rx, "POST", "/phone/receive/done", json.dumps({"album": "A/B"}).encode())[0] == 401
    assert not rx.dir.exists()


def test_content_length_is_required(rx):
    out = raw(rx, head(rx, "A/B", "01.flac"))
    assert out.startswith(b"HTTP/1.1 400") and b"Content-Length" in out
    out = raw(rx, head(rx, "A/B", "01.flac", "Transfer-Encoding: chunked\r\n"), b"4\r\ndata\r\n0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 400")
    assert not (rx.dir / "A" / "B" / "01.flac").exists()


def test_a_cut_off_upload_leaves_nothing(rx):
    raw(rx, head(rx, "A/B", "01.flac", "Content-Length: 100000\r\n"), b"x" * 5000, wait=False)
    folder = rx.dir / "A" / "B"
    end = time.monotonic() + 5
    while time.monotonic() < end and (not folder.exists() or list(folder.iterdir())):
        time.sleep(0.05)
    assert folder.exists() and list(folder.iterdir()) == []      # no 01.flac, no 01.flac.part
    assert json.loads(call(rx, "GET", url("A/B"), token=rx.token)[2]) == {"files": {}}


def test_a_silent_upload_is_given_up(rx):
    rx.idle = 0.5
    s = socket.create_connection(("127.0.0.1", rx.port), timeout=10)
    s.sendall(head(rx, "A/B", "01.flac", "Content-Length: 100\r\n") + b"x" * 10)
    assert s.recv(100) == b""                                     # closed after rx.idle seconds of silence
    s.close()
    assert not (rx.dir / "A" / "B" / "01.flac").exists() and not (rx.dir / "A" / "B" / "01.flac.part").exists()


def test_expect_100_continue(rx, monkeypatch):
    s = socket.create_connection(("127.0.0.1", rx.port), timeout=10)
    s.sendall(head(rx, "A/B", "01.flac", "Content-Length: 4\r\nExpect: 100-continue\r\n"))
    assert s.recv(1000).startswith(b"HTTP/1.1 100")              # go ahead
    s.sendall(b"data")
    assert s.recv(1000).startswith(b"HTTP/1.1 201")
    s.close()
    monkeypatch.setattr(PhoneServer, "free", lambda self: 0)
    out = raw(rx, head(rx, "A/B", "02.flac", "Content-Length: 4000000000\r\nExpect: 100-continue\r\n"))
    assert out.startswith(b"HTTP/1.1 507") and b"100 Continue" not in out    # told at once, the body never sent


def test_a_refused_big_body_still_gets_its_answer(rx):
    """Refused before the body is read: the answer arrives, the connection is closed."""
    out = raw(rx, head(rx, "A/B", "x.exe", "Content-Length: 300000\r\n"), b"y" * 300000)
    assert out.startswith(b"HTTP/1.1 415") and b"Connection: close" in out


def test_a_refused_small_body_keeps_the_connection(rx):
    c = http.client.HTTPConnection("127.0.0.1", rx.port, timeout=5)
    h = {"Authorization": f"Bearer {rx.token}"}
    c.request("PUT", url("A/B", "x.exe"), b"tiny", h)
    r = c.getresponse()
    r.read()
    assert r.status == 415
    c.request("PUT", url("A/B", "01.flac"), b"tiny", h)          # the same connection
    r = c.getresponse()
    r.read()
    assert r.status == 201
    c.close()


def test_not_on_the_away_port(away):
    for method, path in (("PUT", url("A/B", "01.flac")), ("GET", url("A/B")), ("DELETE", url("A/B")),
                         ("POST", "/phone/receive/done")):
        st, _, body, _ = call_away(away, method, path, body={"album": "A/B"} if method == "POST" else None)
        assert st == 403, method


def test_done_puts_the_album_in_the_library(rx):
    before = len(json.loads(call(rx, "GET", "/phone/albums", token=rx.token)[2])["albums"])
    for n, t in enumerate(["Shiva-Loka", "Stopover Bombay"], 1):
        assert put(rx, "Alice Coltrane/Journey in Satchidananda", f"{n:02d} {t}.flac", song(t, n=n))[0] == 201
    assert put(rx, "Alice Coltrane/Journey in Satchidananda", "cover.jpg", b"jpeg")[0] == 201
    st, _, body = call(rx, "POST", "/phone/receive/done",
                       json.dumps({"album": "Alice Coltrane/Journey in Satchidananda"}).encode(), rx.token)
    assert st == 200 and json.loads(body) == {"ok": True, "albums": before + 1}
    albums = json.loads(call(rx, "GET", "/phone/albums", token=rx.token)[2])["albums"]
    a = next(a for a in albums if a["artist"] == "Alice Coltrane")
    assert a["received"] is True and a["dir"] == "Alice Coltrane/Journey in Satchidananda"
    assert [f["path"] for f in a["files"]] == ["01 Shiva-Loka.flac", "02 Stopover Bombay.flac", "cover.jpg"]
    st, _, data = call(rx, "GET", "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": "cover.jpg"}),
                       token=rx.token)
    assert st == 200 and data == b"jpeg"                         # and it streams like the rest
    assert all("received" not in x for x in albums if x is not a)
    st, _, body = call(rx, "POST", "/phone/receive/done", json.dumps({"album": "No/Such"}).encode(), rx.token)
    assert st == 404 and json.loads(body)["error"]
    assert call(rx, "POST", "/phone/receive/done", json.dumps({"album": "../x"}).encode(), rx.token)[0] == 400


def test_done_tells_mpd(rx):
    fake = FakeMPD([])
    rx.mpd = {"host": "127.0.0.1", "port": fake.port, "received_uri": "received"}
    assert put(rx, "A/B", "01.flac", song("One"))[0] == 201
    call(rx, "POST", "/phone/receive/done", json.dumps({"album": "A/B"}).encode(), rx.token)
    end = time.monotonic() + 3
    while time.monotonic() < end and ("update", ["received"]) not in fake.log:
        time.sleep(0.02)
    assert ("update", ["received"]) in fake.log
    fake.close()
    assert mpd_update({"host": "127.0.0.1", "port": 1}, "x") is False      # no MPD (the streamer): nothing breaks


def test_delete_only_received_albums(rx, music):
    assert put(rx, "A/B", "01.flac", song("One", artist="A", album="B"))[0] == 201
    call(rx, "POST", "/phone/receive/done", json.dumps({"album": "A/B"}).encode(), rx.token)
    assert any(a.artist == "A" for a in rx.lib.albums)
    st, _, body = call(rx, "DELETE", url("A/B"), token=rx.token)
    assert st == 200 and json.loads(body) == {"ok": True}
    assert not (rx.dir / "A").exists()                           # the artist's folder too, now empty
    assert not any(a.artist == "A" for a in rx.lib.albums)
    st, _, body = call(rx, "DELETE", url("Nina Simone/Pastel Blues"), token=rx.token)   # music_dir's: never
    assert st == 404 and json.loads(body)["error"]
    assert (music / "Nina Simone" / "Pastel Blues").is_dir()
    assert call(rx, "DELETE", url("../music"), token=rx.token)[0] == 400


def test_a_received_link_out_is_not_followed(rx, music):
    (rx.dir / "A").mkdir(parents=True)
    os.symlink(music / "Nina Simone", rx.dir / "Nina")
    assert put(rx, "Nina/Pastel Blues", "x.flac", b"data")[0] == 400
    assert call(rx, "DELETE", url("Nina/Pastel Blues"), token=rx.token)[0] == 400
    assert (music / "Nina Simone" / "Pastel Blues").is_dir() and not (music / "Nina Simone" / "Pastel Blues" / "x.flac").exists()


# ---- the library: music_dir and received_dir together

def add(root, artist, album, title="One", tag_artist=None, tag_album=None, year="2001"):
    d = root / artist / album
    d.mkdir(parents=True, exist_ok=True)
    (d / f"01 {title}.flac").write_bytes(song(title, tag_artist or artist, tag_album or album, year=year))
    return d


def test_the_library_reads_both_and_shows_a_copy_once(music, tmp_path):
    received = tmp_path / "received"
    add(received, "Alice Coltrane", "Journey")                                   # only received
    add(received, "Nina Simone", "Pastel Blues", tag_artist="Nina Simone", tag_album="Pastel Blues", year="1965")
    add(received, "THE BEATLES", "the beatles", tag_artist="Beatles", tag_album="The Beatles")    # tags differ in case
    cache = str(tmp_path / "c.json")
    lib = Library.scan(str(music), cache, received=str(received))
    by = {(a.artist, a.title): a for a in lib.albums}
    assert len(lib.albums) == 3                                  # 2 from music_dir, Journey from received_dir
    j = by[("Alice Coltrane", "Journey")]
    assert j.dir == f"{RECEIVED}/Alice Coltrane/Journey" and j.tracks[0].path.startswith(RECEIVED + "/")
    assert lib.full(j.tracks[0].path) == str(received / "Alice Coltrane" / "Journey" / "01 One.flac")
    assert by[("Nina Simone", "Pastel Blues")].dir == "Nina Simone/Pastel Blues"      # music_dir's copy
    assert list(lib.albums) == sorted(lib.albums, key=lambda a: (a.artist.lower().removeprefix("the "), a.year))
    assert all(lib.albums[ai].tracks[ti].path == p for p, (ai, ti) in lib.by_uri.items())   # indices still match
    again = Library.scan(str(music), cache, received=str(received))
    assert again.changed == 0 and [a.dir for a in again.albums] == [a.dir for a in lib.albums]   # from the cache


def test_another_year_is_another_album(music, tmp_path):
    received = tmp_path / "received"
    add(received, "Nina Simone", "Pastel Blues 2020", tag_album="Pastel Blues", year="2020")   # a reissue: shown
    lib = Library.scan(str(music), None, received=str(received))
    assert sum(a.title == "Pastel Blues" for a in lib.albums) == 2


def test_received_albums_without_the_drive(tmp_path):
    received = tmp_path / "received"
    add(received, "A", "B")
    lib = Library.scan(str(tmp_path / "no drive"), str(tmp_path / "c.json"), received=str(received))
    assert [a.title for a in lib.albums] == ["B"]


def test_the_drive_out_keeps_its_cache(music, tmp_path):
    cache = str(tmp_path / "c.json")
    Library.scan(str(music), cache)
    os.rename(music, tmp_path / "elsewhere")
    Library.scan(str(music), cache, received=str(tmp_path / "received"))
    os.rename(tmp_path / "elsewhere", music)
    assert Library.scan(str(music), cache).changed == 0          # nothing read twice when the drive comes back


def test_the_watch_sees_albums_received(music, tmp_path):
    received = tmp_path / "received"
    cache = str(tmp_path / "c.json")
    Library.scan(str(music), cache, received=str(received))
    w = DriveWatch(str(music), cache, settle=0.01, received=str(received))
    assert not w.check()
    add(received, "A", "B")
    assert w.check()
    assert any(a.dir == f"{RECEIVED}/A/B" for a in w.take().albums)


def test_mpd_plays_received_albums_under_its_links(music, tmp_path):
    received = tmp_path / "received"
    add(received, "Alice Coltrane", "Journey")
    lib = Library.scan(str(music), None, received=str(received))
    uris = ["drive/" + t.path for a in lib.albums for t in a.tracks if not t.path.startswith(RECEIVED)]
    uris += ["received/Alice Coltrane/Journey/01 One.flac"]
    fake = FakeMPD(uris)
    p = MpdPlayer(lib, "127.0.0.1", fake.port, drive_uri="drive", received_uri="received")
    ai = next(i for i, a in enumerate(lib.albums) if a.artist == "Alice Coltrane")
    p.play_album(ai)
    assert fake.playlist == ["received/Alice Coltrane/Journey/01 One.flac"]
    settle(p)
    assert (p.album, p.track) == (ai, 0)                         # what MPD plays is found in the library
    mi = next(i for i, a in enumerate(lib.albums) if not a.dir.startswith(RECEIVED))
    p.play_album(mi)
    assert fake.playlist == ["drive/" + t.path for t in lib.albums[mi].tracks]
    settle(p)
    assert p.album == mi
    assert p.path("elsewhere/x.flac") is None
    p.close()
    fake.close()


def test_colours_chosen_on_the_computer_reach_the_screen_and_the_phone(rx, tmp_path):
    from piplayer import look
    from piplayer.colours import Chosen
    post = lambda rows, token=rx.token: call(rx, "POST", "/phone/colours", json.dumps({"colours": rows}).encode(), token)
    albums = lambda: json.loads(call(rx, "GET", "/phone/albums", token=rx.token)[2])["albums"]
    assert post([], None)[0] == 401
    a = rx.lib.albums[0]
    sent = [{"album": "Somewhere/Else", "artist": a.artist.upper(), "title": a.title, "colour": "#12AB34"},
            {"album": "x/y", "colour": "red"}, "junk"]
    status, _, data = post(sent)
    assert status == 200 and json.loads(data) == {"ok": True, "colours": 1}   # what isn't a colour is dropped
    by = {x["title"]: x for x in albums()}
    assert by[a.title]["colour"] == "#12ab34"                               # found by artist and title, sent on to the phone
    assert all(x.get("colour") != "#12ab34" for t, x in by.items() if t != a.title)
    screen = Chosen(rx.chosen.path)                                          # the screen's process reads the same file
    old, look.chosen = look.chosen, screen
    try:
        assert look.album_colour(a) == "#12ab34"
        assert look.album_colour(rx.lib.albums[1]) == (rx.lib.albums[1].colour or look.NO_COVER)
    finally:
        look.chosen = old
    post([])                                                                 # the list replaces the last: all taken off
    rx.chosen._at = -1.0                                                     # (read at most once a second)
    assert all(x.get("colour") != "#12ab34" for x in albums())


def test_colours_by_the_folder_sent_to_the_deck(tmp_path):
    from piplayer.colours import Chosen
    from piplayer.library import RECEIVED, Album
    c = Chosen(str(tmp_path / "colours.json"))
    assert c.put([{"album": "Pell Harrow/Slow Signal", "artist": "", "title": "", "colour": "#AABBCC"}]) == 1
    a = Album(f"{RECEIVED}/Pell Harrow/Slow Signal", "Someone Else", "Other", "", "lossless", "FLAC 16/44.1", "", "", 0)
    assert c.colour(a) == "#aabbcc"                                          # a received album, found by its folder
    assert Chosen(str(tmp_path / "missing.json")).colour(a) == ""


def test_colours_posted_at_once_and_seen_at_once(tmp_path):
    import threading
    from piplayer.colours import Chosen
    from piplayer.library import Album
    c = Chosen(str(tmp_path / "colours.json"))
    ts = [threading.Thread(target=c.put, args=([{"album": f"A/B{i}", "colour": "#112233"}],)) for i in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [n for n in os.listdir(tmp_path) if n != "colours.json"] == []     # no temporary file left behind
    c.put([{"album": "A/B", "colour": "#445566"}])
    a = Album(dir="A/B", artist="A", title="B", year="", quality="lossless", fmt="", rate="", colour="", size=0)
    assert c.colour(a) == "#445566"                                          # the poster sees it without a reload
