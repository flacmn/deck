"""Room correction on the deck's audio path (piplayer/room/chain.py), against stand-ins for MPD and CamillaDSP."""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import threading

import numpy as np
import pytest

from piplayer.room import chain
from piplayer.room.chain import ROOM_OUTPUT, Camilla, Chain, ChainError

CARDS = """ 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0
                      vc4-hdmi-0
 1 [DACPro         ]: RPi-DAC-Pro - Raspberry Pi DAC Pro
                      Raspberry Pi DAC Pro
 7 [Loopback       ]: Loopback - Loopback
                      Loopback 1
"""


@pytest.fixture
def cards(tmp_path):
    p = tmp_path / "cards"
    p.write_text(CARDS)
    return str(p)


def test_the_dac_is_found_as_audio_card_sh_finds_it(cards, tmp_path):
    assert chain.dac_card(cards) == "DACPro"
    assert chain.device("auto", cards=cards) == "hw:CARD=DACPro"
    assert chain.device("auto", plug=True, cards=cards) == "plughw:CARD=DACPro"
    assert chain.device("hw:Other") == "hw:Other"                       # set by hand: as it is
    none = tmp_path / "none"
    none.write_text(" 0 [Headphones     ]: bcm2835 - bcm2835 Headphones\n 7 [Loopback       ]: Loopback\n")
    assert chain.dac_card(str(none)) is None
    with pytest.raises(ChainError):
        chain.device("auto", cards=str(none))


def test_hdmi_only_for_testing_on_a_deck_without_a_dac(tmp_path):
    p = tmp_path / "cards"
    p.write_text(" 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0\n 1 [vc4hdmi1       ]: vc4-hdmi - vc4-hdmi-1\n"
                 " 2 [Headphones     ]: bcm2835 - bcm2835 Headphones\n 7 [Loopback       ]: Loopback\n")
    with pytest.raises(ChainError):
        chain.device("auto", cards=str(p))                               # off by default
    assert chain.device("auto", cards=str(p), hdmi=True) == "hdmi:CARD=vc4hdmi0,DEV=0"
    assert chain.device("auto", plug=True, cards=str(p), hdmi=True) == "plug:hdmi:CARD=vc4hdmi0,DEV=0"


def test_the_sweep_follows_mpds_software_volume():
    assert chain.software_volume(100) == 1.0 and chain.software_volume(0) == 0.0
    assert 0.25 < chain.software_volume(80) < 0.5                       # MPD's e^(v/25) curve: 80 % is about -9 dB
    assert chain.software_volume(50) < chain.software_volume(60) < chain.software_volume(80)


