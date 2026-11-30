"""The firewall port list and the SMBv2/3 command line follow the saved settings."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from launcher import servers, windows_setup  # noqa: E402


class FirewallPorts(unittest.TestCase):
    def test_smb2_and_smb3_default_to_their_own_port(self):
        self.assertEqual(windows_setup._server_ports("smbv1", {}), [("TCP", 1025, "SMBv1")])
        self.assertEqual(windows_setup._server_ports("smbv2", {}), [("TCP", 1445, "SMBv2")])
        self.assertEqual(windows_setup._server_ports("smbv3", {}), [("TCP", 1445, "SMBv3")])

    def test_modulo_mode_opens_no_data_port_however_it_is_saved(self):
        for values in ({"modulo_mode": True}, {"enforce_modulo": True},
                       {"protocol_mode": "modulo"}):
            with self.subTest(values=values):
                ports = windows_setup._server_ports("udpfs", dict(values, data_port=5000))
                self.assertEqual([p[2] for p in ports], ["UDPFS discovery"])
        ports = windows_setup._server_ports("udpfs", {"data_port": 5000})
        self.assertIn(("UDP", 5000, "UDPFS data"), ports)


class Smb2Folder(unittest.TestCase):
    def test_no_games_folder_is_a_plain_message_not_a_key_error(self):
        for spec in (servers.SMBV2, servers.SMBV3):
            with self.subTest(spec=spec.key):
                with self.assertRaises(ValueError):
                    spec.build_argv({"share_name": "games"})


if __name__ == "__main__":
    unittest.main()
