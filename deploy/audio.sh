#!/bin/sh
# Set the player's audio output for one of the two models. deploy/install.sh runs it; it can also be run alone
# (then reboot):
#   deploy/audio.sh dac-zero     a small DAC with no volume of its own: HiFiBerry DAC+ Zero or MiniAmp, or a
#                                PCM5102A board on the I2S pins (the minimum model, on a Pi Zero 2 W)
#   deploy/audio.sh hifiberry    a HiFiBerry DAC+ HAT, line out (RCA) to an amplifier (the premium model)
#   deploy/audio.sh rpi-dacpro   the Raspberry Pi DAC Pro (PCM5242; RCA, headphones), the deck pro's
#   deploy/audio.sh jack         the Pi 4's 3.5 mm jack (for development; a Pi 5 or Zero has no jack)
# It edits the Pi's config.txt (between "# piplayer audio" markers, so running it again replaces its own lines), and
# writes MPD's config from deploy/mpd.conf when MPD_CONF is set to where it should go (install.sh: /etc/mpd.conf).
# HIFIBERRY_OVERLAY picks the overlay for another HiFiBerry board (default hifiberry-dacplus; HiFiBerry's own page
# lists each board's). BOOT_CONFIG and SUDO can be overridden, which the tests do.
set -eu
DIR=$(cd "$(dirname "$0")/.." && pwd)
AUDIO=${1:-}
SUDO=${SUDO-sudo}
case "$AUDIO" in
    jack)      NAME="Headphone jack"; DEVICE="hw:Headphones"; MIXER=software; CONTROL="" ;;
    hifiberry) NAME="HiFiBerry"; DEVICE="hw:sndrpihifiberry"; MIXER=hardware; CONTROL='    mixer_control   "Digital"\n' ;;
    dac-zero)  NAME="DAC"; DEVICE="hw:sndrpihifiberry"; MIXER=software; CONTROL="" ;;
    # the DAC Pro's ALSA name isn't known until one is on a Pi, so MPD's device is found at each start
    # (deploy/audio-card.sh, before MPD); software volume until its own is checked on a real board
    rpi-dacpro) NAME="DAC Pro"; DEVICE="hw:0"; MIXER=software; CONTROL="" ;;
    *) echo "usage: $0 dac-zero|hifiberry|rpi-dacpro|jack" >&2; exit 2 ;;
esac
case "$AUDIO" in
    dac-zero) OVERLAY=${HIFIBERRY_OVERLAY:-hifiberry-dac} ;;       # also drives a plain PCM5102A board
    rpi-dacpro) OVERLAY=rpi-dacpro ;;
    *)        OVERLAY=${HIFIBERRY_OVERLAY:-hifiberry-dacplus} ;;
esac
MODEL=$(tr -d '\0' 2>/dev/null < "${PI_MODEL_FILE:-/proc/device-tree/model}" || true)
case "$AUDIO:$MODEL" in
    "jack:Raspberry Pi 5"*|"jack:Raspberry Pi Zero"*)
        echo "   warning: a $MODEL has no 3.5 mm jack; use dac-zero or hifiberry with a DAC board" >&2 ;;
esac
if [ -z "${BOOT_CONFIG:-}" ]; then
    BOOT_CONFIG=/boot/firmware/config.txt
    [ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
fi

# sed -i with a suffix, the one form both GNU sed (the Pi) and BSD sed (a Mac, for the tests) take
sed_i() { $SUDO sed -i.sed "$1" "$2" && $SUDO rm -f "$2.sed"; }

if [ -f "$BOOT_CONFIG" ]; then
    $SUDO cp "$BOOT_CONFIG" "$BOOT_CONFIG.bak.$(date +%Y%m%d%H%M%S)"
    # this script's earlier lines out; the Pi's own audio on or off; this model's lines in, at the end, under [all]
    sed_i '/^# piplayer audio$/,/^# piplayer audio end$/d' "$BOOT_CONFIG"
    if [ "$AUDIO" != jack ]; then
        sed_i 's/^dtparam=audio=on/dtparam=audio=off/' "$BOOT_CONFIG"
        BLOCK="[all]\ndtoverlay=$OVERLAY\n"
    else
        sed_i 's/^dtparam=audio=off/dtparam=audio=on/' "$BOOT_CONFIG"
        grep -q '^dtparam=audio=on' "$BOOT_CONFIG" && BLOCK="" || BLOCK="[all]\ndtparam=audio=on\n"
    fi
    if [ -n "$BLOCK" ]; then
        printf "# piplayer audio\n${BLOCK}# piplayer audio end\n" | $SUDO tee -a "$BOOT_CONFIG" >/dev/null
    fi
    echo "   $BOOT_CONFIG set for $AUDIO: reboot for it to take effect"
else
    echo "   no config.txt: not a Raspberry Pi? Skipped the boot settings."
fi

if [ -n "${MPD_CONF:-}" ]; then
    [ -f "$MPD_CONF" ] && $SUDO cp "$MPD_CONF" "$MPD_CONF.bak.$(date +%Y%m%d%H%M%S)"
    sed -e "s|@AUDIO_NAME@|$NAME|" -e "s|@AUDIO_DEVICE@|$DEVICE|" -e "s|@MIXER_TYPE@|$MIXER|" \
        -e "s|^@MIXER_CONTROL@|$CONTROL|" "$DIR/deploy/mpd.conf" | $SUDO tee "$MPD_CONF" >/dev/null
    echo "   $MPD_CONF plays to $DEVICE"
    # MPD_DROPIN: where MPD's start-up drop-in goes (the tests set it)
    DROPIN=${MPD_DROPIN:-/etc/systemd/system/mpd.service.d/piplayer-card.conf}
    if [ "$AUDIO" = rpi-dacpro ]; then
        $SUDO mkdir -p "$(dirname "$DROPIN")"
        printf '[Service]\nExecStartPre=+/bin/sh %s/deploy/audio-card.sh %s\n' "$DIR" "$MPD_CONF" \
            | $SUDO tee "$DROPIN" >/dev/null
        echo "   MPD finds the DAC's card at each start (audio-card.sh)"
    else
        $SUDO rm -f "$DROPIN"
    fi
fi
