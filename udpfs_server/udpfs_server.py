#!/usr/bin/env python3
"""
UDPFS Server over UDPRDMA

Unified server for PS2 file and block device access.
UDPBD is a subset of UDPFS using block I/O messages (BREAD/BWRITE/INFO).

Usage:
    python udpfs_server.py --block-device disk.iso
    python udpfs_server.py --root-dir /path/to/serve
    python udpfs_server.py --block-device disk.iso --root-dir /path/to/serve

Examples:
    python udpfs_server.py -b game.iso                     # Block device only (UDPBD mode)
    python udpfs_server.py -d /home/user/ps2games          # Filesystem only
    python udpfs_server.py -b game.iso -d /games           # Both block device and filesystem
    python udpfs_server.py -b game.iso --sector-size 2048  # Custom sector size
    python udpfs_server.py -b game.iso --read-only         # Read-only mode
    python udpfs_server.py -d /games --enable-compression  # Transparent .zso/.cso/.chd decompression

Compression Support:
    With --enable-compression, the server transparently decompresses .zso (LZ4),
    .cso (zlib), and .chd (MAME CHD v5) files. Compressed files appear as .iso in
    directory listings.
    Requires 'lz4' package for ZSO support: pip install lz4
    Formats whose library is unavailable are not advertised: their files keep
    their real extension in listings instead of appearing as an unreadable .iso.
"""

import argparse
import collections
import errno
import math
import os
import queue
import re
import select
import socket
import stat as stat_mod
import struct
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass
from enum import IntEnum
from typing import Dict, List, Optional, Tuple

# Compressed ISO support
from compressed_iso import CompressedFileWrapper, ZsoFileWrapper, CsoFileWrapper, ChdFileWrapper, LIBCHDR_AVAILABLE
from compressed_iso.chd import exact_cd_iso_size
from compressed_iso.chd_cuebin import find_virtual_view, list_virtual_entries

# Router status protocol. Encoding only -- see docs/ROUTER-STATUS.md.
import router_status

# Check LZ4 availability for ZSO format
try:
    import lz4
    LZ4_AVAILABLE = True
except ImportError:
    LZ4_AVAILABLE = False


# Extension -> format id. The ONLY place an extension is mapped to a codec.
# '.ciso' and '.zso' both occur in the wild for the same containers -- several
# conversion tools write CSO as '.ciso' and ZSO as '.ziso', and udpfsd accepts
# both spellings. An extension we do not recognise is not a cosmetic problem:
# the file is never renamed to .iso, so the console simply cannot see it.
_EXTENSION_FORMATS = {
    '.zso': 'zso',
    '.ziso': 'zso',
    '.cso': 'cso',
    '.ciso': 'cso',
    '.chd': 'chd',
}


def _format_for_extension(file_path: str) -> Optional[str]:
    """Codec id ('zso'/'cso'/'chd') for a path's extension, or None."""
    return _EXTENSION_FORMATS.get(os.path.splitext(file_path)[1].lower())


def _supported_compressed_extensions() -> Tuple[str, ...]:
    """Compressed-image extensions this server can actually decompress.

    Built once at import and gated on library availability: a format whose
    library is missing must never be renamed to .iso in listings or probed as
    an .iso sibling, because the client would then open a file the server can
    only serve as raw container bytes. The tuple order is also the probe order
    when several compressed siblings of the same .iso exist.
    """
    # Derived from _EXTENSION_FORMATS, never a second hand-written list: an
    # alias added to the table but forgotten here would map to a codec while
    # staying unadvertised, so the console would never see the file. Dict order
    # is insertion order, which keeps the documented probe order.
    available = {
        'zso': LZ4_AVAILABLE,
        'cso': True,  # zlib is stdlib; CSO is always supported
        'chd': LIBCHDR_AVAILABLE,
    }
    return tuple(ext for ext, fmt in _EXTENSION_FORMATS.items() if available[fmt])


# The single source of truth for every extension predicate below (listing
# transform, .iso sibling probes, is-compressed checks). Do NOT hardcode
# '.zso'/'.cso'/'.chd' lists at call sites -- that drift is exactly how CHD
# files silently vanished from directory listings once before.
COMPRESSED_EXTENSIONS = _supported_compressed_extensions()


# Kernel receive-buffer sizes. The PS2 streams bursts of small datagrams, so
# any stall in the receive loop lets the socket buffer overflow -- and a dropped
# datagram costs a NACK plus a retransmit round-trip, which is far more
# expensive than the memory. udpfsd asks for the same 1 MB on its data socket
# (internal/udpfsd/data.go) and a small one on discovery, which only ever sees
# occasional broadcasts. Both are requests, not guarantees: the OS may cap them.
DATA_RECV_BUFFER_BYTES = 1 << 20
DISCOVERY_RECV_BUFFER_BYTES = 1 << 16
DATA_SEND_BUFFER_BYTES = 1 << 20
MAX_SEND_RETRIES = 10


def _widen_recv_buffer(sock, size: int) -> None:
    """Ask for a larger SO_RCVBUF, never shrinking one the OS already gave us.

    Best-effort by design: a platform that refuses the option, clamps it, or
    reports nonsense must not stop the server from serving.
    """
    try:
        current = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    except OSError:
        current = 0
    if current >= size:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
    except OSError:
        pass  # keep the default; smaller buffer is slower, not broken


def _widen_send_buffer(sock, size: int) -> None:
    """Best-effort ask for a larger SO_SNDBUF."""
    try:
        current = sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
    except OSError:
        current = 0
    if current >= size:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, size)
    except OSError:
        pass


class UdpfsBindError(OSError):
    def __init__(self, address, discovery, cause):
        ip, port = address
        role = "discovery" if discovery else "data"
        lines = [f"UDPFS could not bind the {role} socket on {ip or '0.0.0.0'}:{port} "
                 f"(UDP): {cause}"]
        winerror = getattr(cause, "winerror", None)
        if winerror in (10013, 10048):
            lines.append("Check for an existing listener in PowerShell: "
                         f"Get-NetUDPEndpoint -LocalPort {port}")
            lines.append("If no listener is listed, check Windows IPv4 UDP port exclusions: "
                         "netsh interface ipv4 show excludedportrange protocol=udp")
            if discovery and port == UDPFS_PORT:
                lines.append(f"PS2 clients normally discover UDPFS on UDP {port}. "
                             "Free that port and retry.")
            elif not discovery:
                lines.append("Set the Data Port to 0 to let Windows choose an available port.")
        super().__init__("\n".join(lines))
        self.errno = cause.errno
        self.winerror = winerror


def _open_udpfs_socket(address, recv_buffer, *, discovery=False):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # Winsock reuse can let two UDPFS instances bind the same endpoint,
        # leaving it ambiguous which server receives the datagrams.
        option = socket.SO_EXCLUSIVEADDRUSE if sys.platform == 'win32' else socket.SO_REUSEADDR
        sock.setsockopt(socket.SOL_SOCKET, option, 1)
        if discovery:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        _widen_recv_buffer(sock, recv_buffer)
        _widen_send_buffer(sock, DATA_SEND_BUFFER_BYTES)
        try:
            sock.bind(address)
        except OSError as exc:
            raise UdpfsBindError(address, discovery, exc) from exc
        sock.setblocking(False)
    except OSError:
        sock.close()
        raise
    return sock


def _is_transient_send_error(exc: OSError) -> bool:
    return getattr(exc, "errno", None) in {errno.ENOBUFS, errno.EAGAIN, errno.EWOULDBLOCK} or \
        getattr(exc, "winerror", None) in {10035, 10055}


def _send_with_retry(sock, packet: bytes, addr, send_lock, tx_delay_s: float = 0.0):
    delay = max(0.0, float(tx_delay_s or 0.0))
    for attempt in range(MAX_SEND_RETRIES):
        if delay:
            time.sleep(delay)
        try:
            with send_lock:
                sock.sendto(packet, addr)
            return
        except OSError as exc:
            if not _is_transient_send_error(exc) or attempt + 1 >= MAX_SEND_RETRIES:
                raise
            time.sleep(min(0.001 * (attempt + 1), 0.010))


# UDPRDMA Protocol Constants
UDPFS_PORT = 0xF5F6
UDPRDMA_SVC_UDPFS = 0xF5F5

# UDPRDMA Packet Types
class PacketType(IntEnum):
    DISCOVERY = 0
    INFORM = 1
    DATA = 2

# UDPRDMA Data Flags
class DataFlags(IntEnum):
    ACK = 1
    FIN = 2

# UDPFS Message Types (unified protocol - includes UDPBD subset)
class MsgType(IntEnum):
    # File operations
    OPEN_REQ      = 0x10
    OPEN_REPLY    = 0x11
    CLOSE_REQ     = 0x12
    CLOSE_REPLY   = 0x13
    READ_REQ      = 0x14
    WRITE_REQ     = 0x16
    WRITE_DATA    = 0x17
    WRITE_DONE    = 0x18
    LSEEK_REQ     = 0x1A
    LSEEK_REPLY   = 0x1B
    DREAD_REQ     = 0x1C
    DREAD_REPLY   = 0x1D
    GETSTAT_REQ   = 0x1E
    GETSTAT_REPLY = 0x1F
    MKDIR_REQ     = 0x20
    REMOVE_REQ    = 0x22
    RMDIR_REQ     = 0x24
    RESULT_REPLY  = 0x26
    # Block I/O operations (UDPBD subset)
    BREAD_REQ     = 0x28
    BWRITE_REQ    = 0x2A

# PS2 file mode flags
FIO_S_IFREG = 0x2000
FIO_S_IFDIR = 0x1000

# The reparse tag of a Windows junction. lstat() reports a junction as a
# directory, so only os.stat_result.st_reparse_tag tells one apart; the stat
# module defines this constant on Windows alone.
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003

# Limits
MAX_DATA_PAYLOAD = 1408  # Maximum UDPRDMA payload
MAX_HANDLES = 64  # open handles per client (matches udpfsd; was 32 originally)

# Multi-client session management
#
# A reap closes the peer's open file handles (see Session._run), and UDPFS has no
# DISCONNECT packet -- DISCOVERY/INFORM/DATA is the whole protocol -- so a paused
# console and a powered-off one are indistinguishable: both simply go quiet. The
# timeout is therefore a guess about which one we are looking at, and guessing
# wrong on a paused game costs the player their handles. Default matches upstream
# udpfsd (1 hour), which is field-proven and forgiving of idle play and long
# transfers. It cannot be disabled: without it, every console reboot strands a
# session (thread + queue + handles) until the server exits.
SESSION_TIMEOUT = 3600.0         # default seconds of peer inactivity before reaping (see --peer-timeout)
# Floor: 12x SESSION_SWEEP_INTERVAL (a reap is only ever +/-5s accurate) and 12x
# the client's own 5s udprdma_recv timeout, so a peer mid-operation can never be
# reaped. Ceiling: past a day it is "never" in all but name, and each stranded
# session holds a thread and up to MAX_HANDLES descriptors.
SESSION_TIMEOUT_MIN = 60.0
SESSION_TIMEOUT_MAX = 86400.0
SESSION_SWEEP_INTERVAL = 5.0     # how often the demux loop checks for idle sessions
# --verbose: a peer holding open files that sends no request for this long gets one
# line saying whether the console can still be reached (see _sweep_idle_sessions).
# Not less than 45 s: Windows and Linux keep a neighbour entry "reachable" for up to
# 45 s after the last ARP reply without asking again, so an earlier ARP check could
# read a cached answer from a console that has already died.
STALL_REPORT_AFTER = 45.0
# A console that receives an INFORM answers it with DATA. Neutrino's udprdma
# client sends 4 DISCOVERY probes over 5 s and then gives up, so a 4th probe
# with no DATA in between means the exchange is not getting through in one
# direction or the other. One line then says so (see _note_discovery). A probe more than UNANSWERED_DISCOVERY_GAP after
# the previous one starts a new attempt, which gets its own line.
UNANSWERED_DISCOVERY_HINT = 4
UNANSWERED_DISCOVERY_GAP = 30.0
# At most one --verbose ARP check at a time, server-wide: each one holds a
# thread for 9 s or more, and discovery traffic alone must not pile them up.
_DISCOVERY_ARP_SLOT = threading.Lock()
# Ceiling on concurrent peers. A session is a worker thread, a queue and up to
# MAX_HANDLES descriptors, and any unauthenticated datagram creates one, so
# without a cap a single host walking its source port can allocate without
# bound and hold it for --peer-timeout (an hour by default).
#
# 256 is far above any real deployment -- the count here is consoles on a LAN,
# and the largest plausible number is single digits -- while staying small
# enough that the worst case is survivable on the low-memory boards this also
# runs on. Configurable with --max-sessions for anyone who disagrees.
DEFAULT_MAX_SESSIONS = 256
# Floor of 1: a cap of zero would refuse the first console to say hello, which
# is a server that is running and useless.
MIN_MAX_SESSIONS = 1
# Seconds between eviction log lines. At the cap this path runs per packet.
SESSION_EVICT_LOG_INTERVAL = 60.0
HAS_PREAD = hasattr(os, 'pread')     # POSIX: lock-free positional block-device reads
HAS_PWRITE = hasattr(os, 'pwrite')

# Flow control
SEND_WINDOW = 8           # Max unacked packets in flight
WINDOW_ACK_TIMEOUT = 0.1  # Seconds to wait for window ACK
MAX_WINDOW_RETRIES = 200  # Max retries waiting for window ACK (matches IOP ~20s tolerance)

# Request size limits.
#
# READ carries an unbounded uint32 size, so a twelve-byte datagram used to be a
# 4 GiB allocation request -- from an unauthenticated peer, before any handle
# check that could reject it. BREAD is bounded by its uint16 sector count, but
# 65535 sectors is still ~32 MiB per packet at the default sector size, and the
# assembled write buffer had no ceiling of its own at all.
#
# One cap for all three, deliberately NOT Edge's 64 KiB for READ.
#
# Copying that number here was a mistake caught by CI: multiclient_selftest.py
# reads a 200,000-byte file in a single READ, so a 64 KiB ceiling refused a
# request an in-tree client actually makes. This server is the one validated
# against real consoles, so its limits have to be set by what real clients do,
# not by what the newer implementation happens to allow -- Edge's number was
# chosen for a 32 MB router and was never exercised against a large read.
#
# 8 MiB is far above anything observed (a console reads in sector-sized chunks)
# and still refuses the case the cap exists for: READ carries an unbounded
# uint32, so twelve bytes on the wire used to be a 4 GiB allocation request
# from an unauthenticated peer.
DEFAULT_MAX_TRANSFER_BYTES = 8 * 1024 * 1024
# Floor, mirroring Edge's minTransferCap: a cap so small that ordinary console
# requests fail is worse than no cap, so --max-transfer-bytes cannot go below it.
MIN_MAX_TRANSFER_BYTES = 256 * 1024


def _clamp_max_transfer(value):
    """Bound --max-transfer-bytes, the same way _clamp_peer_timeout does.

    Clamped rather than rejected, and it never raises: a bad number should not
    stop someone serving their games. The floor matters more than the ceiling --
    a mistyped 100 would otherwise produce a server that refuses every real
    request while looking perfectly healthy.

    Accepts anything int() or float() will take, so "8388608", "8388608.0" and
    8e6 all work, and rejects the rest -- including inf and nan, which float()
    accepts happily and int() then raises on.
    """
    try:
        value = int(value)
    except (TypeError, ValueError):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return DEFAULT_MAX_TRANSFER_BYTES
        if value != value or value in (float('inf'), float('-inf')):
            return DEFAULT_MAX_TRANSFER_BYTES
        value = int(value)
    if value <= 0:
        return DEFAULT_MAX_TRANSFER_BYTES
    return max(MIN_MAX_TRANSFER_BYTES, value)


