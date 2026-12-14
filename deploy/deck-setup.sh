#!/bin/sh
# The second half of a flacmn deck's first start (docs/sd-card.md): run by flacmn-deck-setup.service as root once the
# Pi is online. It waits for the internet, runs install.sh as the deck's account for the model chosen in flacmn
# desktop, and on success forgets the set-up and restarts into the player. On a failure the unit tries again a minute
# later. What it's doing is shown on the screen (tty1) and kept in /var/log/flacmn-setup.log.
#
# FLACMN_ROOT, FLACMN_INSTALL and FLACMN_ONLINE stand in for /, install.sh and the internet check in the tests.
set -u
ROOT=${FLACMN_ROOT:-}
CONF=$ROOT/etc/flacmn-deck/setup.conf
LOG=$ROOT/var/log/flacmn-setup.log
TTY=${FLACMN_TTY-/dev/tty1}
say() {
    echo "flacmn deck: $*" >>"$LOG"
    if [ -n "$TTY" ] && [ -w "$TTY" ]; then echo "flacmn deck: $*" >"$TTY"; fi
}
[ -f "$CONF" ] || exit 0
FLACMN_USER=flacmn FLACMN_MODEL=deck FLACMN_DIR=
. "$CONF"
[ -n "$FLACMN_DIR" ] || FLACMN_DIR=/home/$FLACMN_USER/flacmn-pi

case "$FLACMN_MODEL" in
    # one flacmn deck since 2026-11-16: a Pi 4 with the Raspberry Pi DAC Pro ("pro" from cards written before then)
    deck|pro)  ARGS="--mpd-conf --audio rpi-dacpro" ;;
    hifiberry) ARGS="--mpd-conf --audio hifiberry" ;;
    jack)      ARGS="--mpd-conf --audio jack" ;;
    streamer)  ARGS="--streamer" ;;
    *) say "unknown model '$FLACMN_MODEL'"; exit 1 ;;
esac

online() {
    if [ -n "${FLACMN_ONLINE:-}" ]; then sh -c "$FLACMN_ONLINE"; return; fi
    getent hosts deb.debian.org >/dev/null 2>&1 || getent hosts archive.raspberrypi.com >/dev/null 2>&1
}
i=0
until online; do
    [ $i -eq 0 ] && say "waiting for the internet (Wi-Fi or Ethernet)…"
    i=$((i + 1))
    if [ $i -ge 60 ]; then
        say "no internet after 5 minutes: check the Wi-Fi, or plug in Ethernet. Trying again in a minute."
        exit 1
    fi
    sleep 5
done

say "setting up (about 10 minutes; leave it on)…"
INSTALL=${FLACMN_INSTALL:-$FLACMN_DIR/deploy/install.sh}
cd "$ROOT$FLACMN_DIR" || { say "the player isn't on the card ($FLACMN_DIR)"; exit 1; }
# shellcheck disable=SC2086
if [ -n "$ROOT" ]; then
    HOME=$ROOT/home/$FLACMN_USER sh "$INSTALL" $ARGS >>"$LOG" 2>&1
else
    runuser -u "$FLACMN_USER" -- env HOME="/home/$FLACMN_USER" sh "$INSTALL" $ARGS >>"$LOG" 2>&1
fi
STATUS=$?
if [ $STATUS -ne 0 ]; then
    say "setting up stopped (install.sh: $STATUS); trying again in a minute. Details: /var/log/flacmn-setup.log"
    exit 1
fi

rm -f "$CONF"
rm -f "$ROOT/etc/systemd/system/multi-user.target.wants/flacmn-deck-setup.service"
say "ready. Restarting into flacmn deck."
[ -z "$ROOT" ] && { sync; systemctl reboot; }
exit 0
