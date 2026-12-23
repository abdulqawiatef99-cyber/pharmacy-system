"""A quantity typed on the line of an item sold by the piece, and F9 with the cursor still in it: the sale is finished at what
was typed. It used to begin with the old quantity while the new one was on its way: «عُدّلت الفاتورة أثناء الإتمام» or «مجموع
الدفع لا يساوي إجمالي الفاتورة» at every such sale, and when the new quantity was refused the sale was finished at the old one.
Now a refused or impossible quantity stops the press, which says why. Real browser, by the keyboard alone, synthetic item."""
from datetime import timedelta
from decimal import Decimal

from app.catalog import service as catalog
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, typed, press, field] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.evaluate(async () => { const { organization, user } = await (await fetch('/api/me')).json();
    localStorage.setItem(`tour:${organization.id}:${user.id}`, JSON.stringify({ all: 1 })); });
  const said = []; await p.exposeFunction('said', (t) => said.push(t));
  await p.goto(base + '/#/pos'); await p.waitForSelector('#posCart tbody tr ' + field);
  await p.evaluate(() => { const t = document.querySelector('#toast'); new MutationObserver(() => { if (!t.hidden) said(t.innerText); }).observe(t, { attributes: true, childList: true, characterData: true, subtree: true }); });
  const out = { said }, sold = () => p.waitForSelector('#saleDone', { timeout: 2500 }).then(() => true, () => false);
  await p.locator('#posCart tbody tr ' + field).click(); await p.keyboard.type(typed, { delay: 40 });
  if (press === 'leave') { await p.evaluate(() => { location.hash = '#/home'; }); await p.waitForTimeout(1200); console.log(JSON.stringify(out)); await b.close(); return; }
  if (press === 'F9') await p.keyboard.press('F9'); else await p.click('#posDone');
  out.first = await sold();
  if (!out.first) { out.box = await p.locator('#posCart tbody tr ' + field).inputValue(); await p.keyboard.press('F9'); out.second = await sold(); }
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestATypedQuantityThenF9(APICase):
    def finish(self, typed, press="F9", pack=1):
        item = catalog.create_item(self.db, self.ctx, {"name_en": "Synthetic Cream 15 gm", "pack_size": pack, "public_price": 2000}, force=True)
        with self.db.transaction():
            batch = inv.get_or_create_batch(self.db, self.ctx, item, "B1", (local_today() + timedelta(days=400)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=10, batch_id=batch, movement_type="purchase", unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 10000)
        sales = Sales(self.db)
        sales.add_line(self.ctx, sales.create(self.ctx), item, packs=1)
        out = run_node(self, SCRIPT, "owner", OWNER_PW, typed, press, ".qtyin" if pack == 1 else "[data-qp]")
        row = self.db.one("SELECT s.status, s.total, l.qty_base FROM sales s JOIN sale_lines l ON l.sale_id=s.id")
        return out, (row["status"], row["qty_base"], row["total"])

    def test_the_sale_is_finished_at_what_was_typed(self):
        for press in ("F9", "the button"):
            with self.subTest(press):
                out, sale = self.finish("3", press)
                self.assertEqual((out["first"], sale), (True, ("completed", 3, 6000)), out["said"])
                self.assertEqual([t for t in out["said"] if "لا يساوي" in t or "أثناء الإتمام" in t], [])
            self.tearDown()
            self.setUp()

    def test_more_than_the_stock_stops_the_press_and_it_says_why(self):
        out, sale = self.finish("50")
        self.assertFalse(out["first"], "finished at the old quantity")
        self.assertRegex(" ".join(out["said"]), r"لم يتم البيع — الكمية المتاحة للبيع 10 .*راجع الفاتورة واضغط تاني")
        self.assertEqual((out["box"], out["second"], sale), ("1", True, ("completed", 1, 2000)))       # he saw it, and pressed again

    def test_a_refused_number_of_boxes_does_not_stay_in_its_box(self):
        out, sale = self.finish("50", pack=2)                          # it stayed, and the next F9 sold the one box of before
        self.assertFalse(out["first"])
        self.assertIn("لم يتم البيع — الكمية المتاحة للبيع", " ".join(out["said"]))
        self.assertEqual((out["box"], sale[1]), ("1", 2))

    def test_a_quantity_that_is_no_number_stops_it_too(self):
        out, _ = self.finish("2.5")
        self.assertFalse(out["first"], "finished at the old quantity")
        self.assertIn("لم يتم البيع — الكمية غير صحيحة", " ".join(out["said"]))

    def test_a_quantity_typed_just_before_leaving_the_screen_is_saved_with_no_error(self):
        out, sale = self.finish("3", "leave")
        self.assertEqual((out["said"], sale[:2]), ([], ("draft", 3)))


if __name__ == "__main__":
    import unittest
    unittest.main()
