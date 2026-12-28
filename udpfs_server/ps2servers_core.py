#!/usr/bin/env python3
"""PS2 Servers Core UDPFS entry point.

This module keeps the established Python file, compression and UDPBD handlers,
while replacing the global Modulo switch with per-session negotiation. It is the
entry point used by the desktop launcher and by headless ``ps2servers serve``
workflows. The legacy udpfs_server.py entry point remains available for rollback.
"""

import argparse
import os
import select
import struct
import sys
import threading
import time

from udpfs_server import (
    BLOCK_DEVICE_HANDLE,
    DEFAULT_MAX_SESSIONS,
    DEFAULT_MAX_TRANSFER_BYTES,
    LIBCHDR_AVAILABLE,
    LZ4_AVAILABLE,
    MAX_SEND_RETRIES,
    MIN_MAX_TRANSFER_BYTES,
    SESSION_TIMEOUT,
    SESSION_TIMEOUT_MAX,
    SESSION_TIMEOUT_MIN,
    DiscHeader,
    Header,
    PacketType,
    Session,
    UDPRDMA_SVC_UDPFS,
    UDPFS_PORT,
    UdpfsBindError,
    UdpfsServer,
    _duration_arg,
    _env_bool,
    _env_float,
    _env_max_sessions,
    _env_max_transfer,
    _env_duration,
    _env_int,
    _parse_port,
    _port_arg,
    _send_with_retry,
    _widen_send_buffer,
    resolve_data_port,
    split_bind,
)

PROFILE_PENDING = "pending"
PROFILE_STANDARD = "standard"
PROFILE_MODULO = "modulo"
PROFILES = (PROFILE_PENDING, PROFILE_STANDARD, PROFILE_MODULO)
SOCKET_DATA = "data"
SOCKET_DISCOVERY = "discovery"
DEFAULT_FALLBACK_SECONDS = 0.25


def _startup_version():
    """Reuse launcher build identity without requiring it for direct Core runs."""
    try:
        from launcher.release_metadata import version_label
    except ModuleNotFoundError as exc:
        if exc.name not in ("launcher", "launcher.release_metadata"):
            raise
        return "version unavailable (use ps2servers.py serve udpfs for build identity)"
    return version_label()


def classify_profile(discovery_sequence: int, first_data_sequence: int) -> str:
    """Classify a peer from observable sequence behavior.

    The explicit nonzero-discovery check preserves the 4095 -> 0 Modulo case,
    which would otherwise be indistinguishable from a standard DATA sequence 0.
    """
    discovery_sequence &= 0xFFF
    first_data_sequence &= 0xFFF
    modulo_sequence = (discovery_sequence + 1) & 0xFFF
    if first_data_sequence == modulo_sequence and (
            first_data_sequence != 0 or discovery_sequence != 0):
        return PROFILE_MODULO
    if discovery_sequence == 0 and first_data_sequence == 0:
        return PROFILE_STANDARD
    if first_data_sequence == modulo_sequence:
        return PROFILE_MODULO
    return PROFILE_STANDARD


