# UDPFS Server

UDPFS serves game directories (`DVD/`, `CD/`, `VMC/`, `ART/`) and optional block devices over UDP port **`62966` (`0xF5F6`)** plus an automatic or pinned data port. It supports **NHDDL**, **Neutrino**, and **RiptOPL**.

## Key Features Across Editions

* **Automatic Protocol Negotiation (`Auto`):** Detects per session whether a client speaks **Standard** (`DATA` seq = `0` after `DISCOVERY` seq = `0`) or **Modulo** (`DATA` seq = `(DISCOVERY + 1) mod 4096`) and handles `4095 -> 0` wrap and loader handoffs without breaking open handles.
* **Compression:** Decompresses **CSO** and **ZSO** across Desktop, Core, Edge, and Android. Desktop, Core, and Android also decode **CHD** (`libchdr`); Desktop and Core add virtual `.cue`/`.bin` pairs for multi-track CD CHDs (Edge can add CHD via source `-tags chd` builds).
* **Router Status (`PS2S`):** Answers discovery/router status probes (`0xF5F7` / `0xF5F6` depending on configuration).

## Quick Setup

### Desktop GUI & Android App

1. Choose your parent Games Folder (containing uppercase `DVD/` and `CD/`).
2. Keep **Protocol Mode** on **Auto (recommended)** unless diagnosing a specific client (`Standard only` or `Legacy / Modulo only`).
3. Leave port on `62966`. On multi-homed PCs where games list but freeze after launch, set **Bind address** to your PS2-facing NIC IP so data replies leave from the expected interface.
4. Start UDPFS and select **UDPFS** in NHDDL / Neutrino / RiptOPL pointing to the displayed LAN IP and port `62966`.

### Core & Edge CLI

```sh
# Python Core
python ps2servers.py serve udpfs --root-dir /srv/ps2

# Go Edge
ps2servers-edge udpfs --root /srv/ps2 --data-port 62967
```

Add `--read-only` to disallow writes, or `--single-port` when a restrictive firewall requires traffic on port `62966` only.

## If Something Goes Wrong

* **Games list but do not launch:** on a PC with more than one network connection, click **Use LAN IP** beside **Bind address (PC)** (or pass `--bind <PC address>`), then stop and start UDPFS.
* **UDPFS will not start on Windows (socket error 10013 or 10048):** another program holds the port, or Windows has reserved it. Check with `Get-NetUDPEndpoint -LocalPort 62966` and `netsh interface ipv4 show excludedportrange protocol=udp`. If you set a fixed **Data port**, put it back to `0`.
* **A game stops partway through loading:** run Core with `--verbose`. If a console that has a file open sends nothing for 45 seconds, Core prints one line saying whether the console still answers on the network. Sometimes the PC cannot tell, and the line says so. It prints nothing for a console with no file open.

More: [[Troubleshooting]] and the [UDPFS diagnostics page](https://nathanneurotic.github.io/PS2-Servers/udpfs-diagnostics.html).
