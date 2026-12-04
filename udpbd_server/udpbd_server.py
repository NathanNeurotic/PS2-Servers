#!/usr/bin/env python3
"""UDPBD server -- pure-Python port.

Serves a disk image (or block device) to a PlayStation 2 running Open PS2 Loader
over the UDPBD v2 protocol. The PS2 discovers the server automatically via a
broadcast on UDP port 0xBDBD -- no IP or port needs to be entered in OPL.

This is an independent reimplementation written from the published protocol
(struct layout in `udpbd.h`, behaviour in `main.cpp`). The original UDPBD server
and protocol are by **Rick Gaiser** (https://github.com/israpps/udpbd-server,
brought to GitHub by El_isra, Windows port by Alex Parrado). No upstream code is
copied here; only the wire protocol is reproduced so PS2 clients interoperate.

Standard library only -- runs identically on Windows, Linux and macOS, which is
why it replaces the Windows-only prebuilt binary in this repo.
"""

import argparse
import os
import select
import socket
import struct
import sys
import time
import stat
import errno
import subprocess

# --------------------------------------------------------------------------- #
# Protocol constants (from udpbd.h)
# --------------------------------------------------------------------------- #
UDPBD_PORT = 0xBDBD  # 48573 -- fixed; the PS2 broadcasts here to find us

CMD_INFO = 0x00        # client -> server
CMD_INFO_REPLY = 0x01  # server -> client
CMD_READ = 0x02        # client -> server
CMD_READ_RDMA = 0x03   # server -> client
CMD_WRITE = 0x04       # client -> server
CMD_WRITE_RDMA = 0x05  # client -> server
CMD_WRITE_DONE = 0x06  # server -> client

SECTOR_SIZE = 512
RECV_BUFLEN = 2048
STOP_POLL_SECONDS = 1.0
STATS_EXPIRY_SECONDS = 10.0
# Header (2 bytes) + block_type (4 bytes) = 6 bytes of RDMA overhead.
RDMA_MAX_PAYLOAD = 1472 - 2 - 4  # 1466


# --------------------------------------------------------------------------- #
# Header / block-type packing
#   header  (uint16, little-endian bitfield): cmd:5  cmdid:3  cmdpkt:8
#   block_type (uint32, little-endian bitfield): block_shift:4  block_count:9
# --------------------------------------------------------------------------- #
def pack_header(cmd, cmdid, cmdpkt):
    value = (cmd & 0x1F) | ((cmdid & 0x07) << 5) | ((cmdpkt & 0xFF) << 8)
    return struct.pack("<H", value)


def header_cmd(datagram):
    return datagram[0] & 0x1F


def unpack_header(datagram):
    value = struct.unpack_from("<H", datagram, 0)[0]
    return value & 0x1F, (value >> 5) & 0x07, (value >> 8) & 0xFF


def pack_block_type(block_shift, block_count):
    return struct.pack("<I", (block_shift & 0x0F) | ((block_count & 0x1FF) << 4))


def unpack_block_type(datagram, offset=2):
    value = struct.unpack_from("<I", datagram, offset)[0]
    return value & 0x0F, (value >> 4) & 0x1FF


# --------------------------------------------------------------------------- #
# Block device backed by an image file
# --------------------------------------------------------------------------- #
def _game_image_kind(f):
    """Names the game image format of an open image file, or returns None.

    A game .iso/.cso/.zso/.chd has no exFAT on it, so the PS2 mounts nothing and lists no games.
    """
    f.seek(0)
    boot = f.read(512)
    f.seek(0x8001)  # ISO 9660 primary volume descriptor: sector 16, after its type byte
    iso = f.read(5)
    f.seek(0)
    for magic, name in ((b"CISO", ".cso"), (b"ZISO", ".zso"), (b"ZSO\x00", ".zso"), (b"MComprHD", ".chd")):
        if boot.startswith(magic):
            return name
    # A disk (MBR/GPT boot signature) or a bare exFAT volume is served whatever its later bytes hold.
    if boot[3:11] == b"EXFAT   " or boot[510:512] == b"\x55\xaa":
        return None
    return ".iso" if iso == b"CD001" else None


