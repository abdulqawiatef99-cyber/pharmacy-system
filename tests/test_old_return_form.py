"""The form that takes back an item of an old E-Stock invoice: its quantity counts units, so it says how many a box holds,
and its field starts empty, as in the return of the program's own sale (typing 3 beside a 0 gave 30). Synthetic data only."""
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import run_node
from tests.test_estock_history_api import ApiBase
from tests.test_estock_returns import tables


def twenty_boxes():
    """Invoice 1 sold 20 boxes of 3 strips: a 30 typed by mistake is less than what was sold, and nothing refused it."""
    t = tables()
    t["Sales_header"][0].update({"total_bill_net": "635.0000", "bill_cash": "635.0000", "network_money": "0"})
    t["Branches_sales_details"][0].update({"amount": "20", "total_sell": "600.0000"})
    return t


FORM = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 390, height: 844 } });
  const errs = [];
  p.on('pageerror', (e) => errs.push(String(e)));
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
  await p.goto(base + '/#/estock/sale/1');
  await p.waitForSelector('#esRet');
  await p.click('#esRet');
  const field = p.locator('#esRetF [data-line="1"]');
  await field.waitFor();
  const out = { rows: await p.$$eval('#esRetF tbody tr', (trs) => trs.map((t) => t.cells[0].innerText.trim())), typed: [] };
  for (const x of [2, 8, 14, 20, 30, 44]) {                      // wherever the finger lands in the field
    await field.evaluate((i) => { i.value = i.defaultValue; });
    await field.click({ position: { x, y: 10 } });
    await p.keyboard.type('3');
    out.typed.push(await field.inputValue());
    await p.locator('#esRetF input[name=reason]').click();
  }
  await field.click();                                            // a second touch: what is typed replaces what was there
  await p.keyboard.type('2');
  out.again = await field.inputValue();
  await p.fill('#esRetF input[name=reason]', 'مرتجع عميل');
  const [res] = await Promise.all([p.waitForResponse((r) => r.url().endsWith('/return')), p.click('#esRetF button:not([type=button])')]);
  out.sent = JSON.parse(res.request().postData()).lines;
  out.wide = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  out.errs = errs;
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestOldReturnForm(ApiBase):
    TABLES = staticmethod(twenty_boxes)

    def test_the_lines_say_how_many_units_a_box_holds(self):
        for l in self.get("/api/estock/sales/1/return-lines")["lines"]:
            self.assertEqual(l["pack"], self.db.one("SELECT pack_size FROM items WHERE id=?", (l["item_id"],))["pack_size"])

    @needs_browser
    def test_what_is_typed_is_what_is_sent(self):
        packs = [self.db.one("SELECT pack_size FROM items WHERE id=?", (l["item_id"],))["pack_size"]
                 for l in self.get("/api/estock/sales/1/return-lines")["lines"]]
        self.assertTrue(any(n > 1 for n in packs), packs)
        out = run_node(self, FORM, "owner", OWNER_PW)
        self.assertEqual(out["typed"], ["3"] * 6)
        self.assertEqual((out["again"], out["sent"]), ("2", {"1": 2}))
        for text, n in zip(out["rows"], packs, strict=True):
            self.assertEqual(f"العلبة فيها {n} وحدة" in text, n > 1, text)
        self.assertEqual((out["errs"], out["wide"] <= 0), ([], True), out)
