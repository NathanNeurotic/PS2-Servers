"""xeRAbora 2.4.0 game patches: the built-in list, RAW1 and the RAX1 tail behind RAQ1."""
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
XERABORA = ROOT / "vendor/retroachievements/xerabora"
CLIENT = XERABORA / "client/src"

# patches.c on its own against the real built-in list. The first record of
# the list gives a serial and checksum that must have patches.
PATCH_TEST = r'''#include "patches.h"
#include "patch_data.h"
#include "ra_watch.h"
#include <stdio.h>
#include <string.h>
void log_info(const char *f, ...) { (void)f; }
void log_warn(const char *f, ...) { (void)f; }
static unsigned int le32(const unsigned char *p)
{ return p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned int)p[3] << 24); }
int main(void)
{
    const unsigned char *r = patch_data + 12;
    unsigned int crc = le32(r), kind = le32(r + 24), i;
    char serial[16] = "", have[13];
    int entries[PATCH_KINDS], kinds, len;
    static unsigned char buf[16384];
    memcpy(have, r + 4, 12);
    have[12] = 0;
    /* "SLUS-12345" back to the console's "SLUS_123.45". */
    if (have[0] != 0 && strlen(have) == 10)
        snprintf(serial, sizeof(serial), "%.4s_%.3s.%.2s", have, have + 5, have + 8);
    if (patches_kinds_for(serial, crc, entries) != 0) return 10; /* before load: nothing */
    if (patches_load() <= 0) return 1;
    kinds = patches_kinds_for(serial, crc, entries);
    if (kinds <= 0 || entries[kind] <= 0) return 2;
    if (patches_kinds_for(serial, 0, entries) != 0) return 3;
    memset(buf, 0xAB, 100);
    if (patches_append(buf, 100, sizeof(buf), serial, crc, 0) != 100) return 4; /* no kinds asked */
    len = patches_append(buf, 100, sizeof(buf), serial, crc, 1u << kind);
    if (len <= 108 || (len - 100) % 8 != 0) return 5;
    if (le32(buf + 100) != RA_PATCH_MAGIC) return 6;
    if (RA_PATCH_FILE_COUNT(le32(buf + 104)) != (unsigned)(len - 108) / 8) return 7;
    if (!(RA_PATCH_FILE_KINDS(le32(buf + 104)) & (1u << kind))) return 8;
    for (i = 0; i < 100; i++) if (buf[i] != 0xAB) return 9; /* list untouched */
    if (patches_append(buf, 100, 104, serial, crc, 1u << kind) != 100) return 11; /* does not fit */
    printf("ok %s %08X %d\n", patches_kind_name(kind), crc, entries[kind]);
    return 0;
}
'''


class GamePatchSourceTests(unittest.TestCase):
    def test_console_answers_raw1_and_rebuilds_the_tail_on_raq1(self):
        console = (CLIENT / "console.c").read_text(encoding="utf-8")
        self.assertIn('strncmp(pkt, "RAW1 ", 5)', console)
        self.assertIn('"%63s %31s %31s %d %x %x"', console)
        self.assertIn("patches_append(g_serve, g_serve_list_len, sizeof(g_serve)", console)
        self.assertIn('" [patch]"', console)
        # PS2-Servers answers the named address only (no send_reply_both).
        self.assertNotIn("send_reply_both", console)

    def test_list_is_loaded_and_built_everywhere(self):
        main = (CLIENT / "main.c").read_text(encoding="utf-8")
        self.assertEqual(main.count("patches_load();"), 2)
        makefile = (CLIENT.parent / "Makefile").read_text(encoding="utf-8")
        self.assertRegex(makefile, r"SRC :=[^\n]*(\\\n[^\n]*)*src/patch_data\.c src/patches\.c")
        cmake = (ROOT / "android/app/src/main/cpp/CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("${XC}/patch_data.c ${XC}/patches.c", cmake)
        watch = (XERABORA / "protocol/ra_watch.h").read_text(encoding="utf-8")
        self.assertIn("#define RA_PATCH_MAGIC 0x31584152", watch)


class GamePatchListTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
    def test_built_in_list_answers_and_appends_the_rax1_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / "patches_test.c", Path(tmp) / "patches_test"
            source.write_text(PATCH_TEST)
            command = ["cc", "-std=gnu99", "-I", str(CLIENT), "-I", str(XERABORA / "protocol"),
                       str(source), str(CLIENT / "patches.c"), str(CLIENT / "patch_data.c"), "-o", str(binary)]
            subprocess.run(command, check=True, capture_output=True)
            result = subprocess.run([str(binary)], timeout=30, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(result.stdout.startswith("ok "), result.stdout)


if __name__ == "__main__":
    unittest.main()
