"""Run the player: python -m piplayer [--music DIR] [--player auto|mpd|sim] [--window] [--scale 2]"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time

import pygame

from . import config
from .knobs import KNOB, from_key
from .config import CODE_FILE
from .library import Library
from .player import MpdPlayer, make_player
from .scope import FifoSource, SynthSource
from . import ui
from .ui import H, App
from .plays import Plays
from .verify import Verifier
from .watch import DriveWatch
from .wave import Waves


def parse(argv=None):
    ap = argparse.ArgumentParser(prog="piplayer", description="Knob-driven music player for a 480x320 screen.")
    ap.add_argument(
        "--config", help="TOML settings file (default: ~/.config/piplayer/config.toml, then /etc/piplayer.toml)"
    )
    ap.add_argument("--music", help="music folder (overrides music_dir)")
    ap.add_argument(
        "--player",
        choices=["auto", "mpd", "sim"],
        default="auto",
        help="mpd: drive MPD; sim: pretend (no sound); auto: MPD if it answers (default)",
    )
    ap.add_argument("--window", action="store_true", help="run in a window instead of full screen")
    ap.add_argument("--scale", type=float, help="drawing scale; 0 fits the screen (default), 2 suits a Retina Mac")
    ap.add_argument("--no-gpio", action="store_true", help="keyboard only, even on a Pi")
    ap.add_argument("--rescan", action="store_true", help="ignore the library cache and read every album again")
    ap.add_argument("--width", type=float, help="layout width in units (height is 320); 533 is the deck's 800 x 480")
    ap.add_argument("--appearance", choices=["light", "dark"], help="light or dark, with nothing playing")
    ap.add_argument("--shots", metavar="DIR", help="save a PNG of each screen to DIR and quit")
    return ap.parse_args(argv)


def screen_attached(drm="/sys/class/drm"):
    """True if a screen is plugged in, False if none is, None where the kernel doesn't say (a Mac).
    SDL's kmsdrm gives up ("kmsdrm not available") when no screen is connected, so the Pi waits on this first."""
    found = None
    for status in glob.glob(os.path.join(drm, "card*-*", "status")):
        if "Writeback" in status:  # the Pi's writeback connector always says "unknown"; it isn't a screen
            continue
        try:
            with open(status) as f:
                if f.read().strip() != "disconnected":  # "connected", or "unknown" from panels that can't tell
                    return True
        except OSError:
            continue
        found = False
    return found


def wait_for_screen(every=2.0):
    """Block until a screen is attached (no-op off the Pi), so booting without one waits instead of failing."""
    if screen_attached() is False:
        print("piplayer: no screen connected, waiting for one", flush=True)
        while screen_attached() is False:
            time.sleep(every)
        print("piplayer: screen connected", flush=True)


