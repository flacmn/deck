# Hardware notes

Working notes for the build, started 2026-10-12; the two models added 2026-10-21. Nothing here has been tried on real hardware yet; check each part as it arrives. The music drive is mounted at `/mnt/music`, by `/etc/fstab` with `nofail`.

**One deck since 2026-11-16 (owner):** a Raspberry Pi 4 with the Raspberry Pi DAC Pro
(`install.sh --mpd-conf --audio rpi-dacpro`), with streaming and room tuning. The two models below are kept as history.

## Two models (owner, 2026-10-21; replaced by one deck, 2026-11-16)

**flacmn deck**, the normal model (the lowest cost: line out to an aux input, a display, no streaming) and **flacmn deck pro**, the premium model (better sound,
streaming to the phone, costs kept down). Board prices were checked in October 2026: Raspberry Pi raised the 2 GB
Pi 4 and Pi 5 to $67.50 and $77.50 on 1 October; the 1 GB boards ($35 and $45) and the Zero 2 W ($15) didn't
change. Other prices are estimates: single-unit retail, and buying 50 or more from the makers. Replace them with
real quotes.

| | **flacmn deck** (normal) | **flacmn deck pro** (premium) |
|---|---|---|
| **Board** | Raspberry Pi Zero 2 W | Raspberry Pi 4, 1 GB |
| **Audio** | PCM5102A DAC board, 3.5 mm line out | Raspberry Pi DAC Pro: RCA line out, headphone amp, hardware volume |
| **Display** | 3.5″ HDMI, 480 × 320, mini-HDMI adapter | 3.5″ HDMI, 480 × 320, micro-HDMI adapter |
| **Knobs** | 2 × bare EC11 encoders, plastic caps | 2 × Alps or Bourns encoders, aluminium knobs |
| **Enclosure** | 3D-printed | extruded aluminium box (e.g. Hammond 1455), printed front panel |
| **Power** | 5 V 2.5 A micro-USB supply | official Raspberry Pi USB-C 15 W supply |
| **System card** | 8 GB microSD | 8 GB microSD |
| **Music storage** | the owner's USB stick, via an OTG adapter | the owner's USB stick, SSD or hard drive, on USB 3 |
| **Network** | 2.4 GHz Wi-Fi only | Wi-Fi and Ethernet |
| **Streaming to the phone** | no | yes, at home and away from home |
| **Parts, single unit** | ~$69–74 | ~$134–153 |
| **Parts, bulk (50+)** | ~$50–53 | ~$107–118 |
| **Suggested price** | **$89–99** | **$229–249** |
| **Install** | `install.sh --mpd-conf --audio dac-zero --no-phone` | `install.sh --mpd-conf --audio rpi-dacpro` (not yet tried on a board) |

The same on both: the screens and UI, the knobs' layout, the oscilloscope, the quality badges, and line-out audio
from a real DAC.

### Normal: parts

| Part | Choice | Single | Bulk |
|---|---|---|---|
| Board | Raspberry Pi Zero 2 W (solder a $0.50 header; the pre-soldered Zero 2 WH is $2–3 more) | $15 | $15 |
| Audio | PCM5102A I2S DAC board with a 3.5 mm jack (the common purple GY-PCM5102) | $5 | $3 |
| Display | 3.5″ HDMI screen, 480 × 320, powered by USB (not one that sits on the pin header) | $25–30 | $18–21 |
| Display cable | mini-HDMI to HDMI adapter or short cable | $3 | $1.50 |
| Knobs | 2 × bare EC11 encoders with push switch, plastic caps | $3 | $1.50 |
| System card | 8 GB microSD, A1-rated (the system takes ~3 GB) | $4 | $2 |
| Power | 5 V 2.5 A micro-USB supply (also feeds the screen if it takes power from the Pi) | $5 | $4 |
| Music port | micro-USB OTG adapter (to USB-A) | $2 | $0.60 |
| Enclosure | 3D-printed | $5 | $3 |
| Wiring | jumper wires | $2 | $1 |
| **Total** | | **~$69–74** | **~$50–53** |

### Premium: parts

