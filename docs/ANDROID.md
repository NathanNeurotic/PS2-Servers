# PS2 Servers for Android

PS2 Servers for Android (`PS2Servers-android.apk`) is a native Kotlin app for
Android 5.0 (API 21) and newer phones or tablets. It lets a PlayStation 2 load
games from your device over home Wi-Fi, a phone Wi-Fi Hotspot, or USB-Ethernet
tethering, and can share the phone's Mobile Data connection for PS2 online play.

> **Validation scope:** All seven protocol engines, storage providers, and NAT
> helper commands pass host JVM unit tests and Android Lint (`API 21+`), and the
> signed release APK is verified on a Samsung Galaxy S25 running Android 17 (UI,
> foreground service locks, folder selection, and live Wi-Fi serving on SMBv1
> TCP `1025` and UDPFS UDP `62966`). Physical PlayStation 2 console streaming
> has not run yet.

## Screenshots

| Game Servers (Active) | Network &amp; Mobile Data | Storage &amp; Images | Setup Guide &amp; RiptOPL |
| :---: | :---: | :---: | :---: |
| <img src="assets/android/android-servers.png" width="200" alt="Game Servers tab running UDPFS and SMBv1"> | <img src="assets/android/android-network.png" width="200" alt="Network and Mobile Data tab"> | <img src="assets/android/android-storage.png" width="200" alt="Storage and Images tab"> | <img src="assets/android/android-riptopl.png" width="200" alt="Setup Guide and RiptOPL Config Generator"> |

## Download & verify

