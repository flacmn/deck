"""The streaming server on an always-on computer (piplayer.server, docs/server.md): what install writes and runs."""

import contextlib
import os
import plistlib

from piplayer import server


class Ran:
    def __init__(self):
        self.cmds = []

    def __call__(self, cmd, check=True):
        self.cmds.append(cmd)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()


def test_the_command(tmp_path):
    cmd = server.command(str(tmp_path / "Music"), 9000)
    assert cmd[1:4] == ["-m", "piplayer.phone", "--server"]
    assert cmd[cmd.index("--music") + 1] == str(tmp_path / "Music") and cmd[-1] == "9000"


def test_install_on_a_mac(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ran = Ran()
    msg = server.install(
        ["/usr/bin/python3", "-m", "piplayer.phone", "--server", "--music", "/Users/a/Music & more"],
        platform="darwin",
        home=str(tmp_path),
        run=ran,
    )
    path = tmp_path / "Library" / "LaunchAgents" / f"{server.LABEL}.plist"
    pl = plistlib.loads(path.read_bytes())  # valid XML, the & escaped
    assert pl["ProgramArguments"][:2] == ["/usr/bin/caffeinate", "-s"]  # the Mac stays awake while it serves
    assert pl["ProgramArguments"][-1] == "/Users/a/Music & more" and pl["RunAtLoad"] and pl["KeepAlive"]
    assert ["launchctl", "load", "-w", str(path)] in ran.cmds and "log-in" in msg
    server.uninstall(platform="darwin", home=str(tmp_path), run=ran)
    assert not path.exists()


def test_install_on_linux(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ran = Ran()
    server.install(
        ["/usr/bin/python3", "-m", "piplayer.phone", "--server", "--music", "/srv/my music"],
        platform="linux",
        home=str(tmp_path),
        run=ran,
    )
    unit = (tmp_path / ".config" / "systemd" / "user" / "flacmn-server.service").read_text()
    assert "ExecStart=/usr/bin/python3 -m piplayer.phone --server --music '/srv/my music'" in unit
    assert ["systemctl", "--user", "enable", "--now", "flacmn-server.service"] in ran.cmds
    assert ["loginctl", "enable-linger"] in ran.cmds


def test_install_on_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ran = Ran()
    msg = server.install(
        [r"C:\Python\pythonw.exe", "-m", "piplayer.phone", "--server", "--music", r"D:\My Music"],
        platform="win32",
        home=str(tmp_path),
        run=ran,
    )
    create = next(c for c in ran.cmds if "/Create" in c)
    assert create[create.index("/SC") + 1] == "ONLOGON"
    assert create[create.index("/TR") + 1] == r'C:\Python\pythonw.exe -m piplayer.phone --server --music "D:\My Music"'
    assert "sleep" in msg


def test_the_pairing_code(tmp_path):
    (tmp_path / "pairing-code").write_text("123456 999\n")
    assert server.pairing_code(str(tmp_path / "phones.json")) == "123456"
    assert server.pairing_code(str(tmp_path / "none" / "phones.json")) is None


def test_a_server_runs_without_a_deck(tmp_path, monkeypatch):
    """No MPD, no room tuning, the computer's name, ~/Music when no folder is given."""
    import piplayer.phone as phone

    seen = {}

    class Stop(Exception):
        pass

    class Fake:
        def __init__(self, lib, pairings, port, **kw):
            seen.update(kw, root=lib.root)
            raise Stop

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Music").mkdir()
    monkeypatch.setattr(phone, "PhoneServer", Fake)
    monkeypatch.setattr(phone, "computer_name", lambda: "Sam's Mac mini")
    monkeypatch.setattr(phone.Verifier, "start", lambda *a, **k: None)
    toml = tmp_path / "c.toml"
    toml.write_text(
        f'cache_dir = "{tmp_path / "cache"}"\nreceived_dir = "{tmp_path / "rx"}"\n'
        f'[phone]\naway = false\npairings = "{tmp_path / "p" / "phones.json"}"\n'
    )
    with contextlib.suppress(Stop):
        phone.main(["--server", "--config", str(toml)])
    assert seen["kind"] == "server" and seen["mpd"] is None and seen["room_port"] is None
    assert seen["name"] == "Sam's Mac mini" and seen["root"] == os.path.join(str(tmp_path), "Music")


def test_the_code_command_says_name_code_address_and_what_to_do(tmp_path, monkeypatch, capsys):
    from piplayer import config, phone

    (tmp_path / "pairing-code").write_text("316408 999\n")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'name = "Study mac"\n[phone]\nport = 8780\npairings = "{tmp_path}/phones.json"\n')
    monkeypatch.setattr(phone, "lan_addresses", lambda: ["192.168.1.20"])
    server.main(["code", "--config", str(cfg)])
    assert capsys.readouterr().out.splitlines() == [
        "Study mac",
        "316 408",
        "192.168.1.20:8780",
        "Type this code on your phone: flacmn › Devices.",
    ]
    assert config.pairing_lines("A", "123456") == ["A", "123 456", config.PAIR_SENTENCE]
