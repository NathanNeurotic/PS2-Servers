# PS2 Servers Edge & OpenWrt Routers

**PS2 Servers Edge** (`ps2servers-edge`) is a statically linked Go binary for embedded devices: OpenWrt routers, Raspberry Pi boards, ARM/x86 NAS units, and minimal Linux servers. It requires no Python installation.

## Edge Features

* **`udpfs`:** File and optional `--block-device` serving (`62966`), automatic Standard/Modulo detection, concurrent peers, CSO/ZSO decompression.
* **`smb`:** Guest SMBv1 sharing (default port `1111`), share mapping (`--share games=/srv/ps2`), optional `--status-port`.
* **`udpbd`:** Block device serving on UDP `48573` (`--image`).
* **`webui`:** Responsive HTTP management dashboard (default `http://127.0.0.1:8082`). LAN bindings (`--bind 0.0.0.0`) enforce `--auth-pass` authentication.

## Pick the Right Binary

Run `uname -m` on the target device (or `opkg print-architecture` on OpenWrt routers to distinguish `mipsel` little-endian MT7621 from `mips` big-endian `ath79`) and match it against the table in [Downloads & Releases](Downloads-and-Releases).

```sh
tar -xzf PS2ServersEdge-<version>-arm64-pi3-pi4-pi5-nas.tar.gz
cd PS2ServersEdge-<version>-arm64-pi3-pi4-pi5-nas
./ps2servers-edge udpfs --root /srv/ps2
```

## OpenWrt & systemd Deployment

* **OpenWrt (`packaging/openwrt/`):** Package source that you build with the OpenWrt SDK (there is no ready-made `.ipk` download), with `procd` init scripts running unprivileged as `ps2edge` (`option run_as_root '0'`) and UCI config in `/etc/config/ps2servers-edge`.
* **Linux systemd (`packaging/systemd/`):** Unit templates (`ps2servers-edge@.service`) with a sample settings file for each server.

## Docker & Unraid

The Edge image is `ghcr.io/nathanneurotic/ps2-servers-edge` (Linux amd64 and arm64). It is published only when a release is tagged, starting with the first release after v0.9.9, so it does not exist for v0.9.9 or earlier.

```sh
docker run -d --name ps2-edge --restart unless-stopped --network host \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers-edge:latest
```

Use host networking: the PS2 finds the server by broadcast, which does not reach a container on Docker's default bridge network. See `packaging/docker/README.md` in the repository for Unraid steps and the other server modes.

For SMBv2/SMBv3, HTTP, NFS, RetroAchievements or CHD games in Docker, use the full [Core image](Editions#docker-image) instead.

See `docs/EDGE.md`, `docs/EDGE-WHICH-BUILD.md`, and `docs/OPENWRT.md` in the repository for full CLI flags and OpenWrt SDK build steps.
