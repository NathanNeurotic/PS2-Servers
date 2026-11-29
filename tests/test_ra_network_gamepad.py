"""xeRAbora 2.3.0 network gamepad: the engine's RAM1 and RAJ1 wire, and the PAD tab."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "vendor/retroachievements/xerabora/client/src"
RC = ROOT / "vendor/retroachievements/rcheevos"

# console.c is compiled on its own; everything it calls outside the gamepad
# and discovery paths is stubbed out and must never run here.
WIRE_TEST = r'''#include "console.c"
#include <assert.h>
#include <stdarg.h>
int config_games_path(char *o, size_t s) { (void)o; (void)s; return -1; }
void log_info(const char *f, ...) { (void)f; }
void log_warn(const char *f, ...) { (void)f; }
void log_error(const char *f, ...) { (void)f; }
int platform_thread_start(platform_thread_fn fn, void *a) { (void)fn; (void)a; abort(); }
int ra_load_game(rc_client_t *c, const char *h) { (void)c; (void)h; abort(); }
int ra_last_load_result(void) { abort(); }
int ra_game_summary(rc_client_t *c, char *t, size_t ts, unsigned *a, unsigned *b, unsigned *d)
{ (void)c; (void)t; (void)ts; (void)a; (void)b; (void)d; abort(); }
int watchlist_build(rc_client_t *c) { (void)c; abort(); }
int watchlist_count(void) { abort(); }
const char *watchlist_last_error(void) { abort(); }
int watchlist_serialize(unsigned char *o, size_t c, const char *h) { (void)o; (void)c; (void)h; abort(); }
const rc_client_game_t *rc_client_get_game_info(const rc_client_t *c) { (void)c; abort(); }
void rc_client_get_user_game_summary(const rc_client_t *c, rc_client_user_game_summary_t *s) { (void)c; (void)s; abort(); }
const char *rc_error_str(int r) { (void)r; abort(); }

int main(void)
{
    struct sockaddr_in me;
    socklen_t ml = sizeof(me);
    sock_t rx = socket(AF_INET, SOCK_DGRAM, 0), tx = socket(AF_INET, SOCK_DGRAM, 0);
    struct timeval tv = {2, 0};
    char buf[256];
    unsigned char axes[4] = {0x80, 0x10, 0xff, 0x80};
    int n;

    memset(&me, 0, sizeof(me));
    me.sin_family = AF_INET;
    me.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    assert(bind(rx, (struct sockaddr *)&me, sizeof(me)) == 0);
    assert(getsockname(rx, (struct sockaddr *)&me, &ml) == 0);
    setsockopt(rx, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    /* No console yet: nothing goes out. */
    assert(console_send_pad(1, 0x4000, axes) == 0);
    /* The menu's "RAM1" names the console and wants no answer. */
    assert(console_serve(tx, "RAM1 0", 6, &me, NULL) == 1);
    /* Buttons above 16 bits are dropped; every field is fixed-width hex. */
    assert(console_send_pad(0x1234, 0x14000, axes) == 1);
    n = (int)recv(rx, buf, sizeof(buf) - 1, 0);
    assert(n == 128); /* padded for the console's DMA receive (PROTOCOL.md) */
    buf[n] = '\0';
    assert(strncmp(buf, "RAJ1 00001234 4000 8010ff80", 27) == 0);
    puts("ok");
    return 0;
}
'''


class NetworkGamepadWireTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "Linux native linker test")
    def test_menu_hello_names_the_console_and_pad_state_is_fixed_width(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, binary = Path(tmp) / "pad.c", Path(tmp) / "pad"
            source.write_text(WIRE_TEST)
            command = ["cc", "-std=gnu99", "-ffunction-sections", "-fdata-sections", "-Wl,--gc-sections"]
            for path in (CLIENT, RC / "include", RC / "src", CLIENT.parent.parent / "protocol"):
                command.extend(["-I", str(path)])
            subprocess.run(command + [str(source), "-o", str(binary)], check=True, capture_output=True)
            result = subprocess.run([str(binary)], check=True, timeout=10, capture_output=True, text=True)
            self.assertEqual(result.stdout.strip(), "ok")


class NetworkGamepadPageTests(unittest.TestCase):
    def setUp(self):
        self.page = (CLIENT / "ui_page.c").read_text(encoding="utf-8")
        self.webui = (CLIENT / "webui.c").read_text(encoding="utf-8")

    def test_pad_tab_is_listed_and_routed(self):
        self.assertIn("const TABS = ['live', 'library', 'game', 'boards', 'pad', 'settings'];", self.page)
        self.assertIn("tab === 'pad' ? html`<${PadTab} />`", self.page)
        self.assertIn("function PadTab()", self.page)
        self.assertIn("postForm('/pad'", self.page)

    def test_drawing_keeps_its_attribution(self):
        self.assertIn("Tokyoship", self.page)
        notice = (CLIENT.parent / "ui/vendor/LICENSE.pad-art").read_text(encoding="utf-8")
        self.assertIn("creativecommons.org/licenses/by/3.0", notice)

    def test_pad_posts_stay_behind_the_loopback_check(self):
        # PS2-Servers keeps every POST, the gamepad included, to this PC.
        loopback = self.webui.index("if (from.sin_addr.s_addr != htonl(INADDR_LOOPBACK)) {")
        self.assertNotIn('"POST /pad "', self.webui[loopback - 200:loopback + 200])
        self.assertIn('strncmp(req, "POST /pad", 9) == 0', self.webui)

    def test_c_string_pieces_stay_short(self):
        longest = max(len(line) for line in self.page.splitlines())
        self.assertLess(longest, 12000)


if __name__ == "__main__":
    unittest.main()
