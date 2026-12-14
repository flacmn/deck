"""The music library: albums found on the music drive, with tags, quality and cover, cached between runs.

An album is a folder of audio files. "CD1"/"Disc 2" style subfolders fold into their parent album. FLAC headers are read
directly (STREAMINFO, Vorbis comments, embedded picture); other formats go through tinytag (MIT), which is optional.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field

AUDIO_EXT = {".flac", ".mp3", ".m4a", ".aac", ".alac", ".wav", ".aif", ".aiff", ".ogg", ".opus"}
LOSSLESS_EXT = {"FLAC", "WAV", "AIF", "AIFF", "ALAC"}
COVER_NAMES = re.compile(r"^(cover|folder|front)\.(jpe?g|png)$", re.I)
IMAGE_EXT = re.compile(r"\.(jpe?g|png)$", re.I)
DISC_DIR = re.compile(r"^(cd|disc|disk)\s*[-_ ]?\s*\d+\b", re.I)
CACHE_VERSION = 8          # 8: `mixed` as desktop's, lossless and lossy songs together (one full read on first start)
#                          7: each song's disc (the album page's "Disc 2")
#                          6: the album's colour picked as desktop flacmn and the phone pick it; a disc folder's cover
YEAR_SUFFIX = re.compile(r"\s*[(\[]((?:19|20)\d\d)[)\]]\s*$")      # "Kind of Blue (1959)", as desktop flacmn reads it
# folders never read for music, as desktop flacmn skips them (library_index.skip_dir): macOS packages, and Apple Music's
# drop folder (it empties itself)
BUNDLES = (".musiclibrary", ".photoslibrary", ".tvlibrary", ".app", ".bundle", ".itlp", ".band", ".logicx")
SKIP_DIRS = {"automatically add to music.localized", "automatically add to itunes", "automatically add to itunes.localized"}
# Albums sent to the deck (received_dir, docs/receive-albums.md) are read beside music_dir's. Their folders and track
# paths start with this, so they can't be taken for one of music_dir's; Library.full() finds the real file.
RECEIVED = "@received"


def is_received(rel: str) -> bool:
    return rel == RECEIVED or rel.startswith(RECEIVED + "/")


def _join(prefix: str, rel: str) -> str:
    """`rel` under `prefix` ("" leaves it as it is)."""
    if not prefix:
        return rel
    return prefix if rel in (".", "") else f"{prefix}/{rel}"


def skip_dir(name: str) -> bool:
    return name.startswith(".") or name.lower().endswith(BUNDLES) or name.lower() in SKIP_DIRS


@dataclass
class Track:
    path: str            # relative to the music root, with forward slashes: also the MPD URI
    title: str
    dur: float
    disc: int = 0        # its disc in a box set (DISCNUMBER, or a "CD2" folder); 0 when unknown


@dataclass
class Album:
    dir: str             # relative to the music root
    artist: str
    title: str
    year: str
    quality: str         # "lossless" (up to 16 bit, 48 kHz), "hires" (lossless above that) or "lossy"
    fmt: str             # e.g. "FLAC 16/44.1"
    rate: str            # e.g. "~900 kbps"
    colour: str          # "#rrggbb", from the cover (as desktop flacmn and the phone pick it); "" without one
    size: int            # bytes of audio
    cover: list | None = None    # ["file", relpath] or ["flac", relpath, offset, length] or ["tag", relpath]
    tracks: list[Track] = field(default_factory=list)
    origin: dict = field(default_factory=dict)   # where it came from, when known: {"source": "cd", "label": "CD", ...}
    verdict: dict = field(default_factory=dict)  # what verify.py found: {"verdict": "lossless", "hires": True, ...}
    mixed: bool = False  # lossless and lossy songs together (desktop's `mixed`); 16 and 24 bit FLAC aren't

    @property
    def total(self) -> float:
        return sum(t.dur for t in self.tracks)


# ---- FLAC headers

def read_flac(path: str) -> dict | None:
    """STREAMINFO, Vorbis comments and the front-cover picture's location, from a FLAC file's metadata blocks."""
    with open(path, "rb") as f:
        if f.read(4) != b"fLaC":
            return None
        info, tags, pic = None, {}, None
        for _ in range(128):
            h = f.read(4)
            if len(h) < 4:
                break
            last, typ, ln = h[0] & 0x80, h[0] & 0x7F, int.from_bytes(h[1:4], "big")
            start = f.tell()
            if typ == 0:                                        # STREAMINFO: rate, channels, bits, total samples
                b = f.read(ln)
                sr = (b[10] << 12) | (b[11] << 4) | (b[12] >> 4)
                bps = (((b[12] & 1) << 4) | (b[13] >> 4)) + 1
                total = ((b[13] & 15) << 32) | int.from_bytes(b[14:18], "big")
                info = {"sr": sr, "bps": bps, "dur": total / sr if sr else 0.0}
            elif typ == 4:                                      # VORBIS_COMMENT: KEY=value, little-endian lengths
                b = f.read(ln)
                p = 4 + int.from_bytes(b[0:4], "little")
                n = int.from_bytes(b[p:p + 4], "little")
                p += 4
                for _ in range(n):
                    l = int.from_bytes(b[p:p + 4], "little")
                    kv = b[p + 4:p + 4 + l].decode("utf-8", "replace")
                    p += 4 + l
                    k, sep, v = kv.partition("=")
                    if sep and v.strip() and k.upper() not in tags:
                        tags[k.upper()] = v.strip()
            elif typ == 6:                                      # PICTURE: keep where its data is, not the data
                ptype = int.from_bytes(f.read(4), "big")
                ml = int.from_bytes(f.read(4), "big")
                f.seek(ml, 1)
                dl = int.from_bytes(f.read(4), "big")
                f.seek(dl + 16, 1)
                n = int.from_bytes(f.read(4), "big")
                if pic is None or (ptype == 3 and pic[2] != 3):
                    pic = (f.tell(), n, ptype)
            f.seek(start + ln)
            if last:
                break
        return {"info": info, "tags": tags, "pic": pic}


def _tinytag(path: str) -> dict | None:
    try:
        from tinytag import TinyTag
    except ImportError:
        return None
    try:
        t = TinyTag.get(path)
    except Exception:
        return None
    tags = {k: str(v).strip() for k, v in {
        "ALBUMARTIST": t.albumartist, "ARTIST": t.artist, "ALBUM": t.album, "TITLE": t.title,
        "DATE": t.year, "TRACKNUMBER": t.track, "DISCNUMBER": t.disc}.items() if v}
    info = {"sr": t.samplerate or 0, "bps": getattr(t, "bitdepth", None) or 0, "dur": t.duration or 0.0,
            "kbps": t.bitrate or 0}
    return {"info": info, "tags": tags, "pic": None}


# ---- helpers

def natural(s: str):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]


def _num(v: str | None) -> int:
    m = re.match(r"\s*(\d+)", v or "")
    return int(m.group(1)) if m else 0


def _clean_name(name: str) -> str:
    return re.sub(r"^\d+\s*[-._ ]\s*(-\s*)?", "", os.path.splitext(name)[0])


def _rel(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def sort_key(a: Album):
    artist = re.sub(r"^the\s+", "", a.artist, flags=re.I).lower()
    return (artist, a.year or "9999", a.title.lower())


def title_key(a: Album):
    """For listing albums A to Z: by title, ignoring case, a leading "The", and quote marks or other punctuation at the
    start; numbers in order (2 before 10). Ties go by artist."""
    t = re.sub(r"^[^\w]+", "", a.title.strip())
    t = re.sub(r"^the\s+", "", t, flags=re.I)
    return (natural(t), natural(a.artist))


def cover_colour(data_or_path) -> str | None:
    """The album's colour from its cover, "#rrggbb": desktop flacmn's pick (library_index.cover_colour), which is also
    its Now playing scope's and the phone's, so an album is washed in the same colour on all three. The cover's pixels
    (64 x 64) are sorted into small colour boxes and the box that is both common and colourful wins, a light one
    darkened to 50 % lightness so words read on it; a black-and-white cover gives its most common dark shade. None
    when the picture can't be read, "" when it has no colour to give."""
    try:
        import numpy as np
        import pygame
        src = io.BytesIO(data_or_path) if isinstance(data_or_path, (bytes, bytearray)) else data_or_path
        img = pygame.image.load(src)
        if img.get_bitsize() < 24:                      # palette or grey images: smoothscale needs 24 or 32 bits
            full = pygame.Surface(img.get_size(), depth=24)
            full.blit(img, (0, 0))
            img = full
        small = pygame.transform.smoothscale(img, (64, 64))
        px = pygame.surfarray.array3d(small).transpose(1, 0, 2).reshape(-1, 3).astype(np.int64)
    except Exception:
        return None
    return pixels_colour(px)


