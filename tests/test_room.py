"""Room tuning's maths, on simulated rooms: modes at known frequencies and heights, a speaker roll-off, noise, an
unknown recording start, the phone's clock 50-100 ppm off the Pi's, and the speaker's harmonic distortion."""
import numpy as np
import pytest

from piplayer.room import camilla, wav
from piplayer.room.fit import ABOVE_LIMIT, GAIN, Q, Peaking, cascade_db, fit, flatness
from piplayer.room.measure import (BAND, GRID, MAX_LEVEL_DB, TooNoisy, analyse, deconvolve, find_peak, noise_db,
                                   power_average, smooth, spectrum, sweep)
from piplayer.room.sim import Mode, SimRoom

SW = sweep()


def measure(room: SimRoom, noise=None):
    q = room.quiet(noise=noise)
    return [analyse(room.record(SW.signal, p, noise=noise), SW, q) for p in range(room.positions)]


@pytest.fixture(scope="module")
def run():
    room = SimRoom(only_at={2: Mode(88.0, 9.0, 8.0)})          # a peak at one position only: not to be cut
    ms = measure(room)
    return room, ms, fit([m.decide for m in ms])


def test_sweep_is_capped_and_faded():
    s = sweep(seconds=2, level=0)
    assert np.abs(s.signal).max() <= 10 ** (MAX_LEVEL_DB / 20) + 1e-9
    assert abs(s.signal[0]) < 1e-6 and abs(s.signal[-1]) < 1e-6
    assert abs(s.harmonic_lead(2) - 2 / np.log(1000) * np.log(2)) < 1e-12


def test_sweep_deconvolves_to_an_impulse():
    h = deconvolve(np.concatenate([np.zeros(1000), SW.signal, np.zeros(48000)]), SW)
    peak = find_peak(h)
    assert peak == 1000 + len(SW.inverse) - 1
    assert abs(abs(h[peak]) - 1) < 0.2                             # the inverse is scaled to unit gain
    others = np.abs(np.delete(h[peak - 4800:peak + 4800], range(4800 - 50, 4800 + 50)))
    assert others.max() < 0.02 * abs(h[peak])


def test_smoothing_keeps_a_flat_level():
    p = np.full(2 ** 16 + 1, 4.0)
    for frac in (6, 12):
        db = smooth(p, 48000, frac)
        assert np.allclose(db, 10 * np.log10(4.0), atol=1e-6)
    assert np.allclose(power_average([[0.0, 10.0], [0.0, 10.0]]), [0.0, 10.0])
    assert abs(power_average([[0.0], [-100.0]])[0] - 10 * np.log10(0.5)) < 1e-6


def test_impulse_found_whatever_the_start_and_clock(run):
    room = SimRoom(seed=7, drift_ppm=(100.0, 100.0), lead=(0.9, 0.9))
    m = analyse(room.record(SW.signal, 0), SW)
    assert abs(m.start - (room.last_lead + 0.002 * 48000)) < 48        # within a millisecond
    assert abs(room.last_drift) == pytest.approx(100e-6)
    exact = SimRoom(seed=7, drift_ppm=(0.0, 0.0), lead=(0.1, 0.1))
    m0 = analyse(exact.record(SW.signal, 0), SW)
    d = np.abs(m.decide - m0.decide)
    assert d[(GRID >= 25) & (GRID <= 300)].max() < 0.15               # 100 ppm changes nothing that matters
    assert d[(GRID >= 20) & (GRID < 25)].max() < 0.75                 # except a little at the sweep's very edge


def test_harmonic_distortion_is_cut_away():
    clean = analyse(SimRoom(distortion=0.0).record(SW.signal, 1), SW)
    dirty = analyse(SimRoom(distortion=0.1).record(SW.signal, 1), SW)  # 10 % 2nd harmonic, 5 % 3rd
    sel = (GRID >= 20) & (GRID <= 2000)
    assert np.abs(clean.decide - dirty.decide)[sel].max() < 0.3


