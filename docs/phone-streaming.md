# Streaming the library to the phone

The Pi, plugged into the router with the music drive on it, serves the whole library to **flacmn on the phone**
over the home network. The owner made this a feature on 2026-10-21. The Pi side is built (`piplayer/phone.py`);
the phone side is built (flacmn-mobile `lib/sync/stream.dart`, 2026-10-29), away from home included; songs still
start only once they're whole.

## The Pi side (built)

`python -m piplayer.phone`, or the `piplayer-phone` service that `deploy/install.sh` installs. It runs with or
without the screen, MPD and the knobs, so a bare Pi with a drive is enough. It speaks the protocol desktop flacmn's
Send to phone already uses (`the flacmn-mobile repo's docs/receive-from-desktop.md`),
so the phone app's **Receive from a computer** works with it today:

- **Finding it:** Bonjour `_flacmn._tcp` through `avahi-publish-service` (TXT `id`, `kind` = "deck", which the phone
  tells a deck from desktop flacmn by, `name` = config.toml's `name`, such as
  "Sam's flacmn deck pro", "flacmn deck" when unset; it was "flacmn deck on <hostname>" until 2026-11-10), or the address typed into the phone. The port stays 8780 (`[phone] port`), so a typed address
  keeps working.
- **Pairing:** a 6-digit code, printed in the log (`journalctl -u piplayer-phone`) because the Pi may have no
  screen. Each code pairs one phone; five wrong tries make a new one. `phones.json` (`[phone] pairings`, default
  `~/.local/share/piplayer/phones.json`) keeps the player's id and a hash of each phone's token.
- **What's offered:** every album in the library. `dir` is the album's folder on the drive. `files` are the tracks
  in play order, then the cover if it's a file in the folder. On top of the protocol, each album also has `year`,
  `quality`, `format`, `colour` and `tracks` (path, title, duration), so a phone can list and play an album before
  it has any of its files.
- **Files:** only listed files, only with a token. `Range` requests are answered with 206 (single ranges), so a
  player can start a track before it has all of it, and seek. A file that changed size since the start is a 404.
  The service reads the library again by itself when the drive is mounted or albums are added (`DriveWatch`, as
  the screen does; since the 2026-11-03 audit), so a drive mounted after boot is offered without a restart.

## Trying it end to end

1. **Pi on the router.** Flash Raspberry Pi OS Lite with Raspberry Pi Imager, with SSH, the hostname (e.g.
   `flacmn`), and Wi-Fi set in its settings, or use Ethernet. Then `ssh <you>@flacmn.local`. If the name doesn't
   resolve, find the Pi's address in the router's device list.
2. **The drive.** Plug it in, then `lsblk` to find it (e.g. `/dev/sda1`) and
   `sudo mkdir -p /mnt/music && sudo mount -o ro /dev/sda1 /mnt/music`. To mount it at boot, add it to
   `/etc/fstab` by UUID (`blkid`) with `ro,nofail`.
3. **The server.** In the repo: `./deploy/install.sh`, then `sudo systemctl start piplayer-phone` and
   `journalctl -u piplayer-phone | tail -3` for the address and code. Or run it by hand:
   `.venv/bin/python -m piplayer.phone --music /mnt/music`.
4. **From a computer first** (optional), with the address and code from the log:
   ```bash
   TOKEN=$(curl -s -X POST http://flacmn.local:8780/phone/pair -d '{"code":"123456","device":"laptop"}' \
           | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
   curl -s http://flacmn.local:8780/phone/albums -H "Authorization: Bearer $TOKEN" | head -c 600
   ```
5. **The phone,** with flacmn from the flacmn-mobile repo: Music Folder › Receive from a computer. It lists
   "flacmn deck on flacmn", or use Type an address… with the Pi's address and `:8780`. Type the code, and the
   player's albums appear in the phone's library, marked "On flacmn deck on …", and play from the player. An
   album's page has Download to keep it on the phone.

## The phone side (built for home, 2026-10-29)

