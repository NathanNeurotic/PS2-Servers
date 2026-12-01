# Downloads & Releases

Automated GitHub Actions workflows compile and attest binaries for all supported platforms on both tagged releases and rolling `main` pre-releases.

> **Tagged Releases vs Pre-Releases:** Tagged releases mark versioned milestones. Rolling `main` pre-releases carry the newest development builds and are less tested. The Android APK (`PS2Servers-android.apk`) is built by [GitHub Actions](https://github.com/NathanNeurotic/PS2-Servers/actions/workflows/android.yml) and is included in both.

## Desktop & Mobile Downloads

| Platform | Primary Download | Alternative / Notes |
| --- | --- | --- |
| Windows x64 (Windows 10/11) | `PS2Servers-windows-x64-portable.zip` | `PS2Servers-windows-x64.zip` (single-file executable) |
| Windows 7 / 8, or 32-bit Windows | `PS2Servers-windows-x86-portable.zip` | `PS2Servers-windows-x86.zip` (built with Python 3.8.10; Windows 7 needs KB2999226) |
| Linux x86_64 | `PS2Servers-linux-x64` | `PS2Servers-linux-x64-portable.tar.gz` and `PS2Servers-x86_64.AppImage` |
| macOS Apple Silicon | `PS2Servers-macos-arm64.zip` | Standalone `.app` bundle |
| macOS Intel x64 | `PS2Servers-macos-x64.zip` | Standalone `.app` bundle |
| Android 5.0+ Phone / Tablet (API 21+) | `PS2Servers-android.apk` | Universal pure-Kotlin APK (ARM64, ARMv7, x86, x86_64). See [Android & Mobile Data](Android-and-Mobile-Data). |
| Docker / Unraid (Linux amd64, arm64) | `ghcr.io/nathanneurotic/ps2-servers` | Core image with every server (UDPFS, SMBv1/2/3, HTTP, NFS, UDPBD, RetroAchievements) and CHD. Published when a release is tagged, starting with the first release after v0.9.9 (a manual workflow run on the main branch also publishes a `:main` test tag). See [Editions](Editions#docker-image). |
| Docker / Unraid, small hosts | `ghcr.io/nathanneurotic/ps2-servers-edge` | Edge image (UDPFS, guest SMBv1 or UDPBD). Published only when a release is tagged, starting with the first release after v0.9.9. See [Edge & OpenWrt](Edge-and-Routers). |
| Source / Audit | `PS2Servers-source.zip` | Git repository source archive |

## Edge Headless & Router Downloads

Edge archives follow the naming pattern `PS2ServersEdge-<version>-<target>.tar.gz` (Linux) or `.zip` (Windows / macOS).

| Device / Chipset | Asset Target Suffix | Architecture |
| --- | --- | --- |
| 64-bit Linux PC, VM, x86 NAS | `pc-64bit-amd64` | `x86_64` |
| 32-bit Linux PC | `pc-32bit-i386` | `i386` / `i686` |
| Raspberry Pi 3/4/5 (64-bit OS), ARM64 NAS | `arm64-pi3-pi4-pi5-nas` | `aarch64` |
| Raspberry Pi 2, Pi 3/4/5 (32-bit OS), ARMv7 routers | `armv7-pi2-32bit-routers` | `armv7l` |
| Raspberry Pi 1, Pi Zero, Pi Zero W | `armv6-pi1-pi-zero` | `armv6l` |
| Kirkwood plugs, Pogoplug, DockStar | `armv5-pogoplug-sheevaplug-dockstar` | `armv5te` |
| MT7621 / `ramips` little-endian MIPS routers | `router-mips-little-endian-mt7621` | `mipsle` |
| Atheros `ath79` big-endian MIPS routers | `router-mips-big-endian-ath79` | `mips` |
| Ubiquiti EdgeRouter Lite / PoE / 4 / 6P | `edgerouter-octeon-mips64` | `mips64` |
| Little-endian 64-bit MIPS | `mips64-little-endian` | `mips64le` |
| RISC-V 64-bit SBCs | `riscv64-sbc` | `riscv64` |
| Headless Windows (64-bit / 32-bit / ARM64) | `windows-64bit`, `windows-32bit`, `windows-arm64` | `.zip` |
| Headless macOS (Apple Silicon / Intel) | `macos-apple-silicon`, `macos-intel` | `.zip` |

OpenWrt source packaging for custom architectures lives in `packaging/openwrt/` inside the repository. See [Edge & OpenWrt](Edge-and-Routers).

## Updating

* **Desktop:** ABOUT > **Check for updates** asks GitHub for the latest stable release (never a pre-release), downloads the file that matches your build, checks its SHA-256 and copies the new files over the old ones. Settings are kept.
* **Android:** About > **Check for updates** downloads the APK, checks its SHA-256 and hands it to Android's installer.
* **Core from source:** `git pull`. **Edge:** download the new archive and replace the program.

## Verify Checksums & Attestations

Every release publishes SHA-256 digests (`SHA256SUMS.txt` on `main` pre-releases, or `<asset>.sha256.txt` / `<edge>.sha256` on tagged releases) alongside GitHub artifact attestations:

```sh
# Stable (tagged) release, Linux: each download has its own checksum file
sha256sum -c PS2Servers-linux-x64.sha256.txt

# Stable (tagged) release, macOS
shasum -a 256 -c PS2Servers-macos-arm64.zip.sha256.txt

# Edge archives use .sha256 instead of .sha256.txt
sha256sum -c <edge archive name>.sha256

# Development (main) pre-release only, Linux: one file for everything
sha256sum -c SHA256SUMS.txt --ignore-missing

# Windows PowerShell, stable release: must print True before you extract or run it
(Get-FileHash .\PS2Servers-windows-x64-portable.zip -Algorithm SHA256).Hash -eq (Get-Content .\PS2Servers-windows-x64-portable.zip.sha256.txt).Split()[0]

# Verify GitHub build provenance for Desktop or Android downloads
gh attestation verify PS2Servers-windows-x64-portable.zip -R NathanNeurotic/PS2-Servers
gh attestation verify PS2Servers-android.apk -R NathanNeurotic/PS2-Servers
```

See [Antivirus & Verification](Security-and-Verification) if Windows Defender flags unsigned desktop executables.
