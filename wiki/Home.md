# PS2-Servers Wiki

PS2 Servers hosts local network game and file servers for PlayStation 2 homebrew, including **Open PS2 Loader (OPL)**, **RiptOPL**, **Neutrino**, **NHDDL**, **Launchstation**, and **POPStarter**.

Choose a protocol your PS2 loader supports. Running a server mode here does not add that protocol to a console client.

## Four Deployment Shapes

* **Desktop:** Graphical Tkinter launcher for Windows, macOS, and Linux, with a page for each of the seven servers (opened from a side panel on the left; a row of tabs in v0.9.9 and earlier), LAN IP detection, Windows Firewall controls, a game library, RetroAchievements support and built-in updates.
* **Core:** Headless Python CLI (`python ps2servers.py serve <mode>`) for terminals, systemd units, and containers.
* **Edge:** Static native Go binary targeting OpenWrt routers, Raspberry Pi, NAS appliances, Docker and minimal Linux hosts (`UDPFS`, guest `SMBv1`, `UDPBD`, and Web UI).
* **Android (`PS2Servers-android.apk`):** Pure Kotlin app for Android 5.0 (API 21) or newer phones and tablets supporting home Wi-Fi LAN, hotspot, USB-Ethernet tethering, and Mobile Data internet sharing for PS2 online play.

See [[Editions]] for a full feature comparison.

## Protocol & Default Port Reference

| Protocol | Transport & Port | Share Source | Primary PS2 Clients | Guide |
| --- | --- | --- | --- | --- |
| UDPFS | UDP `62966` (`0xF5F6`) + data port | Folder (`DVD/`, `CD/`) or block image | NHDDL, Neutrino, RiptOPL | [[UDPFS]] |
| SMBv1 | TCP `1025` (Desktop/Android) / `1111` (Core/Edge) | Games folder (share `games`) | OPL, RiptOPL, Launchstation, POPStarter | [[SMB]] |
| SMBv2 / SMBv3 | TCP `1445` (or root `445` redirect) | Games folder (share `games`) | Neutrino (`usmb2`, `bsd-smb`), RiptOPL, Launchstation | [[SMB]] |
| HTTP | TCP `1100` | Games folder (`legacy-flat` / `riptopl-path-aware`) | OPL-HTTP, RiptOPL | [HTTP & NFSv4](HTTP-and-NFS) |
| NFSv4 | TCP `2049` | Games folder (export `/`) | Neutrino, RiptOPL, Launchstation (`unfs4`) | [HTTP & NFSv4](HTTP-and-NFS) |
| UDPBD | UDP `48573` (`0xBDBD`) | Single `.iso`/`.img`, raw drive, or Virtual exFAT folder | OPL, Neutrino | [[UDPBD]] |

## Quick Downloads Overview

Download the latest stable release from [GitHub Releases](https://github.com/NathanNeurotic/PS2-Servers/releases/latest). The newest pre-release on the releases page is the current development build: newer, but less tested. Check the release description table for the exact files in each release.

| Platform | Package / Asset | Notes |
| --- | --- | --- |
| Windows 10/11 (64-bit) | `PS2Servers-windows-x64-portable.zip` (or `PS2Servers-windows-x64.zip`) | Recommended portable folder build avoids single-file extraction |
| Windows 7 / 8 / 32-bit | `PS2Servers-windows-x86-portable.zip` (or `PS2Servers-windows-x86.zip`) | Python 3.8 build tested against Windows 7 CRT rules |
| Linux x86_64 | `PS2Servers-linux-x64`, `PS2Servers-linux-x64-portable.tar.gz`, `PS2Servers-x86_64.AppImage` | Portable archive works when `/tmp` mounts `noexec` |
| macOS | `PS2Servers-macos-arm64.zip` / `PS2Servers-macos-x64.zip` | Apple Silicon and Intel builds |
| Android 5.0+ Phone / Tablet | `PS2Servers-android.apk` | Universal APK (ARM64, ARMv7, x86, x86_64) |
| Routers, Pi, NAS, SBCs | `PS2ServersEdge-<version>-<target>` | See [Downloads & Releases](Downloads-and-Releases) and [Edge & OpenWrt](Edge-and-Routers) |
| Docker / Unraid (Linux amd64, arm64) | `ghcr.io/nathanneurotic/ps2-servers` | Core image with every server and CHD, published with each tagged release starting with the first release after v0.9.9. See [Editions](Editions#docker-image) |
| Docker / Unraid, small hosts | `ghcr.io/nathanneurotic/ps2-servers-edge` | Edge image, published the same way. See [Edge & OpenWrt](Edge-and-Routers) |
| Source Archive | `PS2Servers-source.zip` | Full repository source snapshot |

## Related Documentation

* [[Troubleshooting]]
* [Android App & PS2 Mobile Data Internet Setup](Android-and-Mobile-Data)
* [Downloads, Checksums & Attestations](Downloads-and-Releases)
* [RetroAchievements & Library Indexing](RetroAchievements-and-Library)
* [Antivirus False Positives & Verification](Security-and-Verification)
* Official GitHub Pages site: https://nathanneurotic.github.io/PS2-Servers/
