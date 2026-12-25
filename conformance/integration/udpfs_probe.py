#!/usr/bin/env python3
"""Socket-level UDPFS probe for Python Core or PS2 Servers Edge.

It opens one standards-compatible client and three Modulo-shaped clients at the
same time, including resumed and 4095 -> 0 sequence cases. Every client verifies
the handshake source port, opens a caller-provided file, reads it, acknowledges
server replies, and compares returned bytes with the source file. The optional
boot-read probe also reconnects with the open FILEID and follows Neutrino's
ACK cadence.
"""
import argparse
import socket
import struct
import threading
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

DISCOVERY, INFORM, DATA = 0, 1, 2
SERVICE = 0xF5F5
OPEN_REQ, OPEN_REPLY = 0x10, 0x11
CLOSE_REQ, CLOSE_REPLY = 0x12, 0x13
READ_REQ, RESULT_REPLY = 0x14, 0x26
DREAD_REQ, DREAD_REPLY, STAT_REQ, STAT_REPLY = 0x1C, 0x1D, 0x1E, 0x1F
BREAD_REQ = 0x28
ACK, FIN, MASK = 1, 2, 0xFFF
READ_CHUNK = 1024  # Keep every READ reply within one UDPFS DATA packet.
SECTOR_SIZE = 512
BOOT_SECTORS = 32
BOOT_ACK_INTERVAL = 6


def header(kind, seq):
    return struct.pack("<H", (kind & 0xF) | ((seq & MASK) << 4))


def discovery(seq):
    return header(DISCOVERY, seq) + struct.pack("<HH", SERVICE, 0)


def data_packet(seq, payload, ack_sequence=None):
    padded = payload + b"\0" * ((-len(payload)) & 3)
    data_header = ((FIN & 3) << 12) | ((len(padded) & 0x3FFF) << 18)
    if ack_sequence is not None:
        data_header |= (ack_sequence & MASK) | (ACK << 12)
    return header(DATA, seq) + struct.pack("<I", data_header) + padded


def ack_packet(server_seq):
    return header(DATA, 0) + struct.pack("<I", (server_seq & MASK) | (ACK << 12))


def parse_header(packet):
    value, = struct.unpack_from("<H", packet)
    return value & 0xF, (value >> 4) & MASK


def parse_data(packet):
    kind, seq = parse_header(packet)
    if kind != DATA or len(packet) < 6:
        raise ValueError("not a complete DATA packet")
    value, = struct.unpack_from("<I", packet, 2)
    flags = (value >> 12) & 3
    header_words = (value >> 14) & 0xF
    data_bytes = (value >> 18) & 0x3FFF
    length = header_words * 4 + data_bytes
    if length > len(packet) - 6:
        raise ValueError("DATA lengths exceed datagram")
    return seq, flags, packet[6:6 + length]