def main(argv=None):
    a = parse(argv)
    cfg = config.load(a.config)
    root = os.path.abspath(os.path.expanduser(a.music or cfg["music_dir"]))
    received = os.path.abspath(os.path.expanduser(cfg["received_dir"]))  # albums sent to the deck
    cache = os.path.join(os.path.expanduser(cfg["cache_dir"]), "library.json")
    if a.rescan and os.path.exists(cache):
        os.remove(cache)

    if a.shots:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    disp = cfg["display"]
    window = a.window or not disp["fullscreen"] or bool(a.shots)
    if not window:
        wait_for_screen()
    pygame.init()
    if window:
        k = a.scale or disp["scale"] or 1
        ui.set_width(a.width or disp.get("width") or 480)
        W = ui.W
        # a high-DPI window on a Retina Mac: draw at the screen's real pixels rather than letting macOS stretch a
        # half-size picture (which blurs the text); k becomes pixels per screen unit
        win = pygame.Window("Deck", (round(W * k), round(H * k)), allow_high_dpi=True)
        screen = win.get_surface()
        k *= screen.get_width() / win.size[0]
        flip = win.flip
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        sw, sh = screen.get_size()
        # the layout's height is H; its width follows the screen's shape (800 x 480: 533 units), unless set
        k = a.scale or disp["scale"] or sh / H
        ui.set_width(a.width or disp.get("width") or sw / k)
        W = ui.W
        k = min(k, sw / W)
        pygame.mouse.set_visible(False)
        pygame.display.set_caption("Deck")
        flip = pygame.display.flip
    canvas = pygame.Surface((round(W * k), round(H * k)))
    off = ((screen.get_width() - canvas.get_width()) // 2, (screen.get_height() - canvas.get_height()) // 2)

    from .look import read_appearance

    appearance = read_appearance(
        None if a.shots else os.path.join(os.path.dirname(cache), "look.json"),
        a.appearance or disp.get("appearance", "light"),
    )

    # library: say what's happening while a first scan of a big drive runs
    def progress(n, total):
        if n % 10 and n != total:
            return
        pygame.event.pump()
        reading_screen(canvas, k, n, total, appearance)
        screen.blit(canvas, off)
        flip()

    if not os.path.isdir(root):
        print(f"piplayer: no music folder at {root}; set music_dir or pass --music", file=sys.stderr)
    lib = Library.scan(root, cache, progress, received)

    mpd = cfg["mpd"]
    player = make_player(
        "sim" if a.shots else a.player, lib, mpd["host"], mpd["port"], mpd["drive_uri"], mpd["received_uri"]
    )
    if isinstance(player, MpdPlayer):
        if lib.changed:
            player.update_database()
        scope = FifoSource(os.path.expanduser(cfg["mpd"]["fifo"]))
    else:
        scope = SynthSource()
    print(f"piplayer: {len(lib.albums)} albums from {root}; player: {type(player).__name__}", file=sys.stderr)

    knobs = None
    if cfg["knobs"]["gpio"] and not a.no_gpio and not a.shots:
        try:
            from .knobs import GpioKnobs

            knobs = GpioKnobs(cfg["knobs"]["left"], cfg["knobs"]["right"], cfg["knobs"]["flip"])
        except Exception as e:  # not a Pi, or gpiozero missing: the keyboard still works
            if os.path.exists("/proc/device-tree/model"):
                print(f"piplayer: GPIO knobs unavailable ({e}); using the keyboard", file=sys.stderr)

    plays = Plays(
        None if a.shots else os.path.join(os.path.dirname(cache), "plays.json"),
        None if a.shots else os.path.join(os.path.dirname(cache), "phone-plays.json"),
    )  # Most listened (plays.py)
    code_file = os.path.join(os.path.dirname(os.path.expanduser(cfg["phone"]["pairings"])), CODE_FILE)
    room = None
    if isinstance(player, MpdPlayer):  # Home's Room correction switch (piplayer/room/chain.py)
        from .room.chain import Chain, Mpd

        room = Chain(cfg["room"], cfg["room"]["state"], mpd=Mpd(cfg["mpd"]["host"], int(cfg["mpd"]["port"])))
    look_file = os.path.join(os.path.dirname(cache), "look.json")  # light or dark (look.py)
    from . import look
    from .colours import FILE as COLOURS, Chosen

    look.chosen = Chosen(os.path.join(os.path.dirname(code_file), COLOURS))  # colours chosen on desktop flacmn
    # songs' shapes for Now playing's scrubber (wave.py), kept beside the library cache
    waves = Waves(None if a.shots else os.path.join(os.path.dirname(cache), "waves"))
    app = App(
        lib,
        player,
        scope,
        canvas,
        k,
        disp["idle"],
        plays,
        code_file,
        room,
        None if a.shots else look_file,
        a.appearance or disp.get("appearance", "light"),
        waves=waves,
    )
    app.name = cfg.get("name") or ""
    app.pairings_file = os.path.expanduser(cfg["phone"]["pairings"])
    app.phone_port = int(cfg["phone"]["port"])  # Home says the address with the pairing code
    if a.shots:
        return shots(app, player, scope, canvas, a.shots)
    verifier = Verifier(os.path.join(os.path.dirname(cache), "verify.json"))  # "verified" beside Hi-res (verify.py)
    verifier.start(lib, lib.sigs)

    watch = DriveWatch(root, cache, received=received).start()  # a drive plugged in, albums copied or sent: read again
    clock = pygame.time.Clock()
    t0 = time.monotonic()
    try:
        while True:
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT or (
                    ev.type == pygame.KEYDOWN
                    and ev.key == pygame.K_q
                    and ev.mod & (pygame.KMOD_CTRL | pygame.KMOD_META)
                ):
                    return 0
                if ev.type in (pygame.KEYDOWN, pygame.KEYUP):
                    ev = from_key(ev) or ev
                if ev.type == KNOB:
                    handle(app, ev)
            app.reading = watch.status
            if fresh := watch.take():
                app.replace_library(fresh)
                verifier.start(fresh, fresh.sigs)
                if isinstance(player, MpdPlayer) and fresh.changed:
                    player.update_database()
            player.poll()
            pump(scope, player)
            app.frame(time.monotonic() - t0)
            screen.blit(canvas, off)
            flip()
            clock.tick(disp["fps"] if app.cur["v"] == "now" else 30)
    except KeyboardInterrupt:
        return 0
    finally:
        verifier.stop()
        watch.stop()
        player.close()
        if knobs:
            knobs.close()
        if hasattr(scope, "close"):
            scope.close()
        pygame.quit()


def handle(app: App, ev):
    {
        ("R", "turn"): lambda: app.right_turn(ev.d),
        ("R", "push"): app.right_push,
        ("R", "hold"): app.right_hold,
        ("L", "turn"): lambda: app.left_turn(ev.d),
        ("L", "push"): app.left_push,
        ("L", "down"): app.left_down_,
        ("L", "up"): app.left_up,
    }[(ev.knob, ev.action)]()


def reading_screen(canvas, k: float, n: int, total: int, appearance: str = "light") -> None:
    """The start-up screen while the library is read: off-white (charcoal in dark), and how far the read has got, in
    Plex Mono."""
    from .look import PLAIN, TINT70, Ink, hexc
    from .ui import Gfx

    canvas.fill(hexc(PLAIN[appearance]))
    c = TINT70 if appearance == "light" else Ink(PLAIN["dark"]).ink2
    Gfx(canvas, k).text(f"Reading {n} of {total} albums…", ui.W / 2, H / 2, 11, c, align="center", mono=True)


def pump(scope, player):
    if isinstance(scope, SynthSource):
        al = player.current_album
        scope.pump(
            player.playing,
            player.album or 0,
            player.track,
            player.pos,
            player.volume,
            bool(al and al.quality == "lossy"),
        )
    else:
        scope.pump(player.playing)


def shots(app: App, player, scope, canvas, out: str) -> int:
    """Each screen, as a PNG: for checking layouts without a display."""
    os.makedirs(out, exist_ok=True)

    def snap(name, frames=1):
        for _ in range(frames):
            player.poll()
            pump(scope, player)
            app.frame(3.0)
        pygame.image.save(canvas, os.path.join(out, name + ".png"))

    n = len(app.lib.albums)
    if n:
        player.play_album(min(1, n - 1), 0)
        player._pos = 42.0
    reading_screen(canvas, app.g.k, 40, 138, app.appearance)  # the start-up screen, a first read under way
    pygame.image.save(canvas, os.path.join(out, "0-start.png"))
    app.stack = [{"v": "home", "i": 1}]
    snap("1-home")
    app.stack = [{"v": "home", "i": 0}, {"v": "now", "i": 0}]
    if n:  # the scrubber with the song's shape, read now
        a = player.current_album
        path = app.lib.full(a.tracks[player.track].path)
        app.waves.have[path] = app.waves.load(path)
        player._pos = min(42.0, a.tracks[player.track].dur * 0.4)
    snap("2-now-playing", 30)
    app.scope_tab = app.xy = True
    snap("3-now-playing-scope", 30)
    app.scope_tab = app.xy = False
    app.stack = [{"v": "home", "i": 1}, {"v": "artists", "i": min(12, max(0, len(app.artists()) - 1))}]
    snap("4a-artists")
    if n:
        app.stack.append({"v": "artist", "ar": app.stack[-1]["i"], "i": 0})
        snap("4a-artist")
    app.stack = [{"v": "home", "i": 2}, {"v": "albums", "i": min(30, max(0, n - 1))}]
    snap("4-albums")
    if n:
        app.stack.append({"v": "album", "al": min(4, n - 1), "i": 1})
        snap("5-album")
    app.stack = [{"v": "home", "i": 3}, {"v": "stats", "i": 0}]
    snap("6-stats")
    pygame.quit()
    print(f"piplayer: screens saved to {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
