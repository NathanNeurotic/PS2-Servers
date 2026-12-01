# Android App & PS2 Mobile Data Internet Setup

**PS2Servers-android.apk** brings all seven PS2 Servers protocols to Android 5.0 (API 21) and newer phones or tablets so you can load games over home Wi-Fi, Wi-Fi Hotspot, or USB-Ethernet tethering, and share Mobile Data internet with your PlayStation 2.

> **Validation Status:** All seven protocol engines, SAF storage wrappers, and Mobile Data NAT helpers pass 43 host JVM unit tests and Android Lint (`minSdk = 21`, `targetSdk = 35`), and `app-release.apk` passes V1+V2 `apksigner` verification. The signed APK was verified on a Samsung Galaxy S25 running Android 17 (edge-to-edge UI, foreground service locks, folder selection, and live Wi-Fi serving on SMBv1 TCP `1025` and UDPFS UDP `62966`); physical PlayStation 2 console testing has not run yet.

## Screenshots

| Game Servers (Active) | Network &amp; Mobile Data | Storage &amp; Images | Setup Guide &amp; RiptOPL |
| :---: | :---: | :---: | :---: |
| <img src="images/android/android-servers.png" width="200" alt="Game Servers tab running UDPFS and SMBv1"> | <img src="images/android/android-network.png" width="200" alt="Network and Mobile Data tab"> | <img src="images/android/android-storage.png" width="200" alt="Storage and Images tab"> | <img src="images/android/android-riptopl.png" width="200" alt="Setup Guide and RiptOPL Config Generator"> |

## 1. Install & Verify the APK

Download **`PS2Servers-android.apk`** from [Downloads & Releases](Downloads-and-Releases). One pure-Kotlin APK runs on ARM64, ARMv7, x86, and x86_64 Android devices without downloading external runtimes or telemetry.

```sh
adb install -r PS2Servers-android.apk
```

Or transfer the APK to your phone and tap it to install (grant "Install unknown apps" when prompted). Grant the Android 13+ notification permission so the persistent foreground notification stays visible while servers run.

## 2. Choose Your Shared Games Folder

1. Put your PlayStation 2 disc images inside uppercase `DVD/` and `CD/` subfolders under one parent directory (for example `PS2/DVD/GAME.iso`).
2. Tap **Choose Folder (SAF)** in the app and grant persistent Storage Access Framework permission (`ACTION_OPEN_DOCUMENT_TREE`) to that parent folder.
3. Alternatively, type a direct directory path under **Fallback path** or tap **Use App Folder** to serve `<app-external-files>/PS2Games`.

Compression and block-device notes on Android:

* **ISO, CSO, and ZSO:** supported natively. UDPFS serves CSO and ZSO as virtual `.iso` files. HTTP serves CSO as `.iso`, and ZSO too in the RiptOPL path-aware game list (the legacy flat list sends ZSO as it is). SMBv1 can serve CSO as `.iso` when its compression option is on; ZSO is sent as it is.
* **CHD:** served as a plain `.iso` over UDPFS, HTTP, and SMBv1 (with its compression option on), using the same `libchdr` decoder as Desktop. A CD CHD is served as one `.iso` of its data; the `.cue`/`.bin` view of a multi-track CD CHD is Desktop/Core only.
* **Game Library:** the Storage page lists the games in `DVD/` and `CD/` with a search box; tap one to read its disc ID from the disc itself. It is read-only. Importing images, artwork conversion, and editing titles or IDs are Desktop only.
* **Session Summary:** off by default; each server except NFS has the switch. It prints one `SESSION` line per console in the Terminal page, in the same form the desktop servers use.
* **RetroAchievements (experimental):** off by default; the last card on the Servers page. It runs the desktop's achievement engine in `xeRAbora` mode on UDP `18194`. Start it, tap **Open Achievement Account**, and sign in on the page that opens in the phone's browser (that page is on the phone only). The app contacts `retroachievements.org` only while this server runs. Unlock sounds, `Caduceus` mode, stream files, the network gamepad, and Discord Rich Presence are Desktop only. Not yet tested on a phone or with a real PS2.
* **UDPBD:** defaults to **Virtual exFAT**, exposing your Games Folder directly over UDP `48573` without creating a separate disk image file, or switch to **Raw exFAT Disk Image** and pick an `.iso` or `.img` file via SAF or path.

## 3. Server Ports & Port 445 on Unrooted Android

