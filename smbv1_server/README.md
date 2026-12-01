# PS2 Servers SMBv1 server

A tiny, dependency-free **SMBv1/CIFS server** that Open-PS2-Loader (and forks) can browse and
load games from — so SMB keeps working even on hosts where the OS has killed SMBv1.

## Why this exists

OPL's traditional SMB backend speaks **SMBv1** (`NT LM 0.12`). This server
accepts guest logons independently of the host OS SMB server, so using it does
not require enabling Windows SMB1 or changing the host's authentication policy.

This program sidesteps all of that: it **implements SMBv1 itself** and accepts **guest** logons,
so it does not touch Windows' SMB stack at all. OPL connects to *this* server on a custom TCP
port — Windows' own SMB2/3 service on port 445 is left completely alone. No Windows SMB1 feature,
no NTLMv1, no registry edits.

It's pure Python 3 standard library (no `pip install`), so it runs as a bare `.py` with zero
packaging dependencies, and runs on Windows, Linux and macOS. Running source
does not guarantee antivirus clearance; see [the notice](../ANTIVIRUS-NOTICE.md).

For the Desktop card, the default is **1025**; this standalone script and its
batch wrapper default to **1111**. Saved/custom ports can differ. Use the
running server’s printed port. For newer dialects, see [SMB setup](../docs/SMB.md).

## Quickstart

### Windows — easiest, no terminal

Double-click **`Start-SMB-Server.bat`**. To tell it where your games are, either:

- **drag your PS2 games folder onto the `.bat`**, or
- open the `.bat` in Notepad and set `GAMES=` to your games folder, or
- just run it and type the folder path when it asks.

It checks for Python (and points you to the download if it's missing), then starts the
server and shows your PC's IP and port. Leave the window open while you play.

### Any OS — terminal

```sh
python smbserver_opl.py --share games=D:/PS2Games
```

It prints something like:

```
 PS2 Servers SMBv1 server -- listening on 0.0.0.0:1111
 In OPL  ->  SMB Server IP: 192.168.1.50   Port: 1111   User: guest   Password: blank
            Share: games   ->   D:\PS2Games   (writable)
 (writable -- OPL can save settings + VMC-on-SMB here; pass --read-only to lock it)
```

Then in OPL → **Settings → Network**:

| Field            | Value                                  |
|------------------|----------------------------------------|
| Address type     | **IP address** (turn NetBIOS *off*)    |
| PC IP Address    | the LAN IP the server printed          |
| **Port**         | **1111** (the printed port)            |
| Share            | `games`                                |
| User             | `guest`                                |
| Password         | **blank** (leave empty)                |

Save, and your network games should populate from the share.

## Windows Firewall

On first run the `.bat` offers to add a single inbound allow-rule named
`PS2 Servers - SMB Server` (for the printed port). It uses the same `PS2 Servers - `
prefix as the main launcher, so the launcher's **Remove PS2 Servers firewall rules**
button and `tools/remove-windows-firewall-rules.ps1` both remove it.

Releases from before the rebrand named that rule `RiptOPL SMB Server`. Such a leftover
rule is harmless (a duplicate allow), but the cleanup tools do **not** match it — remove
it once from an elevated PowerShell:

```powershell
Get-NetFirewallRule -DisplayName 'RiptOPL SMB Server' | Remove-NetFirewallRule
```

## Options

```
--share NAME=PATH   a share to export (repeatable), e.g. --share apps=E:/PS2Apps
--port N            TCP port (default 1111; avoid ports below 1033, which Windows can
                    reserve/block). If it's taken, the server walks forward
                    and prints the real one — just match OPL's Port field to it.
--bind ADDR         interface to bind (default 0.0.0.0 = all)
--read-only         serve the share read-only (no saves / no VMC writes); default is writable
--take-445          bind the *standard* port 445 instead, by pausing Windows' LanmanServer
                    (admin; reversible — see below)
--enable-compression  list Game.chd / Game.cso as Game.iso and decompress them as OPL
                    reads them (read-only; off by default). Uses the UDPFS decoders in
                    ../udpfs_server, so run it from the full PS2 Servers tree. CHD needs
                    libchdr. ZSO is always sent unchanged: OPL decodes it itself.
-v                  verbose protocol logging
```

### Writable by default

The share is **writable** so OPL can do what it normally does over SMB — save per-game settings
and write **VMC-on-SMB** memory cards back to the folder. It's a guest share on your LAN, so only
point it at a folder you're comfortable letting the PS2 write to. Pass **`--read-only`** if you
want a strictly read-only share (browsing + booting games only, no saves).

### `--take-445` (no OPL change needed, but invasive)

If you'd rather not edit OPL's Port field (e.g. an existing setup pinned to 445), `--take-445`
makes the server sit on the standard port 445. Windows still holds 445 via its own
**LanmanServer** service, so this **stops LanmanServer** (which turns off Windows' *own* file
sharing) while the server runs, and **restarts it on exit**. It needs an **Administrator** shell.

It only *stops* the service (never disables it), so even a hard kill self-heals on the next
reboot. Still — the plain `--port 1111` default is simpler and touches nothing; prefer it unless
you specifically need 445.

The 445 listener itself belongs to the kernel driver **srvnet.sys**, which stays loaded with
`srv2` and `srv` after LanmanServer stops. So when the port is still bound, those three drivers
are paused too, in order, and started again on exit before LanmanServer.

One machine setup it cannot beat: other software that depends on those drivers, Docker Desktop's
service being the usual one. The server **refuses rather than pause other software**, naming
what holds the driver (e.g. `com.docker.service`). On such a machine use a custom port instead;
take-445 works again once the pin is gone (e.g. Docker uninstalled).

## Status / testing

This SMBv1 server is validated by use against Open PS2 Loader. **Final validation is on
real hardware** (an actual PS2 running the tested loader). PCSX2 is a separate
emulator check. CI runs the full Python suite, including SMB tests and
`tests/test_smb_wire_parity.py` against Edge; these host checks do not establish
console gameplay. If you hit an issue, start the server with `-v` and
capture the output when you open a report.

## Optional: build a single `.exe`

Power users should just run the `.py`. If you want a double-clickable Windows binary, see
[`build_exe.ps1`](build_exe.ps1), which uses Nuitka. The resulting executable
is unsigned and may be flagged; verify the exact artifact as described in
[the transparency guide](../docs/antivirus-transparency.md).
