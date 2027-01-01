"""Shared TCP keep-alive settings for PS2-Servers desktop TCP servers.

A PlayStation 2 that is restarted or switched off never closes its TCP socket.
Without keep-alive a blocking read waits forever and keeps the open game file
locked on Windows until PS2-Servers restarts.

Only enable this on clients whose TCP stack answers keep-alive probes while a
game is paused (RiptOPL/OPL menu lwIP and in-game SMSTCPIP). Neutrino's tiny
polling TCP stack (usmb2/unfs4 ps2smap.c) has no background TCP thread and does
not answer probes while idle, so SMB2 disables keep-alive when Neutrino connects
and NFS4 leaves it off.
"""

import socket
import sys

DEFAULT_IDLE = 60
DEFAULT_INTERVAL = 10
DEFAULT_COUNT = 5


def enable_tcp_keepalive(sock, idle=DEFAULT_IDLE, interval=DEFAULT_INTERVAL,
                         count=DEFAULT_COUNT):
    """Enable OS TCP keep-alive probes on an accepted socket.

    First probe after `idle` seconds of silence, then every `interval` seconds
    for `count` unanswered probes (Windows Vista+ fixes the probe count at 10).
    Returns True if SO_KEEPALIVE was enabled, False if the socket refused it.
    """
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except (OSError, AttributeError, ValueError):
        return False

    try:
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):
            sock.ioctl(
                socket.SIO_KEEPALIVE_VALS,
                (1, max(1, int(idle * 1000)), max(1, int(interval * 1000))),
            )
        else:
            if hasattr(socket, "TCP_KEEPIDLE"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE,
                                max(1, int(idle)))
            elif sys.platform == "darwin" and hasattr(socket, "TCP_KEEPALIVE"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE,
                                max(1, int(idle)))
            if hasattr(socket, "TCP_KEEPINTVL"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL,
                                max(1, int(interval)))
            if hasattr(socket, "TCP_KEEPCNT"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT,
                                max(1, int(count)))
    except (OSError, AttributeError, ValueError):
        # SO_KEEPALIVE is still on with OS defaults if tuning options are unsupported.
        pass
    return True


def disable_tcp_keepalive(sock):
    """Disable OS TCP keep-alive probes on a socket."""
    try:
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (0, 0, 0))
    except (OSError, AttributeError, ValueError):
        pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 0)
        return True
    except (OSError, AttributeError, ValueError):
        return False
