import os
import struct

import pytest

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")


def flac_bytes(sr=44100, bps=16, seconds=10.0, tags=None, picture=None) -> bytes:
    """A FLAC file's metadata blocks (no audio frames): enough for the header reader."""
    total = int(sr * seconds)
    si = bytearray(34)
    si[10] = (sr >> 12) & 0xFF
    si[11] = (sr >> 4) & 0xFF
    si[12] = ((sr & 0xF) << 4) | ((2 - 1) << 1) | (((bps - 1) >> 4) & 1)
    si[13] = (((bps - 1) & 0xF) << 4) | ((total >> 32) & 0xF)
    si[14:18] = (total & 0xFFFFFFFF).to_bytes(4, "big")
    blocks = [(0, bytes(si))]
    vendor = b"test"
    vc = struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", len(tags or {}))
    for k, v in (tags or {}).items():
        e = f"{k}={v}".encode()
        vc += struct.pack("<I", len(e)) + e
    blocks.append((4, vc))
    if picture is not None:
        mime, desc = b"image/png", b""
        pic = struct.pack(">II", 3, len(mime)) + mime + struct.pack(">I", len(desc)) + desc
        pic += struct.pack(">IIIII", 1, 1, 24, 0, len(picture)) + picture
        blocks.append((6, pic))
    out = b"fLaC"
    for i, (typ, data) in enumerate(blocks):
        last = 0x80 if i == len(blocks) - 1 else 0
        out += bytes([last | typ]) + len(data).to_bytes(3, "big") + data
    return out


@pytest.fixture
def music(tmp_path):
    """Artist/Album folders: a hi-res album, a CD album split into disc folders, and an MP3-named album."""
    root = tmp_path / "music"
    a = root / "Nina Simone" / "Pastel Blues"
    a.mkdir(parents=True)
    for n, title in enumerate(["Be My Husband", "Nobody Knows You"], 1):
        (a / f"{n:02d} - {title}.flac").write_bytes(
            flac_bytes(
                96000,
                24,
                200 + n,
                {
                    "ARTIST": "Nina Simone",
                    "ALBUM": "Pastel Blues",
                    "DATE": "1965",
                    "TITLE": title,
                    "TRACKNUMBER": str(n),
                },
            )
        )
    (a / "._01 - Be My Husband.flac").write_bytes(b"AppleDouble junk")
    b = root / "The Beatles" / "White Album"
    for d in (1, 2):
        (b / f"CD{d}").mkdir(parents=True)
        for n in (1, 2):
            (b / f"CD{d}" / f"{n:02d}.flac").write_bytes(
                flac_bytes(
                    44100,
                    16,
                    120,
                    {
                        "ALBUMARTIST": "The Beatles ",
                        "ALBUM": "The Beatles",
                        "TITLE": f"Song {d}-{n}",
                        "TRACKNUMBER": str(n),
                        "DISCNUMBER": str(d),
                    },
                )
            )
    (b / "cover.png").write_bytes(b"not really a png")
    return root
