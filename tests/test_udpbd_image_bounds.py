"""A UDPBD image file keeps its size, and one too big to announce is refused."""

import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "udpbd_server"))

import udpbd_server as UDPBD  # noqa: E402


class ImageBounds(unittest.TestCase):
    def _image(self, size):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.unlink, path)
        with open(path, "r+b") as f:
            f.truncate(size)
        return path

    def test_a_write_past_the_end_is_refused_and_the_image_does_not_grow(self):
        path = self._image(4 * 512)
        device = UDPBD.BlockDevice(path)
        self.addCleanup(device._f.close)
        server = UDPBD.UdpbdServer.__new__(UDPBD.UdpbdServer)
        server.bd, server.verbose, server.stats = device, False, None
        server._total_write = server._write_left = 0
        server.sock = Mock()
        peer = ("127.0.0.1", 1234)
        server._handle_write(peer, UDPBD.pack_header(UDPBD.CMD_WRITE, 3, 0)
                             + struct.pack("<IH", 100, 1))
        self.assertEqual(struct.unpack_from("<i", server.sock.sendto.call_args.args[0], 2)[0], -1)
        self.assertEqual(server._write_left, 0)
        self.assertEqual(os.path.getsize(path), 4 * 512)

    def test_an_image_over_2_tib_is_refused_at_start(self):
        try:
            path = self._image((0xFFFFFFFF + 2) * 512)
        except OSError:
            self.skipTest("filesystem cannot hold a sparse 2 TiB file")
        with self.assertRaises(ValueError):
            UDPBD.BlockDevice(path)

    def _with_bytes(self, offset, data, size=0x10000):
        path = self._image(size)
        with open(path, "r+b") as f:
            f.seek(offset)
            f.write(data)
        return path

    def test_a_game_image_is_refused_with_the_folder_hint(self):
        for offset, data in ((0x8000, b"\x01CD001\x01"), (0, b"CISO"), (0, b"ZISO"), (0, b"ZSO\x00"),
                             (0, b"MComprHD")):
            with self.subTest(data=data):
                with self.assertRaises(ValueError) as caught:
                    UDPBD.BlockDevice(self._with_bytes(offset, data))
                self.assertIn("Virtual exFAT folder", str(caught.exception))

    def test_an_exfat_volume_or_partitioned_disk_with_cd001_at_0x8001_is_served(self):
        # 0x8001 can fall in an exFAT volume's FAT alignment area, or anywhere on a partitioned disk.
        for offset, data in ((3, b"EXFAT   "), (510, b"\x55\xaa")):
            with self.subTest(data=data):
                path = self._with_bytes(offset, data)
                with open(path, "r+b") as f:
                    f.seek(0x8001)
                    f.write(b"CD001")
                device = UDPBD.BlockDevice(path)
                device._f.close()

    def test_an_exfat_disk_image_is_served(self):
        path = self._with_bytes(3, b"EXFAT   ")
        device = UDPBD.BlockDevice(path)
        self.addCleanup(device._f.close)
        self.assertEqual(device.sector_count(), 0x10000 // 512)
        self.assertEqual(device._f.tell(), 0)


if __name__ == "__main__":
    unittest.main()