def test_measured_matches_the_room(run):
    room, ms, _ = run
    sel = (GRID >= 25) & (GRID <= 2000)
    for p, m in enumerate(ms):
        true = smooth(np.abs(room.response(p, np.fft.rfftfreq(2 ** 17, 1 / 48000))) ** 2, 48000, 12)
        d = (m.decide - true)[sel]
        assert np.abs(d - d.mean()).max() < 1.0


def modes_found(room, result):
    assert len(result.filters) == len(room.modes)
    for mode, p in zip(room.modes, result.filters):
        assert abs(p.freq - mode.freq) < 0.03 * mode.freq                 # within 3 % (1.3 Hz at 42 Hz)
        assert abs(-p.gain - mode.gain) < 3.0


def test_modes_found(run):
    room, _, result = run
    modes_found(room, result)
    assert not any(80 < p.freq < 96 for p in result.filters)          # the one-position peak is left alone
    assert any("89 Hz shows at only 1 of 5" in n for n in result.notes)


@pytest.mark.parametrize("seed", [2, 3, 4])
def test_modes_found_in_other_rooms(seed):
    room = SimRoom(seed=seed, positions=7, drift_ppm=(-100.0, -50.0))
    modes_found(room, fit([m.decide for m in measure(room)]))


def test_cuts_only_and_in_bounds(run):
    for p in run[2].filters:
        assert GAIN[0] <= p.gain <= GAIN[1] < 0 and Q[0] <= p.q <= Q[1] and BAND[0] <= p.freq <= BAND[1]
    f = np.geomspace(10, 24000, 2000)
    assert cascade_db(run[2].filters, f).max() <= 1e-9                # never a boost, anywhere


def test_every_position_flatter(run):
    room, ms, result = run
    for p, m in enumerate(ms):
        assert result.after[p] < result.before[p]
        assert flatness(m.decide + cascade_db(result.filters, GRID)) == pytest.approx(result.after[p])
        true = room.response_db(p, GRID)                              # and in the room itself, not only as measured
        assert flatness(true + cascade_db(result.filters, GRID)) < flatness(true)


def test_nothing_above_300_hz_is_touched(run):
    f = np.geomspace(300, 20000, 2000)
    assert np.abs(cascade_db(run[2].filters, f)).max() <= ABOVE_LIMIT
    f = np.geomspace(600, 20000, 2000)
    assert np.abs(cascade_db(run[2].filters, f)).max() < 0.25


def test_flat_room_gets_nothing():
    room = SimRoom(modes=[], spread=0.0)
    assert fit([m.decide for m in measure(room)]).filters == []


def test_a_cut_that_hurts_a_position_is_shrunk():
    # positions measured with the peak at 60 Hz everywhere but one, where there is a dip instead
    f = GRID
    bump = Peaking(60.0, 9.0, 4.0).db(f)
    curves = [bump, bump, bump, -bump]
    result = fit(curves)
    for c, b, a in zip(curves, result.before, result.after):
        assert a <= b + 1e-3
    assert result.notes                                               # and it says what it did


def test_too_noisy_is_refused():
    room = SimRoom()
    q = room.quiet(noise=-20)
    with pytest.raises(TooNoisy, match="too loud"):
        analyse(room.record(SW.signal, 0, noise=-20), SW, q)
    assert noise_db(q) > noise_db(room.quiet()) + 40
    assert analyse(room.record(SW.signal, 0), SW, room.quiet()).snr > 40


def test_spectrum_length():
    assert len(spectrum(np.ones(10), 48000)) == 2 ** 16 + 1


def test_wav_round_trip():
    x = 0.5 * np.sin(np.arange(4800) / 10)
    for bits, tol in ((16, 1e-4), (24, 1e-6)):
        r, y = wav.read(wav.write(x, 48000, bits))
        assert r == 48000 and y.shape == (4800, 1) and np.abs(y[:, 0] - x).max() < tol
    with pytest.raises(wav.WavError, match="48000 Hz"):
        wav.read_mono(wav.write(x, 44100), 48000)
    with pytest.raises(wav.WavError):
        wav.read_mono(b"not a wav", 48000)


