# Listening away from home

*For flacmn deck owners. This is the text the phone app's help and the product page should follow. It's written
ahead of the phone app's side; [phone-streaming.md](phone-streaming.md) says what's built.*

## How it works

Your music stays on the drive plugged into your player, at home. When you're out, the flacmn app on your phone
connects **straight to your player**, over the internet, through your home router. Nothing sits in between.

- **No spcmn server, no account, no subscription.** Your music never passes through us, and we can't see what you
  play. If spcmn disappeared tomorrow, your player and your phone would keep working exactly as they do now.
- **You pair at home, once.** On your home Wi-Fi, open flacmn on your phone, find your player, and type the 6-digit
  code it shows. Pairing only works at home, so nobody outside can pair with your player.
- **It's private.** Away from home, everything between your phone and your player is encrypted. Your phone checks
  it's talking to your own player (it learned your player's unique certificate when you paired), so nothing else
  can pretend to be it.
- **Your router does the connecting.** When the player starts, it asks your router to open one port for it, the
  same way game consoles and video-call apps do (this is called UPnP or NAT-PMP, and most routers have it switched
  on). Your router also tells the player your home's internet address, and your phone remembers it.

## Will it work on my internet connection?

The player checks for you when it starts, and the app shows you the answer in plain words (Settings › Away from
home). There are five possible answers:

| What the player found | What it means |
|---|---|
| **Set up** | Your router opened the port. Turn Wi-Fi off on your phone and tap **Test away from home** to be sure. |
| **Your provider shares your internet address** | Many 5G and 4G home internet services, Starlink, and some fibre providers put several homes behind one internet address. Nothing outside can reach your player. Ask your provider for a public IPv4 address: some give one free, some charge a small fee. |
| **Two routers** | For example your provider's box and your own Wi-Fi system. Set the provider's box to bridge (or modem) mode, or forward the port on it to your own router. |
| **The router didn't open a port** | Turn on UPnP or NAT-PMP in your router's settings, or forward TCP port 8781 to your player by hand. |
| **Turned off** | Away from home is switched off in the player's settings. |

At home, everything works on any connection. Only listening away from home depends on these.

**The real test is from outside.** The player can only see what your router tells it. Turn Wi-Fi off on your
phone (so it uses mobile data) and tap **Test away from home**. If that works, you're done.

## Good to know

- **Your home's address can change.** Internet providers sometimes change it, usually rarely. If it changes while
  you're out, your phone can't find the player until it's next on your home Wi-Fi, when it picks up the new address
  by itself.
- **Mobile data:** CD-quality FLAC uses about 400 MB an hour; hi-res uses more. You can choose a smaller format for
  mobile data in the app's settings.
- **Your home's upload speed** sets the limit. Most home connections easily manage one listener at CD quality.
- **If your player is off, or your home internet is down,** you can't reach it from outside. Albums you've
  downloaded to your phone keep playing.
- **Lost phone?** On your other phone, Settings › Connect to flacmn deck or server lists the phones paired: Remove the
  lost one. Its pairing stops working at once, at home and away.

## For the technically minded

- Port 8780 (plain HTTP) answers only devices on your home network, and is the only place a phone can pair.
- Port 8781 (HTTPS, TLS 1.2 or later, with the player's own certificate) is the one the router sends the connection
  to. The player asks the router for **443** on the outside first (2026-11-26): Wi-Fi at a campus, a hotel or an
  office often lets only web traffic out, and 443 looks like it. Where 443 is taken, 8781 (or the next free port).
  `away_public_port = 0` asks for 8781 only. It serves only paired phones, which present a token given at pairing.
  The player stores only a hash of each token.
- If your router has no UPnP or NAT-PMP, forward TCP 8781 yourself and set `away_address` under `[phone]` in
  `~/.config/piplayer/config.toml` to your home's address or a dynamic-DNS name, with the port.
- **Tailscale**, where the router can't be opened (a shared address, two routers) or you'd rather it weren't: install
  Tailscale on the player and on the phone, signed in to your own account. The player tells the phone its Tailscale
  name (`tailnet` in `/phone/info`), and the phone tries it after the router's way, still pinning the certificate.
  With `away = false` nothing is opened on the router and the encrypted port isn't served; keep `away = true` for
  Tailscale (the router check just says it couldn't open a port).
- **Unpairing a lost phone:** on the phone, Settings › Connect to flacmn deck or server lists the phones paired, with
  Remove; on the player, `python -m piplayer.phone --phones` and `--unpair <id>`.
- On the player, `python -m piplayer.phone --check` prints the same answer the app shows.