def receive_until(sock, predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        sock.settimeout(max(0.01, end - time.monotonic()))
        packet, addr = sock.recvfrom(65535)
        if predicate(packet, addr):
            return packet, addr
    raise TimeoutError("expected packet not received")


def receive_response(sock, opcode, expected_seq):
    def matches(packet, _addr):
        if len(packet) < 6 or parse_header(packet)[0] != DATA:
            return False
        seq, _flags, payload = parse_data(packet)
        return seq == expected_seq and bool(payload) and payload[0] == opcode

    packet, addr = receive_until(sock, matches)
    _, _, payload = parse_data(packet)
    return payload, addr


def discover(sock, host, port, sequence, modulo):
    def inform(packet, _addr):
        return len(packet) >= 6 and parse_header(packet)[0] == INFORM

    for attempt in range(3):
        sock.sendto(discovery(sequence), (host, port))
        try:
            canonical, canonical_addr = receive_until(sock, inform)
            _, canonical_seq = parse_header(canonical)
            if canonical_seq != 1:
                raise AssertionError(f"canonical INFORM seq={canonical_seq}, expected 1")
            service, advertised_port = struct.unpack_from("<HH", canonical, 2)
            if service != SERVICE:
                raise AssertionError("canonical INFORM used an invalid service")
            # Core may advertise port=0. RiptOPL uses the UDP source port.
            if advertised_port not in (0, canonical_addr[1]):
                raise AssertionError("INFORM port conflicts with UDP source port")
            if modulo:
                _, target = receive_until(sock, lambda p, a: inform(p, a) and a[1] == port)
                return target
            return host, canonical_addr[1]
        except TimeoutError:
            if attempt == 2:
                raise TimeoutError(f"no complete INFORM handshake after {attempt + 1} discoveries")


def check_listing(request, path, expected_size):
    entry = PurePosixPath(path)
    directory = str(entry.parent).encode("utf-8") + b"\0"
    payload = request(struct.pack("<BBHI", OPEN_REQ, 1, 1, 0) + directory, OPEN_REPLY)
    handle, = struct.unpack_from("<i", payload, 4)
    if handle <= 0:
        raise AssertionError(f"directory OPEN returned {handle}")
    for _ in range(256):
        payload = request(struct.pack("<B3xi", DREAD_REQ, handle), DREAD_REPLY)
        result, = struct.unpack_from("<i", payload, 4)
        if result <= 0:
            raise AssertionError(f"{path} missing from directory listing (DREAD returned {result})")
        name_len, = struct.unpack_from("<H", payload, 2)
        if payload[48:48 + name_len] == entry.name.encode("utf-8"):
            size, = struct.unpack_from("<Q", payload, 16)
            if size != expected_size:
                raise AssertionError(f"DREAD returned {size} bytes for {path}, expected {expected_size}")
            request(struct.pack("<B3xi", CLOSE_REQ, handle), CLOSE_REPLY)
            return
    raise AssertionError(f"{path} missing from the first 256 directory entries")


def run_client(sock, host, port, path, expected, discovery_seq, first_seq, modulo, read_only, listed):
    target = discover(sock, host, port, discovery_seq, modulo)
    client_seq = first_seq
    # Only Modulo's compatibility INFORM consumes a server sequence.
    server_seq = 1 if modulo else 0

    def request(message, reply):
        nonlocal client_seq, server_seq
        sock.sendto(data_packet(client_seq, message), target)
        try:
            payload, response_addr = receive_response(sock, reply, server_seq)
        except TimeoutError as exc:
            raise TimeoutError(f"no reply {reply:#x} at server sequence {server_seq} "
                               f"to opcode {message[0]:#x}, client sequence {client_seq}") from exc
        if response_addr[1] != target[1]:
            raise AssertionError(f"reply {reply:#x} used the wrong local response socket")
        sock.sendto(ack_packet(server_seq), response_addr)
        client_seq = (client_seq + 1) & MASK
        server_seq = (server_seq + 1) & MASK
        return payload

    name = path.encode("utf-8") + b"\0"
    if listed:
        check_listing(request, path, len(expected))
        payload = request(struct.pack("<B3x", STAT_REQ) + name, STAT_REPLY)
        result, = struct.unpack_from("<i", payload, 4)
        size, = struct.unpack_from("<Q", payload, 16)
        if result != 0 or size != len(expected):
            raise AssertionError(f"GETSTAT returned {result}, size {size}, expected {len(expected)} bytes")
    payload = request(struct.pack("<BBHI", OPEN_REQ, 0, 1, 0) + name, OPEN_REPLY)
    handle, = struct.unpack_from("<i", payload, 4)
    size, = struct.unpack_from("<Q", payload, 12)
    if handle <= 0 or size != len(expected):
        raise AssertionError(f"OPEN got handle {handle}, size {size}, expected {len(expected)} bytes")

    # The final request probes EOF, including when the length is a multiple
    # of READ_CHUNK. A padded last CHD hunk must never leak onto the wire.
    for offset in range(0, len(expected) + READ_CHUNK, READ_CHUNK):
        chunk = expected[offset:offset + READ_CHUNK]
        payload = request(struct.pack("<B3xiI", READ_REQ, handle, READ_CHUNK), RESULT_REPLY)
        result, = struct.unpack_from("<i", payload, 4)
        if result != len(chunk) or payload[8:8 + max(0, result)] != chunk:
            raise AssertionError(f"READ mismatch at byte {offset}: result={result}, expected {len(chunk)} matching bytes")

    payload = request(struct.pack("<B3xi", CLOSE_REQ, handle), CLOSE_REPLY)
    result, = struct.unpack_from("<i", payload, 4)
    if result != 0:
        raise AssertionError(f"CLOSE returned {result}")
    if read_only:
        payload = request(struct.pack("<BBHI", OPEN_REQ, 0, 3, 0) + name, OPEN_REPLY)
        result, = struct.unpack_from("<i", payload, 4)
        if result != -13:  # EACCES
            raise AssertionError(f"write OPEN returned {result}, expected EACCES")


def check_boot_reads(sock, host, port, path, expected):
    """Replay a loader handoff and sector reads with six-packet cumulative ACKs."""
    reads = 16
    length = BOOT_SECTORS * SECTOR_SIZE
    if len(expected) < length:
        raise ValueError("boot-read fixture must contain at least 16 KiB")

    target = discover(sock, host, port, 0, False)
    name = path.encode("utf-8") + b"\0"
    sock.sendto(data_packet(0, struct.pack("<BBHI", OPEN_REQ, 0, 1, 0) + name,
                            MASK), target)
    payload, origin = receive_response(sock, OPEN_REPLY, 0)
    handle, = struct.unpack_from("<i", payload, 4)
    size, = struct.unpack_from("<Q", payload, 12)
    if handle <= 0 or size != len(expected) or origin[1] != target[1]:
        raise AssertionError(f"boot OPEN handle/size mismatch: {handle}/{size}")
    sock.sendto(ack_packet(0), origin)

    # The game loader re-discovers on the same socket and uses the FILEID
    # opened by the launcher, with both transport sequences reset.
    target = discover(sock, host, port, 0, False)
    server_seq = 0

    def next_packet(packet, addr):
        if len(packet) < 6 or addr[1] != target[1] or parse_header(packet)[0] != DATA:
            return False
        seq, _, payload = parse_data(packet)
        # Retransmissions and ACK-only packets share the deadline for this sequence.
        return seq == server_seq and bool(payload)

    last_start = len(expected) // SECTOR_SIZE - BOOT_SECTORS
    for client_seq in range(reads):
        start = last_start * client_seq // (reads - 1)
        message = struct.pack("<BBHiII", BREAD_REQ, 0, BOOT_SECTORS,
                              handle, start, 0)
        sock.sendto(data_packet(client_seq, message, (server_seq - 1) & MASK), target)
        received = bytearray()
        packets = 0
        while True:
            try:
                packet, origin = receive_until(sock, next_packet)
            except TimeoutError as exc:
                raise TimeoutError(f"BREAD stalled after {packets} packets: "
                                   f"expected sequence {server_seq}") from exc
            seq, flags, payload = parse_data(packet)
            server_seq = (server_seq + 1) & MASK
            if packets == 0:
                opcode, result = struct.unpack_from("<B3xi", payload)
                if opcode != RESULT_REPLY or result != length:
                    raise AssertionError(f"BREAD returned {result}, expected {length}")
                payload = payload[8:]
            received.extend(payload)
            packets += 1
            if packets % BOOT_ACK_INTERVAL == 0 or flags & FIN:
                sock.sendto(ack_packet(seq), origin)
            if flags & FIN:
                break
        # Each read must cross the eight-packet server window.
        offset = start * SECTOR_SIZE
        if packets <= 8 or received != expected[offset:offset + length]:
            raise AssertionError(f"BREAD mismatch at sector {start}: "
                                 f"{len(received)} bytes in {packets} packets")

    message = struct.pack("<B3xi", CLOSE_REQ, handle)
    sock.sendto(data_packet(reads, message, (server_seq - 1) & MASK), target)
    payload, origin = receive_response(sock, CLOSE_REPLY, server_seq)
    result, = struct.unpack_from("<i", payload, 4)
    if result != 0 or origin[1] != target[1]:
        raise AssertionError(f"boot CLOSE returned {result}, sequence {server_seq}")
    sock.sendto(ack_packet(server_seq), origin)
    print(f"UDPFS boot reads: {path}, {reads} matching 16 KiB reads after FILEID handoff")


def bind_client(sockets):
    # Retain each endpoint for the full suite. Closing a UDP socket allows
    # another fresh client to inherit its port while the server still knows
    # the previous stream on that endpoint.
    sock = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
    sock.bind(("0.0.0.0", 0))
    return sock


def check_fixture(sockets, host, port, path, expected, *, read_only=False,
                  listed=False, boot_read=False):
    if not expected:
        raise SystemExit("fixture must contain at least one byte")
    if len(expected) > 4 << 20:
        raise SystemExit("fixture must be at most 4 MiB")

    cases = [(0, 0, False), (0, 1, True), (7, 8, True), (4095, 0, True)]
    failures = []
    threads = []
    lock = threading.Lock()
    for dseq, fseq, modulo in cases:
        sock = bind_client(sockets)

        def work(client=sock, d=dseq, f=fseq, m=modulo):
            try:
                run_client(client, host, port, path, expected, d, f, m,
                           read_only, listed)
            except Exception as exc:
                with lock:
                    failures.append((d, f, str(exc)))
        thread = threading.Thread(target=work)
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()
    if failures:
        raise SystemExit("conformance failures: " + repr(failures))
    print(f"UDPFS Standard and Modulo: {path}, {len(expected)} matching bytes and EOF")
    if boot_read:
        check_boot_reads(bind_client(sockets), host, port, path, expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0xF5F6)
    parser.add_argument("--root", required=True, help="same filesystem root used by the server")
    parser.add_argument("--path", required=True, help="client-relative fixture path")
    parser.add_argument("--expected-file", type=Path, help="reference bytes for a virtual file")
    parser.add_argument("--expect-read-only", action="store_true", help="check that write OPEN returns EACCES")
    parser.add_argument("--expect-listed", action="store_true", help="check directory listing and GETSTAT sizes")
    parser.add_argument("--boot-read", action="store_true", help="check 16 KiB BREADs with Neutrino's ACK cadence")
    args = parser.parse_args()

    source = args.expected_file or Path(args.root).resolve() / args.path
    with ExitStack() as sockets:
        check_fixture(sockets, args.host, args.port, args.path, source.read_bytes(),
                      read_only=args.expect_read_only, listed=args.expect_listed,
                      boot_read=args.boot_read)


if __name__ == "__main__":
    main()
