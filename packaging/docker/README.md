# Docker deployment

Two images build from the repository root. Each container runs one server.

| Image | Dockerfile | Serves |
|---|---|---|
| Core (Python) | `packaging/docker/Dockerfile` | Every Core mode: UDPFS, UDPBD, SMBv1, SMBv2/3, HTTP, NFS |
| Edge (Go, static) | `packaging/docker/Dockerfile.edge` | UDPFS only, read-only |

## Core image

Releases publish it as `ghcr.io/nathanneurotic/ps2-servers` for x86-64 and
64-bit ARM, tagged with the version and `latest`. To build it yourself:

```sh
docker build -f packaging/docker/Dockerfile -t ps2-servers .
```

The container runs `ps2servers.py serve` followed by the arguments you give;
with none it serves `/games` over UDPFS. On a Linux host:

```sh
docker run -d --name ps2-udpfs --restart unless-stopped --network host \
  -v /path/to/games:/games ghcr.io/nathanneurotic/ps2-servers
```

Other modes take the same arguments as the
[Core command line](../../README.md#from-source):

```sh
docker run -d --name ps2-smb -p 1111:1111 -v /path/to/games:/games \
  ghcr.io/nathanneurotic/ps2-servers smbv1 --share games=/games --port 1111
docker run -d --name ps2-http -p 1100:1100 -v /path/to/games:/games:ro \
  ghcr.io/nathanneurotic/ps2-servers http --root-dir /games --port 1100
docker run --rm ghcr.io/nathanneurotic/ps2-servers udpfs --help
```

### Networking

- **UDPFS and UDPBD: use `--network host`.** The console finds the server with
  a LAN broadcast, which Docker's default bridge network does not pass to the
  container. Host networking needs no `-p` flags. UDPFS uses UDP 62966 plus the
  data port, fixed to UDP 62967 by the default command; UDPBD uses UDP 48573
  (`0xBDBD`). Allow them on the host firewall.
- **SMB, HTTP and NFS** are TCP services the console reaches by IP address, so
  publishing the port with `-p` is enough. NFS always uses TCP 2049.
- Host networking is a Linux feature. Docker Desktop on Windows and macOS runs
  containers inside a virtual machine, so broadcast discovery is not expected
  to reach them there; use the Desktop app on those systems.
- On Unraid, add a container with the repository above, set **Network Type**
  to **Host**, and map your games share to the container path `/games`.

### Files and permissions

The server runs as the unprivileged user `65532`. Reading works when the games
folder is world-readable. For saves, VMCs or settings written by the console,
run the container as the owner of the folder, for example
`--user "$(id -u):$(id -g)"` (`--user 99:100` on Unraid). To forbid writes,
mount the folder with `:ro` or add `--read-only` to the server arguments.

Plain ISO, CSO and ZSO images are served. The image does not include libchdr,
so CHD images are not listed.

## Edge image

```sh
docker build -f packaging/docker/Dockerfile.edge -t ps2servers-edge .
docker run --rm --name ps2-edge \
  -p 62966:62966/udp -p 62967:62967/udp \
  -v /path/to/games:/games:ro ps2servers-edge
```

The example serves UDPFS read-only; it does not start SMB, UDPBD, or the web
dashboard. The `--version` healthcheck only verifies that the executable runs,
not that a PS2 can reach it or open a game.

Docker bridge port publishing may not deliver LAN broadcast discovery to the
container. On Linux, host networking (`--network host`, omit both `-p` flags)
is an alternative; otherwise use a network setup that delivers the client
discovery packets. Desktop container networking needs separate verification.

Both UDP ports are fixed so Docker can publish them. Override `PORT`,
`DATA_PORT`, `PROTOCOL_MODE`, `PEER_TIMEOUT`, and `LOG_FORMAT` with environment
variables. The image contains only the static executable and runs as numeric
non-root user `65532`.
