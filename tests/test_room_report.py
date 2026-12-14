"""The room report (report.py), on simulated rooms with a known decay time, a known echo, modes at known frequencies,
and on pure decaying noise: what the same sweeps say about the room besides its bass peaks."""
import numpy as np
import pytest

from piplayer.room import report
from piplayer.room.fit import fit
from piplayer.room.measure import RATE, analyse, sweep
from piplayer.room.sim import DEFAULT_MODES, Mode, SimRoom

SW = sweep()
MID = (500, 1000, 2000, 4000)


def measure(room: SimRoom):
    q = room.quiet()
    return [analyse(room.record(SW.signal, p), SW, q) for p in range(room.positions)]


@pytest.fixture(scope="module")
def lively():
    room = SimRoom(rt60=(0.7, 0.4), reflection=(0.35, 0.006), seed=1)
    ms = measure(room)
    f = fit([m.decide for m in ms])
    return room, ms, f, report.room_report(ms, f, room={"length": 4.08, "width": 3.2, "height": 2.5})


@pytest.mark.parametrize("rt", [0.4, 0.7, 1.0])
def test_decay_of_pure_decaying_noise(rt):
    # the median of five, as the report takes over five positions: one noise sample holds only a few cycles of
    # decay in the low bands, so a single estimate wanders by 10-20 %
    t = np.arange(int(1.5 * RATE)) / RATE
    xs = [np.random.default_rng(s).standard_normal(len(t)) * np.exp(-np.log(1000) * t / rt) for s in range(5)]
    for fc in report.BANDS:
        ds = [report.decay_time(x, RATE, fc) for x in xs]
        assert all(d is not None and d["method"] == "T20" for d in ds)
        med = float(np.median([d["rt60"] for d in ds]))
        assert abs(med - rt) <= (0.15 if fc <= 250 else 0.08) * rt, (fc, med)


def test_band_filter_does_not_wrap_energy_round_to_the_end():
    x = np.zeros(RATE)
    x[100] = 1.0
    y = report.bandpass(x, RATE, 88, 177)
    assert np.abs(y[-RATE // 10:]).max() < 1e-4 * np.abs(y).max()


def test_decay_of_a_simulated_room(lively):
    _, _, _, r = lively
    bands = {b["band"]: b["rt60"] for b in r["decay"]}
    for fc in MID:
        assert abs(bands[fc] - 0.4) <= 0.06, (fc, bands[fc])
    assert bands[125] > 1.3 * bands[1000]                         # the bass lingers
    assert r["character"]["word"] == "balanced" and abs(r["character"]["rt60"] - 0.4) < 0.05
    assert any(t["kind"] == "bass-lingers" for t in r["tips"])


def test_echo_found_at_its_delay_and_level(lively):
    _, ms, _, r = lively
    shared = r["echoes"]["shared"]
    assert len(shared) == 1
    e = shared[0]
    assert abs(e["delay_ms"] - 6.0) <= 0.1 and abs(e["extra_m"] - 0.006 * report.C) <= 0.04
    assert abs(e["level_db"] - 20 * np.log10(0.35)) <= 1.5 and e["positions"] == len(ms)
    assert any(t["kind"] == "echo" and "6.0 ms" in t["text"] for t in r["tips"])


def test_random_echoes_are_not_shared():
    room = SimRoom(seed=4)                                      # each position its own reflection, 4-9 ms
    ms = measure(room)
    per = [report.echoes(m.long, RATE, int(0.002 * RATE)) for m in ms]
    for k, es in enumerate(per):                                # but each position's own is found
        g, d = room._refl[k]
        assert any(abs(e["delay_ms"] - d * 1000) <= 0.1 for e in es), (k, d, es)
    assert report.shared_echoes(per) == []


def test_size_from_the_bass_peaks(lively):
    _, _, _, r = lively
    best = r["sizes"][0]
    assert abs(best["metres"] - report.C / (2 * DEFAULT_MODES[0].freq)) <= 0.05 * best["metres"]
    assert best["supported_by"], "165 Hz is about four times 42 Hz"
    matched = {m["hz"]: m["mode"] for m in r["modes"]["matched"]}
    near42 = next(v for k, v in matched.items() if abs(k - 42) < 2)
    assert near42 and near42["dimension"] == "length" and near42["order"] == 1


def test_predicted_modes():
    modes = report.predicted_modes({"length": 5.0, "width": 0, "height": 2.4}, top=150)
    assert [m["hz"] for m in modes if m["dimension"] == "length"] == [34.3, 68.6, 102.9, 137.2]
    assert [m["hz"] for m in modes if m["dimension"] == "height"] == [71.5, 142.9]


def test_a_deep_dip_at_every_position_is_reported():
    room = SimRoom(modes=list(DEFAULT_MODES) + [Mode(85.0, -16.0, 4.0)], seed=2)
    ms = measure(room)
    r = report.room_report(ms, fit([m.decide for m in ms]))
    assert any(abs(d["hz"] - 85) < 6 and d["depth_db"] >= 10 for d in r["dips"]), r["dips"]
    assert any(t["kind"] == "dip" for t in r["tips"])


def test_without_reverb_or_echoes_nothing_is_made_up():
    room = SimRoom(seed=5, reflection=(0.0, 0.006))
    ms = measure(room)
    r = report.room_report(ms, fit([m.decide for m in ms]))
    assert r["echoes"]["shared"] == [] and not any(t["kind"] == "echo" for t in r["tips"])
    assert "room" not in r and "modes" not in r


def test_character_words():
    def bands(rt):
        return [{"band": 500, "rt60": rt}, {"band": 1000, "rt60": rt}]
    assert report.character(bands(0.2))["word"] == "dry"
    assert report.character(bands(0.45))["word"] == "balanced"
    assert report.character(bands(0.9))["word"] == "lively"
    assert report.character([])["word"] == ""