def _clamp_max_sessions(value):
    """Bound --max-sessions. Never raises, like the other clamps here."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_SESSIONS
    return max(MIN_MAX_SESSIONS, value)


def _env_max_sessions():
    return _clamp_max_sessions(os.environ.get('MAX_SESSIONS'))


def _env_max_transfer():
    """MAX_TRANSFER_BYTES from the environment, never raising.

    _env_float raises on a non-numeric value, and int() raises on inf and nan,
    so reading this the obvious way meant MAX_TRANSFER_BYTES=oops aborted the
    server while the argument parser was still being built -- before argparse,
    so the user got a bare traceback instead of a message and --help did not
    work either. A malformed tuning knob must fall back to the documented
    default.
    """
    return _clamp_max_transfer(os.environ.get('MAX_TRANSFER_BYTES'))

# Fixed handle for block device
BLOCK_DEVICE_HANDLE = 0

# Compressed file format constants (for get_compressed_info)
ZSO_MAGIC = b'ZSO\x00'
CSO_MAGIC = 0x4F534943  # "CISO"


def open_compressed(file_path: str, cache_size: int = None) -> Optional[CompressedFileWrapper]:
    """Open a compressed file and return appropriate wrapper based on extension.
    
    Args:
        file_path: Path to the file
        cache_size: Number of blocks to cache (default: 32)
        
    Returns:
        CompressedFileWrapper subclass instance, or None if unsupported format
    """
    fmt = _format_for_extension(file_path)

    if fmt == 'zso':
        if not LZ4_AVAILABLE:
            return None
        return ZsoFileWrapper(file_path, cache_size)
    elif fmt == 'cso':
        return CsoFileWrapper(file_path, cache_size)
    elif fmt == 'chd':
        if not LIBCHDR_AVAILABLE:
            return None
        return ChdFileWrapper(file_path, cache_size)

    return None


def get_compressed_info(file_path: str) -> Optional[Tuple[int, str]]:
    """
    Get info about a compressed file without fully opening it.
    Returns (uncompressed_size, format_name) or None if not a supported compressed file.
    """
    fmt = _format_for_extension(file_path)

    try:
        with open(file_path, 'rb') as f:
            if fmt == 'chd':
                # CHD has different header structure
                header = f.read(64)
                if len(header) < 64:
                    return None
                
                # Check CHD magic "MComprHD"
                magic = header[0:8]
                if magic != b'MComprHD':
                    return None
                
                # Check version (only v5 supported)
                version = struct.unpack('>I', header[12:16])[0]
                if version != 5:
                    return None
                
                # Uncompressed size is at offset 32 (big-endian uint64 in v5)
                uncompressed_size = struct.unpack('>Q', header[32:40])[0]
                compressors = struct.unpack('>4I', header[16:32])
                hunk_size = struct.unpack('>I', header[56:60])[0]

                # For CD-format CHDs (cdlz/cdzl/cdfl), the stored uncompressed_size
                # counts full 2448-byte CD frames (2352 sector + 96 subcode).
                # We present as 2048-byte/sector ISO, so correct the size.
                _CD_FRAME_SIZE = 2448
                _CD_CODECS = (0x63646c7a, 0x63647a6c, 0x6364666c)  # cdlz, cdzl, cdfl
                unit_size = struct.unpack('>I', header[60:64])[0]
                # Same predicate as the CHD wrapper (compressed_iso/chd.py) and
                # udpfsd: a CD unit size OR a CD codec, AND whole 2448-byte-frame
                # hunks -- so the size reported here can never disagree with what
                # the read path extracts.
                if ((unit_size == _CD_FRAME_SIZE
                     or any(c in _CD_CODECS for c in compressors if c != 0))
                        and hunk_size > 0 and hunk_size % _CD_FRAME_SIZE == 0):
                    frames_per_hunk = hunk_size // _CD_FRAME_SIZE
                    total_hunks = (uncompressed_size + hunk_size - 1) // hunk_size
                    uncompressed_size = total_hunks * frames_per_hunk * 2048
                    # Drop the zero padding chdman adds after the last track.
                    exact = exact_cd_iso_size(file_path)
                    if exact:
                        uncompressed_size = exact

                return (uncompressed_size, 'CHD')
            
            header = f.read(24)
            # The ZSO/CSO wrappers need the full 24-byte header (magic, header
            # size, uncompressed size, block size, version, align) before they
            # can open the file. A shorter read -- a truncated or interrupted
            # download that happens to carry valid magic -- must NOT report
            # metadata: _resolve_compressed_sibling would then prefer this
            # unopenable candidate over a good later sibling and OPEN would fail.
            if len(header) < 24:
                return None

            magic = header[0:4]
            magic_int = struct.unpack('<I', magic)[0]
            
            if fmt == 'zso':
                if magic == ZSO_MAGIC:
                    uncompressed_size = struct.unpack('<Q', header[8:16])[0]
                    return (uncompressed_size, 'ZSO')
                elif magic == b'ZISO':
                    uncompressed_size = struct.unpack('<Q', header[8:16])[0]
                    return (uncompressed_size, 'ZISO')
            elif fmt == 'cso':
                if magic_int == CSO_MAGIC:
                    uncompressed_size = struct.unpack('<Q', header[8:16])[0]
                    return (uncompressed_size, 'CSO')
    except (IOError, struct.error):
        pass
    
    return None


@dataclass
class Header:
    """UDPRDMA base header (2 bytes)"""
    packet_type: int  # 4 bits
    seq_nr: int       # 12 bits

    @classmethod
    def unpack(cls, data: bytes) -> 'Header':
        val = struct.unpack('<H', data[:2])[0]
        return cls(
            packet_type=val & 0xF,
            seq_nr=(val >> 4) & 0xFFF
        )

    def pack(self) -> bytes:
        val = (self.packet_type & 0xF) | ((self.seq_nr & 0xFFF) << 4)
        return struct.pack('<H', val)


@dataclass
class DiscHeader:
    """Discovery/Inform header (4 bytes)"""
    service_id: int
    port: int = 0

    @classmethod
    def unpack(cls, data: bytes) -> 'DiscHeader':
        service_id, port = struct.unpack('<HH', data[:4])
        return cls(service_id=service_id, port=port)

    def pack(self) -> bytes:
        return struct.pack('<HH', self.service_id, self.port)


@dataclass
class DataHeader:
    """Data header (4 bytes)"""
    seq_nr_ack: int       # 12 bits
    flags: int            # 2 bits
    hdr_word_count: int   # 4 bits: app header size in 4-byte words
    data_byte_count: int  # 14 bits: data payload size

    @classmethod
    def unpack(cls, data: bytes) -> 'DataHeader':
        val = struct.unpack('<I', data[:4])[0]
        return cls(
            seq_nr_ack=val & 0xFFF,
            flags=(val >> 12) & 0x3,
            hdr_word_count=(val >> 14) & 0xF,
            data_byte_count=(val >> 18) & 0x3FFF
        )

    def pack(self) -> bytes:
        val = ((self.seq_nr_ack & 0xFFF) |
               ((self.flags & 0x3) << 12) |
               ((self.hdr_word_count & 0xF) << 14) |
               ((self.data_byte_count & 0x3FFF) << 18))
        return struct.pack('<I', val)


def _clamp_peer_timeout(seconds, warn=True):
    """Hold --peer-timeout inside [SESSION_TIMEOUT_MIN, SESSION_TIMEOUT_MAX]."""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        value = SESSION_TIMEOUT
    except OverflowError:
        # An int too big for a float (10**1000) is still a number, just an
        # unrepresentable one, so clamp it by sign like inf/-inf rather than
        # silently resetting it to the default and ignoring what was asked for.
        value = SESSION_TIMEOUT_MAX if seconds > 0 else SESSION_TIMEOUT_MIN
    if math.isnan(value):  # every comparison against NaN is False, so it would
        value = SESSION_TIMEOUT  # sail through the clamp and disable reaping
    clamped = min(max(value, SESSION_TIMEOUT_MIN), SESSION_TIMEOUT_MAX)
    if warn and clamped != value:
        print(f"Warning: --peer-timeout {value:g} is outside the supported "
              f"{SESSION_TIMEOUT_MIN:g}-{SESSION_TIMEOUT_MAX:g}s range; "
              f"using {clamped:g}.")
    return clamped


class FileHandle:
    """Represents an open file handle on the server"""
    def __init__(self, obj, is_dir: bool = False):
        self.obj = obj
        self.is_dir = is_dir

    def close(self):
        if self.is_dir:
            pass  # Directory entries are a list, nothing to close
        else:
            self.obj.close()

    def writable(self) -> bool:
        """Whether a WRITE or BWRITE can go through this handle.

        Asked before a write is taken, because the write itself cannot answer
        for these handles: a file opened 'rb' raises io.UnsupportedOperation,
        whose errno is None, and a compressed image's reader has no write at
        all, so the console was sent no WRITE_DONE and waited for one.
        """
        if self.is_dir:
            return False
        check = getattr(self.obj, 'writable', None)
        if check is None:
            return False
        try:
            return bool(check())
        except (OSError, ValueError):  # ValueError: the file is closed
            return False


def console_answers_arp(ip: str) -> Optional[bool]:
    """Whether the console at `ip` still answers ARP; None when the OS cannot tell.

    A console that has stopped sending may just be idle, or its IOP or network
    adapter may be down. Its UDPFS client answers nothing while idle, but its IP
    stack always answers ARP. One datagram to the discard port makes this machine
    re-resolve the console's MAC (the console drops it: nothing is bound there),
    and the neighbour table then says whether it replied."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"\0", (ip, 9))
    except OSError:
        return None
    time.sleep(9.0)  # stale -> delay (5 s) -> three probes 1 s apart -> resolved
    if os.name == "nt":
        cmd = ["powershell", "-NoProfile", "-Command",
               f"(Get-NetNeighbor -IPAddress {ip} -ErrorAction SilentlyContinue).State"]
    else:
        cmd = ["ip", "neigh", "show", ip]
    try:
        state = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               ).stdout.upper()
    except (OSError, subprocess.SubprocessError):
        return None
    if re.search(r"(?<!UN)REACHABLE", state):  # on any interface
        return True
    if "UNREACHABLE" in state or "FAILED" in state or "INCOMPLETE" in state:
        return False
    return None


def _session_prop(name):
    """A property that proxies a per-client field to the calling worker thread's
    Session (server._local.session). This lets every request handler keep using
    self.tx_seq_nr / self.handles / self.write_* verbatim while the underlying
    state is actually isolated per client."""
    def getter(self):
        return getattr(self._local.session, name)

    def setter(self, value):
        setattr(self._local.session, name, value)

    return property(getter, setter)


