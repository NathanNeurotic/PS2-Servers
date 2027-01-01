"""A console that is gone is noticed and its game released: launcher/tcp_keepalive.py.

Making a peer vanish from the network needs administrator rights, so a console
that was switched off is a socket here that fails the way the system reports it
after the last unanswered question. A restarted one is a real reset.

Run:  python -m unittest tests.test_tcp_keepalive -v
"""

import contextlib
import errno
import http.client
import io
import os
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _sub in ("", "http_server", "nfs4_server", "smbv1_server", "smb2_server"):
    if os.path.join(ROOT, _sub) not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, _sub))

import http_server as hs  # noqa: E402
import nfs4_server  # noqa: E402
import smbserver_opl as smb  # noqa: E402
from launcher import session_stats, tcp_keepalive  # noqa: E402
from tests import test_smb2_server as smb2  # noqa: E402
from tests.test_session_summary import Clock  # noqa: E402
from tests.test_smbv1_logon_required import _Client as Smb1Client  # noqa: E402

GAME = "SLUS_201.74.Game.iso"
DATA = b"PS2GAME!" * 64
# What each says hello with over SMB2/3: its ClientGuid and the dialects it offers.
RIPTOPL_GAME = (b"OPL-SMB2PS2IOPv1", (0x0202, 0x0210))
NEUTRINO = (b"\xaa" + b"\x00" * 14 + b"\xbb", (0x0300,))


class Accepted(socket.socket):
    """The server's end. Once `off` is set nobody answers any more."""

    def __init__(self, fileno):
        super().__init__(fileno=fileno)
        self.off = False
        self.idle = threading.Event()  # the server is done with every request so far

    def _wait(self):
        while not select.select([self], [], [], 0.02)[0]:
            self.idle.set()
            if self.off:
                raise TimeoutError(errno.ETIMEDOUT, "no answer")
        self.idle.clear()

    def recv(self, *args):
        self._wait()
        return super().recv(*args)

    def recv_into(self, *args):
        self._wait()
        return super().recv_into(*args)

    def keepalive(self):
        return self.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0


class Console:
    """A console with a game open, served by the real code of one server."""

    def __init__(self, case, protocol, hello=RIPTOPL_GAME):
        root = tempfile.mkdtemp()
        case.addCleanup(shutil.rmtree, root, True)
        with open(os.path.join(root, GAME), "wb") as f:
            f.write(DATA)
        self.game = None  # the server's file object, once it has opened the game
        real_open = open

        def spy(path, *args, **kwargs):
            f = real_open(path, *args, **kwargs)
            if os.path.basename(str(path)) == GAME:
                self.game = f
            return f

        patch = mock.patch("builtins.open", spy)
        patch.start()
        case.addCleanup(patch.stop)

        self.clock = Clock()
        self.stats = session_stats.SessionStats(protocol, clock=self.clock, emit=lambda line: None)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            self.sock = socket.create_connection(listener.getsockname(), timeout=5)
            self.accepted = Accepted(listener.accept()[0].detach())
        case.addCleanup(self.sock.close)
        case.addCleanup(self.accepted.close)

        peer, users = ("192.168.0.20", 50000), {smb2.USER: smb2.PASSWORD}
        if protocol == "http":
            server = hs.Ps2HTTPServer(("127.0.0.1", 0), hs.GameIndex(root), stats=self.stats)
            case.addCleanup(server.server_close)
            serve, args = server.process_request_thread, (self.accepted, peer)
        elif protocol == "smbv3":
            server = smb2.Smb2Server({"games": smb2.Share("games", root)}, smb2.Authenticator(users),
                                     ceiling=smb2.wire.CEILING_SMB3)
            server.session_stats = self.stats
            serve, args = server._serve_client, (self.accepted, peer)
        else:  # "smbv1", or "smbv3 on the SMBv1 port"
            server = smb.SmbServer({"games": smb.Share("games", root)}, read_only=True, users=users)
            server.session_stats = self.stats
            serve, args = smb.serve_conn, (server, self.accepted, peer)
        self.thread = threading.Thread(target=serve, args=args, daemon=True)
        self.thread.start()
        case.addCleanup(self.thread.join, 5)
        case.addCleanup(setattr, self.accepted, "off", True)
        self.read = {"http": self._http, "smbv1": self._smb1}.get(protocol) or self._smb2(hello)

    def _http(self):
        self.sock.sendall(b"GET /%s HTTP/1.1\r\nRange: bytes=0-511\r\n\r\n" % GAME.encode())
        reply = http.client.HTTPResponse(self.sock)
        reply.begin()
        return reply.read()

    def _smb1(self):
        client = Smb1Client(self.sock)
        client.negotiate()
        client.session_setup(smb2.USER, smb2.PASSWORD)
        client.tree_connect("games")
        _, reply = client.tx(smb.SMB_COM_OPEN_ANDX, b"\xff" + b"\x00" * 29, GAME.encode() + b"\x00")
        request = bytearray(24)
        request[0] = 0xFF
        request[4:6] = reply[37:39]  # the FID
        struct.pack_into("<H", request, 10, len(DATA))
        self.read = lambda: client.tx(smb.SMB_COM_READ_ANDX, bytes(request))[1][59:]
        return self.read()

    def _smb2(self, hello):
        guid, dialects = hello
        client = smb2.Client(sock=self.sock)
        client.negotiate(dialects, guid)
        client.session_setup(smb2.USER, smb2.PASSWORD)
        client.tree_connect("games")
        _, fid = client.create(GAME, access=smb2.READ_ONLY)
        return lambda: client.read(fid, 0, len(DATA))[1]


