"""verify.py with both processes running (the screen and the phone server): each album is checked once."""

import time

from piplayer import verify
from piplayer.library import Album, Library, Track


def test_the_screen_and_the_phone_server_dont_both_check_an_album(tmp_path, monkeypatch):
    """Both start at boot with the same library and check its albums in the same order; before, they stayed in step
    and every album was decoded twice (twice the CPU on a Pi Zero for the whole first pass)."""
    checked = []

    def slow(root, a):
        checked.append(a.dir)
        time.sleep(0.2)
        return {"verdict": "lossless", "hires": False, "detail": "full spectrum"}

    monkeypatch.setattr(verify, "check_album", slow)
    albums = [
        Album(
            f"A/{n}",
            "A",
            str(n),
            "",
            "lossless",
            "FLAC 16/44.1",
            "",
            "#000000",
            1,
            tracks=[Track(f"A/{n}/01.flac", "One", 1.0)],
        )
        for n in range(4)
    ]
    path = str(tmp_path / "verify.json")
    screen, phone = verify.Verifier(path), verify.Verifier(path)
    libs = [Library(str(tmp_path), list(albums)), Library(str(tmp_path), list(albums))]
    sigs = {a.dir: "sig" for a in albums}
    screen.start(libs[0], sigs)
    phone.start(libs[1], sigs)
    for v in (screen, phone):
        v._thread.join(10)
    assert sorted(checked) == sorted(a.dir for a in albums)
    assert len(verify.Verifier(path).known) == 4  # neither save lost the other's