class UdpfsServer:
    """UDPFS Server over UDPRDMA - unified file and block device server"""

    # Optional launcher.session_stats.SessionStats (--session-summary): one
    # counter update per request, summarised per console. Separate from
    # self.stats, the server-wide totals printed at shutdown.
    session_stats = None

    def _session_record(self, addr, kind, count=1):
        stats = self.session_stats
        if stats is not None:
            stats.record(addr[0], kind, count)

    def _session_touch(self, addr):
        stats = self.session_stats
        if stats is not None:
            stats.touch(addr[0])

    def __init__(self, root_dir: Optional[str] = None,
                 block_device: Optional[str] = None,
                 port: int = UDPFS_PORT,
                 bind_ip: str = '',
                 sector_size: int = 512,
                 read_only: bool = False, verbose: bool = False,
                 enable_compression: bool = False,
                 compression_cache_size: int = 32,
                 peer_timeout: float = SESSION_TIMEOUT,
                 metrics: bool = False,
                 metrics_period: float = 60.0,
                 single_port: bool = False,
                 modulo_compat: bool = False,
                 data_port: int = 0,
                 tx_delay_ms: float = 0.0,
                 max_transfer_bytes: int = DEFAULT_MAX_TRANSFER_BYTES,
                 max_sessions: int = DEFAULT_MAX_SESSIONS):
        # Modulo's client only ever talked to Modulo's own bundled server, which is
        # single-socket, so the two always travel together.
        if modulo_compat:
            single_port = True
        self.modulo_compat = modulo_compat
        self.root_dir = os.path.realpath(root_dir) if root_dir else None
        self.port = port
        self.bind_ip = bind_ip
        self.sector_size = sector_size
        self.read_only = read_only
        self.verbose = verbose
        self.enable_compression = enable_compression
        self.compression_cache_size = compression_cache_size
        # Clamped here rather than in argparse so the CLI, PEER_TIMEOUT and the
        # launcher all get the same bounds. Clamp instead of reject: a bad number
        # should not stop someone from serving their games. 0 is NOT "disabled" --
        # it would reap every peer at the next sweep -- so it clamps up like any
        # other out-of-range value.
        self.session_timeout = _clamp_peer_timeout(peer_timeout)
        self.max_transfer_bytes = _clamp_max_transfer(max_transfer_bytes)
        self.max_sessions = _clamp_max_sessions(max_sessions)
        self._sessions_evicted = 0
        # None, not 0.0. time.monotonic() is time since boot on Linux, so on a
        # machine that has been up less than SESSION_EVICT_LOG_INTERVAL the
        # comparison against 0.0 suppresses the FIRST notice -- exactly the
        # case of a router that boots and is immediately flooded, which is when
        # the line matters most. Caught by CI, whose runners are seconds old.
        self._last_evict_log = None
        self.metrics = metrics
        self.metrics_period = metrics_period
        self.single_port = single_port
        self.tx_delay_s = max(0.0, float(tx_delay_ms or 0.0)) / 1000.0
        # Only ever sent in modulo_compat: its server advertises a friendly name in
        # the INFORM so its loader can label the source. Shares stay empty, matching
        # its CLI server (only its GUI wrapper ever fills them in). gethostname can
        # raise on a container or a host with no resolvable name, and this runs for
        # everyone -- a cosmetic label must not stop a server nobody asked to name.
        try:
            self.server_name = socket.gethostname().split('.')[0]
        except OSError:
            self.server_name = 'UDPFS'
        self.share_names: List[str] = []
        self._last_metrics = time.monotonic()

        if self.root_dir and not os.path.isdir(self.root_dir):
            print(f"Error: '{root_dir}' is not a directory")
            sys.exit(1)

        # Sharing discovery and data on one port requires one socket.
        if not single_port and data_port and data_port == port:
            print(f"Error: --data-port 0x{data_port:04X} is the same as the discovery "
                  f"port. Pick a different data port, or use --single-port to serve "
                  f"discovery and data on one port.")
            sys.exit(1)

        # Discovery socket, broadcast UDP. In single-port mode this socket also
        # carries the data stream, so it needs the data-sized receive buffer.
        self.sock = _open_udpfs_socket(
            ('', port), DATA_RECV_BUFFER_BYTES if single_port else DISCOVERY_RECV_BUFFER_BYTES,
            discovery=True)

        if single_port:
            # Compatibility mode: carry DISCOVERY *and* DATA on the one discovery
            # port instead of handing the client off to a separate ephemeral data
            # socket. Aliasing dsock to sock makes every send (INFORM included)
            # leave from the discovery port, and makes _send_inform advertise that
            # same port as the data port -- so a client that cannot follow the
            # normal two-port handshake never has to move. Costs nothing but the
            # per-peer port isolation, which nothing here relies on.
            self.dsock = self.sock
        else:
            # Data socket. Port 0 = ephemeral (the default): fine when the app's
            # own firewall rule allows the program on any port. Pin it with
            # --data-port when the data endpoint has to be predictable -- manual
            # firewall rules, port forwarding, or a restrictive NAT can't follow a
            # port that changes every launch.
            try:
                self.dsock = _open_udpfs_socket((bind_ip, data_port), DATA_RECV_BUFFER_BYTES)
            except OSError:
                self.sock.close()
                raise

        # Windows: a UDP recvfrom() raises ConnectionResetError (WinError 10054)
        # when a *previous* sendto() drew an ICMP port-unreachable -- e.g. the PS2
        # briefly not reading, or a transient network hiccup. UDP is
        # connectionless, so these resets are spurious; left uncaught they kill the
        # receive loop and drop the transfer mid-load (a "black screen on load" on
        # Win11). SIO_UDP_CONNRESET would tell Windows to stop reporting them,
        # but CPython's socket.ioctl() only accepts SIO_RCVALL,
        # SIO_KEEPALIVE_VALS and SIO_LOOPBACK_FAST_PATH, so this call raises
        # ValueError and does nothing. What actually keeps the server alive is
        # the OSError handling around both recvfrom() calls in run().
        if sys.platform == 'win32':
            SIO_UDP_CONNRESET = 0x9800000C
            for _s in (self.sock, self.dsock):
                try:
                    _s.ioctl(SIO_UDP_CONNRESET, struct.pack('I', 0))
                except (OSError, AttributeError, ValueError):
                    pass

        # Multi-client state: one Session per peer address, each with its own
        # protocol state (sequence numbers, handle table, write state) and worker
        # thread. The demultiplexer (run) never blocks on protocol work; per-client
        # blocking waits read from that client's own queue. See class Session and
        # the _session_prop(...) proxies below, which route the per-client fields
        # the handler methods use (self.tx_seq_nr, self.handles, ...) to the
        # calling worker thread's Session -- so the handler bodies are unchanged.
        self._local = threading.local()      # _local.session = current worker's Session
        self.sessions: Dict[Tuple[str, int], 'Session'] = {}
        self.sessions_lock = threading.Lock()
        self.send_lock = threading.Lock()    # serialize sends on the shared data socket
        self.bd_lock = threading.Lock()      # guards the block-device seek+read fallback
        self._shutdown = False
        self._last_sweep = time.monotonic()

        # Shared block device (handle 0): opened once, shared across all sessions.
        # Concurrent access uses positional I/O (bd_read/bd_write), never the
        # object's own file position.
        self.bd_fh: Optional[FileHandle] = None
        self.bd_fd: Optional[int] = None
        self.bd_sector_size = sector_size
        self.bd_sector_count = 0
        if block_device:
            mode = 'rb' if read_only else 'r+b'
            try:
                bd_file = open(block_device, mode)
            except IOError as e:
                print(f"Error: Cannot open '{block_device}': {e}")
                sys.exit(1)
            bd_file.seek(0, os.SEEK_END)
            bd_size = bd_file.tell()
            bd_file.seek(0)
            self.bd_sector_count = bd_size // sector_size
            self.bd_fh = FileHandle(bd_file, is_dir=False)
            try:
                self.bd_fd = bd_file.fileno()
            except (OSError, AttributeError):
                self.bd_fd = None

        # Statistics
        self.stats = {
            'discovery': 0,
            'open': 0,
            'close': 0,
            'read': 0,
            'write': 0,
            'bread': 0,
            'bwrite': 0,
            'lseek': 0,
            'dread': 0,
            'getstat': 0,
            'mkdir': 0,
            'remove': 0,
            'rmdir': 0,
            'bytes_read': 0,
            'bytes_written': 0,
        }

        # Live status line
        self._start_time = time.monotonic()
        self._last_status_time = 0.0
        self._last_status_bytes = 0
        self._status_visible = False

    # -- per-client state proxies (route to self._local.session; see Session) --
    peer_addr = _session_prop('peer_addr')
    tx_seq_nr = _session_prop('tx_seq_nr')
    tx_seq_nr_acked = _session_prop('tx_seq_nr_acked')
    rx_seq_nr_expected = _session_prop('rx_seq_nr_expected')
    tx_buffer = _session_prop('tx_buffer')
    tx_start_seq = _session_prop('tx_start_seq')
    handles = _session_prop('handles')
    next_handle = _session_prop('next_handle')
    write_handle = _session_prop('write_handle')
    write_is_block = _session_prop('write_is_block')
    write_sector_nr = _session_prop('write_sector_nr')
    write_sector_count = _session_prop('write_sector_count')
    write_data = _session_prop('write_data')
    write_total_chunks = _session_prop('write_total_chunks')
    write_received_chunks = _session_prop('write_received_chunks')

    # -- shared data-socket send + positional block-device I/O -------------
    def _sendto(self, packet: bytes, addr):
        """Send on the shared data socket under a lock (many worker threads)."""
        sock = self.dsock
        _send_with_retry(sock, packet, addr, self.send_lock, self.tx_delay_s)

    def bd_read(self, offset: int, n: int) -> bytes:
        """Thread-safe positional read of the shared block device."""
        if HAS_PREAD and self.bd_fd is not None:
            return os.pread(self.bd_fd, n, offset)
        with self.bd_lock:
            self.bd_fh.obj.seek(offset)
            return self.bd_fh.obj.read(n)

    def bd_write(self, offset: int, data: bytes) -> int:
        """Thread-safe positional write to the shared block device."""
        if HAS_PWRITE and self.bd_fd is not None:
            return os.pwrite(self.bd_fd, data, offset)
        with self.bd_lock:
            self.bd_fh.obj.seek(offset)
            n = self.bd_fh.obj.write(data)
            self.bd_fh.obj.flush()
            return n

    # -- session lifecycle -------------------------------------------------
    def _evict_oldest_session_locked(self):
        """Drop the least recently active peer. Caller holds sessions_lock.

        Least-recently-active rather than oldest-created: a console that has
        been streaming for an hour must outlive one that said hello and went
        quiet, and creation order says nothing about which is which.
        """
        victim = min(self.sessions.items(), key=lambda kv: kv[1].last_activity)
        addr, sess = victim
        self.sessions.pop(addr, None)
        sess.shutdown()
        return addr

    def _get_or_create_session(self, addr):
        with self.sessions_lock:
            sess = self.sessions.get(addr)
            if sess is None:
                # Bounded. A session is a thread, a queue and up to MAX_HANDLES
                # descriptors, and it is created by an unauthenticated datagram
                # -- one DISCOVERY per source port, held for --peer-timeout,
                # an hour by default. Nothing stopped a single host walking its
                # source port from making thousands, which on the low-memory
                # boards this also runs on is the whole machine.
                #
                # Evicting rather than refusing: a real console whose port
                # shifted (which happens, and which the UDPBD server has
                # explicit handling for) must still be able to get in. The
                # least recently active peer is the one least likely to be mid
                # game.
                if len(self.sessions) >= self.max_sessions:
                    dropped = self._evict_oldest_session_locked()
                    # Not verbose-gated, and rate-limited to one line a minute.
                    # At the cap this fires per packet from a new peer, which
                    # would bury every other line in the log -- but silence
                    # here means a console that mysteriously stops working with
                    # nothing to explain it.
                    now = time.monotonic()
                    self._sessions_evicted += 1
                    if (self._last_evict_log is None
                            or now - self._last_evict_log >= SESSION_EVICT_LOG_INTERVAL):
                        self._last_evict_log = now
                        self._print_event(
                            f"[{addr[0]}:{addr[1]}] session limit "
                            f"{self.max_sessions} reached -- dropped "
                            f"{dropped[0]}:{dropped[1]}, its open files closed "
                            f"({self._sessions_evicted} evicted so far; raise "
                            "--max-sessions, or lower --peer-timeout so idle "
                            "peers are reaped sooner)")
                sess = Session(self, addr)
                self.sessions[addr] = sess
                sess.start()
                self._session_record(addr, "connections")
            sess.last_activity = time.monotonic()
            return sess

    def _route_data(self, data: bytes, addr):
        """Demux a data datagram to its peer's session queue (demux thread)."""
        if len(data) < 2:
            return
        hdr = Header.unpack(data)
        if hdr.packet_type != PacketType.DATA:
            return
        # Three elements, always. The third is which local socket the datagram
        # arrived on, which only ps2servers_core reads -- but the shape is fixed
        # here so every consumer can unpack the same way. It used to be threaded
        # through a side map keyed on id(data), which is only safe for as long as
        # the object stays alive and silently returns another packet's value once
        # an id is reused.
        sess = self._get_or_create_session(addr)
        # Here, on the demux thread that also counts DISCOVERY, so the two never
        # race, and before any ACK wait can take the packet off the queue.
        sess.unanswered_discoveries = 0
        sess.data_routed = getattr(sess, "data_routed", 0) + 1
        sess.queue.put((data, addr, None))

    def _sweep_idle_sessions(self):
        now = time.monotonic()
        if now - self._last_sweep < SESSION_SWEEP_INTERVAL:
            return
        self._last_sweep = now
        if self.session_stats is not None:
            self.session_stats.expire()  # consoles quiet for a minute get their line
        with self.sessions_lock:
            idle = [(a, now - s.last_activity) for a, s in self.sessions.items()
                    if now - s.last_activity > self.session_timeout]
            for a, quiet in idle:
                self.sessions.pop(a).shutdown()
                # Not verbose-gated. A reap tells the client nothing (no packet
                # exists to tell it with) and takes its open handles and their
                # read positions with it, so if that console was only paused, its
                # next read fails against a session that no longer knows it. This
                # line is the sole trace anyone gets of why.
                self._print_event(
                    f"[{a[0]}:{a[1]}] idle {quiet:.0f}s > peer-timeout "
                    f"{self.session_timeout:.0f}s -- dropped, its open files "
                    f"closed (raise --peer-timeout if it was only paused)")
            # A game that hangs mid-load leaves a log that simply stops, which
            # reads the same whether the console stopped asking or stopped
            # working. One line per silence tells those apart.
            if self.verbose:
                for a, s in self.sessions.items():
                    last = getattr(s, "last_request", 0.0)
                    if (last and s.handles and not s.stall_reported
                            and now - last >= STALL_REPORT_AFTER):
                        s.stall_reported = True
                        self._report_stall(a, s, now - last,
                                           now - s.last_activity < STALL_REPORT_AFTER)

    def _note_discovery(self, addr, sess):
        """Say once per attempt that a console keeps asking but never answers.

        "INFORM sendto OK" only means the OS took the packet. Without this, a
        console whose replies go astray (wrong subnet, an IP address another
        device also uses, or different settings because the launcher read
        another IPCONFIG.DAT) leaves a log that looks healthy.
        """
        now = time.monotonic()
        count = getattr(sess, "unanswered_discoveries", 0)
        if now - getattr(sess, "last_discovery_at", 0.0) > UNANSWERED_DISCOVERY_GAP:
            count = 0
        sess.last_discovery_at = now
        sess.unanswered_discoveries = count = count + 1
        if count != UNANSWERED_DISCOVERY_HINT:
            return
        ip = addr[0]
        self._print_event(
            f"[{ip}:{addr[1]}] {UNANSWERED_DISCOVERY_HINT} DISCOVERY probes and no DATA "
            "back: the INFORM replies are not reaching the console, or its DATA is "
            "not reaching this server. Check that the PS2's IP address is on this "
            "PC's network and not used by another device. Launchers read "
            "IPCONFIG.DAT beside the running ELF first, so booting from MMCE, USB "
            "or HDD can use other network settings than mc0:/SYS-CONF.")
        if not self.verbose or not _DISCOVERY_ARP_SLOT.acquire(blocking=False):
            return

        data_before = getattr(sess, "data_routed", 0)

        def probe():
            try:
                answer = console_answers_arp(ip)
            finally:
                _DISCOVERY_ARP_SLOT.release()
            if getattr(sess, "data_routed", 0) != data_before:
                return  # DATA arrived while we were asking: the verdict is stale
            verdict = {
                True: f"an ARP reply for {ip} reached this PC; if the PS2 still "
                      f"cannot connect, another device may be using {ip}",
                False: f"nothing answered ARP for {ip}; this PC cannot reach "
                       "the PS2 on that address",
                None: f"the ARP check for {ip} was inconclusive; if `arp -a {ip}` "
                      "shows no entry, the PS2 is probably not on this PC's subnet",
            }[answer]
            self._print_event(f"[{ip}:{addr[1]}] {verdict}")

        try:
            threading.Thread(target=probe, name="udpfs-discovery-probe", daemon=True).start()
        except RuntimeError:
            _DISCOVERY_ARP_SLOT.release()  # out of threads: never take the loop down

    def _report_stall(self, addr, sess, quiet: float, still_sending: bool):
        head = f"[{addr[0]}:{addr[1]}] no request for {quiet:.0f}s"
        reply = getattr(sess, "last_bread_reply", None)
        if reply:
            head += (f"; last BREAD handle={reply['handle']} sector={reply['sector']}"
                     f" requested={reply['requested']} read={reply['read']}"
                     f" reply={reply['completion']}")
        head += (f"; pending_reply_packets={len(getattr(sess, 'tx_buffer', []))}"
                 f" next_tx={getattr(sess, 'tx_seq_nr', 'unknown')}"
                 f" last_ack={getattr(sess, 'tx_seq_nr_acked', 'unknown')}")
        if still_sending:
            self._print_event(f"{head}, but the console is still sending "
                              "(out-of-sequence DATA or DISCOVERY; see the lines above)")
            return

        stalled_at = sess.last_request

        def probe():
            verdict = {
                True: "neighbor reports REACHABLE; this does not confirm UDPFS or game progress",
                False: "neighbor is unresolved; the console or network path may be unavailable",
                None: "could not tell whether the console still answers ARP",
            }[console_answers_arp(addr[0])]
            if sess.last_request != stalled_at:
                return  # it resumed while we were asking; the verdict is already stale
            self._print_event(f"{head} -- {verdict}")

        try:
            threading.Thread(target=probe, name="udpfs-stall-probe", daemon=True).start()
        except RuntimeError:
            pass  # out of threads: a diagnostic must never take the server loop down

    def _emit_metrics(self):
        """Periodically log transfer/op stats when --metrics is enabled."""
        if not self.metrics:
            return
        now = time.monotonic()
        if now - self._last_metrics < self.metrics_period:
            return
        self._last_metrics = now
        with self.sessions_lock:
            nclients = len(self.sessions)
        s = self.stats
        self._print_event(
            "[metrics] clients=%d read=%s written=%s "
            "ops(open=%d read=%d bread=%d write=%d bwrite=%d dread=%d)" % (
                nclients, self._format_bytes(s['bytes_read']),
                self._format_bytes(s['bytes_written']),
                s['open'], s['read'], s['bread'], s['write'], s['bwrite'], s['dread']))

    def _shutdown_all_sessions(self):
        self._shutdown = True
        with self.sessions_lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for s in sessions:
            s.shutdown()
        # Wait for worker threads to finish before the caller closes shared
        # resources (the block device in _cleanup), avoiding a shutdown race.
        for s in sessions:
            s._thread.join(timeout=2.0)
        if self.session_stats is not None:
            self.session_stats.stop()

    def run(self):
        """Main server loop"""
        print(f"UDPFS Server")
        if self.root_dir:
            print(f"  Root: {self.root_dir}")
        if self.bd_fh is not None:
            print(f"  Block device: handle={BLOCK_DEVICE_HANDLE}, "
                  f"sectors={self.bd_sector_count:,}, "
                  f"sector_size={self.bd_sector_size}")
        print(f"  Discovery bind: 0.0.0.0:{self.port} (0x{self.port:04X})")
        addr, port = self.dsock.getsockname()
        if self.single_port:
            print(f"  Data bind: {addr}:{port} (0x{port:04X}) [single-port mode]")
        else:
            print(f"  Data bind: {addr}:{port} (0x{port:04X})")
        print(f"  Mode: {'read-only' if self.read_only else 'read-write'}")
        if self.enable_compression:
            formats = [ext[1:].upper() for ext in COMPRESSED_EXTENSIONS]
            print(f"  Compression: enabled ({', '.join(formats)})")

        print(f"  Listening...")
        print()
        while not self._shutdown:
            try:
                socks = [self.sock] if self.single_port else [self.sock, self.dsock]
                r, _, _ = select.select(socks, [], [], 1.0)
                for ready in r:
                    if ready is self.sock:
                        try:
                            if self.single_port:
                                # One socket carries both packet types here, so
                                # dispatch on the UDPRDMA type instead of on which
                                # socket it arrived from.
                                data, addr = self.sock.recvfrom(4096)
                                if (len(data) >= 2 and Header.unpack(data).packet_type
                                        == PacketType.DISCOVERY):
                                    self._handle_discovery(data, addr)
                                else:
                                    self._route_data(data, addr)
                            else:
                                data, addr = self.sock.recvfrom(2048)
                                self._handle_discovery(data, addr)
                        except OSError:
                            # BlockingIOError (no datagram) or a spurious Windows
                            # ConnectionResetError -- never let one datagram's
                            # error kill the whole server loop.
                            pass
                    elif ready is self.dsock:
                        try:
                            data, addr = self.dsock.recvfrom(4096)
                            self._route_data(data, addr)
                        except OSError:
                            # BlockingIOError (no datagram) or a spurious Windows
                            # ConnectionResetError -- never let one datagram's
                            # error kill the whole server loop.
                            pass
                self._sweep_idle_sessions()
                self._emit_metrics()
            except KeyboardInterrupt:
                if self._status_visible:
                    sys.stdout.write(f"\r{'':<79}\r")
                print("\nShutting down...")
                self._shutdown_all_sessions()
                self._cleanup()
                self._print_stats()
                break

    def _format_bytes(self, n: int) -> str:
        """Format byte count as human-readable string"""
        if n < 1024:
            return f"{n} B"
        elif n < 1024 * 1024:
            return f"{n / 1024:.1f} KB"
        elif n < 1024 * 1024 * 1024:
            return f"{n / (1024 * 1024):.1f} MB"
        else:
            return f"{n / (1024 * 1024 * 1024):.1f} GB"

    def _update_status(self):
        """Update in-place status line (throttled to 1/sec)"""
        now = time.monotonic()
        if now - self._last_status_time < 1.0:
            return
        elapsed = now - self._start_time
        dt = now - self._last_status_time if self._last_status_time else elapsed
        bytes_delta = self.stats['bytes_read'] + self.stats['bytes_written'] - self._last_status_bytes

        # Build compact op counts (only non-zero)
        ops = []
        for key in ('bread', 'read', 'write', 'bwrite', 'open', 'close', 'dread', 'getstat', 'lseek'):
            v = self.stats[key]
            if v > 0:
                ops.append(f"{key}:{v:,}")
        op_str = ' '.join(ops) if ops else 'idle'

        # Throughput
        rate = bytes_delta / dt if dt > 0 else 0
        total_bytes = self.stats['bytes_read'] + self.stats['bytes_written']
        h, rem = divmod(int(elapsed), 3600)
        m, s = divmod(rem, 60)

        line = f"[{h:02d}:{m:02d}:{s:02d}] {op_str} | {self._format_bytes(total_bytes)} @ {self._format_bytes(int(rate))}/s"
        sys.stdout.write(f"\r{line:<79}")
        sys.stdout.flush()

        self._last_status_time = now
        self._last_status_bytes = total_bytes
        self._status_visible = True

    def _print_event(self, msg: str):
        """Print an event message, clearing the status line first.

        Never raises: a filename/path with characters outside the console's code
        page (e.g. Polish 'l-stroke' on a cp1252 console) must not abort the
        calling handler -- doing so would skip the reply sent after this log line
        and stall the PS2 (empty game list / black screen). Belt-and-suspenders
        alongside the stream-level errors='backslashreplace' set in serve.py, so
        standalone runs (python udpfs_server.py ...) are covered too.
        """
        if self._status_visible:
            sys.stdout.write(f"\r{'':<79}\r")
            self._status_visible = False
        try:
            print(msg)
        except UnicodeEncodeError:
            enc = sys.stdout.encoding or 'ascii'
            print(msg.encode(enc, 'backslashreplace').decode(enc, 'replace'))

    def _cleanup(self):
        """Close the shared block device (each session closes its own handles)."""
        if self.bd_fh is not None:
            try:
                self.bd_fh.close()
            except Exception:
                pass

    def _resolve_path(self, client_path: str) -> Optional[str]:
        """Resolve client path to absolute path within root_dir."""
        if self.root_dir is None:
            return None

        # Strip leading slashes
        while client_path.startswith('/') or client_path.startswith('\\'):
            client_path = client_path[1:]

        # Normalize separators
        client_path = client_path.replace('\\', '/')
        
        # Resolve
        resolved = os.path.realpath(os.path.join(self.root_dir, client_path))

        # Ensure within root. Compare against root_dir verbatim: it was
        # realpath()-normalized at startup, so it never needs cleanup here --
        # a doubled backslash is only ever the legitimate lead of a UNC root
        # (\\server\share\...), and collapsing it made every request against a
        # NAS root fail containment (EACCES on all opens). Append os.sep only
        # when missing: realpath keeps the trailing separator on bare drive
        # roots ('C:\') and on '/', and blindly appending another would make
        # serving a whole drive fail the same way.
        prefix = (self.root_dir if self.root_dir.endswith(os.sep)
                  else self.root_dir + os.sep)
        if not resolved.startswith(prefix) and resolved != self.root_dir:
            return None

        return resolved

    def _resolve_entry(self, client_path: str) -> Optional[str]:
        """Resolve a client path to the directory entry it names, unfollowed.

        For MKDIR, REMOVE and RMDIR, which act on an entry rather than on what
        it points at. _resolve_path() realpath()s the whole path, so for a
        symlink it returns the link's target: REMOVE of 'link.elf' ->
        'GAMES/real.elf' deleted real.elf, answered 0 and left the link, and
        RMDIR of a link to an empty folder removed that folder. Here only the
        parent is realpath()ed and must lie inside the root, exactly as
        _resolve_path() requires; the last component is joined as given, so the
        operation meets the link itself, as unlink(2), rmdir(2) and mkdir(2) do.

        '' (and '/', '.') is the root itself, as in _resolve_path(). None for an
        escape, and for a path ending in '..', which names no entry of its own.
        """
        if self.root_dir is None:
            return None
        parts = [p for p in client_path.replace('\\', '/').split('/')
                 if p not in ('', '.')]
        if not parts:
            return self.root_dir
        name = parts[-1]
        if name == '..':
            return None
        parent = self._resolve_path('/'.join(parts[:-1]))
        if parent is None:
            return None
        entry = os.path.join(parent, name)
        # The OS must address exactly the entry that was checked. On Windows a
        # name qualified with another drive ('Q:x') makes join() discard the
        # parent, and trailing dots and spaces are stripped from a final
        # component ('...' names the parent itself, which for a top-level
        # request is the share root).
        if os.path.abspath(entry) != entry:
            return None
        return entry

    def _through_linked_folder(self, client_path: str) -> bool:
        """True when a folder the path passes through is a symlink or junction.

        The second gate for REMOVE and RMDIR, after _resolve_entry(), which
        accepts a link on the way as long as it resolves inside the root.
        Deleting through one deletes what is in the folder it points at, which
        the console never named: lstat() reports a Windows junction as a
        directory, so DREAD lists one as a folder, and a console deleting a
        folder recursively would go into the junction and empty its target.
        Symlinks are refused as well, as Edge refuses them -- its DREAD lists
        any link to a folder as a folder. The link itself, the last
        component, remains the console's to delete.

        A folder that cannot be lstat()ed raises the OSError, for the operation
        to answer with. It must not count as clean: realpath() in
        _resolve_entry() steps over a folder that does not exist, or a file,
        when a '..' follows it, so 'missing/../fulllink/keep.bin' reached FULL
        through the link while this walk stopped at 'missing'.
        """
        parts = [p for p in client_path.replace('\\', '/').split('/')
                 if p not in ('', '.')]
        for depth in range(1, len(parts)):
            # Joined as _resolve_path() joins it, so this walks the path that
            # _resolve_entry() resolved.
            folder = os.path.join(self.root_dir, '/'.join(parts[:depth]))
            st = os.lstat(folder)
            if (stat_mod.S_ISLNK(st.st_mode) or
                    getattr(st, 'st_reparse_tag', 0) == IO_REPARSE_TAG_MOUNT_POINT):
                return True
        return False

    def _transform_compressed_name(self, name: str) -> str:
        """Append .iso to supported compressed names for directory listing."""
        if not self.enable_compression:
            return name
        lower_name = name.lower()
        for ext in COMPRESSED_EXTENSIONS:
            if lower_name.endswith(ext):
                return name + '.iso'
        return name

    def _resolve_compressed_sibling(self, path: str) -> Optional[str]:
        """Resolve a virtual ISO alias to its compressed source.

        Canonical aliases append .iso to the complete container name, so
        'Game.cso.iso' maps only to 'Game.cso'. Legacy 'Game.iso' aliases probe
        same-stem containers and prefer one whose header parses. Direct paths
        never come through this resolver and therefore remain raw.
        """
        if not self.enable_compression or not path.lower().endswith('.iso'):
            return None
        base_path = path[:-4]
        canonical_ext = os.path.splitext(base_path)[1].lower()
        if canonical_ext in COMPRESSED_EXTENSIONS:
            resolved = self._resolve_path(base_path)
            if resolved and os.path.exists(resolved):
                return resolved
            if resolved and resolved != self.root_dir:
                dirname, stem = os.path.split(resolved)
                requested_stem = os.path.splitext(stem)[0]
                try:
                    listing = os.listdir(dirname)
                except OSError:
                    listing = []
                for entry in listing:
                    entry_stem, entry_ext = os.path.splitext(entry)
                    if entry_stem != requested_stem or entry_ext.lower() != canonical_ext:
                        continue
                    candidate = os.path.join(dirname, entry)
                    if self._resolve_path(os.path.relpath(candidate, self.root_dir)):
                        return candidate
            return None

        candidates: List[str] = []
        seen = set()

        def _add(host_path):
            if host_path and host_path not in seen and os.path.exists(host_path):
                seen.add(host_path)
                candidates.append(host_path)

        for ext in COMPRESSED_EXTENSIONS:
            _add(self._resolve_path(base_path + ext))

        # Fold only the extension, never the stem: case-distinct games must not
        # bind to one another on a case-sensitive filesystem.
        resolved_base = self._resolve_path(base_path)
        if resolved_base and resolved_base != self.root_dir:
            dirname, stem = os.path.split(resolved_base)
            try:
                listing = os.listdir(dirname)
            except OSError:
                listing = []
            by_ext: Dict[str, str] = {}
            for entry in listing:
                entry_stem, entry_ext = os.path.splitext(entry)
                if entry_stem == stem:
                    by_ext.setdefault(entry_ext.lower(), entry)
            for ext in COMPRESSED_EXTENSIONS:
                entry = by_ext.get(ext)
                if not entry:
                    continue
                candidate = os.path.join(dirname, entry)
                if self._resolve_path(os.path.relpath(candidate, self.root_dir)):
                    _add(candidate)

        if not candidates:
            return None
        for candidate in candidates:
            if get_compressed_info(candidate) is not None:
                return candidate
        return candidates[0]

    def _resolve_virtual_chd(self, path: str):
        """Resolve a missing CUE/BIN alias to a supported CD CHD, if enabled.

        Physical entries win. The provider also suppresses the complete pair if
        either generated name collides with a real directory entry.
        """
        if (not self.enable_compression or
                not path.lower().endswith(('.cue', '.bin'))):
            return None
        resolved = self._resolve_path(path)
        if resolved is None:
            return None
        try:
            if self._through_linked_folder(path):
                return None
        except OSError:
            return None
        entry_path = self._resolve_entry(path)
        if entry_path is not None and os.path.lexists(entry_path):
            return None
        if os.path.lexists(resolved):
            return None
        return find_virtual_view(resolved)

    def _get_compressed_stat(self, file_path: str, original_stat) -> Optional[dict]:
        """Get stat info for a compressed file, returning uncompressed size."""
        info = get_compressed_info(file_path)
        if info is None:
            return None

        uncompressed_size, format_name = info
        return {
            'mode': FIO_S_IFREG,
            'attr': 0,
            'size': uncompressed_size & 0xFFFFFFFF,
            'hisize': (uncompressed_size >> 32) & 0xFFFFFFFF,
            'ctime': self._encode_time(original_stat.st_ctime),
            'atime': self._encode_time(original_stat.st_atime),
            'mtime': self._encode_time(original_stat.st_mtime),
        }

    def _virtual_stat(self, view, original_stat) -> dict:
        """Use the CHD timestamps with the virtual CUE/BIN size."""
        stat_info = self._stat_to_bytes(original_stat)
        stat_info['mode'] = FIO_S_IFREG
        stat_info['size'] = view.size & 0xFFFFFFFF
        stat_info['hisize'] = (view.size >> 32) & 0xFFFFFFFF
        return stat_info

    def _alloc_handle(self, obj, is_dir: bool = False) -> int:
        """Allocate a new handle"""
        if len(self.handles) >= MAX_HANDLES:
            return -errno.EMFILE

        handle_id = self.next_handle
        self.next_handle += 1
        self.handles[handle_id] = FileHandle(obj, is_dir)
        return handle_id

    def _free_handle(self, handle_id: int):
        """Free a handle"""
        # Block device handle cannot be closed
        if handle_id == BLOCK_DEVICE_HANDLE:
            return
        if handle_id in self.handles:
            try:
                self.handles[handle_id].close()
            except Exception:
                pass
            del self.handles[handle_id]

    def _encode_time(self, timestamp: float) -> bytes:
        """Encode Unix timestamp to PS2 iox_stat_t time format (8 bytes)."""
        try:
            t = time.localtime(timestamp)
            return struct.pack('<BBBBBBH',
                0,           # unused
                t.tm_sec,
                t.tm_min,
                t.tm_hour,
                t.tm_mday,
                t.tm_mon,
                t.tm_year
            )
        except (OSError, ValueError):
            return b'\x00' * 8

    def _stat_to_bytes(self, st) -> dict:
        """Convert os.stat_result to PS2-compatible stat fields"""
        mode = 0
        if stat_mod.S_ISREG(st.st_mode):
            mode = FIO_S_IFREG
        elif stat_mod.S_ISDIR(st.st_mode):
            mode = FIO_S_IFDIR

        return {
            'mode': mode,
            'attr': 0,
            'size': st.st_size & 0xFFFFFFFF,
            'hisize': (st.st_size >> 32) & 0xFFFFFFFF,
            'ctime': self._encode_time(st.st_ctime),
            'atime': self._encode_time(st.st_atime),
            'mtime': self._encode_time(st.st_mtime),
        }

    def _flags_to_mode(self, flags: int, file_exists: bool = True) -> str:
        """Convert PS2 open flags to Python file mode"""
        access = flags & 0x03
        if access == 0x01:  # O_RDONLY
            return 'rb'
        elif access == 0x02:  # O_WRONLY
            if flags & 0x0100:  # O_APPEND
                return 'ab'
            elif flags & 0x0400:  # O_TRUNC
                return 'wb'
            elif flags & 0x0200:  # O_CREAT
                return 'r+b' if file_exists else 'wb'
            else:
                return 'r+b'
        elif access == 0x03:  # O_RDWR
            if flags & 0x0200:  # O_CREAT
                if flags & 0x0400:  # O_TRUNC
                    return 'w+b'
                else:
                    return 'a+b' if (flags & 0x0100) else ('r+b' if file_exists else 'w+b')
            else:
                return 'r+b'
        return 'rb'

    # --- UDPRDMA packet handling ---

    def _maybe_answer_status(self, data: bytes, addr) -> bool:
        """Answer a router status query. True if the packet was one.

        Unlike almost everything else in this region, this is NOT overridden by
        ps2servers_core.AutoUdpfsServer -- both discovery handlers call this one
        implementation, so the two editions cannot answer differently. See
        docs/ROUTER-STATUS.md.

        Called before the UDPFS service-ID guard and before anything that
        creates a session. A launcher polling once a second has to stay
        invisible to the console being served, and must not occupy a slot in the
        very session count it is reporting.

        The reply goes out on the discovery socket, which is where the query
        arrived, so a client using a connected UDP socket sees it come back from
        the address it sent to. In --single-port mode dsock is aliased to sock,
        so this is still the right socket.
        """
        if not router_status.is_status_query(data):
            return False
        packet = router_status.build_status_reply(
            self._status_state(),
            self._status_flags(),
            len(self.sessions),
            time.monotonic() - self._start_time,
            self._status_name(),
        )
        _send_with_retry(self.sock, packet, addr, self.send_lock, self.tx_delay_s)
        return True

    def _status_name(self) -> str:
        """The display name for a status reply.

        NOT self.server_name. That one is a protocol field: it goes out in the
        modulo INFORM and a real PS2 loader shows it, so it stays exactly what
        it has always been -- the bare hostname -- and is not touched here.

        A status reply is read by launchers and dashboards, where a bare
        hostname says nothing about what answered; Edge identifies itself as
        "PS2 Servers Edge" and this should be as recognisable. The host is kept
        after the product name because the field's real use is telling several
        boxes apart when more than one answers.
        """
        host = (self.server_name or "").strip()
        return "PS2 Servers ({})".format(host) if host else "PS2 Servers"

    def _status_state(self) -> int:
        """Collapse the server into the five states a client understands."""
        # A share that has become unreadable -- an unmounted USB stick, the
        # ordinary failure on router hardware -- is reported rather than
        # hidden. Answering "ready" would send someone hunting the network for
        # a storage fault.
        if self.root_dir and not os.path.isdir(self.root_dir):
            return router_status.STATE_DEGRADED
        # Busy means a transfer is in flight, and it is why this protocol
        # carries a state rather than just answering "yes, I am here": a board
        # wired to console power must not be cut mid-write.
        try:
            sessions = list(self.sessions.values())
        except RuntimeError:
            # The dict changed while being copied. A status poll is the last
            # thing that should raise, so report what is certain.
            return router_status.STATE_READY
        for sess in sessions:
            if getattr(sess, "rx_streaming", False) or getattr(sess, "write_handle", -1) >= 0:
                return router_status.STATE_BUSY
        return router_status.STATE_READY

    def _status_flags(self) -> int:
        flags = router_status.FLAG_UDPFS
        if self.read_only:
            flags |= router_status.FLAG_READ_ONLY
        return flags

    def _handle_discovery(self, data: bytes, addr: Tuple[str, int]):
        """Handle DISCOVERY packet.

        NOT the implementation the launcher runs. ps2servers_core.
        AutoUdpfsServer overrides this method, and the launcher registry points
        at ps2servers_core.py, so editing this copy alone changes nothing for
        the GUI, the packaged app, or `python -m launcher --serve udpfs`. It is
        live only for `python udpfs_server/udpfs_server.py`, the standalone
        entry point the README documents.

        Six methods are overridden this way; tests/test_server_override_contract
        .py pins the list. Change behaviour in ps2servers_core.py, and mirror it
        here only if the standalone server needs it too.
        """
        if len(data) < 6:
            return

        # Before the service-ID guard below, which is what makes older servers
        # ignore this packet and therefore what makes the feature additive.
        if self._maybe_answer_status(data, addr):
            return

        hdr = Header.unpack(data)
        if hdr.packet_type != PacketType.DISCOVERY:
            return

        disc = DiscHeader.unpack(data[2:10])

        if disc.service_id != UDPRDMA_SVC_UDPFS:
            return

        self.stats['discovery'] += 1

        # First contact from a console is the most useful line this server can
        # print. It proves packets are arriving and names the address they came
        # from, which is what separates "the PS2 never reached us" (wrong subnet,
        # firewall, wrong interface) from "it reached us but the reply went
        # astray". Without it a misconfigured setup is silent on both sides and
        # there is nothing to debug from. Reported by a tester who could not tell
        # the two cases apart.
        #
        # Only the first discovery per peer is announced: both client families
        # keep broadcasting discovery for the life of a transfer, so logging
        # every one would bury the transfer log. --verbose shows them all.
        with self.sessions_lock:
            first_contact = addr not in self.sessions

        # Ensure a per-client session (and its worker thread) exists for this peer.
        sess = self._get_or_create_session(addr)

        if first_contact:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] DISCOVERY received -- console found this server")
        elif self.verbose:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] DISCOVERY seq={hdr.seq_nr}")
        self._note_discovery(addr, sess)
        if self.modulo_compat:
            now = time.monotonic()
            last = getattr(sess, '_last_disc', None)
            if (last is not None and last[0] == hdr.seq_nr and now - last[1] < 2.0):
                # Duplicate discovery probe (broadcast + unicast) -- repeat previous INFORM without advancing tx_seq_nr
                hdr_inform = Header(packet_type=PacketType.INFORM, seq_nr=(sess.tx_seq_nr - 1) & 0xFFF)
                disc = DiscHeader(service_id=UDPRDMA_SVC_UDPFS, port=0)
                self._sendto(hdr_inform.pack() + disc.pack() + self._info_payload(), addr)
                return
            sess._last_disc = (hdr.seq_nr, now)
            sess.rx_seq_nr_expected = (hdr.seq_nr + 1) & 0xFFF

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] DISCOVERY -> INFORM")
        self._send_inform(addr, sess)

    def _handle_data(self, data: bytes, addr: Tuple[str, int]):
        """Handle DATA packet containing UDPFS message"""
        if len(data) < 6:
            return

        hdr = Header.unpack(data)
        if hdr.packet_type != PacketType.DATA:
            return
        data_hdr = DataHeader.unpack(data[2:6])
        payload = data[6:]
        hdr_size = data_hdr.hdr_word_count * 4
        payload_size = hdr_size + data_hdr.data_byte_count
        actual_payload = payload[:payload_size] if payload_size > 0 else b''

        # Delayed ACKs must not rewind send progress or acknowledge unsent data.
        if data_hdr.flags & DataFlags.ACK:
            self._acknowledge_tx(data_hdr.seq_nr_ack)

        # Pure ACK (no payload) - done
        if payload_size == 0 and (data_hdr.flags & DataFlags.ACK):
            return

        # Handle NACK - update acked position and retransmit
        if payload_size == 0 and not (data_hdr.flags & DataFlags.ACK):
            # NACK seq_nr_ack = expected seq, so acked up to expected-1
            self._acknowledge_tx((data_hdr.seq_nr_ack - 1) & 0xFFF)
            if self.verbose:
                self._print_event(f"  NACK received, retransmit from seq={data_hdr.seq_nr_ack}")
            self._retransmit_from(addr, data_hdr.seq_nr_ack)
            return

        # Check sequence number
        if hdr.seq_nr != self.rx_seq_nr_expected:
            prev_seq = (self.rx_seq_nr_expected - 1) & 0xFFF
            if hdr.seq_nr == prev_seq:
                # Duplicate of last processed packet - re-ACK and retransmit response
                if self.verbose:
                    self._print_event(f"  Duplicate seq={hdr.seq_nr}, re-ACK + retransmit")
                self._send_ack(addr, is_ack=True)
                if self.tx_buffer:
                    self._retransmit_from(addr, self.tx_buffer[0][0])
                return
            elif hdr.seq_nr == 0:
                # Assume the peer is reestablishing the connection, reset the connection state
                if self.verbose:
                    self._print_event(f"  Received seq={hdr.seq_nr}, assuming the peer was reset")
                self.tx_seq_nr = 0
                self.tx_buffer = []
                self.tx_start_seq = 0
                self.tx_seq_nr_acked = 0
                self.rx_seq_nr_expected = 0
            else:
                if self.verbose:
                    self._print_event(f"  WARNING: Expected seq={self.rx_seq_nr_expected}, got {hdr.seq_nr}")
                self._send_ack(addr, is_ack=False)
                return

        self.rx_seq_nr_expected = (self.rx_seq_nr_expected + 1) & 0xFFF
        self._local.session.rx_streaming = True
        self._local.session.last_request = time.monotonic()
        self._local.session.stall_reported = False

        # Immediate ACK - lets PS2's udprdma_send() return quickly,
        # so it can enter udprdma_recv() (5s timeout) while we process
        self._send_ack(addr, is_ack=True)

        if len(actual_payload) == 0:
            return

        msg_type = actual_payload[0]

        # File operations
        if msg_type == MsgType.OPEN_REQ:
            self._handle_open(addr, actual_payload)
        elif msg_type == MsgType.CLOSE_REQ:
            self._handle_close(addr, actual_payload)
        elif msg_type == MsgType.READ_REQ:
            self._handle_read(addr, actual_payload)
        elif msg_type == MsgType.WRITE_REQ:
            self._handle_write_req(addr, actual_payload)
        elif msg_type == MsgType.WRITE_DATA:
            self._handle_write_data(addr, actual_payload)
        elif msg_type == MsgType.LSEEK_REQ:
            self._handle_lseek(addr, actual_payload)
        elif msg_type == MsgType.DREAD_REQ:
            self._handle_dread(addr, actual_payload)
        elif msg_type == MsgType.GETSTAT_REQ:
            self._handle_getstat(addr, actual_payload)
        elif msg_type == MsgType.MKDIR_REQ:
            self._handle_mkdir(addr, actual_payload)
        elif msg_type == MsgType.REMOVE_REQ:
            self._handle_remove(addr, actual_payload)
        elif msg_type == MsgType.RMDIR_REQ:
            self._handle_rmdir(addr, actual_payload)
        # Block I/O operations (UDPBD subset)
        elif msg_type == MsgType.BREAD_REQ:
            self._handle_bread(addr, actual_payload)
        elif msg_type == MsgType.BWRITE_REQ:
            self._handle_bwrite_req(addr, actual_payload)
        else:
            self._print_event(f"[{addr[0]}:{addr[1]}] Unknown message type: 0x{msg_type:02x}")
            self._send_ack(addr, is_ack=True)

    def _prepare_directory_entries(self, entries):
        """Build one advertised namespace, retaining real names over aliases."""
        entries = list(entries)
        real_names = {entry.name for entry in entries}
        prepared = []
        for entry in entries:
            display_name = self._transform_compressed_name(entry.name)
            if display_name == entry.name:
                prepared.append({'name': display_name, 'source': entry,
                                 'stat_info': None})
                continue
            if display_name in real_names or len(display_name.encode('utf-8')) > 255:
                continue
            try:
                st = entry.stat(follow_symlinks=False)
                compressed_stat = self._get_compressed_stat(entry.path, st)
            except OSError:
                continue
            if compressed_stat is None:
                continue
            prepared.append({'name': display_name, 'source': entry,
                             'stat_info': compressed_stat})

        # A CD CHD contributes both virtual names as one collision-sensitive
        # pair. The provider receives the full directory snapshot so it can
        # suppress both aliases if either real name already exists.
        if self.enable_compression:
            sources = {os.path.abspath(entry.path): entry for entry in entries}
            directory = os.path.dirname(entries[0].path) if entries else self.root_dir
            for name, view in list_virtual_entries(directory, entries):
                source = sources.get(os.path.abspath(view.chd_path))
                if source is None:
                    continue
                try:
                    st = source.stat(follow_symlinks=False)
                except OSError:
                    continue
                virtual_stat = self._virtual_stat(view, st)
                prepared.append({'name': name, 'source': source,
                                 'stat_info': virtual_stat, 'virtual': view})
        return prepared

    # --- File operation handlers ---

    def _handle_open(self, addr: Tuple[str, int], payload: bytes):
        """Handle OPEN_REQ"""
        if len(payload) < 8:
            self._send_open_reply(addr, -errno.EINVAL)
            return

        _, is_dir, flags, mode = struct.unpack('<BBHi', payload[:8])
        path_bytes = payload[8:]
        path = path_bytes.split(b'\x00')[0].decode('utf-8', errors='replace')

        self.stats['open'] += 1
        self._session_record(addr, "list" if is_dir else "open")

        resolved = self._resolve_path(path)
        entry_path = self._resolve_entry(path)
        real_entry_exists = entry_path is not None and os.path.lexists(entry_path)
        real_file_exists = (resolved is not None and os.path.exists(resolved)) or real_entry_exists

        # Check for compressed version when .iso is requested but file doesn't exist
        compressed_resolved = None
        if not real_file_exists:
            compressed_resolved = self._resolve_compressed_sibling(path)
        virtual_view = None
        if not real_file_exists and compressed_resolved is None:
            virtual_view = self._resolve_virtual_chd(path)

        if resolved is None and compressed_resolved is None and virtual_view is None:
            self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> EACCES (path traversal or no root_dir)")
            self._send_open_reply(addr, -errno.EACCES)
            return

        if is_dir:
            # Directory open
            try:
                entries = self._prepare_directory_entries(list(os.scandir(resolved)))
                handle = self._alloc_handle({'entries': entries, 'index': 0}, is_dir=True)
                if handle < 0:
                    self._send_open_reply(addr, handle)
                    return
                st = os.stat(resolved)
                stat_info = self._stat_to_bytes(st)
                self._print_event(f"[{addr[0]}:{addr[1]}] DOPEN '{path}' -> handle={handle}")
                self._send_open_reply(addr, handle, stat_info=stat_info)
            except OSError as e:
                self._print_event(f"[{addr[0]}:{addr[1]}] DOPEN '{path}' -> error: {e}")
                self._send_open_reply(addr, -e.errno)
        else:
            # File open
            if self.read_only and (flags & 0x02):  # O_WRONLY or O_RDWR
                self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> EACCES (read-only)")
                self._send_open_reply(addr, -errno.EACCES)
                return

            if virtual_view is not None:
                # PS2 flags encode O_RDONLY as 1, O_WRONLY as 2 and O_RDWR as
                # 3. Virtual image views never accept creation, truncation,
                # append, or writes, even when the server is otherwise writable.
                if ((flags & 0x03) != 0x01 or
                        (flags & (0x0100 | 0x0200 | 0x0400))):
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> EACCES "
                        "(virtual CD CHD is read-only)")
                    self._send_open_reply(addr, -errno.EACCES)
                    return
                wrapper = None
                try:
                    wrapper = virtual_view.open(self.compression_cache_size)
                    st = os.stat(virtual_view.chd_path, follow_symlinks=False)
                    stat_info = self._virtual_stat(virtual_view, st)
                    handle = self._alloc_handle(wrapper, is_dir=False)
                    if handle < 0:
                        wrapper.close()
                        self._send_open_reply(addr, handle)
                        return
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> handle={handle}, "
                        f"size={virtual_view.size} (virtual CD CHD)")
                    self._send_open_reply(addr, handle, stat_info=stat_info)
                except (ImportError, ValueError, OSError, struct.error) as e:
                    if wrapper is not None:
                        wrapper.close()
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> virtual CHD error: "
                        f"{type(e).__name__}: {e}")
                    self._send_open_reply(addr, -errno.EIO)
                return

            actual_resolved = compressed_resolved if compressed_resolved else resolved

            # Check if the file exists (skip for O_CREAT)
            if not os.path.exists(actual_resolved) and not (flags & 0x0200):
                self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> ENOENT (file not found)")
                self._send_open_reply(addr, -errno.ENOENT)
                return

            # Only a virtual ISO alias decodes. An existing container path is raw.
            is_compressed = compressed_resolved is not None

            py_mode = self._flags_to_mode(flags, file_exists=os.path.exists(actual_resolved))
            try:
                # Create parent directories if O_CREAT and they don't exist
                if (flags & 0x0200) and not os.path.exists(os.path.dirname(actual_resolved)):
                    os.makedirs(os.path.dirname(actual_resolved), exist_ok=True)

                if is_compressed:
                    # Open compressed file with wrapper
                    wrapper = None
                    try:
                        wrapper = open_compressed(actual_resolved, self.compression_cache_size)
                    except (ImportError, ValueError, OSError, struct.error) as e:
                        self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> compression error: {type(e).__name__}: {e}")
                    if wrapper is not None:
                        # Use wrapper for handle
                        st = os.stat(actual_resolved)
                        stat_info = self._get_compressed_stat(actual_resolved, st)
                        if stat_info is None:
                            stat_info = self._stat_to_bytes(st)
                        handle = self._alloc_handle(wrapper, is_dir=False)
                        if handle < 0:
                            wrapper.close()
                            self._send_open_reply(addr, handle)
                            return
                        self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> handle={handle}, size={wrapper.uncompressed_size} (compressed)")
                        self._send_open_reply(addr, handle, stat_info=stat_info)
                        return
                    if compressed_resolved:
                        # The client asked for a virtual .iso we advertised; raw
                        # container bytes are not that file, so refuse rather than
                        # serve garbage to the PS2.
                        self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> EIO (cannot decompress '{os.path.basename(actual_resolved)}')")
                        self._send_open_reply(addr, -errno.EIO)
                        return
                    # The client asked for the compressed file by its real name:
                    # fall back to serving the container bytes as-is.
                    f = open(actual_resolved, py_mode)
                    st = os.fstat(f.fileno())
                    stat_info = self._stat_to_bytes(st)
                    handle = self._alloc_handle(f, is_dir=False)
                else:
                    f = open(actual_resolved, py_mode)
                    st = os.fstat(f.fileno())
                    stat_info = self._stat_to_bytes(st)
                    handle = self._alloc_handle(f, is_dir=False)
                
                if handle < 0:
                    if 'f' in dir():
                        f.close()
                    self._send_open_reply(addr, handle)
                    return
                self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> handle={handle}, size={st.st_size}")
                self._send_open_reply(addr, handle, stat_info=stat_info)
            except OSError as e:
                self._print_event(f"[{addr[0]}:{addr[1]}] OPEN '{path}' -> error: {e}")
                self._send_open_reply(addr, -e.errno)

    def _handle_close(self, addr: Tuple[str, int], payload: bytes):
        """Handle CLOSE_REQ"""
        if len(payload) < 8:
            self._send_close_reply(addr, -errno.EINVAL)
            return

        _, _, _, _, handle = struct.unpack('<BBBBi', payload[:8])

        self.stats['close'] += 1
        self._session_record(addr, "close")

        if handle == BLOCK_DEVICE_HANDLE:
            # Block device handle cannot be closed
            self._send_close_reply(addr, 0)
            return

        if handle not in self.handles:
            self._send_close_reply(addr, -errno.EBADF)
            return

        self._free_handle(handle)
        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] CLOSE handle={handle}")
        self._send_close_reply(addr, 0)

    def _handle_read(self, addr: Tuple[str, int], payload: bytes):
        """Handle READ_REQ - combined RESULT_REPLY header + raw data"""
        if len(payload) < 12:
            self._send_read_result(addr, -errno.EINVAL, b'')
            return

        _, _, _, _, handle, size = struct.unpack('<BBBBiI', payload[:12])

        self.stats['read'] += 1
        self._session_record(addr, "read")

        # Before the handle lookup, and before read(): size is an unbounded
        # uint32 straight off the wire, so 0xFFFFFFFF here is a 4 GiB
        # allocation attempt that no later check can undo.
        if size > self.max_transfer_bytes:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] READ size={size} over "
                f"{self.max_transfer_bytes} -> EINVAL")
            self._send_read_result(addr, -errno.EINVAL, b'')
            return

        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_read_result(addr, -errno.EBADF, b'')
            return

        try:
            data = fh.obj.read(size)
            bytes_read = len(data)

            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] READ handle={handle} size={size} -> {bytes_read} bytes")

            self.stats['bytes_read'] += bytes_read
            self._update_status()
            self._send_read_result(addr, bytes_read, data)

        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] READ error: {e}")
            # A write-only handle raises an OSError with no errno.
            self._send_read_result(addr, -(e.errno or errno.EBADF), b'')

    def _reset_write(self):
        """Forget the write being assembled, as Edge's session.ResetWrite does.

        The IOP sends every chunk of a write before it waits for WRITE_DONE, so
        the rest of a write still arrives after the write was refused at its
        request. Left armed, the state of the last write took those chunks:
        chunk 1 of a refused two-chunk write matched the count a finished
        one-chunk write had left, was added to that write's buffer and written
        into its file, and a second WRITE_DONE went out. Every WRITE_REQ and
        BWRITE_REQ therefore starts from here, and so does every write that
        finishes. write_handle -1 means no write is in progress, and
        _handle_write_data drops a chunk that arrives then.
        """
        self.write_handle = -1
        self.write_is_block = False
        self.write_sector_nr = 0
        self.write_sector_count = 0
        self.write_data = bytearray()
        self.write_total_chunks = 0
        self.write_received_chunks = 0

    def _handle_write_req(self, addr: Tuple[str, int], payload: bytes):
        """Handle WRITE_REQ - start of file write operation"""
        self._reset_write()
        if len(payload) < 12:
            self._send_ack(addr, is_ack=True)
            return

        _, _, _, _, handle, size = struct.unpack('<BBBBiI', payload[:12])

        self.stats['write'] += 1
        self._session_record(addr, "write")

        if self.read_only:
            self._print_event(f"[{addr[0]}:{addr[1]}] WRITE -> EACCES (read-only)")
            self._send_write_done(addr, -errno.EACCES)
            return

        # The declared size, refused here as Edge does, so an oversized write is
        # rejected before any of its data is accepted rather than after the
        # buffer has already grown.
        if size > self.max_transfer_bytes:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] WRITE size={size} over "
                f"{self.max_transfer_bytes} -> EINVAL")
            self._send_write_done(addr, -errno.EINVAL)
            return

        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_write_done(addr, -errno.EBADF)
            return

        # As Edge answers: a handle opened read-only does not become writable
        # because the client asks, and a compressed image cannot take bytes at
        # an offset into its decompressed view.
        if not fh.writable():
            self._print_event(f"[{addr[0]}:{addr[1]}] WRITE handle={handle} -> EACCES (not open for writing)")
            self._send_write_done(addr, -errno.EACCES)
            return

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] WRITE_REQ handle={handle} size={size}")

        # Arm the write (file write mode); the rest was reset on entry.
        self.write_handle = handle

        # Check for inline WRITE_DATA (combined WRITE_REQ + first chunk)
        if len(payload) > 12:
            self._handle_write_data(addr, payload[12:])
        else:
            self._send_ack(addr, is_ack=True)

    def _handle_write_data(self, addr: Tuple[str, int], payload: bytes):
        """Handle WRITE_DATA chunk (shared between file write and block write)"""
        if len(payload) < 8:
            self._send_ack(addr, is_ack=True)
            return

        _, _, chunk_nr, chunk_size, total_chunks = struct.unpack('<BBHHH', payload[:8])
        chunk_data = payload[8:8 + chunk_size]

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] WRITE_DATA chunk={chunk_nr}/{total_chunks} size={chunk_size}")

        if self.write_handle < 0:
            # No write in progress: the rest of a write refused at its request,
            # or a chunk with no request in front of it. Dropped, as Edge drops
            # it, rather than added to whatever write came before.
            if self.verbose:
                self._print_event(f"  WRITE_DATA chunk={chunk_nr} with no write in progress, dropped")
            self._send_ack(addr, is_ack=True)
            return

        if chunk_nr != self.write_received_chunks:
            self._print_event(f"  ERROR: Chunk order error (expected {self.write_received_chunks}, got {chunk_nr})")
            self._send_ack(addr, is_ack=True)
            return

        # The assembled buffer had no ceiling: a client declaring 65535 chunks
        # could grow it without limit, one datagram at a time, and nothing in
        # the write path ever looked at its size. Checked per chunk so the
        # buffer is dropped as soon as it goes over rather than after the last
        # chunk arrives.
        if len(self.write_data) + len(chunk_data) > self.max_transfer_bytes:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] WRITE over {self.max_transfer_bytes} "
                "bytes -> EINVAL, buffer discarded")
            self._reset_write()
            self._send_write_done(addr, -errno.EINVAL)
            return

        self.write_data.extend(chunk_data)
        self.write_total_chunks = total_chunks
        self.write_received_chunks += 1

        if self.write_received_chunks >= total_chunks:
            if self.write_is_block:
                self._complete_bwrite(addr)
            else:
                self._complete_write(addr)
        else:
            self._send_ack(addr, is_ack=True)

    def _complete_write(self, addr: Tuple[str, int]):
        """Complete a file write operation"""
        handle, data = self.write_handle, self.write_data
        self._reset_write()
        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_write_done(addr, -errno.EBADF)
            return

        try:
            bytes_written = fh.obj.write(data)
            fh.obj.flush()
            self.stats['bytes_written'] += bytes_written

            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] WRITE handle={handle} -> {bytes_written} bytes")
            self._update_status()
            self._send_write_done(addr, bytes_written)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] WRITE error: {e}")
            self._send_write_done(addr, -e.errno)

    def _complete_bwrite(self, addr: Tuple[str, int]):
        """Complete a block write operation"""
        handle, data = self.write_handle, self.write_data
        sector_nr, sector_count = self.write_sector_nr, self.write_sector_count
        self._reset_write()
        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_write_done(addr, -errno.EBADF)
            return

        sector_size = self.bd_sector_size if handle == BLOCK_DEVICE_HANDLE else 512
        expected_size = sector_count * sector_size
        if len(data) < expected_size:
            # Fewer bytes arrived than the sectors asked for: writing the part
            # and answering success would leave the rest of the sectors stale.
            self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE short: "
                              f"{len(data)} of {expected_size} bytes")
            self._send_write_done(addr, -errno.EIO)
            return

        try:
            if handle == BLOCK_DEVICE_HANDLE:
                # Shared block device: positional write (no shared file position).
                self.bd_write(sector_nr * sector_size,
                              bytes(data[:expected_size]))
            else:
                fh.obj.seek(sector_nr * sector_size)
                fh.obj.write(data[:expected_size])
                fh.obj.flush()
            self.stats['bytes_written'] += expected_size

            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE handle={handle} "
                      f"sector={sector_nr} count={sector_count}")
            self._update_status()
            self._send_write_done(addr, 0)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE error: {e}")
            self._send_write_done(addr, -e.errno)

    def _handle_lseek(self, addr: Tuple[str, int], payload: bytes):
        """Handle LSEEK_REQ"""
        if len(payload) < 16:
            self._send_lseek_reply(addr, -errno.EINVAL)
            return

        _, whence, _, handle, offset_lo, offset_hi = struct.unpack('<BBHiii', payload[:16])
        offset = (offset_hi << 32) | (offset_lo & 0xFFFFFFFF)

        self.stats['lseek'] += 1

        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_lseek_reply(addr, -errno.EBADF)
            return

        try:
            new_pos = fh.obj.seek(offset, whence)

            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] LSEEK handle={handle} offset={offset} whence={whence} -> {new_pos}")

            self._send_lseek_reply(addr, new_pos)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] LSEEK error: {e}")
            self._send_lseek_reply(addr, -e.errno)
        except ValueError as e:
            # seek() takes whence 0, 1 and 2, and 3 and 4 only where the host
            # has SEEK_DATA and SEEK_HOLE. Any other raised ValueError past the
            # except above, and the client was sent no answer.
            self._print_event(f"[{addr[0]}:{addr[1]}] LSEEK error: {e}")
            self._send_lseek_reply(addr, -errno.EINVAL)

    def _handle_dread(self, addr: Tuple[str, int], payload: bytes):
        """Handle DREAD_REQ"""
        if len(payload) < 8:
            self._send_dread_reply(addr, result=-errno.EINVAL)
            return

        _, _, _, _, handle = struct.unpack('<BBBBi', payload[:8])

        self.stats['dread'] += 1

        fh = self.handles.get(handle)
        if fh is None or not fh.is_dir:
            self._send_dread_reply(addr, result=-errno.EBADF)
            return

        dir_data = fh.obj
        # An entry that cannot be stat'ed (removed since the listing was taken, a
        # dangling reparse point, a permission error) is skipped, and the next one
        # is served. Answering end-of-dir for it cut the listing short, and the
        # console cannot tell that from a complete one: OPL took every later cover
        # in ART/ to be missing, and later games never appeared in the list.
        while dir_data['index'] < len(dir_data['entries']):
            advertised = dir_data['entries'][dir_data['index']]
            dir_data['index'] += 1
            if isinstance(advertised, dict):
                entry = advertised['source']
                display_name = advertised['name']
                advertised_stat = advertised['stat_info']
                virtual = advertised.get('virtual')
            else:
                # Internal callers may supply raw scandir entries directly.
                entry = advertised
                display_name = self._transform_compressed_name(entry.name)
                advertised_stat = None
                virtual = None

            if virtual is not None:
                stem, _ = os.path.splitext(virtual.path)
                if os.path.lexists(stem + ".cue") or os.path.lexists(stem + ".bin"):
                    continue

            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as e:
                self._print_event(f"[{addr[0]}:{addr[1]}] DREAD stat error, skipping '{entry.name}': {e}")
                continue

            if virtual is not None:
                if not stat_mod.S_ISREG(st.st_mode):
                    continue
                stat_info = self._virtual_stat(virtual, st)
            elif not isinstance(advertised, dict) and display_name != entry.name:
                advertised_stat = self._get_compressed_stat(entry.path, st)
                if advertised_stat is None:
                    continue
                stat_info = advertised_stat
            else:
                stat_info = advertised_stat or self._stat_to_bytes(st)

            if self.verbose:
                if display_name != entry.name:
                    self._print_event(f"[{addr[0]}:{addr[1]}] DREAD handle={handle} -> '{display_name}' (from {entry.name})")
                else:
                    self._print_event(f"[{addr[0]}:{addr[1]}] DREAD handle={handle} -> '{entry.name}'")

            self._send_dread_reply(addr, result=1, name=display_name, stat_info=stat_info)
            return

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] DREAD handle={handle} -> end of dir")
        self._send_dread_reply(addr, result=0)

    def _handle_getstat(self, addr: Tuple[str, int], payload: bytes):
        """Handle GETSTAT_REQ"""
        if len(payload) < 4:
            self._send_getstat_reply(addr, result=-errno.EINVAL)
            return

        path_bytes = payload[4:]
        path = path_bytes.split(b'\x00')[0].decode('utf-8', errors='replace')

        self.stats['getstat'] += 1

        # Empty path = block device capacity query (BD variant sends no path)
        if path == '' and BLOCK_DEVICE_HANDLE in self.handles:
            total_bytes = self.bd_sector_size * self.bd_sector_count
            stat_info = {
                'mode': 0, 'attr': 0,
                'size': total_bytes & 0xFFFFFFFF,
                'hisize': (total_bytes >> 32) & 0xFFFFFFFF,
                'ctime': b'\x00' * 8, 'atime': b'\x00' * 8, 'mtime': b'\x00' * 8,
            }
            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] GETSTAT '' -> block device {total_bytes} bytes")
            self._send_getstat_reply(addr, result=0, stat_info=stat_info)
            return

        resolved = self._resolve_path(path)
        entry_path = self._resolve_entry(path)
        real_entry_exists = entry_path is not None and os.path.lexists(entry_path)
        real_file_exists = (resolved is not None and os.path.exists(resolved)) or real_entry_exists
        if not real_file_exists:
            # Check for compressed version when .iso is requested
            compressed_resolved = self._resolve_compressed_sibling(path)
            if compressed_resolved:
                try:
                    st = os.stat(compressed_resolved)
                    compressed_stat = self._get_compressed_stat(compressed_resolved, st)
                    if compressed_stat:
                        if self.verbose:
                            self._print_event(f"[{addr[0]}:{addr[1]}] GETSTAT '{path}' -> compressed size={compressed_stat['size']} (from {os.path.basename(compressed_resolved)})")
                        self._send_getstat_reply(addr, result=0, stat_info=compressed_stat)
                        return
                except OSError:
                    pass

            virtual_view = self._resolve_virtual_chd(path)
            if virtual_view is not None:
                try:
                    st = os.stat(virtual_view.chd_path, follow_symlinks=False)
                    stat_info = self._virtual_stat(virtual_view, st)
                    if self.verbose:
                        self._print_event(
                            f"[{addr[0]}:{addr[1]}] GETSTAT '{path}' -> "
                            f"virtual CD CHD size={virtual_view.size}")
                    self._send_getstat_reply(addr, result=0, stat_info=stat_info)
                    return
                except OSError:
                    pass
            self._send_getstat_reply(
                addr, result=-errno.EACCES if resolved is None else -errno.ENOENT)
            return

        if resolved is None:
            # The entry is there but leads outside the root (a symlink).
            self._send_getstat_reply(addr, result=-errno.EACCES)
            return

        try:
            st = os.stat(resolved)
            stat_info = self._stat_to_bytes(st)

            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] GETSTAT '{path}' -> size={stat_info['size']}")

            self._send_getstat_reply(addr, result=0, stat_info=stat_info)
        except OSError as e:
            if self.verbose:
                self._print_event(f"[{addr[0]}:{addr[1]}] GETSTAT '{path}' -> error: {e}")
            self._send_getstat_reply(addr, result=-e.errno)

    def _handle_mkdir(self, addr: Tuple[str, int], payload: bytes):
        """Handle MKDIR_REQ"""
        if len(payload) < 4:
            self._send_result_reply(addr, -errno.EINVAL)
            return

        _, _, mode = struct.unpack('<BBH', payload[:4])
        path_bytes = payload[4:]
        path = path_bytes.split(b'\x00')[0].decode('utf-8', errors='replace')

        self.stats['mkdir'] += 1

        if self.read_only:
            self._send_result_reply(addr, -errno.EACCES)
            return

        # The entry, not a symlink's target: mkdir over a dangling link is
        # EEXIST, rather than a directory created wherever the link points.
        resolved = self._resolve_entry(path)
        if resolved is None:
            self._send_result_reply(addr, -errno.EACCES)
            return

        try:
            os.mkdir(resolved, (mode & 0o777) or 0o755)
            self._print_event(f"[{addr[0]}:{addr[1]}] MKDIR '{path}'")
            self._send_result_reply(addr, 0)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] MKDIR '{path}' -> error: {e}")
            self._send_result_reply(addr, -e.errno)

    def _handle_remove(self, addr: Tuple[str, int], payload: bytes):
        """Handle REMOVE_REQ"""
        if len(payload) < 4:
            self._send_result_reply(addr, -errno.EINVAL)
            return

        path_bytes = payload[4:]
        path = path_bytes.split(b'\x00')[0].decode('utf-8', errors='replace')

        self.stats['remove'] += 1

        if self.read_only:
            self._send_result_reply(addr, -errno.EACCES)
            return

        # A symlink is removed as itself. DREAD lists the link from lstat, so
        # the link is what the console chose to delete, not the file behind it.
        resolved = self._resolve_entry(path)
        if resolved is None:
            self._send_result_reply(addr, -errno.EACCES)
            return

        try:
            if self._through_linked_folder(path):
                self._print_event(f"[{addr[0]}:{addr[1]}] REMOVE '{path}' -> EACCES (through a linked folder)")
                self._send_result_reply(addr, -errno.EACCES)
                return
            # A real directory is refused here, the same answer on every host:
            # unlink() on one is EISDIR on Linux, EPERM on macOS and EACCES on
            # Windows.
            if stat_mod.S_ISDIR(os.lstat(resolved).st_mode):
                self._print_event(f"[{addr[0]}:{addr[1]}] REMOVE '{path}' -> EISDIR")
                self._send_result_reply(addr, -errno.EISDIR)
                return
            os.unlink(resolved)
            self._print_event(f"[{addr[0]}:{addr[1]}] REMOVE '{path}'")
            self._send_result_reply(addr, 0)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] REMOVE '{path}' -> error: {e}")
            self._send_result_reply(addr, -e.errno)

    def _handle_rmdir(self, addr: Tuple[str, int], payload: bytes):
        """Handle RMDIR_REQ"""
        if len(payload) < 4:
            self._send_result_reply(addr, -errno.EINVAL)
            return

        path_bytes = payload[4:]
        path = path_bytes.split(b'\x00')[0].decode('utf-8', errors='replace')

        self.stats['rmdir'] += 1

        if self.read_only:
            self._send_result_reply(addr, -errno.EACCES)
            return

        resolved = self._resolve_entry(path)
        # The share root is not the console's to remove: rmdir on an empty
        # served folder would otherwise delete it.
        if resolved is None or resolved == self.root_dir:
            self._send_result_reply(addr, -errno.EACCES)
            return

        try:
            if self._through_linked_folder(path):
                self._print_event(f"[{addr[0]}:{addr[1]}] RMDIR '{path}' -> EACCES (through a linked folder)")
                self._send_result_reply(addr, -errno.EACCES)
                return
            # A symlink is not a directory, even one that points at a folder.
            # rmdir(2) agrees on POSIX, but Windows' RemoveDirectory accepts a
            # directory symlink, so decide from lstat on every host.
            if not stat_mod.S_ISDIR(os.lstat(resolved).st_mode):
                self._print_event(f"[{addr[0]}:{addr[1]}] RMDIR '{path}' -> ENOTDIR")
                self._send_result_reply(addr, -errno.ENOTDIR)
                return
            os.rmdir(resolved)
            self._print_event(f"[{addr[0]}:{addr[1]}] RMDIR '{path}'")
            self._send_result_reply(addr, 0)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] RMDIR '{path}' -> error: {e}")
            self._send_result_reply(addr, -e.errno)

    # --- Block I/O handlers (UDPBD subset) ---

    def _handle_bread(self, addr: Tuple[str, int], payload: bytes):
        """Handle BREAD_REQ - unified RESULT_REPLY + raw data response"""
        if len(payload) < 16:
            self._send_read_result(addr, -errno.EINVAL, b'')
            return

        # msg_type(1) + reserved(1) + sector_count(2) + handle(4) + sector_nr_lo(4) + sector_nr_hi(4)
        _, _, sector_count, handle, sector_nr_lo, sector_nr_hi = \
            struct.unpack('<BBHiII', payload[:16])
        sector_nr = sector_nr_lo | (sector_nr_hi << 32)

        self.stats['bread'] += 1
        self._session_record(addr, "read")

        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_read_result(addr, -errno.EBADF, b'')
            return

        sector_size = self.bd_sector_size if handle == BLOCK_DEVICE_HANDLE else 512
        total_size = sector_count * sector_size

        # 65535 sectors is ~32 MiB at the default sector size, allocated in one
        # piece from a single unauthenticated packet. Real clients read in
        # sector-sized chunks and never come close to the cap.
        if total_size > self.max_transfer_bytes:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] BREAD {total_size} bytes over "
                f"{self.max_transfer_bytes} -> EINVAL")
            self._send_read_result(addr, -errno.EINVAL, b'')
            return

        # As for BWRITE: past the largest file offset, 2**63 - 1, seek() and
        # pread() raise ValueError and OverflowError rather than OSError, so
        # such a read was never answered. Refused here, as Edge refuses it.
        if sector_nr * sector_size > (1 << 63) - 1:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] BREAD sector={sector_nr} past the "
                "largest file offset -> EINVAL")
            self._send_read_result(addr, -errno.EINVAL, b'')
            return

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] BREAD handle={handle} sector={sector_nr} count={sector_count} ({total_size} bytes)")

        try:
            if handle == BLOCK_DEVICE_HANDLE:
                # Shared block device: positional read (no shared file position).
                data = self.bd_read(sector_nr * sector_size, total_size)
            else:
                fh.obj.seek(sector_nr * sector_size)
                data = fh.obj.read(total_size)
        except OSError as e:
            self._print_event(f"[{addr[0]}:{addr[1]}] BREAD error: {e}")
            self._send_read_result(addr, -(e.errno or errno.EBADF), b'')
            return

        self.stats['bytes_read'] += len(data)
        self._update_status()

        sess = self._local.session
        reply = dict(handle=handle, sector=sector_nr, requested=total_size,
                     read=len(data), completion="sending")
        sess.last_bread_reply = reply
        confirmed = self._send_read_result(addr, len(data), data)
        sess.last_bread_reply = dict(
            reply, completion="fin-acked" if confirmed else "unconfirmed")

    def _handle_bwrite_req(self, addr: Tuple[str, int], payload: bytes):
        """Handle BWRITE_REQ - start of block write operation"""
        self._reset_write()
        if len(payload) < 16:
            self._send_ack(addr, is_ack=True)
            return

        # msg_type(1) + reserved(1) + sector_count(2) + handle(4) + sector_nr_lo(4) + sector_nr_hi(4)
        _, _, sector_count, handle, sector_nr_lo, sector_nr_hi = \
            struct.unpack('<BBHiII', payload[:16])
        sector_nr = sector_nr_lo | (sector_nr_hi << 32)

        self.stats['bwrite'] += 1
        self._session_record(addr, "write")

        if self.read_only:
            self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE -> EACCES (read-only)")
            self._send_write_done(addr, -errno.EACCES)
            return

        fh = self.handles.get(handle)
        if fh is None or fh.is_dir:
            self._send_write_done(addr, -errno.EBADF)
            return

        if not fh.writable():
            self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE handle={handle} -> EACCES (not open for writing)")
            self._send_write_done(addr, -errno.EACCES)
            return

        # Refused up front rather than once the chunks have arrived: the client
        # declares the size here, so this is the earliest point it is known.
        sector_size = self.bd_sector_size if handle == BLOCK_DEVICE_HANDLE else 512
        declared = sector_count * sector_size
        if declared > self.max_transfer_bytes:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] BWRITE {declared} bytes over "
                f"{self.max_transfer_bytes} -> EINVAL")
            self._send_write_done(addr, -errno.EINVAL)
            return

        # The sector is lo | hi << 32, the console's to choose. Past the
        # largest file offset, 2**63 - 1, seek() and pwrite() raise ValueError
        # and OverflowError rather than OSError, so such a write was never
        # answered. Refused here, as Edge refuses it.
        if sector_nr * sector_size + declared > (1 << 63) - 1:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] BWRITE sector={sector_nr} past the "
                "largest file offset -> EINVAL")
            self._send_write_done(addr, -errno.EINVAL)
            return

        if self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] BWRITE_REQ handle={handle} sector={sector_nr} count={sector_count}")

        # Arm the write (block write mode); the rest was reset on entry.
        self.write_handle = handle
        self.write_is_block = True
        self.write_sector_nr = sector_nr
        self.write_sector_count = sector_count

        # Check for inline WRITE_DATA (combined BWRITE_REQ + first chunk)
        if len(payload) > 16:
            self._handle_write_data(addr, payload[16:])
        else:
            self._send_ack(addr, is_ack=True)

    # --- Send helpers ---

    def _info_payload(self) -> bytes:
        """Name + shares trailer that Modulo's server appends to its INFORM.

        Byte-for-byte parity with it: length-prefixed name, length-prefixed shares,
        padded to a multiple of 4 because the PS2 reads the SMAP RX FIFO in 32-bit
        words. Only sent in modulo_compat -- udpfsd and every conformant client
        expect a bare 6-byte INFORM.
        """
        # Sliced in chars like Modulo's, but shares is sliced AFTER encoding: 95
        # chars of 4-byte UTF-8 is 380 bytes and bytes([380]) raises. Modulo's has
        # that landmine too (its GUI wrapper is what fills shares in), and matching
        # a crash is not parity worth having. name needs no such guard -- 31 chars
        # cannot exceed 124 bytes -- and byte-slicing it would only add a way to
        # split a character mid-sequence.
        name = (self.server_name or '')[:31].encode('utf-8', 'ignore')
        shares_str = ', '.join(self.share_names) if self.share_names else ''
        shares = shares_str.encode('utf-8', 'ignore')[:95]
        payload = bytes([len(name)]) + name + bytes([len(shares)]) + shares
        if len(payload) % 4:
            payload += b'\x00' * (4 - len(payload) % 4)
        return payload

    def _send_inform(self, addr: Tuple[str, int], sess=None):
        """Send INFORM packet"""
        if self.modulo_compat and sess is not None:
            # Modulo's server informs from its running tx_seq_nr, leaves the second
            # DiscHeader field 0 (its client takes the data port from the INFORM's
            # UDP source port, as udpfsd documents), and appends the name trailer.
            hdr = Header(packet_type=PacketType.INFORM, seq_nr=sess.tx_seq_nr)
            disc = DiscHeader(service_id=UDPRDMA_SVC_UDPFS, port=0)
            self._sendto(hdr.pack() + disc.pack() + self._info_payload(), addr)
            sess.tx_seq_nr = (sess.tx_seq_nr + 1) & 0xFFF
            sess.tx_seq_nr_acked = (sess.tx_seq_nr - 1) & 0xFFF  # the INFORM we just sent
            return

        hdr = Header(packet_type=PacketType.INFORM, seq_nr=1) # INFORM sequence number is always 1
        disc = DiscHeader(service_id=UDPRDMA_SVC_UDPFS, port = self.dsock.getsockname()[1])

        packet = hdr.pack() + disc.pack()
        self._sendto(packet, addr)

    def _send_ack(self, addr: Tuple[str, int], is_ack: bool = True):
        """Send ACK or NACK packet"""
        hdr = Header(packet_type=PacketType.DATA, seq_nr=self.tx_seq_nr)
        data_hdr = DataHeader(
            seq_nr_ack=(self.rx_seq_nr_expected - 1) & 0xFFF if is_ack else self.rx_seq_nr_expected,
            flags=DataFlags.ACK if is_ack else 0,
            hdr_word_count=0,
            data_byte_count=0
        )

        packet = hdr.pack() + data_hdr.pack()
        self._sendto(packet, addr)

    def _send_data(self, addr: Tuple[str, int], payload: bytes):
        """Send a FIN reply; request acknowledgement is a separate control packet.

        Neutrino 1.8.0 accepts a stale piggybacked ACK as an answer to its next
        request. Keeping ACK off reply payloads prevents delayed/retransmitted
        data from triggering that client defect. A delayed standalone ACK is
        still a client-side limitation; this does not repair its ACK comparison.
        """
        padded_size = (len(payload) + 3) & ~3
        padded_payload = payload.ljust(padded_size, b'\x00')

        hdr = Header(packet_type=PacketType.DATA, seq_nr=self.tx_seq_nr)
        data_hdr = DataHeader(
            seq_nr_ack=(self.rx_seq_nr_expected - 1) & 0xFFF,
            flags=DataFlags.FIN,
            hdr_word_count=0,
            data_byte_count=padded_size
        )

        packet = hdr.pack() + data_hdr.pack() + padded_payload
        self.tx_buffer = [(self.tx_seq_nr, packet)]
        self._sendto(packet, addr)
        self.tx_seq_nr = (self.tx_seq_nr + 1) & 0xFFF

    def _send_data_packet(self, addr: Tuple[str, int], payload: bytes,
                          fin: bool = False, hdr_size: int = 0):
        """Send DATA packet and store for retransmit.

        Payload packets do not repeat the request ACK; _handle_data sends it
        separately, and both waits re-ACK a retried request if it was lost.
        If hdr_size > 0, the first hdr_size bytes of payload are treated as
        an app-level header (encoded via hdr_word_count in the UDPRDMA header).
        """
        data_size = len(payload) - hdr_size
        padded_data_size = (data_size + 3) & ~3
        padded_payload = payload[:hdr_size] + payload[hdr_size:].ljust(padded_data_size, b'\x00')

        hdr = Header(packet_type=PacketType.DATA, seq_nr=self.tx_seq_nr)
        data_hdr = DataHeader(
            seq_nr_ack=(self.rx_seq_nr_expected - 1) & 0xFFF,
            flags=DataFlags.FIN if fin else 0,
            hdr_word_count=hdr_size // 4,
            data_byte_count=padded_data_size
        )

        packet = hdr.pack() + data_hdr.pack() + padded_payload

        self.tx_buffer.append((self.tx_seq_nr, packet))

        self._sendto(packet, addr)
        self.tx_seq_nr = (self.tx_seq_nr + 1) & 0xFFF

    def _retransmit_from(self, addr: Tuple[str, int], from_seq: int):
        """Retransmit packets starting from sequence number with pacing to avoid FIFO overflows"""
        now = time.monotonic()
        sess = getattr(self._local, "session", None)
        if sess is not None:
            last = getattr(sess, "_last_retx", None)
            if last is not None and last[0] == from_seq and now - last[1] < 0.05:
                return
            sess._last_retx = (from_seq, now)
        count = 0
        for seq, packet in self.tx_buffer:
            seq_diff = (seq - from_seq) & 0xFFF
            if seq_diff < 2048:
                if count:
                    time.sleep(0.001)
                self._sendto(packet, addr)
                count += 1
        if self.verbose and count > 0:
            self._print_event(f"  Retransmitted {count} packets from seq={from_seq}")

    def _optimal_chunk_size(self, total_bytes: int) -> int:
        """Choose chunk size for DMA efficiency"""
        candidates = [
            (1024, 512),
            (1280, 256),
            (1408, 128),
        ]

        best_chunk = 1408
        best_packets = math.ceil(total_bytes / 1408)
        best_align = 128

        for max_chunk, alignment in candidates:
            packets = math.ceil(total_bytes / max_chunk)
            if (packets < best_packets or
                (packets == best_packets and alignment > best_align)):
                best_packets = packets
                best_chunk = max_chunk
                best_align = alignment

        return best_chunk

    def _queue_get(self, sess: "Session", timeout: Optional[float] = None):
        if getattr(sess, "pushback", None):
            return sess.pushback.popleft()
        return sess.queue.get(timeout=timeout)

    def _queue_pushback(self, sess: "Session", item):
        if not hasattr(sess, "pushback"):
            sess.pushback = collections.deque()
        sess.pushback.append(item)

    def _is_resent_request(self, seq_nr: int, payload_size: int) -> bool:
        """True for a copy of the request the current transfer answers.

        The console sends a request again when its 500 ms send timer fires
        before our ACK reaches it: a busy IOP or a late packet. The transfer in
        progress is already the reply, so the two waits below drop the copy.
        Pushing it back made the next read return the same packet: the window
        wait spent its 200 retries in a tight loop and aborted the transfer, and
        the final-ACK wait never returned.
        """
        return payload_size > 0 and seq_nr == (self.rx_seq_nr_expected - 1) & 0xFFF

    def _wait_for_window_ack(self, addr: Tuple[str, int]) -> bool:
        """Wait for a window ACK/NACK during a multi-packet send. Reads from this
        client's session queue (the demux routes the client's ACKs there), so one
        client's wait never blocks another. Updates tx_seq_nr_acked; retransmits on
        NACK; retransmits unacked on timeout.

        Returns True when the console sent a new request or DISCOVERY instead.
        It has moved on, so the caller stops the transfer; the packet stays
        queued for the worker."""
        sess = self._local.session
        deadline = time.monotonic() + WINDOW_ACK_TIMEOUT
        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise queue.Empty
                item = self._queue_get(sess, timeout=remaining)
            except queue.Empty:
                if self.tx_buffer:
                    self._retransmit_from(addr, self.tx_buffer[0][0])
                return False
            if item is None:
                return False  # session shutting down
            pkt, _recv_addr, _ingress = item
            if len(pkt) < 6:
                continue
            hdr = Header.unpack(pkt)
            if hdr.packet_type == PacketType.DISCOVERY:
                self.tx_buffer = []
                self._queue_pushback(sess, item)
                return True
            if hdr.packet_type != PacketType.DATA:
                continue
            data_hdr = DataHeader.unpack(pkt[2:6])
            hdr_size = data_hdr.hdr_word_count * 4
            payload_size = hdr_size + data_hdr.data_byte_count
            if self._is_resent_request(hdr.seq_nr, payload_size):
                # The separate request ACK may have been lost. Reply data no
                # longer repeats it, so re-ACK without re-running file I/O or
                # pushing the duplicate back ahead of the window/FIN ACK.
                self._send_ack(addr, is_ack=True)
                continue
            if data_hdr.flags & DataFlags.ACK:
                previous = self.tx_seq_nr_acked
                self._acknowledge_tx(data_hdr.seq_nr_ack)
                if payload_size > 0:
                    self._queue_pushback(sess, item)
                    return True
                if self.tx_seq_nr_acked != previous:
                    return False
                # Duplicate/stale ACKs do not restart the retransmit timer.
            else:
                if payload_size == 0:
                    # NACK - retransmit and keep waiting for the confirming ACK.
                    accepted = self._acknowledge_tx((data_hdr.seq_nr_ack - 1) & 0xFFF)
                    self._retransmit_from(addr, data_hdr.seq_nr_ack)
                    if accepted and data_hdr.seq_nr_ack == self.tx_seq_nr:
                        # The receiver has the entire window and is asking for
                        # the next, unsent packet. Its window ACK was lost; this
                        # NACK cumulatively confirms that same progress. Resume
                        # sending instead of waiting for a packet neither side
                        # can produce while this wait owns the session worker.
                        return False
                else:
                    self._queue_pushback(sess, item)
                    return True

    def _acknowledge_tx(self, acknowledged: int) -> bool:
        """Accept cumulative progress within the sent interval, including wrap.

        Reordered ACK/NACK packets cannot rewind the window. Nor can an ACK
        beyond the last packet sent discard a reply that still needs delivery.
        Equal ACKs are valid but do not make progress. The 2048-step half-ring
        is ambiguous; real send windows contain at most SEND_WINDOW packets.
        """
        advance = (acknowledged - self.tx_seq_nr_acked) & 0xFFF
        sent = (self.tx_seq_nr - self.tx_seq_nr_acked - 1) & 0xFFF
        if advance >= 2048 or sent >= 2048 or advance > sent:
            return False
        self.tx_seq_nr_acked = acknowledged
        self.tx_buffer = [
            (seq, packet) for seq, packet in self.tx_buffer
            if ((seq - acknowledged - 1) & 0xFFF) < 2048
        ]
        return True

    def _in_flight(self) -> int:
        """Number of unacknowledged packets in flight"""
        return (self.tx_seq_nr - self.tx_seq_nr_acked - 1) & 0xFFF

    def _wait_for_ack(self, addr: Tuple[str, int], timeout: float = 5.0) -> bool:
        """Wait for ACK that confirms the FIN packet was received.
        Mid-stream window ACKs (seq_nr_ack < fin_seq) are handled but do
        not complete the wait — only an ACK covering the FIN does."""
        sess = self._local.session
        fin_seq = (self.tx_seq_nr - 1) & 0xFFF
        deadline = time.monotonic() + timeout
        while True:
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise queue.Empty
                item = self._queue_get(sess, timeout=remaining)
            except queue.Empty:
                return False
            # Before unpacking, as in _wait_for_window_ack above.
            if item is None:
                return False  # session shutting down
            pkt, _recv_addr, _ingress = item
            if len(pkt) < 6:
                continue
            hdr = Header.unpack(pkt)
            if hdr.packet_type == PacketType.DISCOVERY:
                self.tx_buffer = []
                self._queue_pushback(sess, item)
                return False
            if hdr.packet_type != PacketType.DATA:
                continue
            data_hdr = DataHeader.unpack(pkt[2:6])
            hdr_size = data_hdr.hdr_word_count * 4
            payload_size = hdr_size + data_hdr.data_byte_count
            if self._is_resent_request(hdr.seq_nr, payload_size):
                # The separate request ACK may have been lost. Reply data no
                # longer repeats it, so re-ACK without re-running file I/O or
                # pushing the duplicate back ahead of the window/FIN ACK.
                self._send_ack(addr, is_ack=True)
                continue
            if data_hdr.flags & DataFlags.ACK:
                previous = self.tx_seq_nr_acked
                accepted = self._acknowledge_tx(data_hdr.seq_nr_ack)
                # Only accept as final ACK if it covers the FIN packet.
                if accepted and data_hdr.seq_nr_ack == fin_seq:
                    self.tx_buffer = []
                    if payload_size > 0:
                        self._queue_pushback(sess, item)
                    return True
                # Forward progress gets a new interval; stale traffic does not.
                if self.tx_seq_nr_acked != previous:
                    deadline = time.monotonic() + timeout
                if payload_size > 0:
                    # A new request: the console has moved on.
                    self._queue_pushback(sess, item)
                    return True
            else:
                # NACK - retransmit and keep waiting
                if payload_size == 0:
                    previous = self.tx_seq_nr_acked
                    self._acknowledge_tx((data_hdr.seq_nr_ack - 1) & 0xFFF)
                    self._retransmit_from(addr, data_hdr.seq_nr_ack)
                    if self.tx_seq_nr_acked != previous:
                        deadline = time.monotonic() + timeout
                else:
                    self._queue_pushback(sess, item)
                    return True

    def _wait_for_final_ack(self, addr: Tuple[str, int]):
        """Confirm transfer completion: wait for ACK, retransmit on NACK or timeout.
        Senders must always confirm receipt — single packet or stream."""
        for attempt in range(MAX_WINDOW_RETRIES + 1):
            if self._wait_for_ack(addr, timeout=WINDOW_ACK_TIMEOUT):
                # A new request also ends this wait; report FIN confirmation
                # only when the cumulative ACK actually covers the last packet.
                return (self.tx_seq_nr_acked == (self.tx_seq_nr - 1) & 0xFFF
                        and not self.tx_buffer)
            if not self.tx_buffer:
                return False
            start_seq = self.tx_buffer[0][0]
            if self.verbose:
                self._print_event(
                    f"  Final ACK timeout, retransmit from seq={start_seq} (attempt {attempt+1})")
            self._retransmit_from(addr, start_seq)
        return False

    def _send_raw_data(self, addr: Tuple[str, int], data: bytes):
        """Send raw data as UDPRDMA multi-packet transfer with flow control"""
        self.tx_buffer = []
        self.tx_start_seq = self.tx_seq_nr

        max_chunk = self._optimal_chunk_size(len(data))

        offset = 0
        window_retries = 0
        while offset < len(data):
            # Flow control: wait if send window is full
            if self._in_flight() >= SEND_WINDOW:
                old_acked = self.tx_seq_nr_acked
                if self._wait_for_window_ack(addr):
                    return
                if self.tx_seq_nr_acked == old_acked:
                    window_retries += 1
                    if window_retries >= MAX_WINDOW_RETRIES:
                        self._print_event("  Window ACK retries exhausted, aborting transfer")
                        return
                else:
                    window_retries = 0
                continue

            window_retries = 0
            chunk_size = min(max_chunk, len(data) - offset)
            chunk_data = data[offset:offset + chunk_size]
            is_last = (offset + chunk_size >= len(data))

            self._send_data_packet(addr, chunk_data, fin=is_last)
            offset += chunk_size

        return self._wait_for_final_ack(addr)

    def _send_raw_data_with_header(self, addr: Tuple[str, int],
                                   header: bytes, data: bytes):
        """Send raw data with app header on first packet, with flow control"""
        self.tx_buffer = []
        self.tx_start_seq = self.tx_seq_nr

        max_chunk = self._optimal_chunk_size(len(data))

        # First packet: header + data (cap data to fit in max payload)
        first_data_max = min(max_chunk, MAX_DATA_PAYLOAD - len(header))
        first_chunk_size = min(first_data_max, len(data))
        is_last = (first_chunk_size >= len(data))
        self._send_data_packet(addr, header + data[:first_chunk_size],
                               fin=is_last, hdr_size=len(header))

        # Remaining packets: data only
        offset = first_chunk_size
        window_retries = 0
        while offset < len(data):
            # Flow control: wait if send window is full
            if self._in_flight() >= SEND_WINDOW:
                old_acked = self.tx_seq_nr_acked
                if self._wait_for_window_ack(addr):
                    return
                if self.tx_seq_nr_acked == old_acked:
                    window_retries += 1
                    if window_retries >= MAX_WINDOW_RETRIES:
                        self._print_event("  Window ACK retries exhausted, aborting transfer")
                        return
                else:
                    window_retries = 0
                    # Progress on a slow link: keep the console's session
                    # summary alive, or a read longer than the idle timeout
                    # gets summarised before its bytes are counted.
                    self._session_touch(addr)
                continue

            window_retries = 0
            chunk_size = min(max_chunk, len(data) - offset)
            is_last = (offset + chunk_size >= len(data))
            self._send_data_packet(addr, data[offset:offset + chunk_size],
                                   fin=is_last)
            offset += chunk_size

        return self._wait_for_final_ack(addr)

    # --- Response builders ---

    def _send_open_reply(self, addr: Tuple[str, int], handle: int,
                         stat_info: Optional[dict] = None):
        """Send OPEN_REPLY"""
        # ENOENT is not counted: OPL probes for optional files (configs, VMCs,
        # art) on every launch, and those misses are normal.
        if handle < 0 and handle != -errno.ENOENT:
            self._session_record(addr, "errors")
        if stat_info is None:
            stat_info = {'mode': 0, 'size': 0, 'hisize': 0,
                        'ctime': b'\x00' * 8, 'mtime': b'\x00' * 8}

        reply = struct.pack('<BBBBiIII',
            MsgType.OPEN_REPLY, 0, 0, 0,
            handle,
            stat_info['mode'],
            stat_info['size'],
            stat_info['hisize'],
        ) + stat_info['ctime'] + stat_info['mtime']

        self._send_data(addr, reply)

    def _send_close_reply(self, addr: Tuple[str, int], result: int):
        """Send CLOSE_REPLY"""
        if result < 0:
            self._session_record(addr, "errors")
        reply = struct.pack('<BBBBi', MsgType.CLOSE_REPLY, 0, 0, 0, result)
        self._send_data(addr, reply)

    def _send_read_result(self, addr: Tuple[str, int], result: int, data: bytes):
        """Send READ response: RESULT_REPLY as app header + optional data"""
        if result < 0:
            self._session_record(addr, "errors")
        result_reply = struct.pack('<BBBBi', MsgType.RESULT_REPLY, 0, 0, 0, result)
        confirmed = self._send_raw_data_with_header(addr, result_reply, data)
        # Count bytes only once the console confirmed the whole transfer: an
        # aborted or unacknowledged send was not served.
        if result > 0 and confirmed:
            self._session_record(addr, "bytes", result)
        return confirmed

    def _send_result_reply(self, addr: Tuple[str, int], result: int):
        """Send RESULT_REPLY"""
        reply = struct.pack('<BBBBi', MsgType.RESULT_REPLY, 0, 0, 0, result)
        self._send_data(addr, reply)

    def _send_write_done(self, addr: Tuple[str, int], result: int):
        """Send WRITE_DONE"""
        if result < 0:
            self._session_record(addr, "errors")
        reply = struct.pack('<BBBBi', MsgType.WRITE_DONE, 0, 0, 0, result)
        self._send_data(addr, reply)

    def _send_lseek_reply(self, addr: Tuple[str, int], position: int):
        """Send LSEEK_REPLY"""
        if position < 0:
            # Error code: pack as signed
            reply = struct.pack('<BBBBii', MsgType.LSEEK_REPLY, 0, 0, 0, position, -1)
        else:
            # Position: pack as unsigned to handle values > 2GB
            pos_lo = position & 0xFFFFFFFF
            pos_hi = (position >> 32) & 0xFFFFFFFF
            reply = struct.pack('<BBBBII', MsgType.LSEEK_REPLY, 0, 0, 0, pos_lo, pos_hi)
        self._send_data(addr, reply)

    def _send_dread_reply(self, addr: Tuple[str, int], result: int,
                          name: Optional[str] = None,
                          stat_info: Optional[dict] = None):
        """Send DREAD_REPLY"""
        if name is None:
            name = ''
        if stat_info is None:
            stat_info = {'mode': 0, 'attr': 0, 'size': 0, 'hisize': 0,
                        'ctime': b'\x00' * 8, 'atime': b'\x00' * 8,
                        'mtime': b'\x00' * 8}

        name_bytes = name.encode('utf-8') + b'\x00'
        name_len = len(name_bytes) - 1  # Exclude null terminator from length

        # Pad name to 4-byte boundary
        padded_name_len = (len(name_bytes) + 3) & ~3
        name_padded = name_bytes.ljust(padded_name_len, b'\x00')

        reply = struct.pack('<BBHiIIII',
            MsgType.DREAD_REPLY, 0,
            name_len,
            result,
            stat_info['mode'],
            stat_info['attr'],
            stat_info['size'],
            stat_info['hisize'],
        ) + stat_info['ctime'] + stat_info['atime'] + stat_info['mtime']

        if result > 0:
            reply += name_padded

        self._send_data(addr, reply)

    def _send_getstat_reply(self, addr: Tuple[str, int], result: int,
                            stat_info: Optional[dict] = None):
        """Send GETSTAT_REPLY"""
        if stat_info is None:
            stat_info = {'mode': 0, 'attr': 0, 'size': 0, 'hisize': 0,
                        'ctime': b'\x00' * 8, 'atime': b'\x00' * 8,
                        'mtime': b'\x00' * 8}

        reply = struct.pack('<BBBBiIIII',
            MsgType.GETSTAT_REPLY, 0, 0, 0,
            result,
            stat_info['mode'],
            stat_info['attr'],
            stat_info['size'],
            stat_info['hisize'],
        ) + stat_info['ctime'] + stat_info['atime'] + stat_info['mtime']

        self._send_data(addr, reply)

    def _print_stats(self):
        """Print final statistics summary"""
        elapsed = time.monotonic() - self._start_time
        h, rem = divmod(int(elapsed), 3600)
        m, s = divmod(rem, 60)

        print()
        print(f"Session: {h:02d}:{m:02d}:{s:02d}")
        print()

        # Operations table
        ops = [(k, v) for k, v in self.stats.items()
               if k not in ('bytes_read', 'bytes_written') and v > 0]
        if ops:
            print("Operations:")
            for key, val in ops:
                print(f"  {key:<12s} {val:>10,}")

        # Throughput
        total_read = self.stats['bytes_read']
        total_written = self.stats['bytes_written']
        if total_read > 0 or total_written > 0:
            print()
            print("Transfer:")
            if total_read > 0:
                rate = total_read / elapsed if elapsed > 0 else 0
                print(f"  read         {self._format_bytes(total_read):>10s}  ({self._format_bytes(int(rate))}/s)")
            if total_written > 0:
                rate = total_written / elapsed if elapsed > 0 else 0
                print(f"  written      {self._format_bytes(total_written):>10s}  ({self._format_bytes(int(rate))}/s)")