def pixels_colour(px) -> str:
    """The pick itself (see cover_colour), from an (n, 3) array of RGB pixels."""
    import colorsys

    import numpy as np
    key = (px[:, 0] >> 5) * 64 + (px[:, 1] >> 5) * 8 + (px[:, 2] >> 5)
    n = np.bincount(key, minlength=512)
    sums = [np.bincount(key, weights=px[:, c], minlength=512) for c in range(3)]
    best, best_score, grey, grey_n = None, -1.0, None, 0
    for k in np.nonzero(n)[0]:
        c = int(n[k])
        rgb = (sums[0][k] / c, sums[1][k] / c, sums[2][k] / c)
        mx, mn = max(rgb), min(rgb)
        sat = (mx - mn) / mx if mx else 0
        if sat < 0.25 or mx < 60:
            if mx <= 150 and c > grey_n:
                grey, grey_n = rgb, c
            continue
        score = c * sat * sat * (mx / 255)
        if score > best_score:
            best, best_score = rgb, score
    pick = best if best is not None and best_score >= 64 * 64 * 0.005 * 0.25 * 0.4 else grey
    if pick is None:
        return ""
    h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in pick))
    rgb = colorsys.hls_to_rgb(h, 0.5, s) if l > 0.55 else tuple(v / 255 for v in pick)
    return "#" + "".join(f"{round(v * 255):02x}" for v in rgb)