# ---- a stand-in CamillaDSP websocket ---------------------------------------------------------------------------------
class FakeCamillaServer:
    """Speaks just enough RFC 6455 to answer CamillaDSP's commands as its websocket.md says."""

    def __init__(self, refuse=()):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.got, self.refuse = [], set(refuse)
        self.state = "Inactive"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                head = b""
                while b"\r\n\r\n" not in head:
                    head += c.recv(1024)
                key = [l.split(b":", 1)[1].strip() for l in head.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
                acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
                c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
                b0, b1 = c.recv(2)
                assert b1 & 0x80                                        # a client masks its frames
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", c.recv(2))[0]
                mask = c.recv(4)
                data = b""
                while len(data) < n:
                    data += c.recv(n - len(data))
                msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
                name = msg if isinstance(msg, str) else next(iter(msg))
                self.got.append(msg)
                out = {"result": "Error" if name in self.refuse else "Ok"}
                if name == "GetState":
                    out["value"] = self.state
                elif name == "Reload" and name not in self.refuse:
                    self.state = "Running"
                elif name == "Stop":
                    self.state = "Inactive"
                reply = json.dumps({name: out}).encode()
                c.sendall(bytes([0x89, 0]) + bytes([0x81, len(reply)]) + reply)    # a ping first, then the answer

    def close(self):
        self.sock.close()


def test_the_websocket_client_talks_to_camilladsp():
    srv = FakeCamillaServer()
    try:
        cam = Camilla(port=srv.port)
        cam.start("/x/camilladsp.yml")
        assert srv.got == [{"SetConfigFilePath": "/x/camilladsp.yml"}, "Reload"]
        assert cam.state() == "Running"
        cam.stop()
        assert cam.state() == "Inactive"
    finally:
        srv.close()
    srv = FakeCamillaServer(refuse={"Reload"})
    try:
        with pytest.raises(ChainError, match="refused Reload"):
            Camilla(port=srv.port).start("/x.yml")
    finally:
        srv.close()


def test_camilladsp_not_running_says_so():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    with pytest.raises(ChainError, match="not answering"):
        Camilla(port=port, timeout=1).state()


# ---- the switch, with MPD and CamillaDSP stood in ----------------------------------------------------------------------
class FakeMpd:
    def __init__(self, volume=80, state="play"):
        self.outs = [{"outputid": "0", "outputname": "DAC Pro", "plugin": "alsa", "outputenabled": "1"},
                     {"outputid": "1", "outputname": ROOM_OUTPUT, "plugin": "alsa", "outputenabled": "0"},
                     {"outputid": "2", "outputname": "scope", "plugin": "fifo", "outputenabled": "1"}]
        self.volume, self.playing = volume, state
        self.log = []

    def enabled(self):
        return {o["outputname"] for o in self.outs if o["outputenabled"] == "1"}

    def outputs(self):
        return [dict(o) for o in self.outs]

    def kinds(self):
        return ["0"], ["1"]

    def enable(self, ids, on=True):
        for o in self.outs:
            if o["outputid"] in ids:
                o["outputenabled"] = "1" if on else "0"
                self.log.append(("on" if on else "off", o["outputname"]))

    def release(self):
        on = [o["outputid"] for o in self.outs if o["outputenabled"] == "1" and o["outputname"] != "scope"]
        self.playing = "pause"
        self.enable(on, False)
        return {"outputs": on, "volume": self.volume}

    def restore(self, held):
        self.enable(held["outputs"])


class FakeCamilla:
    def __init__(self, fail=False):
        self.running, self.fail, self.log = None, fail, []

    def start(self, path):
        if self.fail:
            raise ChainError("refused")
        self.running = path
        self.log.append(("start", path))

    def stop(self):
        self.running = None
        self.log.append(("stop",))


@pytest.fixture
def setup(tmp_path, cards):
    ok = tmp_path / "camilladsp"
    ok.write_text("#!/bin/sh\nexit 0\n")
    ok.chmod(0o755)
    conf = tmp_path / "camilladsp.yml"
    conf.write_text("devices: {}\n")
    mpd, cam, played = FakeMpd(), FakeCamilla(), []

    def aplay(signal, rate, dev):
        played.append((float(np.max(np.abs(signal))), rate, dev, sorted(mpd.enabled()), cam.running))
    ch = Chain({"camilladsp": str(ok), "device": "auto"}, str(tmp_path / "state.json"), mpd=mpd, camilla=cam,
               aplay=aplay, cards=cards)
    return ch, mpd, cam, played, str(conf), tmp_path


def test_on_and_off(setup):
    ch, mpd, cam, _, conf, _ = setup
    assert not ch.saved() and not ch.on
    msg = ch.switch_on(conf, 4)
    assert "on" in msg and "bit-perfect" in msg
    assert mpd.enabled() == {ROOM_OUTPUT, "scope"} and cam.running == conf
    assert mpd.log.index(("off", "DAC Pro")) < mpd.log.index(("on", ROOM_OUTPUT))   # the DAC freed before CamillaDSP
    assert ch.on and ch.saved() and ch.state()["filters"] == 4
    ch.switch_off()
    assert mpd.enabled() == {"DAC Pro", "scope"} and cam.running is None and not ch.on
    assert ch.saved()                                                   # kept, so Home still offers the switch
    ch.toggle()
    assert ch.on and cam.running == conf                                # on again with the saved config
    ch.switch_off()
    ch.forget()
    assert not ch.saved() and not ch.on                                 # removed: Home's switch goes


def test_a_refused_config_is_never_loaded(setup):
    ch, mpd, cam, _, conf, tmp_path = setup
    bad = tmp_path / "bad"
    bad.write_text("#!/bin/sh\necho 'unknown field' >&2\nexit 1\n")
    bad.chmod(0o755)
    ch.cfg["camilladsp"] = str(bad)
    with pytest.raises(ChainError, match="unknown field"):
        ch.switch_on(conf)
    assert mpd.enabled() == {"DAC Pro", "scope"} and cam.running is None and not ch.on


def test_camilladsp_failing_leaves_the_music_on_the_dac(setup):
    ch, mpd, _, _, conf, _ = setup
    ch.camilla = FakeCamilla(fail=True)
    with pytest.raises(ChainError):
        ch.switch_on(conf)
    assert mpd.enabled() == {"DAC Pro", "scope"} and not ch.on


def test_the_sweep_has_the_dac_to_itself(setup):
    ch, mpd, cam, played, conf, _ = setup
    sig = np.full(4800, 0.25)
    ch.play_sweep(sig, 48000)
    peak, rate, dev, enabled, running = played[0]
    assert dev == "plughw:CARD=DACPro" and rate == 48000
    assert enabled == ["scope"] and running is None                     # MPD off the DAC while it plays
    assert peak == pytest.approx(0.25 * chain.software_volume(80))      # no louder than the knob's volume
    assert mpd.playing == "pause" and mpd.enabled() == {"DAC Pro", "scope"}   # paused, path put back
    ch.switch_on(conf)
    ch.play_sweep(sig, 48000)
    assert played[1][3] == ["scope"] and played[1][4] is None           # measured without the correction
    assert mpd.enabled() == {ROOM_OUTPUT, "scope"} and cam.running == conf   # and it's back on after


def test_a_reboot_puts_the_correction_back(setup):
    ch, mpd, cam, _, conf, _ = setup
    ch.switch_on(conf)
    mpd2, cam2 = FakeMpd(), FakeCamilla()                               # after a reboot: MPD on the DAC, CamillaDSP idle
    ch2 = Chain(ch.cfg, ch.state_path, mpd=mpd2, camilla=cam2)
    assert "on" in ch2.restore(wait=0)
    assert mpd2.enabled() == {ROOM_OUTPUT, "scope"} and cam2.running == conf
    ch2.switch_off()
    assert Chain(ch.cfg, ch.state_path, mpd=FakeMpd(), camilla=FakeCamilla()).restore() is None


def test_the_service_switches_through_the_chain(setup):
    from piplayer import config
    from piplayer.room.service import RoomService
    ch, mpd, cam, played, _, tmp_path = setup
    cfg = {**config.DEFAULTS["room"], "pairings": str(tmp_path / "phones.json"),
           "camilladsp_config": str(tmp_path / "out.yml"), "camilladsp_playback": "hw:CARD=DACPro"}
    svc = RoomService(cfg, simulated=True, advertise=False, play=ch.play_sweep, apply=ch.switch_on, off=ch.switch_off)
    svc.session("p", {"positions": 3})
    svc.recording("p", "quiet", svc.sim_recording("p", "quiet"))
    for _ in range(3):
        svc.play("p")
        svc.recording("p", "sweep", svc.sim_recording("p", "sweep"))
    assert len(played) == 3
    r = svc.apply_("p")
    assert r["applied"] and cam.running == r["path"] and ch.state()["filters"] == r["filters"] > 0
    assert 'device: "hw:CARD=DACPro"' in open(r["path"]).read()
    assert not svc.off("p")["applied"] and cam.running is None
    svc2 = RoomService(cfg, simulated=True, advertise=False, apply=ch.switch_on, off=ch.switch_off,
                       state=lambda: {"on": ch.on, "saved": ch.saved()}, forget=ch.forget)
    assert svc2.current("p")["saved"] and svc2.current("p")["result"]                # kept across a restart
    svc.apply_("p")
    assert svc2.remove("p")["saved"] is False and cam.running is None and not ch.saved()
    assert svc2.current("p") == {"saved": False, "on": False, "measured": None, "filters": [], "result": None}


def test_install_and_mpd_conf_carry_the_chain():
    root = os.path.join(os.path.dirname(__file__), "..", "deploy")
    mpd = open(os.path.join(root, "mpd.conf")).read()
    assert f'name            "{ROOM_OUTPUT}"' in mpd and '"hw:Loopback,0"' in mpd and 'enabled         "no"' in mpd
    inst = open(os.path.join(root, "install.sh")).read()
    assert "snd-aloop" in inst and "sha256sum -c" in inst and "camilladsp piplayer-room" in inst
    assert subprocess.run(["sh", "-n", os.path.join(root, "install.sh")]).returncode == 0
    for unit in ("camilladsp.service", "piplayer-room.service"):
        assert "@USER@" in open(os.path.join(root, unit)).read()
    assert "--wait" in open(os.path.join(root, "camilladsp.service")).read()


def test_audio_card_leaves_the_loopback_output_alone(tmp_path):
    root = os.path.join(os.path.dirname(__file__), "..", "deploy")
    conf = tmp_path / "mpd.conf"
    conf.write_text(open(os.path.join(root, "mpd.conf")).read().replace("@AUDIO_NAME@", "DAC Pro")
                    .replace("@AUDIO_DEVICE@", "hw:0").replace("@MIXER_TYPE@", "software").replace("@MIXER_CONTROL@", ""))
    cards = tmp_path / "cards"
    cards.write_text(CARDS)
    subprocess.run(["sh", os.path.join(root, "audio-card.sh"), str(conf)], env={**os.environ, "ASOUND_CARDS": str(cards)},
                   check=True, capture_output=True)
    text = conf.read_text()
    assert '"hw:CARD=DACPro"' in text and '"hw:Loopback,0"' in text


def test_restore_gives_up_on_the_dac(setup):
    ch, _, _, _, conf, _ = setup
    ch.switch_on(conf)
    mpd2 = FakeMpd()
    ch2 = Chain(ch.cfg, ch.state_path, mpd=mpd2, camilla=FakeCamilla(fail=True))
    assert "not restored" in ch2.restore(tries=3, wait=0)
    assert mpd2.enabled() == {"DAC Pro", "scope"} and not ch2.on