class Session:
    """Per-client protocol state plus a worker thread that runs the server's
    request handlers for exactly one peer. Created on first contact and reaped
    after SESSION_TIMEOUT of inactivity. All per-client fields mirror the initial
    values the single-client server used, so handler logic is unchanged."""

    def __init__(self, server: 'UdpfsServer', addr):
        self.server = server
        self.addr = addr
        # per-client protocol state
        self.peer_addr = addr
        self.tx_seq_nr = 0
        self.tx_seq_nr_acked = 0
        self.rx_seq_nr_expected = 0
        self.tx_buffer: List[Tuple[int, bytes]] = []
        self.tx_start_seq = 0
        # handle 0 = the shared block device (same FileHandle across sessions;
        # concurrent access uses server.bd_read/bd_write positional I/O).
        self.handles: Dict[int, FileHandle] = {}
        if server.bd_fh is not None:
            self.handles[BLOCK_DEVICE_HANDLE] = server.bd_fh
        self.next_handle = 1
        self.write_handle = -1
        self.write_is_block = False
        self.write_sector_nr = 0
        self.write_sector_count = 0
        self.write_data = bytearray()
        self.write_total_chunks = 0
        self.write_received_chunks = 0
        # True once this peer's data stream is running. Only modulo_compat reads
        # it: its client keeps a background DISCOVERY going while it streams, and
        # a live stream must not be resynced out from under itself.
        self.rx_streaming = False
        # Which local socket the datagram currently being handled arrived on.
        # Set by _run immediately before dispatch and read by
        # ps2servers_core._handle_data. Safe as plain state because exactly one
        # worker thread ever runs a handler for this session.
        self.ingress = None
        # concurrency plumbing
        self.queue: "queue.Queue" = queue.Queue()
        self.pushback: collections.deque = collections.deque()
        self.last_activity = time.monotonic()
        # Last in-order request, for the --verbose stall report (_sweep_idle_sessions).
        self.last_request = 0.0
        self.stall_reported = False
        # DISCOVERY probes since this peer last sent DATA (see _note_discovery).
        self.unanswered_discoveries = 0
        self.last_discovery_at = 0.0
        self.data_routed = 0  # DATA packets demuxed to this peer, ever
        self._closing = False
        self._thread = threading.Thread(
            target=self._run, name=f"udpfs-{addr[0]}:{addr[1]}", daemon=True)

    def start(self):
        self._thread.start()

    def shutdown(self):
        self._closing = True
        self.queue.put(None)  # wake the worker if it is blocked on get()

    def _run(self):
        # Bind this worker thread to its session so the server's _session_prop
        # proxies resolve self.tx_seq_nr / self.handles / ... to THIS client.
        self.server._local.session = self
        while not self._closing and not self.server._shutdown:
            try:
                if getattr(self, "pushback", None):
                    item = self.pushback.popleft()
                else:
                    item = self.queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if item is None:
                break
            # Inside the try, not before it. An unpack out here is not covered
            # by the handler's except, so a queued item of the wrong shape kills
            # this worker thread outright: the session then still exists, still
            # holds its handles, and never serves another packet, while the only
            # trace is a thread traceback on stderr. That is a programming
            # error rather than a network condition, so it is loud -- but it is
            # loud through the same channel as everything else, and the session
            # survives it.
            try:
                data, addr, ingress = item
                self.ingress = ingress
                self.server._handle_data(data, addr)
            except Exception as e:  # keep the session alive on a handler error
                # Always surface handler errors -- silent swallowing makes
                # multi-client issues very hard to debug.
                #
                # self.addr, not the unpacked addr: if the unpack itself is what
                # failed, that name is unbound and formatting the message would
                # raise a NameError out of the except, killing the thread the
                # handler was written to keep alive.
                self.server._print_event(
                    f"[{self.addr[0]}:{self.addr[1]}] session error: "
                    f"{type(e).__name__}: {e}")
        # Close this session's own file handles (never the shared block device).
        for hid, fh in list(self.handles.items()):
            if hid == BLOCK_DEVICE_HANDLE:
                continue
            try:
                fh.close()
            except Exception:
                pass
        self.handles.clear()


