"""Regression tests for UDPFS single-packet reply reliability and multi-chunk writes."""

import collections
import errno
import io
import os
import pathlib
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "udpfs_server"))
import ps2servers_core as core
import udpfs_server as srv

ADDR = ("192.168.0.123", 62966)


def _data_packet(seq_nr, ack, payload=b"", flags=srv.DataFlags.ACK | srv.DataFlags.FIN,
                 hdr_word_count=0):
    data_bytes = len(payload) - hdr_word_count * 4
    hdr = srv.Header(packet_type=srv.PacketType.DATA, seq_nr=seq_nr)
    body = srv.DataHeader(
        seq_nr_ack=ack,
        flags=flags,
        hdr_word_count=hdr_word_count,
        data_byte_count=data_bytes,
    )
    return hdr.pack() + body.pack() + payload


def _ack_packet(seq_nr, ack):
    return _data_packet(seq_nr, ack, payload=b"", flags=srv.DataFlags.ACK)


def _make_server(cls=srv.UdpfsServer, verbose=True):
    server = object.__new__(cls)
    server._local = threading.local()
    server.verbose = verbose
    server.read_only = False
    server.max_transfer_bytes = srv.DEFAULT_MAX_TRANSFER_BYTES
    server.bd_sector_size = 512
    server.bd_fh = None
    server.stats = collections.Counter()
    server.protocol_mode = "auto"
    server.server_name = "test"
    server.share_names = []
    server.sock = None
    server.dsock = None
    server._send_specific = lambda sock, pkt, addr: server._sendto(pkt, addr)
    server.single_port = False
    server._shutdown = False
    server._print_event = lambda msg: None
    server._update_status = lambda: None
    server._session_record = lambda *args, **kwargs: None
    server._session_touch = lambda *args, **kwargs: None
    sess = srv.Session(server, ADDR)
    if cls is core.AutoUdpfsServer:
        server._init_compat(sess)
        sess.protocol_profile = core.PROFILE_STANDARD
        sess.rx_streaming = True
        sess.ingress = core.SOCKET_DATA
    server._local.session = sess
    return server, sess


def _is_standalone_ack(packet):
    dh = srv.DataHeader.unpack(packet[2:6])
    return (dh.flags & srv.DataFlags.ACK) and dh.hdr_word_count == 0 and dh.data_byte_count == 0


def _packet_payload(packet):
    dh = srv.DataHeader.unpack(packet[2:6])
    size = dh.hdr_word_count * 4 + dh.data_byte_count
    return packet[6:6 + size]


class _FailingWriteFile:
    def writable(self):
        return True

    def seek(self, offset):
        return offset

    def write(self, data):
        raise OSError(None, "synthetic errno-less failure")

    def flush(self):
        pass


