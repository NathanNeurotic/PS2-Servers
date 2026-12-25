# PS2 Servers Edge

Native UDPFS, SMBv1, and UDPBD for routers, NAS devices, Raspberry Pi systems, embedded Linux,
headless servers, and older computers. Also built for Windows and macOS as a
single binary for people who want no Python runtime.

```sh
go build ./cmd/ps2servers-edge
./ps2servers-edge udpfs --root /mnt/games --protocol-mode auto

# Serve read-only. The bare binary allows writes by default.
./ps2servers-edge udpfs --root /mnt/games --read-only
```

Edge is one edition of PS2 Servers; it does not replace the desktop launcher.
The default `auto` mode negotiates standard and Modulo clients independently so
both can transfer concurrently.

## Implemented

- SMBv1 file sharing (`smb`) and optional web management (`webui`)
- UDPFS discovery and canonical INFORM
- delayed Modulo-compatible fallback
- per-session sequence and response-socket state
- directory open/read, file open/read/seek/close, getstat
- MKDIR, REMOVE and RMDIR, acting on the entry named: a symlink is removed
  as itself and never followed to its target
- file write: WRITE_REQ / WRITE_DATA / WRITE_DONE, chunk assembly, O_CREAT,
  O_TRUNC and O_APPEND, one writer per file at a time
- retransmission, NACK handling, send windows, sequence wraparound
- optional Linux UDP window batching with partial-send fallback
- multiple clients and idle cleanup
- safe rooted filesystem; writes allowed unless `--read-only` is passed
- block access over UDPFS: `BREAD` / `BWRITE` against one `--block-device`
  image on handle 0, positional, bounds-checked against integer overflow
- ISO, CSO/CISO, ZSO/ZISO, with a `--compression-cache-size` block cache
- optional CHD with a `-tags chd` CGO build and libchdr
- `--no-compression` to serve containers as raw bytes (a diagnostic)
- `--metrics` periodic transfer counters
- `--session-summary` one `SESSION` line per console (udpfs, smb and udpbd)
- text and JSON logs
- graceful SIGINT/SIGTERM shutdown

## Writes

Writes are on by default in the bare binary. Saves require a client that
implements that write path and writable host storage. Pass `--read-only`
(or `RO=1`) to serve read-only.

The OpenWrt package still starts read-only unless the operator sets
`option read_only '0'` — a router share is often an entire attached disk.

Guarantees:

- a second peer opening the same file for writing gets `EBUSY`, since two
  consoles interleaving into one file would corrupt it