def load_cover_bytes(root, cover: list | None) -> bytes | None:
    """The cover's bytes. `root` is the folder the cover's path is in, or a Library (which also finds received albums)."""
    if not cover:
        return None
    try:
        kind, rel = cover[0], cover[1]
        path = root.full(rel) if hasattr(root, "full") else os.path.join(root, rel)
        if kind == "file":
            with open(path, "rb") as f:
                return f.read()
        if kind == "flac":
            with open(path, "rb") as f:
                f.seek(cover[2])
                return f.read(cover[3])
        if kind == "tag":
            from tinytag import TinyTag
            t = TinyTag.get(path, image=True)
            img = t.images.front_cover or t.images.any
            return img.data if img else None
    except Exception:
        return None
    return None


# ---- scanning

SCAN_EXT = re.compile(r"\.(jpe?g|png|webp|bmp|tiff?)$", re.I)
SPINE_KEYS = ("spine", "spine_src", "spine_bg")      # in caches written while the deck had a CD stack (until 2026-11-30)


def _scans(adir: str) -> list[str]:
    """Images in the album folder and up to two folders down (Artwork/, Scans/, Scans/Back/), skipping hidden ones:
    part of the album's signature, so a new cover is noticed."""
    out = []
    base = adir.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(adir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")] if dirpath.count(os.sep) - base < 2 else []
        out += [os.path.join(dirpath, f) for f in sorted(filenames, key=natural)
                if SCAN_EXT.search(f) and not f.startswith(".")]
    return out


def _album_dirs(root: str) -> dict[str, list[str]]:
    """Album folder -> its audio files (absolute paths). Disc subfolders join their parent, and a disc folder in the
    root is an album of its own. Songs loose in the root of a library of album folders aren't an album (desktop leaves
    them out of Albums too, as songs to sort in its Health check; final UX pass, 2026-11-30); in a root with no album
    folders (music_dir set to one album, a stick of loose songs) they're the only music there, so they're kept."""
    found: dict[str, list[str]] = {}
    top, loose = os.path.normpath(root), []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted((d for d in dirnames if not skip_dir(d)), key=natural)
        files = [os.path.join(dirpath, f) for f in filenames
                 if not f.startswith(".") and os.path.splitext(f)[1].lower() in AUDIO_EXT]
        if not files:
            continue
        if os.path.normpath(dirpath) == top:
            loose = files
            continue
        up = os.path.dirname(dirpath)
        key = up if DISC_DIR.match(os.path.basename(dirpath)) and os.path.normpath(up) != top else dirpath
        found.setdefault(key, []).extend(files)
    if loose and not found:
        found[root] = loose
    return found


def _signature(files: list[str], adir: str = "") -> str:
    h = hashlib.sha1()
    for p in sorted(files) + (_scans(adir) if adir else []):
        st = os.stat(p)
        h.update(f"{p}\0{st.st_size}\0{int(st.st_mtime)}\n".encode("utf-8", "surrogateescape"))   # any name
    return h.hexdigest()


def _lossless(path: str, info: dict | None) -> bool:
    """A lossless song: its codec, and an M4A above 600 kbps is ALAC."""
    ext = os.path.splitext(path)[1][1:].upper()
    return ext in LOSSLESS_EXT or (ext == "M4A" and bool(info) and info.get("kbps", 0) > 600)


def _read_album(root: str, adir: str, files: list[str], prefix: str = "") -> Album:
    """The album in `adir`, its paths relative to `root` and under `prefix` (RECEIVED for a received album)."""
    metas = []
    for p in files:
        m = read_flac(p) if p.lower().endswith(".flac") else None
        metas.append(m or _tinytag(p) or {"info": None, "tags": {}, "pic": None})
    order = sorted(range(len(files)), key=lambda i: (
        _num(metas[i]["tags"].get("DISCNUMBER")) or _disc_from_path(files[i], adir),
        _num(metas[i]["tags"].get("TRACKNUMBER")) or 0, natural(os.path.basename(files[i]))))
    files = [files[i] for i in order]
    metas = [metas[i] for i in order]

    m0 = next((m for m in metas if m["info"]), {"info": None, "tags": {}})
    tg = next((m["tags"] for m in metas if m["tags"].get("ALBUM")), m0["tags"])
    info = m0["info"]
    ext = os.path.splitext(files[0])[1][1:].upper()
    kinds = {_lossless(p, m["info"]) for p, m in zip(files, metas)}       # mixed: both
    size = sum(os.path.getsize(p) for p in files)
    total = sum((m["info"] or {}).get("dur", 0) for m in metas)
    lossless = _lossless(files[0], info)
    if not lossless:
        q = "lossy"
    elif info and (info["sr"] > 48000 or info["bps"] > 16):
        q = "hires"
    else:
        q = "lossless"
    if ext == "M4A":                                    # an M4A is ALAC or AAC, as desktop names it
        ext = "ALAC" if lossless else "AAC"
    if info and info.get("sr") and info.get("bps") and lossless:
        fmt = f"{ext} {info['bps']}/{info['sr'] / 1000:g}"
    elif info and info.get("kbps") and not lossless:
        fmt = f"{ext} {round(info['kbps'])}"
    else:
        fmt = ext
    rate = f"~{round(size * 8 / total / 1000):,} kbps" if total else f"{size / 1048576:.0f} MB"

    cover = None
    names = sorted(os.listdir(adir), key=natural)
    named = [n for n in names if COVER_NAMES.match(n)] or [n for n in names if IMAGE_EXT.search(n) and not n.startswith(".")]
    if not named:                                       # a cover in the first disc's folder is the album's
        disc = next((n for n in names if DISC_DIR.match(n) and os.path.isdir(os.path.join(adir, n))), None)
        if disc:
            inner = sorted(os.listdir(os.path.join(adir, disc)), key=natural)
            inner = [n for n in inner if COVER_NAMES.match(n)] or [n for n in inner if IMAGE_EXT.search(n) and not n.startswith(".")]
            named = [os.path.join(disc, inner[0])] if inner else []
    if named:
        cover = ["file", _rel(os.path.join(adir, named[0]), root)]
    else:
        for p, m in zip(files, metas):
            if m.get("pic"):
                cover = ["flac", _rel(p, root), m["pic"][0], m["pic"][1]]
                break
        if cover is None and not files[0].lower().endswith(".flac"):
            cover = ["tag", _rel(files[0], root)]
    colour = (cover_colour(load_cover_bytes(root, cover) or b"") if cover else None) or ""
    parts = _rel(adir, root).split("/")
    year_m = YEAR_SUFFIX.search(parts[-1])
    title = tg.get("ALBUM") or ("Loose songs" if parts == ["."] else YEAR_SUFFIX.sub("", parts[-1]) or parts[-1])
    artist = tg.get("ALBUMARTIST") or tg.get("ARTIST") or (parts[-2] if len(parts) > 1 else "Unknown artist")
    if cover:
        cover = [cover[0], _join(prefix, cover[1]), *cover[2:]]
    return Album(
        dir=_join(prefix, _rel(adir, root)), artist=artist, title=title, year=(tg.get("DATE") or tg.get("YEAR") or "")[:4] or (year_m.group(1) if year_m else ""),
        quality=q, fmt=fmt, rate=rate, colour=colour, size=size, cover=cover,
        origin=origin(adir, fmt), mixed=len(kinds) > 1,
        tracks=[Track(_join(prefix, _rel(p, root)), m["tags"].get("TITLE") or _clean_name(os.path.basename(p)),
                      (m["info"] or {}).get("dur", 0.0),
                      _num(m["tags"].get("DISCNUMBER")) or _disc_from_path(p, adir)) for p, m in zip(files, metas)])


SOURCES = {"cd": "CD", "vinyl": "Vinyl", "tape": "Tape", "minidisc": "MiniDisc"}


def origin(adir: str, fmt: str) -> dict:
    """Where the album came from, from what desktop flacmn writes beside the tracks (its provenance.py): rip.json for
    a CD it ripped, transfer.json for a record or tape it recorded. A CD above 16/44.1 isn't a CD. Other rippers' logs
    need every track decoded to check their CRCs, which desktop flacmn does; the player doesn't."""
    try:
        with open(os.path.join(adir, "rip.json")) as f:
            d = json.load(f)
        m = re.search(r"(\d+)/(\d+(?:\.\d+)?)$", fmt)
        if not m or (int(m.group(1)) <= 16 and float(m.group(2)) <= 44.1):
            return {"source": "cd", "label": "CD", "how": "ripped by flacmn", "date": str(d.get("date") or "")[:10]}
    except (OSError, ValueError, AttributeError):
        pass
    try:
        with open(os.path.join(adir, "transfer.json")) as f:
            d = json.load(f)
        if d.get("source") in SOURCES:
            return {"source": d["source"], "label": SOURCES[d["source"]], "how": "recorded with flacmn",
                    "date": str(d.get("created") or "")[:10]}
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def shown(a: Album) -> tuple:
    """(the dot's colour key, the quality word, a note) for an album, in the words of every flacmn app (owner,
    2026-11-30): **Hi-res · Lossless · Compressed**, honest by the check. Hi-res found upsampled or padded says
    Lossless; a lossless file made from a lossy one says Compressed. The note says where it came from (CD, Vinyl...)
    and what the check found, in the words every flacmn app shares (owner, 2026-12-01): "Made from an MP3: sound stops
    at 16.7 kHz", "Upscaled from a CD", "Upscaled from a lower resolution: sound stops at 28.0 kHz", "Upscaled from
    16-bit"; nothing for real hi-res. An album mixing
    lossless and lossy songs says Mixed (grey dot), "lossless and compressed songs", as desktop's qualityOf/qualityWord."""
    v = (a.verdict or {}).get("verdict", "")
    source = (a.origin or {}).get("label", "")
    if a.mixed:
        return "lossy", "Mixed", " · ".join(t for t in (source, "lossless and compressed songs") if t)
    if a.quality == "lossy":
        return "lossy", "Compressed", source
    cut = (a.verdict or {}).get("cutoff_hz") or 0
    if v == "lossy_source":                  # verify.json entries from before 2026-12-01 have no cut-off
        made = f"Made from an MP3: sound stops at {cut / 1000:.1f} kHz" if cut else "Made from an MP3"
        return "lossy", "Compressed", " · ".join(t for t in (source, made) if t)
    # a CD measures about 25.6 kHz here (a 48 kHz source about 28): under 26.8 kHz it was a CD, as desktop (F6, 2026-11-30)
    upscaled = ("Upscaled from a CD" if not cut or cut < 26_800
                else f"Upscaled from a lower resolution: sound stops at {cut / 1000:.1f} kHz")
    check = {"upsampled": upscaled, "padded": "Upscaled from 16-bit"}.get(v, "")
    q = "lossless" if a.quality == "hires" and v in ("upsampled", "padded") else a.quality
    return q, "Hi-res" if q == "hires" else "Lossless", " · ".join(t for t in (source, check) if t)


def card_foot(a: Album) -> tuple:
    """(dot key, word) for an album card's foot: the quality word alone, honest by the check (owner, 2026-11-30:
    "does the FLAC designation really indicate anything to the user?"); an album mixing lossless and lossy songs
    says Mixed. The format and what the check found are on the album's page."""
    q, word, _ = shown(a)
    return q, word


def _disc_from_path(path: str, adir: str) -> int:
    sub = os.path.relpath(os.path.dirname(path), adir)
    m = DISC_DIR.match(sub) and re.search(r"\d+", sub)
    return int(m.group()) if m else 0


def _fold(s: str) -> str:
    """For telling the same album apart from a copy: case, accents, punctuation and a leading "The" ignored."""
    s = unicodedata.normalize("NFKD", s.casefold())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"^the\s+", "", s.strip())
    return re.sub(r"[^\w]+", "", s)


