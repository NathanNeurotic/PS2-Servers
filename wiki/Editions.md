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

### Docker image

`ghcr.io/nathanneurotic/ps2-servers` is Core in a container for Linux amd64 and arm64, with `libchdr`, `lz4` and the RetroAchievements engine built in. It is published when a release is tagged, starting with the first release after v0.9.9; a manual run of its workflow on the main branch also publishes a `:main` test tag. `SERVERS` picks the servers; every desktop setting is a variable named `<SERVER>_<SETTING>`.

```sh
docker run -d --name ps2-servers --restart unless-stopped --network host \
  -e SERVERS=udpfs,smbv1,smbv3,http,nfs -e SMBV3_PASSWORD='a long password' \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers:latest
```

Use host networking so the PS2's broadcast search reaches UDPFS and UDPBD. It refuses writes until `RO=0`. See `packaging/docker/README.md` in the repository for every variable, the ports, saves, RetroAchievements sign-in and Unraid steps. Not yet tested on Unraid or with a real PS2.

## 3. Edge (Go Native)

Edge is a statically linked Go binary designed for OpenWrt routers, Raspberry Pi, NAS units, Docker, and small Linux systems. It supports `UDPFS`, guest `SMBv1`, `UDPBD`, CSO/ZSO decompression, and a password-gated Web UI on TCP `8082`. It excludes `HTTP` game streaming, `NFSv4`, `SMBv2`/`SMBv3`, and bundled `CHD` (`libchdr` requires an optional `-tags chd` CGO build).

## 4. Android (`PS2Servers-android.apk`)

The Android app implements all seven game servers in Kotlin for Android 5.0 (API 21) and newer phones or tablets. It uses Storage Access Framework folders or fallback paths, holds foreground service wake/Wi-Fi/multicast locks while active, decompresses CHD/CSO/ZSO images, builds Virtual exFAT drives for UDPBD, and adds [Mobile Data internet sharing helpers](Android-and-Mobile-Data).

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
| CHD (`libchdr`) | Yes | Yes | CGO source build only | Yes (as `.iso`) |
| RetroAchievements | Yes | Docker image, or a source checkout with the engine built | No | `xeRAbora` mode only (experimental) |
| Game Library | Yes | No | No | Read-only list and disc ID check |
| Mobile Data Internet NAT / Guide | No | No | No | Yes |
| Web Management UI | No | No | Yes (`8082`) | No |
| Check for updates | Yes | No | No | Yes |
| Docker image | No | Yes (`ps2-servers`) | Yes (`ps2-servers-edge`) | No |
