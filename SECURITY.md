# Security Policy

## Project security posture

PS2 Servers is an open-source local-network tool for PlayStation 2 homebrew use.
It starts small LAN server processes so Open PS2 Loader and compatible forks can
load files from a PC.

The packaged Windows executable is unsigned. Antivirus products may flag unsigned
network tools heuristically, especially when they open local server ports or ask
for Windows Firewall rules.

The GUI uses a lightweight Tkinter skin. It does not use Electron, Qt, a webview,
or a heavyweight browser-based interface.

The project maintains a public antivirus transparency note in
[`docs/antivirus-transparency.md`](docs/antivirus-transparency.md), including
stable vendor identity, executable/package names, network ports, firewall
behavior, and false-positive review status.

## Administrator rights

PS2 Servers is designed to launch normally without administrator rights. Normal
custom-port SMB mode, UDPFS, HTTP, UDPBD, folder browsing, and log viewing do not need
the whole launcher to run elevated.

The launcher may request administrator rights only for Windows actions that need
them:

- creating or refreshing PS2 Servers Windows Firewall allow rules;
- removing PS2 Servers Windows Firewall rules;
- using the advanced SMB port `445` mode;
- configuring or restoring the optional direct PS2-to-PC network link and its DHCP helper.

The GUI shows whether it is currently running as administrator and provides a
manual **Restart as administrator** button. This is intentionally not automatic on
launch, because always running local network servers as administrator increases
risk and makes antivirus heuristics more suspicious.

## Windows SMB behavior

The SMBv1 server does **not** enable or depend on Windows' built-in SMB1
optional feature tree.

Normal SMB mode uses PS2 Servers' own small SMB/CIFS implementation and listens
on a custom TCP port: Desktop defaults to `1025`; Core/standalone and Edge
default to `1111`. Saved settings may differ. OPL connects to this program directly.
Windows file sharing does not need to expose SMB1.

The advanced "Take port 445" option is different:

- it is optional;
- it requires administrator rights;
- it temporarily pauses Windows File Sharing / `LanmanServer` while the PS2
  Servers SMB server is running;
- it does not enable Windows SMB1;
- it does not permanently disable Windows file sharing.

## Windows Firewall behavior

When needed, the launcher may ask for administrator rights to create inbound
Windows Firewall allow rules named with the prefix:

```text
PS2 Servers -
```

The GUI can also remove PS2 Servers' own firewall rules without requiring the
user to type PowerShell commands. The cleanup action removes only rules whose
display names start with `PS2 Servers -`.

Firewall changes require user action and consent. The app does not silently add,
remove, or modify firewall rules on launch.

Manual cleanup from an elevated PowerShell prompt remains available for advanced
users, scripts, or emergency repair:

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\remove-windows-firewall-rules.ps1
```

or:

```powershell
$fw = New-Object -ComObject HNetCfg.FwPolicy2; @($fw.Rules | Where-Object { $_.Name -like 'PS2 Servers - *' }) | ForEach-Object { $fw.Rules.Remove($_.Name) }
```

## Disc ID inspection

The optional Desktop library's **Inspect disc IDs** action reads ISO/CSO/ZSO/CHD boot
metadata without changing images or starting a network service. Directory work,
logical reads, image size and boot-path depth are bounded. Descendant links and
Windows reparse points are rejected under the selected root; concurrent tree
changes are not an OS sandbox. Compressed inspection additionally caps index,
block and total decode sizes, and uses a two-block cache. CHD uses the existing
native libchdr decoder after header/geometry checks; cancellation cannot interrupt
an in-progress native call. Cached IDs describe a filesystem observation, not a
content checksum or proof of console bootability. See
[library indexing and inspection](docs/LIBRARY-INDEXING.md) for the exact limits.

The optional achievements-library shared view uses a read-only, rooted catalogue
adapter with bounded metadata enumeration and no image-payload reads. It creates
no missing general catalogue and performs no schema migration. Stale inspected
serials are withheld, duplicate paths are reported without collapsing files, and
RA compatibility continues to use its independent hash/account workflow. Browsing
shared metadata performs no account request or service configuration change.

## Release verification

Release assets are built by GitHub Actions from this public repository.

Automatic releases (built on every push to `main`) include:

- packaged Windows/Linux/macOS assets — for Windows the recommended download is
  the standalone **portable** build (the single-file `.exe` can trip antivirus
  heuristics; portable builds can also be flagged), plus a single-file build per OS
  and a standalone **portable** build for Linux (`PS2Servers-linux-x64-portable.tar.gz`);
- a portable source ZIP;
- `SHA256SUMS.txt` for release asset checksums;
- GitHub artifact attestations for build provenance.

Tagged `vX.Y.Z` releases include a per-asset `<asset>.sha256.txt` checksum file
for each asset, plus GitHub artifact attestations.

GitHub artifact attestations can be verified with the GitHub CLI. Example:

```sh
gh attestation verify PS2Servers-windows-x64.zip -R NathanNeurotic/PS2-Servers
```

Checksums verify file integrity, and attestations verify build provenance. They do
not prove that a program is harmless. Users who want the lowest-trust path should
inspect the source and run from source instead of using the unsigned packaged EXE.

## Saved data and removal

The launcher stores per-user settings in `launcher.json`; see the
[configuration locations](README.md#direct-cable-and-saved-settings). Settings
may include SMB2/3 credentials, so treat that file as private. Auto-start servers
on launch is an application setting, not an OS login service. Manually installed
systemd/OpenWrt units persist until the operator disables/removes them.

Before uninstalling, stop servers and disable direct link so its network changes
can be restored. Then delete the extracted app folder, optionally remove the
per-user configuration, and use the firewall cleanup above. A manually installed
Edge service/container requires separate removal using its host tooling.

The Edge web dashboard is an optional authenticated management interface;
SMB2/3 also supports authentication. Guest SMBv1, UDPFS, UDPBD and HTTP game
serving remain intended for trusted LANs. See [Edge setup](docs/EDGE.md).

## Antivirus false-positive review

PS2 Servers has been submitted to Avast/Gen Threat Labs for false-positive review.
That submission does not establish clearance of every current asset; report
the exact build and file hash for a new detection.

The application is open source and built from the public GitHub repository. It is
a PS2 homebrew utility for user-controlled local server setup and does not
contain malware, credential collection, persistence, adware, browser
modification, or crypto-mining behavior.

Repository:
https://github.com/NathanNeurotic/PS2-Servers

## Reporting a security issue

Please open a GitHub issue if the report can be public.

For malware or antivirus false-positive reports, include:

- the exact release asset name;
- the release tag or commit SHA;
- the detecting product name and version;
- the full detection name;
- a VirusTotal or vendor report link if available.

You can (and should) also report the false positive directly to your antivirus
vendor — the official per-vendor submission portals are listed in
[docs/antivirus-transparency.md](docs/antivirus-transparency.md#reporting-a-false-positive-to-your-antivirus-vendor).
Vendor reports are what actually clear a detection for everyone.

Do not upload third-party private samples or user data to the issue tracker.
