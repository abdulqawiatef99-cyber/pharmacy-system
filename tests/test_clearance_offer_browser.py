"""«عرض التصريف» on a real Chromium: tick lines, a discount, the summary, the buyer's file; phone width; English.
Invented data only."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, lang, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async (l) => { const { user, organization } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
    await fetch('/api/me/prefs', { method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ lang: l }) }); }, lang);
  const errors = []; p.on('pageerror', (e) => errors.push(String(e)));
  await p.setViewportSize({ width: 1366, height: 900 });
  await p.goto(base + '/#/clearance'); await p.reload();
  await p.waitForSelector('#clOut [data-k]');
  const out = {};
  out.groups = await p.$$eval('#clOut [data-g]', (x) => x.map((s) => [s.dataset.g, s.querySelectorAll('[data-k]').length]));
  out.locked = await p.locator('#clXlsx').isDisabled();
  await p.fill('#clBp', '50');
  await p.click('[data-g=near] [data-all]');
  await p.waitForFunction(() => !document.querySelector('#clXlsx').disabled);
  out.near = await p.locator('#clSum').innerText();
  await p.fill('[data-g=slow] .clQty', '2');
  await p.locator('[data-g=slow] .clQty').blur();
  await p.waitForFunction(() => /^2$/m.test(document.querySelector('#clSum b').innerText) && !document.querySelector('#clXlsx').disabled);
  out.both = await p.locator('#clSum').innerText();
  const [dl] = await Promise.all([p.waitForEvent('download'), p.click('#clXlsx')]);
  out.file = dl.suggestedFilename();
  await p.fill('[data-g=slow] .clQty', '99');
  await p.locator('[data-g=slow] .clQty').blur();
  await p.waitForFunction(() => document.querySelector('#clSum').className === 'muted');
  await p.waitForTimeout(600);
  out.tooMany = await p.locator('#clSum').innerText();
  out.lockedAgain = await p.locator('#clXlsx').isDisabled();
  await p.fill('[data-g=slow] .clQty', '2'); await p.locator('[data-g=slow] .clQty').blur();
  await p.waitForFunction(() => !document.querySelector('#clXlsx').disabled);
  if (shot) await p.screenshot({ path: shot + '.png', fullPage: true });
  out.text = await p.locator('#app').innerText();
  await p.setViewportSize({ width: 390, height: 844 });
  await p.waitForTimeout(200);
  out.over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  if (shot) await p.screenshot({ path: shot + '-phone.png', fullPage: true });
  out.errors = errors;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestClearanceScreen(APICase):
    SHOT = ""

    def setUp(self):
        super().setUp()
        for name, price, qty, days in (("Zedocal 500 mg 20 tab", 10000, 6, 60), ("Norvexin 10 mg 30 tab", 6000, 5, 700)):
            item = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": price})
            with self.db.transaction():
                lot = inv.get_or_create_batch(self.db, self.ctx, item, "L1", (date.today() + timedelta(days=days)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, movement_type="opening", batch_id=lot,
                                  unit_cost=Decimal(price) * 7 / 1000, ref_type="test", ref_id=new_id())

    def test_the_offer_from_the_ticks_to_the_file(self):
        out = run_node(self, SCREEN, "owner", OWNER_PW, "ar", self.SHOT)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["groups"], [["near", 1], ["slow", 1], ["sweet", 0]])
        self.assertTrue(out["locked"] and out["lockedAgain"])
        self.assertIn("300.00", out["near"])                           # 6 boxes of 100.00 at 50%
        self.assertIn("خسارة", out["near"])                            # they cost 420.00
        self.assertIn("120.00", out["near"])
        self.assertIn("360.00", out["both"])
        self.assertIn("المتاح للعرض من «Norvexin 10 mg 30 tab» بهذه الصلاحية 5 علبة", out["tooMany"])
        self.assertEqual(out["file"], "عرض التصريف.xlsx")
        self.assertLessEqual(out["over"], 0)

    def test_the_english_screen(self):
        out = run_node(self, SCREEN, "owner", OWNER_PW, "en")
        self.assertEqual([x for x in out["text"].split("\n") if any("\u0600" <= c <= "\u06ff" for c in x)], [])
        self.assertIn("5 boxes to offer", out["tooMany"])
