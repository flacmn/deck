"""A stand-in for flacmn on the phone, for trying room tuning end to end on a Mac: it finds the player's room service
over Bonjour, pairs with the code the player shows, measures the positions (fetching what a phone would have recorded
from the simulated room, and uploading it as the phone would), then prints the proposed cuts and applies them.

    .venv/bin/python -m piplayer.room.service --simulated --host 127.0.0.1      (prints the pairing code)
    .venv/bin/python tools/fake_phone.py --code 123456

Only works against a service started with --simulated: a real one plays the sweep and has no recordings to hand out.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.error
import urllib.request

SERVICE = "_flacmn-player._tcp.local."


def find(timeout: float = 5.0):
    """(host, port, name, id) of the first player found over Bonjour, or None."""
    from zeroconf import ServiceBrowser, Zeroconf

    found = []

    class Listener:
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if info and info.addresses:
                props = {k.decode(): (v or b"").decode() for k, v in info.properties.items()}
                found.append(
                    (socket.inet_ntoa(info.addresses[0]), info.port, props.get("name", name), props.get("id", ""))
                )

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, SERVICE, Listener())
        end = time.monotonic() + timeout
        while not found and time.monotonic() < end:
            time.sleep(0.1)
    finally:
        zc.close()
    return found[0] if found else None


class Player:
    def __init__(self, host: str, port: int):
        self.base, self.token = f"http://{host}:{port}", None

    def call(self, method: str, path: str, body=None, raw: bytes | None = None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "audio/wav" if raw is not None else "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                out = r.read()
                return json.loads(out) if r.headers["Content-Type"] == "application/json" else out
        except urllib.error.HTTPError as e:
            sys.exit(f"fake_phone: {method} {path}: {e.code} {json.loads(e.read()).get('detail')}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Act as the phone for room tuning, against a simulated room.")
    ap.add_argument("--address", help="HOST:PORT, instead of finding the player over Bonjour")
    ap.add_argument("--code", help="the pairing code the player shows (asked for if left out)")
    ap.add_argument("--positions", type=int, default=5)
    ap.add_argument("--no-apply", action="store_true")
    a = ap.parse_args(argv)

    if a.address:
        host, _, port = a.address.rpartition(":")
        print(f"Using {host}:{port}")
    else:
        hit = find()
        if not hit:
            sys.exit("fake_phone: no player found over Bonjour; try --address HOST:PORT")
        host, port, name, pid = hit
        print(f"Found {name} (id {pid}) at {host}:{port} over Bonjour")
    p = Player(host, int(port))
    code = a.code or input("The code on the player's screen: ")
    p.token = p.call("POST", "/room/pair", {"code": code, "device": "fake phone"})["token"]
    print("Paired")

    s = p.call("POST", "/room/session", {"positions": a.positions})
    if not s.get("simulated"):
        sys.exit("fake_phone: this player isn't simulating a room; use the phone itself")
    print(f"Session: {s['positions']} positions, {s['sweep']['seconds']:.0f} s sweep, {s['rate']} Hz mono")
    q = p.call("POST", "/room/recording?kind=quiet", raw=p.call("GET", "/room/sim/recording?kind=quiet"))
    print(f"Room quiet: {q['noise_db']:.0f} dB in 20-300 Hz")
    for _ in range(s["positions"]):
        played = p.call("POST", "/room/play", {})
        r = p.call("POST", "/room/recording?kind=sweep", raw=p.call("GET", "/room/sim/recording?kind=sweep"))
        print(f"Position {played['position']} of {played['of']}: {r['snr_db']:.0f} dB over the room's quiet")

    res = p.call("GET", "/room/result")
    print(f"\nProposed cuts ({len(res['filters'])}):")
    for f in res["filters"]:
        print(f"  {f['freq']:6.1f} Hz  {f['gain']:6.1f} dB  Q {f['q']:.1f}")
    for i, fl in enumerate(res["flatness"], 1):
        print(f"  position {i}: {fl['before']:.1f} dB from flat in the bass before, {fl['after']:.1f} after")
    for n in res["notes"]:
        print("  " + n)
    rep = res["report"]
    print(f"\nRoom report: {rep['character']['text']}")
    print(
        "  Decay: "
        + ", ".join(
            f"{b['band'] if b['band'] < 1000 else str(b['band'] // 1000) + 'k'} Hz {b['rt60']:.2f} s"
            for b in rep["decay"]
        )
    )
    for e in rep["echoes"]["shared"]:
        print(
            f"  Echo at {e['delay_ms']:.1f} ms ({e['extra_m']:.1f} m further, {e['level_db']:.0f} dB), at {e['positions']} positions"
        )
    for z in rep["sizes"][:2]:
        print(
            f"  A dimension of about {z['metres']:.1f} m (bass peak at {z['from_hz']:.0f} Hz"
            + (
                f", its multiples at {', '.join(f'{x:.0f}' for x in z['supported_by'])} Hz)"
                if z["supported_by"]
                else ")"
            )
        )
    for t in rep["tips"]:
        print("  - " + t["text"])
    if not a.no_apply:
        out = p.call("POST", "/room/apply", {})
        print(f"\nApplied: {out['applied']}; config at {out['path']}. {out['message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
