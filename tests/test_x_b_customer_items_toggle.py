"""Owner request 2/12 (idea 19): the chosen customer's items on the sale screen are shown and hidden by a button.
Shown by default (as before); the choice is remembered on this PC, like the sale screen's other view choices."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const item = (name) => ({ item_id: 'x-' + name, name_en: name, name_ar: null, pack_size: 1, base_unit: 'unit',
    is_service: 0, times: 1, last_qty: 1, add_qty: 1, stock: 5, in_stock: true, refill_due: null, refill_days_left: null });
  await p.route('**/api/customers/*/usual', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ items: [item('First Item'), item('Second Item')] }) }));
  const open = async () => {
    await p.goto(base + '/#/pos');
    await p.waitForSelector('#posCust');
    await p.waitForTimeout(700);                                 // the first-run tour: «تخطّي»
    if (await p.locator('[data-tour-go=skip]').count()) await p.locator('[data-tour-go=skip]').click();
  };
  const shown = () => p.locator('#posUsual [data-usual]').count();
  const out = {};
  await open();
  await p.locator('#posCust').fill('عميل');
  await p.waitForSelector('#posCustRes [data-cust]');
  await p.locator('#posCustRes [data-cust]').first().click();
  await p.waitForSelector('#posUsual [data-usual]');
  out.first = await shown();                                     // shown by default, as before
  out.hasButton = await p.locator('#usualTgl').count();
  out.expanded = await p.locator('#usualTgl').getAttribute('aria-expanded').catch(() => null);
  if (out.hasButton) {
    await p.locator('#usualTgl').click();
    await p.waitForFunction(() => !document.querySelector('#posUsual [data-usual]'));
    out.hidden = await shown();
    out.hiddenLabel = await p.locator('#usualTgl').innerText();
    out.hiddenExpanded = await p.locator('#usualTgl').getAttribute('aria-expanded');
    await p.reload();                                            // remembered on this PC
    await p.waitForSelector('#usualTgl');
    out.afterReload = await shown();
    await p.locator('#usualTgl').click();
    await p.waitForSelector('#posUsual [data-usual]');
    out.again = await shown();
    out.shownLabel = await p.locator('#usualTgl').innerText();
    await p.locator('#posUsual [data-usual="0"]').click().catch(() => {});
  }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestCustomerItemsToggle(APICase):
    def test_button_hides_and_shows_the_customer_items(self):
        from app.sales.cash import CashDrawer
        from app.sales.service import Sales
        Sales(self.db).create_customer(self.ctx, name="عميل الأدوية", credit_limit=0)
        CashDrawer(self.db).open(self.ctx, 0)
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertEqual(out["first"], 2)
        self.assertEqual(out["hasButton"], 1, "no show/hide button for the customer's items")
        self.assertEqual(out["expanded"], "true")
        self.assertEqual(out["hidden"], 0)
        self.assertEqual(out["hiddenExpanded"], "false")
        self.assertEqual(out["afterReload"], 0, "the choice is not remembered on this PC")
        self.assertEqual(out["again"], 2)
        self.assertNotEqual(out["hiddenLabel"], out["shownLabel"])
        for word in ("زرار", "دوس"):
            self.assertNotIn(word, out["hiddenLabel"] + out["shownLabel"])


if __name__ == "__main__":
    import unittest
    unittest.main()