class UdpfsWriteReliabilityTests(unittest.TestCase):
    def test_rediscovery_after_confirmed_getstat_replies_to_identical_restart(self):
        server, sess = _make_server(cls=core.AutoUdpfsServer)
        request = struct.pack("<Bxxx", srv.MsgType.GETSTAT_REQ) + b"game.iso\0"
        replies = []

        def send(packet, addr):
            if _packet_payload(packet):
                seq = srv.Header.unpack(packet).seq_nr
                replies.append((seq, _packet_payload(packet)))
                sess.queue.put((_ack_packet(seq + 1, seq), ADDR, "data"))

        server._sendto = send
        with tempfile.TemporaryDirectory() as root:
            server.root_dir = os.path.realpath(root)
            path = pathlib.Path(root) / "game.iso"
            path.write_bytes(b"first")
            server._handle_data(_data_packet(0, 0xFFF, request), ADDR)
            self.assertEqual(sess.tx_seq_nr_acked, 0)
            self.assertFalse(sess.tx_buffer)
            # A new loader probes the same path at sequence zero on the same port.
            sess.pending_zero_discovery_at = time.monotonic()
            path.write_bytes(b"second")
            server._handle_data(_data_packet(0, 0xFFF, request), ADDR)
            self.assertEqual([seq for seq, _ in replies], [0, 0])
            server._handle_data(_data_packet(1, 0, request), ADDR)
            self.assertEqual([seq for seq, _ in replies], [0, 0, 1])
            for (_, payload), size in zip(replies, (5, 6, 6)):
                self.assertEqual(payload[0], srv.MsgType.GETSTAT_REPLY)
                self.assertEqual(struct.unpack_from("<i", payload, 4)[0], 0)
                self.assertEqual(struct.unpack_from("<I", payload, 16)[0], size)

    def test_a_read_repeated_after_a_reconnect_starts_over(self):
        # Neutrino that loses the link in its first read reconnects and asks for
        # the same sectors at sequence zero again. It has dropped what it got.
        server, sess = _make_server(cls=core.AutoUdpfsServer)
        data = os.urandom(32 * 512)
        sess.handles[5] = srv.FileHandle(io.BytesIO(data), is_dir=False)
        request = _data_packet(0, 0xFFF, struct.pack("<BBHiII", srv.MsgType.BREAD_REQ, 0, 32, 5, 0, 0))
        got = []

        def send(packet, addr):
            seq = srv.Header.unpack(packet).seq_nr
            if _packet_payload(packet) and seq == len(got) < alive:
                got.append(_packet_payload(packet))
                sess.queue.put((_ack_packet(1, seq), ADDR, "data"))

        server._sendto = send
        with mock.patch.object(srv, "MAX_WINDOW_RETRIES", 1), mock.patch.object(srv, "WINDOW_ACK_TIMEOUT", 0.01):
            alive = 6
            server._handle_data(request, ADDR)
            self.assertEqual(len(got), 6)
            alive = 99
            got.clear()
            sess.pending_zero_discovery_at = time.monotonic()
            server._handle_data(request, ADDR)
            self.assertEqual(b"".join(got)[8:], data)
            # Without a discovery the same packet is a retry: its ACK got lost.
            got.clear()
            server._handle_data(request, ADDR)
            self.assertFalse(got)

    def test_only_harmless_requests_run_twice_and_only_after_a_rediscovery(self):
        server, sess = _make_server(cls=core.AutoUdpfsServer)
        sess.rx_seq_nr_expected = 1
        ops = srv.MsgType
        for op, again in ((ops.OPEN_REQ, True), (ops.GETSTAT_REQ, True), (ops.BREAD_REQ, True),
                          (ops.READ_REQ, False), (ops.WRITE_REQ, False)):
            with self.subTest(op=op):
                request = sess.last_request_payload = bytes([op])
                sess.pending_zero_discovery_at = 0.0
                self.assertFalse(server._is_pending_handoff_request(sess, 0, request))
                sess.pending_zero_discovery_at = time.monotonic()
                self.assertEqual(server._is_pending_handoff_request(sess, 0, request), again)

    def test_discovery_and_identical_write_retry_do_not_replay_file_io(self):
        for sequence in (0, 8):
            with self.subTest(sequence=sequence):
                server, sess = _make_server(cls=core.AutoUdpfsServer)
                sess.rx_seq_nr_expected = sequence
                backing = io.BytesIO()
                sess.handles[5] = srv.FileHandle(backing, is_dir=False)
                msg = (struct.pack("<BBBBiI", srv.MsgType.WRITE_REQ, 0, 0, 0, 5, 4)
                       + struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 0, 4, 1)
                       + b"data")
                retry = _data_packet(sequence, 0xFFF, msg, flags=srv.DataFlags.FIN)
                sent = []

                def send(packet, addr):
                    sent.append(packet)
                    if _packet_payload(packet):
                        if sequence == 0:
                            sess.pending_zero_discovery_at = time.monotonic()
                        else:
                            sess.pending_discovery_sequence = sequence - 1
                        sess.queue.put((retry, ADDR, "data"))
                        sess.queue.put((_ack_packet(sequence + 1, 0), ADDR, "data"))

                server._sendto = send
                server._handle_data(_data_packet(sequence, 0xFFF, msg), ADDR)
                self.assertFalse(sess.pushback)
                self.assertEqual(sess.tx_seq_nr_acked, 0)
                self.assertEqual(sum(bool(_is_standalone_ack(p)) for p in sent), 2)

                # A lost window ACK and a late retry outside either wait use
                # the same request identity, independent of transport flags.
                sess.tx_seq_nr = 2
                sess.tx_buffer = [(1, b"reply")]
                sess.queue.put((retry, ADDR, "data"))
                sess.queue.put((_ack_packet(sequence + 1, 1), ADDR, "data"))
                self.assertFalse(server._wait_for_window_ack(ADDR))
                self.assertEqual(sess.tx_seq_nr_acked, 1)
                server._handle_data(retry, ADDR)
                self.assertEqual(backing.getvalue(), b"data")
                self.assertEqual(sess.tx_seq_nr, 2)

    def test_nack_for_next_packet_confirms_fin_even_at_wrap(self):
        for fin in (0, 0xFFF):
            with self.subTest(fin=fin):
                server, sess = _make_server()
                sess.tx_seq_nr = fin
                sess.tx_seq_nr_acked = (fin - 1) & 0xFFF
                server._sendto = lambda packet, addr: None
                nack = _data_packet(0, (fin + 1) & 0xFFF, flags=0)
                sess.queue.put((nack, ADDR, "data"))
                sess.queue.put(None)  # no second read is needed
                self.assertTrue(server._send_data(ADDR, b"done"))
                self.assertEqual(sess.tx_seq_nr_acked, fin)
                self.assertEqual(sess.tx_buffer, [])
                self.assertEqual(sess.queue.qsize(), 1)

    def test_short_backing_write_cannot_confirm_a_full_sector(self):
        for handle in (srv.BLOCK_DEVICE_HANDLE, 7):
            with self.subTest(handle=handle):
                server, sess = _make_server()
                backing = mock.Mock(spec=io.BytesIO)
                backing.write.return_value = 511
                server.bd_write = mock.Mock(return_value=511)
                sess.handles[handle] = srv.FileHandle(backing, is_dir=False)
                sess.write_handle = handle
                sess.write_sector_count = 1
                sess.write_data = bytearray(512)
                server._send_write_done = mock.Mock()
                server._complete_bwrite(ADDR)
                server._send_write_done.assert_called_once_with(ADDR, -errno.EIO)
                self.assertEqual(server.stats["bytes_written"], 0)

    def test_send_data_retransmits_lost_write_done_until_acked(self):
        server, sess = _make_server()
        sess.tx_seq_nr = 50
        sess.tx_seq_nr_acked = 49
        sess.rx_seq_nr_expected = 10

        backing = io.BytesIO(bytes(4096))
        sess.handles[114] = srv.FileHandle(backing, is_dir=False)

        write_done_sends = []

        def fake_sendto(packet, addr):
            payload = _packet_payload(packet)
            if payload and payload[0] == srv.MsgType.WRITE_DONE:
                write_done_sends.append(packet)
                if len(write_done_sends) == 2:
                    fin_seq = srv.Header.unpack(packet).seq_nr
                    sess.queue.put((_ack_packet(11, fin_seq), ADDR, "data"))

        server._sendto = fake_sendto

        data = b"\x5A" * 512
        bwrite_req = struct.pack("<BBHiII", srv.MsgType.BWRITE_REQ, 0, 1, 114, 2, 0)
        write_data = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 0, len(data), 1)
        pkt = _data_packet(10, 49, bwrite_req + write_data + data, hdr_word_count=6)

        with mock.patch.object(srv, "WINDOW_ACK_TIMEOUT", 0.01), \
                mock.patch.object(srv, "MAX_WINDOW_RETRIES", 5):
            server._handle_data(pkt, ADDR)

        self.assertEqual(len(write_done_sends), 2, "lost WRITE_DONE must be retransmitted")
        self.assertEqual(srv.Header.unpack(write_done_sends[0]).seq_nr, 50)
        self.assertEqual(srv.Header.unpack(write_done_sends[1]).seq_nr, 50)
        self.assertEqual(sess.tx_seq_nr_acked, 50)
        self.assertEqual(sess.tx_buffer, [])
        self.assertEqual(backing.getvalue()[1024:1536], data)

    def test_send_data_completes_when_next_request_piggybacks_fin_ack(self):
        server, sess = _make_server()
        sess.tx_seq_nr = 70
        sess.tx_seq_nr_acked = 69
        sess.rx_seq_nr_expected = 20

        next_req = _data_packet(20, 70, b"\x1E\x00\x00\x00test\x00\x00\x00\x00")
        sent = []

        def fake_sendto(packet, addr):
            sent.append(packet)
            sess.queue.put((next_req, ADDR, "data"))

        server._sendto = fake_sendto

        reply = struct.pack("<BBBBi", srv.MsgType.WRITE_DONE, 0, 0, 0, 0)
        confirmed = server._send_data(ADDR, reply)

        self.assertTrue(confirmed)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sess.tx_seq_nr_acked, 70)
        self.assertEqual(sess.tx_buffer, [])
        self.assertEqual(len(sess.pushback), 1)
        self.assertEqual(sess.pushback[0][0], next_req)

    def test_multichunk_bwrite_sends_single_ack_per_chunk_and_resets_write_state(self):
        server, sess = _make_server(verbose=True)
        sess.tx_seq_nr = 10
        sess.tx_seq_nr_acked = 9
        sess.rx_seq_nr_expected = 0

        backing = io.BytesIO(bytes(8192))
        sess.handles[114] = srv.FileHandle(backing, is_dir=False)

        sent = []

        def fake_sendto(packet, addr):
            sent.append(packet)
            payload = _packet_payload(packet)
            if payload and payload[0] == srv.MsgType.WRITE_DONE:
                fin_seq = srv.Header.unpack(packet).seq_nr
                sess.queue.put((_ack_packet(3, fin_seq), ADDR, "data"))

        server._sendto = fake_sendto

        full_data = bytes((i * 37) & 0xFF for i in range(4096))
        chunks = [full_data[:1392], full_data[1392:2784], full_data[2784:]]

        bwrite_req = struct.pack("<BBHiII", srv.MsgType.BWRITE_REQ, 0, 8, 114, 4, 0)
        wd0 = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 0, len(chunks[0]), 3)
        server._handle_data(_data_packet(0, 9, bwrite_req + wd0 + chunks[0], hdr_word_count=6), ADDR)

        self.assertEqual(len(sent), 1, "chunk 0 must emit exactly one ACK")
        self.assertTrue(_is_standalone_ack(sent[0]))
        self.assertEqual(srv.DataHeader.unpack(sent[0][2:6]).seq_nr_ack, 0)

        sent.clear()
        wd1 = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 1, len(chunks[1]), 3)
        server._handle_data(_data_packet(1, 9, wd1 + chunks[1], hdr_word_count=2), ADDR)

        self.assertEqual(len(sent), 1, "chunk 1 must emit exactly one ACK")
        self.assertTrue(_is_standalone_ack(sent[0]))
        self.assertEqual(srv.DataHeader.unpack(sent[0][2:6]).seq_nr_ack, 1)

        sent.clear()
        wd2 = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 2, len(chunks[2]), 3)
        server._handle_data(_data_packet(2, 9, wd2 + chunks[2], hdr_word_count=2), ADDR)

        acks = [p for p in sent if _is_standalone_ack(p)]
        replies = [_packet_payload(p) for p in sent if not _is_standalone_ack(p)]
        self.assertEqual(len(acks), 1, "final chunk must emit exactly one ACK")
        self.assertEqual(srv.DataHeader.unpack(acks[0][2:6]).seq_nr_ack, 2)
        self.assertEqual(len(replies), 1)
        msg_type, _, _, _, result = struct.unpack("<BBBBi", replies[0][:8])
        self.assertEqual(msg_type, srv.MsgType.WRITE_DONE)
        self.assertEqual(result, 0)

        self.assertEqual(backing.getvalue()[2048:6144], full_data)
        self.assertEqual(sess.write_handle, -1)
        self.assertEqual(sess.write_data, bytearray())
        self.assertEqual(sess.write_received_chunks, 0)
        self.assertEqual(sess.write_total_chunks, 0)
        self.assertFalse(sess.write_is_block)

    def test_multichunk_file_write_sends_single_ack_per_chunk(self):
        server, sess = _make_server(verbose=True)
        sess.tx_seq_nr = 20
        sess.tx_seq_nr_acked = 19
        sess.rx_seq_nr_expected = 0

        backing = io.BytesIO()
        sess.handles[5] = srv.FileHandle(backing, is_dir=False)

        sent = []

        def fake_sendto(packet, addr):
            sent.append(packet)
            payload = _packet_payload(packet)
            if payload and payload[0] == srv.MsgType.WRITE_DONE:
                fin_seq = srv.Header.unpack(packet).seq_nr
                sess.queue.put((_ack_packet(2, fin_seq), ADDR, "data"))

        server._sendto = fake_sendto

        full_data = bytes((i * 19) & 0xFF for i in range(2048))
        c0, c1 = full_data[:1392], full_data[1392:]

        write_req = struct.pack("<BBBBiI", srv.MsgType.WRITE_REQ, 0, 0, 0, 5, len(full_data))
        wd0 = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 0, len(c0), 2)
        server._handle_data(_data_packet(0, 19, write_req + wd0 + c0, hdr_word_count=5), ADDR)

        self.assertEqual(len(sent), 1, "file write chunk 0 must emit exactly one ACK")
        self.assertTrue(_is_standalone_ack(sent[0]))
        self.assertEqual(srv.DataHeader.unpack(sent[0][2:6]).seq_nr_ack, 0)

        sent.clear()
        wd1 = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 1, len(c1), 2)
        server._handle_data(_data_packet(1, 19, wd1 + c1, hdr_word_count=2), ADDR)

        acks = [p for p in sent if _is_standalone_ack(p)]
        replies = [_packet_payload(p) for p in sent if not _is_standalone_ack(p)]
        self.assertEqual(len(acks), 1)
        self.assertEqual(len(replies), 1)
        msg_type, _, _, _, result = struct.unpack("<BBBBi", replies[0][:8])
        self.assertEqual(msg_type, srv.MsgType.WRITE_DONE)
        self.assertEqual(result, len(full_data))
        self.assertEqual(backing.getvalue(), full_data)
        self.assertEqual(sess.write_handle, -1)
        self.assertEqual(sess.write_data, bytearray())

    def test_session_init_and_resets_use_0xfff_acked(self):
        server, sess = _make_server()
        self.assertEqual(sess.tx_seq_nr_acked, 0xFFF)

        sess.tx_seq_nr = 15
        sess.tx_seq_nr_acked = 14
        sess.rx_seq_nr_expected = 7
        server._sendto = lambda packet, addr: None
        server._handle_data(_data_packet(0, 0, b"\xFF\x00\x00\x00"), ADDR)
        self.assertEqual(sess.tx_seq_nr_acked, 0xFFF)

        core_srv, core_sess = _make_server(cls=core.AutoUdpfsServer)
        core_sess.tx_seq_nr = 12
        core_sess.tx_seq_nr_acked = 11
        with core_sess.compat_lock:
            core_srv._reset_transport_state(core_sess, core.PROFILE_PENDING)
        self.assertEqual(core_sess.tx_seq_nr_acked, 0xFFF)

        core_sess.tx_seq_nr = 1
        core_sess.tx_seq_nr_acked = 0
        core_sess.fallback_sent = True
        core_sess.protocol_profile = core.PROFILE_PENDING
        core_sess.discovery_sequence = 0
        core_srv._sendto = lambda packet, addr: None
        core_srv._handle_data(_data_packet(0, 0xFFF, b"\xFF\x00\x00\x00"), ADDR)
        self.assertEqual(core_sess.tx_seq_nr_acked, 0xFFF)

        fresh_srv, fresh_sess = _make_server()

        def ack_seq0(packet, addr):
            fresh_sess.queue.put((_ack_packet(1, 0), ADDR, "data"))

        fresh_srv._sendto = ack_seq0
        self.assertTrue(fresh_srv._send_data(ADDR, b"\x18\x00\x00\x00\x00\x00\x00\x00"))
        self.assertEqual(fresh_sess.tx_seq_nr_acked, 0)
        self.assertEqual(fresh_sess.tx_buffer, [])

    def test_readonly_handle_returns_eacces_and_none_errno_returns_eio(self):
        server, sess = _make_server(verbose=False)
        sess.tx_seq_nr = 30
        sess.tx_seq_nr_acked = 29
        sess.rx_seq_nr_expected = 0

        fd, path = tempfile.mkstemp(prefix="udpfs_ro_")
        try:
            os.write(fd, bytes(1024))
            os.close(fd)
            with open(path, "rb") as ro_file:
                sess.handles[7] = srv.FileHandle(ro_file, is_dir=False)
                sess.handles[8] = srv.FileHandle(_FailingWriteFile(), is_dir=False)
                replies = []

                def fake_sendto(packet, addr):
                    payload = _packet_payload(packet)
                    if payload and payload[0] == srv.MsgType.WRITE_DONE:
                        replies.append(struct.unpack("<BBBBi", payload[:8])[4])
                        fin_seq = srv.Header.unpack(packet).seq_nr
                        sess.queue.put((_ack_packet(sess.rx_seq_nr_expected, fin_seq), ADDR, "data"))

                server._sendto = fake_sendto

                data = b"\xAB" * 512
                bwrite_req = struct.pack("<BBHiII", srv.MsgType.BWRITE_REQ, 0, 1, 7, 0, 0)
                wd = struct.pack("<BBHHH", srv.MsgType.WRITE_DATA, 0, 0, len(data), 1)
                server._handle_data(_data_packet(0, 29, bwrite_req + wd + data, hdr_word_count=6), ADDR)

                write_req = struct.pack("<BBBBiI", srv.MsgType.WRITE_REQ, 0, 0, 0, 7, len(data))
                server._handle_data(_data_packet(1, 30, write_req + wd + data, hdr_word_count=5), ADDR)

                failing_bwrite = struct.pack("<BBHiII", srv.MsgType.BWRITE_REQ, 0, 1, 8, 0, 0)
                server._handle_data(_data_packet(2, 31, failing_bwrite + wd + data, hdr_word_count=6), ADDR)

                self.assertEqual(replies, [-errno.EACCES, -errno.EACCES, -errno.EIO])
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_pending_zero_discovery_handoff_not_dropped_during_send_data_wait(self):
        server, sess = _make_server(cls=core.AutoUdpfsServer, verbose=False)
        sess.rx_seq_nr_expected = 1  # prior OPEN was seq 0
        sess.tx_seq_nr = 0
        sess.tx_seq_nr_acked = 0xFFF
        sess.rx_streaming = True
        sess.pending_zero_discovery_at = time.monotonic()

        backing = io.BytesIO(bytes(4096))
        sess.handles[3] = srv.FileHandle(backing, is_dir=False)

        lseek_req = struct.pack("<BBHiii", srv.MsgType.LSEEK_REQ, 0, 0, 3, 512, 0)
        replacement_pkt = _data_packet(0, 0xFFF, lseek_req)

        sent = []

        def fake_sendto(packet, addr):
            sent.append(packet)
            if len(sent) == 1:
                sess.queue.put((replacement_pkt, ADDR, core.SOCKET_DATA))

        server._sendto = fake_sendto

        open_reply = struct.pack("<BBBBiIII", srv.MsgType.OPEN_REPLY, 0, 0, 0, 3, 0x2000, 4096, 0) + bytes(16)
        confirmed = server._send_data(ADDR, open_reply)

        self.assertFalse(confirmed)
        self.assertEqual(len(sent), 1, "must not send a duplicate ACK or retransmit OPEN_REPLY")
        self.assertEqual(len(sess.pushback), 1)
        self.assertEqual(sess.pushback[0][0], replacement_pkt)

        # Popping the pushed-back request into AutoUdpfsServer._handle_data resolves
        # the handoff and serves LSEEK on the preserved handle.
        item = sess.pushback.popleft()
        sess.ingress = item[2]
        replies = []

        def handle_lseek_sendto(packet, addr):
            payload = _packet_payload(packet)
            if payload and payload[0] == srv.MsgType.LSEEK_REPLY:
                replies.append(payload)
                fin_seq = srv.Header.unpack(packet).seq_nr
                sess.queue.put((_ack_packet(1, fin_seq), ADDR, core.SOCKET_DATA))

        server._sendto = handle_lseek_sendto
        server._handle_data(item[0], item[1])

        self.assertEqual(len(replies), 1)
        self.assertIn(3, sess.handles)
        pos_lo, pos_hi = struct.unpack("<II", replies[0][4:12])
        self.assertEqual(pos_lo | (pos_hi << 32), 512)

    def test_pending_nonzero_discovery_handoff_not_dropped_during_reply_wait(self):
        server, sess = _make_server(cls=core.AutoUdpfsServer, verbose=False)
        sess.rx_seq_nr_expected = 9  # prior request was seq 8
        sess.tx_seq_nr = 21  # waiting on FIN seq 20
        sess.tx_seq_nr_acked = 19
        sess.tx_buffer = [(20, b"reply")]
        sess.pending_discovery_sequence = 7  # replacement starts at seq (7 + 1) = 8

        backing = io.BytesIO(bytes(4096))
        sess.handles[3] = srv.FileHandle(backing, is_dir=False)

        sent = []
        server._sendto = lambda packet, addr: sent.append(packet)

        lseek_req = struct.pack("<BBHiii", srv.MsgType.LSEEK_REQ, 0, 0, 3, 512, 0)
        replacement_pkt = _data_packet(8, 0xFFF, lseek_req)
        sess.queue.put((replacement_pkt, ADDR, core.SOCKET_DATA))

        self.assertTrue(server._wait_for_ack(ADDR, timeout=0.5))
        self.assertEqual(sent, [], "pending nonzero handoff must not be re-ACKed as duplicate")
        self.assertEqual(len(sess.pushback), 1)
        self.assertEqual(sess.pushback[0][0], replacement_pkt)

        # Popping the pushed-back request into AutoUdpfsServer._handle_data resolves
        # the nonzero handoff, serves LSEEK on the preserved handle, and clears
        # pending_discovery_sequence.
        item = sess.pushback.popleft()
        sess.ingress = item[2]
        replies = []

        def handle_lseek_sendto(packet, addr):
            payload = _packet_payload(packet)
            if payload and payload[0] == srv.MsgType.LSEEK_REPLY:
                replies.append(payload)
                fin_seq = srv.Header.unpack(packet).seq_nr
                sess.queue.put((_ack_packet(9, fin_seq), ADDR, core.SOCKET_DATA))

        server._sendto = handle_lseek_sendto
        server._handle_data(item[0], item[1])

        self.assertEqual(len(replies), 1)
        self.assertIn(3, sess.handles)
        pos_lo, pos_hi = struct.unpack("<II", replies[0][4:12])
        self.assertEqual(pos_lo | (pos_hi << 32), 512)
        self.assertIsNone(sess.pending_discovery_sequence)

        # Without a pending discovery, seq 8 is an ordinary resent duplicate and is
        # re-ACKed and dropped while waiting for the real FIN ACK.
        dup_server, dup_sess = _make_server(cls=core.AutoUdpfsServer, verbose=False)
        dup_sess.rx_seq_nr_expected = 9
        dup_sess.tx_seq_nr = 21
        dup_sess.tx_seq_nr_acked = 19
        dup_sess.tx_buffer = [(20, b"reply")]
        dup_sess.pending_discovery_sequence = None
        dup_sent = []
        dup_server._sendto = lambda packet, addr: dup_sent.append(packet)

        dup_sess.queue.put((replacement_pkt, ADDR, core.SOCKET_DATA))
        dup_sess.queue.put((_ack_packet(9, 20), ADDR, core.SOCKET_DATA))

        self.assertTrue(dup_server._wait_for_ack(ADDR, timeout=0.5))
        self.assertEqual(len(dup_sent), 1)
        self.assertTrue(_is_standalone_ack(dup_sent[0]))
        self.assertEqual(srv.DataHeader.unpack(dup_sent[0][2:6]).seq_nr_ack, 8)
        self.assertEqual(len(dup_sess.pushback), 0)
        self.assertEqual(dup_sess.tx_seq_nr_acked, 20)


if __name__ == "__main__":
    unittest.main()
