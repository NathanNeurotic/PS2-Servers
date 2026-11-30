# UDPBD Block Device Server

**UDPBD** (`UDP` port **`48573`** / `0xBDBD`) exposes a **single block device** at the sector level (`512`-byte sectors + RDMA bursts) rather than browsing a directory over file RPCs. Compatible with **OPL** and **Neutrino** UDPBD builds.

## Storage Modes

1. **Disk Image File (All editions):** Serve a single `.iso` or formatted exFAT `.img` disk image.
2. **Virtual exFAT Folder (Desktop, Core, Android):** Synthesizes an in-memory read-only **exFAT** partition layout directly over your `DVD/` and `CD/` Games Folder without maintaining a huge monolithic `.img` file. Android defaults to this mode on the UDPBD card.
3. **Raw Physical Drive / Volume (Desktop & Core on Linux/Windows):** Serve an unmounted physical USB/SD drive or partition (`/dev/disk/by-id/...` on Linux or `\\.\PhysicalDriveN` / `\\.\E:` on Windows). Desktop includes **Exclusive raw access** and an opt-in **Enable raw writes / VMC** toggle.

> **Want to browse files over a folder share with writable saves without managing raw drives?** Use [[UDPFS]] or [[SMB]] instead. If OPL shows `mass0:` or reports it cannot open a folder while using UDPBD, check that your client supports UDPBD and that the served image/drive actually contains an exFAT filesystem expected by the loader.

## Connection & Firewall Notes

* **Broadcast Discovery:** PS2 clients broadcast `CMD_INFO` packets on UDP `48573`. On PCs, allow UDP `48573` in Private firewalls. On Android, starting UDPBD acquires a `MulticastLock` automatically; keep the phone and PS2 off Guest Wi-Fi / AP isolation.
* **Size Limit:** The UDPBD v2 protocol advertises a 32-bit count of 512-byte sectors, so drives at or above 2 TiB are refused.
* **CLI Examples:**

```sh
# Python Core (image file)
python ps2servers.py serve udpbd /srv/images/ps2.img --read-only

# Python Core (raw Linux device)
sudo python ps2servers.py serve udpbd --raw-device /dev/disk/by-id/YOUR-DRIVE

# Go Edge (image file)
ps2servers-edge udpbd --image /srv/images/ps2.img --read-only
```
