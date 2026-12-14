"""flacmn's streaming server on an always-on computer. The same service as a deck's (phone.py), without the deck's
screen, MPD or room tuning: a Mac mini, a Linux box, a NAS or a Windows PC that stays on serves its music folder to
flacmn on the phone, at home and away from home. docs/server.md is the guide.

    python -m piplayer.server --music ~/Music                 run it here and now (prints the pairing code)
    python -m piplayer.server install --music ~/Music         start it at every log-in, and now
    python -m piplayer.server uninstall                       stop it starting
    python -m piplayer.server code                            the pairing code of the one running
    python -m piplayer.server phones | unpair <id>            the phones paired; unpair a lost one

`install` makes a launchd agent on a Mac (kept awake while it runs, `caffeinate -s`), a systemd user service on
Linux (`loginctl enable-linger` keeps it running logged out) and a Task Scheduler task at log-on on Windows. It runs
as the person who installs it, so it reads the music folder as they do.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys

from . import config
from . import phone

LABEL = "studio.specmn.flacmn-server"  # the launchd label / systemd unit / scheduled task's name
UNIT = "flacmn-server"


def _python() -> str:
    """The interpreter to start it with: pythonw on Windows, so no console window stays open."""
    exe = sys.executable
    if sys.platform == "win32":
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(w):
            return w
    return exe


def command(music: str | None, port: int | None = None, cfg: str | None = None) -> list[str]:
    cmd = [_python(), "-m", "piplayer.phone", "--server"]
    if music:
        cmd += ["--music", os.path.abspath(os.path.expanduser(music))]
    if port:
        cmd += ["--port", str(port)]
    if cfg:
        cmd += ["--config", os.path.abspath(os.path.expanduser(cfg))]
    return cmd


def log_path() -> str:
    return os.path.join(os.path.dirname(os.path.expanduser(config.DEFAULTS["phone"]["pairings"])), "server.log")


def launchd_plist(cmd: list[str]) -> str:
    args = "".join(f"\n        <string>{_xml(a)}</string>" for a in ["/usr/bin/caffeinate", "-s", *cmd])
    log = _xml(log_path())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{LABEL}</string>
    <key>ProgramArguments</key>
    <array>{args}
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ProcessType</key>
    <string>Background</string>
    <key>StandardOutPath</key>
    <string>{log}</string>
    <key>StandardErrorPath</key>
    <string>{log}</string>
</dict>
</plist>
"""


def systemd_unit(cmd: list[str]) -> str:
    return f"""[Unit]
Description=flacmn streaming server (to flacmn on the phone)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart={" ".join(shlex.quote(a) for a in cmd)}
Restart=on-failure
RestartSec=5
Nice=5

[Install]
WantedBy=default.target
"""


def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def install(cmd: list[str], platform: str = sys.platform, home: str | None = None, run=_run) -> str:
    """Start the server at every log-in (and now). What was done, in words."""
    home = home or os.path.expanduser("~")
    os.makedirs(os.path.dirname(log_path()), exist_ok=True)
    if platform == "darwin":
        path = os.path.join(home, "Library", "LaunchAgents", f"{LABEL}.plist")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        run(["launchctl", "unload", path], check=False)
        with open(path, "w") as f:
            f.write(launchd_plist(cmd))
        run(["launchctl", "load", "-w", path])
        return (
            f"Installed: it starts at every log-in and keeps the Mac from sleeping while it runs ({path}). "
            f"For it to run with nobody logged in, turn on automatic log-in for this account."
        )
    if platform.startswith("linux"):
        path = os.path.join(home, ".config", "systemd", "user", f"{UNIT}.service")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(systemd_unit(cmd))
        run(["systemctl", "--user", "daemon-reload"])
        run(["systemctl", "--user", "enable", "--now", f"{UNIT}.service"])
        linger = run(["loginctl", "enable-linger"], check=False)
        note = (
            "" if linger.returncode == 0 else " To keep it running when you log out: sudo loginctl enable-linger $USER."
        )
        return f"Installed as a systemd user service ({path}); journalctl --user -u {UNIT} shows its log.{note}"
    if platform == "win32":
        line = subprocess.list2cmdline(cmd)
        run(["schtasks", "/Create", "/F", "/TN", UNIT, "/SC", "ONLOGON", "/RL", "LIMITED", "/TR", line])
        run(["schtasks", "/Run", "/TN", UNIT], check=False)
        return (
            f'Installed as the scheduled task "{UNIT}": it starts when you log on. Set the PC never to sleep '
            f"while plugged in (Settings > System > Power), and allow Python through Windows Firewall when asked."
        )
    raise SystemExit(f"Don't know how to install on {platform}: run python -m piplayer.server from a start-up script.")


def uninstall(platform: str = sys.platform, home: str | None = None, run=_run) -> str:
    home = home or os.path.expanduser("~")
    if platform == "darwin":
        path = os.path.join(home, "Library", "LaunchAgents", f"{LABEL}.plist")
        run(["launchctl", "unload", "-w", path], check=False)
        if os.path.exists(path):
            os.remove(path)
        return "Uninstalled."
    if platform.startswith("linux"):
        run(["systemctl", "--user", "disable", "--now", f"{UNIT}.service"], check=False)
        path = os.path.join(home, ".config", "systemd", "user", f"{UNIT}.service")
        if os.path.exists(path):
            os.remove(path)
        run(["systemctl", "--user", "daemon-reload"], check=False)
        return "Uninstalled."
    if platform == "win32":
        run(["schtasks", "/End", "/TN", UNIT], check=False)
        run(["schtasks", "/Delete", "/F", "/TN", UNIT], check=False)
        return "Uninstalled."
    raise SystemExit(f"Nothing installed on {platform}.")


def pairing_code(pairings: str | None = None) -> str | None:
    path = os.path.join(
        os.path.dirname(os.path.expanduser(pairings or config.DEFAULTS["phone"]["pairings"])), phone.CODE_FILE
    )
    try:
        with open(path) as f:
            return f.read().split()[0]
    except (OSError, IndexError):
        return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    what = argv.pop(0) if argv and argv[0] in ("run", "install", "uninstall", "code", "phones", "unpair") else "run"
    if what in ("run", "phones", "unpair"):
        extra = ["--phones"] if what == "phones" else ["--unpair", *argv[:1]] if what == "unpair" else []
        rest = argv[1:] if what == "unpair" else argv
        return phone.main(["--server", *extra, *rest])
    ap = argparse.ArgumentParser(prog=f"piplayer.server {what}")
    ap.add_argument("--music", help="the music folder (default: music_dir in the config, else ~/Music)")
    ap.add_argument("--port", type=int)
    ap.add_argument("--config")
    a = ap.parse_args(argv)
    if what == "install":
        print(install(command(a.music, a.port, a.config)))
        print("The pairing code: python -m piplayer.server code (it may take a few seconds to read the library first).")
    elif what == "uninstall":
        print(uninstall())
    else:
        cfg = config.load(a.config)
        code = pairing_code(cfg["phone"]["pairings"])
        if not code:
            print("The server isn't running (no pairing code).")
        else:
            name = cfg.get("name")
            if not name or name == config.DEFAULTS["name"]:
                name = phone.computer_name()  # as the running server names itself
            port = a.port or cfg["phone"]["port"]
            addrs = ", ".join(f"{ip}:{port}" for ip in phone.lan_addresses())
            print("\n".join(config.pairing_lines(phone.player_name(name), code, addrs)))


if __name__ == "__main__":
    main()
