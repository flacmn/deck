#!/bin/sh
# flacmn deck's first start, from an SD card written by flacmn desktop (Set up a deck). docs/sd-card.md has the whole
# flow. flacmn desktop writes Raspberry Pi OS Lite to the card, then puts three files on its boot partition:
#   firstrun.sh    this script
#   flacmn.env     the owner's choices: name, Wi-Fi, model, an SSH key (shell variables, each value single-quoted)
#   flacmn.tgz     this repo (tools/make_bundle.py)
# and adds "systemd.run=/boot/firstrun.sh systemd.run_success_action=reboot systemd.unit=kernel-command-line.target"
# to cmdline.txt, the way Raspberry Pi Imager starts its own firstrun.sh. So this runs once, as root, before the
# network is up. It sets the name, the account, the Wi-Fi and SSH, unpacks the player, enables
# flacmn-deck-setup.service (which installs the rest once the Pi is online: deploy/deck-setup.sh), takes the Wi-Fi
# password and itself off the boot partition, and restarts.
#
# FLACMN_ROOT runs it against a folder instead of / (tests/test_firstrun.py); commands it can't do there are stubbed.
set +e
ROOT=${FLACMN_ROOT:-}
BOOT=$ROOT/boot/firmware
[ -f "$BOOT/cmdline.txt" ] || BOOT=$ROOT/boot
mkdir -p "$ROOT/var/log"
LOG=$ROOT/var/log/flacmn-firstrun.log
exec >>"$LOG" 2>&1
TTY=${FLACMN_TTY-/dev/tty1}
# sed -i with a suffix, the one form both GNU sed (the Pi) and BSD sed (a Mac, for the tests) take
sed_i() { sed -i.sed "$1" "$2" && rm -f "$2.sed"; }
say() {
    echo "flacmn deck: $*"
    if [ -n "$TTY" ] && [ -w "$TTY" ]; then echo "flacmn deck: $*" >"$TTY"; fi
}
say "first start"

if [ ! -f "$BOOT/flacmn.env" ]; then
    say "no flacmn.env on the card: nothing to set up"
    sed_i 's| systemd.run.*||g' "$BOOT/cmdline.txt"
    exit 0
fi
FLACMN_HOSTNAME=flacmn FLACMN_USER=flacmn FLACMN_MODEL=deck
FLACMN_WIFI_SSID= FLACMN_WIFI_PASSWORD= FLACMN_WIFI_COUNTRY= FLACMN_SSH_KEY= FLACMN_TIMEZONE=
. "$BOOT/flacmn.env"

# ---- checked before anything is used: a bad value falls back rather than reaching a command
case "$FLACMN_HOSTNAME" in
    ""|-*|*-|*[!a-zA-Z0-9-]*) FLACMN_HOSTNAME=flacmn ;;
esac
case "$FLACMN_USER" in
    ""|*[!a-z0-9_-]*|[!a-z_]*) FLACMN_USER=flacmn ;;
esac
case "$FLACMN_MODEL" in
    deck|pro|hifiberry|jack|streamer) ;;
    *) FLACMN_MODEL=deck ;;
esac
case "$FLACMN_WIFI_COUNTRY" in
    [A-Z][A-Z]) ;;
    *) FLACMN_WIFI_COUNTRY= ;;
esac
HOST=$FLACMN_HOSTNAME
NAME=$FLACMN_USER

# ---- the name on the network (flacmn.local)
say "name: $HOST"
OLD=$(tr -d ' \t\n\r' <"$ROOT/etc/hostname" 2>/dev/null)
echo "$HOST" >"$ROOT/etc/hostname"
if [ -f "$ROOT/etc/hosts" ]; then
    sed_i '/^127\.0\.1\.1/d' "$ROOT/etc/hosts"
    printf '127.0.1.1\t%s\n' "$HOST" >>"$ROOT/etc/hosts"
fi
[ -z "$ROOT" ] && [ -n "$OLD" ] && hostname "$HOST" 2>/dev/null

