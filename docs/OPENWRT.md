# OpenWrt deployment

`packaging/openwrt/` is an OpenWrt package-source layout. Build it through the
OpenWrt SDK for the exact target and release used by the router. Do not rename a
generic Go binary to `.ipk`; OpenWrt package architecture identifiers come from
the SDK.

## Configuration

The package installs `/etc/config/ps2servers-edge`. The UDPFS and web dashboard
defaults are shown below; SMB and UDPBD also have disabled sections. The complete
shipped file is [here](../packaging/openwrt/files/ps2servers-edge.config).

```text
config udpfs 'main'
    option enabled '1'
    option root '/mnt/sda1/PS2'
    option bind '0.0.0.0'
    option port '62966'
    option data_port '0'
    option protocol 'auto'
    option single_port '0'
    option read_only '1'
    option peer_timeout '1h'
    option tx_delay_ms '0'
    option udp_batch '0'
    option log_format 'text'
    option verbose '0'
    option block_device ''
    option sector_size '512'
    option no_compression '0'
    option compression_cache_size '32'
    option metrics '0'
    option metrics_period '1m'
    option session_summary '0'

config webui 'webui'
    option enabled '0'
    option port '8082'
    option bind '0.0.0.0'
    option auth_user 'admin'
    option auth_pass ''
    option insecure '0'
    option run_as_root '0'
```

The UDPFS options map to Edge flags as follows:

| Option | Flag | Notes |
|---|---|---|
| `enabled` | — | `0` stops the service starting at boot |
| `root` | `--root` | game directory; must be mounted before the service starts, or empty for block-only mode |
| `bind` | `--bind` | `0.0.0.0` listens on every interface; a specific IP binds both sockets |
| `port` | `--port` | discovery port, UDP 62966 (`0xF5F6`) |
| `data_port` | `--data-port` | `0` picks automatically; set it for strict firewalls |
| `protocol` | `--protocol-mode` | `auto`, `standard`, or `modulo` |
| `single_port` | `--single-port` | carry all traffic on the discovery port |
| `read_only` | `--read-only` | **`1` is read-only. Set `0` to let the console save.** |
| `peer_timeout` | `--peer-timeout` | idle session timeout, `1m`–`24h` |
| `tx_delay_ms` | `--tx-delay-ms` | inter-packet pacing; raise it if a slow router drops packets |
| `udp_batch` | `--udp-batch` | opt-in Linux UDP window batching; off by default and used only when pacing is zero |
| `log_format` | `--log-format` | `text` or `json` |
| `verbose` | `--verbose` | protocol-level logging |
| `block_device` | `--block-device` | disk image served over UDPFS block access; empty is off |
| `sector_size` | `--sector-size` | multiple of 512, at most 65536; only applied with `block_device` |
| `no_compression` | `--no-compression` | serve CSO/ZSO as raw bytes; a diagnostic, see below |
| `compression_cache_size` | `--compression-cache-size` | decompressed blocks kept per image, `0`–`4096` |
| `metrics` | `--metrics` | log periodic transfer counters |
| `metrics_period` | `--metrics-period` | how often, `1s`–`24h`; only applied with `metrics` |
| `session_summary` | `--session-summary` | one `SESSION` line per console when it goes quiet for a minute, is pushed out past 64 tracked consoles, or the service stops; also in the `smb` and `udpbd` sections |

The `procd` service runs as the dedicated `ps2edge` user, restarts on failure,
and passes the UCI values to the first-party Edge CLI. If the game mount is not
yet available, Edge exits cleanly and `procd` retries it after the mount appears.

### Writes are opt-in on this platform

`read_only` ships as `1`, so a fresh install serves read-only even though the
Edge binary itself defaults to writable. A router share is frequently an entire
attached disk and the service is unauthenticated on the LAN, so the platform
default is the cautious one.

**Set `option read_only '0'` to let a console write its saves.** That is the
only switch; there is no separate write option, and it governs the block device
as well as the file share.

### Serving a disk image

`block_device` serves one image over UDPFS block access (`BREAD`/`BWRITE`) from
the same instance already serving files, so a console can reach a game folder
and a virtual drive without a second service:

For block-device-only service, clear the default root as well; leave it set to
serve files and the image together:

```sh
uci set ps2servers-edge.main.root=''
uci set ps2servers-edge.main.block_device='/mnt/sda1/ps2.img'
uci set ps2servers-edge.main.read_only='0'
uci commit ps2servers-edge
service ps2servers-edge restart
```

The image must be readable — and, for saves, writable — by the `ps2edge` user
the service runs as, not by root. An image owned by `root:root` with mode `0644`
produces a share that mounts and then fails every write.

This is distinct from the `udpbd` subcommand, which speaks a different protocol
on its own port and has its own config section — see below.

### Compression and metrics

`compression_cache_size` bounds how many decompressed blocks Edge keeps per open
image. It exists because a console reading sequentially touches the same block
repeatedly, and re-inflating it each time is wasted CPU on exactly this class of
hardware. The default of 32 is a few hundred kilobytes; raise it on a router
with RAM to spare, and set `0` to disable caching.

`no_compression` serves CSO/ZSO containers as the raw bytes on disk and stops
them standing in for a missing `.iso`. It is a **diagnostic**, not a way to save
CPU: a PS2 cannot interpret container bytes, so a share configured this way will
not load compressed games.

`metrics` is off by default. The counters go to stdout, `procd` forwards stdout
to syslog, and a router logging a snapshot every minute indefinitely is a cost
worth opting into rather than inheriting.