The phone app's scope note (2026-10-17) says "no remote for flacmn deck". Streaming from it is the owner's new
request, so this is an addition to that scope. Built as planned below (flacmn-mobile `lib/sync/stream.dart`, and
its CLAUDE.md for the details), and tested against this repo's `piplayer/phone.py` (flacmn-mobile
`test/pi_stream_test.dart`); not yet on a real Pi over Wi-Fi. The phone now sends its request bodies with a length:
it used to send them chunked, which `phone.py` (Python's HTTP server) didn't read, so pairing failed. Since the
2026-11-03 audit `phone.py` reads chunked bodies too (docs/audit/pi.md).

- **Where it shows up:** a paired player becomes a source in the library: its albums are listed with the phone's own
  albums, marked as on the player. Tapping one plays it straight away; "Download" copies it as Receive does now.
  The album list is cached, so the app opens without waiting for the network.
- **Playing:** the iOS engine (`Player.swift`, AVAudioEngine and AVAudioFile) needs a local file. So "streaming"
  fetches each track into a cache folder just before it plays: the current track first, then the next one while the
  current one plays. Gapless playback, the scope and the queue keep working unchanged. A 16/44.1 FLAC track is
  20–40 MB, about 1–3 s over home Wi-Fi before it starts. Range requests resume a fetch that was cut off. The cache
  is capped, oldest first, separate from downloaded albums.
- **Later, if the wait at the start is too long:** start playing from a partial file (Range for the start, then the
  rest), which means a streaming decoder in `Player.swift`. Measure first.
- **Away from home:** the same albums, the same taps, straight to the player; see the next section.

## Away from home: direct only, no server (owner, 2026-10-21)

The owner's call: **no spcmn server of any kind**, no relay and no check-in service. Away from home the phone
connects straight to the player through the home router. Where the connection doesn't allow that, the owner is
told plainly why and what would fix it. The customer-facing explanation is [away-from-home.md](away-from-home.md);
its wording and `router.explain()` say the same things and should change together.

### The Pi side (built)

- **Two ports** (`piplayer/phone.py`):
  - **home**, 8780, plain HTTP: the protocol above. It refuses any address that isn't on the home network
    (`on_home_network`: private, link-local, loopback or provider-shared), even if someone forwards it, and is the
    only place a phone can pair.
  - **away**, 8781 (`[phone] away_port`), HTTPS, IPv6 and IPv4: albums, files (with Range) and `/phone/info` for
    paired phones; pairing is refused (403).
- **The certificate:** made once with `openssl` (RSA 2048, 100 years) next to `phones.json`, key mode 600. Its
  SHA-256 fingerprint (`cert_sha256`, of the DER) goes to the phone when it pairs at home. The phone pins it, so no
  certificate authority or domain name is needed.
- **The router** (`piplayer/router.py`, `Opener`): at start and every 30 minutes, UPnP IGD first (SSDP, then
  `GetExternalIPAddress` and `AddPortMapping` with a 1-hour lease, or a permanent one where the router only allows
  that; the next port up if another device has 8781), then NAT-PMP. The mapping is removed when the player stops.
  Only the router is asked anything; no outside service.
- **What it found** (`Reach`, in `/phone/info` and the pairing answer as `away`, and in the log whenever it changes):
  `ready` (with `public` = "address:port"), `shared` (the router's own address is in 100.64.0.0/10: the provider's
  CGNAT), `two_routers` (the router's address is private: double NAT), `no_router` (no UPnP or NAT-PMP, or the
  router refused), `manual` (`away_address` set by hand), `checking` and `off`. Each comes with `message`, the
  owner's explanation, for the phone to show as it is. `ipv6` is the player's global IPv6 address when it has one;
  it may work from IPv6 phone networks if the router's firewall lets it through, which the player can't know.
- `python -m piplayer.phone --check` prints the same explanation and quits.
- **Streaming quality** (built 2026-10-29, owner: "select the max quality of the streaming in the settings page"):
  `/phone/file?…&format=cd|aac256|aac128` sends a smaller copy (`Transcoder`: ffmpeg makes it whole first, kept in
  `transcoded/` beside phones.json up to 2 GB, then served like any file, with Range), and `/phone/info` lists
  `formats` when ffmpeg is installed (install.sh installs it with the phone link). The phone asks only for what its
  setting needs: CD quality makes hi-res FLAC 16/44.1, AAC makes lossless smaller, lossy is sent as it is. Tested
  with pytest and a real ffmpeg. Since 2026-11-10 CD quality and the ADTS formats are sent as they're made: see
  "Sending copies as they're made" below.
- **Not built yet on the Pi:** removing a paired phone (a lost phone).

### What can't be known without a server, and how the design copes

- **Whether the internet really gets through.** The router can say it opened the port, but only a device outside
  can prove it. That's the phone's **Test away from home**, on mobile data.
- **A new home address while the owner is out.** Nothing outside knows it, so the phone can't find the player until
  it's next on the home Wi-Fi, when `/phone/info` gives the new one. Providers rarely change addresses, and the
  owner is told this in away-from-home.md. Owners with a dynamic-DNS name can set it as `away_address`.
- **Homes behind a shared address (CGNAT)** can't stream away from home at all, with no relay to fall back on. The
  player says so and suggests asking the provider for a public IPv4 address.

### The phone side (built 2026-10-29, except partial-file playback)

Built in flacmn-mobile (`lib/sync/stream.dart`, `Streamer.reach`; Settings › Away from home), as below, and tested
against `phone.py`'s away port on a computer (the pinned certificate accepted, another refused). Not yet through a
real router or over mobile data. Still to do: starting a song from part of the file, and the mobile-data format.


- **Keep per player:** its id, name, token, `cert_sha256`, home address, and `away` (`public`, `ipv6`, `port`).
  Refresh them from `/phone/info` whenever the phone reaches the player on the home network.
- **Connecting:** the home address on port 8780 first. When that doesn't answer, `public` and then `[ipv6]:port`
  over HTTPS, accepting only the pinned certificate (by its SHA-256, not a certificate authority).
- **Settings › Away from home:** shows `message` as it is, and a **Test away from home** button. The test asks the
  owner to turn Wi-Fi off, then connects to `public` (or IPv6) and says whether it worked. If it didn't, it says
  the port seems open from inside but not from outside, and suggests checking for a second router or the provider.
- **When it can't reach the player away from home:** "Can't reach your player. If your home's internet address has
  changed, the app will learn the new one next time you're home." Downloaded albums keep playing.
- **Playback away from home:** start from a partial file (Range requests) rather than fetching whole tracks; over
  4G a 30 MB track would otherwise take 10–15 s to start. Streaming quality (above) makes the files smaller
  meanwhile.
- iOS needs `NSAllowsLocalNetworking` (already set) for the home port. The away port is HTTPS with a pinned
  certificate, which needs a custom trust check (URLSession's server-trust challenge) rather than an ATS exception.

## Decided with the usability audit (owner, 2026-10-22)

From `spcmn/plans/usability-audit-questions.md`:
- The phone side above is built **before the premium model goes on sale**, with Download kept as the fallback.
- **The normal model streams at home too** (not away from home): `install.sh --no-phone` stops being its default.
- **A minimal remote** in the phone app, only when a paired player is on the network: what's playing, play/pause,
  next, volume, and "play this album on the player". The player gets one "Up next" slot on its knobs (select an album
  while one plays: Play next / Play now); fuller queueing is from the phone. The API is to add to `phone.py` beside
  the streaming one (docs/phone-remote.md is the older, fuller design).
- **Away from home:** the product page states the CGNAT limit
  and links a check before the sale.
- **Set-up:** a ready SD-card image, the pairing code on the player's screen, the rest from the phone. The Pi now
  mounts a USB drive and reads the library again by itself (README, "Install on the Pi").
- **Sync:** later, the same playlists and plays calls as desktop ↔ phone, so there's one listening history.
- The rescan question below: answered, it rescans by itself when the drive or its folders change.

## Open questions for the owner

- Should a player's albums sit with the phone's own albums, or have their own tab?
- How big should the stream cache be?
- Should the Pi rescan the drive by itself (e.g. on a timer), or is a restart after adding albums enough?
- Away from home on by default, or switched on by the owner? It's on by default now (`[phone] away = true`): it
  opens a port on the router, which some owners may want to agree to first.

## Skipping through songs (2026-10-30)

owner found streaming slowed to a crawl after switching songs several times quickly. Each skip had left the phone
fetching the old song (and up to eight after it) and, with a Streaming quality, the deck running one ffmpeg per song
asked for, all at once. Now the phone closes the connections of songs it no longer wants, and the deck runs one ffmpeg
at a time (`Transcoder`, `slots`), doesn't start one for a phone that has gone, and stops one whose phone has gone
(`waiting()` in the handler: the phone's side of the connection closed). A copy stopped this way isn't kept.

## Sending copies as they're made (2026-11-10)

Owner: "The streaming seems to go slower when converting to a lower file format … determine the fastest stream
possible." Measured on the owner's Pi 4 with `tools/stream_bench.py` (5-minute synthetic songs, the client reading at
8 MB/s): the deck finished each copy before sending its first byte, while an original FLAC plays after ~1 MB.
ffmpeg's AAC encoder runs on one core at ~22x real time, and an .m4a can't be played until it's whole (its index is
written last).

Time to the first byte, before → after:

| Asked for | Before | After |
|---|---|---|
| CD quality, from 24/96 | 3.20 s | 0.50 s |
| AAC 256 | 14.65 s | 0.57 s (`aac256-adts`) |
| AAC 128 | 12.74 s | 0.80 s (`aac128-adts`) |
| The original | 0.13 s | 0.13 s |

The protocol change (`piplayer/phone.py`, `Transcoder.live`, `Live`):

- **New formats** `aac256-adts` and `aac128-adts` in `/phone/info`'s `formats`, beside `cd`, `aac256`, `aac128`. A
  phone asks for the ADTS ones only when the deck lists them; the .m4a ones are unchanged for older phones.
- **`format=cd` and the ADTS formats are sent chunked** (`Transfer-Encoding: chunked`, no `Content-Length`) as ffmpeg
  makes them. A FLAC copy's header carries the song's length (in samples) from the first byte. An ADTS copy starts with
  an ID3 tag holding iTunSMPB (the encoder's 1024 priming frames and the exact length), so the phone plays it gapless.
  Copies are cut to the song's exact length; a CD-quality copy is bit-identical to the one made whole before.
- **A failed encode ends without the last (zero) chunk**, so the phone sees a cut-off file, not a short song.
- **Range once kept:** the finished copy is kept in `transcoded/` as before; a `Range` request (a resume or a seek)
  waits for it and is answered with 206 like any file. Two phones asking for the same copy share one ffmpeg; ffmpeg
  is stopped when every phone reading it has gone (unless it was converting ahead), and that copy isn't kept.
- Converting ahead (`Transcoder.ahead`) and the per-song timing line (`say_timing`) are unchanged.

Tested with pytest (tests/test_phone.py) and a real ffmpeg on a Mac, and the bench on the owner's Pi 4; the phone
side is flacmn-mobile's stream/faster branch. Not yet deployed to the deck as a service.

## The streaming review against Navidrome (2026-11-26)

owner had tried away from home on the phone ("the streaming works well") and asked to build the review's suggestions,
and to let streaming come from an always-on computer too, since the deck's software is open for anyone's Pi. This
reverses 2026-10-30's "streaming only from a deck". Built, with the phone's side in flacmn-mobile:

- **flacmn server** (`piplayer/server.py`, [server.md](server.md)): `python -m piplayer.phone --server` (or `kind =
  "server"`): no MPD, no room tuning, the computer's own name, `~/Music` when nothing is set, `kind=server` in the
  Bonjour TXT record and `kind` in `/phone/info` (a deck says `deck`). `python -m piplayer.server install` makes a
  launchd agent (Mac, with `caffeinate -s`), a systemd user service (Linux) or a Task Scheduler task (Windows).
  Where avahi and dns-sd aren't, Bonjour goes through python-zeroconf; where openssl isn't, the certificate is made
  with `cryptography` (both the `server` extra).
- **443 first** on the router (`away_public_port`, `Opener.public_port`), then 8781 and up.
- **Tailscale** (`tailnet_addresses`): `/phone/info`'s `away.tailnet` lists the player's MagicDNS name and IPv4
  Tailscale addresses when `tailscale status --json` answers; the phone tries them after `public` and `ipv6`, on the
  away port with the pinned certificate. Nothing of spcmn's: the owner's own tailnet.
- **Unpairing** (`Pairings.phones`, `remove`): `GET /phone/phones` -> `{"phones": [{"id", "device", "paired",
  "you"}]}` (id: the first 12 hex of the token's hash, never the token), `DELETE /phone/phones?id=`, and `DELETE
  /phone/pair` (the phone forgetting the player). At home and away, paired phones only. `--phones`, `--unpair`.
- **Plays and playlists** (`phonesync.py`), the calls the phone already makes to desktop flacmn
  (flacmn-mobile docs/receive-from-desktop.md): `POST /phone/plays` with songs as `/phone/albums` names them (`dir`,
  `path`), kept in `phone-plays.json` beside the library's cache, which `plays.Plays` reads with its own (the deck's
  Most listened counts the phone's streamed plays); `GET`/`PUT /phone/playlists`, the newer edit winning, deletions
  kept 90 days. At home and away.

Tested: pytest (stand-in routers, a fake `tailscale`, the install files for each system written and parsed), and the
phone's `test/pi_stream_test.dart` against `python -m piplayer.server` on Linux (pairing, streaming, resuming, the
away port, copies as they're made, plays, playlists, the phones list). Not yet on a Mac, on Windows, on a real router
asked for 443, or through Tailscale.

