"""A console that keeps sending DISCOVERY but never DATA gets one hint per attempt.

Reported from hardware: launched from MMCE, a PS2 sent four DISCOVERY probes,
the server logged "INFORM sendto OK" eight times, and the console gave up. The
same console from a normal memory card connected. Nothing in the log said the
replies never reached it.
"""
import importlib.util
import pathlib
import sys
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
UDPFS_DIR = ROOT / "udpfs_server"
if str(UDPFS_DIR) not in sys.path:
    sys.path.insert(0, str(UDPFS_DIR))
SPEC = importlib.util.spec_from_file_location(
    "ps2servers_core_unanswered_discovery", UDPFS_DIR / "ps2servers_core.py")
CORE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CORE)
UDPFS = sys.modules["udpfs_server"]

PEER = ("192.0.2.79", 0xF5F6)
DISCOVERY = (CORE.Header(packet_type=CORE.PacketType.DISCOVERY, seq_nr=0).pack()
             + CORE.DiscHeader(service_id=CORE.UDPRDMA_SVC_UDPFS, port=0).pack())
PURE_ACK = (CORE.Header(packet_type=CORE.PacketType.DATA, seq_nr=0).pack()
            + UDPFS.DataHeader(seq_nr_ack=0, flags=UDPFS.DataFlags.ACK,
                              hdr_word_count=0, data_byte_count=0).pack())


class _ImmediateThread:
    def __init__(self, target=None, name=None, daemon=None):
        self.target = target

    def start(self):
        self.target()


class UnansweredDiscoveryTests(unittest.TestCase):
    def setUp(self):
        server = CORE.AutoUdpfsServer.__new__(CORE.AutoUdpfsServer)
        server.protocol_mode = "auto"
        server.bd_fh = None
        server.stats = {"discovery": 0}
        server.verbose = False
        server.sessions_lock = threading.Lock()
        server._maybe_answer_status = lambda data, addr: False
        self.logs = []
        server._print_event = self.logs.append
        server._canonical_inform = lambda peer: None
        server._schedule_fallback = lambda sess, generation: None
        self.sess = CORE.Session(server, PEER)
        server._init_compat(self.sess)
        server.sessions = {PEER: self.sess}
        server._get_or_create_session = lambda peer: self.sess
        self.server = server

    def discover(self, times):
        for _ in range(times):
            self.server._handle_discovery(DISCOVERY, PEER)

    def hints(self):
        return [line for line in self.logs if "no DATA" in line]

    def test_fourth_probe_without_data_prints_one_hint(self):
        self.discover(3)
        self.assertEqual(self.hints(), [])
        self.discover(3)
        self.assertEqual(len(self.hints()), 1)
        self.assertIn("IPCONFIG.DAT", self.hints()[0])
        self.assertTrue(self.hints()[0].startswith("[192.0.2.79:62966]"))

    def test_data_from_the_console_resets_the_count(self):
        self.discover(3)
        self.server._route_data_via(PURE_ACK, PEER, CORE.SOCKET_DATA)
        self.discover(3)
        self.assertEqual(self.hints(), [])
        self.discover(1)
        self.assertEqual(len(self.hints()), 1)

    def test_standalone_demux_resets_the_count_too(self):
        self.discover(3)
        UDPFS.UdpfsServer._route_data(self.server, PURE_ACK, PEER)
        self.discover(3)
        self.assertEqual(self.hints(), [])

    def test_a_later_attempt_gets_its_own_hint(self):
        self.discover(4)
        self.sess.last_discovery_at -= UDPFS.UNANSWERED_DISCOVERY_GAP + 1
        self.discover(4)
        self.assertEqual(len(self.hints()), 2)

    def test_verbose_adds_the_arp_verdict(self):
        self.server.verbose = True
        for answer, text in ((True, "another device may be using"),
                             (False, "nothing answered ARP"),
                             (None, "inconclusive")):
            with self.subTest(answer=answer):
                self.logs.clear()
                self.sess.unanswered_discoveries = 0
                with mock.patch.object(UDPFS, "console_answers_arp",
                                       mock.Mock(return_value=answer)) as probe, \
                        mock.patch.object(UDPFS.threading, "Thread", _ImmediateThread):
                    self.discover(4)
                probe.assert_called_once_with(PEER[0])
                self.assertTrue(any(text in line for line in self.logs))

    def test_verdict_is_dropped_when_data_arrives_during_the_check(self):
        self.server.verbose = True

        def answer_after_data(ip):
            # The console sent DATA, then failed again for a whole round, while
            # this check was still running: its verdict belongs to the old round.
            self.server._route_data_via(PURE_ACK, PEER, CORE.SOCKET_DATA)
            self.sess.unanswered_discoveries = UDPFS.UNANSWERED_DISCOVERY_HINT
            return False

        with mock.patch.object(UDPFS, "console_answers_arp", answer_after_data), \
                mock.patch.object(UDPFS.threading, "Thread", _ImmediateThread):
            self.discover(4)
        self.assertFalse(any("ARP" in line for line in self.logs))

    def test_only_one_arp_check_runs_at_a_time(self):
        self.server.verbose = True
        started = []

        class _HeldThread(_ImmediateThread):
            def start(self):
                started.append(self.target)  # still running: slot stays taken

        with mock.patch.object(UDPFS, "console_answers_arp", mock.Mock(return_value=True)), \
                mock.patch.object(UDPFS.threading, "Thread", _HeldThread):
            self.discover(4)
            self.sess.last_discovery_at -= UDPFS.UNANSWERED_DISCOVERY_GAP + 1
            self.discover(4)
            self.assertEqual(len(self.hints()), 2)
            self.assertEqual(len(started), 1)
            started[0]()  # finishing the check frees the slot
        self.assertFalse(UDPFS._DISCOVERY_ARP_SLOT.locked())

    def test_quiet_mode_does_not_probe_arp(self):
        with mock.patch.object(UDPFS, "console_answers_arp") as probe:
            self.discover(4)
        probe.assert_not_called()
        self.assertEqual(len(self.hints()), 1)


if __name__ == "__main__":
    unittest.main()