# ---- the CamillaDSP config

def yaml_subset(text: str):
    """Reads the YAML the config writer makes: block mappings and lists, flow lists of numbers, {} and [],
    quoted strings, numbers, true/false, # comments."""
    lines = []
    for raw in text.splitlines():
        s = raw.split(" #")[0].rstrip() if '"' not in raw else raw.rstrip()
        if s.strip() and not s.strip().startswith("#"):
            lines.append((len(s) - len(s.lstrip()), s.strip()))

    def scalar(v: str):
        if v.startswith('"'):
            assert v.endswith('"'), v
            return v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if v in ("true", "false"):
            return v == "true"
        if v == "{}":
            return {}
        if v.startswith("["):
            inner = v[1:-1].strip()
            return [scalar(x.strip()) for x in inner.split(",")] if inner else []
        try:
            return int(v)
        except ValueError:
            pass
        try:
            return float(v)
        except ValueError:
            return v

    def block(i: int, indent: int):
        if lines[i][1].startswith("- "):
            out = []
            while i < len(lines) and lines[i][0] == indent and lines[i][1].startswith("- "):
                item = lines[i][1][2:]
                if ":" in item and not item.startswith('"'):
                    lines[i] = (indent + 2, item)                     # "- key: v" opens a mapping
                    val, i = block(i, indent + 2)
                else:
                    val, i = scalar(item), i + 1
                out.append(val)
            return out, i
        out = {}
        while i < len(lines) and lines[i][0] == indent:
            key, _, v = lines[i][1].partition(":")
            v = v.strip()
            if v:
                out[key] = scalar(v)
                i += 1
            else:
                val, i = block(i + 1, lines[i + 1][0])
                out[key] = val
        assert i == len(lines) or lines[i][0] < indent, lines[i]
        return out, i

    doc, end = block(0, 0)
    assert end == len(lines)
    return doc


def test_camilladsp_config(run, tmp_path):
    filters = run[2].filters
    text = camilla.config_yaml(filters, playback="hw:sndrpihifiberry", samplerate=44100, version=3)
    docs = [yaml_subset(text)]
    try:
        import yaml
        docs.append(yaml.safe_load(text))
    except ImportError:
        pass
    for d in docs:
        dev = d["devices"]
        assert dev["samplerate"] == 44100 and dev["enable_rate_adjust"] is True
        assert dev["capture"] == {"type": "Alsa", "channels": 2, "device": "hw:Loopback,1", "format": "S32LE"}
        assert dev["playback"]["device"] == "hw:sndrpihifiberry"
        assert len(d["filters"]) == len(filters)
        for i, p in enumerate(filters, 1):
            par = d["filters"][f"room_{i}"]["parameters"]
            assert d["filters"][f"room_{i}"]["type"] == "Biquad" and par["type"] == "Peaking"
            assert par["freq"] == pytest.approx(p.freq, abs=0.01) and par["gain"] == pytest.approx(p.gain, abs=0.01)
            assert par["q"] == pytest.approx(p.q, abs=0.001)
        assert d["pipeline"] == [{"type": "Filter", "channels": [0, 1],
                                  "names": [f"room_{i}" for i in range(1, len(filters) + 1)]}]
    v2 = yaml_subset(camilla.config_yaml(filters, version=2))
    assert [s["channel"] for s in v2["pipeline"]] == [0, 1]
    assert yaml_subset(camilla.config_yaml(filters, version=4))["devices"]["playback"]["format"] == "S32_LE"
    empty = yaml_subset(camilla.config_yaml([]))
    assert empty["filters"] == {} and empty["pipeline"] == []
    with pytest.raises(ValueError):
        camilla.config_yaml([Peaking(50.0, 3.0, 2.0)])                  # never a boost
    path = camilla.write_config(str(tmp_path / "dsp" / "camilladsp.yml"), filters)
    assert open(path).read() == camilla.config_yaml(filters)
