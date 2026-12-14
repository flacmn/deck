import os
import time

import numpy as np

from piplayer.scope import XY, FifoSource, SynthSource, rng, trace_colour


def test_rng_matches_mockup():
    # the mockup's mulberry32, run in a browser: rng(4242) three times, then rng(1) once
    r = rng(4242)
    assert [r(), r(), r(), rng(1)()] == [0.5467061335220933, 0.27860878920182586, 0.9312369171530008,
                                         0.6270739405881613]


def test_xy_tone_draws_a_round_figure():
    t = np.arange(2048) / 44100
    l = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    xy = XY()
    for _ in range(40):
        pts = xy.points(l, l.copy(), 448, 162)
    assert np.isfinite(pts).all()
    wx, wy = pts[:, 0].max() - pts[:, 0].min(), pts[:, 1].max() - pts[:, 1].min()
    assert wy > 120 and wx < 0.9 * 448 * 0.94                     # one gain: as tall as fits, not stretched to the sides


def test_xy_log_scale_opens_the_middle():
    t = np.arange(2048) / 44100
    l = (0.5 * np.sin(2 * np.pi * 220 * t) * (0.1 + 0.9 * (t > 0.03))).astype(np.float32)   # quiet, then loud
    xy = XY()
    xy.LOG_K = 6.0                                                # the log curve itself (the deck now runs near-linear)
    pts = xy.points(l, l.copy(), 448, 162, n=360)
    rad = np.hypot(pts[:, 0] - 224, pts[:, 1] - 81)
    assert rad[:60].max() > 0.3 * rad.max()                       # the quiet part, at a tenth, is far from the middle


def test_xy_glow_keeps_the_last_100_ms():
    xy, p = XY(), np.zeros((4, 2))
    for k in range(10):
        frames = xy.glow(p, k / 30)
    assert frames[-1][1] == 1.0 and 1 < len(frames) <= 4
    assert all(m < 0.5 for _, m in frames[:-1])


def test_xy_silence_is_safe():
    z = np.zeros(2048, np.float32)
    assert np.isfinite(XY().points(z, z, 448, 162)).all()


def test_trace_colour_is_mid_dark():
    r, g, b = trace_colour("#5C53A2")
    assert max(r, g, b) < 200 and b > r


def test_synth_eases_out_when_paused():
    s = SynthSource()
    for _ in range(30):
        s.pump(True, 0, 0, 5.0)
    loud = np.abs(s.latest()[0]).max()
    for _ in range(60):
        s.pump(False, 0, 0, 5.0)
    assert np.abs(s.latest()[0]).max() < loud * 0.01


def test_fifo_source_reads_newest_samples(tmp_path):
    path = str(tmp_path / "scope.fifo")
    os.mkfifo(path)
    src = FifoSource(path)
    src.pump()                                                        # opens the read end
    w = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    frames = np.zeros((1000, 2), "<i2")
    frames[:, 0] = 16384                                              # left at +0.5
    frames[:, 1] = -8192                                              # right at -0.25
    os.write(w, frames.tobytes() + b"\x01")                           # plus a stray byte, kept for the next read
    for _ in range(20):
        src.pump()
    l, r = src.latest(500)
    assert abs(l[-1] - 0.5) < 0.01 and abs(r[-1] + 0.25) < 0.01
    assert src.rem == b"\x01"
    os.close(w)
    time.sleep(0.3)
    for _ in range(40):
        src.pump()
    assert abs(src.latest(10)[0][-1]) < 0.01                          # no data: eased to a flat line
    src.close()


def test_xy_noise_floor_fades_hiss_and_comes_back():
    xy, rng_ = XY(), np.random.default_rng(0)
    hiss = (rng_.random(2048) - 0.5).astype(np.float32) * 1e-4      # about -89 dBFS
    for _ in range(60):
        lv = xy.gate(hiss, hiss)
    assert lv < 0.01
    t = np.arange(2048) / 44100
    tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    for _ in range(10):
        lv = xy.gate(tone, tone)
    assert lv > 0.99


def test_fifo_source_follows_a_new_fifo_after_mpd_restarts(tmp_path):
    path = str(tmp_path / "scope.fifo")
    os.mkfifo(path)
    src = FifoSource(path)
    src.pump()
    os.unlink(path)                                                   # MPD restarted: its FIFO made again
    os.mkfifo(path)
    src.last = src._checked = 0.0                                     # nothing has come for over a second
    src._retry = 0.0
    src.pump()                                                        # sees the stale FIFO and opens the new one
    w = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
    frames = np.full((1000, 2), 16384, "<i2")
    os.write(w, frames.tobytes())
    for _ in range(20):
        src.pump()
    assert abs(src.latest(10)[0][-1] - 0.5) < 0.01
    os.close(w)
    src.close()
