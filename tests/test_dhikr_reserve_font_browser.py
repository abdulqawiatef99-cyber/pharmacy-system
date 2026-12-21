"""The dhikr strip keeps exactly its own room when the person changes the font size (review of v2, PR 855).

The strip stands on the top edge and its box is in em, so it grows with the font. The room the page gives it
(`--dhikr-h`, read from the strip) was read once at render, so Ctrl+/Ctrl- left it behind: measured in Chrome on
develop before the fix, the strip hung 2.16px over the header at «كبير» and 4.39px at «أكبر», and left a 2.33px slit
over the header at «صغير» that the scrolled page showed through. The strip is observed now, and the room is read again
whenever its box changes.

Measured here at all four font steps, on the real screen, through the app's own Ctrl+/Ctrl- keys.
"""
import json
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.core import staff_ui
from app.inventory import service as inventory
from app.purchasing.service import Purchasing
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const measure = () => p.evaluate(() => {
    const b = (sel) => { const el = document.querySelector(sel);
      if (!el) return null; const r = el.getBoundingClientRect();
      return { top: Math.round(r.top * 100) / 100, bottom: Math.round(r.bottom * 100) / 100,
               h: Math.round(r.height * 100) / 100 }; };
    const bar = b('#dhikrBar'), top = b('#topbar');
    const padTop = parseFloat(getComputedStyle(document.body).paddingTop) || 0;
    return { dhikrVar: getComputedStyle(document.body).getPropertyValue('--dhikr-h').trim(),
             bodyPadTop: Math.round(padTop * 100) / 100, bar, topbar: top,
             rootFont: getComputedStyle(document.documentElement).fontSize,
             fontStep: document.documentElement.dataset.font,
             overlap: bar && top ? Math.round((bar.bottom - top.top) * 100) / 100 : null };
  });
  const settle = async () => { await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d))));
    await p.waitForTimeout(250); await p.evaluate(() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d)))); };
  const fontNow = () => p.evaluate(() => document.documentElement.dataset.font);
  const order = ['s', 'm', 'l', 'xl'];
  const goTo = async (target) => {
    for (let i = 0; i < 8; i++) {
      const now = await fontNow();
      if (now === target) return true;
      await p.keyboard.press(order.indexOf(target) > order.indexOf(now) ? 'Control+Equal' : 'Control+Minus');
      await p.waitForTimeout(450);
    }
    return (await fontNow()) === target;
  };
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#dhikrBar .dhikr-line', { timeout: 15000 });
  await p.waitForSelector('#topbar', { timeout: 8000 });
  await p.click('h1, #app', { position: { x: 5, y: 5 } }).catch(() => {});
  await settle();
  const out = { reached: {} };
  for (const step of order) {
    out.reached[step] = await goTo(step);
    await settle();
    out[step] = await measure();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheStripKeepsItsRoom(APICase):
    def setUp(self):
        super().setUp()
        sale = Sales(self.db)
        sale_id = sale.create(self.ctx)
        purchase = Purchasing(self.db, self.s)
        supplier = catalog.create_supplier(self.db, self.ctx, name="Synthetic Supplier")
        purchase.create_manual(self.ctx, supplier_id=supplier)
        far = (date.today() + timedelta(days=730)).isoformat()
        for i in range(3):
            item = catalog.create_item(self.db, self.ctx, {"name_en": f"Font Item {i:02}", "pack_size": 2,
                                                          "public_price": 1000})
            with self.db.transaction():
                batch = inventory.get_or_create_batch(self.db, self.ctx, item, "B1", far)
                inventory.post_movement(self.db, self.ctx, item_id=item, qty_delta=20, batch_id=batch,
                                        movement_type="purchase", unit_cost=Decimal("5"))
            sale.add_line(self.ctx, sale_id, item, packs=1)
        staff_ui.save(self.db, self.ctx, {"dhikr_on": True})

    def test_the_header_sits_under_the_strip_at_every_font_size(self):
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        for step in ("s", "m", "l", "xl"):
            self.assertTrue(out["reached"][step], f"the font step {step} was never reached: {out}")
            m = out[step]
            self.assertIsNotNone(m["bar"], f"{step}: no dhikr strip {m}")
            self.assertIsNotNone(m["topbar"], f"{step}: no header {m}")
            # the strip's own room, exactly: no cover of the header and no slit over it
            self.assertGreaterEqual(m["overlap"], -0.5, f"{step}: a {m['overlap']}px slit over the header {m}")
            self.assertLessEqual(m["overlap"], 0.5, f"{step}: the strip hangs {m['overlap']}px over the header {m}")
            # the room the page reserves is the strip's height, whatever the font did to it
            self.assertAlmostEqual(m["bodyPadTop"], m["bar"]["h"], delta=0.5,
                                   msg=f"{step}: the page reserves {m['bodyPadTop']}px for a {m['bar']['h']}px strip {m}")
