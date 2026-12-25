# Run PS2 Servers in Docker

There are two images for Linux amd64 and arm64. Both are published when a
release is tagged, starting with the first release after v0.9.9.

| Image | What it serves | Size |
| --- | --- | --- |
| `ghcr.io/nathanneurotic/ps2-servers` (Core) | Everything the desktop app serves: UDPFS, SMBv1, SMBv2, SMBv3, HTTP, NFS, UDPBD and RetroAchievements, with ISO, CSO, ZSO and CHD games. Several servers in one container. | about 220 MB |
| `ghcr.io/nathanneurotic/ps2-servers-edge` (Edge) | UDPFS, guest SMBv1 or UDPBD, one per container, with ISO, CSO, ZSO and CHD games over UDPFS. | about 11 MB |

Pick Core unless the host is very small. Both run as UID and GID `65532`, and
both refuse writes until you set `RO=0`.

## Core image

Replace `/path/to/games` with the folder that holds your `DVD` and `CD`
folders. This serves it over UDPFS, read-only:

```sh
docker run -d --name ps2-servers --restart unless-stopped --network host \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers:latest
```

`SERVERS` names the servers to start, separated by commas: `udpfs`, `smbv1`,
`smbv2`, `smbv3`, `http`, `nfs`, `udpbd`, `retroachievements`. For example, to
serve the same folder over UDPFS, SMBv1, SMBv3, HTTP and NFS at once:

```sh
docker run -d --name ps2-servers --restart unless-stopped --network host \
  -e SERVERS=udpfs,smbv1,smbv3,http,nfs \
  -e SMBV3_PASSWORD='a long password' \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers:latest
```

`docker logs ps2-servers` shows each server's lines with its name in front. If
one server stops, the container stops, so a restart policy brings all of them
back together.

### Settings

Every setting on a desktop server card has a variable named
`<SERVER>_<SETTING>`. Tick boxes take `1` or `0`. A variable set to an empty
value counts as not set, so it keeps its default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SERVERS` | `udpfs` | Servers to start |
| `GAMES` | `/games` | Folder every server shares |
| `RO` | `1` | `1` refuses every write. `0` allows saves and virtual memory cards (and NFS writes) |
| `UDPFS_PROTOCOL_MODE` | `auto` | `auto`, `standard` or `modulo` |
| `UDPFS_DATA_PORT` | `62967` | Fixed here so it can be opened in a firewall |
| `UDPFS_BLOCK_DEVICE` | none | A disk image to serve as a block device |
| `UDPFS_ENABLE_COMPRESSION`, `HTTP_ENABLE_COMPRESSION` | `1` | Serve CHD, CSO and ZSO as `.iso` |
| `SMBV1_ENABLE_COMPRESSION` | `0` | Serve CHD and CSO as `.iso` over SMBv1 |
| `SMBV1_PORT` | `1025` | TCP port |
| `SMBV1_USERNAME`, `SMBV1_PASSWORD` | `guest`, blank | Leave as they are for OPL |
| `SMBV2_PORT`, `SMBV3_PORT` | `1445` | TCP port. Run one of the two, or give them different ports |
| `SMBV2_USERNAME`, `SMBV3_USERNAME` | `ps2` | Login name |
| `SMBV2_PASSWORD`, `SMBV3_PASSWORD` | none | Required, unless that server's `SMBV2_OPEN_SHARE=1` or `SMBV3_OPEN_SHARE=1` |
| `SMBV1_SHARE_NAME`, `SMBV2_SHARE_NAME`, `SMBV3_SHARE_NAME` | `games` | Share name |
| `HTTP_PORT` | `1100` | TCP port |
| `HTTP_CATALOG_PROFILE` | `legacy-flat` | `legacy-flat` (OPL-HTTP) or `riptopl-path-aware` |
| `HTTP_RECURSIVE` | `0` | List nested folders (path-aware list only) |
| `UDPBD_IMAGE_FILE` | none | Disk image to serve. Without it UDPBD serves `GAMES` as a read-only virtual exFAT drive |
| `UDPBD_RAW_DEVICE` | none | A drive passed in with `--device` |
| `RETROACHIEVEMENTS_MODE` | `xerabora` | `xerabora` or `caduceus` |
| `<SERVER>_BIND` | all | Address to listen on |
| `<SERVER>_VERBOSE` | `0` | Log every request |
| `<SERVER>_SESSION_SUMMARY` | `0` | One summary line per console |

The remaining names follow the same pattern from the option list in
[`launcher/servers.py`](../../launcher/servers.py). To run one server with its
own command line instead, put it after the image name, as with
`ps2servers serve`. The variables are not used then, except that UDPFS still
reads `RO` as it does outside the container (an empty `RO` still means `1`).
Give any other server its own read-only option:

```sh
docker run --rm --network host -v /path/to/games:/games:ro \
  ghcr.io/nathanneurotic/ps2-servers:latest udpfs --root-dir /games --read-only --verbose
