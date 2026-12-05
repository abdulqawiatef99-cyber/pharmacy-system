"""The sale screen in real Chromium: the line's discount and the lots behind the balance, for a person with costs.read."""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {};
  await p.goto(base + '/#/pos');
  await p.waitForSelector('#posCart table.cart tbody tr [data-minus]');
  out.notes = (await p.$$eval('#posCart .line-note', (n) => n.map((x) => x.innerText.replace(/\s+/g, ' ').trim())));
  out.ok_badges = await p.$$eval('#posCart .line-note .badge.b-ok', (n) => n.length);
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestLineNotes(APICase):
    def test_discount_and_lots_show_for_costs_read(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Lots Item", "pack_size": 2, "public_price": 4000})
        with self.db.transaction():
            for no, days, q in (("A", 200, 3), ("B", 600, 10)):
                bt = inv.get_or_create_batch(self.db, self.ctx, it, no, (date.today() + timedelta(days=days)).isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=q, batch_id=bt, movement_type="purchase",
                                  unit_cost=Decimal("15"))
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        sid = s.create(self.ctx)
        s.add_line(self.ctx, sid, it, packs=1, discount_bp=1000)          # 10% off a 40.00 pack = 4.00
        odd = cat.create_item(self.db, self.ctx, {"name_en": "Odd Price", "pack_size": 1, "public_price": 3300})
        with self.db.transaction():
            bo = inv.get_or_create_batch(self.db, self.ctx, odd, "Z", (date.today() + timedelta(days=300)).isoformat())
            inv.post_movement(self.db, self.ctx, item_id=odd, qty_delta=5, batch_id=bo, movement_type="purchase",
                              unit_cost=Decimal("10"))
        d = s.add_line(self.ctx, sid, odd, units=1)
        s.update_line(self.ctx, sid, d["lines"][-1]["id"], discount_amount=1)   # 0.01 of 33.00: 0.03% by browser rounding
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        joined = " | ".join(out["notes"])
        self.assertIn("4.00", joined)
        self.assertIn("(10%)", joined)
        self.assertIn("(0.04%)", joined)              # the server's percent (rounded up), not the browser's
        self.assertEqual(out["ok_badges"], 2)                              # the lot each line takes from
        self.assertIn("التشغيلات", joined)
