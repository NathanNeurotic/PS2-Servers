#!/usr/bin/env python3
# PS2 Servers SMBv1 server -- a tiny, dependency-free SMB1/CIFS server that Open-PS2-Loader
# (and forks) can browse + read games from, so SMB keeps working on hosts where the OS has
# disabled SMBv1 / removed NTLMv1 (Windows 11 24H2/25H2). It speaks "NT LM 0.12" itself and
# accepts GUEST logons, so it bypasses the host's SMB stack entirely: OPL connects to THIS
# program on a custom TCP port (OPL's "SMB Port" field), not to Windows' own SMB service.
#
# Pure Python 3 stdlib (socket/struct/threading/os/argparse/time). No third-party deps, so it
# runs as a bare `.py` with zero antivirus false-positives. Protocol constants/offsets were
# authored from MS-CIFS and Open-PS2-Loader's own cdvdman/smb.h -- no third-party code copied.
#
#   python smbserver_opl.py --share games=D:/PS2Games
#   then in OPL: SMB IP = this PC's LAN IP, SMB Port = 1111 (the printed port), Share = games,
#   User = guest, Password = blank. Writable by default (OPL saves + VMC-on-SMB); pass --read-only to lock.
#
#   Optional: --enable-compression serves Game.chd / Game.cso as a read-only Game.iso, decoded by
#   the UDPFS server's compressed_iso package (imported only when the option is given, so a
#   default run stays standard-library only). Idea and first version: snapsapnap2 (PR #308).
#
# License: same as the surrounding PS2 Servers project.

import argparse
import hmac
import os
import socket
import struct
import sys
import threading
import time

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(os.path.join(_REPO_ROOT, "launcher")) and _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)
try:
    from launcher.tcp_keepalive import enable_tcp_keepalive
except ImportError:  # standalone single-file exe built without launcher/
    def enable_tcp_keepalive(sock, idle=60, interval=10, count=5):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, int(idle * 1000), int(interval * 1000)))
            return True
        except (OSError, AttributeError, ValueError):
            return False

# --------------------------------------------------------------------------------------------
# SMB1 / CIFS constants (authored from MS-CIFS + cdvdman/smb.h, all little-endian on the wire)
# --------------------------------------------------------------------------------------------
SMB_MAGIC = b"\xffSMB"

# Commands
SMB_COM_CREATE_DIRECTORY = 0x00
SMB_COM_DELETE_DIRECTORY = 0x01
SMB_COM_CLOSE = 0x04
SMB_COM_DELETE = 0x06
SMB_COM_RENAME = 0x07
SMB_COM_CHECK_DIRECTORY = 0x10
SMB_COM_QUERY_INFORMATION_DISK = 0x80
SMB_COM_TRANSACTION = 0x25
SMB_COM_ECHO = 0x2B
SMB_COM_OPEN_ANDX = 0x2D
SMB_COM_READ_ANDX = 0x2E
SMB_COM_WRITE_ANDX = 0x2F
SMB_COM_TRANS2 = 0x32
SMB_COM_TREE_DISCONNECT = 0x71
SMB_COM_NEGOTIATE = 0x72
SMB_COM_SESSION_SETUP_ANDX = 0x73
SMB_COM_LOGOFF_ANDX = 0x74
SMB_COM_TREE_CONNECT_ANDX = 0x75
SMB_COM_NT_CREATE_ANDX = 0xA2
SMB_COM_NONE = 0xFF  # AndX terminator: we never chain replies

# NTSTATUS values we use (only those whose bits 8..15 are zero, so the lossy
# ErrorClass/ErrorCode split OPL reconstructs as Eclass|(Ecode<<16) is exact)
STATUS_SUCCESS = 0x00000000
STATUS_NOT_IMPLEMENTED = 0xC0000002
STATUS_ACCESS_DENIED = 0xC0000022
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_OBJECT_NAME_COLLISION = 0xC0000035
STATUS_SHARING_VIOLATION = 0xC0000043
STATUS_LOGON_FAILURE = 0xC000006D

# NEGOTIATE response capabilities. UNICODE deliberately OFF so every string stays ASCII/OEM --
# that keeps the whole server single-byte and avoids the large UTF-16 surface (smbman supports
# the non-unicode branch fully).
CAP_LARGE_FILES = 0x00000008
CAP_NT_SMBS = 0x00000010
CAP_STATUS32 = 0x00000040
CAP_LARGE_READX = 0x00004000
SERVER_CAPS = CAP_NT_SMBS | CAP_STATUS32 | CAP_LARGE_FILES | CAP_LARGE_READX

# Header Flags2: KNOWS_LONG_NAMES | 32BIT_STATUS (NO unicode bit 0x8000)
FLAGS2 = 0x4001
FLAGS1_REPLY = 0x80  # SERVER_TO_REDIR

# Ext file attributes
ATTR_NORMAL = 0x80
ATTR_DIRECTORY = 0x10

# NT_CREATE_ANDX CreateDisposition values. These are not bit flags.
FILE_SUPERSEDE = 0x00000000
FILE_OPEN = 0x00000001
FILE_CREATE = 0x00000002
FILE_OPEN_IF = 0x00000003
FILE_OVERWRITE = 0x00000004
FILE_OVERWRITE_IF = 0x00000005

# NT_CREATE_ANDX CreateAction response values.
FILE_SUPERSEDED = 0x00000000
FILE_OPENED = 0x00000001
FILE_CREATED = 0x00000002
FILE_OVERWRITTEN = 0x00000003

# CreateOptions bits used here.
FILE_DIRECTORY_FILE = 0x00000001

# TRANS2 subcommands
TRANS2_FIND_FIRST2 = 0x01
TRANS2_FIND_NEXT2 = 0x02
TRANS2_QUERY_PATH_INFORMATION = 0x05

# FIND info level
SMB_FIND_FILE_BOTH_DIRECTORY_INFO = 0x0104
SMB_QUERY_FILE_BASIC_INFO = 0x0101
SMB_QUERY_FILE_STANDARD_INFO = 0x0102

VERBOSE = False

# --------------------------------------------------------------------------------------------
# Optional: CHD/CSO served as plain .iso (--enable-compression, off by default)
# --------------------------------------------------------------------------------------------
# Reuses the UDPFS server's decoders and extension table, exactly as the HTTP
# server does, so there is one implementation of each format and one place that
# decides which formats this PC can decode. Nothing is imported unless the
# option is given: the default run stays standard-library only and sends the
# same bytes it always has. ZSO is never decoded here, because OPL decodes ZSO
# itself above the device layer, so it already works over SMB untouched.
_NATIVE_ON_CONSOLE = (".zso", ".ziso")


def load_compression():
    """(extensions, get_info, open_image) for the formats this PC can decode,
    or None with the reason. Never raises."""
    here = os.path.dirname(os.path.abspath(__file__))
    udpfs_dir = os.path.join(os.path.dirname(here), "udpfs_server")
    try:
        if os.path.isdir(udpfs_dir) and udpfs_dir not in sys.path:
            sys.path.insert(0, udpfs_dir)
        from udpfs_server import COMPRESSED_EXTENSIONS, get_compressed_info, open_compressed
    except Exception as exc:  # a broken tree or a missing module
        return None, "the UDPFS decoders could not be loaded (%s: %s)" % (type(exc).__name__, exc)
    exts = tuple(e for e in COMPRESSED_EXTENSIONS if e not in _NATIVE_ON_CONSOLE)
    if not exts:
        return None, "no decodable format is available on this PC"
    return (exts, get_compressed_info, _bounded_opener(open_compressed)), ""


# Decoded blocks are kept per open handle, so a header claiming huge blocks
# would make every open hold that much memory, and on a writable share any
# client can upload such a header. Real images use small blocks (CSO 2-16 KiB,
# chdman's default hunks are under 20 KiB), so anything above 1 MiB is refused.
_MAX_IMAGE_BLOCK = 1024 * 1024
_IMAGE_CACHE_BLOCKS = 8


def _bounded_opener(open_compressed):
    def open_image(path):
        image = open_compressed(path, _IMAGE_CACHE_BLOCKS)
        if image is not None and not 0 < image.block_size <= _MAX_IMAGE_BLOCK:
            image.close()
            raise ValueError("block size %d is above the %d-byte limit"
                             % (image.block_size, _MAX_IMAGE_BLOCK))
        return image
    return open_image


def log(*a):
    if VERBOSE:
        print("  [smb]", *a, file=sys.stderr, flush=True)


def activity(*args):
    """Session diagnostics are visible without per-request verbose logging."""
    print("  [smb]", *args, file=sys.stderr, flush=True)


def to_filetime(unix_ts):
    """Windows FILETIME: 100ns ticks since 1601-01-01 UTC."""
    if unix_ts <= 0:
        return 0
    return int(unix_ts * 10_000_000) + 116444736000000000


# --------------------------------------------------------------------------------------------
# NetBIOS-over-TCP (direct-TCP) session framing: 4-byte header, the ONLY big-endian field.
# byte0 = 0x00 (session message); bytes1-3 = 24-bit BE length of the SMB message that follows.
# --------------------------------------------------------------------------------------------
def send_msg(sock, smb_msg):
    sock.sendall(b"\x00" + len(smb_msg).to_bytes(3, "big") + smb_msg)


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def recv_msg(sock):
    """Return the next SMB message bytes, or b"" for a keep-alive, or None on EOF."""
    hdr = _recv_exact(sock, 4)
    if hdr is None:
        return None
    length = int.from_bytes(hdr[1:4], "big")
    if hdr[0] != 0x00:
        # Session keep-alive / other: consume any body, signal "ignore".
        if length:
            _recv_exact(sock, length)
        return b""
    if length == 0:
        return b""
    return _recv_exact(sock, length)


# --------------------------------------------------------------------------------------------
# SMB header (fixed 32 bytes, little-endian). The 32-bit NTSTATUS is written as
# ErrorClass(byte5) = status&0xff, reserved(byte6)=0, ErrorCode(bytes7-8) = status>>16.
# --------------------------------------------------------------------------------------------
def pack_header(cmd, status, tid, pid, uid, mid):
    h = bytearray(32)
    h[0:4] = SMB_MAGIC
    h[4] = cmd
    h[5] = status & 0xFF
    h[6] = 0
    struct.pack_into("<H", h, 7, (status >> 16) & 0xFFFF)
    h[9] = FLAGS1_REPLY
    struct.pack_into("<H", h, 10, FLAGS2)
    # bytes 12..23 = security features / reserved (zero)
    struct.pack_into("<H", h, 24, tid & 0xFFFF)
    struct.pack_into("<H", h, 26, pid & 0xFFFF)
    struct.pack_into("<H", h, 28, uid & 0xFFFF)
    struct.pack_into("<H", h, 30, mid & 0xFFFF)
    return bytes(h)


