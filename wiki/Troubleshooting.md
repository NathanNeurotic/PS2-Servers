# Troubleshooting

The full guide is on the documentation site: [Troubleshooting](https://nathanneurotic.github.io/PS2-Servers/troubleshooting.html). This page is the short version.

## Three Checks That Solve Most Problems

1. The console and the PC are on the same network, and the console has its own unused IP address.
2. The loader's protocol matches the server you started. A server cannot add a protocol to a loader that does not have it.
3. You are testing with a plain `.iso`, not a compressed game.

## The Console Cannot Connect

* Type the PC address shown in the **LAN IP** box into the loader. On a PC with Ethernet and Wi-Fi, pick the one on the PS2's network.
* Use the port shown on the server's page. SMBv1 is `1025` in Desktop and Android, and `1111` in Core and Edge. HTTP needs the same port typed on the console (`1100` by default).
* On Windows, click **Allow through firewall**.
* Guest Wi-Fi and second routers usually keep devices apart.

## Connected, but the Game List Is Empty

* Share the parent folder, the one that contains `DVD/` and `CD/`.
* SMBv1 in OPL: share `games`, user `guest`, empty password.
* UDPBD does not list a folder. It serves one disk. See [[UDPBD]].

## Games List, but Do Not Start

* UDPFS: set **Bind address (PC)** with **Use LAN IP**, then stop and start. See [[UDPFS]].
* Try a plain `.iso`.

## A Server Will Not Start

* A second copy may be running. Use **Stop all**.
* UDPFS on Windows with socket error 10013 or 10048: see [[UDPFS]].
* Port 445 belongs to Windows File Sharing. Use the default ports (`1025`, `1445`) or the optional **Take port 445**.
* NFS always uses TCP `2049`; stop any other NFS server on the PC.

## Antivirus Removed the Download

See [[Security-and-Verification|Antivirus & Verification]].

## Reporting a Problem

Open an [issue](https://github.com/NathanNeurotic/PS2-Servers/issues) with the PS2 Servers version and edition, the loader and its version, the protocol, and the text from the **TERMINAL** page from Start to the failure.