- a loader that takes over a console's endpoint keeps the old loader's open
  handles (Neutrino's FILEID), but can still open for writing, or delete, a
  file the old loader was writing: that one old handle is closed rather than
  the request refused with `EBUSY`
- writes to CSO/ZSO/CHD are refused with `EACCES` — those readers present a
  decompressed view, so writing at a decompressed offset would land bytes at
  the wrong place in the container
- one assembled write is capped at 8 MiB, so a peer cannot make the server
  buffer an arbitrary amount before anything is validated
- a chunk arriving out of order aborts the whole write with `EIO` rather than
  silently concatenating it into the wrong place
- completed writes are flushed with `fsync` before `WRITE_DONE` is sent
- REMOVE of a file a peer holds open for writing gets `EBUSY`; REMOVE of a
  folder is `EISDIR`, RMDIR of anything but a real, empty folder fails
  (`ENOTDIR` for a symlink, even one to a folder), and the share root
  cannot be removed
- on Windows, REMOVE of a read-only file gets `EACCES` and the file is
  kept, as the Desktop server answers there; elsewhere `unlink` does not
  look at a file's own permissions, and both servers delete it
- REMOVE and RMDIR refuse with `EACCES` a path that passes through a
  symlinked folder or a junction: DREAD lists a link to a folder as a
  folder, so a recursive delete from the console would otherwise empty the
  folder the link points at
- `--read-only` refuses MKDIR, REMOVE and RMDIR with `EACCES`, as it
  refuses a write

## Block access over UDPFS

`--block-device` serves one disk image through the `BREAD` (`0x28`) and `BWRITE`
(`0x2A`) opcodes, with or without a file share, from the same instance:

```sh
./ps2servers-edge udpfs --root /mnt/games --block-device /mnt/ps2.img
./ps2servers-edge udpfs --root /mnt/games --block-device /mnt/ps2.img --sector-size 2048
# Image-only service (no --root required):
./ps2servers-edge udpfs --block-device /mnt/ps2.img
```

This is the same feature as the Desktop server's `--block-device` and udpfsd's
`-bdpath`, and is distinct from the `udpbd` subcommand below — that is another
protocol on another port. One of `--root` or `--block-device` is required.
Empty-path GETSTAT reports sector-aligned image capacity, and CLOSE of handle 0
succeeds without closing the shared image.

The image lives on handle 0, which `OPEN` never hands out, so a client
addressing handle 0 is unambiguously addressing the image. Access is positional:
one image is shared by every session, and a seek cursor would let two consoles
move each other's read position. The image inherits `--read-only`.

Range checks are a subtraction, not `sector + count > sectorCount()`. The sector
arrives as `lo | hi<<32` and is fully client-controlled, and Go wraps silently
on signed overflow, so the addition form accepts values near `MaxInt64`: the
wrapped sum is negative and passes both bounds. On `BWRITE` that would be silent
corruption of the image at an offset the client picks.

On any other handle, `BREAD` and `BWRITE` address the file that handle opened,
in 512-byte sectors, with or without `--block-device`. That is how Neutrino's
UDPFS FILEID backend reads a game and saves to a VMC through handles its loader
opened. `BWRITE` there needs a handle opened for writing and is held to the
length it declares.

## UDPBD

Edge also serves a single disk image as a network block device, so choosing
Edge no longer means giving up a server the Desktop build has:

```sh
./ps2servers-edge udpbd --image /mnt/ps2.img          # read/write
./ps2servers-edge udpbd --image /mnt/ps2.img --read-only
```

UDPBD is a different level of abstraction from UDPFS. UDPFS is a network file
share: the console asks for a named file and a byte range. UDPBD is a network
hard drive: the console asks for numbered 512-byte sectors, and the filesystem
lives inside the image where only the PS2 interprets it. In OPL, pick UDPBD; no
IP or port is entered, the console finds the server by broadcast.

Implemented: INFO, READ with RDMA streaming and the upstream block-size
optimizer, and WRITE with the RDMA handshake. Out-of-range, truncated and
unsolicited RDMA packets are refused rather than written. A read-only image
reports failure rather than faking a successful save.

## Optional CHD builds

The standard Docker image bundles a static libchdr build on amd64 and arm64.
Generic CGO-free downloads omit CHD. To enable it from source, install libchdr and
build with `CGO_ENABLED=1 go build -tags chd ./cmd/ps2servers-edge`. Both
CHD-enabled builds advertise `game.chd.iso` and decode virtual aliases through
the same bounded cache as CSO/ZSO; direct `.chd` paths remain raw. CGO-free
downloads list real CHD files raw and do not advertise virtual CHD aliases.

## Optional Linux UDP batching

`--udp-batch` (or `UDP_BATCH=1`) enables Linux `sendmmsg` submission of unpaced
send windows and retransmission groups. It is off by default. Non-Linux hosts,
partial batches, and any `--tx-delay-ms` setting use the original per-packet
path. Sequence numbers, retransmission contents, metrics, and traces are
unchanged. Enable it only after measuring your own router; loopback benchmarks
have not established a universal throughput advantage.

## Not claimed

- CHD in generic static builds
- emulator or physical-console verification of the write paths

See [Edge setup](https://github.com/NathanNeurotic/PS2-Servers/blob/main/docs/EDGE.md), [protocol compatibility](https://github.com/NathanNeurotic/PS2-Servers/blob/main/docs/PROTOCOL-COMPATIBILITY.md),
and [architecture](https://github.com/NathanNeurotic/PS2-Servers/blob/main/docs/EDGE-ARCHITECTURE.md) for configuration, security,
and validation details.