```

### Network and ports

Use Linux host networking. The PS2 finds UDPFS and UDPBD by broadcast, and the
RetroAchievements loader does the same, and a broadcast does not reach a
container on Docker's default bridge network. Docker ignores `-p` in host
network mode, so open these ports on the host firewall for the servers you run:

| Server | Port |
| --- | --- |
| UDPFS | UDP `62966` and `62967` |
| UDPBD | UDP `48573` |
| SMBv1 | TCP `1025` |
| SMBv2, SMBv3 | TCP `1445` |
| HTTP | TCP `1100` |
| NFS | TCP `2049` |
| RetroAchievements | UDP `18194` |
| RetroAchievements, Caduceus mode | UDP `18197` and `18198` |
| RetroAchievements LAN viewer (`RETROACHIEVEMENTS_LAN_VIEWER=1`) | TCP `18199` |

SMB, HTTP and NFS need no broadcast, so they also work on a bridge network
with `-p`. That is the simple way to give Neutrino and Windows the port they
insist on, `445`: run with `-p 445:1445 -e SERVERS=smbv3` in place of
`--network host`. With host networking the container's user cannot open a port
below 1024, so `SMBV3_PORT=445` there also needs `--user 0:0`.

Docker Desktop on Windows and macOS runs containers inside a virtual machine,
so broadcast discovery is unlikely to reach the server there; use the desktop
app on those systems.

### Saves

Set `-e RO=0`, drop `readonly` from the mount, and add `--user UID:GID` for an
account that can write to the games folder. On Unraid shares that is usually
`--user 99:100`.

### RetroAchievements

Add `retroachievements` to `SERVERS` and mount a folder at `/config` so the
sign-in survives a new container. That folder must belong to the user the
container runs as (`65532:65532` unless you set `--user`):

```sh
  -e SERVERS=udpfs,retroachievements \
  --mount type=bind,src=/path/to/ps2-config,dst=/config \
```

The account page, where you sign in, answers only on the Docker host itself at
`http://127.0.0.1:18196/` (the log prints the address). From another computer,
reach it through SSH: `ssh -L 18196:127.0.0.1:18196 you@docker-host`, then open
that address in your browser. Achievement sounds are not played in a container.

`RETROACHIEVEMENTS_MODE=caduceus` writes a pairing key, `ART/CADUCEUS.KEY`, into
the games folder. It needs the games mount without `readonly` and a `--user`
that can write there; otherwise RetroAchievements stops at start, and the other
servers stop with it.

### Set up on Unraid

In **Docker → Add Container**, set **Repository** to
`ghcr.io/nathanneurotic/ps2-servers:latest` and **Network Type** to **Host**.
Add a path mapping from your games share, such as `/mnt/user/ps2-games`, to
`/games`. Add a variable `SERVERS` with the servers you want, and
`SMBV2_PASSWORD` if `smbv2` is among them or `SMBV3_PASSWORD` if `smbv3` is.
For saves add the variable `RO` = `0` and put `--user 99:100` in
**Extra Parameters**.

### Build from source

```sh
docker build -f packaging/docker/Dockerfile -t ps2-servers:local .
```