class AutoUdpfsServer(UdpfsServer):
    """Existing Python UDPFS implementation with per-session compatibility.

    This is the class the launcher actually runs: the registry in
    launcher/servers.py points at this file, not at udpfs_server.py. Six
    UdpfsServer methods are overridden below -- __init__, run, _sendto,
    _get_or_create_session, _handle_data and _handle_discovery -- so behaviour
    changes to any of those belong here. Editing only the udpfs_server.py copy
    produces code that never executes on the shipped path, which has already
    happened once.

    Both entry points share the base socket setup and file handlers.
    tests/test_server_override_contract.py pins the override set so adding a
    seventh is a deliberate, reviewed act.
    """

    def __init__(self, *args, protocol_mode: str = "auto",
                 fallback_interval: float = DEFAULT_FALLBACK_SECONDS, **kwargs):
        mode = (protocol_mode or "auto").strip().lower()
        if mode not in ("auto", PROFILE_STANDARD, PROFILE_MODULO):
            raise ValueError("protocol_mode must be auto, standard, or modulo")
        self.protocol_mode = mode
        self.fallback_interval = max(0.01, float(fallback_interval))
        if mode == PROFILE_MODULO:
            kwargs["single_port"] = True
            kwargs["modulo_compat"] = True
        else:
            kwargs["modulo_compat"] = False
        super().__init__(*args, **kwargs)

    def _init_compat(self, sess: Session) -> Session:
        if not hasattr(sess, "protocol_profile"):
            sess.protocol_profile = (
                self.protocol_mode if self.protocol_mode != "auto"
                else PROFILE_PENDING)
            sess.discovery_sequence = 0
            sess.response_socket = SOCKET_DATA
            sess.handshake_generation = 0
            sess.fallback_sent = False
            sess.first_data_seen = False
            # Defer any loader-handoff decision until payload DATA identifies
            # the old stream or the replacement's negotiated sequence.
            sess.pending_zero_discovery_at = 0.0
            sess.pending_discovery_sequence = None
            sess.compat_lock = threading.RLock()
        return sess

    def _reset_transport_state(self, sess, profile):
        """Reset UDPRDMA state while preserving peer-owned open file handles.

        Neutrino's UDPFS FILEID backend deliberately carries the server-side
        handle of the already-open game ISO across its loader transition. A hot
        same-endpoint handoff therefore needs fresh transport counters without
        tearing down ``sess.handles`` or rewinding ``next_handle``.
        The caller holds ``sess.compat_lock``.
        """
        sess.tx_seq_nr = 0
        sess.tx_seq_nr_acked = 0xFFF
        sess.rx_seq_nr_expected = 0
        sess.last_request_payload = None
        sess.tx_buffer = []
        sess.tx_start_seq = 0
        sess.last_bread_reply = None
        sess.write_handle = -1
        sess.write_is_block = False
        sess.write_sector_nr = 0
        sess.write_sector_count = 0
        sess.write_data = bytearray()
        sess.write_total_chunks = 0
        sess.write_received_chunks = 0
        sess.rx_streaming = False
        sess.protocol_profile = profile
        sess.response_socket = SOCKET_DATA
        sess.fallback_sent = False
        sess.first_data_seen = False
        sess.pending_zero_discovery_at = 0.0
        sess.pending_discovery_sequence = None

    def _reset_session_state(self, sess, profile):
        """Close peer-owned handles and fully reset a stale/replaced session.

        Handle zero is the shared UDPBD image owned by the server and is retained.
        The caller holds ``sess.compat_lock``.
        """
        for handle_id, file_handle in list(sess.handles.items()):
            if handle_id == BLOCK_DEVICE_HANDLE:
                continue
            try:
                file_handle.close()
            except Exception:
                pass
            sess.handles.pop(handle_id, None)
        sess.next_handle = 1
        self._reset_transport_state(sess, profile)

    def _get_or_create_session(self, addr):
        return self._init_compat(super()._get_or_create_session(addr))

    def _send_specific(self, sock, packet: bytes, addr):
        # The console learns the data port from INFORM's *UDP source port*.
        # Receiving DISCOVERY does not prove that the response was even sent.
        # Verbose logging here covers the actual packaged Core path, including
        # normal and fallback INFORMs, without logging every DATA packet.
        is_inform = len(packet) >= 2 and (packet[0] & 0xF) == PacketType.INFORM
        source_port = "unknown"
        if is_inform:
            try:
                source_port = sock.getsockname()[1]
            except (OSError, AttributeError, IndexError):
                pass
        try:
            _send_with_retry(sock, packet, addr, self.send_lock, self.tx_delay_s)
        except OSError as exc:
            if is_inform:
                self._print_event(
                    f"[{addr[0]}:{addr[1]}] INFORM sendto FAILED "
                    f"source-port={source_port}: {exc}")
            raise
        if is_inform and self.verbose:
            sequence = (int.from_bytes(packet[:2], "little") >> 4) & 0xFFF
            self._print_event(
                f"[{addr[0]}:{addr[1]}] INFORM sendto OK "
                f"source-port={source_port} seq={sequence} bytes={len(packet)} "
                "(OS accepted send; delivery is not confirmed)")

    def _sendto(self, packet: bytes, addr):
        """Send replies through the socket negotiated for this session."""
        sess = getattr(self._local, "session", None)
        if self.single_port or sess is None:
            sock = self.dsock
        elif getattr(sess, "response_socket", SOCKET_DATA) == SOCKET_DISCOVERY:
            sock = self.sock
        else:
            sock = self.dsock
        self._send_specific(sock, packet, addr)

    def _canonical_inform(self, addr):
        hdr = Header(packet_type=PacketType.INFORM, seq_nr=1)
        disc = DiscHeader(
            service_id=UDPRDMA_SVC_UDPFS,
            port=0)
        self._send_specific(self.dsock, hdr.pack() + disc.pack(), addr)

    def _compatibility_inform(self, sess):
        hdr = Header(packet_type=PacketType.INFORM, seq_nr=sess.tx_seq_nr)
        disc = DiscHeader(service_id=UDPRDMA_SVC_UDPFS, port=0)
        packet = hdr.pack() + disc.pack() + self._info_payload()
        self._send_specific(self.sock, packet, sess.addr)
        sess.tx_seq_nr_acked = sess.tx_seq_nr
        sess.tx_seq_nr = (sess.tx_seq_nr + 1) & 0xFFF
        sess.fallback_sent = True

    def _schedule_fallback(self, sess, generation: int):
        def send_later():
            time.sleep(self.fallback_interval)
            with self.sessions_lock:
                current = self.sessions.get(sess.addr)
            if current is not sess:
                return
            with sess.compat_lock:
                # A newer discovery resets the transport and advances the
                # handshake generation. Its own timer owns the fallback now;
                # an older timer must not inject an INFORM into this exchange.
                if (sess.handshake_generation != generation
                        or sess.protocol_profile != PROFILE_PENDING
                        or sess.first_data_seen
                        or sess.rx_streaming
                        or sess.fallback_sent):
                    return
                self._compatibility_inform(sess)

        threading.Thread(
            target=send_later,
            name=f"fallback-{sess.addr[0]}:{sess.addr[1]}-{generation}",
            daemon=True,
        ).start()

    def _handle_discovery(self, data: bytes, addr):
        if len(data) < 6:
            return
        # Before the service-ID guard below. Shared with the standalone server
        # rather than overridden, so the two editions cannot answer a status
        # query differently. See docs/ROUTER-STATUS.md.
        if self._maybe_answer_status(data, addr):
            return
        try:
            hdr = Header.unpack(data)
            disc = DiscHeader.unpack(data[2:6])
        except (struct.error, ValueError):
            return
        if disc.service_id != UDPRDMA_SVC_UDPFS:
            return

        with self.sessions_lock:
            existing = self.sessions.get(addr)
        self.stats["discovery"] += 1

        # First contact from a console is the most useful line this server can
        # print. It proves packets are arriving and names the address they came
        # from, which is what separates "the PS2 never reached us" -- wrong
        # subnet, firewall, wrong interface -- from "it reached us but the reply
        # went astray". Without it a misconfigured setup is silent on both ends
        # and there is nothing to debug from. Asked for by a tester who could not
        # tell those two cases apart.
        #
        # Only first contact is announced: both client families keep
        # broadcasting discovery for the life of a transfer, so logging every one
        # would bury the transfer log. --verbose shows them all.
        sess = self._get_or_create_session(addr)

        if existing is None:
            self._print_event(
                f"[{addr[0]}:{addr[1]}] DISCOVERY received -- console found this server")
        elif self.verbose:
            self._print_event(f"[{addr[0]}:{addr[1]}] DISCOVERY seq={hdr.seq_nr}")

        if self.protocol_mode == PROFILE_MODULO:
            with sess.compat_lock:
                now = time.monotonic()
                last = getattr(sess, '_last_disc', None)
                if (last is not None and last[0] == hdr.seq_nr and now - last[1] < 2.0):
                    # Duplicate discovery probe (broadcast + unicast) -- repeat previous INFORM without advancing tx_seq_nr
                    pkt = (Header(packet_type=PacketType.INFORM,
                                  seq_nr=(sess.tx_seq_nr - 1) & 0xFFF).pack()
                           + DiscHeader(service_id=UDPRDMA_SVC_UDPFS, port=0).pack()
                           + self._info_payload())
                    self._send_specific(self.sock, pkt, sess.addr)
                    return
                sess._last_disc = (hdr.seq_nr, now)
                sess.rx_seq_nr_expected = (hdr.seq_nr + 1) & 0xFFF
                sess.response_socket = SOCKET_DISCOVERY
                self._compatibility_inform(sess)
            return

        now = time.monotonic()
        quiet = now - getattr(sess, "last_activity", 0.0)
        with sess.compat_lock:
            if sess.rx_streaming:
                # Discovery alone never ends an active stream. Remember a
                # possible replacement sequence until payload DATA resolves it.
                if hdr.seq_nr == 0:
                    sess.pending_zero_discovery_at = now
                    sess.pending_discovery_sequence = None
                else:
                    sess.pending_discovery_sequence = hdr.seq_nr
                    sess.pending_zero_discovery_at = 0.0
                self._canonical_inform(addr)
                if self.verbose:
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] DISCOVERY seq={hdr.seq_nr} during active stream "
                        f"quiet={quiet:.2f}s -> preserve existing session"
                    )
                return

            initial_profile = (
                self.protocol_mode if self.protocol_mode != "auto"
                else PROFILE_PENDING)
            self._reset_session_state(sess, initial_profile)
            sess.discovery_sequence = hdr.seq_nr
            sess.handshake_generation += 1
            generation = sess.handshake_generation

            if self.protocol_mode == PROFILE_STANDARD:
                sess.rx_seq_nr_expected = 0
                self._canonical_inform(addr)
                return

            self._canonical_inform(addr)
            self._schedule_fallback(sess, generation)

    def _route_data_via(self, data: bytes, addr, ingress: str):
        if len(data) < 6:
            return
        try:
            hdr = Header.unpack(data)
            data_header = struct.unpack("<I", data[2:6])[0]
        except (struct.error, ValueError):
            return
        if hdr.packet_type != PacketType.DATA:
            return
        header_words = (data_header >> 14) & 0xF
        data_bytes = (data_header >> 18) & 0x3FFF
        payload_size = header_words * 4 + data_bytes
        if payload_size > len(data) - 6:
            return
        sess = self._get_or_create_session(addr)
        # Carried in the queued item, not in a side map keyed on id(data).
        # That map was correct only while the packet object stayed alive, and
        # any path that skipped its pop -- an early return in _handle_data --
        # left an entry that a later object could match by reusing the id, so a
        # reply would go out of the wrong socket. Control packets are queued too;
        # their sequence numbers must not decide the client's protocol profile.
        sess.queue.put((data, addr, ingress))

    def _is_pending_handoff_request(self, sess, seq_nr, payload):
        # Background probes can coincide with a lost ACK. A retry can carry
        # updated ACK fields, so compare the operation, not the wire header.
        # An identical request at the previous sequence is ambiguous. Re-ACK
        # it rather than applying a write twice or opening another handle.
        with sess.compat_lock:
            if not payload or seq_nr == sess.rx_seq_nr_expected:
                return False
            if (seq_nr == (sess.rx_seq_nr_expected - 1) & 0xFFF
                    and payload == sess.last_request_payload):
                return False
            pending = sess.pending_discovery_sequence
            return bool((sess.pending_zero_discovery_at and seq_nr in (0, 1))
                        or (pending is not None and seq_nr == (pending + 1) & 0xFFF))

    def _handle_data(self, data: bytes, addr):
        sess = self._local.session
        try:
            hdr = Header.unpack(data)
            data_header = struct.unpack("<I", data[2:6])[0]
        except (struct.error, ValueError):
            return
        header_words = (data_header >> 14) & 0xF
        data_bytes = (data_header >> 18) & 0x3FFF
        payload_size = header_words * 4 + data_bytes

        with sess.compat_lock:
            ingress = sess.ingress or SOCKET_DATA
            handoff = self._is_pending_handoff_request(sess, hdr.seq_nr, data[6:6 + payload_size])

            # Resolve a nonzero discovery only when payload DATA confirms the
            # replacement's next sequence. Old-sequence DATA keeps the stream.
            pending_discovery = getattr(sess, "pending_discovery_sequence", None)
            if pending_discovery is not None and payload_size > 0:
                if hdr.seq_nr == sess.rx_seq_nr_expected:
                    sess.pending_discovery_sequence = None
                elif handoff:
                    old_expected = sess.rx_seq_nr_expected
                    initial_profile = (
                        self.protocol_mode if self.protocol_mode != "auto"
                        else PROFILE_PENDING)
                    self._reset_transport_state(sess, initial_profile)
                    sess.discovery_sequence = pending_discovery
                    sess.handshake_generation += 1
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] nonzero discovery resolved to replacement "
                        f"session: old_expected={old_expected} first_data={hdr.seq_nr}")

            # Commit the deferred seq0-discovery decision only when real DATA
            # arrives. If it continues at the old expected sequence, the
            # discovery was background traffic and #185's live-stream
            # protection remains intact. If a fresh client instead begins at
            # sequence 0 (Standard) or 1 (Modulo), reset the old transport state
            # before the inherited sequence number can NACK the replacement
            # forever. This is the RiptOPL -> Neutrino handoff seen on hardware:
            # old expected=2213, DISCOVERY=0, first replacement DATA=1.
            pending_at = getattr(sess, "pending_zero_discovery_at", 0.0)
            if pending_at and payload_size > 0:
                if hdr.seq_nr == sess.rx_seq_nr_expected:
                    sess.pending_zero_discovery_at = 0.0
                    if self.verbose:
                        self._print_event(
                            f"[{addr[0]}:{addr[1]}] seq0 discovery resolved to existing "
                            f"stream at seq={hdr.seq_nr}")
                elif handoff:
                    old_expected = sess.rx_seq_nr_expected
                    initial_profile = (
                        self.protocol_mode if self.protocol_mode != "auto"
                        else PROFILE_PENDING)
                    # This is an in-place loader handoff, not a stale
                    # peer replacement. Neutrino's UDPFS FHI stores the
                    # server-side game handle before switching stages, so keep
                    # handles/next_handle alive while resetting only UDPRDMA.
                    self._reset_transport_state(sess, initial_profile)
                    sess.discovery_sequence = 0
                    sess.handshake_generation += 1
                    self._print_event(
                        f"[{addr[0]}:{addr[1]}] seq0 discovery resolved to replacement "
                        f"session: old_expected={old_expected} first_data={hdr.seq_nr}")

            if sess.protocol_profile == PROFILE_PENDING and payload_size > 0:
                profile = classify_profile(sess.discovery_sequence, hdr.seq_nr)
                sess.protocol_profile = profile
                sess.response_socket = ingress
                sess.first_data_seen = True
                if profile == PROFILE_MODULO:
                    sess.rx_seq_nr_expected = hdr.seq_nr
                    if not sess.fallback_sent:
                        self._compatibility_inform(sess)
                else:
                    sess.rx_seq_nr_expected = 0
                    # A delayed compatibility INFORM is irrelevant to a standard
                    # session and must not consume its server DATA sequence.
                    if sess.fallback_sent:
                        sess.tx_seq_nr = 0
                        sess.tx_seq_nr_acked = 0xFFF
                        sess.tx_buffer = []
                        sess.fallback_sent = False
                self._print_event(
                    f"[{addr[0]}:{addr[1]}] protocol={profile} "
                    f"response_socket={sess.response_socket}")
            elif not sess.rx_streaming:
                # Strict modes still accept traffic through either local socket.
                # The strict selection controls sequence interpretation only.
                sess.response_socket = ingress
                if sess.protocol_profile == PROFILE_MODULO:
                    sess.rx_seq_nr_expected = hdr.seq_nr
        return super()._handle_data(data, addr)

    def run(self):
        """Receive DISCOVERY or DATA through either relevant local socket."""
        print("PS2 Servers Core — UDPFS")
        print(f"  Build: {_startup_version()}")
        if self.root_dir:
            print(f"  Root: {self.root_dir}")
        if self.bd_fh is not None:
            print(f"  Block device: handle={BLOCK_DEVICE_HANDLE}, "
                  f"sectors={self.bd_sector_count:,}, sector_size={self.bd_sector_size}")
        print(f"  Protocol mode: {self.protocol_mode}")
        print(f"  Discovery bind: {self.sock.getsockname()[0]}:{self.sock.getsockname()[1]}")
        print(f"  Data bind: {self.dsock.getsockname()[0]}:{self.dsock.getsockname()[1]}")
        print(f"  Mode: {'read-only' if self.read_only else 'read-write'}")
        print(f"  Idle timeout: {self.session_timeout:g}s (expiry closes open files)")
        print(f"  Verbose: {'enabled' if self.verbose else 'disabled'}")
        print("  Listening...\n", flush=True)
        while not self._shutdown:
            try:
                sockets = [self.sock] if self.single_port else [self.sock, self.dsock]
                ready, _, _ = select.select(sockets, [], [], 1.0)
                for source in ready:
                    try:
                        data, addr = source.recvfrom(4096)
                    except OSError:
                        continue
                    try:
                        packet_type = Header.unpack(data).packet_type if len(data) >= 2 else -1
                    except (struct.error, ValueError):
                        continue
                    try:
                        if packet_type == PacketType.DISCOVERY:
                            self._handle_discovery(data, addr)
                        elif packet_type == PacketType.DATA:
                            ingress = (
                                SOCKET_DISCOVERY if source is self.sock
                                else SOCKET_DATA)
                            self._route_data_via(data, addr, ingress)
                    except OSError as exc:
                        # One datagram's send error must not stop the server.
                        print(f"[{addr[0]}:{addr[1]}] packet dropped: {exc}", flush=True)
                self._sweep_idle_sessions()
                self._emit_metrics()
            except KeyboardInterrupt:
                print("\nShutting down...")
                self._shutdown_all_sessions()
                self._cleanup()
                self._print_stats()
                break


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PS2 Servers Core UDPFS server",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--block-device", "-b", default=os.environ.get("BDPATH"))
    parser.add_argument("--root-dir", "-d", default=os.environ.get("FSROOT"))
    parser.add_argument("--port", "-p", type=lambda x: int(x, 0),
                        default=_env_int("PORT", UDPFS_PORT))
    parser.add_argument("--bind", "-i", default=os.environ.get("BIND", ""),
                        metavar="IP[:PORT]")
    parser.add_argument("--sector-size", "-s", type=int,
                        default=_env_int("SECTOR_SIZE", 512))
    parser.add_argument("--read-only", "-r", action="store_true",
                        default=_env_bool("RO"))
    parser.add_argument("--verbose", "-v", action="store_true",
                        default=_env_bool("VERBOSE"))
    compression = parser.add_mutually_exclusive_group()
    compression.add_argument("--enable-compression", "-c", action="store_true")
    compression.add_argument("--no-compression", action="store_true")
    parser.add_argument("--compression-cache-size", type=int,
                        default=_env_int("COMPRESSION_CACHE_SIZE", 32))
    parser.add_argument("--data-port", type=_port_arg("--data-port"), default=None)
    parser.add_argument("--single-port", action="store_true",
                        default=_env_bool("SINGLE_PORT"))
    parser.add_argument(
        "--protocol-mode", choices=("auto", "standard", "modulo"),
        default=os.environ.get("PROTOCOL_MODE", "auto").lower(),
        help="Per-session compatibility policy (default: auto; env: PROTOCOL_MODE)")
    parser.add_argument(
        "--modulo-mode", action="store_true", default=_env_bool("MODULO_MODE"),
        help="Deprecated alias for --protocol-mode modulo")
    parser.add_argument("--compat-fallback", type=_duration_arg("--compat-fallback"),
                        default=_env_duration("COMPAT_FALLBACK", DEFAULT_FALLBACK_SECONDS))
    parser.add_argument("--peer-timeout", type=_duration_arg("--peer-timeout"),
                        default=_env_duration("PEER_TIMEOUT", SESSION_TIMEOUT))
    parser.add_argument("--metrics", action="store_true", default=_env_bool("METRICS"))
    parser.add_argument("--session-summary", action="store_true",
                        default=_env_bool("SESSION_SUMMARY"),
                        help="print one SESSION line per console when it goes quiet "
                             "for a minute or the server stops")
    parser.add_argument("--metrics-period", type=_duration_arg("--metrics-period"),
                        default=_env_duration("METRICS_PERIOD", 60.0))
    parser.add_argument("--tx-delay-ms", type=float,
                        default=_env_float("TX_DELAY_MS", 0.0),
                        help="Optional delay between UDP transmissions in milliseconds "
                             "(env: TX_DELAY_MS)")
    parser.add_argument("--max-transfer-bytes", type=int,
                        default=_env_max_transfer(),
                        help="Ceiling on one READ, one BREAD and one assembled "
                             f"write (default {DEFAULT_MAX_TRANSFER_BYTES}, floor "
                             f"{MIN_MAX_TRANSFER_BYTES}; env: MAX_TRANSFER_BYTES)")
    parser.add_argument("--max-sessions", type=int, default=_env_max_sessions(),
                        help="Maximum concurrent peers; past this the least "
                             "recently active is dropped (default "
                             f"{DEFAULT_MAX_SESSIONS}; env: MAX_SESSIONS)")
    return parser