class KeepAliveTests(unittest.TestCase):
    def setUp(self):
        self.log = io.StringIO()
        for redirect in (contextlib.redirect_stderr, contextlib.redirect_stdout):
            silence = redirect(self.log)
            silence.__enter__()
            self.addCleanup(silence.__exit__, None, None, None)

    def test_a_console_that_is_gone_releases_its_game(self):
        for protocol in ("smbv1", "smbv3", "http"):
            for how in ("restarted", "switched off"):
                with self.subTest(protocol=protocol, how=how):
                    console = Console(self, protocol)
                    self.assertEqual(console.read(), DATA)
                    self.assertFalse(console.game.closed)
                    self.assertTrue(console.accepted.keepalive())
                    self.assertTrue(console.accepted.idle.wait(5))

                    console.clock.now += 61  # quiet for a minute: it gets its SESSION line
                    [line] = console.stats.expire()
                    if how == "restarted":
                        console.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(
                            "hh" if os.name == "nt" else "ii", 1, 0))
                        console.sock.close()
                    else:
                        console.accepted.off = True
                    console.thread.join(5)
                    self.assertFalse(console.thread.is_alive())
                    self.assertTrue(console.game.closed)
                    # Normal, so no error, no second line and no traceback.
                    self.assertEqual(session_stats.parse_line(line)["errors"], 0)
                    self.assertEqual(console.stats.stop(), [])
                    self.assertNotIn("Traceback", self.log.getvalue())

    def test_a_paused_game_goes_on(self):
        with mock.patch.multiple(tcp_keepalive, IDLE_SECONDS=1, INTERVAL_SECONDS=1, TRIES=1):
            consoles = [Console(self, protocol) for protocol in ("smbv1", "smbv3", "http")]
            for console in consoles:
                self.assertEqual(console.read(), DATA)
        time.sleep(3.2)  # Linux gives up after 2 seconds without an answer
        for console in consoles:
            self.assertEqual(console.read(), DATA)

    def test_only_a_client_known_to_answer_is_asked(self):
        # Neutrino does not answer while its game is paused, and cannot connect again.
        for hello, asked in ((RIPTOPL_GAME, True), (NEUTRINO, False)):
            for protocol in ("smbv3", "smbv3 on the SMBv1 port"):
                with self.subTest(hello=hello, protocol=protocol):
                    console = Console(self, protocol, hello)
                    self.assertEqual(console.read(), DATA)
                    self.assertEqual(console.accepted.keepalive(), asked)

    def test_nfs_does_not_ask(self):
        # Nothing in an NFS connection says whether it is Neutrino.
        server = nfs4_server.Nfs4Server(tempfile.gettempdir(), log=lambda *_: None)
        port = server.listen("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.stop)
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            deadline = time.monotonic() + 5
            while not server.connections and time.monotonic() < deadline:
                time.sleep(0.02)
            [conn] = server.connections
            self.assertEqual(conn.sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)

    def test_the_times(self):
        console = Console(self, "http")
        for name, seconds in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 10)):
            if hasattr(socket, name):
                self.assertEqual(console.read(), DATA)
                self.assertEqual(console.accepted.getsockopt(socket.IPPROTO_TCP, getattr(socket, name)),
                                 seconds, name)

    def test_the_smb1_script_still_runs_on_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            alone = shutil.copy(smb.__file__, tmp)
            subprocess.run([sys.executable, "-I", alone, "--help"], check=True,
                           stdout=subprocess.DEVNULL, timeout=30)


if __name__ == "__main__":
    unittest.main()
