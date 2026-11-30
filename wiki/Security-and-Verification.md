# Antivirus Transparency & Download Verification

## Why Windows Antivirus Tools Sometimes Flag Desktop Builds

Packaged Windows releases (`PS2Servers.exe`) are unsigned binaries that bundle Python using Nuitka and open local TCP/UDP server sockets. Heuristic scanners frequently flag unsigned self-extracting binaries (`Win32/Wacatac` or `Generic.Malware` heuristics).

**Recommended Desktop Choice on Windows:** Download **`PS2Servers-windows-x64-portable.zip`** (or `PS2Servers-windows-x86-portable.zip` for Windows 7/8/32-bit). Portable archives contain pre-extracted files with zero self-extraction stub wrapper, launching faster with fewer heuristic warnings.

PS2 Servers has also been submitted to Avast/Gen Threat Labs for false-positive review.

## What PS2 Servers Never Does

* **No Windows SMB1 Kernel Driver Changes:** Desktop SMBv1 runs completely in unprivileged user space and never enables Windows' optional `SMB1Protocol` feature.
* **Explicit Firewall Consent:** Windows Defender Firewall rules (all prefixed `PS2 Servers - ...`) are only created or removed on explicit user action (cleanup script: `tools/remove-windows-firewall-rules.ps1`).
* **Zero Telemetry:** No analytics, adware or advertising. The servers talk only to devices on your network. The app goes out to the internet only for things you ask for: **Check for updates** (Desktop and Android; asks GitHub for the latest stable release and installs it only if you agree), RetroAchievements sign-in, and an artwork web address you typed into the Desktop library.

## Verify Every Download

Confirm integrity using the SHA-256 digests and cryptographic GitHub Actions provenance attestations attached to each release:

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

# Cryptographic build attestation check (Desktop, Edge, or Android APK)
gh attestation verify PS2Servers-windows-x64-portable.zip -R NathanNeurotic/PS2-Servers
gh attestation verify PS2Servers-android.apk -R NathanNeurotic/PS2-Servers
```
