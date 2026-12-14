#!/bin/sh
# Point MPD's DAC output at the DAC the Pi has: the first sound card that isn't HDMI, the Pi's own jack or a loopback,
# as hw:CARD=<its id> in the output audio.sh named "DAC Pro". Run before MPD at each start (a drop-in audio.sh writes
# for --audio rpi-dacpro), so it holds whatever ALSA calls the board. Without such a card it leaves the file alone.
#   deploy/audio-card.sh /etc/mpd.conf
# ASOUND_CARDS stands in for /proc/asound/cards in the tests.
set -eu
CONF=${1:-/etc/mpd.conf}
CARDS=${ASOUND_CARDS:-/proc/asound/cards}
[ -f "$CONF" ] && [ -r "$CARDS" ] || exit 0
# lines like " 2 [DACPro         ]: RPi-DAC-Pro - Raspberry Pi DAC Pro"
ID=$(sed -n 's/^ *[0-9][0-9]* \[\([^] ]*\) *\]:.*/\1/p' "$CARDS" \
     | grep -v -i -E '^(vc4hdmi|hdmi|headphones|loopback|b1|b2)' | head -n 1 || true)
[ -n "$ID" ] || { echo "audio-card: no DAC found; MPD left as it is" >&2; exit 0; }
WANT="hw:CARD=$ID"
# only the device line inside the "DAC Pro" output
awk -v want="$WANT" '
    /name[ \t]*"DAC Pro"/ { inout = 1 }
    inout && /^[ \t]*device[ \t]/ { sub(/"[^"]*"/, "\"" want "\""); inout = 0 }
    /^}/ { inout = 0 }
    { print }' "$CONF" >"$CONF.card"
if cmp -s "$CONF" "$CONF.card"; then rm -f "$CONF.card"; else cat "$CONF.card" >"$CONF"; rm -f "$CONF.card"; echo "audio-card: MPD plays to $WANT"; fi