# ---- the account the player runs as: no password (nobody signs in at the deck), sudo without one for the set-up
say "account: $NAME"
if ! grep -q "^$NAME:" "$ROOT/etc/passwd" 2>/dev/null; then
    if [ -z "$ROOT" ] && [ -x /usr/lib/userconf-pi/userconf ] && getent passwd 1000 >/dev/null; then
        /usr/lib/userconf-pi/userconf "$NAME" '*'          # renames the image's first user, as Imager does
    fi
    if ! grep -q "^$NAME:" "$ROOT/etc/passwd" 2>/dev/null; then
        ${FLACMN_USERADD:-useradd} -m -s /bin/bash "$NAME"
    fi
fi
for group in sudo audio video render input gpio plugdev netdev users dialout i2c spi; do
    grep -q "^$group:" "$ROOT/etc/group" 2>/dev/null && ${FLACMN_USERMOD:-usermod} -aG "$group" "$NAME"
done
mkdir -p "$ROOT/etc/sudoers.d"
echo "$NAME ALL=(ALL) NOPASSWD:ALL" >"$ROOT/etc/sudoers.d/010_$NAME-nopasswd"
chmod 0440 "$ROOT/etc/sudoers.d/010_$NAME-nopasswd"
# the image's ask-for-a-user screen on the console, if it has one, isn't wanted now
[ -z "$ROOT" ] && systemctl disable userconfig.service 2>/dev/null
HOME_DIR=$ROOT/home/$NAME
mkdir -p "$HOME_DIR"

# ---- Wi-Fi (Ethernet needs nothing)
if [ -n "$FLACMN_WIFI_COUNTRY" ]; then
    [ -z "$ROOT" ] && command -v raspi-config >/dev/null && raspi-config nonint do_wifi_country "$FLACMN_WIFI_COUNTRY"
