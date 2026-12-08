"""xeRAbora 2.3.0 network gamepad: the engine's RAM1 and RAJ1 wire, and the PAD tab."""
import json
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
            subprocess.run(command + [str(source), str(CLIENT / "patches.c"), str(CLIENT / "patch_data.c"), "-o", str(binary)], check=True, capture_output=True)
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
        settings_fn = self.webui[
            self.webui.index("static int serve_settings("):
            self.webui.index("static void send_all(")
        ]
        self.assertIn('if (strncmp(req, "POST /pad", 9) == 0)', settings_fn)
        self.assertEqual(self.webui.count("/pad"), 1)
        self.assertEqual(self.webui.count("serve_settings("), 2)

        serve_fn = self.webui[
            self.webui.index("void webui_serve("):
            self.webui.index("void webui_push(")
        ]
        post_branch = serve_fn[serve_fn.index('if (strncmp(req, "POST ", 5) == 0) {'):]
        guard = post_branch.index("if (from.sin_addr.s_addr != htonl(INADDR_LOOPBACK)) {")
        guard_return = post_branch.index("return;", guard)
        dispatch = post_branch.index("serve_settings(c, req, body + 4, client)")
        self.assertLess(guard, guard_return)
        self.assertLess(guard_return, dispatch)

    @unittest.skipUnless(shutil.which("node"), "Node runtime test")
    def test_pad_tab_queues_in_flight_taps_and_clears_hidden_gamepad(self):
        lines = self.page.splitlines()
        start = next(i for i, line in enumerate(lines) if "27-pad.js" in line)
        end = next(i for i, line in enumerate(lines) if "90-app.js" in line)
        pad_js = "".join(json.loads(line.strip()) for line in lines[start:end] if line.strip())

        driver = r"""
const assert = require('assert');
const listeners = { win: {}, doc: {} };
function addListener(target, ev, fn) {
  if (!target[ev]) target[ev] = [];
  target[ev].push(fn);
}
function fire(target, ev, event) {
  for (const fn of target[ev] || []) fn(event);
}
const posted = [];
const inflight = [];
let rafCb = null;
let beatCb = null;
let leftStickMove = null;
let pads = [];

function useRef(init) { return { current: init }; }
function useState(init) { return [init, () => {}]; }
const cleanups = [];
function useEffect(fn) {
  const cleanup = fn();
  if (typeof cleanup === 'function') cleanups.push(cleanup);
}
function html(_s, ...vals) {
  for (let i = 0; i < vals.length; i++) {
    if (vals[i] === PadStick && typeof vals[i + 1] === 'number' && vals[i + 1] < 50)
      leftStickMove = vals[i + 3];
  }
  return vals;
}
const Fragment = 'Fragment';
const Eyebrow = 'Eyebrow';
const PAD_ART = '';
const S = { state: { value: { console: { connected: true, ip: '192.0.2.10' } } } };
const t = s => s;
function removeListener(target, ev, fn) {
  if (target[ev]) target[ev] = target[ev].filter(listener => listener !== fn);
}
const window = {
  addEventListener: (ev, fn) => addListener(listeners.win, ev, fn),
  removeEventListener: (ev, fn) => removeListener(listeners.win, ev, fn),
};
const document = {
  hidden: false,
  activeElement: { tagName: 'BODY' },
  addEventListener: (ev, fn) => addListener(listeners.doc, ev, fn),
  removeEventListener: (ev, fn) => removeListener(listeners.doc, ev, fn),
};
const navigator = { getGamepads: () => pads };
const requestAnimationFrame = fn => { rafCb = fn; return 1; };
const cancelAnimationFrame = () => {};
const setInterval = fn => { beatCb = fn; return 1; };
const clearInterval = () => {};
function postForm(url, body) {
  assert.strictEqual(url, '/pad');
  posted.push({ seq: body.seq, b: body.b, lx: body.lx, ly: body.ly, rx: body.rx, ry: body.ry });
  return new Promise(resolve => inflight.push(() => resolve({ sent: true })));
}
const flush = () => new Promise(r => setImmediate(r));
async function drain() {
  while (inflight.length) {
    inflight.shift()();
    await flush();
  }
}

""" + pad_js + r"""
(async () => {
  PadTab();
  assert(beatCb && rafCb && leftStickMove);
  // The renderer normally mounts this child component; mount it explicitly
  // so its pointer-release and focus-loss handlers are exercised here.
  PadStick({ x: 0, y: 0, onMove: leftStickMove });

  // 1. A quick press + release during an in-flight POST must deliver both.
  beatCb();
  assert.strictEqual(posted.length, 1);
  assert.strictEqual(posted[0].b, 0);
  fire(listeners.win, 'keydown', { code: 'KeyZ', preventDefault: () => {} });
  fire(listeners.win, 'keyup', { code: 'KeyZ', preventDefault: () => {} });
  await drain();
  assert.deepStrictEqual(
    posted.map(p => [p.seq, p.b]),
    [[1, 0], [2, PAD_BITS.cross], [3, 0]]
  );

  // 1b. A held key must still release after focus moves into a form control.
  posted.length = 0;
  document.activeElement = { tagName: 'BODY' };
  fire(listeners.win, 'keydown', { code: 'KeyZ', preventDefault: () => {} });
  await drain();
  document.activeElement = { tagName: 'SELECT' };
  fire(listeners.win, 'keyup', { code: 'KeyZ', preventDefault: () => {} });
  await drain();
  assert.deepStrictEqual(posted.map(p => p.b), [PAD_BITS.cross, 0]);
  document.activeElement = { tagName: 'BODY' };

  // 2. Stick-only moves during an in-flight POST coalesce into the tail.
  posted.length = 0;
  beatCb();
  assert.strictEqual(posted.length, 1);
  leftStickMove(0.3, 0);
  leftStickMove(0.6, 0);
  leftStickMove(1.0, 0);
  await drain();
  assert.deepStrictEqual(posted.map(p => p.lx), [0x80, 255]);
  leftStickMove(0, 0);
  await drain();

  // 2b. Window blur releases a deflected on-screen stick.
  posted.length = 0;
  pads = [];
  rafCb();
  await drain();
  leftStickMove(1, 0);
  await drain();
  assert.strictEqual(posted[posted.length - 1].lx, 255);
  posted.length = 0;
  fire(listeners.win, 'blur');
  await drain();
  assert.deepStrictEqual(
    [posted[0].lx, posted[0].ly, posted[0].rx, posted[0].ry],
    [0x80, 0x80, 0x80, 0x80]
  );

  // 3. Window blur clears keyboard/screen but keeps visible gamepad; hidden tab clears gamepad too.
  posted.length = 0;
  pads = [{ id: 'pad0', buttons: [{ pressed: true }], axes: [1, 0, 0, 0] }];
  rafCb();
  fire(listeners.win, 'keydown', { code: 'KeyA', preventDefault: () => {} });
  await drain();
  assert.deepStrictEqual(posted.map(p => [p.b, p.lx]), [
    [PAD_BITS.cross, 255],
    [PAD_BITS.cross | PAD_BITS.square, 255],
  ]);

  posted.length = 0;
  document.hidden = false;
  fire(listeners.win, 'blur');
  await drain();
  assert.strictEqual(posted.length, 1);
  assert.strictEqual(posted[0].b, PAD_BITS.cross);
  assert.strictEqual(posted[0].lx, 255);

  posted.length = 0;
  document.hidden = true;
  fire(listeners.doc, 'visibilitychange');
  await drain();
  assert.strictEqual(posted.length, 1);
  assert.deepStrictEqual([posted[0].b, posted[0].lx, posted[0].ly, posted[0].rx, posted[0].ry], [0, 0x80, 0x80, 0x80, 0x80]);

  // 4a. Closing PAD discards queued presses and still leaves a final neutral.
  posted.length = 0;
  beatCb(); // neutral POST remains in flight
  fire(listeners.win, 'keydown', { code: 'KeyZ', preventDefault: () => {} });
  fire(listeners.win, 'keyup', { code: 'KeyZ', preventDefault: () => {} });
  for (const cleanup of cleanups.slice().reverse()) cleanup();
  cleanups.length = 0;
  await drain();
  assert.deepStrictEqual(posted.map(p => p.b), [0, 0]);

  // 4b. If a press is already in flight, cleanup must queue its release.
  posted.length = 0;
  PadTab();
  PadStick({ x: 0, y: 0, onMove: leftStickMove });
  fire(listeners.win, 'keydown', { code: 'KeyZ', preventDefault: () => {} });
  fire(listeners.win, 'keyup', { code: 'KeyZ', preventDefault: () => {} });
  for (const cleanup of cleanups.slice().reverse()) cleanup();
  cleanups.length = 0;
  await drain();
  assert.deepStrictEqual(posted.map(p => p.b), [PAD_BITS.cross, 0]);
  console.log('ok');
})().catch(err => { console.error(err); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "pad_test.js"
            script.write_text(driver, encoding="utf-8")
            result = subprocess.run(["node", str(script)], check=True, timeout=10, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_c_string_pieces_stay_short(self):
        longest = max(len(line) for line in self.page.splitlines())
        self.assertLess(longest, 12000)


if __name__ == "__main__":
    unittest.main()
