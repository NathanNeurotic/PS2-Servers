"""Generate the reference bytes and chdman inputs for the synthetic Mode 2 CDs."""

import sys
from pathlib import Path


def write_fixtures(root):
    sectors = []
    iso = []
    for frame in range(11):
        form2 = frame >= 9
        user = bytes(2048) if form2 else bytes([frame + 1]) * 2048
        subheader = bytes((0, 0, 0x20 if form2 else 0x08, 0))
        bcd_frame = (frame // 10 << 4) | (frame % 10)
        header = b"\0" + b"\xff" * 10 + bytes((0, 0, 2, bcd_frame, 2))
        sectors.append(header + subheader * 2 + user + bytes(280))
        iso.append(user)
    audio = [bytes((sample * 13 + frame) % 256 for sample in range(2352))
             for frame in range(9)]
    (root / "mode2.iso").write_bytes(b"".join(iso))
    (root / "mode2.bin").write_bytes(b"".join(sectors))
    (root / "mixed.bin").write_bytes(b"".join(sectors + audio))

    data_track = "  TRACK 01 MODE2/2352\r\n    INDEX 01 00:00:00\r\n"
    (root / "mode2.cue").write_bytes(('FILE "mode2.bin" BINARY\r\n' + data_track).encode())
    (root / "mixed.cue").write_bytes((
        'FILE "mixed.bin" BINARY\r\n' + data_track
        + "  TRACK 02 AUDIO\r\n    INDEX 01 00:00:11\r\n"
    ).encode())


if __name__ == "__main__":
    write_fixtures(Path(sys.argv[1]))
