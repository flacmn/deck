"""The first start of a card written by flacmn desktop (deploy/firstrun.sh, deploy/deck-setup.sh; docs/sd-card.md),
run against a folder standing in for the Pi's root, with the commands that need a real Pi stubbed."""

import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import make_bundle  # noqa: E402

CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=1234-02 rootfstype=ext4 fsck.repair=yes rootwait"
FIRSTRUN = " systemd.run=/boot/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target"


def q(value: str) -> str:
    """As flacmn desktop quotes a value in flacmn.env (libmn/deck/card.py, env_file)."""
    return "'" + value.replace("'", "'\\''") + "'"


def card(tmp_path, **values) -> Path:
    root = tmp_path / "root"
    boot = root / "boot" / "firmware"
    boot.mkdir(parents=True)
    for d in ("etc/NetworkManager", "var/lib/systemd/rfkill", "home"):
        (root / d).mkdir(parents=True)
    (root / "etc" / "hostname").write_text("raspberrypi\n")
    (root / "etc" / "hosts").write_text("127.0.0.1\tlocalhost\n127.0.1.1\traspberrypi\n")
    (root / "etc" / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
    (root / "etc" / "group").write_text("sudo:x:27:\naudio:x:29:\nvideo:x:44:\n")
    (root / "var/lib/systemd/rfkill/platform-1001:wlan").write_text("1\n")
    (boot / "cmdline.txt").write_text(CMDLINE + " cfg80211.ieee80211_regdom=GB" + FIRSTRUN + "\n")
    make_bundle.build(boot / "flacmn.tgz")
    (boot / "firstrun.sh").write_bytes((REPO / "deploy" / "firstrun.sh").read_bytes())
    (boot / "flacmn.env").write_text("".join(f"FLACMN_{k.upper()}={q(v)}\n" for k, v in values.items()))
    return root


def run(root: Path, script: str, **env) -> subprocess.CompletedProcess:
    stubs = root.parent / "stubs"
    stubs.mkdir(exist_ok=True)
    calls = root.parent / "calls"
    for name in ("useradd", "usermod", "systemctl", "chown"):
        (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >>"{calls}"\n')
        (stubs / name).chmod(0o755)
    env = {
        **os.environ,
        "FLACMN_ROOT": str(root),
        "FLACMN_TTY": "",
        "FLACMN_USERADD": str(stubs / "useradd"),
        "FLACMN_USERMOD": str(stubs / "usermod"),
        "FLACMN_SYSTEMCTL": str(stubs / "systemctl"),
        "FLACMN_CHOWN": str(stubs / "chown"),
        **env,
    }
    return subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, timeout=60)


def test_first_start_sets_up_and_cleans_the_card(tmp_path):
    root = card(
        tmp_path,
        hostname="kitchen-deck",
        user="flacmn",
        model="streamer",
        wifi_ssid='Home; it\'s "5G"',
        wifi_password="pa ss\\word'1",
        wifi_country="GB",
        ssh_key="ssh-ed25519 AAAAC3Nza me@mac",
    )
    boot = root / "boot" / "firmware"
    r = run(root, boot / "firstrun.sh")
    assert r.returncode == 0, (root / "var/log/flacmn-firstrun.log").read_text()

    assert (root / "etc/hostname").read_text() == "kitchen-deck\n"
    assert "127.0.1.1\tkitchen-deck" in (root / "etc/hosts").read_text()
    assert "raspberrypi" not in (root / "etc/hosts").read_text()
    calls = (tmp_path / "calls").read_text()
    assert "useradd -m -s /bin/bash flacmn" in calls
    assert "usermod -aG sudo flacmn" in calls and "usermod -aG gpio" not in calls  # only groups the image has
    assert "systemctl enable ssh" in calls
    assert (root / "etc/sudoers.d/010_flacmn-nopasswd").read_text() == "flacmn ALL=(ALL) NOPASSWD:ALL\n"

    wifi = (root / "etc/NetworkManager/system-connections/flacmn-wifi.nmconnection").read_text()
    ssid = bytes(int(b) for b in wifi.split("ssid=")[1].split("\n")[0].strip(";").split(";"))
    assert ssid.decode() == 'Home; it\'s "5G"'
    assert "psk=pa ss\\\\word'1\n" in wifi and "key-mgmt=wpa-psk" in wifi
    assert oct((root / "etc/NetworkManager/system-connections/flacmn-wifi.nmconnection").stat().st_mode)[-3:] == "600"
    assert (root / "var/lib/systemd/rfkill/platform-1001:wlan").read_text() == "0\n"

    assert (root / "home/flacmn/.ssh/authorized_keys").read_text() == "ssh-ed25519 AAAAC3Nza me@mac\n"
    assert (root / "home/flacmn/flacmn-pi/deploy/install.sh").is_file()
    assert json.loads((root / "home/flacmn/flacmn-pi/BUNDLE.json").read_text())["name"] == "flacmn deck"
    conf = (root / "etc/flacmn-deck/setup.conf").read_text()
    assert "FLACMN_MODEL=streamer" in conf and "FLACMN_DIR=/home/flacmn/flacmn-pi" in conf
    unit = (root / "etc/systemd/system/flacmn-deck-setup.service").read_text()
    assert "ExecStart=/bin/sh /home/flacmn/flacmn-pi/deploy/deck-setup.sh" in unit and "@" not in unit
    assert (root / "etc/systemd/system/multi-user.target.wants/flacmn-deck-setup.service").is_symlink()

    # the Wi-Fi password and the script are off the card, and the next start is an ordinary one
    assert sorted(p.name for p in boot.iterdir()) == ["cmdline.txt"]
    assert (boot / "cmdline.txt").read_text() == CMDLINE + " cfg80211.ieee80211_regdom=GB\n"


def test_bad_values_fall_back(tmp_path):
    root = card(tmp_path, hostname="bad name;reboot", user="Root!", model="--rm -rf", wifi_country="gb; x")
    r = run(root, root / "boot/firmware/firstrun.sh")
    assert r.returncode == 0
    assert (root / "etc/hostname").read_text() == "flacmn\n"
    conf = (root / "etc/flacmn-deck/setup.conf").read_text()
    assert "FLACMN_USER=flacmn" in conf and "FLACMN_MODEL=deck" in conf
    assert not (root / "etc/NetworkManager/system-connections/flacmn-wifi.nmconnection").exists()  # Ethernet only
    assert not (root / "home/flacmn/.ssh").exists()


def test_online_setup_runs_install_for_the_model_once(tmp_path):
    root = card(tmp_path, model="deck")
    assert run(root, root / "boot/firmware/firstrun.sh").returncode == 0
    fake = tmp_path / "install.sh"
    fake.write_text(f'#!/bin/sh\necho "install $*" >>"{tmp_path}/calls"\n')
    setup = root / "home/flacmn/flacmn-pi/deploy/deck-setup.sh"
    r = run(root, setup, FLACMN_INSTALL=str(fake), FLACMN_ONLINE="true")
    assert r.returncode == 0, (root / "var/log/flacmn-setup.log").read_text()
    assert "install --mpd-conf --audio rpi-dacpro" in (tmp_path / "calls").read_text()  # one deck: the DAC Pro
    assert not (root / "etc/flacmn-deck/setup.conf").exists()
    assert not (root / "etc/systemd/system/multi-user.target.wants/flacmn-deck-setup.service").exists()
    assert "ready" in (root / "var/log/flacmn-setup.log").read_text()


def test_online_setup_tries_again_after_a_failure(tmp_path):
    root = card(tmp_path, model="streamer")
    run(root, root / "boot/firmware/firstrun.sh")
    fake = tmp_path / "install.sh"
    fake.write_text("#!/bin/sh\nexit 3\n")
    r = run(root, root / "home/flacmn/flacmn-pi/deploy/deck-setup.sh", FLACMN_INSTALL=str(fake), FLACMN_ONLINE="true")
    assert r.returncode == 1
    assert (root / "etc/flacmn-deck/setup.conf").exists()  # the unit runs it again a minute later


def test_bundle_holds_what_install_needs(tmp_path):
    info = make_bundle.build(tmp_path / "b.tar.gz")
    with tarfile.open(tmp_path / "b.tar.gz") as tar:
        names = set(tar.getnames())
        assert tar.getmember("deploy/firstrun.sh").mode == 0o755
    for needed in (
        "pyproject.toml",
        "config.example.toml",
        "deploy/install.sh",
        "deploy/audio.sh",
        "deploy/mpd.conf",
        "deploy/piplayer.service",
        "deploy/piplayer-phone.service",
        "deploy/99-piplayer-usb.rules",
        "deploy/flacmn-deck-setup.service",
        "deploy/deck-setup.sh",
        "piplayer/__main__.py",
        "deploy/camilladsp.service",
        "deploy/piplayer-room.service",
        "piplayer/room/chain.py",
        "LICENSE",
        "BUNDLE.json",
    ):
        assert needed in names
    assert not any(n.startswith(("tests/", "docs/", "tools/")) for n in names)
    assert info["version"] and info["size"] < 5_000_000


def test_the_pro_installs_the_dac_pro(tmp_path):
    root = card(tmp_path, model="pro")
    assert run(root, root / "boot/firmware/firstrun.sh").returncode == 0
    assert (root / "home/flacmn/flacmn-pi/deploy/audio-card.sh").is_file()
    fake = tmp_path / "install.sh"
    fake.write_text(f'#!/bin/sh\necho "install $*" >>"{tmp_path}/calls"\n')
    r = run(root, root / "home/flacmn/flacmn-pi/deploy/deck-setup.sh", FLACMN_INSTALL=str(fake), FLACMN_ONLINE="true")
    assert r.returncode == 0
    assert "install --mpd-conf --audio rpi-dacpro" in (tmp_path / "calls").read_text()