class BlockDevice:
    def __init__(self, path, read_only=False):
        if path.startswith(("\\\\.\\", "\\\\?\\")):
            raise ValueError("Use --raw-device for a Windows disk/volume")
        try:
            mode = os.stat(path).st_mode
            raw = stat.S_ISBLK(mode)
            if not raw and not stat.S_ISREG(mode):
                raise ValueError("Image target must be a regular file")
        except OSError:
            raw = False  # Preserve the actual open error below.
        if raw:
            raise ValueError("Use --raw-device for a Linux disk/partition")
        self.path = path
        self.read_only = read_only
        try:
            mode = "rb" if read_only else "r+b"
            self._f = open(path, mode, buffering=0)
        except OSError as write_error:
            if read_only:
                raise
            self.read_only = True
            self._f = open(path, "rb", buffering=0)
            print("Warning: cannot open '{}' for writing: {}. Serving read-only; "
                  "saves / VMC writes will fail.".format(path, write_error),
                  file=sys.stderr)
        try:
            self._f.seek(0, os.SEEK_END)
            self.size = self._f.tell()
            self._f.seek(0)
        except BaseException:
            self._f.close()
            raise
        if self.size // SECTOR_SIZE > 0xFFFFFFFF:
            # The protocol's sector count is 32 bits; a bigger image could not
            # even be announced to the console.
            self._f.close()
            raise ValueError("Image is larger than 2 TiB, the most UDPBD can serve")
        kind = _game_image_kind(self._f)
        if kind:
            self._f.close()
            raise ValueError(
                "this is a {} game image, not a disk. UDPBD serves a whole exFAT disk with DVD/ and CD/ "
                "folders on it, so the PS2 would see no games. To share the folder your games are in, use "
                "Virtual exFAT folder (--virtual-exfat) on the folder that holds DVD/ and CD/.".format(kind))

    def sector_count(self):
        return self.size // SECTOR_SIZE

    def seek(self, sector):
        self._f.seek(sector * SECTOR_SIZE)

    def read(self, size):
        data = self._f.read(size)
        if len(data) < size:  # past end of image -- pad so packet sizing stays correct
            data = data + b"\x00" * (size - len(data))
        return data

    def write(self, data):
        if self.read_only:
            return
        self._f.write(data)

    def close(self):
        try:
            self._f.close()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Server
