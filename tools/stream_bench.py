"""Time streaming to the phone at each Streaming quality: how long until a phone could start playing a song, and
until the whole song is there (docs/phone-streaming.md, "How fast each quality streams").

    .venv/bin/python tools/stream_bench.py --music <folder> [--mbps 8] [--formats original,cd,aac256,aac128]

Runs the phone server in this process on a free port with a fresh copies folder (so each song is converted cold, as
the first song of an album is), pairs, and fetches the first song of every album at each format, reading at most
`--mbps` megabytes a second (the deck's Wi-Fi as the phone sees it; 0: as fast as it comes). "start" is when the phone
could start: a FLAC's header and 1 MiB of audio (flacmn-mobile `startBytes`), an ADTS copy's tag and 128 KiB
(`aacStartBytes`), anything else whole. Run it on the deck itself to time the Pi's CPU.
"""

import argparse
import http.client
import os
import shutil
import sys
import tempfile
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from piplayer.library import Library  # noqa: E402
from piplayer.phone import Pairings, PhoneServer  # noqa: E402

FLAC_START = 1 << 20
ADTS_START = 128 << 10


def audio_start(head: bytes) -> int | None:
    """Where the audio begins in what has come so far: after a FLAC's metadata blocks or an ID3 tag; None until then."""
    if head[:4] == b"fLaC":
        at = 4
        while at + 4 <= len(head):
            n = int.from_bytes(head[at + 1 : at + 4], "big")
            last = head[at] & 0x80
            at += 4 + n
            if last:
                return at if at <= len(head) else None
        return None
    if head[:3] == b"ID3" and len(head) >= 10:
        n = 10 + sum(b << (7 * (3 - i)) for i, b in enumerate(head[6:10]))
        return n if len(head) >= n else None
    return None


def fetch(port: int, token: str, url: str, mbps: float) -> dict:
    t0 = time.monotonic()
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    c.request("GET", url, headers={"Authorization": f"Bearer {token}"})
    r = c.getresponse()
    t_head = time.monotonic() - t0
    ctype = r.getheader("Content-Type", "")
    head, got, t_start = b"", 0, None
    need = None
    while chunk := r.read(64 << 10):
        got += len(chunk)
        if len(head) < 1 << 20:
            head += chunk
        if t_start is None and need is None:
            a = audio_start(head)
            if a is not None and "mp4" not in ctype:
                need = a + (ADTS_START if head[:3] == b"ID3" else FLAC_START)
        if t_start is None and need is not None and got >= need:
            t_start = time.monotonic() - t0
        if mbps:
            ahead = got / (mbps * 1e6) - (time.monotonic() - t0 - t_head)
            if ahead > 0:
                time.sleep(ahead)
    total = time.monotonic() - t0
    c.close()
    return {
        "status": r.status,
        "ctype": ctype,
        "chunked": r.getheader("Transfer-Encoding") == "chunked",
        "head": t_head,
        "start": t_start if t_start is not None else total,
        "total": total,
        "mb": got / 1e6,
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--music", required=True)
    ap.add_argument("--mbps", type=float, default=0, help="read at most this many MB/s (0: no limit)")
    ap.add_argument("--formats", default="original,cd,aac256,aac128,aac256-adts,aac128-adts")
    ap.add_argument("--runs", type=int, default=1)
    a = ap.parse_args(argv)
    work = tempfile.mkdtemp(prefix="stream-bench-")
    try:
        lib = Library.scan(os.path.abspath(a.music), os.path.join(work, "lib.json"))
        srv = PhoneServer(
            lib,
            Pairings(os.path.join(work, "phones.json")),
            port=0,
            host="127.0.0.1",
            advertise=False,
            say=lambda m: None,
        )
        srv.start()
        token = srv.pair(srv.code, "bench")["token"]
        print(f"{'album':<14} {'format':<12} {'MB':>6} {'answer':>7} {'start':>7} {'total':>7}  how")
        for _ in range(a.runs):
            for aid, (album, files) in srv.offer.items():
                f = files[0]
                for fmt in a.formats.split(","):
                    shutil.rmtree(srv.transcoder.dir, ignore_errors=True)  # cold: nothing converted ahead
                    q = {"album": aid, "path": f.path, **({"format": fmt} if fmt != "original" else {})}
                    r = fetch(srv.port, token, "/phone/file?" + urllib.parse.urlencode(q), a.mbps)
                    how = f"{r['ctype']}{', chunked' if r['chunked'] else ''}"
                    print(
                        f"{album.title[:14]:<14} {fmt:<12} {r['mb']:6.1f} {r['head']:6.2f}s {r['start']:6.2f}s "
                        f"{r['total']:6.2f}s  {how}",
                        flush=True,
                    )
                    time.sleep(0.5)  # let a song converted ahead finish before the next cold one
                    srv.transcoder.ahead([], fmt)
        srv.stop()
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
