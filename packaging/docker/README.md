# Run PS2 Servers Edge in Docker

The image serves a games directory over UDPFS in read-only mode. It runs as UID
and GID `65532` on Linux amd64 and arm64. The mounted directory and its contents
must be readable by that user, and directories must be traversable.

## Run a release image

Use a published version tag from the
[Edge container package](https://github.com/NathanNeurotic/PS2-Servers/pkgs/container/ps2-servers-edge).
Replace `vX.Y.Z` with that tag and `/path/to/games` with your host games directory.

```sh
docker run -d --name ps2-edge --restart unless-stopped --network host \
  --mount type=bind,src=/path/to/games,dst=/games,readonly \
  ghcr.io/nathanneurotic/ps2-servers-edge:vX.Y.Z
```

Use Linux host networking so the server receives PS2 broadcast discovery on
UDP `62966`. The server uses UDP `62967` for data. Keep both ports available on
the Docker host and permit them on the LAN firewall. Docker ignores `-p` flags
in host network mode. Bridge networks can publish both UDP ports for unicast,
but ordinary PS2 broadcast discovery needs a network path to the container.

`docker logs ps2-edge` shows the addresses and ports the server bound. The
image's health check verifies that the binary runs. Use your PS2 to check that
the share is discoverable and that it can open a game.

The image accepts the `PORT`, `DATA_PORT`, `PROTOCOL_MODE`, `PEER_TIMEOUT`, and
`LOG_FORMAT` environment variables. Keep discovery on `62966` for stock PS2
clients.

## Set up on Unraid

In **Docker → Add Container**, set **Repository** to
`ghcr.io/nathanneurotic/ps2-servers-edge:vX.Y.Z` using a published version tag.
Set **Network Type** to **Host**. Add a read-only path mapping from your games
share on the host, such as `/mnt/user/ps2-games`, to `/games` in the container.
Check the container log and confirm discovery on the PS2.

## Build from source

Run this from the repository root, then use the same run command with
`ps2servers-edge:local` as the image.

```sh
docker build -f packaging/docker/Dockerfile.edge -t ps2servers-edge:local .
```

The container workflow builds the amd64 and arm64 variants for version tags.
The repository owner must set the GHCR package visibility to **Public** after
the first successful publication to enable anonymous pulls.