# --------------------------------------------------------------------------- #
class UdpbdServer:
    def __init__(self, device, bind="", verbose=False, stats=None):
        self.bd = device
        self.verbose = verbose
        # Optional launcher.session_stats.SessionStats: one counter update per
        # command, summarised per console (--session-summary).
        self.stats = stats
        self._total_read = 0
        self._total_write = 0
        self._write_left = 0
        self._write_owner = None

        self._block_shift = None
        self._set_block_shift(5)  # default 128-byte blocks, matching upstream

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind((bind or "0.0.0.0", UDPBD_PORT))
        self._bind_addr = bind or "0.0.0.0"

    # -- RDMA block sizing ------------------------------------------------- #
    def _set_block_shift(self, shift):
        if shift == self._block_shift:
            return
        self._block_shift = shift
        self._block_size = 1 << (shift + 2)
        self._blocks_per_packet = RDMA_MAX_PAYLOAD // self._block_size
        self._blocks_per_sector = SECTOR_SIZE // self._block_size
        if self.verbose:
            print("Block size changed to {}".format(self._block_size))

    def _set_block_shift_for_sectors(self, sectors):
        # Pick the largest block size that still yields the minimum packet count
        # (fewest packets = least overhead; largest blocks = faster on the PS2).
        size = sectors * SECTOR_SIZE
        packets_min = -(-size // 1440)  # ceil
        if -(-size // 1024) == packets_min:
            shift = 7  # 512-byte blocks
        elif -(-size // 1280) == packets_min:
            shift = 6  # 256-byte blocks
        elif -(-size // 1408) == packets_min:
            shift = 5  # 128-byte blocks
        else:
            shift = 3  # 32-byte blocks
        self._set_block_shift(shift)

    def _record(self, addr, kind, count=1):
        stats = getattr(self, "stats", None)
        if stats is not None:
            stats.record(addr[0], kind, count)

    # -- command handlers -------------------------------------------------- #
    def _handle_info(self, addr, datagram):
        _, cmdid, _ = unpack_header(datagram)
        self._record(addr, "connections")  # the console (re)mounted the disk
        print("UDPBD_CMD_INFO from {}".format(addr[0]))
        self._write_left = 0  # reset any stale in-flight write state on console discovery/reboot
        self._print_stats()
        reply = pack_header(CMD_INFO_REPLY, cmdid, 1) + struct.pack(
            "<II", SECTOR_SIZE, self.bd.sector_count()
        )
        self.sock.sendto(reply, addr)

    def _handle_read(self, addr, datagram):
        _, cmdid, _ = unpack_header(datagram)
        _, sector_nr, sector_count = struct.unpack_from("<HIH", datagram, 0)
        if getattr(self.bd, "is_raw", False) and sector_nr + sector_count > self.bd.sector_count():
            raise OSError(errno.EINVAL, "Read request exceeds raw-device capacity")
        if self.verbose:
            print("UDPBD_CMD_READ(cmdid={}, start={}, count={})".format(
                cmdid, sector_nr, sector_count))

        self._write_left = 0  # starting a read resets any stale write state
        self._set_block_shift_for_sectors(sector_count)
        blocks_left = sector_count * self._blocks_per_sector
        self._total_read += blocks_left * self._block_size
        self._record(addr, "read")
        if getattr(self.bd, "is_raw", False):
            self.bd.seek(sector_nr, sector_count)
        else:
            self.bd.seek(sector_nr)

        cmdpkt = 1
        while blocks_left > 0:
            block_count = min(blocks_left, self._blocks_per_packet)
            blocks_left -= block_count
            data = self.bd.read(block_count * self._block_size)
            packet = (pack_header(CMD_READ_RDMA, cmdid, cmdpkt)
                      + pack_block_type(self._block_shift, block_count)
                      + data)
            self.sock.sendto(packet, addr)
            # Counted per packet sent, so a failed seek, read or send (which
            # the run loop reports as an error) is not counted as served.
            self._record(addr, "bytes", len(data))
            cmdpkt = (cmdpkt + 1) & 0xFF

    def _handle_write(self, addr, datagram):
        _, cmdid, _ = unpack_header(datagram)
        _, sector_nr, sector_count = struct.unpack_from("<HIH", datagram, 0)
        if self.verbose:
            print("UDPBD_CMD_WRITE(cmdid={}, start={}, count={})".format(
                cmdid, sector_nr, sector_count))
        self._record(addr, "write")
        if self.bd.read_only:
            print("Warning: write requested on a read-only image -- ignoring")
            self._record(addr, "errors")
        self._write_left = 0
        self._write_owner = (addr, cmdid)
        try:
            if getattr(self.bd, "is_raw", False):
                self.bd.seek(sector_nr, sector_count)
            else:
                if sector_nr + sector_count > self.bd.sector_count():
                    # Writing past the end would grow the image file.
                    raise OSError(errno.EINVAL, "Write request exceeds image size")
                self.bd.seek(sector_nr)
        except OSError:
            self._record(addr, "errors")
            reply = pack_header(CMD_WRITE_DONE, cmdid, (cmdid + 1) & 0xFF)
            self.sock.sendto(reply + struct.pack("<i", -1), addr)
            return
        self._write_left = sector_count * SECTOR_SIZE
        self._total_write += self._write_left

    def _handle_write_rdma(self, addr, datagram):
        _, cmdid, _ = unpack_header(datagram)
        if self._write_left <= 0:
            # no CMD_WRITE handshake in progress: a stray / duplicate / unsolicited
            # RDMA would otherwise be written at the *current* file offset (wherever
            # the last read/write left it) -- an arbitrary sector. Drop it.
            if self.verbose:
                print("Dropping unsolicited WRITE_RDMA from {}".format(addr[0]))
            return
        if getattr(self, "_write_owner", None) != (addr, cmdid):
            return  # a different peer/command cannot contribute to this write
        block_shift, block_count = unpack_block_type(datagram)
        size = block_count * (1 << (block_shift + 2))
        if len(datagram) < 6 + size:
            # truncated payload: drop it rather than write a short, misaligned block
            # (which would corrupt every following write in the sequence)
            if self.verbose:
                print("Dropping truncated WRITE_RDMA from {}".format(addr[0]))
            return
        size = min(size, self._write_left)  # never write past the requested region
        try:
            self.bd.write(datagram[6:6 + size])
            if size == self._write_left and hasattr(self.bd, "flush"):
                self.bd.flush()  # acknowledge only after the native flush succeeds
        except OSError as e:
            # disk full / I/O error / permission: abort the write and tell the
            # client it failed, rather than letting the exception kill the server.
            # A failing write is a real operational problem -> always report it.
            print("Write error from {}: {}".format(addr[0], e), file=sys.stderr)
            self._record(addr, "errors")
            self._write_left = 0
            reply = pack_header(CMD_WRITE_DONE, cmdid, (cmdid + 1) & 0xFF)
            self.sock.sendto(reply + struct.pack("<i", -1), addr)
            return
        self._write_left -= size
        if self._write_left <= 0:
            # signal failure on a read-only image instead of faking success, so the
            # PS2 client doesn't believe a save committed when nothing was written
            result = -1 if self.bd.read_only else 0
            reply = pack_header(CMD_WRITE_DONE, cmdid, (cmdid + 1) & 0xFF)
            reply += struct.pack("<i", result)
            self.sock.sendto(reply, addr)

    def _print_stats(self):
        print("Total read: {} KiB, total write: {} KiB".format(
            self._total_read // 1024, self._total_write // 1024))

    # -- main loop --------------------------------------------------------- #
    def run(self):
        ro = "read-only" if self.bd.read_only else "read/write"
        print("UDPBD server")
        print("  Image: {}  ({})".format(self.bd.path, ro))
        print("  Size : {} MiB / {} sectors".format(
            self.bd.size // (1024 * 1024), self.bd.sector_count()))
        print("  Listening on {}:{} (0x{:X}) -- PS2 finds it via broadcast".format(
            self._bind_addr, UDPBD_PORT, UDPBD_PORT))
        print("  In OPL: choose UDPBD; no IP or port to enter.")
        print()
        stats = getattr(self, "stats", None)
        next_expiry = time.monotonic() + STATS_EXPIRY_SECONDS
        try:
            while True:
                if stats is not None and time.monotonic() >= next_expiry:
                    stats.expire()  # consoles quiet for a minute get their line
                    next_expiry = time.monotonic() + STATS_EXPIRY_SECONDS
                # Wake up once a second, so a stop request (Ctrl+C, or the
                # launcher's Stop on Windows) lands even while no PS2 is
                # talking to us. The socket itself stays blocking, so replies
                # are sent exactly as before.
                try:
                    readable, _, _ = select.select([self.sock], [], [], STOP_POLL_SECONDS)
                except (OSError, ValueError):
                    break  # socket closed -> shut down
                if not readable:
                    continue
                try:
                    datagram, addr = self.sock.recvfrom(RECV_BUFLEN)
                except ConnectionResetError:
                    # Windows reports an ICMP port-unreachable from an earlier
                    # reply (a PS2 that reset or stopped listening) on the next
                    # recvfrom. UDP has no connection to lose: keep serving.
                    continue
                except OSError:
                    break  # socket closed -> shut down
                if len(datagram) < 2:  # smaller than the header: ignore
                    continue
                try:
                    cmd = header_cmd(datagram)
                    if cmd == CMD_INFO:
                        self._handle_info(addr, datagram)
                    elif cmd == CMD_READ and len(datagram) >= 8:
                        self._handle_read(addr, datagram)
                    elif cmd == CMD_WRITE and len(datagram) >= 8:
                        self._handle_write(addr, datagram)
                    elif cmd == CMD_WRITE_RDMA and len(datagram) >= 6:
                        self._handle_write_rdma(addr, datagram)
                    elif self.verbose:
                        print("Ignoring bad/short packet (cmd 0x{:x}) from {}".format(
                            cmd, addr[0]))
                except (struct.error, IndexError) as e:
                    # malformed packet (fuzzing / port scan): noise -> only if verbose
                    if self.verbose:
                        print("Bad packet from {}: {}".format(addr[0], e))
                except OSError as e:
                    # a system / network / disk error is a real problem -> always log
                    print("I/O error handling packet from {}: {}".format(
                        addr[0], e), file=sys.stderr)
                    self._record(addr, "errors")
        except KeyboardInterrupt:
            print("\nShutting down...")
            self._print_stats()
        finally:
            if stats is not None:
                stats.stop()
            self.sock.close()
            self.bd.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="UDPBD server -- serve an image, raw device or virtual exFAT folder to a PS2.")
    parser.add_argument("image", nargs="?", help="disk image file to serve")
    parser.add_argument("--raw-device", metavar="DEVICE",
                        help="Linux disk/partition or Windows raw disk/volume; read-only by default")
    parser.add_argument("--virtual-exfat", metavar="FOLDER",
                        help="serve a host folder as a read-only virtual exFAT disk")
    parser.add_argument("--exclusive", action="store_true",
                        help="unmount/lock a raw target for the server lifetime (required for writes)")
    parser.add_argument("--raw-write", action="store_true",
                        help="enable raw writes/VMC saves; requires --raw-device --exclusive")
    parser.add_argument("-r", "--read-only", action="store_true",
                        help="serve the image read-only (no saves / VMC writes)")
    parser.add_argument("-i", "--bind", default="", metavar="IP",
                        help="interface to bind (default: all interfaces)")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="log every read/write command")
    parser.add_argument("--session-summary", action="store_true",
                        help="print one SESSION line per console when it goes quiet "
                             "for a minute or the server stops")
    args = parser.parse_args(argv)

    if sum(bool(v) for v in (args.image, args.raw_device, args.virtual_exfat)) != 1:
        parser.error("Select exactly one image file, --raw-device or --virtual-exfat")
    if args.exclusive and not args.raw_device:
        parser.error("--exclusive requires --raw-device")
    if args.raw_write and (not args.raw_device or not args.exclusive or args.read_only):
        parser.error("--raw-write requires --raw-device --exclusive and cannot use --read-only")
    target = args.raw_device or args.virtual_exfat or args.image

    try:
        if args.raw_device or args.virtual_exfat:
            # Also supports invoking this standalone script outside the repo root.
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if root not in sys.path:
                sys.path.insert(0, root)
            if args.virtual_exfat:
                from launcher.virtual_exfat import VirtualExfat
                device = VirtualExfat(target)
                print("Virtual exFAT is read-only; restart after changing the folder. VMC writes are disabled.")
            else:
                from launcher.raw_storage import open_raw_device
                device = open_raw_device(target, writable=args.raw_write, exclusive=args.exclusive)
                if device.mount_warning:
                    print(device.mount_warning)
                print("Raw device: " + ("READ/WRITE — exclusive access; VMC writes enabled." if args.raw_write
                      else "read-only; VMC writes disabled."))
        else:
            device = BlockDevice(target, read_only=args.read_only)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print("Error: cannot open '{}': {}".format(target, e))
        if isinstance(e, PermissionError):
            print("Check access to this target and its parent directories. For a "
                  "file on an external drive, check the drive's mount permissions. "
                  "Raw devices require separate device access permissions.")
            if args.raw_device:
                print("Windows raw reads require administrator rights. On Linux, "
                      "use an account with read access to the selected block device "
                      "or run the Core command with sudo. Do not grant world-write access.")
        return 1

    stats = None
    if args.session_summary:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.isdir(os.path.join(root, "launcher")) and root not in sys.path:
            sys.path.append(root)
        from launcher.session_stats import SessionStats
        stats = SessionStats("udpbd")
    try:
        server = UdpbdServer(device, bind=args.bind, verbose=args.verbose, stats=stats)
    except OSError as e:
        device.close()
        print("Error: cannot bind UDP port 0x{:X}: {}".format(UDPBD_PORT, e))
        return 1

    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