fi
if [ -n "$FLACMN_WIFI_SSID" ]; then
    say "Wi-Fi: $FLACMN_WIFI_SSID"
    # the network's name as bytes (a NetworkManager keyfile takes that form for any name), the password escaped for
    # a keyfile (a backslash doubled, a leading space as \s)
    SSID_BYTES=$(printf '%s' "$FLACMN_WIFI_SSID" | od -An -v -tu1 | tr -s ' \n' ';' | sed 's/^;//')
    PSK=$(printf '%s' "$FLACMN_WIFI_PASSWORD" | sed -e 's/\\/\\\\/g' -e 's/^ /\\s/')
    UUID=$(cat /proc/sys/kernel/random/uuid 2>/dev/null || od -An -N16 -tx1 /dev/urandom | tr -d ' \n' \
        | sed 's/^\(.\{8\}\)\(.\{4\}\)\(.\{4\}\)\(.\{4\}\)/\1-\2-\3-\4-/')
    if [ -d "$ROOT/etc/NetworkManager" ] || [ ! -d "$ROOT/etc/wpa_supplicant" ]; then
        mkdir -p "$ROOT/etc/NetworkManager/system-connections"
        CONN=$ROOT/etc/NetworkManager/system-connections/flacmn-wifi.nmconnection
        {
            printf '[connection]\nid=flacmn-wifi\nuuid=%s\ntype=wifi\nautoconnect=true\n\n' "$UUID"
            printf '[wifi]\nmode=infrastructure\nssid=%s\n\n' "$SSID_BYTES"
            if [ -n "$FLACMN_WIFI_PASSWORD" ]; then
                printf '[wifi-security]\nkey-mgmt=wpa-psk\npsk=%s\n\n' "$PSK"
            fi
            printf '[ipv4]\nmethod=auto\n\n[ipv6]\naddr-gen-mode=default\nmethod=auto\n'
        } >"$CONN"
        chmod 600 "$CONN"
    else
        CONF=$ROOT/etc/wpa_supplicant/wpa_supplicant.conf
        HEX=$(printf '%s' "$FLACMN_WIFI_SSID" | od -An -v -tx1 | tr -d ' \n')
        {
            [ -n "$FLACMN_WIFI_COUNTRY" ] && echo "country=$FLACMN_WIFI_COUNTRY"
            printf 'ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev\nupdate_config=1\n\nnetwork={\n\tssid=%s\n' "$HEX"
            if [ -n "$FLACMN_WIFI_PASSWORD" ]; then printf '\tpsk="%s"\n' "$FLACMN_WIFI_PASSWORD"; else printf '\tkey_mgmt=NONE\n'; fi
            printf '}\n'
        } >"$CONF"
        chmod 600 "$CONF"
    fi
    [ -z "$ROOT" ] && rfkill unblock wifi 2>/dev/null
    for f in "$ROOT"/var/lib/systemd/rfkill/*:wlan; do [ -e "$f" ] && echo 0 >"$f"; done
fi

# ---- SSH, only when the owner asked for it from flacmn desktop (signing in with that computer's key only)
if [ -n "$FLACMN_SSH_KEY" ]; then
    say "SSH on"
    mkdir -p "$HOME_DIR/.ssh"
    printf '%s\n' "$FLACMN_SSH_KEY" >"$HOME_DIR/.ssh/authorized_keys"
    chmod 700 "$HOME_DIR/.ssh"
    chmod 600 "$HOME_DIR/.ssh/authorized_keys"
    mkdir -p "$ROOT/etc/ssh/sshd_config.d"
    printf 'PasswordAuthentication no\n' >"$ROOT/etc/ssh/sshd_config.d/flacmn.conf"
    ${FLACMN_SYSTEMCTL:-systemctl} enable ssh
fi

if [ -n "$FLACMN_TIMEZONE" ] && [ -f "$ROOT/usr/share/zoneinfo/$FLACMN_TIMEZONE" ]; then
    ln -sf "/usr/share/zoneinfo/$FLACMN_TIMEZONE" "$ROOT/etc/localtime"
    echo "$FLACMN_TIMEZONE" >"$ROOT/etc/timezone"
fi

# ---- the player, and the set-up that runs once it's online
say "unpacking the player"
DIR=$HOME_DIR/flacmn-pi
mkdir -p "$DIR"
if ! tar -xzf "$BOOT/flacmn.tgz" -C "$DIR"; then
    say "the player on the card can't be read: write the card again from flacmn desktop"
    exit 1
fi
mkdir -p "$ROOT/etc/flacmn-deck"
printf 'FLACMN_USER=%s\nFLACMN_MODEL=%s\nFLACMN_DIR=%s\n' "$NAME" "$FLACMN_MODEL" "/home/$NAME/flacmn-pi" \
    >"$ROOT/etc/flacmn-deck/setup.conf"
# the Pi has no clock until it's online: apt mustn't turn a mirror down for its date meanwhile (as Imager does)
mkdir -p "$ROOT/etc/apt/apt.conf.d"
printf 'Acquire { Check-Date "false"; };\n' >"$ROOT/etc/apt/apt.conf.d/99flacmn-check-date"
UNIT=$ROOT/etc/systemd/system/flacmn-deck-setup.service
mkdir -p "$ROOT/etc/systemd/system/multi-user.target.wants"
sed -e "s|@DIR@|/home/$NAME/flacmn-pi|g" "$DIR/deploy/flacmn-deck-setup.service" >"$UNIT"
ln -sf /etc/systemd/system/flacmn-deck-setup.service \
    "$ROOT/etc/systemd/system/multi-user.target.wants/flacmn-deck-setup.service"
${FLACMN_CHOWN:-chown} -R "$NAME:$NAME" "$HOME_DIR"

# ---- the Wi-Fi password and this script off the card, and back to an ordinary start
rm -f "$BOOT/flacmn.env" "$BOOT/flacmn.tgz" "$BOOT/firstrun.sh"
sed_i 's| systemd.run.*||g' "$BOOT/cmdline.txt"
sync
say "restarting to finish setting up"
exit 0