class Req:
    """Parsed request header + raw message (for body parsing)."""

    __slots__ = ("cmd", "tid", "pid", "uid", "mid", "msg", "wordcount", "params", "data")

    def __init__(self, msg):
        self.msg = msg
        self.cmd = msg[4]
        self.tid = struct.unpack_from("<H", msg, 24)[0]
        self.pid = struct.unpack_from("<H", msg, 26)[0]
        self.uid = struct.unpack_from("<H", msg, 28)[0]
        self.mid = struct.unpack_from("<H", msg, 30)[0]
        # Generic body: WordCount(1) + Params(WordCount*2) + ByteCount(2) + Data
        wc = msg[32]
        self.wordcount = wc
        self.params = msg[33 : 33 + wc * 2]
        bc_off = 33 + wc * 2
        bc = struct.unpack_from("<H", msg, bc_off)[0] if bc_off + 2 <= len(msg) else 0
        self.data = msg[bc_off + 2 : bc_off + 2 + bc]


def build_body(params, data):
    assert len(params) % 2 == 0, "params must be a whole number of 16-bit words"
    return bytes([len(params) // 2]) + params + struct.pack("<H", len(data)) + data


# --------------------------------------------------------------------------------------------
# Share + path handling
# --------------------------------------------------------------------------------------------
class Share:
    def __init__(self, name, root):
        self.name = name
        # realpath, not abspath: the root itself is commonly reached through a
        # symlink (/home/user/games -> /mnt/disk2/games), and if the root is not
        # already resolved then every containment test below compares against
        # the wrong string.
        self.root = os.path.realpath(root)

    def resolve(self, smb_path):
        """Map an SMB path ('\\dir\\file' or '/dir/file') under the share root, blocking escapes.
        Returns an absolute local path, or None if it would escape the share.

        Containment is decided on the REAL path. The previous version resolved
        with os.path.abspath, which normalises ".." textually but does not
        follow symbolic links, so a symlink inside the share resolved to a name
        that still began with the share root while opening a file outside it:

            share/elsewhere -> /tmp/outside
            resolve("elsewhere/secret.txt")
              -> .../share/elsewhere/secret.txt   (accepted: starts with root)
              real path .../outside/secret.txt    (outside the share)

        Never remotely exploitable on its own -- this server implements no
        command that creates a symlink, so a client cannot plant one -- but it
        meant the declared root was not the actual boundary, and symlinking a
        games folder onto a second disk is an ordinary thing to do. The UDPFS
        guard, the SMB2 server and Edge all already refused this; smb2_paths.py
        documented the gap by name and it stayed open here, in the SMB server
        most OPL users actually run.

        Deliberately NOT swapped for smb2_server.smb2_paths.Share. That resolver
        also refuses "..", reserved device names, alternate data streams and
        trailing dots -- all good rules, and all changes to which paths this
        hardware-validated server accepts. Adopting them is a separate change
        that wants a console to test against. This fixes the boundary only.
        """
        p = smb_path.replace("\\", "/").lstrip("/")
        # Drop a leading "share/" if the client included it (some paths are share-relative already).
        full = os.path.realpath(os.path.join(self.root, p))
        if self._inside(full):
            return full
        return None

    def compressed_source(self, local, exts):
        """For a resolved 'X.iso' that does not exist, the real path of an
        'X.chd' / 'X.cso' beside it (first in `exts` order), else None.

        Matched by listing the folder, so it finds whatever spelling of the
        extension the listing advertised, also on a case-sensitive disk. The
        match is re-resolved and re-checked against the share root, so a
        symlinked image cannot hand out a file from outside the share.
        """
        folder, base = os.path.split(local)
        if not exts or not base.lower().endswith(".iso") or len(base) <= 4:
            return None
        stem = base[:-4]
        try:
            names = os.listdir(folder)
        except OSError:
            return None
        by_ext = {}
        for n in names:
            n_stem, n_ext = os.path.splitext(n)
            if n_stem == stem and n_ext.lower() in exts:
                by_ext.setdefault(n_ext.lower(), n)
        for ext in exts:
            if ext in by_ext:
                real = os.path.realpath(os.path.join(folder, by_ext[ext]))
                if self._inside(real) and os.path.isfile(real):
                    return real
        return None

    def _inside(self, real):
        """True if a resolved path is the share root or beneath it.

        os.path.commonpath rather than a startswith on root + os.sep, because
        the string test accepts a sibling whose name merely begins with the
        root's: with a root of /srv/games it lets /srv/games-private through.
        commonpath compares whole components.
        """
        if real == self.root:
            return True
        try:
            return os.path.commonpath([real, self.root]) == self.root
        except ValueError:
            # Different drives on Windows, which is conclusively outside.
            return False


class OpenFile:
    __slots__ = ("path", "fh", "is_dir", "size", "diagnostic_reported", "compressed")

    def __init__(self, path, is_dir, open_image=None):
        self.path = path
        self.diagnostic_reported = False
        self.is_dir = is_dir
        self.compressed = open_image is not None
        self.fh = None
        if self.compressed:
            # path is the .chd/.cso itself. The decoder is per open, so
            # connections never share decoder state; it is read-only.
            self.fh = open_image(path)
            if self.fh is None:
                raise OSError("no decoder for %r" % path)
            self.size = self.fh.uncompressed_size
            return
        self.size = 0 if is_dir else os.path.getsize(path)
        if not is_dir:
            # Read-only handle; writes go through their own handle in
            # h_write_andx. Unbuffered on purpose: a buffered reader keeps up
            # to 8 KiB it read earlier and serves it again after a WRITE_ANDX
            # (on this or any other connection) has changed those bytes on
            # disk, so a VMC block read back right after it was written came
            # back old. READ_ANDX reads are 60 KiB, larger than that buffer,
            # so it was never saving a system call.
            self.fh = open(path, "rb", buffering=0)

    def close(self):
        if self.fh:
            try:
                self.fh.close()
            except OSError:
                pass
            self.fh = None


def _compressed_exts(conn):
    c = conn.server.compression
    return c[0] if c else ()


def _open_compressed_file(conn, src, name):
    """OpenFile for a .chd/.cso served as .iso, or None after a warning."""
    try:
        return OpenFile(src, is_dir=False, open_image=conn.server.compression[2])
    except Exception as exc:  # corrupt header, decoder missing, unreadable file
        conn.warning("compressed open failed for %r: %s: %s" % (name, type(exc).__name__, exc))
        return None


class Conn:
    """Per-connection state for one PS2 TCP session."""

    def __init__(self, server):
        self.server = server
        self.uid = 0
        self.next_fid = 0x1000
        self.next_tid = 0x0001
        self.next_sid = 0x0001
        self.trees = {}  # tid -> Share or "IPC"
        self.files = {}  # fid -> OpenFile
        self.searches = {}  # sid -> (entries list, cursor)
        self.peer = "unknown"
        self.peer_ip = "unknown"
        self.started = self.sample_time = time.monotonic()
        self.requests = self.reads = self.writes = self.bytes_read = self.errors = 0
        self.short_reads = self.slow_reads = self.slow_sends = 0
        self.sample_bytes = 0
        self.max_disk_ms = self.max_send_ms = 0.0
        self.last_warning = float("-inf")
        self.last_read = None
        self.smb2_requests = self.smb2_errors = 0
        self.smb2_dialect = "SMB2/3"
        # Set only by a SESSION_SETUP that passed the credential check. Read
        # only when --user is configured; guest mode never looks at it.
        self.logged_on = False

    def warning(self, message):
        # Bound repeated error/slow-read output; counters still include every event.
        now = time.monotonic()
        if now - self.last_warning >= 5.0:
            activity(self.peer, message)
            self.last_warning = now

    def record_read(self, fid, of, offset, requested, length, elapsed):
        self.reads += 1
        self.bytes_read += length
        disk_ms = elapsed * 1000.0
        self.max_disk_ms = max(self.max_disk_ms, disk_ms)
        expected = min(requested, max(0, of.size - offset))
        short = length < expected
        slow = elapsed >= 0.250
        if not of.diagnostic_reported or short or slow:
            details = (f"fid={fid} file={os.path.basename(of.path)!r} offset={offset} "
                       f"requested={requested} returned={length} disk_ms={disk_ms:.1f}")
        if not of.diagnostic_reported:
            activity(self.peer, "reading", details, f"size={of.size}")
            of.diagnostic_reported = True
        if short:
            self.short_reads += 1
            self.warning("SHORT READ " + details)
        if slow:
            self.slow_reads += 1
            self.warning("SLOW DISK READ " + details)

    def summary(self, final=False):
        now = time.monotonic()
        interval = now - self.sample_time
        if not final and interval < 5.0:
            return
        rate = (self.bytes_read - self.sample_bytes) / max(interval, 0.001) / 1048576
        if self.smb2_requests:
            activity(self.peer, self.smb2_dialect, "final" if final else "activity",
                     f"requests={self.smb2_requests} errors={self.smb2_errors}")
        if self.requests or self.reads:
            self.smb1_summary(now, rate, final)
        self.sample_time, self.sample_bytes = now, self.bytes_read
        self.max_disk_ms = self.max_send_ms = 0.0

    def smb1_summary(self, now, rate, final):
        activity(self.peer, "SMBv1", "final" if final else "activity",
                 f"uptime={now-self.started:.0f}s requests={self.requests} reads={self.reads} writes={self.writes} "
                 f"MiB={self.bytes_read/1048576:.2f} rate={rate:.2f}MiB/s "
                 f"files={len(self.files)} searches={len(self.searches)} errors={self.errors} "
                 f"short={self.short_reads} slow_disk={self.slow_reads} slow_send={self.slow_sends} "
                 f"disk_max_ms={self.max_disk_ms:.1f} send_max_ms={self.max_send_ms:.1f}")

    def send(self, message):
        started = time.monotonic()
        try:
            send_msg(self.sock, message)
        finally:
            elapsed = time.monotonic() - started
            self.max_send_ms = max(self.max_send_ms, elapsed * 1000.0)
            if elapsed >= 0.250:
                self.slow_sends += 1
                self.warning(f"SLOW RESPONSE SEND duration_ms={elapsed*1000:.1f}")
        self.summary()

    def alloc_fid(self):
        self.next_fid = (self.next_fid + 1) & 0xFFFF or 0x1000
        return self.next_fid

    def alloc_tid(self):
        self.next_tid = (self.next_tid + 1) & 0xFFFF or 0x0001
        return self.next_tid

    def alloc_sid(self):
        self.next_sid = (self.next_sid + 1) & 0xFFFF or 0x0001
        return self.next_sid

    def cleanup(self):
        for f in self.files.values():
            f.close()
        self.files.clear()


# --------------------------------------------------------------------------------------------
SMB2_MAGIC = b"\xfeSMB"


def pack_smb2_hdr(cmd, status=0, flags=0x00000001, message_id=0, session_id=0, async_id=0, credits=1):
    return struct.pack(
        "<4sHHIIHIIQQQ16s",
        SMB2_MAGIC,
        64,             # StructureSize
        0,              # CreditCharge
        status,         # Status
        cmd,            # Command
        credits,        # Credits
        flags,          # Flags (0x01 = SERVER_TO_REDIR)
        0,              # NextCommand
        message_id,     # MessageId
        async_id,       # AsyncId
        session_id,     # SessionId
        b"\x00" * 16    # Signature
    )


class Smb2Req:
    def __init__(self, msg):
        (self.magic, self.struct_size, self.credit_charge, self.status,
         self.cmd, self.credits, self.flags, self.next_cmd,
         self.message_id, self.async_id, self.session_id, self.sig) = struct.unpack_from("<4sHHIIHIIQQQ16s", msg, 0)
        self.body = msg[64:]


def h2_negotiate(conn, r, smb_version=2):
    dialect = 0x0300 if smb_version == 3 else 0x0202
    blob = b"\x60\x09\x06\x07\x2b\x06\x01\x04\x01\x82\x37\x02\x02\x0a"
    params = struct.pack(
        "<HHH16sIIIIQQHHH",
        65,             # StructureSize
        0x0001,         # SecurityMode
        dialect,        # DialectRevision
        b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10",
        0x00000001,     # Capabilities
        65536,          # MaxTransactSize
        65536,          # MaxReadSize
        65536,          # MaxWriteSize
        0,              # SystemTime
        0,              # ServerStartTime
        128,            # SecurityBufferOffset
        len(blob),      # SecurityBufferLength
        0               # Reserved
    )
    return params + blob, STATUS_SUCCESS


def h2_session_setup(conn, r):
    if conn.uid == 0:
        conn.uid = 0x0000000100000001
    body = struct.pack(
        "<HHHH",
        9,              # StructureSize
        0x0001,         # SessionFlags (IS_GUEST)
        0,              # SecurityBufferOffset
        0               # SecurityBufferLength
    )
    return body, STATUS_SUCCESS


def h2_tree_connect(conn, r):
    body = struct.pack(
        "<BBII",
        16,             # StructureSize
        0x01,           # ShareType DISK
        0,              # Reserved
        0x00000030,     # ShareFlags
        0x000f001f      # MaximalAccess
    )
    return body, STATUS_SUCCESS


def h2_create(conn, r):
    file_id = b"\x01\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x00"
    body = struct.pack(
        "<BBIQQQQQQII16sII",
        89,             # StructureSize
        0x00,           # OplockLevel
        0x00000001,     # CreateAction
        0, 0, 0, 0, 0, 0,
        0x00000020,     # FileAttributes
        0,              # Reserved
        file_id,        # FileId
        0, 0
    )
    return body, STATUS_SUCCESS


def h2_read(conn, r):
    data = b""
    data_offset = 80
    hdr = struct.pack("<BBIBI", 16, data_offset, len(data), 0, 0)
    return hdr + data, STATUS_SUCCESS


def h2_write(conn, r):
    hdr = struct.pack("<HHII", 17, 0, 0, 0)
    return hdr, STATUS_SUCCESS


def h2_close(conn, r):
    body = struct.pack("<HHQQQQQI", 60, 0, 0, 0, 0, 0, 0, 0, 0)
    return body, STATUS_SUCCESS


def h2_echo(conn, r):
    body = struct.pack("<HH", 4, 0)
    return body, STATUS_SUCCESS


def h2_generic_ok(conn, r):
    return struct.pack("<HH", 4, 0), STATUS_SUCCESS


SMB2_HANDLERS = {
    0x0000: h2_negotiate,
    0x0001: h2_session_setup,
    0x0002: h2_generic_ok,
    0x0003: h2_tree_connect,
    0x0004: h2_generic_ok,
    0x0005: h2_create,
    0x0006: h2_close,
    0x0008: h2_read,
    0x0009: h2_write,
    0x0012: h2_echo,
}


def h_negotiate(conn, r):
    dialects = []
    d = r.data
    i = 0
    while i < len(d):
        if d[i] == 0x02:
            end = d.index(0, i + 1) if 0 in d[i + 1 :] else len(d)
            dialects.append(d[i + 1 : end].decode("ascii", "ignore"))
            i = end + 1
        else:
            i += 1

    ver = getattr(conn.server, "smb_version", 1)
    if ver in (2, 3):
        smb2_idx = None
        for smb2_name in ("SMB 2.002", "SMB 2.??? ", "2.002", "2.10"):
            if smb2_name in dialects:
                smb2_idx = dialects.index(smb2_name)
                break
        if smb2_idx is not None:
            params = struct.pack(
                "<HBHHIIIIqHB",
                smb2_idx,       # DialectIndex
                0x02,           # SecurityMode (SMB2 multi-protocol)
                1, 1, 65535, 65536, 0, SERVER_CAPS, 0, 0, 0
            )
            return params, b"WORKGROUP\x00", STATUS_SUCCESS

    try:
        idx = dialects.index("NT LM 0.12")
    except ValueError:
        idx = 0
    # 17-word (34-byte) NT LM 0.12 response. WordCount MUST be exactly 17 or OPL retries forever.
    params = struct.pack(
        "<HBHHIIIIqHB",
        idx,            # DialectIndex
        0x00,           # SecurityMode = share-level + plaintext  => guest path, no challenge
        1,              # MaxMpxCount
        1,              # MaxNumberVcs
        65535,          # MaxBufferSize (>= OPL's 8192)
        65536,          # MaxRawSize
        0,              # SessionKey (OPL echoes it back)
        SERVER_CAPS,    # Capabilities (unicode OFF)
        0,              # SystemTime (FILETIME; 0 is fine)
        0,              # ServerTimeZone
        0,              # EncryptionKeyLength = 0  => no challenge, plaintext/guest
    )
    assert len(params) == 34, len(params)
    data = b"WORKGROUP\x00"  # PrimaryDomain (OEM); OPL copies+re-sends it
    return params, data, STATUS_SUCCESS


def _parse_session_setup(r):
    """(account, password) from SESSION_SETUP_ANDX. Either may be empty.

    NT LM 0.12 puts two password fields at the front of the data -- the ANSI one
    then the Unicode one -- whose lengths are words 7 and 8 of the parameters.
    The account name is the first NUL-terminated string after them.

    The password is PLAINTEXT, because NEGOTIATE advertises EncryptionKeyLength
    0. See h_session_setup for why that is deliberately not being changed.
    """
    if r.wordcount < 13:
        return "", ""
    ansi_len, uni_len = struct.unpack_from("<HH", r.params, 14)
    d = r.data
    at = 0
    ansi_pw = d[at:at + ansi_len]
    at += ansi_len
    uni_pw = d[at:at + uni_len]
    at += uni_len
    end = d.index(0, at) if 0 in d[at:] else len(d)
    account = d[at:end].decode("ascii", "ignore")
    password = ansi_pw.rstrip(b"\x00").decode("ascii", "ignore")
    if not password and uni_pw:
        password = uni_pw.decode("utf-16-le", "ignore").rstrip("\x00")
    return account, password


def h_session_setup(conn, r):
    """Guest by default; a real check only when credentials are configured.

    With no users configured this is byte-for-byte what it has always been:
    accept unconditionally, hand out a UID, report Action=guest. That is the
    path OPL and POPSTARTER are tested against on real hardware, and it is not
    worth risking for an option nobody asked to have on by default.

    With users configured, the account and password in the request must match.
    The password arrives in the CLEAR -- NEGOTIATE advertises share-level
    security with no encryption key, and the alternative (NTLM challenge and
    response over SMB1) needs DES, which is no more present in the standard
    library than AES is. Changing NEGOTIATE to demand a challenge would also
    change the bytes OPL sees on every connection, which is exactly the kind of
    change that turns a working console into a black screen.

    So this keeps other machines off the share. It is not protection against
    someone watching the network; the SMBv2/SMBv3 modes do a real NTLMv2
    exchange for that.
    """
    users = getattr(conn.server, "users", None)
    action = 0x0001                                   # logged on as guest
    if users:
        account, password = _parse_session_setup(r)
        expected = users.get(account.casefold())
        # compare_digest, not ==: a byte-at-a-time comparison leaks how much of
        # the password was right through its timing.
        # As bytes: compare_digest refuses str operands with non-ASCII letters.
        if expected is None or not hmac.compare_digest(
                password.encode("utf-8"), expected.encode("utf-8")):
            log("session setup refused for account %r" % account)
            conn.logged_on = False
            return None, None, STATUS_LOGON_FAILURE
        action = 0x0000                               # a real account, not guest
        log("session setup accepted for account %r" % account)

    conn.logged_on = True
    if conn.uid == 0:
        conn.uid = 0x0800
    params = struct.pack("<BBHH", SMB_COM_NONE, 0, 0, action)  # AndX none
    data = b"OPLSMB\x00OPLSMB\x00"  # NativeOS, NativeLanMan (ignored by OPL)
    return params, data, STATUS_SUCCESS, conn.uid  # 4-tuple => override UID in header


def _parse_treeconnect_path(r):
    # WordCount=4: AndXCommand,AndXReserved,AndXOffset,Flags,PasswordLength
    if r.wordcount >= 4:
        pwlen = struct.unpack_from("<H", r.params, 6)[0]
    else:
        pwlen = 1
    d = r.data
    off = pwlen  # skip the share-level password (1 byte in guest mode)
    end = d.index(0, off) if 0 in d[off:] else len(d)
    path = d[off:end].decode("ascii", "ignore")
    # path like "\\SERVER\share" -> take the last component
    share = path.replace("/", "\\").rstrip("\\").split("\\")[-1]
    return share


def h_tree_connect(conn, r):
    share_name = _parse_treeconnect_path(r)
    tid = conn.alloc_tid()
    if share_name.upper() == "IPC$":
        conn.trees[tid] = "IPC"
        service = b"IPC\x00"
    else:
        sh = conn.server.shares.get(share_name) or conn.server.shares.get(share_name.lower())
        if sh is None:
            # Be lenient: if exactly one share is configured, use it (OPL may send an odd name).
            if len(conn.server.shares) == 1:
                sh = next(iter(conn.server.shares.values()))
            else:
                return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        conn.trees[tid] = sh
        service = b"A:\x00"
    log("tree connect", share_name, "-> tid", tid)
    params = struct.pack("<BBHH", SMB_COM_NONE, 0, 0, 0x0001)  # AndX none, OptionalSupport
    data = service + b"NTFS\x00"
    return params, data, STATUS_SUCCESS, None, tid  # 5-tuple => override TID in header


def _share_for_tid(conn, r):
    t = conn.trees.get(r.tid)
    if isinstance(t, Share):
        return t
    return None


def h_open_andx(conn, r):
    # In-game ISO open (and smbman fallback). Filename is an ASCII z-string in the data.
    sh = _share_for_tid(conn, r)
    d = r.data
    end = d.index(0) if 0 in d else len(d)
    name = d[:end].decode("ascii", "ignore")
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    local = sh.resolve(name)
    src = None
    if local is not None and not os.path.exists(local):
        src = sh.compressed_source(local, _compressed_exts(conn))
    if src is not None:
        of = _open_compressed_file(conn, src, name)
        if of is None:
            return None, None, STATUS_ACCESS_DENIED
    elif local is None or not os.path.isfile(local):
        log("open MISS", name)
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    else:
        of = OpenFile(local, is_dir=False)
    fid = conn.alloc_fid()
    conn.files[fid] = of
    log("open", name, "fid", fid, "size", of.size)
    params = struct.pack(
        "<BBHHHIIHHHHIH",
        SMB_COM_NONE, 0, 0,        # AndX none
        fid,                       # FID
        0,                         # FileAttributes
        0,                         # LastWriteTime
        of.size & 0xFFFFFFFF,      # FileSize (low 32)
        0,                         # GrantedAccess
        0,                         # FileType
        0,                         # IPCState
        0x0001,                    # Action (existed/opened)
        0,                         # ServerFID
        0,                         # reserved
    )
    return params, b"", STATUS_SUCCESS


def h_nt_create_andx(conn, r):
    # OPL's ioman layer uses NT_CREATE_ANDX for ordinary opens AND for
    # O_CREAT/O_TRUNC. The old server treated every request as OPEN:
    # a missing file returned NAME_NOT_FOUND and overwrite requests did
    # not truncate, so a fresh CFG/VMC could never be born and shorter
    # rewrites left stale tail bytes behind.
    sh = _share_for_tid(conn, r)
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    if len(r.params) < 39:
        return None, None, STATUS_ACCESS_DENIED

    name_len = struct.unpack_from("<H", r.params, 5)[0]
    disposition = struct.unpack_from("<I", r.params, 35)[0]
    create_options = struct.unpack_from("<I", r.params, 39)[0] if len(r.params) >= 43 else 0
    if disposition > FILE_OVERWRITE_IF:
        return None, None, STATUS_ACCESS_DENIED

    raw = r.data
    if raw[:1] == b"\x00":
        raw = raw[1:]
    name = raw[:name_len].split(b"\x00", 1)[0].decode("ascii", "ignore")
    local = sh.resolve(name)
    if local is None:
        return None, None, STATUS_ACCESS_DENIED

    exists = os.path.exists(local)
    requested_dir = bool(create_options & FILE_DIRECTORY_FILE)
    action = FILE_OPENED

    # A missing X.iso may be an X.chd/X.cso served decompressed. To the client
    # that is an existing, read-only file: it opens, and nothing creates,
    # truncates or replaces it.
    src = None if exists else sh.compressed_source(local, _compressed_exts(conn))
    if src is not None:
        if disposition == FILE_CREATE:
            return None, None, STATUS_OBJECT_NAME_COLLISION
        if requested_dir or disposition in (FILE_SUPERSEDE, FILE_OVERWRITE, FILE_OVERWRITE_IF):
            return None, None, STATUS_ACCESS_DENIED
        of = _open_compressed_file(conn, src, name)
        if of is None:
            return None, None, STATUS_ACCESS_DENIED
        try:
            mtime = to_filetime(os.path.getmtime(src))
        except OSError:
            mtime = 0
        is_dir = False
    elif exists:
        is_dir = os.path.isdir(local)
        if disposition == FILE_CREATE:
            return None, None, STATUS_OBJECT_NAME_COLLISION
        if requested_dir and not is_dir:
            return None, None, STATUS_ACCESS_DENIED
        if disposition in (FILE_SUPERSEDE, FILE_OVERWRITE, FILE_OVERWRITE_IF):
            if conn.server.read_only or is_dir:
                return None, None, STATUS_ACCESS_DENIED
            try:
                # Truncate during CREATE, before WRITE_ANDX, matching
                # O_TRUNC and preventing stale tail bytes on shorter CFGs.
                with open(local, "wb"):
                    pass
            except OSError:
                return None, None, STATUS_ACCESS_DENIED
            action = FILE_SUPERSEDED if disposition == FILE_SUPERSEDE else FILE_OVERWRITTEN
    else:
        if disposition in (FILE_OPEN, FILE_OVERWRITE):
            return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        if conn.server.read_only:
            return None, None, STATUS_ACCESS_DENIED
        parent = os.path.dirname(local)
        if not os.path.isdir(parent):
            return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        try:
            if requested_dir:
                os.mkdir(local)
            else:
                with open(local, "xb"):
                    pass
        except FileExistsError:
            return None, None, STATUS_OBJECT_NAME_COLLISION
        except OSError:
            return None, None, STATUS_ACCESS_DENIED
        action = FILE_CREATED

    if src is None:
        is_dir = os.path.isdir(local)
        try:
            of = OpenFile(local, is_dir=is_dir)
            mtime = to_filetime(os.path.getmtime(local))
        except OSError:
            return None, None, STATUS_ACCESS_DENIED
    fid = conn.alloc_fid()
    conn.files[fid] = of
    size = of.size
    log("ntcreate", repr(name), "fid", fid,
        "dir" if is_dir else "size %d" % size, "action", action)
    params = struct.pack(
        "<BBHBHIqqqqIQQHHB",
        SMB_COM_NONE, 0, 0,
        0,
        fid,
        action,
        mtime, mtime, mtime, mtime,
        ATTR_DIRECTORY if is_dir else ATTR_NORMAL,
        size, size,
        0,
        0,
        1 if is_dir else 0,
    )
    return params, b"", STATUS_SUCCESS

def h_read_andx(conn, r):
    # HOT PATH. Response struct ReadAndXResponse_t is 59 bytes; data starts at offset 59
    # (DataOffset=59, zero pad) -- verified against cdvdman/smb.h:434-449 + smb.c read logic.
    p = r.params
    # ReadAndXRequest_t params: AndX(4) FID(2) OffsetLow(4) MaxCountLow(2) MinCount(2)
    #                           Timeout/MaxCountHigh(4) Remaining(2) OffsetHigh(4)
    fid = struct.unpack_from("<H", p, 4)[0]
    off_low = struct.unpack_from("<I", p, 6)[0]
    maxcount_low = struct.unpack_from("<H", p, 10)[0]
    maxcount_high = struct.unpack_from("<H", p, 14)[0]
    off_high = struct.unpack_from("<I", p, 20)[0] if len(p) >= 24 else 0
    maxcount = maxcount_low | (maxcount_high << 16)
    offset = off_low | (off_high << 32)
    requested = min(maxcount, 0xFFFF) if maxcount else 0
    of = conn.files.get(fid)
    conn.last_read = (fid, os.path.basename(of.path) if of else None, offset, requested)
    if of is None or of.fh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    started = time.monotonic()
    if of.compressed:
        try:
            of.fh.seek(offset)
            chunk = of.fh.read(requested)
        except Exception as exc:  # corrupt block, decoder failure
            conn.warning("compressed read failed %r: %s: %s"
                         % (conn.last_read, type(exc).__name__, exc))
            return None, None, STATUS_ACCESS_DENIED
    else:
        of.fh.seek(offset)
        chunk = of.fh.read(requested)
    # An unbuffered read may return less than asked before end of file (a
    # network-mounted share can); only an empty read means end of file.
    # (A decoder already returns everything up to the image's end.)
    while not of.compressed and chunk and len(chunk) < requested:
        more = of.fh.read(requested - len(chunk))
        if not more:
            break
        chunk += more
    n = len(chunk)
    conn.record_read(fid, of, offset, requested, n, time.monotonic() - started)
    DATA_OFFSET = 59  # == sizeof(ReadAndXResponse_t); data immediately follows ByteCount
    params = struct.pack(
        "<BBHHHHHHI6s",
        SMB_COM_NONE, 0, 0,        # AndX none
        0,                         # Remaining
        0,                         # DataCompactionMode
        0,                         # reserved
        n & 0xFFFF,                # DataLengthLow
        DATA_OFFSET,               # DataOffset
        n >> 16,                   # DataLengthHigh
        b"\x00\x00\x00\x00\x00\x00",  # reserved2[6]
    )
    return params, chunk, STATUS_SUCCESS


def h_write_andx(conn, r):
    if conn.server.read_only:
        return None, None, STATUS_ACCESS_DENIED
    p = r.params
    fid = struct.unpack_from("<H", p, 4)[0]
    off_low = struct.unpack_from("<I", p, 6)[0]
    dlen_high = struct.unpack_from("<H", p, 18)[0]
    dlen_low = struct.unpack_from("<H", p, 20)[0]
    data_off = struct.unpack_from("<H", p, 22)[0]
    off_high = struct.unpack_from("<I", p, 24)[0] if len(p) >= 28 else 0
    n = dlen_low | (dlen_high << 16)
    of = conn.files.get(fid)
    if of is None or of.compressed:
        # of.path of a decoded image is the .chd/.cso: writing would corrupt it.
        return None, None, STATUS_ACCESS_DENIED
    payload = r.msg[data_off : data_off + n]
    try:
        with open(of.path, "r+b") as w:
            w.seek(off_low | (off_high << 32))
            w.write(payload)
        written = len(payload)
    except OSError:
        return None, None, STATUS_ACCESS_DENIED
    params = struct.pack("<BBHHHHH", SMB_COM_NONE, 0, 0, written & 0xFFFF, 0, 0, 0)
    return params, b"", STATUS_SUCCESS


def h_close(conn, r):
    fid = struct.unpack_from("<H", r.params, 0)[0] if len(r.params) >= 2 else 0
    of = conn.files.pop(fid, None)
    if of:
        of.close()
    return b"", b"", STATUS_SUCCESS


def h_echo(conn, r):
    # smbman keep-alive: bounce the payload back with SequenceNumber=1.
    params = struct.pack("<H", 1)
    return params, r.data, STATUS_SUCCESS


def h_tree_disconnect(conn, r):
    conn.trees.pop(r.tid, None)
    return b"", b"", STATUS_SUCCESS


def h_logoff(conn, r):
    conn.logged_on = False
    params = struct.pack("<BBH", SMB_COM_NONE, 0, 0)
    return params, b"", STATUS_SUCCESS


def h_query_disk(conn, r):
    # All u16 to avoid overflow; smbman just needs non-zero free space.
    params = struct.pack("<HHHHH", 0xFFFF, 64, 512, 0xFFFF, 0)
    return params, b"", STATUS_SUCCESS


def h_create_directory(conn, r):
    # RiptOPL calls mkdir() for CFG/THM/LNG/ART/VMC/... on SMB connect.
    # SMB_COM_CREATE_DIRECTORY carries BufferFormat=0x04 before the
    # NUL-terminated share-relative directory name.
    if conn.server.read_only:
        return None, None, STATUS_ACCESS_DENIED
    sh = _share_for_tid(conn, r)
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    raw = r.data[1:] if r.data[:1] == b"\x04" else r.data
    name = raw.split(b"\x00", 1)[0].decode("ascii", "ignore")
    local = sh.resolve(name)
    if local is None:
        return None, None, STATUS_ACCESS_DENIED
    if os.path.exists(local):
        return None, None, STATUS_OBJECT_NAME_COLLISION
    if not os.path.isdir(os.path.dirname(local)):
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    try:
        os.mkdir(local)
    except FileExistsError:
        return None, None, STATUS_OBJECT_NAME_COLLISION
    except OSError:
        return None, None, STATUS_ACCESS_DENIED
    log("mkdir", repr(name))
    return b"", b"", STATUS_SUCCESS


def _buffer_names(data):
    # DELETE, DELETE_DIRECTORY and RENAME carry BufferFormat=0x04 + an ASCII z-string per name
    # (UNICODE is never negotiated).
    names = []
    while data[:1] == b"\x04":
        name, _, data = data[1:].partition(b"\x00")
        names.append(name.decode("ascii", "ignore"))
    return names


def _writable_path(conn, r, name):
    # (local path, None) for a name a write command may change, else (None, status).
    if conn.server.read_only:
        return None, STATUS_ACCESS_DENIED
    sh = _share_for_tid(conn, r)
    if sh is None:
        return None, STATUS_OBJECT_NAME_NOT_FOUND
    local = sh.resolve(name)
    if local is None or os.path.normcase(local) == os.path.normcase(sh.root):
        return None, STATUS_ACCESS_DENIED
    return local, None


# Delete, rmdir and rename check and change the share as one step, so two
# connections cannot both pass the "target is free" check.
_MUTATE_LOCK = threading.Lock()


def _in_use(conn, local):
    # True if this connection has local, or something under it, open. A write
    # through that FID reopens of.path, so it would land in whatever file
    # takes the old name next.
    target = os.path.normcase(local)
    for of in conn.files.values():
        p = os.path.normcase(of.path)
        if p == target or p.startswith(target + os.sep):
            return True
    return False


def h_delete(conn, r):
    # Launchstation's file manager removes a file this way (smbman smb_Delete), e.g. before it
    # writes a fresh copy of ember.elf.
    names = _buffer_names(r.data)
    if not names:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    local, status = _writable_path(conn, r, names[0])
    if status is not None:
        return None, None, status
    with _MUTATE_LOCK:
        if not os.path.isfile(local):
            return None, None, STATUS_ACCESS_DENIED if os.path.isdir(local) else STATUS_OBJECT_NAME_NOT_FOUND
        if _in_use(conn, local):
            return None, None, STATUS_SHARING_VIOLATION
        try:
            os.remove(local)
        except FileNotFoundError:
            return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        except OSError:
            return None, None, STATUS_ACCESS_DENIED
    log("delete", repr(names[0]))
    return b"", b"", STATUS_SUCCESS


def h_delete_directory(conn, r):
    # An empty folder only, as SMB_COM_DELETE_DIRECTORY requires.
    names = _buffer_names(r.data)
    if not names:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    local, status = _writable_path(conn, r, names[0])
    if status is not None:
        return None, None, status
    with _MUTATE_LOCK:
        if not os.path.isdir(local):
            return None, None, STATUS_ACCESS_DENIED if os.path.exists(local) else STATUS_OBJECT_NAME_NOT_FOUND
        if _in_use(conn, local):
            return None, None, STATUS_SHARING_VIOLATION
        try:
            os.rmdir(local)
        except OSError:
            return None, None, STATUS_ACCESS_DENIED  # not empty, or in use
    log("rmdir", repr(names[0]))
    return b"", b"", STATUS_SUCCESS


def h_rename(conn, r):
    # Old name, then new name. Never replaces an existing target.
    names = _buffer_names(r.data)
    if len(names) < 2:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    old, status = _writable_path(conn, r, names[0])
    if status is not None:
        return None, None, status
    new, status = _writable_path(conn, r, names[1])
    if status is not None:
        return None, None, status
    with _MUTATE_LOCK:
        if not os.path.exists(old):
            return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        same = os.path.normcase(old) == os.path.normcase(new)
        if os.path.exists(new) and not same:
            return None, None, STATUS_OBJECT_NAME_COLLISION
        if not os.path.isdir(os.path.dirname(new)):
            return None, None, STATUS_OBJECT_NAME_NOT_FOUND
        if _in_use(conn, old):
            return None, None, STATUS_SHARING_VIOLATION
        try:
            os.rename(old, new)
        except OSError:
            return None, None, STATUS_ACCESS_DENIED
    log("rename", repr(names[0]), "->", repr(names[1]))
    return b"", b"", STATUS_SUCCESS


def h_check_directory(conn, r):
    sh = _share_for_tid(conn, r)
    # BufferFormat 0x04 comes before the name, as in h_create_directory.
    d = r.data[1:] if r.data[:1] == b"\x04" else r.data
    end = d.index(0) if 0 in d else len(d)
    name = d[:end].decode("ascii", "ignore")
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    local = sh.resolve(name or "\\")
    if local and os.path.isdir(local):
        return b"", b"", STATUS_SUCCESS
    return None, None, STATUS_OBJECT_NAME_NOT_FOUND


# --------------------------------------------------------------------------------------------
# TRANS2 (0x32): FIND_FIRST2 / FIND_NEXT2 / QUERY_PATH_INFORMATION
# --------------------------------------------------------------------------------------------
def _trans2_parse(r):
    p = r.params
    # Transaction2 request fixed words (we only need the offsets + setup)
    param_count = struct.unpack_from("<H", p, 18)[0]
    param_off = struct.unpack_from("<H", p, 20)[0]
    data_count = struct.unpack_from("<H", p, 22)[0]
    data_off = struct.unpack_from("<H", p, 24)[0]
    setup_count = p[26]
    setup = struct.unpack_from("<H", p, 28)[0] if setup_count >= 1 else 0
    t_params = r.msg[param_off : param_off + param_count]
    t_data = r.msg[data_off : data_off + data_count]
    return setup, t_params, t_data


def _build_trans2_reply(conn, r, status, t_params, t_data):
    if status != STATUS_SUCCESS:
        return None, None, status
    # Fixed 10-word Transaction2 response header, then 4-aligned params + 4-aligned data.
    base = 32 + 1 + 20 + 2  # header + WC + 10 words + ByteCount = 55
    param_off = (base + 3) & ~3
    pad1 = param_off - base
    data_start = param_off + len(t_params)
    data_off = (data_start + 3) & ~3
    pad2 = data_off - data_start
    params = struct.pack(
        "<HHHHHHHHHBB",
        len(t_params),  # TotalParameterCount
        len(t_data),    # TotalDataCount
        0,              # Reserved
        len(t_params),  # ParameterCount
        param_off,      # ParameterOffset (from SMB header start)
        0,              # ParameterDisplacement
        len(t_data),    # DataCount
        data_off,       # DataOffset
        0,              # DataDisplacement
        0,              # SetupCount
        0,              # Reserved2
    )
    body_data = (b"\x00" * pad1) + t_params + (b"\x00" * pad2) + t_data
    return params, body_data, STATUS_SUCCESS


def _list_dir(conn, local):
    """(name, local_path, size_override) for a FIND_FIRST2 listing, '.' and '..' first.

    With --enable-compression, a decodable X.chd / X.cso is listed as X.iso with
    its decompressed size. A real X.iso beside it wins and the image keeps its
    own name; of two images with one stem, the first in the extension order is
    advertised (the same one an open of X.iso gets). An image whose header
    cannot be read keeps its real name rather than being offered as a game.
    """
    names = sorted(os.listdir(local))
    head = [(".", local, None), ("..", local, None)]
    exts = _compressed_exts(conn)
    if not exts:
        return head + [(n, os.path.join(local, n), None) for n in names]
    get_info = conn.server.compression[1]
    taken = {n.lower() for n in names if n.lower().endswith(".iso")}
    chosen = {}
    for n in names:
        stem, ext = os.path.splitext(n)
        ext = ext.lower()
        if ext in exts and (stem + ".iso").lower() not in taken:
            best = chosen.get(stem)
            if best is None or exts.index(ext) < exts.index(os.path.splitext(best)[1].lower()):
                chosen[stem] = n
    body = []
    for n in names:
        path = os.path.join(local, n)
        stem = os.path.splitext(n)[0]
        if chosen.get(stem) == n:
            info = get_info(path)
            if info:
                body.append((stem + ".iso", path, info[0]))
                continue
        body.append((n, path, None))
    body.sort(key=lambda e: e[0])
    return head + body


def _dir_entry_104(name, local_path, size_override=None):
    """One SMB_FIND_FILE_BOTH_DIRECTORY_INFO (level 0x104) record (NextEntryOffset=0)."""
    try:
        st = os.stat(local_path)
        is_dir = os.path.isdir(local_path)
        size = 0 if is_dir else st.st_size
        if size_override is not None and not is_dir:
            size = size_override
        ft = to_filetime(st.st_mtime)
    except OSError:
        is_dir = name in (".", "..")
        size = 0
        ft = 0
    nb = name.encode("ascii", "ignore")
    rec = struct.pack(
        "<IIqqqqQQIIIBB24s",
        0,                                          # NextEntryOffset (only/last)
        0,                                          # FileIndex
        ft, ft, ft, ft,                             # times
        size,                                       # EndOfFile
        size,                                       # AllocationSize
        ATTR_DIRECTORY if is_dir else ATTR_NORMAL,  # ExtFileAttributes
        len(nb),                                    # FileNameLength (byte-exact)
        0,                                          # EaSize
        0,                                          # ShortNameLength
        0,                                          # Reserved
        b"\x00" * 24,                               # ShortName
    )
    return rec + nb


# Most directory data one FIND reply carries, whatever MaxDataCount says: small enough for the
# 4 KiB receive buffer of the PS2 SMB drivers.
FIND_BATCH_MAX = 2048


def _find_batch(r, entries, cursor, want):
    """Records for entries[cursor:], as many as the client asked for (SearchCount) and has room
    for (MaxDataCount), chained by NextEntryOffset. Always at least one. A client that asks for
    one entry at a time gets exactly the single record it always did."""
    max_data = struct.unpack_from("<H", r.params, 6)[0] if len(r.params) >= 8 else FIND_BATCH_MAX
    max_data = min(max_data, FIND_BATCH_MAX)
    data = b""
    count = 0
    for name, lp, sz in entries[cursor : cursor + max(want, 1)]:
        rec = _dir_entry_104(name, lp, sz)
        start = (len(data) + 7) & ~7  # each record starts 8-aligned
        if count and start + len(rec) > max_data:
            break
        if count:  # point the previous record at this one
            data = data.ljust(start, b"\x00")
            data = data[:last] + struct.pack("<I", start - last) + data[last + 4 :]
        last = start
        data += rec
        count += 1
    return data, count


def h_trans2_find_first2(conn, r, t_params, t_data):
    # request param: SearchAttributes(2) SearchCount(2) Flags(2) LevelOfInterest(2)
    #                StorageType(4) SearchPattern(asciiz)
    pat = t_params[12:]
    end = pat.index(0) if 0 in pat else len(pat)
    pattern = pat[:end].decode("ascii", "ignore")
    sh = _share_for_tid(conn, r)
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    # strip trailing "\*" wildcard to get the directory
    dirpath = pattern.replace("/", "\\")
    if dirpath.endswith("\\*"):
        dirpath = dirpath[:-2]
    elif dirpath.endswith("*"):
        dirpath = dirpath[:-1]
    local = sh.resolve(dirpath or "\\")
    if local is None or not os.path.isdir(local):
        log("findfirst MISS", repr(pattern))
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    try:
        entries = _list_dir(conn, local)
    except OSError:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    sid = conn.alloc_sid()
    want = struct.unpack_from("<H", t_params, 2)[0] if len(t_params) >= 4 else 1
    rd, count = _find_batch(r, entries, 0, want)
    eos = 1 if count == len(entries) else 0
    conn.searches[sid] = (entries, count)
    log("findfirst", repr(dirpath), "sid", sid, "entries", len(entries))
    rp = struct.pack("<HHHHH", sid, count, eos, 0, 0)  # SID,SearchCount,EndOfSearch,EAErrOff,LastNameOff
    return _build_trans2_reply(conn, r, STATUS_SUCCESS, rp, rd)


def h_trans2_find_next2(conn, r, t_params, t_data):
    sid = struct.unpack_from("<H", t_params, 0)[0]
    state = conn.searches.get(sid)
    if state is None:
        rp = struct.pack("<HHHH", 0, 1, 0, 0)  # SearchCount=0, EndOfSearch=1
        return _build_trans2_reply(conn, r, STATUS_SUCCESS, rp, b"")
    entries, cursor = state
    if cursor >= len(entries):
        conn.searches.pop(sid, None)
        rp = struct.pack("<HHHH", 0, 1, 0, 0)
        return _build_trans2_reply(conn, r, STATUS_SUCCESS, rp, b"")
    want = struct.unpack_from("<H", t_params, 2)[0] if len(t_params) >= 4 else 1
    rd, count = _find_batch(r, entries, cursor, want)
    eos = 1 if cursor + count == len(entries) else 0
    conn.searches[sid] = (entries, cursor + count)
    rp = struct.pack("<HHHH", count, eos, 0, 0)  # NEXT2: no leading SID (8 bytes)
    return _build_trans2_reply(conn, r, STATUS_SUCCESS, rp, rd)


def h_trans2_query_path(conn, r, t_params, t_data):
    level = struct.unpack_from("<H", t_params, 0)[0]
    nm = t_params[6:]
    end = nm.index(0) if 0 in nm else len(nm)
    name = nm[:end].decode("ascii", "ignore")
    sh = _share_for_tid(conn, r)
    if sh is None:
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    local = sh.resolve(name or "\\")
    decoded_size = None
    if local is not None and not os.path.exists(local):
        src = sh.compressed_source(local, _compressed_exts(conn))
        if src is not None:
            info = conn.server.compression[1](src)
            if info:
                local, decoded_size = src, info[0]
    if local is None or not os.path.exists(local):
        return None, None, STATUS_OBJECT_NAME_NOT_FOUND
    is_dir = os.path.isdir(local)
    try:
        st = os.stat(local)
        size = 0 if is_dir else st.st_size
        if decoded_size is not None:
            size = decoded_size
        ft = to_filetime(st.st_mtime)
    except OSError:
        size, ft = 0, 0
    if level == SMB_QUERY_FILE_BASIC_INFO:
        rd = struct.pack("<qqqqII", ft, ft, ft, ft, ATTR_DIRECTORY if is_dir else ATTR_NORMAL, 0)
    elif level == SMB_QUERY_FILE_STANDARD_INFO:
        rd = struct.pack("<QQIBBH", size, size, 0, 0, 1 if is_dir else 0, 0)
    else:
        rd = struct.pack("<qqqqII", ft, ft, ft, ft, ATTR_DIRECTORY if is_dir else ATTR_NORMAL, 0)
    return _build_trans2_reply(conn, r, STATUS_SUCCESS, b"", rd)


def h_trans2(conn, r):
    setup, t_params, t_data = _trans2_parse(r)
    if setup in (TRANS2_FIND_FIRST2, TRANS2_FIND_NEXT2):
        _session_record(conn, "list")
    if setup == TRANS2_FIND_FIRST2:
        return h_trans2_find_first2(conn, r, t_params, t_data)
    if setup == TRANS2_FIND_NEXT2:
        return h_trans2_find_next2(conn, r, t_params, t_data)
    if setup == TRANS2_QUERY_PATH_INFORMATION:
        return h_trans2_query_path(conn, r, t_params, t_data)
    log("trans2 unhandled subcmd 0x%02x" % setup)
    return None, None, STATUS_NOT_IMPLEMENTED


# --------------------------------------------------------------------------------------------
# SMB_COM_TRANSACTION (0x25): RAP NetShareEnum -- only used when OPL's Share field is empty
# (the share-picker). Returns the configured disk shares as type 0 (STYPE_DISKTREE).
# --------------------------------------------------------------------------------------------
def h_transaction(conn, r):
    shares = list(conn.server.shares.values())
    n = len(shares)
    # RAP NetShareEnum level 1 record: 13-byte name + pad(1) + type(2) + comment-ptr(4) = 20 bytes
    rec_size = 20
    comment_pool_off = rec_size * n
    data = b""
    comments = b""
    for i, sh in enumerate(shares):
        name13 = sh.name.encode("ascii", "ignore")[:13].ljust(13, b"\x00")
        comment_off = comment_pool_off + len(comments)
        data += name13 + b"\x00" + struct.pack("<HI", 0, comment_off)  # type 0 = disk
        comments += b"\x00"
    data += comments
    # RAP response param block: Status(2), Converter(2), EntryCount(2), AvailableEntries(2)
    rparams = struct.pack("<HHHH", 0, 0, n, n)
    # Build the SMB_COM_TRANSACTION response envelope (same shape as trans2, 10 fixed words).
    base = 32 + 1 + 20 + 2
    param_off = (base + 3) & ~3
    pad1 = param_off - base
    data_start = param_off + len(rparams)
    data_off = (data_start + 3) & ~3
    pad2 = data_off - data_start
    params = struct.pack(
        "<HHHHHHHHHBB",
        len(rparams), len(data), 0,
        len(rparams), param_off, 0,
        len(data), data_off, 0,
        0, 0,
    )
    body = (b"\x00" * pad1) + rparams + (b"\x00" * pad2) + data
    return params, body, STATUS_SUCCESS


# --------------------------------------------------------------------------------------------
# Dispatch
# --------------------------------------------------------------------------------------------
HANDLERS = {
    SMB_COM_CREATE_DIRECTORY: h_create_directory,
    SMB_COM_DELETE_DIRECTORY: h_delete_directory,
    SMB_COM_DELETE: h_delete,
    SMB_COM_RENAME: h_rename,
    SMB_COM_NEGOTIATE: h_negotiate,
    SMB_COM_SESSION_SETUP_ANDX: h_session_setup,
    SMB_COM_TREE_CONNECT_ANDX: h_tree_connect,
    SMB_COM_TREE_DISCONNECT: h_tree_disconnect,
    SMB_COM_LOGOFF_ANDX: h_logoff,
    SMB_COM_OPEN_ANDX: h_open_andx,
    SMB_COM_NT_CREATE_ANDX: h_nt_create_andx,
    SMB_COM_READ_ANDX: h_read_andx,
    SMB_COM_WRITE_ANDX: h_write_andx,
    SMB_COM_CLOSE: h_close,
    SMB_COM_ECHO: h_echo,
    SMB_COM_QUERY_INFORMATION_DISK: h_query_disk,
    SMB_COM_CHECK_DIRECTORY: h_check_directory,
    SMB_COM_TRANS2: h_trans2,
    SMB_COM_TRANSACTION: h_transaction,
}


# SESSION summary counters (--session-summary) for SMB1 commands. TRANS2 is
# counted by subcommand in h_trans2: FIND_FIRST2/FIND_NEXT2 are folder lists.
_SESSION_KINDS = {
    SMB_COM_OPEN_ANDX: "open",
    SMB_COM_NT_CREATE_ANDX: "open",
    SMB_COM_READ_ANDX: "read",
    SMB_COM_WRITE_ANDX: "write",
    SMB_COM_CLOSE: "close",
}
# A path the console looked for and did not find is not an error: OPL probes
# for optional files (configs, VMCs, art) on every launch.
# Commands a client may send before it has logged on. With --user set, every
# other command is refused until SESSION_SETUP succeeds on this connection;
# without that, a client could skip the login (or ignore its failure) and go
# straight to TREE_CONNECT and the files. Guest mode is unchanged.
_PRE_LOGON_COMMANDS = frozenset((SMB_COM_NEGOTIATE, SMB_COM_SESSION_SETUP_ANDX,
                                 SMB_COM_ECHO, SMB_COM_LOGOFF_ANDX))


def _logon_required(conn, cmd):
    return bool(conn.server.users) and not conn.logged_on and cmd not in _PRE_LOGON_COMMANDS


_PROBE_COMMANDS = (SMB_COM_OPEN_ANDX, SMB_COM_NT_CREATE_ANDX, SMB_COM_CHECK_DIRECTORY,
                   SMB_COM_TRANS2)


def _session_record(conn, kind, count=1):
    stats = getattr(conn.server, "session_stats", None)
    if stats is not None:
        stats.record(conn.peer_ip, kind, count)


def serve_conn(server, sock, addr):
    enable_tcp_keepalive(sock)
    conn = Conn(server)
    conn.sock = sock
    conn.peer = f"{addr[0]}:{addr[1]}"
    conn.peer_ip = addr[0]
    activity(conn.peer, "connected", "read-only" if server.read_only else "writable")
    _session_record(conn, "connections")
    try:
        while True:
            msg = recv_msg(sock)
            if msg is None:
                break
            if msg == b"":
                continue  # keep-alive
            if len(msg) >= 64 and msg[0:4] == SMB2_MAGIC and server.smb_version == 1:
                if server.smb2 is None:
                    activity(conn.peer, "SMB2/3 client refused", "smb2_server is not available beside this server")
                    break
                activity(conn.peer, "SMB2/3 client", "handed to the SMB2/3 server")
                server.smb2.session_stats = getattr(server, "session_stats", None)  # one summary for the port
                server.smb2._serve_client(sock, addr, first=msg)
                break
            if len(msg) >= 64 and msg[0:4] == SMB2_MAGIC:
                r2 = Smb2Req(msg)
                conn.smb2_requests += 1
                handler = SMB2_HANDLERS.get(r2.cmd)
                if handler is None:
                    conn.smb2_errors += 1
                    hdr = pack_smb2_hdr(r2.cmd, status=STATUS_NOT_IMPLEMENTED, message_id=r2.message_id, session_id=r2.session_id)
                    conn.send(hdr)
                    continue
                if r2.cmd == 0x0000:
                    body, status = handler(conn, r2, smb_version=server.smb_version)
                    dialect = struct.unpack_from("<H", body, 4)[0]
                    conn.smb2_dialect = "SMB3.0" if dialect == 0x0300 else "SMB2.0.2"
                else:
                    body, status = handler(conn, r2)
                if status != STATUS_SUCCESS:
                    conn.smb2_errors += 1
                hdr = pack_smb2_hdr(r2.cmd, status=status, message_id=r2.message_id, session_id=conn.uid or r2.session_id)
                conn.send(hdr + body)
                continue
            if len(msg) < 33 or msg[0:4] != SMB_MAGIC:
                continue
            r = Req(msg)
            conn.requests += 1
            if r.cmd == SMB_COM_WRITE_ANDX:
                conn.writes += 1
            handler = HANDLERS.get(r.cmd)
            kind = _SESSION_KINDS.get(r.cmd)
            if kind is not None:
                _session_record(conn, kind)
            if handler is None:
                conn.errors += 1
                _session_record(conn, "errors")
                conn.warning(f"unsupported command=0x{r.cmd:02x}")
                conn.send(pack_header(r.cmd, STATUS_NOT_IMPLEMENTED, r.tid, r.pid, r.uid, r.mid)
                         + build_body(b"", b""))
                continue
            if _logon_required(conn, r.cmd):
                conn.errors += 1
                _session_record(conn, "errors")
                conn.warning(f"command=0x{r.cmd:02x} refused: not logged on")
                conn.send(pack_header(r.cmd, STATUS_ACCESS_DENIED, r.tid, r.pid, r.uid, r.mid)
                          + build_body(b"", b""))
                continue
            result = handler(conn, r)
            if result is None:
                continue
            # result: (params, data, status[, uid_override[, tid_override]])
            params, data, status = result[0], result[1], result[2]
            uid = result[3] if len(result) >= 4 and result[3] is not None else r.uid
            tid = result[4] if len(result) >= 5 and result[4] is not None else r.tid
            if status != STATUS_SUCCESS or params is None:
                conn.errors += 1
                if not (status == STATUS_OBJECT_NAME_NOT_FOUND and r.cmd in _PROBE_COMMANDS):
                    _session_record(conn, "errors")
                conn.warning(f"command=0x{r.cmd:02x} status=0x{status:08x} last_read={conn.last_read!r}")
                conn.send(pack_header(r.cmd, status, r.tid, r.pid, r.uid, r.mid) + build_body(b"", b""))
                continue
            hdr = pack_header(r.cmd, status, tid, r.pid, uid, r.mid)
            conn.send(hdr + build_body(params, data))
            if r.cmd == SMB_COM_READ_ANDX and data:
                _session_record(conn, "bytes", len(data))  # after the send succeeded
    except (ConnectionError, OSError, struct.error) as e:
        # struct.error: a request shorter than its command needs.
        conn.errors += 1
        _session_record(conn, "errors")
        activity(conn.peer, "connection error", type(e).__name__, str(e),
                 f"last_read={conn.last_read!r}")
    finally:
        conn.summary(final=True)
        conn.cleanup()
        try:
            sock.close()
        except OSError:
            pass
        activity(conn.peer, "disconnected")


# --------------------------------------------------------------------------------------------
# Server + Windows port-445 (LanmanServer) takeover
# --------------------------------------------------------------------------------------------
class SmbServer:
    session_stats = None  # launcher.session_stats.SessionStats with --session-summary

    def __init__(self, shares, read_only, smb_version=1, users=None, compression=None):
        self.shares = shares
        # (extensions, get_info, open_image) from load_compression(), or None:
        # off, and every handler behaves exactly as it did before the option.
        self.compression = compression
        self.read_only = read_only
        self.smb_version = int(smb_version)
        # Empty means the guest behaviour this server has always had: every
        # SESSION_SETUP accepted, no password read. That path is what consoles
        # are tested against, so configuring credentials must be the thing that
        # changes it -- never the default.
        self.users = {u.casefold(): p for u, p in (users or {}).items()}
        # SMB2/3 clients on this port (Neutrino's usmb2 offers SMB 3.0 only)
        # are served by the real SMB2/3 server over the same shares and users.
        self.smb2 = _smb2_server_for(shares, read_only, self.users) if self.smb_version == 1 else None


def _smb2_server_for(shares, read_only, users):
    """The SMB2/3 server for SMB2 connections that reach the SMBv1 port, or None
    where smb2_server is not beside this script (a stand-alone build): those
    connections are then closed, never answered with an empty share."""
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "smb2_server")
    if os.path.isdir(here) and here not in sys.path:
        sys.path.append(here)
    try:
        import smb2_wire
        from smb2_auth import Authenticator
        from smb2_paths import Share as Smb2Share
        from smb2_server import Smb2Server
    except ImportError:
        return None
    auth = Authenticator(users) if users else Authenticator.open()
    return Smb2Server({name: Smb2Share(name, sh.root, read_only=read_only) for name, sh in shares.items()},
                      auth, ceiling=smb2_wire.CEILING_SMB3, read_only=read_only)


# The kernel side of Windows file sharing, in the order it has to be paused:
# srvnet.sys owns the TCP 445 listener and stays loaded while srv2.sys or
# srv.sys run, even with LanmanServer stopped. Stop only, never disable.
_SMB_DRIVERS = ("srv", "srv2", "srvnet")
_TAKE_445_SERVICES = frozenset(("LanmanServer", "Browser") + _SMB_DRIVERS)


def _port_free(bind_addr, port):
    """True if a TCP bind on (bind_addr, port) succeeds right now -- the direct
    test for whether Windows has actually released a port, rather than trusting
    service states."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((bind_addr, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _take_445(bind_addr="0.0.0.0"):
    """Stop Windows' LanmanServer, and its kernel drivers if they still hold
    the port, so we can bind 445. Returns a restore() callable, or None if
    something would not stop.
    Reversible: we only Stop (never Disable), so a reboot self-heals even on a
    hard kill."""
    import subprocess

    # Resolve PowerShell by absolute path so a stray powershell.* on PATH or in
    # the current directory cannot be run instead (binary hijacking). Fall back
    # to the bare name only if the system executable is somehow missing.
    system_root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    powershell = os.path.join(system_root, "System32", "WindowsPowerShell",
                              "v1.0", "powershell.exe")
    if not os.path.isfile(powershell):
        powershell = "powershell"

    def ps(cmd):
        return subprocess.run([powershell, "-NoProfile", "-Command", cmd],
                              capture_output=True, text=True)

    def status(name):
        return ps("(Get-Service %s -ErrorAction SilentlyContinue).Status" % name).stdout.strip()

    def wait_stopped(name):
        # Trust the service's actual state, not the command's exit code: a
        # denied stop (run without admin) and a slow stop both show up here.
        deadline = time.time() + 10
        while status(name) != "Stopped":
            if time.time() >= deadline:
                return False
            time.sleep(0.25)
        return True

    def foreign_dependents(name):
        # Running services that depend on `name` and are not Windows file
        # sharing itself. Other people's software is never paused.
        out = ps("(Get-Service %s -ErrorAction SilentlyContinue).DependentServices"
                 " | Where-Object { $_.Status -eq 'Running' }"
                 " | ForEach-Object { $_.Name }" % name).stdout.split()
        return [n for n in out if n not in _TAKE_445_SERVICES]

    was = status("LanmanServer")
    browser = status("Browser")

    stopped_drivers = []  # in stop order; started again in reverse
    restored = []

    def start(name):
        # An interrupted stop may still be finishing, and Windows refuses a
        # start until it has: wait for it, then say so if the start fails.
        if status(name) == "StopPending":
            wait_stopped(name)
        ps("Start-Service %s -ErrorAction SilentlyContinue" % name)
        if status(name) != "Running":
            print("  [445] WARNING: %s did not start. In an admin PowerShell: "
                  "Start-Service %s" % (name, name))

    def restore():
        # Once only: the caller's cleanup and the interrupt path below may
        # both reach it.
        if restored:
            return
        restored.append(True)
        for name in reversed(stopped_drivers):
            print("  [445] restoring %s driver ..." % name)
            start(name)
        print("  [445] restoring LanmanServer ...")
        start("LanmanServer")
        if browser == "Running":
            ps("Start-Service Browser -ErrorAction SilentlyContinue")

    print("  [445] stopping LanmanServer (was: %s) ..." % (was or "?"))
    try:
        res = ps("Stop-Service -Name LanmanServer -Force -ErrorAction SilentlyContinue")
        if not wait_stopped("LanmanServer"):
            # Binding 445 while LanmanServer lives is hopeless, and nothing was
            # stopped, so there is nothing to restore.
            print("  [445] could not stop LanmanServer -- run as Administrator."
                  + (" stderr: " + res.stderr.strip() if res.stderr.strip() else ""))
            return None

        # Stopping LanmanServer alone leaves its kernel drivers loaded, and
        # srvnet.sys is the real owner of the 445 listener. Pause them too, in
        # dependency order, as the SMB2/3 server's takeover does. A driver that
        # other software depends on (Docker Desktop, for one) is left alone:
        # name what holds it, put file sharing back, and bail.
        if not _port_free(bind_addr, 445):
            print("  [445] port 445 is still bound by the SMB kernel drivers; "
                  "pausing them too (srv, srv2, srvnet) ...")
            for name in _SMB_DRIVERS:
                if status(name) != "Running":
                    continue
                pinned = foreign_dependents(name)
                if pinned:
                    print("  [445] %s is pinned by %s. Not pausing other software: "
                          "use --port N (e.g. 1111) instead of --take-445."
                          % (name, ", ".join(pinned)))
                    restore()
                    return None
                print("  [445] stopping %s driver ..." % name)
                stopped_drivers.append(name)  # a failed stop may still change state
                # No -Force: Windows must refuse rather than stop a dependent
                # that was not inspected.
                res = ps("Stop-Service -Name %s -ErrorAction SilentlyContinue" % name)
                if not wait_stopped(name):
                    print("  [445] could not stop the %s driver." % name
                          + (" stderr: " + res.stderr.strip() if res.stderr.strip() else ""))
                    restore()
                    return None
            # Release can lag the driver stop by a moment; _bind_listener retries.
    except BaseException:
        # Stopped (Stop button, Ctrl+C) while the service was going down: put
        # it back before leaving, or file sharing stays off until a reboot.
        restore()
        raise

    return restore


def _lan_ips():
    """All candidate IPv4 addresses, best-guess first. The address the PS2 must use is the one on
    the SAME subnet as the PS2 -- a VPN / WSL / Hyper-V adapter can outrank the real LAN on the
    default route, so we list them all instead of guessing a single (possibly wrong) one."""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


def _bind_listener(lsock, bind_addr, port, take_445, timeout=10.0, interval=0.25):
    """Bind lsock; return the bound port or None. Normal mode walks forward from
    the requested port and reports the real one; --take-445 must have exactly 445,
    so it retries the same port for a few seconds -- Windows' srvnet driver does
    not release 445 the moment LanmanServer reports Stopped."""
    if take_445:
        deadline = time.time() + timeout
        while True:
            try:
                lsock.bind((bind_addr, port))
                return port
            except OSError:
                if time.time() >= deadline:
                    return None
                time.sleep(interval)
    for cand in range(port, port + 12):
        try:
            lsock.bind((bind_addr, cand))
            return cand
        except OSError:
            continue
    return None


def main(argv=None):
    global VERBOSE
    ap = argparse.ArgumentParser(
        description="Minimal SMBv1 server for Open-PS2-Loader (guest auth, custom port).")
    ap.add_argument("--share", action="append", default=[], metavar="NAME=PATH",
                    help="a share, e.g. --share games=D:/PS2Games (repeatable)")
    ap.add_argument("--port", type=int, default=1111,
                    help="TCP port (default 1111; set OPL's SMB Port to match). "
                         "Avoid ports below 1033 -- Windows can reserve/block them.")
    ap.add_argument("--bind", default="0.0.0.0", help="bind address (default all interfaces)")
    ap.add_argument("--read-only", action="store_true",
                    help="serve the share read-only (no saves / no VMC writes); default is writable")
    ap.add_argument("--take-445", action="store_true",
                    help="bind the standard port 445 by pausing Windows LanmanServer (admin; reversible)")
    ap.add_argument("--user", action="append", metavar="NAME:PASSWORD",
                    help="require this account instead of accepting the "
                         "password-less guest logon; repeatable. SMBv1 sends "
                         "passwords in the clear -- see --help notes.")
    ap.add_argument("--smb-version", type=int, choices=[1, 2, 3], default=1,
                    help="SMB protocol version (1=SMBv1; 2 and 3 are INCOMPLETE "
                         "-- they negotiate and connect but serve no files)")
    ap.add_argument("--enable-compression", action="store_true",
                    help="serve CHD and CSO images as plain .iso files, decompressed as "
                         "the console reads them (read-only). Off by default. CHD needs "
                         "libchdr, which PS2 Servers releases bundle. ZSO is always served "
                         "as-is: OPL decodes it itself.")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--session-summary", action="store_true",
                    help="print one SESSION line per console when it goes quiet "
                         "for a minute or the server stops")
    args = ap.parse_args(argv)
    VERBOSE = args.verbose

    shares = {}
    for spec in args.share:
        if "=" not in spec:
            ap.error("--share must be NAME=PATH, got %r" % spec)
        name, path = spec.split("=", 1)
        if not os.path.isdir(path):
            ap.error("share path does not exist: %s" % path)
        shares[name] = Share(name, path)
    if not shares:
        ap.error("at least one --share NAME=PATH is required")

    # The SMB2/SMB3 handlers negotiate, authenticate and accept a tree connect,
    # then serve nothing: READ returns zero bytes, CREATE ignores the path it was
    # given, WRITE reports success without writing, and QUERY_DIRECTORY is absent
    # so the share cannot be listed. A client sees an empty folder and no error.
    # The flag stays because it is how the real implementation gets developed and
    # tested, but it must never look finished to whoever runs it.
    if args.smb_version != 1:
        print("WARNING: --smb-version %d is INCOMPLETE. The server will negotiate "
              "SMB%d and accept a connection, but it serves no files: reads return "
              "nothing and the share cannot be listed. Use --smb-version 1 to serve "
              "a console." % (args.smb_version, args.smb_version), file=sys.stderr)

    users = {}
    for spec in args.user or []:
        if ":" not in spec:
            ap.error("--user must be NAME:PASSWORD, got %r" % spec)
        name, password = spec.split(":", 1)
        if not name:
            ap.error("--user needs a name: %r" % spec)
        users[name] = password

    compression = None
    if args.enable_compression:
        compression, why = load_compression()
        if compression is None:
            # Keep serving plain files, but say plainly that images stay hidden.
            print("WARNING: --enable-compression: %s. CHD/CSO images will be listed "
                  "under their own names, not as .iso." % why, file=sys.stderr)
    server = SmbServer(shares, read_only=args.read_only,
                       smb_version=args.smb_version, users=users, compression=compression)
    if args.session_summary:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.isdir(os.path.join(root, "launcher")) and root not in sys.path:
            sys.path.append(root)
        from launcher.session_stats import SessionStats
        server.session_stats = SessionStats("smbv1")
    stats = getattr(server, "session_stats", None)

    # One cleanup owner from take-445 on: a stop request can land while the
    # service is stopping, during the bind retries or the banner, not only in
    # the accept loop. _take_445 restores by itself if it is interrupted.
    restore = None
    lsock = None
    try:
        port = args.port
        if args.take_445:
            port = 445
            restore = _take_445(args.bind)
            if restore is None:
                return 2
        elif port < 1 or port > 65535:
            print("ERROR: port %d is out of the valid range (1-65535)." % port, file=sys.stderr)
            return 2
        elif port < 1033:
            # Low ports overlap well-known/privileged ports and Windows reserved /
            # excluded port ranges, which frequently block the bind. (--take-445
            # deliberately uses 445 and is handled above.)
            print(" WARNING: port %d is below 1033. Windows can reserve or block low "
                  "ports; if the bind fails or OPL cannot connect, use a higher port "
                  "such as the default 1111." % port)

        # Bind; if the chosen port is taken/reserved, walk forward and report the real one.
        lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        bound = _bind_listener(lsock, args.bind, port, args.take_445)
        if bound is None:
            if args.take_445:
                print("ERROR: could not bind port 445 -- another process took it in "
                      "the meantime. Use --port N instead of --take-445.", file=sys.stderr)
            else:
                print("ERROR: could not bind a port near %d (try --port N)." % port, file=sys.stderr)
            return 2
        lsock.listen(8)

        ips = _lan_ips()
        print("=" * 64)
        print(" PS2 Servers SMBv1 server -- listening on %s:%d" % (args.bind, bound))
        if users:
            first = sorted(users)[0]
            creds = "User: %s   Password: %s" % (
                first, "(as configured)" if users[first] else "blank")
        else:
            creds = "User: guest   Password: blank"
        print(" In OPL set:  SMB Port: %d   |   %s" % (bound, creds))
        print("              Share: %s" % "  ".join(sorted(shares)))
        if len(ips) == 1:
            print("              PC IP Address: %s" % ips[0])
        else:
            print("              PC IP Address: use the one on the SAME network as your PS2")
            print("              (usually 192.168.x.x -- NOT a VPN/WSL address):")
            for ip in ips:
                print("                  %s" % ip)
        for name in shares:
            print("              Share: %s   ->   %s%s" % (name, shares[name].root,
                  "   (read-only)" if server.read_only else "   (writable)"))
        if server.compression:
            print(" (compressed images -- %s listed as .iso and decompressed on the fly, read-only)"
                  % "/".join(e.lstrip(".").upper() for e in server.compression[0]))
        if server.read_only:
            print(" (read-only -- OPL cannot save per-game settings or VMCs to this share)")
        else:
            print(" (writable -- OPL can save settings + VMC-on-SMB here; pass --read-only to lock it)")
        print(" If OPL says connect failed (error 300): use the LAN IP above (not a VPN/WSL one),")
        print(" and allow TCP %d through Windows Firewall (the launcher .bat does this for you)." % bound)
        print("=" * 64)

        # Wake up once a second so a stop request (Ctrl+C, or the launcher's Stop
        # on Windows) lands even while nobody connects, and the 445 restore below
        # runs. Accepted sockets are still blocking (Python resets them when the
        # default timeout is None).
        lsock.settimeout(1.0)
        next_expiry = time.monotonic() + 10.0
        while True:
            if stats is not None and time.monotonic() >= next_expiry:
                stats.expire()  # consoles quiet for a minute get their line
                next_expiry = time.monotonic() + 10.0
            try:
                csock, addr = lsock.accept()
            except socket.timeout:
                # Not `continue` here: on Python 3.12 a KeyboardInterrupt
                # delivered on a `continue` inside an except block escapes
                # the enclosing try, and the 445 restore never runs.
                csock = None
            if csock is None:
                continue
            csock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            enable_tcp_keepalive(csock)
            t = threading.Thread(target=serve_conn, args=(server, csock, addr), daemon=True)
            t.start()
    except KeyboardInterrupt:
        print("\nshutting down ...")
    finally:
        if lsock is not None:
            try:
                lsock.close()
            except OSError:
                pass
        if stats is not None:
            stats.stop()
        if restore:
            restore()
    return 0


if __name__ == "__main__":
    sys.exit(main())
