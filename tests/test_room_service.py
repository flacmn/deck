"""The room service over real HTTP on 127.0.0.1, with a simulated room in place of the speaker and the phone."""
import json
import urllib.error
import urllib.request

import numpy as np
import pytest

from piplayer import config
from piplayer.room import wav
from piplayer.room.service import Pairings, RoomService
from piplayer.room.sim import SimRoom


@pytest.fixture
def svc(tmp_path):
    cfg = dict(config.DEFAULTS["room"], pairings=str(tmp_path / "phones.json"),
               camilladsp_config=str(tmp_path / "camilladsp.yml"))
    events = []
    s = RoomService(cfg, simulated=True, advertise=False, host="127.0.0.1", port=0, events=events.append,
                    room=SimRoom(seed=3))
    s.start()
    s.events_seen = events
    yield s
    s.stop()


def call(svc, method, path, body=None, token=None, raw=None, ctype="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{svc.port}{path}", data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = r.read()
            return r.status, (json.loads(out) if r.headers["Content-Type"] == "application/json" else out)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def pair(svc):
    code, out = call(svc, "POST", "/room/pair", {"code": svc.code, "device": "Test phone"})
    assert code == 200
    return out["token"]


def test_pairing_needs_the_right_code(svc):
    first = svc.code
    wrong = "000000" if first != "000000" else "111111"
    code, out = call(svc, "POST", "/room/pair", {"code": wrong, "device": "x"})
    assert code == 401 and "code" in out["detail"]
    assert svc.code == first                                         # one wrong try keeps the code
    token = pair(svc)
    assert token and svc.code != first                               # each code pairs one phone
    assert svc.pairings.device_for(token) == "Test phone"
    assert token not in open(svc.pairings.path).read()               # only a hash is kept
    for _ in range(5):
        call(svc, "POST", "/room/pair", {"code": "x", "device": "x"})
    assert svc.code != first                                         # five wrong tries make a new code
    assert any(e["event"] == "paired" for e in svc.events_seen)


def test_token_required(svc):
    for method, path in [("POST", "/room/session"), ("POST", "/room/play"), ("GET", "/room/result"),
                         ("POST", "/room/apply"), ("POST", "/room/off"), ("GET", "/room/sim/recording")]:
        code, out = call(svc, method, path, {} if method == "POST" else None)
        assert code == 401, path
        code, _ = call(svc, method, path, {} if method == "POST" else None, token="not-a-token")
        assert code == 401, path


def test_steps_in_order(svc):
    token = pair(svc)
    assert call(svc, "POST", "/room/play", {}, token)[0] == 409       # no session yet
    assert call(svc, "POST", "/room/session", {"positions": 12}, token)[0] == 400
    assert call(svc, "POST", "/room/session", {}, token)[0] == 200
    code, out = call(svc, "POST", "/room/play", {}, token)
    assert code == 409 and "quiet" in out["detail"]
    code, out = call(svc, "POST", "/room/recording?kind=quiet", raw=b"nonsense", token=token, ctype="audio/wav")
    assert code == 415
    code, out = call(svc, "POST", "/room/recording?kind=quiet", token=token, ctype="audio/wav",
                     raw=wav.write(svc.sim.quiet(3.0), 44100))
    assert code == 415 and "48000 Hz" in out["detail"]
    assert call(svc, "GET", "/room/result", token=token)[0] == 409


def run_positions(svc, token, n):
    _, quiet = call(svc, "GET", "/room/sim/recording?kind=quiet", token=token)
    code, out = call(svc, "POST", "/room/recording?kind=quiet", raw=quiet, token=token, ctype="audio/wav")
    assert code == 200 and out["noise_db"] < -60
    for k in range(1, n + 1):
        code, out = call(svc, "POST", "/room/play", {}, token)
        assert code == 200 and out == {"position": k, "of": n}
        _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
        code, out = call(svc, "POST", "/room/recording?kind=sweep", raw=rec, token=token, ctype="audio/wav")
        assert code == 200 and out["position"] == k and out["snr_db"] > 40


def test_full_simulated_run(svc, tmp_path):
    token = pair(svc)
    code, sess = call(svc, "POST", "/room/session", {}, token)
    assert code == 200 and sess["positions"] == 5 and sess["rate"] == 48000 and sess["simulated"]
    run_positions(svc, token, 5)
    assert call(svc, "POST", "/room/play", {}, token)[0] == 409       # all five done
    assert len(svc.played) == 5 and all(9 < s < 10 for s in svc.played)   # 0.3 s + 8 s sweep + 1.2 s
    code, r = call(svc, "GET", "/room/result", token=token)
    assert code == 200 and r["complete"] and len(r["filters"]) == len(svc.sim.modes)
    for mode, p in zip(svc.sim.modes, r["filters"]):
        assert abs(p["freq"] - mode.freq) < 0.03 * mode.freq and -12 <= p["gain"] <= -1 and 1 <= p["q"] <= 10
    assert all(f["after"] < f["before"] for f in r["flatness"])
    assert len(r["freqs"]) == len(r["before"]) == len(r["after"]) == len(r["each"][0]["after"])
    assert max(r["cut"]) <= 0 and all(abs(c) <= 1.0 for f, c in zip(r["freqs"], r["cut"]) if f >= 300)
    code, out = call(svc, "POST", "/room/apply", {}, token)
    assert code == 200 and out["applied"] and out["filters"] == len(r["filters"])
    text = open(out["path"]).read()
    assert "type: Peaking" in text and 'device: "hw:Loopback,1"' in text
    assert svc.applied == [out["path"]]
    code, out = call(svc, "POST", "/room/off", {}, token)
    assert code == 200 and out["applied"] is False and svc.applied[-1] is None


def test_too_loud_is_refused_and_the_position_can_be_redone(svc):
    token = pair(svc)
    call(svc, "POST", "/room/session", {"positions": 3}, token)
    quiet = wav.write(svc.sim.quiet(3.0, noise=-20), 48000)
    call(svc, "POST", "/room/recording?kind=quiet", raw=quiet, token=token, ctype="audio/wav")
    call(svc, "POST", "/room/play", {}, token)
    loud = wav.write(svc.sim.record(svc.sweep().signal, 0, noise=-20), 48000)
    code, out = call(svc, "POST", "/room/recording?kind=sweep", raw=loud, token=token, ctype="audio/wav")
    assert code == 422 and "too loud" in out["detail"]
    code, out = call(svc, "POST", "/room/play", {}, token)
    assert code == 200 and out["position"] == 1                     # the same position again


def test_sessions_are_per_phone(svc):
    a = pair(svc)
    code, out = call(svc, "POST", "/room/pair", {"code": svc.code, "device": "Second phone"})
    b = out["token"]
    call(svc, "POST", "/room/session", {"positions": 3}, a)
    call(svc, "POST", "/room/session", {"positions": 4}, b)
    assert svc.status()["sessions"] == {"Test phone": {"measured": 0, "of": 3},
                                        "Second phone": {"measured": 0, "of": 4}}


def test_pairings_keep_the_player_id(tmp_path):
    p = Pairings(str(tmp_path / "phones.json"))
    pid = p.player_id()
    assert Pairings(str(tmp_path / "phones.json")).player_id() == pid
    t = p.add("Phone")
    p.add("Phone")                                                   # pairing again replaces it
    assert p.device_for(t) is None and len(p.phones()) == 1


def test_the_room_report_comes_with_the_result(svc):
    token = pair(svc)
    room = {"length": 4.08, "width": 3.2, "height": 2.5}
    assert call(svc, "POST", "/room/session", {"room": {"length": "big"}}, token)[0] == 400
    assert call(svc, "POST", "/room/session", {"room": room, "positions": 3}, token)[0] == 200
    assert call(svc, "GET", "/room/report", token=token)[0] == 409          # nothing measured yet
    run_positions(svc, token, 3)
    code, r = call(svc, "GET", "/room/result", token=token)
    assert code == 200 and set(r["report"]) >= {"character", "decay", "echoes", "dips", "sizes", "tips", "modes"}
    code, rep = call(svc, "GET", "/room/report", token=token)
    assert code == 200 and rep == r["report"] and rep["room"] == room
    assert any(m["mode"] and m["mode"]["dimension"] == "length" for m in rep["modes"]["matched"])


def test_session_keeps_which_phone_measured(svc):
    token = pair(svc)
    phone = {"model": "Google Pixel 8", "source": "unprocessed", "ignored": "x"}
    assert call(svc, "POST", "/room/session", {"positions": 3, "phone": phone}, token)[0] == 200
    run_positions(svc, token, 3)
    code, r = call(svc, "GET", "/room/result", token=token)
    assert code == 200 and r["phone"] == {"model": "Google Pixel 8", "source": "unprocessed"}


def test_the_applied_correction_is_kept_and_can_be_removed(svc):
    token = pair(svc)
    code, cur = call(svc, "GET", "/room/current", token=token)
    assert code == 200 and cur["saved"] is False and cur["result"] is None
    call(svc, "POST", "/room/session", {}, token)
    run_positions(svc, token, 5)
    code, r = call(svc, "GET", "/room/result", token=token)
    call(svc, "POST", "/room/apply", {}, token)
    svc.sessions.clear()                                              # a restart: only what's on disk is left
    code, cur = call(svc, "GET", "/room/current", token=token)
    assert code == 200 and cur["saved"] and cur["on"] and cur["measured"]
    assert cur["filters"] == r["filters"] and cur["result"]["after"] == r["after"]
    call(svc, "POST", "/room/off", {}, token)
    assert call(svc, "GET", "/room/current", token=token)[1]["on"] is False      # off, still kept
    code, out = call(svc, "POST", "/room/on", {}, token)
    assert code == 200 and out["applied"] and call(svc, "GET", "/room/current", token=token)[1]["on"]
    code, out = call(svc, "POST", "/room/remove", {}, token)
    assert code == 200 and out["saved"] is False and "removed" in out["message"]
    cur = call(svc, "GET", "/room/current", token=token)[1]
    assert cur["saved"] is False and cur["result"] is None
    assert call(svc, "POST", "/room/on", {}, token)[0] == 409                    # nothing left to switch on


def test_a_correction_from_before_shows_its_cuts(svc):
    import os
    token = pair(svc)
    from piplayer.room import camilla
    from piplayer.room.fit import Peaking
    camilla.write_config(svc.cfg["camilladsp_config"], [Peaking(93.29, -7.49, 10.0), Peaking(135.91, -12.0, 3.131)])
    svc._sim.update(on=True, saved=True)
    assert not os.path.exists(svc.kept_path)
    cur = call(svc, "GET", "/room/current", token=token)[1]
    assert cur["saved"] and cur["result"] is None
    assert cur["filters"] == [{"freq": 93.29, "gain": -7.49, "q": 10.0}, {"freq": 135.91, "gain": -12.0, "q": 3.131}]


def _post_wav(svc, token, kind, x):
    return call(svc, "POST", f"/room/recording?kind={kind}", raw=wav.write(x, 48000), token=token, ctype="audio/wav")


def _quiet(svc, token, noise=None):
    code, out = _post_wav(svc, token, "quiet", svc.sim.quiet(3.0, noise=noise))
    assert code == 200


def test_the_level_check_says_up_down_or_good(svc):
    token = pair(svc)
    code, sess = call(svc, "POST", "/room/session", {"positions": 3}, token)
    assert code == 200 and 3 < sess["level_seconds"] < 4
    _quiet(svc, token)
    code, out = call(svc, "POST", "/room/play?kind=level", {}, token)
    assert code == 200 and out == {"kind": "level"} and 3 < svc.played[-1] < 4
    code, out = call(svc, "POST", "/room/recording?kind=sweep", raw=wav.write(svc.sim.quiet(4), 48000), token=token,
                     ctype="audio/wav")
    assert code == 409                                                # a level recording isn't a position
    _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
    code, out = call(svc, "POST", "/room/recording?kind=level", raw=rec, token=token, ctype="audio/wav")
    assert code == 200 and out["verdict"] == "good" and out["snr_db"] > 25 and out["peak_db"] < -1
    short = svc.short_sweep().signal
    call(svc, "POST", "/room/play?kind=level", {}, token)             # a quiet speaker: the room's noise near it
    code, out = _post_wav(svc, token, "level", svc.sim.record(short * 0.001, 0))
    assert code == 200 and out["verdict"] == "up" and "Turn the Deck up" in out["message"]
    call(svc, "POST", "/room/play?kind=level", {}, token)             # the microphone overloaded
    code, out = _post_wav(svc, token, "level", np.clip(svc.sim.record(short * 40, 0), -1, 1))
    assert code == 200 and out["verdict"] == "down"
    assert call(svc, "GET", "/room/result", token=token)[0] == 409    # nothing measured by the level check


def test_the_first_spot_is_measured_twice_when_asked(svc):
    token = pair(svc)
    code, sess = call(svc, "POST", "/room/session", {"positions": 3, "repeat": True}, token)
    assert sess["repeat"] is True
    _quiet(svc, token)
    seen = []
    for _ in range(4):
        code, out = call(svc, "POST", "/room/play", {}, token)
        seen.append(out)
        _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
        code, got = call(svc, "POST", "/room/recording?kind=sweep", raw=rec, token=token, ctype="audio/wav")
        assert code == 200
        if out.get("repeat"):
            assert got["repeat"]["ok"] and got["repeat"]["diff_db"] <= 1.5 and got["position"] == 1
    assert [o["position"] for o in seen] == [1, 1, 2, 3] and seen[1]["repeat"] and "repeat" not in seen[2]
    assert len(svc.sessions["Test phone"].measured) == 3


def test_a_shaky_first_spot_is_measured_again(svc):
    token = pair(svc)
    call(svc, "POST", "/room/session", {"positions": 3, "repeat": True}, token)
    _quiet(svc, token)
    call(svc, "POST", "/room/play", {}, token)
    _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
    call(svc, "POST", "/room/recording?kind=sweep", raw=rec, token=token, ctype="audio/wav")
    code, out = call(svc, "POST", "/room/play", {}, token)
    assert out["repeat"]
    moved = svc.sim.record(svc.sweep().signal, 3)                     # held somewhere else the second time
    code, out = _post_wav(svc, token, "sweep", moved)
    assert code == 422 and "Hold the phone still" in out["detail"]
    code, out = call(svc, "POST", "/room/play", {}, token)
    assert code == 200 and out == {"position": 1, "of": 3}           # the first spot again, from the start


def test_the_after_sweep_is_measured_through_the_cuts(svc):
    token = pair(svc)
    call(svc, "POST", "/room/session", {"positions": 5}, token)
    assert call(svc, "POST", "/room/play?kind=after", {}, token)[0] == 409     # no quiet yet
    run_positions(svc, token, 5)
    code, r = call(svc, "GET", "/room/result", token=token)
    assert r["measured_after"] is None
    code, out = call(svc, "POST", "/room/play?kind=after", {}, token)
    assert code == 200 and out["kind"] == "after" and out["filters"] == len(r["filters"])
    _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
    code, out = call(svc, "POST", "/room/recording?kind=after", raw=rec, token=token, ctype="audio/wav")
    assert code == 200 and out["flatness"]["after"] < out["flatness"]["before"] - 1
    code, r = call(svc, "GET", "/room/result", token=token)
    ma = r["measured_after"]
    assert ma and len(ma["before"]) == len(ma["after"]) == len(r["freqs"])
    # at each cut, the seat measured with the cuts is lower than before, by about the cut
    for p in r["filters"]:
        i = min(range(len(r["freqs"])), key=lambda k: abs(r["freqs"][k] - p["freq"]))
        assert ma["after"][i] < ma["before"][i] - 0.5 * abs(p["gain"]) + 1
    above = [abs(a - b) for f, a, b in zip(r["freqs"], ma["after"], ma["before"]) if 400 <= f <= 2000]
    assert max(above) < 1.5                                          # nothing else moves


def test_the_low_limit_follows_what_the_phone_hears(svc):
    from piplayer.room.fit import LOW_FLOOR
    token = pair(svc)
    call(svc, "POST", "/room/session", {"positions": 3}, token)
    run_positions(svc, token, 3)
    r = call(svc, "GET", "/room/result", token=token)[1]
    assert r["low_hz"] == LOW_FLOOR                                  # this simulated phone hears down to 20 Hz
    # a phone deaf below about 60 Hz: the same recordings high-passed hard
    svc.sessions.clear()
    call(svc, "POST", "/room/session", {"positions": 3}, token)
    _quiet(svc, token)
    for k in range(3):
        call(svc, "POST", "/room/play", {}, token)
        _, rec = call(svc, "GET", "/room/sim/recording?kind=sweep", token=token)
        x = wav.read_mono(rec, 48000)
        X = np.fft.rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / 48000)
        X *= 1 / (1 + (70 / np.maximum(f, 1e-3)) ** 8)              # -24 dB at 50 Hz, -13 dB at 60
        code, _ = _post_wav(svc, token, "sweep", np.fft.irfft(X, len(x)))
        assert code == 200
    r = call(svc, "GET", "/room/result", token=token)[1]
    assert 40 <= r["low_hz"] <= 80
    assert all(p["freq"] >= r["low_hz"] for p in r["filters"])        # the 42 Hz mode is left alone