def _env_bool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ('1', 'true', 'yes', 'on')


def _env_int(name, default):
    v = os.environ.get(name)
    return int(v, 0) if v else default


def _env_float(name, default):
    v = os.environ.get(name)
    return float(v) if v else default


_DURATION_UNITS = {
    'ns': 1e-9, 'us': 1e-6, 'ms': 1e-3, 's': 1.0, 'm': 60.0, 'h': 3600.0,
}
# Longest-first so 'ms' is not read as 'm' + junk.
_DURATION_RE = re.compile(r'(\d+(?:\.\d+)?)(ns|us|ms|h|m|s)')


def parse_duration(text) -> Optional[float]:
    """Seconds from '90', '90s', '1h', '1h30m'. None when unparseable.

    udpfsd takes Go time.Duration strings for --peer-timeout/--metrics-period
    and its README documents them that way, so a command line or compose file
    written against udpfsd lands here verbatim. A bare number stays seconds,
    which is what this server always accepted.
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().lower()
    if not s:
        return None
    try:
        return float(s)  # plain seconds -- the historical form
    except ValueError:
        pass
    parts = _DURATION_RE.findall(s)
    # Every character must belong to a component: '1h' parses, '1h junk' does not.
    if not parts or ''.join(n + u for n, u in parts) != s.replace(' ', ''):
        return None
    return sum(float(n) * _DURATION_UNITS[u] for n, u in parts)


def _env_duration(name, default, label=None):
    """Duration env var. NEVER raises: an unusable value warns and falls back.

    udpfsd ignores a duration it cannot parse and carries on with its default;
    dying with a traceback because someone set PEER_TIMEOUT=1h (a value udpfsd
    documents) would be a strictly worse answer for the container users who are
    the only people setting these at all.
    """
    raw = os.environ.get(name)
    if raw is None or raw.strip() == '':
        return default
    secs = parse_duration(raw)
    if secs is None:
        print(f"Warning: ignoring {name}={raw!r} (expected seconds, or a "
              f"duration like 1h / 30m / 90s); using {default}", file=sys.stderr)
        return default
    return secs


def _duration_arg(label):
    """argparse type for a duration option: a clean error, never a traceback."""
    def parse(value):
        secs = parse_duration(value)
        if secs is None:
            raise argparse.ArgumentTypeError(
                f"invalid {label} {value!r}: expected seconds, or a duration "
                f"like 1h / 30m / 90s")
        return secs
    return parse


def _parse_port(value):
    """A UDP port in range. int(x, 0) so 0x.. hex is accepted, like the CLI."""
    port = int(value, 0) if isinstance(value, str) else int(value)
    if not 0 <= port <= 65535:
        raise ValueError("port {} out of range 0-65535".format(port))
    return port


def _port_arg(label):
    """argparse type for a port: reject an out-of-range value with a clean usage
    error instead of letting it reach socket.bind() and raise there."""
    def parse(value):
        try:
            return _parse_port(value)
        except ValueError as e:
            raise argparse.ArgumentTypeError(
                "invalid {} {!r}: {}".format(label, value, e))
    return parse


def resolve_data_port(cli_data_port, bind_port, env_value):
    """The data port, by precedence: explicit --data-port > a port in --bind >
    DATA_PORT env > auto (0).

    cli_data_port is None when --data-port was absent -- 0 is a real value
    ("pick an ephemeral port") and must not be treated as unset. env_value is
    the raw DATA_PORT string (or None). Raises ValueError on an out-of-range
    env value so the caller can turn it into a clean usage error.
    """
    if cli_data_port is not None:
        return cli_data_port
    if bind_port is not None:
        return bind_port
    if env_value:
        return _parse_port(env_value)
    return 0


def split_bind(value) -> Tuple[str, Optional[int]]:
    """(ip, port|None) from 'IP', 'IP:PORT' or ':PORT'.

    udpfsd's -bind is documented as "Address and port for data connection"
    (e.g. 0.0.0.0:62966 or :41233). A bare IP keeps its long-standing meaning
    here; the host:port form used to reach getaddrinfo intact and die with an
    unhandled socket.gaierror. Raises ValueError on a malformed port so the
    caller can turn it into a usage error.
    """
    text = (value or '').strip()
    if ':' not in text:
        return text, None
    host, _, port_s = text.rpartition(':')
    port_s = port_s.strip()
    if not port_s:
        return host, None
    try:
        port = int(port_s, 0)
    except ValueError:
        raise ValueError(f"invalid port in --bind value {value!r}")
    if not 0 <= port <= 65535:
        raise ValueError(f"port out of range in --bind value {value!r}")
    return host, port


def main():
    """Validate standalone CLI options, show Core guidance, and run UDPFS."""
    parser = argparse.ArgumentParser(
        description='UDPFS Server - Unified file and block device server over UDPRDMA',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    # Every option also reads an environment variable (container-friendly, like
    # udpfsd); the CLI flag overrides the env var, which overrides the default.
    parser.add_argument(
        '--block-device', '-b', default=os.environ.get('BDPATH'),
        help='Block device or disk image to serve as handle 0 (env: BDPATH)'
    )
    parser.add_argument(
        '--root-dir', '-d', default=os.environ.get('FSROOT'),
        help='Root directory to serve files from (env: FSROOT)'
    )
    parser.add_argument(
        '--port', '-p', type=lambda x: int(x, 0),
        default=_env_int('PORT', UDPFS_PORT),
        help=f'UDP port to listen on (default: 0x{UDPFS_PORT:04X}; env: PORT)'
    )
    parser.add_argument(
        '--bind', '-i', default=os.environ.get('BIND', ''), metavar='IP[:PORT]',
        help='IP address to bind/listen on, optionally with the data port '
             '(e.g. 192.168.1.5, 0.0.0.0:62966, :41233). A port here is the '
             'same knob as --data-port, which wins if both are given. '
             '(default: all interfaces; env: BIND)'
    )
    parser.add_argument(
        '--sector-size', '-s', type=int, default=_env_int('SECTOR_SIZE', 512),
        help='Sector size for block device (default: 512; env: SECTOR_SIZE)'
    )
    parser.add_argument(
        '--read-only', '-r', action='store_true', default=_env_bool('RO'),
        help='Serve in read-only mode (env: RO)'
    )
    parser.add_argument(
        '--verbose', '-v', action='store_true', default=_env_bool('VERBOSE'),
        help='Verbose output (env: VERBOSE)'
    )
    # Compression is ON by default (as udpfsd is): a folder of .chd/.cso/.zso
    # otherwise looks EMPTY to the console until the user knows to pass a flag,
    # which is a silent-wrong-answer, not a preference. Both spellings are kept
    # so old command lines and configs still mean what they used to.
    compression = parser.add_mutually_exclusive_group()
    compression.add_argument(
        '--enable-compression', '-c', action='store_true', default=False,
        help='Force transparent decompression on. It is already on by default; '
             'kept for compatibility with existing command lines. '
             '(env: ENABLE_COMPRESSION)'
    )
    compression.add_argument(
        '--no-compression', action='store_true', default=False,
        help='Disable transparent decompression of .zso/.ziso (LZ4), '
             '.cso/.ciso (zlib) and .chd (CHD v5). With it on (the default) '
             'those files appear as .iso in directory listings and are '
             'decompressed on the fly. (env: NO_COMPRESSION)'
    )
    parser.add_argument(
        '--compression-cache-size', type=int, default=_env_int('COMPRESSION_CACHE_SIZE', 32),
        help='Number of decompressed blocks to cache per file (default: 32; env: COMPRESSION_CACHE_SIZE)'
    )
    parser.add_argument(
        '--data-port', type=_port_arg('--data-port'), default=None,
        help='Pin the UDP data port instead of using an ephemeral one (default: 0 = '
             'auto). Use when the data endpoint must be predictable for a manual '
             'firewall rule, port forwarding, or NAT. Ignored with --single-port '
             '(env: DATA_PORT)'
    )
    parser.add_argument(
        '--single-port', action='store_true', default=_env_bool('SINGLE_PORT'),
        help='Serve DISCOVERY and DATA on the one discovery port instead of handing '
             'clients off to a separate data port. Compatibility mode for clients that '
             'cannot follow the standard two-port UDPFS handshake (env: SINGLE_PORT)'
    )
    parser.add_argument(
        '--modulo-mode', action='store_true', default=_env_bool('MODULO_MODE'),
        help='Compatibility mode for Modulo, whose client only ever worked against '
             'the patched single-socket server bundled in its own repo: serve on one '
             'port, resync the peer sequence off its DISCOVERY, and send that '
             "server's INFORM (running seq_nr, zeroed port field, name trailer). "
             'Implies --single-port. EITHER/OR: that INFORM consumes a sequence '
             'number, so a conformant client never sees the reply and times out -- '
             'NHDDL, RiptOPL, POPSTARTER, POPSLOADER and wLaunchELF-R3Z cannot '
             'connect while this is on (env: MODULO_MODE)'
    )
    parser.add_argument(
        '--peer-timeout', type=_duration_arg('--peer-timeout'),
        default=_env_duration('PEER_TIMEOUT', SESSION_TIMEOUT),
        help=f'Seconds of client inactivity before its session is reaped, closing '
             f'the files it had open. Clamped to '
             f'{int(SESSION_TIMEOUT_MIN)}-{int(SESSION_TIMEOUT_MAX)}; 0 does not '
             f'disable it (there is nothing to disable -- a stranded session holds '
             f'a thread and its handles until the server exits) '
             f'(default: {int(SESSION_TIMEOUT)}; env: PEER_TIMEOUT)'
    )
    parser.add_argument(
        '--metrics', action='store_true', default=_env_bool('METRICS'),
        help='Periodically log transfer/op statistics (env: METRICS)'
    )
    parser.add_argument(
        '--metrics-period', type=_duration_arg('--metrics-period'),
        default=_env_duration('METRICS_PERIOD', 60.0),
        help='Seconds between metrics log lines. Accepts a duration '
             '(e.g. 90s, 5m). (default: 60; env: METRICS_PERIOD)'
    )
    parser.add_argument(
        '--max-transfer-bytes', type=int,
        default=_env_max_transfer(),
        help='Ceiling on one READ, one BREAD and one assembled write '
             f'(default: {DEFAULT_MAX_TRANSFER_BYTES}, floor '
             f'{MIN_MAX_TRANSFER_BYTES}; env: MAX_TRANSFER_BYTES)'
    )

    parser.add_argument(
        '--max-sessions', type=int, default=_env_max_sessions(),
        help='Maximum concurrent peers. Past this the least recently active is '
             f'dropped (default: {DEFAULT_MAX_SESSIONS}; env: MAX_SESSIONS)'
    )

    args = parser.parse_args()

    # Compression: default on; CLI beats env; an explicit disable beats an enable.
    enable_compression = True
    if os.environ.get('ENABLE_COMPRESSION') is not None:
        enable_compression = _env_bool('ENABLE_COMPRESSION', True)
    if _env_bool('NO_COMPRESSION'):
        enable_compression = False
    if args.enable_compression:
        enable_compression = True
    if args.no_compression:
        enable_compression = False
    args.enable_compression = enable_compression

    # --bind may carry the data port (udpfsd grammar). Precedence: an explicit
    # --data-port wins, then a port in --bind, then DATA_PORT, then auto (0).
    # args.data_port is None when the flag was absent -- 0 is a REAL value
    # ("pick an ephemeral port"), so it must not be mistaken for "unset".
    try:
        bind_ip, bind_port = split_bind(args.bind)
    except ValueError as e:
        parser.error(str(e))
    args.bind = bind_ip
    # DATA_PORT (env) skips argparse's type check, so its range is validated
    # inside resolve_data_port -- DATA_PORT=99999 must fail here, not at bind().
    try:
        args.data_port = resolve_data_port(
            args.data_port, bind_port, os.environ.get('DATA_PORT'))
    except ValueError as e:
        parser.error("invalid DATA_PORT: {}".format(e))

    if not args.block_device and not args.root_dir:
        parser.error("At least one of --block-device or --root-dir is required")

    if args.root_dir and not os.path.isdir(args.root_dir):
        print(f"Error: '{args.root_dir}' is not a directory")
        sys.exit(1)

    if args.block_device and not os.path.exists(args.block_device):
        print(f"Error: '{args.block_device}' not found")
        sys.exit(1)

    print("Notice: running the standalone UDPFS server. PS2-Servers Core provides "
          "automatic per-session protocol compatibility handling.")
    print("Core command (run from the PS2-Servers directory): "
          "python3 ps2servers.py serve udpfs --root-dir /path/to/games "
          "--protocol-mode auto")
    print("Use your games path and carry over your bind, data-port, timeout and "
          "other applicable options when switching to Core.", flush=True)

    # Check LZ4 availability if compression is enabled
    if args.enable_compression and not LZ4_AVAILABLE:
        print("Warning: LZ4 library not available. ZSO files will not be listed or decompressed.")
        print("Install with: pip install lz4")
    if args.enable_compression and not LIBCHDR_AVAILABLE:
        print("Warning: libchdr not found. CHD files will not be listed or decompressed.")
        print("Install with: apt install libchdr0")

    try:
        server = UdpfsServer(
            root_dir=args.root_dir,
            block_device=args.block_device,
            port=args.port,
            bind_ip=args.bind,
            sector_size=args.sector_size,
            read_only=args.read_only,
            verbose=args.verbose,
            enable_compression=args.enable_compression,
            compression_cache_size=args.compression_cache_size,
            peer_timeout=args.peer_timeout,
            metrics=args.metrics,
            metrics_period=args.metrics_period,
            single_port=args.single_port,
            modulo_compat=args.modulo_mode,
            data_port=args.data_port,
            max_transfer_bytes=args.max_transfer_bytes,
            max_sessions=args.max_sessions
        )
    except UdpfsBindError as exc:
        raise SystemExit(str(exc)) from None
    server.run()


if __name__ == '__main__':
    main()
