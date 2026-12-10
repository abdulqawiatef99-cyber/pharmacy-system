"""Emoji map v6b: the switch going off gives the screen its own text back (Codex P1 on #782).

The page starts with the symbols on (the default) before the person's own settings arrive from the server. For a
person who turned them off, the pass had already taken symbols out of the text and the titles, and nothing put them
back. Now every text and attribute the pass rewrites keeps its original, and the switch going off restores it —
only where the text is still what the pass wrote, so a text the screen changed since is never replaced by an old one.

Synthetic data only."""
import json

from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(() => fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json',
      'X-Requested-With': 'pharm' }, body: JSON.stringify({ emoji: 'off' }) }));
  await p.evaluate(() => localStorage.clear());        // a fresh browser: the page starts with the default, «on»
  // three nodes on the page before app.js runs: the pass at its start (the default, on) rewrites them, then the
  // person's own setting (off) arrives from the server
  await p.addInitScript(() => {
    const put = () => {
      if (!document.body || document.getElementById('emojiProbe')) return;
      const d = document.createElement('div');
      d.id = 'emojiProbe';
      d.innerHTML = '<span id="t1">🙈 مخفي</span><button id="t2" title="🪙 فكة">x</button><span id="t3">🤝 تعاقد</span>';
      document.body.appendChild(d);
    };
    new MutationObserver(put).observe(document, { childList: true, subtree: true });
  });
  await p.goto(base + '/#/home'); await p.reload();      // a new document: the init script runs on it
  const atStart = await p.evaluate(() => ({ t1: document.getElementById('t1')?.textContent,
      t2: document.getElementById('t2')?.getAttribute('title'), emoji: document.documentElement.dataset.emoji }));
  // the screen changes one text after the pass rewrote it, before the setting arrives
  await p.evaluate(() => { const n = document.getElementById('t3'); if (n) n.firstChild.nodeValue = 'نص الشاشة الجديد'; });
  await p.waitForFunction(() => document.documentElement.dataset.emoji === 'off', null, { timeout: 15000 });
  await p.waitForTimeout(200);
  const off = await p.evaluate(() => ({ t1: document.getElementById('t1').textContent,
      t2: document.getElementById('t2').getAttribute('title'), t3: document.getElementById('t3').textContent,
      fb: document.getElementById('fbBtn')?.textContent || null }));
  console.log(JSON.stringify({ atStart, off })); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestSwitchOffGivesTheTextBack(APICase):
    def test_the_screen_reads_as_the_source_wrote_it(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        dump = json.dumps(out, ensure_ascii=False)
        # the pass ran at the start with the default (on): the symbols outside the ten were taken out
        if out["atStart"]["emoji"] == "on" and out["atStart"]["t1"] is not None:
            self.assertEqual((out["atStart"]["t1"], out["atStart"]["t2"]), (" مخفي", " فكة"), dump)
        # the person's own setting is off: the text and the title read as the source wrote them
        self.assertEqual(out["off"]["t1"], "🙈 مخفي", dump)
        self.assertEqual(out["off"]["t2"], "🪙 فكة", dump)
        # a text the screen changed after the pass is the screen's: never replaced by the old one
        self.assertEqual(out["off"]["t3"], "نص الشاشة الجديد", dump)
        # «ملاحظة» keeps its 💬 in both modes (the top bar keeps its width, so the tour keeps its place)
        if out["off"]["fb"] is not None:
            self.assertIn("💬", out["off"]["fb"], dump)
