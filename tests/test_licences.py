"""What ships must carry no GPL code, so flacmn deck's software stays under the Apache License 2.0, as desktop
flacmn and the phone. LGPL packages stay separate and replaceable; MPD, ffmpeg and CamillaDSP
are separate programs."""

import importlib.metadata as md
import re

LGPL_ALLOWED = {"pygame-ce", "python-mpd2", "zeroconf", "ifaddr"}


def _name(r):
    return re.match(r"\s*([A-Za-z0-9_.\-]+)", r).group(1).lower().replace("_", "-")


def _text(d):
    m = d.metadata
    return " | ".join(
        [
            m.get("License-Expression") or "",
            (m.get("License") or "")[:200],
            *[c for c in (m.get_all("Classifier") or []) if c.startswith("License")],
        ]
    )


def strong_copyleft(t):
    plain = re.sub(r"LGPL|Lesser General Public|Library General Public", "", t, flags=re.I)
    return bool(re.search(r"\bA?GPL|General Public License|SSPL", plain, flags=re.I))


def test_no_gpl_dependency():
    seen, todo = {}, ["piplayer"]
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        try:
            d = md.distribution(n)
        except md.PackageNotFoundError:
            continue
        seen[n] = _text(d)
        todo += [_name(r) for r in d.requires or [] if "extra ==" not in r]
    assert "piplayer" in seen
    bad = {n: t for n, t in seen.items() if n != "piplayer" and n not in LGPL_ALLOWED and strong_copyleft(t)}
    assert bad == {}


def test_classifier():
    assert strong_copyleft("GPL-3.0-or-later") and not strong_copyleft("LGPL-2.1") and not strong_copyleft("MIT")