| Part | Choice | Single | Bulk |
|---|---|---|---|
| Board | Raspberry Pi 4, 1 GB (1 GB is plenty: the player peaks at ~56 MB; the 2 GB is now $67.50) | $35 | $35 |
| Audio | Raspberry Pi DAC Pro (PCM5242; RCA, headphone amp, balanced output, hardware volume) | $25–30 | $22–25 |
| Display | 3.5″ HDMI screen, 480 × 320 | $25–30 | $18–21 |
| Display cable | micro-HDMI adapter | $3 | $2 |
| Knobs | 2 × Alps or Bourns encoders, aluminium knobs | $12–16 | $8–10 |
| Enclosure | extruded aluminium box, drilled, with a printed front panel | $20–25 | $12–15 |
| Power | official Raspberry Pi USB-C 15 W supply (clean power matters with a good DAC) | $8 | $7 |
| System card | 8 GB microSD, A1-rated | $4 | $2 |
| Wiring | jumper wires (the knobs) | $2 | $1 |
| **Total** | | **~$134–153** | **~$107–118** |

**Why these choices:**
- **An 8 GB system card is enough.** The player's code is ~2 MB and its Python libraries ~130 MB (numpy and pygame,
  measured 2026-10-21); with Raspberry Pi OS Lite and MPD the system is about 3 GB. The music lives on the owner's
  USB drive, not the card. 8 GB cards cost only ~$1 less than 16 GB and are getting harder to find; if they're
  scarcer or slower than 16 GB at the time of ordering, take 16 GB. Buy A1-rated cards from a known brand: a cheap
  card that fails is the commonest Pi fault.
- **The Zero 2 W is the cheapest board that runs the player.** Measured on a 2.1 GHz Xeon (2026-10-21): the
  start-up wordmark 4 ms a frame, the oscilloscope 0.6 ms, the home and album screens under 0.5 ms, 56 MB of memory
  at peak. A Zero 2 W core is roughly 10–15× slower: about 20 frames a second for the start-up wordmark (it lasts a
  few seconds) and well over the 60 the scope asks for, in a quarter of its 512 MB. **Measure on a real Zero before
  committing.** The original Pi Zero and Zero W are about a quarter of a Zero 2 W's speed: too slow.
- **A DAC board on the normal model, not a jack.** The Zero 2 W has no audio jack, and a PCM5102A board is the
  cheapest way out. It's a real DAC, so it sounds clearly better than the Pi 4's jack (which is made from PWM:
  hiss at low volume, hi-res converted down). The Pi's own PWM audio through a few resistors would save ~$3 and
  sound like that jack: not worth it. The Pi 3A+ ($25) has a jack, but the same PWM one.
- **An HDMI screen on both,** not a cheaper SPI panel (~$10–13): an SPI panel needs display-driver work, manages
  only 13–25 frames a second, and has to be wired rather than stacked. The HDMI screen costs ~$18 more and just
  works. It must be powered by USB, not sit on the pin header, which the DAC and knobs need.
- **The Raspberry Pi DAC Pro on the premium,** rather than a HiFiBerry: cheaper ($25–30 against $35–46), as good a
  chip, a headphone amp and balanced outputs, and Raspberry Pi's own product (one brand for the "Powered by
  Raspberry Pi" programme). Over the PCM5102A, the gain is in the board around the chip: cleaner power, a better
  output stage, RCA, and hardware volume, so the sound reaches the amplifier unaltered.
- **The Pi 4 on the premium,** not a Zero 2 W with the DAC Pro (which would sound the same and save ~$20): Ethernet,
  USB 3 with power for a hard drive, and no supply shortage, which streaming needs.
- **An extruded aluminium box:** looks and feels premium for a fraction of a machined case, and shields the audio.

**What the Zero 2 W lacks, and how the normal model covers it:**
- One micro-USB data port, which can't power a hard drive: a USB stick or an SSD (or a powered hub), or a large
  microSD card.
- Mini-HDMI and no DSI connector: an HDMI screen with a mini-HDMI adapter.
- 2.4 GHz Wi-Fi only, no Ethernet: fine, since the normal model doesn't stream.
- Supply: in 2026 the Zero 2 W has been hard to find (a shortage of chip substrates), though its price held. Check
  stock before planning a production run.

**Other boards and DACs:** `--audio dac-zero` uses the `hifiberry-dac` overlay (plain PCM5102A boards, HiFiBerry
DAC+ Zero and MiniAmp); `--audio hifiberry` uses `hifiberry-dacplus` (HiFiBerry DAC+ Standard and Pro, which also
work on a Zero, overhanging it). For another HiFiBerry board, set `HIFIBERRY_OVERLAY` when running
`deploy/audio.sh`. The Pi 4's jack (`--audio jack`) is for development only. Check HiFiBerry's terms before reselling
their boards in a kit, and each board's EMC and RoHS paperwork for the kit's compliance.