Download **`PS2Servers-android.apk`** from
[GitHub Releases](https://github.com/NathanNeurotic/PS2-Servers/releases)
(both tagged releases and rolling `main` pre-releases attach it). One universal
APK covers ARM64, ARMv7, x86, and x86_64 Android 5.0+ devices with no runtime
downloads or telemetry.

Verify integrity against the release's checksums and provenance attestation:

```sh
# Tagged releases (for example v0.9.7):
sha256sum -c PS2Servers-android.apk.sha256.txt

# Rolling main pre-releases:
sha256sum -c SHA256SUMS.txt --ignore-missing

gh attestation verify PS2Servers-android.apk -R NathanNeurotic/PS2-Servers
```

To install, copy `PS2Servers-android.apk` to the device and open it (or run
`adb install -r PS2Servers-android.apk` over USB debugging).

To update, open About > **Check for updates**. The app asks GitHub for the
latest stable release, downloads the APK, checks it against the published
SHA-256, and hands it to Android's installer. The first time, Android asks you
to allow installs from PS2 Servers. Android only accepts the update when it is
signed with the same key as the installed app, so an APK built yourself or a
debug APK must be uninstalled first. Running servers stop while it installs;
your settings are kept.

## Shared games folder

1. Open **PS2 Servers** and grant the notification prompt (Android 13+) so the
   foreground status bar stays visible while playing.
2. Open the **Storage** tab (or tap **Storage** on the Games Root banner) and
   tap **Choose Folder (SAF)** to select the parent folder containing your
   uppercase `DVD/` and `CD/` subfolders.
3. Alternatively, expand **Fallback Path & App Media Folder** to enter a direct
   directory path or tap **Use App Folder** (`<app-external-files>/PS2Games`).

The navigation drawer and bottom bar organize controls into dedicated **Servers**,
**Network** (LAN IP & Mobile Data sharing), **Storage**, **Terminal**, **Setup
Guide & RiptOPL** (built-in `RiptOPL` config snippet generator), and **About**
pages.

Compression & image formats on Android:

- **ISO / CSO / ZSO:** served natively, with transparent CSO/ZSO `.iso`
  decompression enabled by default for UDPFS and HTTP (optional for SMBv1).
- **CHD:** served as a plain `.iso` over UDPFS, HTTP and (with its option on)
  SMBv1, decoded by the same `libchdr` the desktop uses. A CD CHD is served as
  one `.iso` of its data; the `.cue`/`.bin` view of a multi-track CD CHD is
  Desktop/Core only.
- **UDPBD:** serves your chosen Games Folder as a **Virtual exFAT** drive
  automatically, or a single raw `.iso`/`.img` file selected via SAF or path.

**Game Library** (Storage page) lists the images in `DVD/` and `CD/` with their
title, size, format and the ID in the file name, with a search box. Tap a game
to read its disc ID from the disc itself (`SYSTEM.CNF` and the program it
names), the same check the desktop **Inspect disc IDs** runs; a mismatch with
the file name is shown. It is read-only and keeps nothing: importing images,
artwork conversion, and editing titles or IDs are Desktop only.

**RetroAchievements** (experimental, off by default) is the last card on the
Servers page. It runs the desktop's achievement engine (`xeRAbora` mode) on UDP
port `18194` for achievement-enabled RiptOPL builds. Start it, tap **Open
Achievement Account** and sign in on the page that opens in the phone's
browser; that page is on the phone only (`127.0.0.1:18196`). The sign-in is
kept in the app's private storage. The app talks to `retroachievements.org`
only while this server is running. Not on Android: unlock sounds, `Caduceus`
mode, the OBS/stream files, the network gamepad and Discord Rich Presence. It
has not yet been tested on a phone or with a real PS2.

**Session Summary** (off by default, in each server's settings except NFS)
prints one `SESSION` line per console in the Terminal page when the console has
been quiet for a minute or the server stops. It is the same line the desktop
servers print; see [HTTP: Session summary](HTTP.md#session-summary-opt-in).

## Supported servers & port 445

| Server | Protocol | Default Port | PS2 Client Targets |
| --- | --- | --- | --- |
| UDPFS | UDP | `62966` (`0xF5F6`) | NHDDL, Neutrino, RiptOPL (`Auto` / `Standard` / `Modulo`) |
| SMBv1 | TCP | `1025` | OPL, POPStarter, Launchstation (`share`: `games`, `user`: `guest`) |
| SMBv2 | TCP | `1445` | RiptOPL, Launchstation (dialect `2.0.2`–`2.1`) |
| SMBv3 | TCP | `1445` | Neutrino SMB (`usmb2`) and Windows 11 clients, both of which need TCP 445 (dialect `3.0.2`, `IPC$` `srvsvc`) |
| HTTP | TCP | `1100` | OPL-HTTP (`legacy-flat`) and RiptOPL (`riptopl-path-aware`) |
| NFSv4 | TCP | `2049` | `unfs4` (Neutrino, RiptOPL, Launchstation `nfs:`) |
| UDPBD | UDP | `48573` (`0xBDBD`) | OPL and Neutrino UDPBD (`Virtual exFAT` or raw `.iso`/`.img`) |

Android prevents unprivileged apps from binding TCP port `445`.

- **Unrooted devices:** keep `SMBv1` on `1025` and `SMBv2`/`SMBv3` on `1445` and
  set that custom port in OPL/RiptOPL/Launchstation, or use `UDPFS` (`62966`),
  `HTTP` (`1100`), `NFSv4` (`2049`), or `UDPBD` (`48573`).
- **Rooted devices:** open **Settings** on an SMB card and check **Redirect TCP
  445 -> Port (requires root)**. Starting the server installs an `iptables` NAT
  `REDIRECT` from TCP `445` to the unprivileged bound port and removes it on
  stop.

## Home Wi-Fi LAN & background locks

When your phone and PS2 share the same home Wi-Fi router (disable AP/Client/Guest
isolation so Wi-Fi and wired LAN ports can reach each other and pass UDP
broadcasts), `NetworkAddressHelper` surfaces your LAN IPv4 address. Starting any
server runs `Ps2ServerService` in the foreground with a persistent notification,
`PARTIAL_WAKE_LOCK`, `WifiLock`, and `MulticastLock` (for `UDPFS`/`UDPBD`
discovery).

## Connecting the PS2 to Mobile Data internet

Use the **PS2 Internet (Mobile Data)** card to give the PS2 internet access over
your phone's cellular connection (DNAS / community DNS / online multiplayer) while
serving games at the same time:

1. **Unrooted Android 11+ (USB-Ethernet tethering):** Connect a USB-Ethernet
   adapter between your phone and the PS2 Ethernet port, tap **Open Hotspot &
   Tethering**, and turn on **Ethernet tethering**. In PS2 Network Configuration
   (`NETCNF`), pick **Auto (DHCP)** — or enter the static IP, Subnet Mask,
   Gateway, and Primary DNS printed in the **PS2 Internet (Mobile Data)** card.
2. **Unrooted Android 5.0+ (Wi-Fi Hotspot + bridge):** Enable Android's **Wi-Fi
   Hotspot**, connect a travel router or Wi-Fi-to-Ethernet bridge wired to the
   PS2, and configure PS2 `NETCNF` using the card's DHCP or Static guidance.
3. **Custom PS2 Online DNS (optional):** Type a community revival DNS IPv4 into
   **Custom PS2 DNS** so the `NETCNF` summary and optional NAT rule route DNS
   lookups there while keeping local LAN traffic on your USB/hotspot subnet.
4. **Rooted Android (Android 5–10 USB-Ethernet OTG or forced DNS):** Toggle
   **Root NAT Bridge** to enable kernel IPv4 forwarding, `iptables MASQUERADE`
   out the active cellular interface (`rmnet*`/`ccmni*`), `FORWARD` rules, policy
   routing, and optional TCP/UDP port `53` `DNAT` redirection to your custom DNS.
