"""Pack the player for an SD card written by flacmn desktop (docs/sd-card.md): flacmn-deck.tar.gz, what the deck's
first start unpacks into ~/flacmn-pi and installs with deploy/install.sh.

    python tools/make_bundle.py                    # dist/flacmn-deck.tar.gz
    python tools/make_bundle.py -o some/where.tar.gz

It holds the files git tracks (the working tree's copies, so a change not yet committed is in it), less the tests,
docs and tools, and a BUNDLE.json with the version and commit. flacmn desktop ships a copy (its packaging/deck/) and,
from a source checkout, builds one from a flacmn-pi folder beside it with this script.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEFT_OUT = ("tests/", "docs/", "tools/", ".github/", "run.sh", "CLAUDE.md")
EXECUTABLE = (
    "deploy/install.sh",
    "deploy/audio.sh",
    "deploy/firstrun.sh",
    "deploy/deck-setup.sh",
    "deploy/audio-card.sh",
)


def files(root: Path = ROOT) -> list:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
        names = [n for n in out.decode("utf-8").split("\0") if n]
    except (OSError, subprocess.CalledProcessError):  # not a git checkout: every file but caches
        names = [
            str(p.relative_to(root)).replace(os.sep, "/")
            for p in root.rglob("*")
            if p.is_file()
            and not any(
                part in (".git", ".venv", "__pycache__", "dist", ".pytest_cache") for part in p.relative_to(root).parts
            )
        ]
    return sorted(n for n in names if not n.startswith(LEFT_OUT) and (root / n).is_file())


def version(root: Path = ROOT) -> dict:
    v = "0"
    for line in (root / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.startswith("version"):
            v = line.split("=", 1)[1].strip().strip('"')
            break
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, check=True, text=True
        ).stdout.strip()
        dirty = (
            subprocess.run(
                ["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True
            ).stdout.strip()
            != ""
        )
    except (OSError, subprocess.CalledProcessError):
        commit, dirty = "", False
    return {
        "name": "flacmn deck",
        "version": v,
        "commit": commit + ("+" if dirty else ""),
        "made": time.strftime("%Y-%m-%d", time.gmtime()),
    }


def build(out: Path, root: Path = ROOT) -> dict:
    info = version(root)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:

        def add(name: str, data: bytes, mode: int) -> None:
            t = tarfile.TarInfo(name)
            t.size, t.mode, t.mtime = len(data), mode, 0
            tar.addfile(t, io.BytesIO(data))

        for name in files(root):
            add(name, (root / name).read_bytes(), 0o755 if name in EXECUTABLE else 0o644)
        add("BUNDLE.json", (json.dumps(info, indent=2) + "\n").encode(), 0o644)
    with open(out, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0, compresslevel=9) as gz:
        gz.write(raw.getvalue())
    return {**info, "path": str(out), "size": out.stat().st_size}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("-o", "--out", default=str(ROOT / "dist" / "flacmn-deck.tar.gz"))
    args = p.parse_args(argv)
    info = build(Path(args.out))
    print(f"{info['path']}: {info['size'] // 1024} KB, {info['name']} {info['version']} ({info['commit']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
