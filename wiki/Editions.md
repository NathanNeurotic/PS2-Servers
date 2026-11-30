# Editions & Comparison

PS2 Servers comes in four deployment shapes that implement the same core wire behaviors.

## 1. Desktop (GUI)

Run Desktop on Windows 7/8/10/11, macOS, or Linux workstations. It packages Python and Tkinter into portable folders or single-file builds with:

* Seven server pages (**SMBv1**, **SMBv2**, **SMBv3**, **UDPFS**, **HTTP**, **NFS**, **UDPBD**), opened from a side panel on the left. Releases up to v0.9.9 show them as a row of tabs instead.
* Integrated **Library** catalogue (disc scanning, ISO/CSO/ZSO/CHD boot ID inspection, 8-bit PNG `ART/` conversion).
* **RetroAchievements** (`xeRAbora` and `Caduceus` modes, experimental) on UDP port `18194`, with an experimental network gamepad and optional Discord Rich Presence.
* **Check for updates** on the ABOUT page.
* Windows Firewall helper rules (`PS2 Servers - ...`), LAN IP detection, and raw disk selection for UDPBD.

## 2. Core (CLI)

Core executes the exact same Python servers without a desktop window for terminal sessions, systemd services, or headless Linux hosts:

```sh
python ps2servers.py serve udpfs --root-dir /srv/ps2 --read-only
python ps2servers.py serve smbv1 --share games=/srv/ps2 --port 1111
python ps2servers.py serve http --root-dir /srv/ps2 --port 1100
python ps2servers.py serve nfs --root-dir /srv/ps2
python ps2servers.py serve udpbd /srv/images/ps2.img --read-only
```

## 3. Edge (Go Native)

Edge is a statically linked Go binary designed for OpenWrt routers, Raspberry Pi, NAS units, Docker, and small Linux systems. It supports `UDPFS`, guest `SMBv1`, `UDPBD`, CSO/ZSO decompression, and a password-gated Web UI on TCP `8082`. It excludes `HTTP` game streaming, `NFSv4`, `SMBv2`/`SMBv3`, and bundled `CHD` (`libchdr` requires an optional `-tags chd` CGO build).

## 4. Android (`PS2Servers-android.apk`)

The Android app implements all seven game servers in pure Kotlin for Android 5.0 (API 21) and newer phones or tablets. It uses Storage Access Framework folders or fallback paths, holds foreground service wake/Wi-Fi/multicast locks while active, decompresses CSO/ZSO images, builds Virtual exFAT drives for UDPBD, and adds [[Android-and-Mobile-Data|Mobile Data internet sharing helpers]]. CHD decoding is omitted from the universal APK.

## Feature Matrix

| Capability | Desktop | Core | Edge | Android APK |
| --- | --- | --- | --- | --- |
| UDPFS (`62966`, Auto/Standard/Modulo) | Yes | Yes | Yes | Yes |
| SMBv1 (`1025` or `1111`) | Yes (`1025`) | Yes (`1111`) | Yes (`1111`) | Yes (`1025` / root `445`) |
| SMBv2 / SMBv3 (`1445`) | Yes | Yes | No | Yes (`1445` / root `445`) |
| HTTP (`1100`, OPL & RiptOPL) | Yes | Yes | No | Yes |
| NFSv4 (`2049`, `unfs4`) | Yes | Yes | No | Yes |
| UDPBD (`48573`) | Image, Raw, Virtual exFAT | Image, Raw, Virtual exFAT | Image | Image, Virtual exFAT |
| ISO / CSO / ZSO | Yes | Yes | Yes | Yes |
| CHD (`libchdr`) | Yes | Yes | CGO source build only | No |
| RetroAchievements / Game Library | Yes | No | No | No |
| Mobile Data Internet NAT / Guide | No | No | No | Yes |
| Web Management UI | No | No | Yes (`8082`) | No |
| Check for updates | Yes | No | No | Yes |
| Docker image | No | No | Yes | No |
