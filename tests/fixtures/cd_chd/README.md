# synthetic-cd-1003.chd

A made-up CD, not a real disc. 1003 MODE1/2352 sectors; sector `i` has 2048
user bytes made of `i` as a little-endian 32-bit word repeated 512 times.
Built with `chdman createcd` (0.264) from a one-track CUE/BIN. chdman rounds the
image up to 1004 frames and then to 126 hunks of 8 frames, so a CHD reader that
only counts hunks sees 1008 sectors. The track metadata says 1003.

# synthetic-cd-cooked-1003.chd

The same 1003 sectors of user data, made by `chdman createcd` from a
MODE1/2048 BIN (a "cooked" track, TYPE:MODE1). Also 1004 frames and 126 hunks.

# mode2.chd and mixed.chd

Synthetic raw CDs from `make_mode2.py`. The data track contains nine Mode 2
Form 1 sectors and two zero-filled Mode 2 Form 2 padding sectors. The mixed
disc appends nine CD audio sectors. The generator produces the independent ISO,
CUE and BIN references used by the container UDPFS probe. No game data is used.

Generate the sources in an empty directory and run chdman 0.264 there.

```sh
python3 /path/to/make_mode2.py .
chdman createcd -i mode2.cue -o mode2.chd
chdman createcd -i mixed.cue -o mixed.chd
```
