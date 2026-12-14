# Sending albums to flacmn deck (its own SD card)

Owner, 2026-11-09: "Give users the option to send the albums to the onboard sd card", from the phone, and desktop
flacmn's Send Music › flacmn deck. The deck keeps what it receives on its own SD card, beside (not on) the read-only
USB drive, and plays and streams it like the rest of its library.

The phone and the desktop both push to the deck's existing phone service (`piplayer/phone.py`, home port 8780, plain
HTTP, home network only). Both pair the way the phone already does: the 6-digit code on the deck's screen and in
`journalctl -u piplayer-phone`, `POST /phone/pair {"code", "device"}` -> `{"token", ...}`. A desktop pairs with
`device` set to the computer's name. Every request below needs `Authorization: Bearer <token>` (**401** without a
paired one). Not offered on the away port (8781): there every one of them is **403**.

Errors are JSON with `error`, a sentence to show the owner (and the same in `detail`, the word the other endpoints
use), e.g. `{"error": "not enough room on the deck's SD card", "detail": "...", "free": 1234}`. A deck whose
service has no `received_dir` answers **404** to all of them, and its `/phone/info` has no `receive`.

## Where albums go

- `received_dir` in the deck's config (default `~/flacmn/received`, on the SD card), laid out `<Artist>/<Album>/...`.
- The deck's library (the knob player, MPD, and `/phone/albums`) reads it as well as `music_dir`. An album in both
  shows once, the received copy only if `music_dir` doesn't have it. "In both" is: the same `Artist/Album` folder
  path, or the same artist and title (case, accents, punctuation and a leading "The" ignored) unless both have a year
  and the years differ (a reissue is another album).
- In `/phone/albums` a received album has `"received": true` (a sender can offer to delete it) and its `dir` is the
  `Artist/Album` it was sent as.
- Received albums are the deck's own to manage: they may be deleted (below). `music_dir` is never written.

## Endpoints

### `GET /phone/info`
Gains `"receive": {"free": <bytes free on the SD card, less a 1 GiB reserve>}` when the deck accepts albums. A sender
shows "Send to flacmn deck" only when `receive` is present.

### `PUT /phone/receive?album=<Artist/Album>&path=<file path inside the album>`
- Body: the file's bytes, with `Content-Length` (required; no chunked bodies: the server doesn't read them; without
  one -> **400**). The deck writes it to the SD card 1 MiB at a time; a connection silent for 60 s is given up.
- `album` is exactly two non-empty folder names joined by `/`; `path` is relative, may contain sub-folders (`CD1/01
  x.flac`, `Scans/front.jpg`). Either containing `..` as a name, a leading `/` or `\`, an empty name (`a//b`), a name
  starting with `.`, a name over 255 bytes, or a control character -> **400**. (Dots inside a name, `Vol.. 2`, are
  fine.) Anything that would end up outside `received_dir` once links are followed is also **400**. Folder names are
  used as sent (the sender cleans them as desktop's `names.folder_component`). Encode the query as usual (`%20` or `+`
  for a space, `%2B` for a plus).
- Written to `<received_dir>/<album>/<path>.part`, then renamed into place once all `Content-Length` bytes arrived. A
  cut-off upload leaves no file (the `.part` is removed).
- A file already there with the same size -> **200** `{"have": true}` without reading the body (the sender may also
  skip it first, below). Different size -> **409**: the deck never writes over a file; delete the album first. The
  same file being received on another connection at that moment, or a folder of that name, is also **409**.
