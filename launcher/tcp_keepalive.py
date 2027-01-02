"""Notice that a PlayStation 2 is gone, with TCP keep-alive.

A console that is restarted or switched off never closes its connection. The
server waited for it with the game still open, and Windows does not delete or
replace an open file.

With keep-alive the operating system asks after a minute of silence whether the
other side is still there. A restarted console answers that it knows no such
connection; one that is off does not answer ten times in a row. OPL and RiptOPL
answer while a game is paused, so a quiet connection is never cut off.

Neutrino does not answer: its network code looks at packets only while the game
reads. It cannot connect again either, so a paused game would be lost. Enable
this only for a client that is known to answer.
"""

import socket

IDLE_SECONDS = 60
INTERVAL_SECONDS = 10
TRIES = 10  # Windows always makes ten


def enable(sock):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):  # Windows
            sock.ioctl(socket.SIO_KEEPALIVE_VALS,
                       (1, IDLE_SECONDS * 1000, INTERVAL_SECONDS * 1000))
            return
        for name, value in (("TCP_KEEPIDLE", IDLE_SECONDS),
                            ("TCP_KEEPALIVE", IDLE_SECONDS),  # macOS's name for it
                            ("TCP_KEEPINTVL", INTERVAL_SECONDS),
                            ("TCP_KEEPCNT", TRIES)):
            if hasattr(socket, name):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
    except OSError:
        pass  # not supported here: serve without it, as before
