"""verify.py: is the quality real? On synthetic audio made with ffmpeg: full-spectrum hi-res, hi-res upsampled from
44.1 kHz, a lossy-looking brickwall at 16 kHz, and 24-bit files carrying 16 bits."""

import json
import shutil
import subprocess

import numpy as np
import pytest

from piplayer import verify
from piplayer.library import Album, Library, Track, origin, shown

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")


def noise(path, rate, seconds=14.0, cutoff=None, bits=24, padded=False, upsample_from=None):
    """Pink-ish noise at `rate`, low-passed at `cutoff`, or made at `upsample_from` and resampled to `rate`."""
    rng = np.random.default_rng(1)
    src_rate = upsample_from or rate
    x = rng.standard_normal((int(src_rate * seconds), 2)) * 0.1
    if cutoff:  # a brickwall, as an MP3 encoder's lowpass
        X = np.fft.rfft(x, axis=0)
        X[np.fft.rfftfreq(len(x), 1 / src_rate) > cutoff] = 0
        x = np.fft.irfft(X, n=len(x), axis=0)
    full = 2**23 - 1
    ints = np.clip(x * full, -full, full).astype(np.int32)
    if padded:
        ints = (ints >> 8) << 8
    raw = path.with_suffix(".raw")
    raw.write_bytes((ints.astype("<i4") << 8).tobytes())
    args = ["-af", f"aresample={rate}"] if upsample_from else []
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "s32le",
            "-ar",
            str(src_rate),
            "-ac",
            "2",
            "-i",
            str(raw),
            *args,
            "-sample_fmt",
            "s32",
            "-bits_per_raw_sample",
            str(bits),
            str(path),
        ],
        check=True,
    )
    raw.unlink()


def album(tmp_path, name, rate, **kw):
    d = tmp_path / name
    d.mkdir()
    tracks = []
    for n in (1, 2, 3):
        noise(d / f"0{n}.flac", rate, **kw)
        tracks.append(Track(f"{name}/0{n}.flac", f"Song {n}", 14.0))
    return Album(
        name,
        "A",
        name,
        "",
        "hires" if rate > 48000 else "lossless",
        f"FLAC 24/{rate / 1000:g}",
        "",
        "#000000",
        0,
        tracks=tracks,
    )


def test_genuine_hi_res_is_verified(tmp_path):
    a = album(tmp_path, "real", 96000)
    v = verify.check_album(str(tmp_path), a)
    assert v["verdict"] == "lossless" and v["hires"]
    a.verdict = v
    assert shown(a) == ("hires", "Hi-res", "")


def test_upsampled_hi_res(tmp_path):
    a = album(tmp_path, "up", 96000, upsample_from=44100)
    a.verdict = verify.check_album(str(tmp_path), a)
    assert a.verdict["verdict"] == "upsampled"
    assert shown(a) == ("lossless", "Lossless", "Upscaled from a CD")


def test_a_lossy_files_brickwall(tmp_path):
    a = album(tmp_path, "mp3ish", 44100, cutoff=16000)
    a.verdict = verify.check_album(str(tmp_path), a)
    assert a.verdict["verdict"] == "lossy_source"
    assert shown(a)[:2] == ("lossy", "Compressed")
    assert shown(a)[2] == f"Made from an MP3: sound stops at {a.verdict['cutoff_hz'] / 1000:.1f} kHz"
    a.verdict = {"verdict": "lossy_source"}  # kept before the cut-off was
    assert shown(a)[2] == "Made from an MP3"


def test_24_bit_files_carrying_16_bits(tmp_path):
    a = album(tmp_path, "pad", 96000, padded=True)
    assert verify.check_album(str(tmp_path), a)["verdict"] == "padded"


def test_results_are_kept_by_signature(tmp_path):
    a = album(tmp_path, "real", 96000)
    lib = Library(str(tmp_path), [a])
    path = str(tmp_path / "verify.json")
    v = verify.Verifier(path)
    v.start(lib, {"real": "sig1"})
    v._thread.join(60)
    assert json.load(open(path))["albums"]["real"]["verdict"]["verdict"] == "lossless"
    a.verdict = {}
    again = verify.Verifier(path)
    assert again.apply(lib, {"real": "sig1"}) == [] and a.verdict["verdict"] == "lossless"
    assert again.apply(lib, {"real": "sig2"}) == [0]  # files changed: checked again


def test_source_labels_from_desktop_flacmn(tmp_path):
    (tmp_path / "rip.json").write_text(json.dumps({"date": "2026-10-30T10:00:00"}))
    assert origin(str(tmp_path), "FLAC 16/44.1")["label"] == "CD"
    assert origin(str(tmp_path), "FLAC 24/96") == {}  # not a CD rip
    (tmp_path / "rip.json").unlink()
    (tmp_path / "transfer.json").write_text(json.dumps({"source": "tape", "created": "2026-10-29T20:00:00"}))
    o = origin(str(tmp_path), "FLAC 24/96")
    assert (o["label"], o["date"]) == ("Tape", "2026-10-29")
    a = Album("x", "A", "x", "", "hires", "FLAC 24/96", "", "#000000", 0, origin=o)
    assert shown(a) == ("hires", "Hi-res", "Tape")  # where it came from is the note, not the word
    a.verdict = {"verdict": "lossy_source"}
    assert shown(a)[1] == "Compressed"
