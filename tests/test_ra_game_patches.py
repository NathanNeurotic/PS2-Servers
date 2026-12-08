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
RC = ROOT / "vendor/retroachievements/rcheevos"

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

# console.c driven over loopback: RAW1, and RAQ1 with and without kinds.
WIRE_TEST = r'''#include "console.c"
#include "patch_data.h"
#include <assert.h>
int config_games_path(char *o, size_t s) { (void)o; (void)s; return -1; }
void log_info(const char *f, ...) { (void)f; }
void log_warn(const char *f, ...) { (void)f; }
void log_error(const char *f, ...) { (void)f; }
int platform_thread_start(platform_thread_fn fn, void *a) { (void)fn; (void)a; abort(); }
int ra_load_game(rc_client_t *c, const char *h) { (void)c; (void)h; abort(); }
int ra_last_load_result(void) { abort(); }
int ra_game_summary(rc_client_t *c, char *t, size_t ts, unsigned *a, unsigned *b, unsigned *d)
{ (void)c; snprintf(t, ts, "Game"); *a = 3; *b = 1; *d = 0; return 1; }
int watchlist_build(rc_client_t *c) { (void)c; abort(); }
int watchlist_count(void) { abort(); }
const char *watchlist_last_error(void) { abort(); }
int watchlist_serialize(unsigned char *o, size_t c, const char *h) { (void)o; (void)c; (void)h; abort(); }
const rc_client_game_t *rc_client_get_game_info(const rc_client_t *c) { (void)c; abort(); }
void rc_client_get_user_game_summary(const rc_client_t *c, rc_client_user_game_summary_t *s) { (void)c; (void)s; abort(); }
const char *rc_error_str(int r) { (void)r; abort(); }
static unsigned int rd32(const unsigned char *p)
{ return p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned int)p[3] << 24); }
static struct sockaddr_in me;
static int ask(sock_t tx, sock_t rx, const char *pkt, char *buf, size_t size)
{
    int n;
    assert(console_serve(tx, pkt, strlen(pkt), &me, NULL) == 1);
    n = (int)recv(rx, buf, size - 1, 0);
    assert(n > 0);
    buf[n] = '\0';
    return n;
}
int main(void)
{
    const char *hash = "0123456789abcdef0123456789abcdef";
    socklen_t ml = sizeof(me);
    sock_t rx = socket(AF_INET, SOCK_DGRAM, 0), tx = socket(AF_INET, SOCK_DGRAM, 0);
    struct timeval tv = {2, 0};
    const unsigned char *r = patch_data + 12;
    unsigned int crc = rd32(r), kind = rd32(r + 24);
    char serial[16] = "-", have[13], pkt[256], buf[2048], want[64];
    int len, n;

    memset(&me, 0, sizeof(me));
    me.sin_family = AF_INET;
    me.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    assert(bind(rx, (struct sockaddr *)&me, sizeof(me)) == 0);
    assert(getsockname(rx, (struct sockaddr *)&me, &ml) == 0);
    setsockopt(rx, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    memcpy(have, r + 4, 12);
    have[12] = 0;
    if (strlen(have) == 10)
        snprintf(serial, sizeof(serial), "%.4s_%.3s.%.2s", have, have + 5, have + 8);
    assert(patches_load() > 0);

    /* RAW1 names the kind the first record has. */
    snprintf(pkt, sizeof(pkt), "RAW1 %s %08X 127.0.0.1 %d", serial, crc, ntohs(me.sin_port));
    ask(tx, rx, pkt, buf, sizeof(buf));
    assert(strncmp(buf, "RAW1 OK ", 8) == 0 && atoi(buf + 8) >= 1);
    snprintf(want, sizeof(want), "\n%u ", kind);
    assert(strstr(buf, want) != NULL);
    /* The wrong checksum has none. */
    snprintf(pkt, sizeof(pkt), "RAW1 %s %08X 127.0.0.1 %d", serial, crc ^ 0x5A5A5A5Au, ntohs(me.sin_port));
    ask(tx, rx, pkt, buf, sizeof(buf));
    assert(strncmp(buf, "RAW1 OK 0", 9) == 0);

    /* A served 40-byte list. */
    memset(g_serve, 0x11, 40);
    g_serve_len = g_serve_list_len = 40;
    snprintf(g_serve_hash, sizeof(g_serve_hash), "%s", hash);

    /* RAQ1 with no kinds: the list alone, no mark. */
    snprintf(pkt, sizeof(pkt), "RAQ1 %s %s 127.0.0.1 %d", hash, serial, ntohs(me.sin_port));
    ask(tx, rx, pkt, buf, sizeof(buf));
    assert(strncmp(buf, "RAA1 OK 40 ", 11) == 0 && strstr(buf, "[patch]") == NULL);
    /* RAQ1 with the checksum and the kind: the RAX1 tail and the mark. */
    snprintf(pkt, sizeof(pkt), "RAQ1 %s %s 127.0.0.1 %d %08X %X", hash, serial, ntohs(me.sin_port), crc, 1u << kind);
    ask(tx, rx, pkt, buf, sizeof(buf));
    len = atoi(buf + 8);
    assert(strncmp(buf, "RAA1 OK ", 8) == 0 && len > 48 && strstr(buf, "Game [patch]") != NULL);
    assert(g_serve_len == len && rd32(g_serve + 40) == RA_PATCH_MAGIC && g_serve_patches == (len - 48) / 8);
    /* Checksum and kinds swapped: nothing matches, the list alone again. */
    snprintf(pkt, sizeof(pkt), "RAQ1 %s %s 127.0.0.1 %d %X %08X", hash, serial, ntohs(me.sin_port), 1u << kind, crc);
    n = ask(tx, rx, pkt, buf, sizeof(buf));
    (void)n;
    assert(strncmp(buf, "RAA1 OK 40 ", 11) == 0 && strstr(buf, "[patch]") == NULL);
    puts("ok");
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

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "Linux native linker test")
    def test_console_answers_raw1_and_raq1_over_the_wire(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / "wire.c", Path(tmp) / "wire"
            source.write_text(WIRE_TEST)
            command = ["cc", "-std=gnu99", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
            for path in (CLIENT, RC / "include", RC / "src", XERABORA / "protocol"):
                command.extend(["-I", str(path)])
            subprocess.run(command + [str(source), str(CLIENT / "patches.c"), str(CLIENT / "patch_data.c"),
                                      "-o", str(binary)], check=True, capture_output=True)
            result = subprocess.run([str(binary)], timeout=20, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
