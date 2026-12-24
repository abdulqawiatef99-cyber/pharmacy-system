"""The wheel rolls the page and never a number. Over the box being typed in, the browser takes a step off the number at every notch and keeps the page still, in silence: 8 notes of 200 read 7
and the drawer is 200 pounds short, 5,000.00 paid to a supplier reads 4,999.99, a price of 120.00 reads 119.99. Whoever types the last number of a long page and rolls down to its button meets it.
Invented figures."""
from app.catalog import service as cat
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, supplier, item] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  p.on('pageerror', (e) => { out.error = e.message; });
  await p.setViewportSize({ width: 1366, height: 500 });                       // every page here is longer than this
  const roll = async (name, url, sel, typed) => {
    await p.goto(base + url); await p.locator(sel).first().waitFor(); await p.waitForTimeout(400);
    const box = p.locator(sel).first();
    await box.scrollIntoViewIfNeeded(); await box.click(); await box.fill(typed);
    await p.evaluate(() => scrollBy(0, -200)); await p.waitForTimeout(100);     // room to roll down
    const b = await box.boundingBox(), at = () => p.evaluate(() => scrollY), was = await at();
    await p.mouse.move(b.x + 20, b.y + b.height / 2);
    await p.mouse.wheel(0, 60); await p.waitForTimeout(200);
    const after = { number: await box.inputValue(), rolled: (await at()) > was };
    await p.mouse.wheel(0, -60); await p.waitForTimeout(200);
    after.up = await box.inputValue();
    await p.keyboard.press('End'); await p.keyboard.type('1');                  // the cursor is still in it, and it is written in as before
    out[name] = [after.number, after.up, after.rolled, await box.inputValue()];
  };
  await roll('drawer', '/#/shift', '#shClose [data-d="20000"]', '8');
  await roll('expense', '/#/expenses', 'form input[name=a][type=number]', '250');
  await roll('supplier', `/#/suppliers/${supplier}`, 'form input[name=a][type=number]', '5000');
  await roll('price', `/#/items/${item}/edit`, '#priceIn', '120');
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestTheWheel(APICase):
    def test_a_number_that_was_typed_stays_as_it_was_typed(self):
        self.http_login()
        self.c.post("/api/cash/open", json={"opening_cash": 10000}, headers={"X-Requested-With": "pharm"})
        out = run_node(self, SCRIPT, "owner", OWNER_PW, cat.create_supplier(self.db, self.ctx, name="مورد تجربة", supplier_type="company"),
                       cat.create_item(self.db, self.ctx, {"name_en": "Probe Wheel 5 mg", "pack_size": 1, "public_price": 10000}))
        self.assertEqual(out, {"drawer": ["8", "8", True, "81"], "expense": ["250", "250", True, "2501"],
                               "supplier": ["5000", "5000", True, "50001"], "price": ["120", "120", True, "1201"]})
