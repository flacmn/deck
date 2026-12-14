"""The phone as a remote (remote.py) through the phone service, against test_mpd's fake MPD."""
import json

import pytest

from piplayer.library import Library
from piplayer.phone import Pairings, PhoneServer
from test_mpd import FakeMPD
from test_phone import call, paired


@pytest.fixture
def deck(music, tmp_path):
    lib = Library.scan(str(music), str(tmp_path / "c.json"))
    fake = FakeMPD(lib.by_uri)
    s = PhoneServer(lib, Pairings(str(tmp_path / "phones.json")), port=0, host="127.0.0.1", advertise=False,
                    say=lambda m: None, mpd={"host": "127.0.0.1", "port": fake.port, "drive_uri": "",
                                             "received_uri": "received"})
    s.start()
    yield s, fake, paired(s)["token"]
    s.stop()
    fake.close()


def remote(s, token, body=None):
    st, _, data = call(s, "POST" if body is not None else "GET", "/phone/remote", body, token=token)
    return st, json.loads(data)


def test_needs_a_token_and_says_it_has_a_remote(deck):
    s, fake, token = deck
    assert call(s, "GET", "/phone/remote")[0] == 401
    assert json.loads(call(s, "GET", "/phone/info", token=token)[2])["remote"] is True
    st, j = remote(s, token)
    assert st == 200 and j["state"] == "stop" and j["album"] is None and j["volume"] == 50


def test_play_an_album_from_a_song_then_control_it(deck):
    s, fake, token = deck
    aid, (a, files) = next(iter(s.offer.items()))
    second = files[1].path
    st, j = remote(s, token, {"do": "album", "album": aid, "path": second})
    assert st == 200 and fake.playlist == [t.path for t in a.tracks] and fake.pos == 1
    assert j["state"] == "play" and j["album"] == aid and j["path"] == second and j["title"] == a.tracks[1].title
    assert remote(s, token, {"do": "toggle"})[1]["state"] == "pause"
    assert remote(s, token, {"do": "play"})[1]["state"] == "play"
    assert remote(s, token, {"do": "next"})[1]["index"] == 2
    assert remote(s, token, {"do": "previous"})[1]["index"] == 1        # early in a song: the one before
    fake.elapsed = 30.0
    remote(s, token, {"do": "previous"})                                 # later: the same song from the start
    assert fake.pos == 1 and fake.elapsed == 0
    assert remote(s, token, {"do": "volume", "volume": 140})[1]["volume"] == 100
    remote(s, token, {"do": "seek", "to": 42})
    assert fake.elapsed == pytest.approx(42)


def test_refusals(deck):
    s, fake, token = deck
    assert remote(s, token, {"do": "album", "album": "nope"})[0] == 404
    aid = next(iter(s.offer))
    assert remote(s, token, {"do": "album", "album": aid, "path": "not/there.flac"})[0] == 404
    assert remote(s, token, {"do": "dance"})[0] == 400
    assert remote(s, token, {"do": "volume", "volume": "loud"})[0] == 400
    assert remote(s, token, {"do": "seek", "to": 10})[0] == 409          # nothing playing
    fake.volume = -1
    assert remote(s, token, {"do": "volume", "volume": 10})[0] == 409    # no mixer


def test_a_stopped_mpd_is_said(deck):
    s, fake, token = deck
    fake.close()
    s.remote.port = 1
    assert remote(s, token)[0] == 503




def test_none_without_mpd(music, tmp_path):
    s = PhoneServer(Library.scan(str(music), str(tmp_path / "c.json")), Pairings(str(tmp_path / "p.json")), port=0,
                    host="127.0.0.1", advertise=False, say=lambda m: None)
    s.start()
    try:
        token = paired(s)["token"]
        assert "remote" not in json.loads(call(s, "GET", "/phone/info", token=token)[2])
        assert call(s, "GET", "/phone/remote", token=token)[0] == 404
    finally:
        s.stop()


def test_the_phones_queue(deck):
    s, fake, token = deck
    (a1, (al1, f1)), (a2, (al2, f2)) = list(s.offer.items())[:2]
    songs = [{"album": a1, "path": f.path} for f in f1 if f.path.endswith(".flac")][:2] + \
            [{"album": a2, "path": f.path} for f in f2 if f.path.endswith(".flac")][:1]
    st, j = remote(s, token, {"do": "queue", "songs": songs, "at": 1, "position": 30})
    assert st == 200 and j["state"] == "play" and j["index"] == 1 and fake.elapsed == pytest.approx(30)
    assert [(q["album"], q["path"]) for q in j["queue"]] == [(x["album"], x["path"]) for x in songs]
    # the phone puts a song before the one playing and drops the last: the one playing isn't started again
    fake.elapsed = 50.0
    new = [songs[2], songs[0], songs[1]]
    st, j = remote(s, token, {"do": "queue", "songs": new, "at": 2})
    assert st == 200 and j["index"] == 2 and fake.elapsed == pytest.approx(50)
    assert [(q["album"], q["path"]) for q in j["queue"]] == [(x["album"], x["path"]) for x in new]
    assert remote(s, token, {"do": "index", "index": 0})[1]["index"] == 0
    assert remote(s, token, {"do": "index", "index": 9})[0] == 404
    assert remote(s, token, {"do": "queue", "songs": [{"album": a1, "path": "nope.flac"}]})[0] == 404


def test_the_deck_has_no_eq(deck):
    """The listener's EQ was taken out (2026-12-12): no "eq" in /phone/info and no /phone/eq."""
    s, _, token = deck
    assert "eq" not in json.loads(call(s, "GET", "/phone/info", token=token)[2])
    assert call(s, "GET", "/phone/eq", token=token)[0] == 404