## Serving SMB, and running more than one service

Edge serves three protocols, and the package starts each as its own `procd`
instance, so a board can run several at once. Each has its own config section
and its own `enabled` flag.

**SMB is what OPL's network game list and POPSTARTER use.** Before Edge gained
it, a router had to fall back on the host's Samba — which modern builds ship
with SMBv1 disabled and OPL cannot talk to. It is off by default because
enabling it exposes a share with no password, which should be a decision rather
than something inherited from an upgrade.

```
config smb 'smb'
        option enabled '1'
        option share 'games=/mnt/sda1/PS2'
        option port '1111'
        option read_only '0'
```

`share` is `NAME=PATH`, and several may be given separated by spaces — so a
share path cannot contain one.

**Set OPL's *SMB Port* to 1111.** Not 445: ports below 1024 need root and this
runs as `ps2edge`.

`udpbd` serves **one disk image** rather than a directory, unlike `udpfs` and
`smb`:

```
config udpbd 'udpbd'
        option enabled '1'
        option image '/mnt/sda1/ps2.img'
```

Both are read-only by default here, for the same reason `udpfs` is.

### Telling a launcher the board is ready

`status_port` answers router status queries, so a launcher can show whether the
box is ready and whether a transfer is in flight — the point being not to cut
power to a board mid-write. `0` is off; `-1` is the standard discovery port.

**Only one service should claim it.** That port is `udpfs`'s, and `udpfs`
already serves discovery on it, so `smb` and `udpbd` ship with `status_port
'0'`. Setting several to `-1` would not break anything — a bind failure there
is logged and the service carries on — but *which* one answered would depend on
the order `procd` happened to start them, so a launcher would get a different
service's status across a reboot for no visible reason.

Set `-1` on `smb` or `udpbd` when it is the only service enabled on the
board.

### Web Management GUI

Edge includes an embedded, responsive Web GUI dashboard to manage all services without SSH or command-line experience:

```sh
uci set ps2servers-edge.webui.enabled='1'
uci set ps2servers-edge.webui.port='8082'
# Required to reach it from another device. Without a password the server
# refuses any non-loopback bind, which on a router means it will not start.
uci set ps2servers-edge.webui.auth_pass='pick something long'
uci commit ps2servers-edge
/etc/init.d/ps2servers-edge restart
```

Open `http://<router-ip>:8082` in any browser (phone or PC) to view live status,
configure all services with Save/Apply/Reset, and browse the directories this
board serves.

> [!IMPORTANT]
> The dashboard rewrites configuration and restarts services, so reaching it is
> equivalent to shell access on the router. It is not exposed without a
> password: set `auth_pass`, or set `insecure '1'` to have one generated and
> printed to the log on each start. There is no TLS — the password crosses the
> LAN in the clear, so it stops casual access, not packet capture.

The **Logs** view reads `logread -e ps2servers-edge`, so it shows every
instance's output, followed by the web UI's own live log.

> [!IMPORTANT]
> **Save and Restart need root on this platform** and are off by default. `uci
> commit` rewrites a file in `/etc/config` and restarting goes through
> `/etc/init.d`, neither of which an unprivileged service can do. Left alone,
> the dashboard shows status, reads configuration and browses your shares, and
> those two buttons report a permission error.
>
> `uci set ps2servers-edge.webui.run_as_root='1'` makes them work, by running
> the dashboard as root. That is a network-facing HTTP server running as root —
> password-protected and validating everything it writes, and still root. It is
> a real trade, which is why it is a choice rather than a default.
>
> An earlier version tried to have both by chowning the config file to the
> service user. That widened permissions *and* still could not commit, because
> the rename needs the directory.

### A bad value restarts the service in a loop

Edge validates these options at startup and exits with status 2 when one is out
of range. The service is configured `respawn 10 5 0`, where the trailing `0`
means unlimited retries, so a typo in a numeric option — `sector_size '500'`,
`compression_cache_size '99999'` — produces a service that restarts every five
seconds rather than one that fails visibly once. If the service will not stay
up, read the reason before re-checking the hardware:

```sh
logread -e ps2servers-edge
```

## SDK build outline

1. Install the matching OpenWrt SDK and fetch its feeds with
   `./scripts/feeds update -a`.
2. Copy `packaging/openwrt` into the SDK's packages feed as
   `feeds/packages/net/ps2servers-edge`. The Makefile includes
   `../../lang/golang/golang-package.mk`, so it must sit inside that feed.
3. Run `./scripts/feeds update -i packages` and
   `./scripts/feeds install ps2servers-edge`.
4. Set `PS2SERVERS_REPO_DIR` to the absolute PS2-Servers repository root.
   The package uses that checkout; pin it to the revision you intend to ship.
5. Run `make package/ps2servers-edge/{clean,compile} V=s`.
6. Install the resulting `.ipk` whose architecture is assigned by that SDK.

This outline follows the package Makefile; it has not been run against an SDK.

Releases provide the package source and generic Edge executables, not a
prebuilt package for every OpenWrt target. Build the package with the matching
SDK; a generic archive is not an installable `.ipk`.

## Storage and flash limits

On small routers, keep game images and optionally the Edge binary on attached
USB storage. The init script must start only after that mount is available. Use
a read-only game mount where practical.

## Firewall

The default discovery port is UDP 62966 (`0xF5F6`). Normal two-port mode also
uses an automatic data port; routers with strict firewall rules should configure
`data_port` explicitly or use `single_port 1`. Restrict exposure to the trusted
LAN zone.