### What has been checked

CI builds the image for amd64 and arm64, starts every server in it and reads
files back over UDPFS and HTTP. Serving a CHD as `.iso`, listing over SMBv1 and
SMBv3 and the account page were checked by hand on amd64. It has not been
tested by us on Unraid, on arm64 hardware or with a real PS2.

## Edge image

The Edge image serves a games directory over UDPFS in read-only mode. The
mounted directory and its contents must be readable by UID `65532`, and
directories must be traversable.

### Run a release image

Replace `/path/to/games` with your host games directory. `latest` follows the
newest release; version tags such as `vX.Y.Z` are listed on the
[Edge container package](https://github.com/NathanNeurotic/PS2-Servers/pkgs/container/ps2-servers-edge).

```sh
docker run -d --name ps2-edge --restart unless-stopped --network host \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers-edge:latest
```

Use Linux host networking so the server receives PS2 broadcast discovery on
UDP `62966`. The server uses UDP `62967` for data. Keep both ports available on
the Docker host and permit them on the LAN firewall. Docker ignores `-p` flags
in host network mode. Bridge networks can publish both UDP ports for unicast,
but ordinary PS2 broadcast discovery needs a network path to the container.
Docker Desktop on Windows and macOS runs containers inside a virtual machine,
so broadcast discovery is unlikely to reach the server there; use the desktop
app on those systems.

`docker logs ps2-edge` shows the addresses and ports the server bound. The
image's health check verifies that the binary runs. Use your PS2 to check that
the share is discoverable and that it can open a game.

The image accepts the `PORT`, `DATA_PORT`, `PROTOCOL_MODE`, `PEER_TIMEOUT`, and
`LOG_FORMAT` environment variables. Keep discovery on `62966` for stock PS2
clients.

### Saves and the other servers

The image defaults to `RO=1`, which refuses every write. To let the console
write saves and virtual memory cards, set `-e RO=0`, drop `readonly` from the
mount, and add `--user UID:GID` for an account that can write to the games
directory. On Unraid shares that is usually `--user 99:100`.

The Edge image serves CHD over UDPFS alongside ISO, CSO and ZSO. It provides a
decoded `.chd.iso` view and, for supported raw CD CHD v5 tracks, virtual `.cue`
and `.bin` files. The BIN contains 2352-byte sectors without subchannel data.
Direct opens of a `.chd` path serve the original container. Set
`COMPRESSION_CACHE_SIZE` to limit decoded hunks per ISO or BIN open (default
32, zero disables caching). The [shared CHD decoder budget](../../docs/EDGE.md#compression-cache)
can reject additional opens with `ENOMEM` until a decoder closes. See the
[Edge compression matrix](../../docs/EDGE.md#compression-matrix).

The default command is `udpfs`. Put another Edge command after the image name
to run it in place of UDPFS, for example `smb` (TCP `1111`) or
`udpbd --image /games/ps2.img` (UDP `48573`). See the
[Edge setup](../../docs/EDGE.md) for their options. Run one container per
server.

### Set up on Unraid

In **Docker → Add Container**, set **Repository** to
`ghcr.io/nathanneurotic/ps2-servers-edge:latest`.
Set **Network Type** to **Host**. Add a read-only path mapping from your games
share on the host, such as `/mnt/user/ps2-games`, to `/games` in the container.
Check the container log and confirm discovery on the PS2.

### Build from source

Run this from the repository root, then use the same run command with
`ps2servers-edge:local` as the image.

```sh
docker build -f packaging/docker/Dockerfile.edge -t ps2servers-edge:local .
```

The image uses a single musl-linked executable in `scratch`, with libchdr and
its codecs linked statically. The builder uses the same libchdr revision as
the Core packaging script. Buildx needs QEMU registered for a non-native target
architecture.

CI qualifies the image on native amd64 and arm64 runners before publishing.
To run the same Go test stage on your native platform:

```sh
docker buildx build --target test --output type=cacheonly \
  -f packaging/docker/Dockerfile.edge .
```
