"""The convert dialog on a real Chromium: the item search, and the rule that an answer to older words can never
be picked after the text changes (Codex on #800, P2).

The screen numbers live in tests/test_shortage_book.py; this checks what the person actually taps.
Synthetic data only."""
from app.catalog import service as cat
from app.procurement import shortage_book as book
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/shortage-book');
  await p.waitForSelector('#sbk .sbk-list li[data-msg]', { timeout: 15000 });
  const skip = p.locator('text=تخطّي');
  if (await skip.count()) await skip.first().click();
  await p.click('.sbk-conv');
  await p.waitForSelector('#sbkQ');
  await p.fill('#sbkQ', 'بنادول');
  await p.waitForSelector('.sbk-pick', { timeout: 10000 });
  const first = await p.evaluate(() => document.querySelector('.sbk-pick').dataset.id);
  await p.click('.sbk-pick');
  const out = {};
  out.picked = await p.evaluate(() => ({ on: document.querySelectorAll('.sbk-pick.on').length,
                                         disabled: document.querySelector('#sbkGo').disabled }));
  // the words change: the old answer must leave the screen at once, so nothing stale can be tapped while the
  // answer to the new words is on its way
  await p.fill('#sbkQ', 'فيتامين');
  out.stale = await p.evaluate((old) => {
    const left = document.querySelectorAll('.sbk-pick');
    left.forEach((b) => { if (b.dataset.id === old) b.click(); });
    return { left: left.length, on: document.querySelectorAll('.sbk-pick.on').length,
             disabled: document.querySelector('#sbkGo').disabled };
  }, first);
  await p.waitForSelector('.sbk-pick', { timeout: 10000 });
  out.fresh = await p.evaluate(() => ({ text: document.querySelector('.sbk-pick').innerText.trim(),
                                        disabled: document.querySelector('#sbkGo').disabled }));
  await p.click('.sbk-pick');
  out.afterFreshPick = await p.evaluate(() => ({ on: document.querySelectorAll('.sbk-pick.on').length,
                                                 disabled: document.querySelector('#sbkGo').disabled }));
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestConvertDialog(APICase):
    def setUp(self):
        super().setUp()
        self.pan = cat.create_item(self.db, self.ctx, {"name_en": "Panadol 500 24 tab", "name_ar": "بنادول ٥٠٠",
                                                       "pack_size": 2, "public_price": 4000})
        self.vit = cat.create_item(self.db, self.ctx, {"name_en": "Vitamin D3 syrup", "name_ar": "شراب فيتامين د ٣",
                                                       "pack_size": 1, "public_price": 5000})
        book.post(self.db, self.s.upload_dir, self.ctx, "بنادول خلص من الرف", [])

    def test_an_older_answer_cannot_be_picked_after_the_words_change(self):
        r = run_node(self, SCREEN, "owner", OWNER_PW)
        self.assertEqual(r["picked"], {"on": 1, "disabled": False})     # a result picked: the button is open
        self.assertEqual(r["stale"]["left"], 0)                          # the old answer left the screen
        self.assertEqual(r["stale"]["on"], 0)                            # and nothing could be picked from it
        self.assertTrue(r["stale"]["disabled"])                          # the convert button is closed again
        self.assertIn("فيتامين", r["fresh"]["text"])                      # the answer to the new words
        self.assertTrue(r["fresh"]["disabled"])                          # shown, not picked
        self.assertEqual(r["afterFreshPick"], {"on": 1, "disabled": False})