def _attach_session_stats(server, args):
    if not args.session_summary:
        return
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.isdir(os.path.join(root, "launcher")) and root not in sys.path:
        sys.path.append(root)
    from launcher.session_stats import SessionStats
    server.session_stats = SessionStats("udpfs")


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.modulo_mode:
        if args.protocol_mode not in ("auto", "modulo"):
            parser.error("--modulo-mode conflicts with --protocol-mode")
        print("Warning: --modulo-mode is deprecated; use --protocol-mode modulo.",
              file=sys.stderr)
        args.protocol_mode = "modulo"

    enable_compression = True
    if os.environ.get("ENABLE_COMPRESSION") is not None:
        enable_compression = _env_bool("ENABLE_COMPRESSION", True)
    if _env_bool("NO_COMPRESSION"):
        enable_compression = False
    if args.enable_compression:
        enable_compression = True
    if args.no_compression:
        enable_compression = False

    try:
        bind_ip, bind_port = split_bind(args.bind)
        data_port = resolve_data_port(
            args.data_port, bind_port, os.environ.get("DATA_PORT"))
    except ValueError as exc:
        parser.error(str(exc))

    if not args.block_device and not args.root_dir:
        parser.error("At least one of --block-device or --root-dir is required")
    if args.root_dir and not os.path.isdir(args.root_dir):
        parser.error(f"root directory does not exist: {args.root_dir}")
    if args.block_device and not os.path.exists(args.block_device):
        parser.error(f"block device does not exist: {args.block_device}")
    if not SESSION_TIMEOUT_MIN <= args.peer_timeout <= SESSION_TIMEOUT_MAX:
        parser.error(
            f"--peer-timeout must be {SESSION_TIMEOUT_MIN:g}-{SESSION_TIMEOUT_MAX:g}s")
    if args.compat_fallback <= 0 or args.compat_fallback > 5:
        parser.error("--compat-fallback must be greater than 0 and at most 5s")
    try:
        _parse_port(args.port)
    except (TypeError, ValueError) as exc:
        parser.error(f"invalid --port: {exc}")

    if enable_compression and not LZ4_AVAILABLE:
        print("Warning: lz4 is unavailable; ZSO files stay unadvertised.")
    if enable_compression and not LIBCHDR_AVAILABLE:
        print("Warning: libchdr is unavailable; CHD files stay unadvertised.")

    options = dict(
        root_dir=args.root_dir,
        block_device=args.block_device,
        port=args.port,
        bind_ip=bind_ip,
        sector_size=args.sector_size,
        read_only=args.read_only,
        verbose=args.verbose,
        enable_compression=enable_compression,
        compression_cache_size=args.compression_cache_size,
        peer_timeout=args.peer_timeout,
        metrics=args.metrics,
        metrics_period=args.metrics_period,
        data_port=data_port,
        tx_delay_ms=args.tx_delay_ms,
        max_transfer_bytes=args.max_transfer_bytes,
        max_sessions=args.max_sessions,
    )
    try:
        if args.protocol_mode == PROFILE_MODULO:
            server = UdpfsServer(**options, single_port=True, modulo_compat=True)
        else:
            server = AutoUdpfsServer(
                **options, single_port=args.single_port, protocol_mode=args.protocol_mode,
                fallback_interval=args.compat_fallback)
    except UdpfsBindError as exc:
        raise SystemExit(str(exc)) from None
    _attach_session_stats(server, args)
    server.run()


if __name__ == "__main__":
    main()
