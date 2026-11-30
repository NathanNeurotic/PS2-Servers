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
# Linux / macOS checksum verification
sha256sum -c SHA256SUMS.txt --ignore-missing

# Windows PowerShell SHA-256 verification
Get-FileHash .\PS2Servers-windows-x64-portable.zip -Algorithm SHA256

# Cryptographic build attestation check (Desktop, Edge, or Android APK)
gh attestation verify PS2Servers-windows-x64-portable.zip -R NathanNeurotic/PS2-Servers
gh attestation verify PS2Servers-android.apk -R NathanNeurotic/PS2-Servers
```
