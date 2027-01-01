"""Tests for shared TCP keep-alive handling and dead-peer file release."""

import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for sub in ("", "smbv1_server", "smb2_server", "nfs4_server", "http_server"):
    p = os.path.join(ROOT, sub) if sub else ROOT
    if p not in sys.path:
        sys.path.insert(0, p)

from launcher import tcp_keepalive  # noqa: E402
from launcher.session_stats import SessionStats  # noqa: E402
import http_server  # noqa: E402
import nfs4_server  # noqa: E402
import smb2_server  # noqa: E402
import smb2_wire as wire  # noqa: E402
from smb2_auth import Authenticator  # noqa: E402
from smb2_paths import Share as Smb2Share  # noqa: E402
import smbserver_opl as smb1  # noqa: E402


def _tcp_pair():
    """Return a connected (server_sock, client_sock) TCP pair on loopback."""
    lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(1)
    port = lsock.getsockname()[1]
    client = socket.create_connection(("127.0.0.1", port), timeout=5.0)
    server, _ = lsock.accept()
    lsock.close()
    return server, client


def _abort_socket(sock):
    """Drop a TCP connection abruptly with RST (like a restarted PS2)."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
    except OSError:
        pass
    sock.close()


def _smb1_frame(cmd, params=b"", data=b"", tid=0, uid=0, mid=1):
    hdr = smb1.pack_header(cmd, 0, tid, 1, uid, mid)
    body = smb1.build_body(params, data)
    payload = hdr + body
    return struct.pack(">I", len(payload)) + payload


def _smb1_exchange(sock, frame):
    sock.sendall(frame)
    head = b""
    while len(head) < 4:
        chunk = sock.recv(4 - len(head))
        if not chunk:
            raise EOFError("closed")
        head += chunk
    n = struct.unpack(">I", head)[0] & 0x00FFFFFF
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("closed")
        buf += chunk
    return buf


def _smb2_negotiate_msg(dialects, client_guid, caps=0, mode=0, mid=0):
    hdr = wire.pack_header(wire.CMD_NEGOTIATE, 0, mid, credits=1)
    body = struct.pack("<HHHHI16sQ", 36, len(dialects), mode, 0, caps, client_guid, 0)
    for d in dialects:
        body += struct.pack("<H", d)
    payload = hdr + body
    return struct.pack(">I", len(payload)) + payload


def _recv_nb_frame(sock):
    head = b""
    while len(head) < 4:
        chunk = sock.recv(4 - len(head))
        if not chunk:
            return None
        head += chunk
    n = struct.unpack(">I", head)[0] & 0x00FFFFFF
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


class KeepAliveHelperTests(unittest.TestCase):
    def test_enable_and_disable_on_real_tcp_socket(self):
        srv, cli = _tcp_pair()
        try:
            self.assertTrue(tcp_keepalive.enable_tcp_keepalive(srv, idle=60, interval=10, count=5))
            self.assertNotEqual(srv.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
            self.assertTrue(tcp_keepalive.disable_tcp_keepalive(srv))
            self.assertEqual(srv.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
        finally:
            srv.close()
            cli.close()

    def test_invalid_socket_returns_false(self):
        class Dummy:
            def setsockopt(self, *a):
                raise OSError("not a socket")

        self.assertFalse(tcp_keepalive.enable_tcp_keepalive(Dummy()))
        self.assertFalse(tcp_keepalive.disable_tcp_keepalive(Dummy()))


class Smbv1KeepAliveAndReleaseTests(unittest.TestCase):
    def test_keepalive_enabled_dead_peer_releases_file_and_logs_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = os.path.join(tmp, "game.iso")
            with open(game, "wb") as f:
                f.write(b"PS2GAME!" * 64)

            lines = []
            server = smb1.SmbServer({"games": smb1.Share("games", tmp)}, read_only=False)
            server.session_stats = SessionStats("smbv1", emit=lines.append)

            ssock, csock = _tcp_pair()
            t = threading.Thread(target=smb1.serve_conn, args=(server, ssock, ("127.0.0.1", 50001)), daemon=True)
            t.start()
            try:
                # Negotiate -> SessionSetup -> TreeConnect -> OpenAndX
                _smb1_exchange(csock, _smb1_frame(smb1.SMB_COM_NEGOTIATE, data=b"\x02NT LM 0.12\x00"))
                rep = _smb1_exchange(csock, _smb1_frame(smb1.SMB_COM_SESSION_SETUP_ANDX, params=b"\x00" * 26))
                uid = struct.unpack_from("<H", rep, 28)[0]
                tc_params = struct.pack("<BBHH", 0xFF, 0, 0, 0) + struct.pack("<H", 1)
                rep = _smb1_exchange(csock, _smb1_frame(smb1.SMB_COM_TREE_CONNECT_ANDX, params=tc_params,
                                                        data=b"\x00\\\\127.0.0.1\\games\x00?????\x00", uid=uid))
                tid = struct.unpack_from("<H", rep, 24)[0]

                # Open the file so the server holds an OS handle to it.
                open_params = struct.pack("<BBHHHHHIHHHII", 0xFF, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0)
                rep = _smb1_exchange(csock, _smb1_frame(smb1.SMB_COM_OPEN_ANDX, params=open_params,
                                                        data=b"game.iso\x00", tid=tid, uid=uid))
                self.assertEqual(struct.unpack_from("<I", rep, 5)[0], smb1.STATUS_SUCCESS)

                # Socket carries SO_KEEPALIVE = 1.
                self.assertNotEqual(ssock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)

                # Silent living peer stays connected across a pause and can still echo.
                time.sleep(0.2)
                echo_rep = _smb1_exchange(csock, _smb1_frame(smb1.SMB_COM_ECHO, params=struct.pack("<H", 1),
                                                             data=b"hi", tid=tid, uid=uid))
                self.assertEqual(struct.unpack_from("<I", echo_rep, 5)[0], smb1.STATUS_SUCCESS)

                # Abruptly drop the peer without SMB_COM_CLOSE or TCP FIN.
                _abort_socket(csock)
                t.join(timeout=5.0)
                self.assertFalse(t.is_alive(), "serve_conn did not exit after peer reset")

                # Windows can now delete the previously open file.
                os.remove(game)
                self.assertFalse(os.path.exists(game))

                server.session_stats.stop()
                self.assertTrue(any("SESSION" in line and "127.0.0.1" in line for line in lines),
                                f"expected SESSION summary line, got {lines!r}")
            finally:
                try:
                    csock.close()
                except OSError:
                    pass
                try:
                    ssock.close()
                except OSError:
                    pass


class Smb2KeepAliveTests(unittest.TestCase):
    def _run_negotiate_and_check_keepalive(self, msg, via_smb1_handoff=False):
        with tempfile.TemporaryDirectory() as tmp:
            if via_smb1_handoff:
                server = smb1.SmbServer({"games": smb1.Share("games", tmp)}, read_only=True)
                ssock, csock = _tcp_pair()
                t = threading.Thread(target=smb1.serve_conn, args=(server, ssock, ("127.0.0.1", 50002)), daemon=True)
            else:
                server = smb2_server.Smb2Server(
                    {"games": Smb2Share("games", tmp, read_only=True)},
                    Authenticator.open(),
                    ceiling=wire.CEILING_SMB3,
                    read_only=True,
                )
                ssock, csock = _tcp_pair()
                t = threading.Thread(target=server._serve_client, args=(ssock, ("127.0.0.1", 50002)), daemon=True)
            t.start()
            try:
                csock.sendall(msg)
                rep = _recv_nb_frame(csock)
                self.assertIsNotNone(rep)
                self.assertEqual(rep[:4], wire.SMB2_MAGIC)
                return ssock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
            finally:
                _abort_socket(csock)
                t.join(timeout=5.0)
                try:
                    ssock.close()
                except OSError:
                    pass

    def test_opl_smb2_client_keeps_keepalive_enabled(self):
        msg = _smb2_negotiate_msg([wire.DIALECT_202, wire.DIALECT_210], b"\x11" * 16, caps=1, mode=1)
        ka = self._run_negotiate_and_check_keepalive(msg, via_smb1_handoff=False)
        self.assertNotEqual(ka, 0)

    def test_neutrino_usmb2_disables_keepalive_direct(self):
        msg = _smb2_negotiate_msg([wire.DIALECT_300], smb2_server._USMB2_CLIENT_GUID, caps=0, mode=0)
        ka = self._run_negotiate_and_check_keepalive(msg, via_smb1_handoff=False)
        self.assertEqual(ka, 0)

    def test_neutrino_usmb2_disables_keepalive_after_smb1_handoff(self):
        msg = _smb2_negotiate_msg([wire.DIALECT_300], smb2_server._USMB2_CLIENT_GUID, caps=0, mode=0)
        ka = self._run_negotiate_and_check_keepalive(msg, via_smb1_handoff=True)
        self.assertEqual(ka, 0)


class HttpAndNfs4KeepAliveTests(unittest.TestCase):
    def test_http_enables_keepalive_and_releases_file_on_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            dvd = os.path.join(tmp, "DVD")
            os.makedirs(dvd)
            iso = os.path.join(dvd, "SLUS_200.01.Test.iso")
            with open(iso, "wb") as f:
                f.write(b"A" * 8192)

            observed_ka = []
            orig_setup = http_server.Ps2HTTPRequestHandler.setup

            def spy_setup(handler_self):
                orig_setup(handler_self)
                observed_ka.append(handler_self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE))

            index = http_server.GameIndex(tmp, enable_compression=False)
            srv = http_server.Ps2HTTPServer(("127.0.0.1", 0), index, verbose=False)
            port = srv.server_address[1]
            http_server.Ps2HTTPRequestHandler.setup = spy_setup
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                cli = socket.create_connection(("127.0.0.1", port), timeout=5.0)
                cli.sendall(b"GET /DVD/SLUS_200.01.Test.iso HTTP/1.1\r\nHost: 127.0.0.1\r\nRange: bytes=0-63\r\n\r\n")
                resp = cli.recv(4096)
                self.assertIn(b"206", resp)
                self.assertTrue(observed_ka and observed_ka[0] != 0)

                # Abruptly vanish while HTTP/1.1 keep-alive holds the cached file open.
                _abort_socket(cli)
                deadline = time.time() + 5.0
                removed = False
                while time.time() < deadline:
                    try:
                        os.remove(iso)
                        removed = True
                        break
                    except PermissionError:
                        time.sleep(0.05)
                self.assertTrue(removed, "HTTP server did not release cached file handle after peer reset")
            finally:
                http_server.Ps2HTTPRequestHandler.setup = orig_setup
                srv.shutdown()
                srv.server_close()

    def test_nfs4_leaves_keepalive_disabled_for_neutrino(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv = nfs4_server.Nfs4Server(tmp, allow_writes=False, log=lambda *a: None)
            port = srv.listen("127.0.0.1", 0)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                cli = socket.create_connection(("127.0.0.1", port), timeout=5.0)
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    with srv.lock:
                        if srv.connections:
                            conn = next(iter(srv.connections))
                            ka = conn.sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
                            self.assertEqual(ka, 0)
                            break
                    time.sleep(0.02)
                else:
                    self.fail("NFS4 server did not register connection")
                cli.close()
            finally:
                srv.stop()
                t.join(timeout=5.0)


if __name__ == "__main__":
    unittest.main()