def _copies(music: list[Album], received: list[Album]) -> set[int]:
    """Which received albums are already in music_dir (shown once, from music_dir): the same Artist/Album folder, or
    the same artist and title (and year, when both have one)."""
    dirs = {a.dir for a in music}
    years: dict[tuple, set] = {}
    for a in music:
        years.setdefault((_fold(a.artist), _fold(a.title)), set()).add(a.year)
    out = set()
    for i, a in enumerate(received):
        have = years.get((_fold(a.artist), _fold(a.title)))
        if a.dir[len(RECEIVED) + 1:] in dirs or (have is not None and (not a.year or "" in have or a.year in have)):
            out.add(i)
    return out


class Library:
    def __init__(self, root: str, albums: list[Album], changed: int = 0, received: str | None = None):
        self.root = root
        self.received = received     # received_dir: albums sent to the deck (their paths start with RECEIVED)
        self.albums = sorted(albums, key=sort_key)
        self.changed = changed       # albums added or re-read on the last scan
        self.by_uri = {t.path: (ai, ti) for ai, a in enumerate(self.albums) for ti, t in enumerate(a.tracks)}
        self.sigs: dict = {}         # album dir -> its files' signature, from the scan (verify.py keys on it)
        self.cache_path: str | None = None

    def full(self, rel: str) -> str:
        """The real path of a track, cover or album folder, in music_dir or received_dir."""
        if self.received and is_received(rel):
            return os.path.join(self.received, rel[len(RECEIVED) + 1:])
        return os.path.join(self.root, rel)

    @classmethod
    def scan(cls, root: str, cache_path: str | None = None, progress=None, received: str | None = None) -> "Library":
        """Read music_dir (`root`) and, given, received_dir: a received album already in music_dir is left out."""
        cache = {}
        if cache_path and os.path.exists(cache_path):
            try:
                with open(cache_path) as f:
                    c = json.load(f)
                if c.get("version") == CACHE_VERSION and c.get("root") == root:
                    cache = c["albums"]
            except (OSError, ValueError, KeyError):
                cache = {}
        jobs = []                    # (prefix, the folder it's under, album folder, its audio files)
        for prefix, src in [("", root)] + ([(RECEIVED, received)] if received else []):
            if os.path.isdir(src):
                jobs += [(prefix, src, adir, files) for adir, files in sorted(_album_dirs(src).items())]
        music, got, out, changed = [], [], {}, 0
        for n, (prefix, src, adir, files) in enumerate(jobs):
            rel, sig = _join(prefix, _rel(adir, src)), _signature(files, adir)
            hit = cache.get(rel)
            if hit and hit["sig"] == sig:
                d = {k: v for k, v in hit["album"].items() if k not in SPINE_KEYS}
                if d.get("quality") == "cd":                    # caches from before "cd" became "lossless"
                    d["quality"] = "lossless"
                a = Album(**{**d, "tracks": [Track(**t) for t in d["tracks"]]})
            else:
                a = _read_album(src, adir, files, prefix)
                changed += 1
            (got if prefix else music).append(a)
            out[rel] = {"sig": sig, "album": {**asdict(a), "verdict": {}}}   # verdicts live in verify.json
            if progress:
                progress(n + 1, len(jobs))
        if not os.path.isdir(root):                     # the drive is out: keep what was read of it for its return
            out.update({k: v for k, v in cache.items() if not is_received(k) and k not in out})
        if cache_path:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            tmp = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"   # the screen and the phone server
            with open(tmp, "w") as f:                                           # both write it
                json.dump({"version": CACHE_VERSION, "root": root, "scanned": time.time(), "albums": out}, f)
            os.replace(tmp, cache_path)
        copies = _copies(music, got)
        albums = music + [a for i, a in enumerate(got) if i not in copies]
        lib = cls(root, albums, changed + len(set(cache) - set(out)), received)
        lib.sigs = {rel: v["sig"] for rel, v in out.items()}
        lib.cache_path = cache_path
        return lib

    def stats(self) -> dict:
        q = {"lossless": 0, "hires": 0, "lossy": 0}
        fm: dict[str, int] = {}
        for a in self.albums:
            q[a.quality] = q.get(a.quality, 0) + 1
            fm[a.fmt] = fm.get(a.fmt, 0) + 1
        return {"total": len(self.albums), "quality": q, "formats": sorted(fm.items(), key=lambda kv: -kv[1]),
                "size": sum(a.size for a in self.albums)}


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.1f} {unit}" if unit in ("GB", "TB") else f"{n:.0f} {unit}"
        n /= 1000
    return ""
