import os
import subprocess

DEPLOY = os.path.join(os.path.dirname(__file__), "..", "deploy")
CONFIG = "# Raspberry Pi config\ndtparam=audio=on\ncamera_auto_detect=1\n\n[cm4]\notg_mode=1\n\n[all]\n"


def audio(tmp_path, model, pi="Raspberry Pi 4 Model B Rev 1.5"):
    (tmp_path / "model").write_text(pi + "\0")
    env = {**os.environ, "SUDO": "", "BOOT_CONFIG": str(tmp_path / "config.txt"), "MPD_CONF": str(tmp_path / "mpd.conf"),
           "PI_MODEL_FILE": str(tmp_path / "model")}
    r = subprocess.run(["sh", os.path.join(DEPLOY, "audio.sh"), model], env=env, capture_output=True, text=True)
    return r, (tmp_path / "config.txt").read_text(), (tmp_path / "mpd.conf").read_text() if r.returncode == 0 else ""


def test_hifiberry_then_jack(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    r, boot, mpd = audio(tmp_path, "hifiberry")
    assert r.returncode == 0
    assert "dtparam=audio=off" in boot and boot.endswith("[all]\ndtoverlay=hifiberry-dacplus\n# piplayer audio end\n")
    assert 'device          "hw:sndrpihifiberry"' in mpd and 'mixer_control   "Digital"' in mpd and "@" not in mpd
    _, boot, _ = audio(tmp_path, "hifiberry")
    assert boot.count("dtoverlay=hifiberry") == 1                       # running it again replaces its own lines
    r, boot, mpd = audio(tmp_path, "jack")
    assert boot == CONFIG                                               # back to how the Pi came
    assert 'device          "hw:Headphones"' in mpd and 'mixer_control   "Digital"' not in mpd and "@" not in mpd


def test_dac_zero_on_a_zero(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    r, boot, mpd = audio(tmp_path, "dac-zero", pi="Raspberry Pi Zero 2 W Rev 1.0")
    assert r.returncode == 0 and r.stderr == ""
    assert "dtparam=audio=off" in boot and "dtoverlay=hifiberry-dac\n" in boot
    assert 'device          "hw:sndrpihifiberry"' in mpd and 'mixer_type      "software"' in mpd
    assert 'mixer_control   "Digital"' not in mpd


def test_jack_on_a_zero_warns(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    r, _, _ = audio(tmp_path, "jack", pi="Raspberry Pi Zero 2 W Rev 1.0")
    assert r.returncode == 0 and "has no 3.5 mm jack" in r.stderr


def test_jack_on_a_pi_5_warns(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    r, _, _ = audio(tmp_path, "jack", pi="Raspberry Pi 5 Model B Rev 1.0")
    assert r.returncode == 0 and "has no 3.5 mm jack" in r.stderr


def test_unknown_model(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    assert audio(tmp_path, "usb")[0].returncode == 2


def test_dac_pro(tmp_path):
    (tmp_path / "config.txt").write_text(CONFIG)
    dropin = tmp_path / "dropin" / "piplayer-card.conf"
    env_extra = {"MPD_DROPIN": str(dropin)}
    old = dict(os.environ)
    os.environ.update(env_extra)
    try:
        r, boot, mpd = audio(tmp_path, "rpi-dacpro")
    finally:
        os.environ.clear(); os.environ.update(old)
    assert r.returncode == 0, r.stderr
    assert "dtparam=audio=off" in boot and "dtoverlay=rpi-dacpro\n" in boot
    assert 'name            "DAC Pro"' in mpd and 'mixer_type      "software"' in mpd
    assert "deploy/audio-card.sh " + str(tmp_path / "mpd.conf") in dropin.read_text()

    # at MPD's start: the board's card, whatever ALSA calls it, not HDMI or the jack
    cards = tmp_path / "cards"
    cards.write_text(" 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0\n                      vc4-hdmi-0\n"
                     " 1 [Headphones     ]: bcm2835_headpho - bcm2835 Headphones\n"
                     " 2 [DACPro         ]: RPi-DAC-Pro - Raspberry Pi DAC Pro\n")
    run = lambda: subprocess.run(["sh", os.path.join(DEPLOY, "audio-card.sh"), str(tmp_path / "mpd.conf")],
                                 env={**os.environ, "ASOUND_CARDS": str(cards)}, capture_output=True, text=True)
    assert run().returncode == 0
    mpd = (tmp_path / "mpd.conf").read_text()
    assert 'device          "hw:CARD=DACPro"' in mpd and '"/tmp/mpd.fifo"' in mpd
    assert run().stdout == ""                                           # nothing to change the second time
    cards.write_text(" 0 [vc4hdmi0       ]: vc4-hdmi - vc4-hdmi-0\n")      # the board not seen: left alone
    assert run().returncode == 0 and 'hw:CARD=DACPro' in (tmp_path / "mpd.conf").read_text()

    # switching to another model takes the drop-in away
    os.environ.update(env_extra)
    try:
        audio(tmp_path, "hifiberry")
    finally:
        os.environ.clear(); os.environ.update(old)
    assert not dropin.exists()
