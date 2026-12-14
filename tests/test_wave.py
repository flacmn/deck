import os
import shutil
import wave as wavfile

import numpy as np
import pytest

from piplayer.wave import SLICES, Waves, bars, blocks, shape


def test_shape_is_the_loudness_scaled_to_the_loudest():
    sq = np.array([0.0, 0.25, 1.0, 0.0] * 4)
    s = shape(sq, 4)
    assert len(s) == 4 and s.max() == pytest.approx(1.0) and s.min() >= 0
    assert not shape(np.zeros(10), 5).any()                     # silence: all zeros, no division by nothing
    assert len(shape(np.ones(3))) == 3                          # a short song: no more slices than blocks


def test_bars_keep_the_loudest_slice_each_covers():
    s = np.zeros(100, np.float32)
    s[37] = 1.0                                                 # one sharp beat
    b = bars(s, 10)
    assert len(b) == 10 and b[3] == 1.0 and b.sum() == 1.0
    assert len(bars(s, 300)) == 300                             # more bars than slices still draws


def test_blocks_are_mean_squares():
    pcm = np.full(800, 16384, "<i2")                            # half scale
    assert blocks(pcm) == pytest.approx([0.25, 0.25])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_song_is_read_once_and_kept(tmp_path):
    song = tmp_path / "song.wav"
    t = np.arange(44100 * 3) / 44100
    loud = (np.sin(2 * np.pi * 220 * t) * np.where(t < 1.5, 0.1, 0.8) * 32767).astype("<i2")
    with wavfile.open(str(song), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(loud.tobytes())
    w = Waves(str(tmp_path / "waves"))
    assert w.get(str(song)) is None                             # never waits: read in the background
    for _ in range(500):
        if str(song) in w.have:
            break
        import time
        time.sleep(0.01)
    s = w.have[str(song)]
    assert s is not None and 0 < len(s) <= SLICES
    assert s[: len(s) // 3].max() < s[-len(s) // 3:].min()      # the quiet first half, then the loud
    assert len(os.listdir(tmp_path / "waves")) == 1             # kept beside the library cache
    again = Waves(str(tmp_path / "waves"))
    again.ffmpeg = None                                         # the kept file is read, not the song
    assert np.allclose(again.load(str(song)), s, atol=1 / 255)


def test_a_bad_kept_file_is_dropped_and_the_thread_recovers(tmp_path):
    from piplayer.wave import cache_file
    song = tmp_path / "song.flac"
    song.write_bytes(b"x")
    w = Waves(str(tmp_path / "waves"))
    w.ffmpeg = None
    os.makedirs(w.dir)
    kept = cache_file(w.dir, str(song))
    open(kept, "wb").close()                                    # 0 bytes: np.load raises EOFError
    assert w.load(str(song)) is None and not os.path.exists(kept)
    w.load = lambda *a, **k: 1 / 0                              # anything going wrong on the thread
    w._busy = True
    w._want = str(song)
    with pytest.raises(ZeroDivisionError):
        w._run()
    assert not w._busy                                          # a later get() starts the thread again


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_song_ffmpeg_fails_on_has_no_shape(tmp_path):
    from piplayer.wave import decode
    bad = tmp_path / "bad.flac"
    bad.write_bytes(b"fLaC" + os.urandom(4000))
    assert decode(str(bad), shutil.which("ffmpeg")) is None
