#!/bin/sh
# Set up piplayer on Raspberry Pi OS (Bookworm, Lite or Desktop). Run from the repo folder as your normal user:
#   ./deploy/install.sh                         packages, Python environment, config, systemd services
#   ./deploy/install.sh --mpd-conf              also install deploy/mpd.conf as /etc/mpd.conf (the old one is backed up)
#   ./deploy/install.sh --audio dac-zero        the minimum model: a Pi Zero 2 W with a small DAC (DAC+ Zero, PCM5102A)
#   ./deploy/install.sh --audio rpi-dacpro      the premium model (flacmn deck pro): the Raspberry Pi DAC Pro
#   ./deploy/install.sh --audio hifiberry       a HiFiBerry DAC+ HAT, line out to an amplifier
#   ./deploy/install.sh --audio jack            the Pi 4's 3.5 mm jack, for development (the default)
#   ./deploy/install.sh --no-phone              without streaming to the phone (the minimum model doesn't include it)
#   ./deploy/install.sh --streamer              the streaming-only module: only piplayer-phone, no screen, audio or MPD
# --audio sets the output in /boot/firmware/config.txt (reboot after) and, with --mpd-conf, in /etc/mpd.conf; see
# deploy/audio.sh, which can also switch it later on its own.
# Unless --no-phone, it also sets up piplayer-phone, which streams the library to flacmn on the phone and takes albums
# sent to the deck (received_dir, ~/flacmn/received on the SD card: docs/receive-albums.md), and room tuning
# (piplayer-room, CamillaDSP and the ALSA loopback), which the phone measures the room with.
set -eu
DIR=$(cd "$(dirname "$0")/.." && pwd)
USER_NAME=$(id -un)
WRITE_MPD=no
PHONE=yes
STREAMER=no
AUDIO=jack
# CamillaDSP (GPL-3, a separate program like MPD) for room correction: the release and its checksum, pinned
CAMILLADSP_VERSION=3.0.1
CAMILLADSP_SHA256_AARCH64=bba066f690fdfb3e97e749bf137b7563f09590ae583ae359c5be29d95eff7d50
while [ $# -gt 0 ]; do
    case "$1" in
        --mpd-conf) WRITE_MPD=yes ;;
        --no-phone) PHONE=no ;;
        --streamer) STREAMER=yes ;;
        --audio) AUDIO=${2:-}; shift ;;
        --audio=*) AUDIO=${1#--audio=} ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done
case "$AUDIO" in
    dac-zero|hifiberry|rpi-dacpro|jack) ;;
    *) echo "--audio is dac-zero, hifiberry, rpi-dacpro or jack, not '$AUDIO'" >&2; exit 2 ;;
esac

if [ "$STREAMER" = yes ] && { [ "$PHONE" = no ] || [ "$WRITE_MPD" = yes ]; }; then
    echo "--streamer only streams: it can't be used with --no-phone or --mpd-conf" >&2; exit 2
fi

echo "== packages"
sudo apt-get update
if [ "$STREAMER" = yes ]; then
    sudo apt-get install -y python3-venv avahi-daemon avahi-utils openssl
else
    sudo apt-get install -y mpd mpc alsa-utils curl python3-venv python3-gpiozero python3-lgpio avahi-daemon avahi-utils openssl
fi
# the phone's Streaming quality: smaller copies made on request
if [ "$PHONE" = yes ]; then sudo apt-get install -y ffmpeg; fi

echo "== python environment"
# system site packages, so the venv sees apt's gpiozero and lgpio (pip's lgpio needs building)
python3 -m venv --system-site-packages "$DIR/.venv"
"$DIR/.venv/bin/pip" install --upgrade pip
"$DIR/.venv/bin/pip" install -e "$DIR[room]"

echo "== config"
mkdir -p "$HOME/.config/piplayer"
if [ ! -f "$HOME/.config/piplayer/config.toml" ]; then
    cp "$DIR/config.example.toml" "$HOME/.config/piplayer/config.toml"
    echo "   wrote ~/.config/piplayer/config.toml: set music_dir and the knob pins"
fi

echo "== music drive"
# a USB drive plugged in is mounted at /mnt/music by itself, and piplayer reads it (no restart)
sudo mkdir -p /mnt/music
sudo install -m 644 "$DIR/deploy/99-piplayer-usb.rules" /etc/udev/rules.d/99-piplayer-usb.rules
sudo udevadm control --reload-rules