## Wiring the normal model's DAC

The PCM5102A board → the Zero's header (physical pin numbers):

| DAC pin | Pi pin |
|---|---|
| VIN | pin 2 (5 V) |
| GND | pin 6 |
| BCK | pin 12 (GPIO 18) |
| LCK / LRCK | pin 35 (GPIO 19) |
| DIN | pin 40 (GPIO 21) |
| SCK | GND (pin 9), or the board's own SCK solder bridge |

The board's four option pads or jumpers (H1L–H4L): FLT, DEMP and FMT low, **XSMT high**. XSMT is the soft mute: if
it's low the board stays silent, the commonest reason these boards make no sound. Bare pads need a blob of solder,
or a wire from XSMT to 3.3 V (pin 1). Check with `aplay -l` (it lists `sndrpihifiberry`) and
`speaker-test -c2 -t wav`.

## The screen: avoid a plain SPI panel if you can

The cheap 3.5″ 480 × 320 panels that sit on the GPIO header (Waveshare 3.5″ (A)/(B) and the many ILI9486 clones) are **SPI** displays. That causes three problems here:

1. **Frame rate.** A full 480 × 320 frame at 16 bits is about 2.5 Mbit. At the usual 32 MHz SPI clock that's roughly 13 frames a second, or perhaps 25 if the panel survives a faster clock. The oscilloscope wants 30–60.
2. **Drivers.** The old guides use the `fbtft` framebuffer (`/dev/fb1`), and SDL2 can't draw to that. You need a KMS/DRM driver for the panel, so it shows up as `/dev/dri/card*` (on Bookworm, some panels have one, such as the `piscreen` overlay or `panel-mipi-dbi-spi` with a firmware file). Check before buying.
3. **Pins.** They cover the whole header and use GPIO 24 and 25 (and 17 for touch), which clash with a DAC HAT stacked on the same header.

Better options, in order:
- **DSI** (the ribbon connector). There are few 480 × 320 DSI panels, but larger ones work at any size; the UI scales to fit.
- **HDMI** 3.5″ 480 × 320 panels (Waveshare sells one): full frame rate, and no GPIO pins used.
- **DPI** (parallel RGB) panels: fast, but they use most of the GPIO pins, including the I2S pins a DAC needs. Not compatible with a DAC HAT.

The UI draws a 480 × 320 layout and scales it to whatever the display is, centred, so the choice doesn't change the code.

## Wiring the knobs

The defaults in `config.example.toml` use BCM pin numbers. They avoid I2S (18–21), I2C (2, 3), SPI (7–11) and the SPI-panel pins (17, 24, 25):

| Knob | A (CLK) | B (DT) | Switch (SW) | Header pins (A, B, SW) |
|---|---|---|---|---|
| Left: volume, play/pause | GPIO 5 | GPIO 6 | GPIO 13 | 29, 31, 33 |
| Right: scroll/seek, select, hold to go back | GPIO 22 | GPIO 23 | GPIO 27 | 15, 16, 13 |

Common ground (for example, pin 39) to each encoder's GND, or C on a bare EC11. On KY-040 modules, connect **+ to 3.3 V (pin 1 or 17), never 5 V**; the module's pull-ups would put 5 V on the GPIO pins. Bare EC11s need no supply: the Pi's internal pull-ups are enabled by the software.

If a knob turns the wrong way, swap its A and B wires, or set `flip = true` (which flips both).

## MPD and the oscilloscope

- MPD plays to the DAC, and also writes a copy at 44.1 kHz/16-bit to `/tmp/mpd.fifo`, which the scope reads. The DAC output is unaffected; only the scope's copy is resampled.
- `mixer_type "software"` gives volume control on any DAC, but means the output isn't bit-perfect. A HiFiBerry DAC+ has a hardware mixer (`mixer_type "hardware"`, `mixer_control "Digital"`). With `mixer_type "none"` the volume knob does nothing, and the UI hides the volume readout.
- MPD's `music_directory` and piplayer's `music_dir` must be the same folder: piplayer asks MPD to play files by their path relative to it.

## Hardware compliance

The plan is two kits, the normal model and the premium model, with the software free (see `spcmn/plans/PLANS.md`, product 4, and `spcmn/plans/player-streaming-business-case.md`). None of this build is for sale yet.