- Not enough room (`Content-Length` > `free`) -> **507** `{"error": "...", "free": <bytes>}`.
- Success -> **201** `{"ok": true}`.
- Only audio (`.flac .m4a .mp3 .wav .aif .aiff .ogg .opus .wv .ape .dsf`), images (`.jpg .jpeg .png .webp`), `.cue`,
  `.log`, `.txt`, `.pdf` and the hidden `.flacmn.json` the phone keeps labels in (the one dot name allowed, as the
  file's own name) -> others **415**. (The deck keeps `.wv .ape .dsf` but its library doesn't read them yet: an
  album of only those isn't listed or played.)
- **Answers before the body.** 200 `have`, 400, 401, 403, 409, 415 and 507 are decided from the headers. Send
  `Expect: 100-continue` to hear them before sending the body: the deck answers `100 Continue` only once it will
  take the file. Without it, a body over 64 KiB that's refused isn't read: the answer is sent with `Connection:
  close`, the deck reads and drops what's still coming for 2 s so the answer arrives rather than a reset, then closes
  the connection. Open a new connection for the next file after such an answer (`GET` the listing first and it
  doesn't happen in a normal send).

### `GET /phone/receive?album=<Artist/Album>`
-> `{"files": {"<path>": <size>, ...}}` what the deck already has of that album (`{}` when none). A sender skips
files it lists with the same size, so a cut-off send carries on where it stopped.

### `POST /phone/receive/done` `{"album": "Artist/Album"}`
The album is complete: the deck reads its library again (only what changed is read) and updates MPD, so it's in
`/phone/albums` at once and on the knob player within about ten seconds (it watches `received_dir`). -> **200**
`{"ok": true, "albums": <count>}`, the count `/phone/albums` now lists. **404** if nothing was received for that
album, **400** for an unsafe `album`.

### `DELETE /phone/receive?album=<Artist/Album>`
Removes a received album from the SD card (never anything in `music_dir`; 404 if it isn't a received album), and
its artist's folder when that's left empty, then reads the library again. -> **200** `{"ok": true}`.

### `POST /phone/colours` `{"colours": [...]}` (2026-11-10)

Album colours chosen by hand on desktop flacmn (the swatches under an album's cover), so the deck washes those albums
the same and sends that colour on to a phone that streams from it (`colour` in `/phone/albums`). Home port only, with
the token. Each entry is `{"album": "Artist/Album", "artist": "...", "title": "...", "colour": "#rrggbb"}`: `album`
is the folder the album is sent to the deck as; the deck finds the album by that folder, else by artist and title
(case, accents, punctuation and a leading "The" ignored), so an album on the deck's own drive is found too. The list
**replaces** the last one posted (send every chosen colour each time; an empty list takes them all off), is kept in
`colours.json` beside `phones.json`, and shows on the deck's screen within a second, without a restart. Answer:
`{"ok": true, "colours": <how many were kept>}`; **401** without a token. Entries that aren't a colour are dropped.
Desktop flacmn posts when a deck is paired, when Send Music › flacmn deck reaches it, before albums are sent, and when
a colour is chosen while a paired deck is on the network. A deck that answers 404 is an older one: the sender carries
on. With two computers paired, the last to post wins.

## Senders

- Send the album's own files: audio, covers, scans, cue/log, as they are (the deck plays lossless; no conversion).
- One album at a time, its files one at a time (the Pi's Wi-Fi is the limit: about 4–10 MB/s), `done` after each
  album. Show progress per album and say why one failed (the status's `error`), then carry on with the next.
- Phone: albums on the phone (not ones streamed from that same deck). Desktop: albums in its library.

## Playing received albums: MPD's music folder (2026-11-09)

The knob player plays through MPD, which plays paths inside its `music_directory`. That was the drive itself
(`/mnt/music`, read only), where received albums can't go. Now MPD's music folder is a folder on the SD card holding
both sources:

```
/var/lib/piplayer/music/
  drive     -> /mnt/music                 a link: the drive is mounted and unmounted under it by udev, as before
  received                                ~/flacmn/received, bind-mounted here by /etc/fstab
```

`received` is a bind mount rather than a link so MPD (its own user, `mpd`) reads it without being let into the home
folder (home folders may be private, 0700), and whatever systemd hardening the mpd unit has. The deck writes files
`0644`. The player maps its tracks to `drive/<path>` and `received/<Artist>/<Album>/<path>` (`[mpd] drive_uri` and
`received_uri` in the config; `drive_uri = ""` keeps the old layout where `music_directory` is the drive). The knob
player asks MPD to update when it reads the library again, and the phone service asks for `update
"received/<Artist>/<Album>"` on `done` (quietly nothing without MPD, as on the streaming-only module).

A fresh `deploy/install.sh` sets all this up (`--mpd-conf` writes the new `/etc/mpd.conf`).

### Moving an existing deck over (once, by hand)

For the owner's deck (Pi 4, user `spcmn`, code copied to `~/flacmn-pi`: see [pi-access.md](pi-access.md)). The
library cache is kept, so nothing is read again but the albums received.

1. Copy the new code over, as in pi-access.md (`rsync -a --exclude .venv --exclude '*.egg-info' --exclude __pycache__
   ./ spcmn@192.168.100.116:flacmn-pi/`).
2. On the Pi, make the received folder:
   ```bash
   mkdir -p ~/flacmn/received && chmod 755 ~/flacmn/received
   ```
3. Only if MPD is installed there (`systemctl status mpd`; the knob player needs it, the phone service doesn't):
   ```bash
   sudo mkdir -p /var/lib/piplayer/music/received
   sudo ln -sfn /mnt/music /var/lib/piplayer/music/drive
   sudo cp /etc/fstab /etc/fstab.bak-20261109
   printf '# piplayer: albums sent to the deck, for MPD (deploy/mpd.conf)\n%s %s none bind,nofail 0 0\n' \
       /home/spcmn/flacmn/received /var/lib/piplayer/music/received | sudo tee -a /etc/fstab
   sudo systemctl daemon-reload && sudo mount /var/lib/piplayer/music/received
   sudo cp /etc/mpd.conf /etc/mpd.conf.bak-20261109
   sudo sed -i 's|^music_directory.*|music_directory     "/var/lib/piplayer/music"\nfollow_outside_symlinks "yes"|' /etc/mpd.conf
   sudo systemctl restart mpd && mpc clear && mpc update --wait && mpc ls     # lists drive (and received once it has albums)
   ```
   Every song's MPD path changes (`drive/...`), so the old queue is cleared. If MPD is left as it was instead, add
   `drive_uri = ""` under `[mpd]` in `~/.config/piplayer/config.toml` (received albums then don't play on the knobs).
4. The config needs nothing else: `received_dir` defaults to `~/flacmn/received`. Restart the services:
   ```bash
   sudo systemctl restart piplayer-phone            # and piplayer, if the knob player is installed
   journalctl -u piplayer-phone -n 5                # "reading /mnt/music and /home/spcmn/flacmn/received"
   ```
5. Check from a paired phone or computer: `GET /phone/info` has `"receive": {"free": ...}`.

To undo: put back `/etc/mpd.conf.bak-20261109` and `/etc/fstab.bak-20261109`, `sudo umount
/var/lib/piplayer/music/received`, restart mpd, and copy the earlier code back.
