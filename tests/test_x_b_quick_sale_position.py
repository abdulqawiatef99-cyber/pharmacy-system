"""Owner request 2/12 (idea 20): the quick sale sits under the invoice (as before) or above it; a setting of this
PC, changed from the quick-sale row itself. A new PC starts with it under the invoice."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  const where = () => p.evaluate(() => {
    const [search, cart, quick] = ['#posQ', '#posCart', '#posQuick'].map((s) => document.querySelector(s).getBoundingClientRect());
    return quick.top >= cart.bottom ? 'below' : quick.bottom <= cart.top && quick.top >= search.bottom ? 'above' : 'mixed';
  });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQuick .qbtn');
  await p.waitForTimeout(700);                                   // the first-run tour: «تخطّي»
  if (await p.locator('[data-tour-go=skip]').count()) await p.locator('[data-tour-go=skip]').click();
  out.first = await where();
  out.hasButton = await p.locator('#qkPos').count();
  if (out.hasButton) {
    out.toAbove = await p.locator('#qkPos').innerText();
    await p.locator('#qkPos').click();
    await p.waitForSelector('#posQuick .qbtn');
    out.moved = await where();
    out.toBelow = await p.locator('#qkPos').innerText();
    await p.reload();                                            // kept on this PC
    await p.waitForSelector('#posQuick .qbtn');
    out.afterReload = await where();
    await p.locator('#posQuick .qbtn').first().click();          // still sells from its new place
    await p.waitForFunction(() => document.querySelectorAll('table.cart [data-minus]').length === 1);
    out.sold = true;
    await p.locator('#qkTgl').click();
    await p.waitForSelector('#qkPos');
    await p.locator('#qkPos').click();
    await p.waitForSelector('#qkPos');
    out.back = await where();
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestQuickSalePosition(APICase):
    def test_quick_sale_above_or_under_the_invoice_per_pc(self):
        from datetime import date, timedelta
        from decimal import Decimal
        from app.catalog import service as cat
        from app.inventory import service as inv
        from app.sales.cash import CashDrawer
        it = cat.create_item(self.db, self.ctx, {"name_en": "Quick Place Item", "public_price": 1000, "quick_pin": 1})
        with self.db.transaction():
            bt = inv.get_or_create_batch(self.db, self.ctx, it, "B1", (date.today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=20, batch_id=bt, movement_type="purchase",
                              unit_cost=Decimal("5"))
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["first"], "below")                  # the default stays where it was
        self.assertEqual(out["hasButton"], 1, "no way to move the quick sale")
        self.assertEqual(out["moved"], "above")
        self.assertEqual(out["afterReload"], "above", "the place is not kept on this PC")
        self.assertTrue(out["sold"])
        self.assertEqual(out["back"], "below")
        self.assertIn("فوق الفاتورة", out["toAbove"])
        self.assertIn("تحت الفاتورة", out["toBelow"])


if __name__ == "__main__":
    import unittest
    unittest.main()