echo "== albums sent to the deck"
# where the phone and desktop flacmn send albums (received_dir in the config), on the SD card
setting() { "$DIR/.venv/bin/python" -c "import os, sys; from piplayer import config
print(os.path.abspath(os.path.expanduser(config.load()[sys.argv[1]])))" "$1"; }
MUSIC=$(setting music_dir)
RECEIVED=$(setting received_dir)
mkdir -p "$RECEIVED"
chmod 755 "$RECEIVED"
echo "   $RECEIVED"
if [ "$STREAMER" = no ]; then
    # MPD's music folder (deploy/mpd.conf): "drive", a link to the music drive, and "received", received_dir
    # bind-mounted (so MPD, its own user, reads it without being let into the home folder)
    MPD_MUSIC=/var/lib/piplayer/music
    sudo mkdir -p "$MPD_MUSIC/received"
    sudo ln -sfn "$MUSIC" "$MPD_MUSIC/drive"
    if ! grep -q " $MPD_MUSIC/received " /etc/fstab; then
        printf '# piplayer: albums sent to the deck, for MPD (deploy/mpd.conf)\n%s %s none bind,nofail 0 0\n' \
            "$(printf '%s' "$RECEIVED" | sed 's/ /\\040/g')" "$MPD_MUSIC/received" | sudo tee -a /etc/fstab >/dev/null
        sudo systemctl daemon-reload
    fi
    mountpoint -q "$MPD_MUSIC/received" || sudo mount "$MPD_MUSIC/received"
    echo "   MPD reads $MPD_MUSIC: drive -> $MUSIC, received = $RECEIVED"
fi

if [ "$STREAMER" = yes ]; then
    echo "== audio: none (streaming only)"
elif [ "$WRITE_MPD" = yes ]; then
    echo "== audio: $AUDIO"
    MPD_CONF=/etc/mpd.conf "$DIR/deploy/audio.sh" "$AUDIO"
    sudo systemctl restart mpd
else
    echo "== audio: $AUDIO"
    "$DIR/deploy/audio.sh" "$AUDIO"
fi

ROOM=no
if [ "$STREAMER" = no ] && [ "$PHONE" = yes ]; then ROOM=yes; fi
if [ "$ROOM" = yes ]; then
    echo "== room correction: the ALSA loopback and CamillaDSP $CAMILLADSP_VERSION"
    # the loopback MPD plays into while the correction is on, loaded at every boot (and now)
    echo snd-aloop | sudo tee /etc/modules-load.d/flacmn-loopback.conf >/dev/null
    echo "options snd-aloop index=7 id=Loopback pcm_substreams=1" | sudo tee /etc/modprobe.d/flacmn-loopback.conf >/dev/null
    sudo modprobe snd-aloop || echo "   snd-aloop didn't load now; it will at the next boot"
    if [ "$(/usr/local/bin/camilladsp --version 2>/dev/null | awk '{print $2}')" != "$CAMILLADSP_VERSION" ]; then
        case "$(uname -m)" in
            aarch64) ARCH=aarch64; SUM=$CAMILLADSP_SHA256_AARCH64 ;;
            *) echo "   CamillaDSP: no pinned build for $(uname -m); room correction stays off" >&2; ARCH= ;;
        esac
        if [ -n "$ARCH" ]; then
            TMP=$(mktemp -d)
            curl -fsSL -o "$TMP/c.tar.gz" \
                "https://github.com/HEnquist/camilladsp/releases/download/v$CAMILLADSP_VERSION/camilladsp-linux-$ARCH.tar.gz"
            echo "$SUM  $TMP/c.tar.gz" | sha256sum -c --quiet
            tar -xzf "$TMP/c.tar.gz" -C "$TMP" camilladsp
            sudo install -m 755 "$TMP/camilladsp" /usr/local/bin/camilladsp
            rm -rf "$TMP"
        fi
    fi
fi

echo "== service"
UNITS=piplayer
[ "$PHONE" = yes ] && UNITS="piplayer piplayer-phone"
[ "$ROOM" = yes ] && UNITS="$UNITS camilladsp piplayer-room"
[ "$STREAMER" = yes ] && UNITS=piplayer-phone
for unit in $UNITS; do
    sed -e "s|@USER@|$USER_NAME|g" -e "s|@DIR@|$DIR|g" "$DIR/deploy/$unit.service" \
        | sudo tee "/etc/systemd/system/$unit.service" >/dev/null
done
if [ "$PHONE" = no ] && [ -f /etc/systemd/system/piplayer-phone.service ]; then
    sudo systemctl disable --now piplayer-phone || true
    sudo rm -f /etc/systemd/system/piplayer-phone.service
fi
if [ "$ROOM" = no ]; then
    for unit in piplayer-room camilladsp; do
        if [ -f "/etc/systemd/system/$unit.service" ]; then
            sudo systemctl disable --now "$unit" || true
            sudo rm -f "/etc/systemd/system/$unit.service"
        fi
    done
fi
sudo systemctl daemon-reload
sudo systemctl enable $UNITS
echo
if [ "$STREAMER" = yes ]; then
    echo "Done. It starts by itself at boot."
else
    echo "Done. Reboot once for the audio settings (sudo reboot); then it starts by itself."
fi
echo "Or start it now with:     sudo systemctl start $UNITS"
[ "$STREAMER" = yes ] || echo "Logs:                     journalctl -u piplayer -f"
[ "$PHONE" = yes ] && echo "Phone pairing code:       journalctl -u piplayer-phone | tail -3"
if [ "$STREAMER" = yes ]; then
    echo "Away from home check:     $DIR/.venv/bin/python -m piplayer.phone --check"
else
    echo "Try it by hand first:     $DIR/.venv/bin/python -m piplayer --window"
fi
