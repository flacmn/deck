"""MpdPlayer against a tiny fake MPD that speaks enough of the protocol: the real MPD isn't needed to test the client."""
import socket
import threading
import time

import pytest

from piplayer.library import Library
from piplayer.player import MpdPlayer, make_player


def lines(out) -> str:
    """A reply's fields as MPD writes them; a list of dicts for a list of songs."""
    return "".join(f"{k}: {v}\n" for d in (out if isinstance(out, list) else [out]) for k, v in d.items())


class FakeMPD:
    def __init__(self, lib_root_uris):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.known = set(lib_root_uris)
        self.playlist, self.pos, self.state, self.elapsed, self.volume = [], 0, "stop", 0.0, 50
        self.log = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(conn,), daemon=True).start()

    def reply(self, cmd, args):
        self.log.append((cmd, args))
        if cmd == "status":
            return {"state": self.state, "volume": self.volume, "elapsed": f"{self.elapsed:.3f}",
                    "duration": "200.000", "song": self.pos, "playlistlength": len(self.playlist)}
        if cmd == "playlistinfo":
            return [{"file": f, "Pos": i} for i, f in enumerate(self.playlist)]
        if cmd == "currentsong":
            return {"file": self.playlist[self.pos]} if self.playlist else {}
        if cmd == "clear":
            self.playlist = []
        elif cmd == "add":
            if args[0] not in self.known:
                raise KeyError("No such song")
            self.playlist.append(args[0])
        elif cmd == "play":
            self.pos, self.state, self.elapsed = int(args[0]) if args else self.pos, "play", 0.0
        elif cmd == "addid":
            if args[0] not in self.known:
                raise KeyError("No such song")
            self.playlist.insert(int(args[1]), args[0])
            if int(args[1]) <= self.pos and self.state != "stop":
                self.pos += 1
            return {"Id": len(self.playlist)}
        elif cmd == "delete":
            a, b = (int(x) for x in args[0].split(":"))
            del self.playlist[a:b]
            if b <= self.pos:
                self.pos -= b - a
        elif cmd == "next":
            if self.pos + 1 < len(self.playlist):
                self.pos, self.elapsed = self.pos + 1, 0.0
            else:
                self.state = "stop"
        elif cmd == "previous":
            self.pos, self.elapsed = max(0, self.pos - 1), 0.0
        elif cmd == "pause":
            self.state = "pause" if args[0] == "1" else "play"
        elif cmd == "seekcur":
            self.elapsed = float(args[0])
        elif cmd == "setvol":
            self.volume = int(args[0])
        return {}

    def client(self, conn):
        f = conn.makefile("rwb")
        f.write(b"OK MPD 0.23.5\n")
        f.flush()
        in_list, results, failed = None, [], None
        for raw in f:
            line = raw.decode().strip()
            parts = line.split(" ", 1)
            cmd = parts[0]
            args = [a.strip('"') for a in parts[1].split('" "')] if len(parts) > 1 else []
            if cmd == "command_list_ok_begin":
                in_list, failed = [], None
                continue
            if cmd == "command_list_end":
                for n, (c, a) in enumerate(in_list):
                    try:
                        out = self.reply(c, a)
                    except KeyError as e:
                        f.write(f"ACK [50@{n}] {{{c}}} {e.args[0]}\n".encode())
                        break
                    f.write(lines(out).encode() + b"list_OK\n")
                else:
                    f.write(b"OK\n")
                f.flush()
                in_list = None
                continue
            if in_list is not None:
                in_list.append((cmd, args))
                continue
            if cmd == "close":
                break
            try:
                out = self.reply(cmd, args)
                f.write(lines(out).encode() + b"OK\n")
            except KeyError as e:
                f.write(f"ACK [50@0] {{{cmd}}} {e.args[0]}\n".encode())
            f.flush()
        conn.close()

    def close(self):
        self.sock.close()


@pytest.fixture
def setup(music, tmp_path):
    lib = Library.scan(str(music), str(tmp_path / "c.json"))
    fake = FakeMPD(lib.by_uri)
    p = MpdPlayer(lib, "127.0.0.1", fake.port)
    yield lib, fake, p
    p.close()
    fake.close()


def settle(p, secs=0.4):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        p.poll()
        time.sleep(0.02)


def test_play_album_seek_volume_pause(setup):
    lib, fake, p = setup
    assert p.connected
    p.play_album(1, 1)
    assert fake.playlist == [t.path for t in lib.albums[1].tracks] and fake.pos == 1
    settle(p)
    assert p.status == "playing" and (p.album, p.track) == (1, 1)
    p.seek_by(10)
    p.seek_by(10)                                       # two quick turns become one seek
    settle(p)
    assert [c for c, _ in fake.log].count("seekcur") == 1 and fake.elapsed == pytest.approx(20, abs=0.5)
    p.volume_by(4)
    p.volume_by(4)
    settle(p)
    assert fake.volume == 58 and p.volume == 58
    p.toggle()
    settle(p)
    assert fake.state == "pause" and p.status == "paused" and not p.playing


def test_unknown_song_reports_instead_of_crashing(setup):
    lib, fake, p = setup
    fake.known.discard(lib.albums[0].tracks[2].path)
    p.play_album(0, 0)
    assert p.status == "Song not found" and p.connected
    settle(p)                                           # the connection still works afterwards
    assert p.connected


def test_offline_falls_back_and_recovers(music, tmp_path):
    lib = Library.scan(str(music))
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                           # nothing listens here
    assert type(make_player("auto", lib, "127.0.0.1", port)).__name__ == "SimPlayer"
    p = MpdPlayer(lib, "127.0.0.1", port)
    p.poll()
    assert not p.connected and p.status == "Player offline"
    p.play_album(0, 0)                                  # harmless while offline


def test_shuffle_adds_the_album_in_a_random_order_and_the_knob_skips_in_mpds_order(setup):
    import random
    lib, fake, p = setup
    random.seed(7)
    al = next(i for i, a in enumerate(lib.albums) if len(a.tracks) > 2)
    p.play_album(al, 0, shuffle=True)
    paths = [t.path for t in lib.albums[al].tracks]
    assert sorted(fake.playlist) == sorted(paths) and fake.pos == 0
    assert fake.playlist[0] == paths[p.track]
    settle(p)
    p.next()
    settle(p)
    assert fake.pos == 1 and paths[p.track] == fake.playlist[1]
    p.previous()                                         # early in the song: the one before in MPD's queue
    settle(p)
    assert fake.pos == 0
