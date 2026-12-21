"""Two Codex P2s on the camera card, both measured in Chromium with a fake camera (no picture file: the browser's
own fake device draws the frames, so nothing is committed and scripts/check_secrets.py has no image to block).

885: two quick presses on the camera button opened two cards. The second press must change nothing, and each
attempt owns only its own stream, so the end of one can never stop another's.

887: the reader stops itself after ten seconds with no code. The preview then stayed open and could never read
again. The card must say the time is up and offer «امسح مرة أخرى», which starts a new reading on the camera it
already has open - a live preview, never a dead one.

And the control is a button like the scan control was: a double tap on it must start one reader, not two. Two
readers on one stream means the first is never stopped, and its onCode can still reach the screen after the card
has closed - the same defect as 885, moved from the scan control to the restart control.
"""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.test_api import APICase
from tests.pos_browser import run_node

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  // the browser's own fake camera: a stream that plays but never holds a barcode, so the reader's ten seconds run
  // out for real instead of being simulated by the test
  const b = await chromium.launch({ args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] });
  const ctx = await b.newContext({ viewport: { width: 390, height: 650 } });
  const p = await ctx.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posCam');
  // every start of a reading is counted, and the card's own state is read from what the screen shows
  await p.evaluate(() => {
    const real = globalThis.PharmBarcode.watch.bind(globalThis.PharmBarcode);
    globalThis.__watch = 0;
    globalThis.PharmBarcode.watch = (...a) => { globalThis.__watch++; return real(...a); };
  });
  const card = () => p.evaluate(() => {
    const d = document.querySelector('dialog.scan-dialog');
    const v = d && d.querySelector('video');
    const again = d && d.querySelector('[data-again]');
    return {
      dialogs: document.querySelectorAll('dialog.scan-dialog').length,
      watches: globalThis.__watch,
      open: !!d,
      againVisible: !!again && !again.hidden,
      againText: again ? again.textContent : '',
      hint: d ? (d.querySelector('[data-hint]') || {}).textContent || '' : '',
      tracks: v && v.srcObject ? v.srcObject.getVideoTracks().map((t) => t.readyState) : null,
    };
  });

  // 885: two presses in the same tick, as a quick double tap on the phone
  await p.evaluate(() => { const btn = document.querySelector('#posCam'); btn.click(); btn.click(); });
  await p.waitForTimeout(1200);
  const twice = await card();

  // the card closes as usual, and the next press opens a new one: idempotent is not stuck
  await p.click('dialog.scan-dialog [data-stop]');
  await p.waitForTimeout(250);
  const closed = await card();
  await p.click('#posCam');
  await p.waitForTimeout(1000);
  const reopened = await card();

  // 887: a camera that sees no code. Halfway through the reader's ten seconds the frame really is unreadable and
  // the reader is still running: what the card says then decides whether a separate "unreadable" line has a path
  await p.waitForTimeout(4000);
  const midway = await card();
  await p.waitForTimeout(7500);
  const timedOut = await card();
  // two presses on the control in the same tick, as a quick double tap: one reader, one stream
  const restart = await p.evaluate(async () => {
    const d = document.querySelector('dialog.scan-dialog');
    const before = globalThis.__watch;
    const btn = d.querySelector('[data-again]');
    btn.click(); btn.click();
    await new Promise((r) => setTimeout(r, 900));
    const v = d.querySelector('video');
    return {
      before,
      watches: globalThis.__watch,
      againHidden: btn.hidden,
      hint: d.querySelector('[data-hint]').textContent,
      tracks: v.srcObject ? v.srcObject.getVideoTracks().map((t) => t.readyState) : null,
    };
  });
  console.log(JSON.stringify({ twice, closed, reopened, midway, timedOut, restart }));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


_RUN = {}


@needs_browser
class TestTheCameraCardOpensOnceAndCanReadAgain(APICase):
    def setUp(self):
        super().setUp()
        from app.sales.service import Sales
        Sales(self.db).create(self.ctx)
        # one browser run for the whole class: every case here reads the same card's states, and a run per test
        # would spend a minute repeating them
        if "out" not in _RUN:
            _RUN["out"] = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.out = _RUN["out"]

    def test_two_quick_presses_open_one_card_and_one_reading(self):
        o = self.out["twice"]
        self.assertEqual(o["dialogs"], 1, o)                 # one card, not two over each other
        self.assertEqual(o["watches"], 1, o)                 # and one reading, so no attempt can end another
        self.assertEqual(o["tracks"], ["live"], o)           # the one stream it owns is running

    def test_the_card_still_closes_and_the_next_press_opens_a_new_one(self):
        self.assertEqual(self.out["closed"]["dialogs"], 0, self.out["closed"])
        self.assertIsNone(self.out["closed"]["tracks"], self.out["closed"])
        o = self.out["reopened"]
        self.assertEqual(o["dialogs"], 1, o)
        self.assertEqual(o["watches"], 2, o)                 # a new reading for the new card
        self.assertEqual(o["tracks"], ["live"], o)

    def test_an_unreadable_frame_while_the_reader_runs_keeps_the_idle_line(self):
        """Settles which hint a merely unreadable frame produces: the reader does not report it at all, so the card
        keeps the idle line while it is still reading. The only stop message is the time-up one, which is why the
        card has no separate "unreadable" branch (it would be a line no path reaches)."""
        o = self.out["midway"]
        self.assertEqual(o["hint"], "قرّب الكود من الكادر وثبّت الهاتف", o)
        self.assertEqual(o["tracks"], ["live"], o)           # the reader is still running on a live stream
        self.assertFalse(o["againVisible"], o)               # and nothing says it has stopped

    def test_the_ten_second_stop_says_so_and_leaves_a_live_preview(self):
        o = self.out["timedOut"]
        self.assertTrue(o["open"], o)                        # the card is still there, not a dead preview
        self.assertEqual(o["tracks"], ["live"], o)           # the camera is still on and showing
        self.assertTrue(o["againVisible"], o)                # and there is a way to read again
        self.assertIn("امسح مرة أخرى", o["againText"], o)
        self.assertIn("انتهى وقت القراءة", o["hint"], o)

    def test_the_control_starts_a_new_reading_on_the_same_open_camera(self):
        o = self.out["restart"]
        self.assertEqual(o["watches"], o["before"] + 1, o)   # a second reading really started
        self.assertTrue(o["againHidden"], o)                 # the control goes while the reader runs
        self.assertEqual(o["hint"], "قرّب الكود من الكادر وثبّت الهاتف", o)
        self.assertEqual(o["tracks"], ["live"], o)           # same stream, still open: no second permission ask

    def test_a_double_press_on_the_restart_starts_one_reader_and_one_track(self):
        """The restart control is a button too: two presses in one tick must leave one reader on one stream. Two
        readers means the first is never stopped, and its onCode can still reach the screen after the card closed."""
        o = self.out["restart"]
        self.assertEqual(o["watches"], o["before"] + 1, o)   # one reader started, not two
        self.assertEqual(len(o["tracks"] or []), 1, o)       # one track on the one stream
        self.assertEqual(o["tracks"], ["live"], o)
