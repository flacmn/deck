#!/bin/sh
# Run the player in a window on a Mac (or any desktop), with the simulated player if MPD isn't running.
# The first run sets up .venv. Usage: ./run.sh [music folder] [more piplayer flags], e.g. ./run.sh /Volumes/MUSIC --rescan
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
    .venv/bin/pip install -q -e ".[dev]"
fi
music="${1:-/Volumes/MUSIC}"; [ $# -gt 0 ] && shift
exec .venv/bin/python -m piplayer --window --scale 2 --music "$music" "$@"
