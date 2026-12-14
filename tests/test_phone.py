import contextlib
import http.client
import os
import json
import urllib.parse

import pytest

from piplayer.library import Library
from piplayer import config
from piplayer.phone import Pairings, PhoneServer, parse_range, player_name


@pytest.fixture
def srv(music, tmp_path):
    s = PhoneServer(
        Library.scan(str(music), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "phones.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    s.start()
    yield s
    s.stop()


def call(srv, method, path, body=None, token=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    if body is not None:
        h["Content-Type"] = "application/json"
    c.request(method, path, json.dumps(body) if body is not None else None, h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict(r.getheaders()), data


def paired(srv):
    st, _, data = call(srv, "POST", "/phone/pair", {"code": srv.code, "device": "Test iPhone"})
    assert st == 200
    return json.loads(data)


def test_pairing(srv):
    code = srv.code
    assert (
        call(srv, "POST", "/phone/pair", {"code": "000000" if code != "000000" else "111111", "device": "x"})[0] == 401
    )
    j = paired(srv)
    assert j["token"] and j["id"] == srv.pairings.player_id() and j["name"] == "Deck"
    assert srv.code != code  # each code pairs one phone
    assert "Test iPhone" in open(srv.pairings.path).read() and j["token"] not in open(srv.pairings.path).read()


def test_wrong_codes_make_a_new_one(srv):
    code = srv.code
    for _ in range(5):
        call(srv, "POST", "/phone/pair", {"code": "x", "device": "x"})
    assert srv.code != code


def test_wrong_codes_pause_pairing(srv, monkeypatch):
    import piplayer.phone as ph

    now = [1000.0]
    monkeypatch.setattr(ph.time, "monotonic", lambda: now[0])
    for _ in range(5):
        call(srv, "POST", "/phone/pair", {"code": "x", "device": "x"})
    st, h, data = call(srv, "POST", "/phone/pair", {"code": srv.code, "device": "x"})
    assert st == 429 and h["Retry-After"] == "30" and b"try again in 30 s" in data  # even the right code waits
    now[0] += 31
    for _ in range(5):  # the next burst waits twice as long
        call(srv, "POST", "/phone/pair", {"code": "x", "device": "x"})
    assert srv.wait() == 60
    now[0] += 61
    paired(srv)
    assert srv.waits == 0  # a phone paired: back to 30 s


def test_the_code_is_written_for_the_screen(srv):
    path = os.path.join(os.path.dirname(srv.pairings.path), "pairing-code")
    code, pid = open(path).read().split()
    assert code == srv.code and int(pid) == os.getpid() and os.stat(path).st_mode & 0o077 == 0
    paired(srv)
    assert open(path).read().split()[0] == srv.code != code  # the next phone's code
    srv.stop()
    assert not os.path.exists(path)
    srv.start = lambda: None


def test_albums_gzipped_when_the_phone_takes_it(srv, monkeypatch):
    import gzip
    import piplayer.phone as ph

    monkeypatch.setattr(ph, "GZIP_OVER", 10)
    tok = paired(srv)["token"]
    plain = call(srv, "GET", "/phone/albums", token=tok)
    st, h, data = call(srv, "GET", "/phone/albums", token=tok, headers={"Accept-Encoding": "gzip"})
    assert st == 200 and h["Content-Encoding"] == "gzip" and gzip.decompress(data) == plain[2]
    assert "Content-Encoding" not in plain[1]
    assert (
        "Content-Encoding"
        not in call(srv, "GET", "/phone/albums", token=tok, headers={"Accept-Encoding": "gzip;q=0, br"})[1]
    )
    assert ph.accepts_gzip("deflate, gzip;q=0.5") and ph.accepts_gzip("*") and not ph.accepts_gzip("identity")


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_cd_copies_of_24_bit_are_dithered(srv, music, tmp_path):
    """Cutting a quiet 24-bit tone to 16 bits without dither leaves the error correlated with it (harmonics); with
    triangular dither the low bits move even where the tone is silent."""
    import subprocess
    import numpy as np
    from piplayer.phone import Offered

    src = tmp_path / "quiet.flac"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=96000:cl=mono",
            "-t",
            "1",
            "-c:a",
            "flac",
            "-sample_fmt",
            "s32",
            str(src),
        ],
        check=True,
    )
    out = srv.transcoder.get(Offered("quiet.flac", str(src), src.stat().st_size), "cd")
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-f", "s16le", "-"], capture_output=True).stdout
    x = np.frombuffer(pcm, np.int16)
    assert len(x) and np.count_nonzero(x) > len(x) // 20  # digital silence comes out as dither noise


def test_nothing_without_a_token(srv):
    assert call(srv, "GET", "/phone/albums")[0] == 401
    assert call(srv, "GET", "/phone/albums", token="made-up")[0] == 401
    assert call(srv, "GET", "/phone/file?album=x&path=y")[0] == 401


def test_albums_follow_the_protocol(srv):
    tok = paired(srv)["token"]
    st, _, data = call(srv, "GET", "/phone/albums", token=tok)
    albums = {a["title"]: a for a in json.loads(data)["albums"]}
    beatles, nina = albums["The Beatles"], albums["Pastel Blues"]
    assert beatles["dir"] == "The Beatles/White Album" and beatles["artist"] == "The Beatles"
    # disc subfolders kept, in play order, then the cover; the AppleDouble file never offered
    assert [f["path"] for f in beatles["files"]] == [
        "CD1/01.flac",
        "CD1/02.flac",
        "CD2/01.flac",
        "CD2/02.flac",
        "cover.png",
    ]
    assert [f["path"] for f in nina["files"]] == ["01 - Be My Husband.flac", "02 - Nobody Knows You.flac"]
    assert nina["quality"] == "hires" and nina["tracks"][0] == {
        "path": "01 - Be My Husband.flac",
        "title": "Be My Husband",
        "dur": 201.0,
    }
    for a in albums.values():
        for f in a["files"]:  # what the phone's safeRelative accepts
            assert not f["path"].startswith("/") and ".." not in f["path"] and "\\" not in f["path"]


def test_files_whole_and_in_ranges(srv, music):
    tok = paired(srv)["token"]
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    f = a["files"][0]
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": f["path"]})
    want = (music / a["dir"] / f["path"]).read_bytes()

    st, h, data = call(srv, "GET", url, token=tok)
    assert st == 200 and data == want and len(data) == f["size"] and h["Accept-Ranges"] == "bytes"
    st, h, data = call(srv, "GET", url, token=tok, headers={"Range": "bytes=4-9"})
    assert st == 206 and data == want[4:10] and h["Content-Range"] == f"bytes 4-9/{len(want)}"
    st, h, data = call(srv, "GET", url, token=tok, headers={"Range": "bytes=-4"})
    assert st == 206 and data == want[-4:]
    assert call(srv, "GET", url, token=tok, headers={"Range": f"bytes={len(want)}-"})[0] == 416
    st, h, data = call(srv, "HEAD", url, token=tok)
    assert st == 200 and data == b"" and h["Content-Length"] == str(len(want))


def test_a_file_can_be_resumed_by_ios(srv, music):
    """iOS's background downloader resumes a cut-off file only from a server that marks each file's version (ETag or
    Last-Modified) and takes ranges; it then asks with If-Range, and gets all of it when the file has changed."""
    tok = paired(srv)["token"]
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    f = a["files"][0]
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": f["path"]})
    want = (music / a["dir"] / f["path"]).read_bytes()
    st, h, _ = call(srv, "GET", url, token=tok)
    tag, when = h["ETag"], h["Last-Modified"]
    assert st == 200 and tag.startswith('"') and tag.endswith('"') and when.endswith("GMT")
    for mark in (tag, when):
        st, h, data = call(srv, "GET", url, token=tok, headers={"Range": "bytes=4-", "If-Range": mark})
        assert st == 206 and data == want[4:] and h["ETag"] == tag
    st, _, data = call(srv, "GET", url, token=tok, headers={"Range": "bytes=4-", "If-Range": '"other"'})
    assert st == 200 and data == want


def test_only_listed_files(srv):
    tok = paired(srv)["token"]
    a = json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"][0]
    for path in ("../../c.json", "._01 - Be My Husband.flac", "nope.flac"):
        q = urllib.parse.urlencode({"album": a["id"], "path": path})
        assert call(srv, "GET", "/phone/file?" + q, token=tok)[0] == 404
    assert call(srv, "GET", "/phone/file?album=nope&path=x", token=tok)[0] == 404


def test_a_changed_file_isnt_served(srv, music):
    tok = paired(srv)["token"]
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    (music / a["dir"] / a["files"][0]["path"]).write_bytes(b"shorter")
    q = urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"]})
    assert call(srv, "GET", "/phone/file?" + q, token=tok)[0] == 404


def test_pairing_survives_a_restart(srv, tmp_path):
    tok = paired(srv)["token"]
    again = Pairings(srv.pairings.path)
    assert again.device_for(tok) == "Test iPhone" and again.player_id() == srv.pairings.player_id()


def test_parse_range():
    assert parse_range(None, 100) is None
    assert parse_range("bytes=0-", 100) == (0, 99)
    assert parse_range("bytes=10-200", 100) == (10, 99)
    assert parse_range("bytes=-10", 100) == (90, 99)
    assert parse_range("bytes=100-", 100) is False
    assert parse_range("bytes=5-2", 100) is False
    assert parse_range("bytes=0-1,4-5", 100) is None


def test_an_album_straight_in_the_music_folder(tmp_path):
    from conftest import flac_bytes

    root = tmp_path / "loose"
    root.mkdir()
    (root / "01.flac").write_bytes(flac_bytes(tags={"ALBUM": "A/B", "TITLE": "One"}))
    s = PhoneServer(
        Library.scan(str(root), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    try:
        s.start()
        a = json.loads(call(s, "GET", "/phone/albums", token=paired(s)["token"])[2])["albums"][0]
        assert a["dir"] == "A-B" and [f["path"] for f in a["files"]] == ["01.flac"] and a["tracks"][0]["title"] == "One"
    finally:
        s.stop()


# ---- away from home: the encrypted port

import hashlib  # noqa: E402
import ssl  # noqa: E402
import time  # noqa: E402

from piplayer.phone import on_home_network  # noqa: E402
from piplayer.router import NatPmp, Opener  # noqa: E402


@pytest.fixture
def away(music, tmp_path):
    op = Opener(0, "192.168.1.20", gateways=[], natpmp=NatPmp("127.0.0.1", 9, timeout=0.1))
    s = PhoneServer(
        Library.scan(str(music), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p" / "phones.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
        away_port=0,
        opener=op,
    )
    s.start()
    for _ in range(50):  # the router check runs in the background
        if op.reach.status != "checking":
            break
        time.sleep(0.1)
    yield s
    s.stop()


def call_away(srv, method, path, token=None, headers=None, body=None):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # the phone pins the fingerprint instead
    c = http.client.HTTPSConnection("127.0.0.1", srv.away_port, timeout=5, context=ctx)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    c.request(method, path, json.dumps(body) if body is not None else None, h)
    r = c.getresponse()
    data = r.read()
    der = c.sock.getpeercert(binary_form=True)
    c.close()
    return r.status, dict(r.getheaders()), data, hashlib.sha256(der).hexdigest()


def test_pairing_gives_what_the_phone_needs_away(away):
    j = paired(away)
    assert len(j["cert_sha256"]) == 64
    assert j["away"]["status"] == "no_router" and j["away"]["port"] == away.away_port and j["away"]["message"]
    assert oct(os.stat(os.path.join(os.path.dirname(away.pairings.path), "player.key")).st_mode & 0o777) == "0o600"


def test_away_port_is_encrypted_and_pinned(away):
    j = paired(away)
    st, _, data, fingerprint = call_away(away, "GET", "/phone/albums", token=j["token"])
    assert st == 200 and fingerprint == j["cert_sha256"] and len(json.loads(data)["albums"]) == 2
    st, _, data, _ = call_away(away, "GET", "/phone/info", token=j["token"])
    assert st == 200 and json.loads(data)["cert_sha256"] == j["cert_sha256"]


def test_away_port_streams(away, music):
    tok = paired(away)["token"]
    a = next(
        a for a in json.loads(call_away(away, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965"
    )
    q = urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"]})
    st, h, data, _ = call_away(away, "GET", "/phone/file?" + q, token=tok, headers={"Range": "bytes=0-3"})
    assert st == 206 and data == b"fLaC"


def test_no_pairing_and_nothing_without_a_token_away(away):
    assert call_away(away, "POST", "/phone/pair", body={"code": away.code, "device": "x"})[0] == 403
    assert call_away(away, "GET", "/phone/albums")[0] == 401
    assert call_away(away, "GET", "/phone/info", token="made-up")[0] == 401


def test_the_same_certificate_after_a_restart(away, music, tmp_path):
    again = PhoneServer(
        away.lib,
        Pairings(away.pairings.path),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
        away_port=0,
        opener=Opener(0, None, gateways=[]),
    )
    try:
        assert again.cert_sha256 == away.cert_sha256
    finally:
        again.httpd.server_close()
        again.away_httpd.server_close()


def test_home_port_is_for_the_home_network():
    for a in (
        "192.168.1.5",
        "10.0.0.2",
        "172.16.4.4",
        "100.100.1.1",
        "127.0.0.1",
        "fe80::1%en0",
        "fd00::5",
        "::ffff:192.168.1.5",
    ):
        assert on_home_network(a), a
    for a in ("8.8.8.8", "2a00:1450:4009::1", "::ffff:8.8.8.8"):
        assert not on_home_network(a), a


def test_info_on_the_home_port(srv):
    tok = paired(srv)["token"]
    j = json.loads(call(srv, "GET", "/phone/info", token=tok)[2])
    assert j["away"]["status"] == "off" and j["cert_sha256"] == ""


def said(log, n):
    """The server logs a song after sending it, so give its thread a moment."""
    import time

    for _ in range(250):
        if len(log) >= n:
            break
        time.sleep(0.02)
    return log


def test_each_song_sent_is_timed_in_the_log(srv, music):
    tok = paired(srv)["token"]
    log = []
    srv.say = log.append
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    f = a["files"][0]
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": f["path"]})
    call(srv, "GET", url, token=tok)
    call(srv, "GET", url, token=tok, headers={"Range": "bytes=4-9"})
    said(log, 2)
    whole, ranged = sorted(log, key=lambda line: ", from " in line)  # each logs once sent: either may be first
    assert whole.startswith(f"phone: home GET {f['path']} original, ") and ", whole, total " in whole
    assert ", from 0.0 MB, 0.0 of " in ranged
    srv.timing = False
    call(srv, "GET", url, token=tok)
    time.sleep(0.3)
    assert len(log) == 2


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_smaller_copies_for_the_streaming_quality(srv, music):
    import subprocess

    tok = paired(srv)["token"]
    log = []
    srv.say = log.append
    assert json.loads(call(srv, "GET", "/phone/info", token=tok)[2])["formats"] == [
        "cd",
        "aac256",
        "aac128",
        "aac256-adts",
        "aac128-adts",
    ]
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    f = a["files"][0]
    src = music / a["dir"] / f["path"]
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2:sample_rate=96000",
            "-c:a",
            "flac",
            "-sample_fmt",
            "s32",
            str(src) + ".tmp.flac",
        ],
        check=True,
    )
    os.replace(str(src) + ".tmp.flac", src)
    srv.offer = __import__("piplayer.phone", fromlist=["offer"]).offer(
        Library.scan(str(music), str(music.parent / "c2.json"))
    )
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    q = {"album": a["id"], "path": f["path"]}
    for fmt, ctype in (("cd", "audio/flac"), ("aac128", "audio/mp4")):
        url = "/phone/file?" + urllib.parse.urlencode({**q, "format": fmt})
        st, h, data = call(srv, "GET", url, token=tok)
        assert st == 200 and h["Content-Type"] == ctype and 0 < len(data) < src.stat().st_size, fmt
        st, h, part = call(srv, "GET", url, token=tok, headers={"Range": "bytes=10-"})  # resumable like any file
        assert st == 206 and part == data[10:] and h["Content-Range"] == f"bytes 10-{len(data) - 1}/{len(data)}"
        out = music.parent / f"out.{'flac' if fmt == 'cd' else 'm4a'}"
        out.write_bytes(data)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate", "-of", "csv=p=0", str(out)],
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert probe == ("flac,44100" if fmt == "cd" else "aac,48000"), probe  # hi-res AAC made at 48 kHz
    assert call(srv, "GET", "/phone/file?" + urllib.parse.urlencode({**q, "format": "mp3"}), token=tok)[0] == 400
    said(log, 4)
    assert ", sent as made (slot 0.0 s, " in log[0] and ", kept copy, " in log[1]  # made, then the kept copy resumed


def test_the_source_and_the_check_go_to_the_phone():
    from piplayer.library import Album, Track
    from piplayer.phone import Offered, album_json

    a = Album("A/B", "A", "B", "", "hires", "FLAC 24/96", "", "#000000", 1, tracks=[Track("A/B/01.flac", "One", 1.0)])
    assert "origin" not in album_json("x", a, []) and "verdict" not in album_json("x", a, [])
    a.origin = {"source": "vinyl", "label": "Vinyl", "how": "recorded with flacmn", "date": "2026-10-30"}
    a.verdict = {"verdict": "lossless", "hires": True, "detail": "genuine hi-res: full spectrum"}
    j = album_json("x", a, [Offered("01.flac", "/m/A/B/01.flac", 1)])
    assert j["origin"]["label"] == "Vinyl" and j["verdict"]["hires"] is True


def _slow_ffmpeg(tmp_path, seconds):
    """A stand-in ffmpeg that takes `seconds`, then writes its last argument (the output), and notes each start."""
    exe = tmp_path / "ffmpeg"
    exe.write_text(
        f'#!/bin/sh\necho x >> "{tmp_path}/starts"\nsleep {seconds}\nfor a; do out="$a"; done\necho made > "$out"\n'
    )
    exe.chmod(0o755)
    return str(exe)


def _offered(tmp_path):
    from piplayer.phone import Offered

    src = tmp_path / "song.flac"
    src.write_bytes(b"x" * 100)
    return Offered(path="song.flac", full=str(src), size=100)


def test_a_copy_nobody_waits_for_isnt_made(tmp_path):
    """Skipping through songs: one ffmpeg at a time, and a copy whose phone has gone is stopped or never started."""
    import threading
    import time
    from piplayer.phone import Gone, Transcoder

    t = Transcoder(str(tmp_path / "copies"))
    t.ffmpeg = _slow_ffmpeg(tmp_path, 30)
    f = _offered(tmp_path)
    gone = threading.Event()
    errors = []

    def ask(fmt):
        try:
            t.get(f, fmt, alive=lambda: not gone.is_set())
        except Gone:
            errors.append(fmt)

    first = threading.Thread(target=ask, args=("aac128",))
    second = threading.Thread(target=ask, args=("aac256",))
    first.start()
    time.sleep(0.5)
    second.start()  # waits for the one slot
    time.sleep(0.5)
    assert (tmp_path / "starts").read_text().count("x") == 1
    gone.set()  # the phone moved on
    first.join(3)
    second.join(3)
    assert not first.is_alive() and not second.is_alive()
    assert sorted(errors) == ["aac128", "aac256"]
    assert (tmp_path / "starts").read_text().count("x") == 1  # the second never started
    assert not [p for p in (tmp_path / "copies").iterdir()]  # nothing half-made left


def test_the_phone_closing_stops_the_copy(srv, tmp_path):
    import socket
    import time

    srv.transcoder.ffmpeg = _slow_ffmpeg(tmp_path, 30)
    tok = paired(srv)["token"]
    a = json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"][0]
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "aac128"})
    s = socket.create_connection(("127.0.0.1", srv.port))
    s.sendall(f"GET {url} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {tok}\r\n\r\n".encode())
    for _ in range(40):
        if (tmp_path / "starts").exists():
            break
        time.sleep(0.05)
    assert (tmp_path / "starts").exists()
    s.close()  # skipped to another song
    import subprocess

    for _ in range(40):
        if subprocess.run(["pgrep", "-f", str(tmp_path / "ffmpeg")], capture_output=True).returncode != 0:
            break
        time.sleep(0.1)
    assert subprocess.run(["pgrep", "-f", str(tmp_path / "ffmpeg")], capture_output=True).returncode != 0


def test_the_next_songs_are_converted_ahead_without_holding_up_the_one_asked_for(tmp_path):
    import time
    from piplayer.phone import Offered, Transcoder

    t = Transcoder(str(tmp_path / "copies"))
    t.ffmpeg = _slow_ffmpeg(tmp_path, 0.5)
    songs = []
    for n in (1, 2, 3):
        src = tmp_path / f"0{n}.flac"
        src.write_bytes(b"x" * (100 + n))
        songs.append(Offered(path=src.name, full=str(src), size=100 + n))
    t.ahead(songs[1:], "aac256")
    time.sleep(0.1)
    start = time.monotonic()
    t.get(songs[0], "aac256")  # its own slot: doesn't wait for the songs converted ahead
    assert time.monotonic() - start < 0.9
    for _ in range(100):
        if len(list((tmp_path / "copies").glob("*.m4a"))) == 3:
            break
        time.sleep(0.05)
    assert len(list((tmp_path / "copies").glob("*.m4a"))) == 3
    start = time.monotonic()
    t.get(songs[2], "aac256")  # kept: no conversion
    assert time.monotonic() - start < 0.2


# ---- what the phone depends on


def test_a_chunked_body_is_read(srv):
    """Older phones sent the pairing body chunked; it was read as empty (a 401) and its bytes left on the
    connection, read as the next request."""
    import socket

    body = json.dumps({"code": srv.code, "device": "Old phone"}).encode()
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    s.sendall(
        b"POST /phone/pair HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
        + f"{len(body) - 5:x}\r\n".encode()
        + body[:-5]
        + b"\r\n"
        + f"{5:x}\r\n".encode()
        + body[-5:]
        + b"\r\n0\r\n\r\n"
    )
    r = http.client.HTTPResponse(s)
    r.begin()
    assert r.status == 200 and json.loads(r.read())["token"]
    s.close()


def test_a_bad_length_is_refused_not_waited_for(srv):
    import socket

    for length in ("-1", "99999999"):
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        s.sendall(f"POST /phone/pair HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n{{}}".encode())
        r = http.client.HTTPResponse(s)
        r.begin()  # before: waited for the phone to close the connection
        assert r.status in (400, 413), length
        s.close()


def test_other_digits_in_the_code_are_a_wrong_code(srv):
    """str.isdigit() takes "١" or "²", and compare_digest raises on non-ASCII strings: the handler died."""
    assert call(srv, "POST", "/phone/pair", {"code": "١٢٣٤٥٦", "device": "x"})[0] == 401
    assert call(srv, "POST", "/phone/pair", {"code": "²", "device": "x"})[0] == 401


def test_a_silent_connection_is_closed(srv):
    """A phone that vanishes (Wi-Fi dropped, mobile data changing cell) without closing used to hold a thread and
    its file for ever."""
    import socket

    srv.idle = 0.5
    s = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
    s.sendall(b"GET /phone/albums HTTP/1.1\r\nHost: x\r\n")  # never finished
    t = time.monotonic()
    assert s.recv(100) == b"" and time.monotonic() - t < 3
    s.close()


def test_the_away_phone_closing_stops_the_copy(away, tmp_path):
    """Over TLS a phone closing politely sends close_notify first: bytes to read, which looked like a phone still
    waiting, so the copy went on being made away from home (the only place the phone asks for AAC)."""
    import socket
    import subprocess

    away.transcoder.ffmpeg = _slow_ffmpeg(tmp_path, 30)
    tok = paired(away)["token"]
    a = json.loads(call(away, "GET", "/phone/albums", token=tok)[2])["albums"][0]
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "aac128"})
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", away.away_port)))
    s.sendall(f"GET {url} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {tok}\r\n\r\n".encode())
    for _ in range(40):
        if (tmp_path / "starts").exists():
            break
        time.sleep(0.05)
    assert (tmp_path / "starts").exists()
    s.setblocking(False)
    with contextlib.suppress(ssl.SSLWantReadError):
        s.unwrap()  # close_notify, not waiting for the player's
    time.sleep(1)  # the phone's side stays open a moment
    alive = subprocess.run(["pgrep", "-f", str(tmp_path / "ffmpeg")], capture_output=True).returncode == 0
    s.close()
    assert not alive


def test_a_phone_gone_silent_mid_song_lets_go(srv, music):
    """A phone that stops reading mid-song without closing (out of signal) held the thread, blocked writing, for as
    long as the kernel kept retrying; now it's let go after `idle` seconds, and the song logged as cut short."""
    import socket

    big = music / "Nina Simone" / "Pastel Blues" / "01 - Be My Husband.flac"
    big.write_bytes(big.read_bytes() + os.urandom(32 << 20))
    srv.replace_library(srv.lib)
    log = []
    srv.say = log.append
    srv.idle = 0.5
    tok = paired(srv)["token"]
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"]})
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", srv.port))
    s.sendall(f"GET {url} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {tok}\r\n\r\n".encode())
    s.recv(100)  # then nothing more is read
    for _ in range(100):
        if len(log) >= 2:
            break
        time.sleep(0.05)
    s.close()
    assert len(log) >= 2 and "phone closed it early" in log[-1]


def test_unicode_names_stream(tmp_path):
    """Accents, both Unicode forms and a non-UTF-8 name from an old drive: listed, and served by the name listed."""
    import unicodedata
    from conftest import flac_bytes

    root = tmp_path / "m"
    a = root / "Björk" / unicodedata.normalize("NFD", "Homogénic")
    a.mkdir(parents=True)
    (a / "01 – Hunter.flac").write_bytes(flac_bytes(tags={"ARTIST": "Björk", "ALBUM": "Homogenic", "TITLE": "Hunter"}))
    try:  # a Mac's APFS refuses names that aren't UTF-8
        os.makedirs(os.fsencode(root / "Old") + b"/Caf\xe9")
        with open(os.fsencode(root / "Old") + b"/Caf\xe9/01 Caf\xe9.flac", "wb") as f:
            f.write(flac_bytes(tags={"ALBUM": "Cafe", "TITLE": "One"}))
        expected = 2
    except OSError:
        expected = 1
    s = PhoneServer(
        Library.scan(str(root), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    try:
        s.start()
        tok = paired(s)["token"]
        st, _, data = call(s, "GET", "/phone/albums", token=tok)
        assert st == 200
        albums = json.loads(data)["albums"]
        assert len(albums) == expected
        for al in albums:
            q = urllib.parse.urlencode({"album": al["id"], "path": al["files"][0]["path"]})
            assert call(s, "GET", "/phone/file?" + q, token=tok)[2][:4] == b"fLaC", al["dir"]
    finally:
        s.stop()


def test_the_drive_plugged_in_after_start_is_offered(srv, music, tmp_path):
    """At boot the service reads /mnt/music before the drive is mounted on it (deploy/99-piplayer-usb.rules), so it
    offered nothing until restarted."""
    empty = Library.scan(str(tmp_path / "nothing"), None)
    srv.replace_library(empty)
    tok = paired(srv)["token"]
    assert json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] == []
    srv.replace_library(Library.scan(str(music), str(tmp_path / "c.json")))
    assert len(json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"]) == 2


def test_copies_left_half_made_by_a_restart_are_removed(tmp_path):
    from piplayer.phone import Transcoder

    d = tmp_path / "copies"
    d.mkdir()
    (d / ".abc.m4a").write_bytes(b"x" * 1000)  # ffmpeg's output when the service was stopped mid-copy
    (d / "def.m4a").write_bytes(b"kept")
    Transcoder(str(d))
    assert sorted(p.name for p in d.iterdir()) == ["def.m4a"]


def test_a_phone_waiting_for_a_copy_being_made_ahead_can_go(tmp_path):
    """The song asked for while it's being converted ahead waits for that ffmpeg; a phone that moves on meanwhile
    is let go instead of holding its thread until the copy is made."""
    import threading
    from piplayer.phone import Gone, Transcoder

    t = Transcoder(str(tmp_path / "copies"))
    t.ffmpeg = _slow_ffmpeg(tmp_path, 5)
    f = _offered(tmp_path)
    threading.Thread(target=t.get, args=(f, "aac128"), kwargs={"background": True}, daemon=True).start()
    time.sleep(0.3)
    start = time.monotonic()
    with pytest.raises(Gone):
        t.get(f, "aac128", alive=lambda: time.monotonic() - start < 0.3)
    assert time.monotonic() - start < 2


def test_a_refused_pairing_body_isnt_read_as_the_next_request(away):
    """Pairing away was refused before the body was read; the body was then taken for the next request on the
    connection (an answer to a request the phone never sent)."""
    import socket

    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", away.away_port), timeout=5))
    body = b"GET /nowhere HTTP/1.1\r\nHost: x\r\n\r\n"  # a body that reads like a request
    s.sendall(b"POST /phone/pair HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    s.sendall(b"GET /phone/info HTTP/1.1\r\nHost: x\r\n\r\n")
    statuses = []
    for _ in range(2):
        r = http.client.HTTPResponse(s)
        r.begin()
        r.read()
        statuses.append(r.status)
    s.close()
    assert statuses == [403, 401]  # not the 404 for /nowhere


# ---- copies sent as they're made, not made whole first


def _hires_song(music, srv, tok, seconds=3, rate=96000):
    """The 1965 album's first song made a real 24-bit FLAC of `seconds`, and the album as the phone sees it."""
    import subprocess

    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    src = music / a["dir"] / a["files"][0]["path"]
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={seconds + 1}:sample_rate={rate}",
            "-af",
            "atrim=end_sample=" + str(seconds * rate + 7),
            "-c:a",
            "flac",
            "-sample_fmt",
            "s32",
            str(src) + ".tmp.flac",
        ],
        check=True,
    )
    os.replace(str(src) + ".tmp.flac", src)
    srv.replace_library(Library.scan(str(music), str(music.parent / "c3.json")))
    a = next(a for a in json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"] if a["year"] == "1965")
    return a, src


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_live_copies_are_sent_chunked_with_their_length_first(srv, music, tmp_path):
    """CD quality and ADTS AAC go out as ffmpeg makes them: chunked, the FLAC's header already holding the song's
    length (ffmpeg leaves it 0 on a pipe), the ADTS behind an iTunSMPB tag with the priming and the length. The copy
    is kept, so a Range for the rest is answered from it, byte for byte the same."""
    import subprocess

    tok = paired(srv)["token"]
    a, src = _hires_song(music, srv, tok)
    q = {"album": a["id"], "path": a["files"][0]["path"]}
    frames = -(-(3 * 96000 + 7) * 44100 // 96000)
    for fmt, ctype, rate in (("cd", "audio/flac", 44100), ("aac256-adts", "audio/aac", 48000)):
        url = "/phone/file?" + urllib.parse.urlencode({**q, "format": fmt})
        st, h, data = call(srv, "GET", url, token=tok)
        assert st == 200 and h["Content-Type"] == ctype and h.get("Transfer-Encoding") == "chunked", fmt
        assert "Content-Length" not in h
        out = tmp_path / f"live.{'flac' if fmt == 'cd' else 'aac'}"
        out.write_bytes(data)
        decoded = (
            len(
                subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(out), "-ac", "1", "-f", "s16le", "-"], capture_output=True
                ).stdout
            )
            // 2
        )
        if fmt == "cd":
            v = int.from_bytes(data[18:26], "big")
            assert (v >> 44, v & ((1 << 36) - 1)) == (44100, frames) == (44100, decoded)
        else:
            n = -(-(3 * 96000 + 7) * 48000 // 96000)
            assert data[:3] == b"ID3" and b"iTunSMPB" in data[:200]
            smpb = data[data.index(b"iTunSMPB") + 9 :].split(b"\0")[0].split()
            assert (int(smpb[1], 16), int(smpb[3], 16)) == (1024, n)
            assert decoded == 1024 + n + int(smpb[2], 16)  # priming, the song, padding to a whole packet
        st, h, part = call(srv, "GET", url, token=tok, headers={"Range": "bytes=10-"})
        assert st == 206 and part == data[10:], fmt
        st, h, again = call(srv, "GET", url, token=tok)  # kept: whole, with its length
        assert again == data and h["Content-Length"] == str(len(data))


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_cd_quality_sent_as_made_is_the_copy_made_whole(srv, music, tmp_path):
    """The exact length (apad, atrim) is added after the dither, not in place of it: the audio is the same as the
    copy made whole the old way."""
    import subprocess

    tok = paired(srv)["token"]
    a, src = _hires_song(music, srv, tok)
    url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "cd"})
    (tmp_path / "live.flac").write_bytes(call(srv, "GET", url, token=tok)[2])
    pcm = lambda *a: subprocess.run(["ffmpeg", "-v", "error", *a, "-f", "s16le", "-"], capture_output=True).stdout  # noqa: E731
    old = pcm("-i", str(src), "-af", "aresample=44100:dither_method=triangular", "-sample_fmt", "s16")
    assert pcm("-i", str(tmp_path / "live.flac")) == old


def _live_ffmpeg(tmp_path, first: bytes, then: str):
    """A stand-in ffmpeg writing `first` to its output (a pipe) at once, then running `then` (a shell line)."""
    exe = tmp_path / "ffmpeg"
    (tmp_path / "first").write_bytes(first)
    exe.write_text(f'#!/bin/sh\necho x >> "{tmp_path}/starts"\ncat "{tmp_path}/first"\n{then}\n')
    exe.chmod(0o755)
    return str(exe)


def _flac_album(tmp_path):
    from conftest import flac_bytes

    root = tmp_path / "m"
    (root / "A" / "B").mkdir(parents=True)
    (root / "A" / "B" / "01 One.flac").write_bytes(flac_bytes(sr=96000, bps=24, seconds=300, tags={"TITLE": "One"}))
    return root


def test_the_first_bytes_leave_before_the_copy_is_made_and_a_phone_leaving_stops_it(tmp_path):
    import socket
    import subprocess
    from conftest import flac_bytes

    s = PhoneServer(
        Library.scan(str(_flac_album(tmp_path)), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    s.transcoder.ffmpeg = _live_ffmpeg(tmp_path, flac_bytes(sr=44100, seconds=0) + b"\xff\xf8" * 5000, "sleep 30")
    s.start()
    try:
        tok = paired(s)["token"]
        a = json.loads(call(s, "GET", "/phone/albums", token=tok)[2])["albums"][0]
        url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "cd"})
        c = socket.create_connection(("127.0.0.1", s.port), timeout=5)
        c.sendall(f"GET {url} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {tok}\r\n\r\n".encode())
        t = time.monotonic()
        got = b""
        while b"fLaC" not in got:
            got += c.recv(65536)
        assert time.monotonic() - t < 3  # not after ffmpeg's 30 s
        head = got[got.index(b"fLaC") :]
        v = int.from_bytes(head[18:26], "big")
        assert v & ((1 << 36) - 1) == 300 * 44100  # its length put in, from the source's
        c.close()  # the phone skipped to another song
        for _ in range(60):
            if subprocess.run(["pgrep", "-f", str(tmp_path / "ffmpeg")], capture_output=True).returncode != 0:
                break
            time.sleep(0.1)
        assert subprocess.run(["pgrep", "-f", str(tmp_path / "ffmpeg")], capture_output=True).returncode != 0
        for _ in range(40):
            if not list((tmp_path / "transcoded").iterdir()):
                break
            time.sleep(0.05)
        assert not list((tmp_path / "transcoded").iterdir())  # nothing kept, nothing half-made left
    finally:
        s.stop()


def test_a_copy_that_fails_part_way_is_cut_off_not_ended(tmp_path):
    """Without the last chunk the phone knows the copy is incomplete (it would otherwise keep half a song)."""
    from conftest import flac_bytes

    s = PhoneServer(
        Library.scan(str(_flac_album(tmp_path)), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    s.transcoder.ffmpeg = _live_ffmpeg(
        tmp_path, flac_bytes(sr=44100, seconds=0) + b"\0" * 1000, "echo broken >&2; exit 1"
    )
    s.start()
    try:
        tok = paired(s)["token"]
        a = json.loads(call(s, "GET", "/phone/albums", token=tok)[2])["albums"][0]
        url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "cd"})
        with pytest.raises(http.client.IncompleteRead):
            call(s, "GET", url, token=tok)
        assert not [p for p in (tmp_path / "transcoded").iterdir() if not p.name.startswith(".")]
    finally:
        s.stop()


def test_two_phones_share_one_live_copy(tmp_path):
    import threading
    from conftest import flac_bytes

    s = PhoneServer(
        Library.scan(str(_flac_album(tmp_path)), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "p.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
    )
    s.transcoder.ffmpeg = _live_ffmpeg(tmp_path, flac_bytes(sr=44100, seconds=0) + b"\x01" * 100000, "sleep 1")
    s.start()
    try:
        tok = paired(s)["token"]
        a = json.loads(call(s, "GET", "/phone/albums", token=tok)[2])["albums"][0]
        url = "/phone/file?" + urllib.parse.urlencode({"album": a["id"], "path": a["files"][0]["path"], "format": "cd"})
        got = []
        ts = [threading.Thread(target=lambda: got.append(call(s, "GET", url, token=tok)[2])) for _ in range(2)]
        for t in ts:
            t.start()
            time.sleep(0.2)
        for t in ts:
            t.join(10)
        assert len(got) == 2 and got[0] == got[1] and len(got[0]) > 100000
        assert (tmp_path / "starts").read_text().count("x") == 1
    finally:
        s.stop()


def test_the_gapless_tag_and_the_flac_length():
    from piplayer.phone import flac_with_length, id3_smpb, out_frames

    tag = id3_smpb(1000)
    assert tag[:3] == b"ID3" and len(tag) == 10 + sum(b << (7 * (3 - i)) for i, b in enumerate(tag[6:10]))
    smpb = tag[tag.index(b"iTunSMPB") + 9 :].split()
    assert [int(x, 16) for x in smpb[1:4]] == [1024, 2048 - 1024 - 1000, 1000]
    head = bytearray(42)
    head[18:26] = ((44100 << 44) | (1 << 40) | 0).to_bytes(8, "big")  # rate, channels, bits kept
    v = int.from_bytes(flac_with_length(bytes(head), 13230000)[18:26], "big")
    assert (v >> 44, (v >> 36) & 0xFF, v & ((1 << 36) - 1)) == (44100, 16, 13230000)
    assert out_frames(2880007, 96000, 44100) == 1323004 and out_frames(100, 44100, 44100) == 100


def test_one_pairing_for_streaming_and_room_tuning(music, tmp_path):
    """The room service reads the phone link's pairings file, and /phone/info says where it is."""
    from piplayer import config
    from piplayer.room.service import RoomService

    s = PhoneServer(
        Library.scan(str(music), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "phones.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
        room_port=8791,
    )
    s.start()
    try:
        tok = paired(s)["token"]
        assert json.loads(call(s, "GET", "/phone/info", token=tok)[2])["room"] == {"port": 8791}
        room = RoomService(dict(config.DEFAULTS["room"], pairings=s.pairings.path), simulated=True, advertise=False)
        assert room.pairings.device_for(tok)  # the same token opens room tuning
        assert room.pairings.player_id() == s.pairings.player_id()
    finally:
        s.stop()


def test_info_without_room_tuning(srv):
    tok = paired(srv)["token"]
    assert "room" not in json.loads(call(srv, "GET", "/phone/info", token=tok)[2])


def test_name_from_config(music, tmp_path):
    """The deck shows on the phone by its name in config.toml, "flacmn deck" when unset."""
    assert player_name(None) == player_name("  ") == "Deck"
    assert config.DEFAULTS["name"] == "Deck"
    toml = tmp_path / "config.toml"
    toml.write_text('name = "Sam\'s flacmn deck pro"\n')
    cfg = config.load(str(toml))
    s = PhoneServer(
        Library.scan(str(music), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "phones.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
        name=cfg["name"],
    )
    s.start()
    try:
        j = paired(s)
        assert j["name"] == "Sam's flacmn deck pro"
        st, _, data = call(s, "GET", "/phone/info", token=j["token"])
        assert st == 200 and json.loads(data)["name"] == "Sam's flacmn deck pro"
    finally:
        s.stop()


def _paired_as(srv, device):
    st, _, data = call(srv, "POST", "/phone/pair", {"code": srv.code, "device": device})
    assert st == 200
    return json.loads(data)["token"]


def test_a_lost_phone_is_unpaired_from_another(srv):
    mine, lost = _paired_as(srv, "Sam's iPhone"), _paired_as(srv, "Old iPhone")
    st, _, data = call(srv, "GET", "/phone/phones", token=mine)
    phones = json.loads(data)["phones"]
    assert st == 200 and {p["device"]: p["you"] for p in phones} == {"Sam's iPhone": True, "Old iPhone": False}
    assert all(len(p["id"]) == 12 and lost not in json.dumps(p) for p in phones)  # never a token
    old = next(p["id"] for p in phones if p["device"] == "Old iPhone")
    assert call(srv, "DELETE", f"/phone/phones?id={old}", token=mine)[0] == 200
    assert call(srv, "GET", "/phone/albums", token=lost)[0] == 401  # its token stops at once
    assert call(srv, "GET", "/phone/albums", token=mine)[0] == 200
    assert call(srv, "DELETE", "/phone/phones?id=nothing12345", token=mine)[0] == 404


def test_a_phone_forgetting_the_player_unpairs_itself(srv):
    tok = _paired_as(srv, "Sam's iPhone")
    assert call(srv, "DELETE", "/phone/pair", token=tok)[0] == 200
    assert call(srv, "GET", "/phone/info", token=tok)[0] == 401
    assert srv.pairings.phones() == []


def test_unpair_from_the_command_line(tmp_path, capsys):
    from piplayer.phone import main

    toml = tmp_path / "config.toml"
    toml.write_text(f'[phone]\npairings = "{tmp_path / "phones.json"}"\n')
    p = Pairings(str(tmp_path / "phones.json"))
    p.add("Old iPhone")
    main(["--config", str(toml), "--phones"])
    pid = capsys.readouterr().out.split()[0]
    main(["--config", str(toml), "--unpair", pid])
    assert "Unpaired" in capsys.readouterr().out and p.phones() == []


def test_streamed_plays_count_on_the_player(srv, tmp_path):
    from piplayer.phonesync import PhonePlays
    from piplayer.plays import Plays

    srv.plays = PhonePlays(str(tmp_path / "phone-plays.json"))
    tok = _paired_as(srv, "Sam's iPhone")
    albums = json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"]
    a = albums[0]
    song = {"dir": a["dir"], "path": a["tracks"][0]["path"], "at": 1792000000}
    st, _, data = call(
        srv, "POST", "/phone/plays", {"plays": [song, song, {"dir": "No/Such", "path": "x", "at": 1}]}, token=tok
    )
    assert st == 200 and json.loads(data) == {"added": 1}
    assert json.loads(call(srv, "POST", "/phone/plays", {"plays": [song]}, token=tok)[2]) == {"added": 0}
    deck = Plays(None, str(tmp_path / "phone-plays.json"))  # the deck's Most listened counts it
    assert deck.most_played(srv.lib) is not None
    assert call(srv, "POST", "/phone/plays", {"plays": [song]})[0] == 401


def test_playlists_both_ways(srv):
    tok = _paired_as(srv, "Sam's iPhone")
    a = json.loads(call(srv, "GET", "/phone/albums", token=tok)[2])["albums"][0]
    t = [{"dir": a["dir"], "path": a["tracks"][0]["path"]}]
    st, _, data = call(
        srv, "PUT", "/phone/playlists", {"playlists": [{"name": "Late night", "updated": 100, "tracks": t}]}, token=tok
    )
    pl = json.loads(data)["playlists"]
    assert st == 200 and len(pl) == 1 and pl[0]["name"] == "Late night" and pl[0]["id"]
    pid = pl[0]["id"]
    out = json.loads(
        call(
            srv,
            "PUT",
            "/phone/playlists",  # an older edit doesn't win
            {"playlists": [{"id": pid, "name": "Old", "updated": 50, "tracks": []}]},
            token=tok,
        )[2]
    )
    assert out["playlists"][0]["name"] == "Late night"
    out = json.loads(
        call(
            srv,
            "PUT",
            "/phone/playlists",
            {"playlists": [{"id": pid, "name": "Later", "updated": 200, "tracks": t * 2}]},
            token=tok,
        )[2]
    )
    assert out["playlists"][0]["name"] == "Later" and len(out["playlists"][0]["tracks"]) == 2
    assert json.loads(call(srv, "GET", "/phone/playlists", token=tok)[2])["playlists"] == out["playlists"]
    out = json.loads(
        call(srv, "PUT", "/phone/playlists", {"playlists": [{"id": pid, "deleted": True, "updated": 300}]}, token=tok)[
            2
        ]
    )
    assert out["playlists"] == []
    out = json.loads(
        call(
            srv,
            "PUT",
            "/phone/playlists",  # a phone that hadn't heard
            {"playlists": [{"id": pid, "name": "Later", "updated": 200, "tracks": t}]},
            token=tok,
        )[2]
    )
    assert out["playlists"] == []


def test_a_server_says_what_it_is(music, tmp_path):
    s = PhoneServer(
        Library.scan(str(music), str(tmp_path / "c.json")),
        Pairings(str(tmp_path / "phones.json")),
        port=0,
        host="127.0.0.1",
        advertise=False,
        say=lambda m: None,
        name="Sam's Mac mini",
        kind="server",
    )
    s.start()
    try:
        info = json.loads(call(s, "GET", "/phone/info", token=paired(s)["token"])[2])
        assert info["kind"] == "server" and info["name"] == "Sam's Mac mini"
    finally:
        s.stop()


def test_a_deck_says_deck(srv):
    assert json.loads(call(srv, "GET", "/phone/info", token=paired(srv)["token"])[2])["kind"] == "deck"


def test_tailscale_is_offered_as_a_way_in(away, monkeypatch):
    import piplayer.phone as phone

    monkeypatch.setattr(phone, "tailnet_addresses", lambda: ["deck.tail1234.ts.net", "100.101.102.103"])
    info = json.loads(call(away, "GET", "/phone/info", token=paired(away)["token"])[2])
    assert info["away"]["tailnet"] == ["deck.tail1234.ts.net", "100.101.102.103"] and info["away"]["port"]


def test_tailnet_addresses_read_from_tailscale(monkeypatch, tmp_path):
    import piplayer.phone as phone

    exe = tmp_path / "tailscale"
    exe.write_text(
        '#!/bin/sh\necho \'{"Self": {"DNSName": "mini.tail1.ts.net.", '
        '"TailscaleIPs": ["100.64.1.2", "fd7a:115c::1"]}}\'\n'
    )
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(phone, "_TAILNET", (-1e9, []))
    assert phone.tailnet_addresses() == ["mini.tail1.ts.net", "100.64.1.2"]


def test_the_certificate_without_openssl(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    import piplayer.router as router

    monkeypatch.setattr(router.shutil, "which", lambda name: None)
    crt, key = router.make_certificate(str(tmp_path))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)  # a working pair