Unprivileged apps on Android cannot bind TCP ports below `1024`.

| Server | Protocol | Default Port | Unrooted Behavior | Rooted Option |
| --- | --- | --- | --- | --- |
| UDPFS | UDP | `62966` | Works unrooted | Same |
| SMBv1 | TCP | `1025` | Set port `1025` in OPL / RiptOPL / Launchstation | Check **Redirect TCP 445 -> Port** (`iptables NAT`) |
| SMBv2 | TCP | `1445` | Set port `1445` and a password (or check **Open Share**) | Check **Redirect TCP 445 -> Port** (`iptables NAT`) |
| SMBv3 | TCP | `1445` | Dialect `3.0.2` (`IPC$` `srvsvc`); set password or **Open Share** | Enables Neutrino `bsd-smb` default port `445` |
| HTTP | TCP | `1100` | Explicit port `1100` (`legacy-flat` or `riptopl-path-aware`) | Same |
| NFSv4 | TCP | `2049` | Export `/`, read-only unless **Allow writes** is enabled | Same |
| UDPBD | UDP | `48573` | Acquires `MulticastLock` for broadcast discovery | Same |

Starting any server launches `Ps2ServerService` in the foreground, acquires a `PARTIAL_WAKE_LOCK` and a low-latency `WifiLock` (`WIFI_MODE_FULL_LOW_LATENCY` on API 29+, `WIFI_MODE_FULL_HIGH_PERF` on API 21–28), and acquires `MulticastLock` while UDPFS or UDPBD runs.

## 4. Home Wi-Fi LAN Mode (Phone on Wi-Fi, PS2 on Router Ethernet)

1. Connect the phone to your main Wi-Fi SSID (5 GHz reduces jitter during FMVs and disc streams) and plug the PS2 into the same router over Ethernet.
2. Disable **AP Isolation** / **Client Isolation** / **Guest Network** settings on the router so Wi-Fi clients and wired LAN ports can exchange packets and UDP discovery broadcasts.
3. Confirm the top **Device IP** banner lists your `wlan0` address, then start the server matching your PS2 loader.

## 5. Connecting the PS2 to Mobile Data Internet

Use the **PS2 Internet (Mobile Data)** card to give the PS2 cellular internet access (DNAS / community DNS / online multiplayer) while continuing to serve games locally on the same link.

### Option A: Unrooted Android 11+ via USB-Ethernet Tethering

1. Connect a USB-Ethernet adapter to your phone and run a standard Ethernet cable to the PS2.
2. Tap **Open Hotspot & Tethering** in the app and enable **Ethernet tethering**.
3. Tap **Refresh** inside **PS2 Internet (Mobile Data)**. The card detects the active `eth*`/`usb*` subnet and prints exact **Auto (DHCP)** and **Static IP** parameters for PS2 Network Config (`NETCNF`):
   * **DHCP mode:** Set PS2 `NETCNF` IP to Auto (DHCP), and either leave DNS on Auto or enter a community PS2 Online DNS manually.
   * **Static mode:** Enter the suggested PS2 IP, Subnet Mask, Gateway (your phone's tether IP), and Primary DNS displayed in the card.

### Option B: Unrooted Android 5.0+ via Wi-Fi Hotspot + Bridge

1. Tap **Open Hotspot & Tethering** and turn on Android's **Wi-Fi Hotspot**.
2. Connect a travel router or Wi-Fi-to-Ethernet client bridge (wired to the PS2 Ethernet port) to that hotspot.
3. Configure PS2 `NETCNF` from the **Bridge Interface** summary shown in the card.

### Option C: Custom PS2 DNS & Root NAT Bridge (Android 5–10 OTG or Forced DNS)

* **Custom PS2 DNS:** Enter a community revival DNS IPv4 under **Custom PS2 DNS** to update the `NETCNF` setup guide immediately.
* **Root NAT Bridge:** On rooted phones (especially Android 5–10 devices where OEM firmware lacks native Ethernet Tethering), switch on **Root NAT Bridge**. The app enables `net.ipv4.ip_forward=1`, installs `iptables -t nat -A POSTROUTING -o <cell-iface> -j MASQUERADE` and `FORWARD` rules, adds a policy-routing `ip rule` (`pref 17500`), and optionally redirects TCP/UDP port `53` DNS traffic (`DNAT`) to your Custom PS2 DNS address. Turning the switch off or tapping **Stop All** removes the rules.