def test_the_blind_ab_keeps_the_cuts_only_when_picked(svc):
    token = pair(svc)
    assert call(svc, "POST", "/room/ab/start", {}, token)[0] == 409   # nothing applied yet
    call(svc, "POST", "/room/session", {"positions": 3}, token)
    run_positions(svc, token, 3)
    call(svc, "POST", "/room/apply", {}, token)
    assert call(svc, "POST", "/room/ab/play", {"side": "A"}, token)[0] == 409
    for want in (True, False):
        code, out = call(svc, "POST", "/room/ab/start", {}, token)
        assert code == 200 and out == {"sides": ["A", "B"]}
        corrected = svc.ab["Test phone"]
        other = "B" if corrected == "A" else "A"
        assert call(svc, "POST", "/room/ab/play", {"side": "C"}, token)[0] == 400
        code, out = call(svc, "POST", "/room/ab/play", {"side": corrected}, token)
        assert code == 200 and out == {"side": corrected} and svc._sim["on"]
        call(svc, "POST", "/room/ab/play", {"side": other}, token)
        assert not svc._sim["on"]
        code, out = call(svc, "POST", "/room/ab/pick", {"side": corrected if want else other}, token)
        assert code == 200 and out["kept"] is want and out["corrected"] == corrected
        assert svc._sim["on"] is want and svc._sim["saved"]
        assert "Test phone" not in svc.ab
