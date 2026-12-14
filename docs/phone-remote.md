# Phone remote: the deck's side

The flacmn phone app can play to the deck it's paired with, at home (owner, 2026-11-19: "control using the app using
only the music on the deck, and also airplay for the phone"): flacmn deck is picked as where the music plays, under
Now playing's controls, and from then the app's queue plays on the deck from its own drive, with the app's play/pause,
skip, scrubber and queue edits driving it, and the deck's volume. Songs the deck doesn't have are left out there. This is the *minimal* remote the owner
approved on 2026-10-22 (spcmn `plans/usability-audit-questions.md`, question 2). The older design (a knob pad and a
live copy of the screen, its own server on port 8080) was dropped then.

## How it fits

- It's part of the phone service (`piplayer/phone.py`, `piplayer/remote.py`), beside streaming and receiving albums,
  so it uses their pairing, Bonjour record and token. Home port only: away from home it answers 403 (you can't hear
  the deck from there).
- It drives MPD directly, over a fresh connection per request. The knob player (`MpdPlayer.poll`) reads MPD four times
  a second, so the deck's screen follows what the phone does and counts the plays, with no link between the two
  services. Tracks are mapped to MPD's URIs with `[mpd] drive_uri/received_uri`, as the knob player maps them
  (`player.mpd_uri`, `player.library_path`).
- `/phone/info` has `"remote": true` at home when the service knows where MPD is, so the phone shows the remote only
  for a deck that has it.

## The calls (Bearer token)

    GET  /phone/remote                                            -> state
    POST /phone/remote {"do": "toggle" | "play" | "pause" | "next" | "previous"}   -> state, after it
                       {"do": "volume", "volume": 0..100}
                       {"do": "seek", "to": seconds}
                       {"do": "album", "album": id, "path": "CD1/01.flac"}         path optional: the song to start at
                       {"do": "queue", "songs": [{"album": id, "path": p}, ...], "at": n, "position": s}
                       {"do": "index", "index": n}                                 play the queue's song n

    state: {"state": "play" | "pause" | "stop",
            "album": the album's id in /phone/albums, or null (nothing playing, or not an album the deck offers),
            "path": the song's path inside the album (as in /phone/albums' files), or null,
            "index": its place in the queue, "title", "artist", "album_title",
            "elapsed", "duration" (seconds; the phone moves elapsed on itself between reads),
            "volume": 0..100, or null when the deck's volume isn't set from MPD,
            "queue": [{"album", "path"}, ...]: MPD's queue as the phone names songs (nulls: not an album offered)}

"queue" is the phone's whole queue. When the song playing is still song `at` (a Play Next, Add to Queue or reorder on
the phone), it goes on uninterrupted and the queue round it is replaced; otherwise song `at` starts (from `position`).
The phone takes its queue back from "queue" in every answer, so a change made on the knobs shows on the phone too.

Previous goes to the song before only in a song's first 3 s; later it starts the song again (as the phone and the
knobs do). "album" replaces MPD's queue with the album's songs.

Refusals, with `{"detail": ...}` in words: 400 (an unknown command, a number that isn't one), 404 (an album or song
the deck doesn't have; no MPD configured), 409 (MPD refused it, seeking with nothing playing, volume with no mixer),
503 (MPD isn't answering).

## Not yet

- Tested against a fake MPD (`tests/test_remote.py`), not a real one or on a Pi.
- The deck's own "Up next" slot on the knobs, and queueing from the phone (approved 2026-10-22, not built).
