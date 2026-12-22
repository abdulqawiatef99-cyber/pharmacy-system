"""Two Codex P2s on the camera card, measured in Chromium with a fake camera (no picture file: the browser's own
fake device draws the frames, so nothing is committed and scripts/check_secrets.py has no image to block).

885: two quick presses on the camera button opened two cards. The second press must change nothing, and each
attempt owns only its own stream, so the end of one can never stop another's.

887: the reader stops itself after ten seconds with no code. The preview then stayed open and could never read
again. The card must say the time is up and offer «امسح مرة أخرى», which starts a new reading on the camera it
already has open - a live preview, never a dead one.

And the control is a button like the scan control was: a double tap on it must start one reader, not two. Two
readers on one stream means the first is never stopped, and its onCode can still reach the screen after the card
has closed - the same defect as 885, moved from the scan control to the restart control.

Stability (review box, 22/12): every wait here is a condition with a generous ceiling, and no fixed sleep remains
anywhere in the file. The ten seconds are the reader's own, and the test waits for the stop it produces instead of
sleeping past it; the hints are recorded by an observer as they change, so a loaded machine cannot make the test
miss one or read it late. Nothing is asserted about how long anything took.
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
  // every start of a reading is counted, every hint the card shows is recorded as it changes (so a slow machine
  // cannot make the test miss one), and the card's own state is read from what the screen shows
  await p.evaluate(() => {
    const real = globalThis.PharmBarcode.watch.bind(globalThis.PharmBarcode);
    globalThis.__watch = 0;
    globalThis.PharmBarcode.watch = (...a) => { globalThis.__watch++; return real(...a); };
    globalThis.__hints = [];
    const rec = (el) => {
      if (el && el.matches && el.matches('[data-hint]') && globalThis.__hints.at(-1) !== el.textContent) globalThis.__hints.push(el.textContent);
    };
    new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === 'characterData') {
          const host = m.target.parentElement;
          rec(host);
        }
        // the card writes its hint with textContent, which replaces the text node: the element is the change's target
        if (m.type === 'childList') rec(m.target);
        m.addedNodes.forEach((n) => {
          rec(n);
          if (n.querySelectorAll) n.querySelectorAll('[data-hint]').forEach(rec);
        });
      }
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
  });
  const card = () => p.evaluate(() => {
    const d = document.querySelector('dialog.scan-dialog');
    const v = d && d.querySelector('video');
    const again = d && d.querySelector('[data-again]');
    return {
      dialogs: document.querySelectorAll('dialog.scan-dialog').length,
      watches: globalThis.__watch,
      hints: globalThis.__hints.slice(),
      open: !!d,
      againVisible: !!again && !again.hidden,
      againText: again ? again.textContent : '',
      hint: d ? (d.querySelector('[data-hint]') || {}).textContent || '' : '',
      tracks: v && v.srcObject ? v.srcObject.getVideoTracks().map((t) => t.readyState) : null,
    };
  });
  // a condition with a generous ceiling: the result never depends on how fast this machine is
  const until = (fn, arg, timeout = 60000) => p.waitForFunction(fn, arg, { timeout, polling: 100 });

  // 885: two presses in the same tick, as a quick double tap on the phone
  await p.evaluate(() => { const btn = document.querySelector('#posCam'); btn.click(); btn.click(); });
  await until(() => globalThis.__watch >= 1);
  const twice = await card();

  // the card closes as usual, and the next press opens a new one: idempotent is not stuck
  await p.click('dialog.scan-dialog [data-stop]');
  await until(() => !document.querySelector('dialog.scan-dialog'));
  const closed = await card();
  await p.evaluate(() => { globalThis.__hints = []; });   // the second card's hints only
  await p.click('#posCam');
  await until(() => globalThis.__watch >= 2);
  await until(() => document.querySelectorAll('dialog.scan-dialog [data-hint]').length === 1);
  const reopened = await card();

  // 887: a camera that sees no code, so the reader's own ten seconds end it. The wait is on the stop the reader
  // produces (the control appears), never on a clock: on a loaded box it may take longer, and that is fine.
  await until(() => { const a = document.querySelector('dialog.scan-dialog [data-again]'); return !!a && !a.hidden; });
  const timedOut = await card();
  // two presses on the control in the same tick, as a quick double tap: one reader, one stream
  const restart = await p.evaluate(async () => {
    const d = document.querySelector('dialog.scan-dialog');
    const before = globalThis.__watch;
    const btn = d.querySelector('[data-again]');
    btn.click(); btn.click();
    return { before };
  });
  await until((before) => globalThis.__watch >= before + 1, restart.before);
  const after = await card();
  console.log(JSON.stringify({ twice, closed, reopened, timedOut,
    restart: { ...restart, ...after, againHidden: !after.againVisible } }));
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
        keeps the idle line while it is still reading. Every hint the card showed is recorded as it changed, so the
        absence of the "unreadable" line is the measurement, not the timing of a read."""
        idle = "قرّب الكود من الكادر وثبّت الهاتف"
        o = self.out["reopened"]
        self.assertEqual(o["hints"], [idle], o)               # the idle line and nothing else while it reads
        self.assertEqual(o["tracks"], ["live"], o)            # the reader is still running on a live stream
        self.assertFalse(o["againVisible"], o)                # and nothing says it has stopped

    def test_the_ten_second_stop_says_so_and_leaves_a_live_preview(self):
        o = self.out["timedOut"]
        self.assertTrue(o["open"], o)                        # the card is still there, not a dead preview
        self.assertEqual(o["tracks"], ["live"], o)           # the camera is still on and showing
        self.assertTrue(o["againVisible"], o)                # and there is a way to read again
        self.assertIn("امسح مرة أخرى", o["againText"], o)
        self.assertIn("انتهى وقت القراءة", o["hint"], o)
        self.assertIn("انتهى وقت القراءة", " | ".join(o["hints"]), o)    # the record sees a hint that is rewritten
        self.assertNotIn("الكود غير مقروء", " | ".join(o["hints"]), o)   # the deleted line never appeared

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
