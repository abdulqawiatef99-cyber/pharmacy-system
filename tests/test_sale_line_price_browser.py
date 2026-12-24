"""Changing a price on the sale screen (owner 23/12/2026): a press on the price in the line, for who has the right; Enter does it;
above the registered price the reason is asked in the same box; the shelf is changed only through the item's own price change.
Synthetic data only."""
import unittest
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.core import people
from app.core.clock import local_today
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

STAFF_PW = "Cashier-Pass-2026"

HEAD = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => {
    const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 }));
  });
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posQ');
  const cell = () => p.evaluate(() => { const c = document.querySelector('#posCart .c-price'); return { button: !!c.querySelector('button'), text: c.innerText.replace(/\s+/g, ' ').trim(), total: document.querySelector('#posCart .c-total').innerText }; });
  const dlg = () => p.evaluate(() => { const d = document.querySelector('.pricedlg'); return d && { price: d.querySelector('[name=p]').value, why: !d.querySelector('[data-why]').hidden, err: d.querySelector('.err').innerText, on: document.activeElement.name || '', shelf: !!d.querySelector('[data-shelf]'), back: !!d.querySelector('[data-back]') }; });
  const total = (t) => p.waitForFunction((t) => document.querySelector('#posCart .c-total')?.innerText === t, t);
  const gone = () => p.waitForSelector('.pricedlg', { state: 'detached' });
  const press = async (text) => { await p.keyboard.type(text); await p.keyboard.press('Enter'); };
  await p.fill('#posQ', 'Pending'); await p.waitForSelector('#posRes [data-add]'); await p.keyboard.press('Enter'); await total('90.00');
"""
TAIL = r"""
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

OWNER = HEAD + r"""
  const out = { first: await cell() };
  await p.click('#posCart .c-price button'); out.open = await dlg();
  await press('0'); await p.waitForSelector('.pricedlg .err:not([hidden])'); out.zero = await dlg();
  await p.fill('.pricedlg [name=p]', '59.99'); await p.keyboard.press('Enter');
  await p.waitForFunction(() => /60\.00/.test(document.querySelector('.pricedlg .err').innerText)); out.cost = await dlg();
  await p.fill('.pricedlg [name=p]', '٩٥٫٥'); await p.keyboard.press('Enter');
  await p.waitForSelector('.pricedlg [data-why]:not([hidden])'); out.above = await dlg(); out.kept = await cell();
  await press('سعر جديد'); await total('95.50'); await gone();
  out.changed = await cell(); out.focus = await p.evaluate(() => document.activeElement.id);
  // a discount on top of it is counted on the new price
  await p.fill('#posCart [data-disc]', '10'); await p.keyboard.press('Tab'); await total('85.95');
  await p.fill('#posCart [data-disc]', '0'); await p.keyboard.press('Tab'); await total('95.50');
  // the registered price again
  await p.click('#posCart .c-price button'); out.again = await dlg(); await p.click('.pricedlg [data-back]'); await total('90.00'); await gone();
  out.back = await cell();
  // the shelf only through the item's own price change
  await p.click('#posCart .c-price button'); await p.click('.pricedlg [data-shelf]'); await p.waitForSelector('dialog[open] [data-qprice]');
  await p.keyboard.press('Escape'); await p.waitForSelector('dialog[open]', { state: 'detached' });
  await p.click('#posCart .c-price button'); await p.keyboard.press('Escape'); await gone(); out.esc = await cell();
  await p.click('#posCart .c-price button'); await press('80'); await total('80.00'); await gone();
  await p.keyboard.press('F9'); await p.waitForSelector('#posSafety input, #saleDone');
  await p.evaluate(() => document.querySelectorAll('#posSafety input').forEach((i) => { i.value = 'تمت المراجعة'; i.dispatchEvent(new Event('input', { bubbles: true })); }));
  if (await p.$('#posConfirm')) await p.click('#posConfirm');
  await p.waitForSelector('#saleDone');
  const id = await p.evaluate(async () => (await (await fetch('/api/sales')).json())[0].id);
  await p.goto(base + '/#/sales/' + id); await p.waitForSelector('.price-changed');
  out.page = await p.evaluate(() => document.querySelector('.price-changed').closest('td').innerText.replace(/\s+/g, ' '));
  console.log(JSON.stringify(out));
""" + TAIL

CASHIER = HEAD + r"""
  console.log(JSON.stringify({ cell: await cell() }));
""" + TAIL


@needs_browser
class TestThePriceOnTheSaleScreen(APICase):
    def setUp(self):
        super().setUp()
        CashDrawer(self.db).open(self.ctx, 50000)
        people.add_user(self.db, self.ctx, username="cashier", full_name="كاشير", password=STAFF_PW, role_code="assistant")
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Pending Price 30 tab", "pack_size": 3, "public_price": 9000})
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.item, "A", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=30, batch_id=b, movement_type="purchase", unit_cost=Decimal("20"))

    def test_the_owner_changes_it_for_this_invoice_alone(self):
        out = run_node(self, OWNER, "owner", OWNER_PW)
        self.assertEqual(out["first"], {"button": True, "text": "90.00", "total": "90.00"})
        self.assertEqual((out["open"]["price"], out["open"]["why"], out["open"]["on"], out["open"]["shelf"], out["open"]["back"]),
                         ("90.00", False, "p", True, False))
        self.assertTrue(out["zero"]["err"])
        self.assertIn("60.00", out["cost"]["err"])                                 # the lowest price that does not lose
        self.assertEqual((out["above"]["why"], out["above"]["on"]), (True, "why"))
        self.assertEqual(out["kept"]["total"], "90.00")                            # nothing changed before the reason
        self.assertEqual((out["changed"]["text"], out["changed"]["total"], out["focus"]), ("95.50 المسجل 90.00", "95.50", "posQ"))
        self.assertTrue(out["again"]["back"])
        self.assertEqual(out["back"], out["first"])
        self.assertEqual(out["esc"], out["first"])
        self.assertIn("سعر مُعدَّل", out["page"])
        self.assertIn("90.00", out["page"])
        self.assertEqual(self.db.one("SELECT public_price FROM items WHERE id=?", (self.item,))["public_price"], 9000)

    def test_without_the_right_the_price_is_only_read(self):
        self.assertEqual(run_node(self, CASHIER, "cashier", STAFF_PW)["cell"], {"button": False, "text": "90.00", "total": "90.00"})


if __name__ == "__main__":
    unittest.main()
