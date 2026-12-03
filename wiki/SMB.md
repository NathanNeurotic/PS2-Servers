# SMB Server (SMBv1, SMBv2, SMBv3)

PS2 Servers implements user-space **SMBv1** and **SMBv2/SMBv3** servers so you never need to enable insecure kernel SMB1 features on Windows, macOS, or Linux.

> **Choose the matching dialect:** An SMBv1-only loader (stock OPL, POPStarter) cannot talk to SMBv2/SMBv3. Match the server card to the driver compiled into your console loader.

## Default Ports & Credentials

| Edition / Mode | Default TCP Port | Default Share | Default Username / Password | Supported Clients |
| --- | --- | --- | --- | --- |
| Desktop SMBv1 | `1025` | `games` | `guest` / *(blank)* | OPL, RiptOPL, Launchstation, POPStarter |
| Core & Edge SMBv1 | `1111` | `games` | `guest` / *(blank)* | OPL, RiptOPL, Launchstation, POPStarter |
| Android SMBv1 | `1025` | `games` | `guest` / *(blank)* | OPL, RiptOPL, Launchstation, POPStarter |
| Desktop / Core / Android SMBv2 (`2.0.2`–`2.1`) | `1445` | `games` | `ps2` / *(set password or enable Open Share)* | RiptOPL, Launchstation `smb2man` |
| Desktop / Core / Android SMBv3 (`3.0.2`) | `1445` | `games` | `ps2` / *(set password or enable Open Share)* | Neutrino SMB (`usmb2`, set up in `bsd-smb.toml`), Windows 11 Explorer (`IPC$` `srvsvc`) |

> **Neutrino and Windows Explorer need TCP 445.** Neutrino's SMB driver has no port setting, and Windows Explorer only connects to 445, so neither can reach the SMBv3 server on its default port `1445`. See [Port 445 Handling](#port-445-handling). Neutrino also offers SMB 3.0 only, so the SMBv2 server refuses it. The SMBv1 server hands an SMB2/3 client on its port to the SMB2/3 server, so with **Take port 445** it serves Neutrino too.

## Console Network Settings (OPL / RiptOPL / Launchstation)

* **Address Type:** `IP` (disable NetBIOS resolution)
* **Server IP:** LAN IP of your PC, router, or Android device
* **Port:** `1025` (Desktop/Android SMBv1), `1111` (Core/Edge SMBv1), or `1445` (SMB2/3)
* **Share:** `games` (must match the server card's **Share Name**)
* **Username / Password:** Match the server card settings (`guest` + blank password for default SMBv1)

## Port 445 Handling

* **Windows Desktop:** Leave custom ports (`1025`/`1445`) enabled to run without admin rights. Optional elevated **Take port 445** mode temporarily stops Windows `LanmanServer` (plus `srv`/`srv2`/`srvnet` for SMB2/3) while active and restores it on stop.
* **Android:** Unrooted devices must use ports `>= 1024` (`1025`/`1445`). Rooted Android devices can check **Redirect TCP 445 -> Port (requires root)** to apply an `iptables` `PREROUTING` NAT rule from TCP `445` while the server runs.

## Notes on SMBv1 Features

* **Batched directory listings:** `TRANS2 FIND_FIRST2` / `FIND_NEXT2` pack entries up to 2 KiB with 8-byte alignment for fast RiptOPL Ember browsing.
* **Security & VMC writes:** When an SMBv1 password is configured, clients must authenticate before accessing the share. Writable shares allow file/folder rename, delete (except on share root or open files), and Virtual Memory Card (VMC) writes when supported by your loader.
* **Optional decompression:** Desktop and Android SMBv1 can decode **CSO** and **CHD** as read-only virtual `.iso` files.
