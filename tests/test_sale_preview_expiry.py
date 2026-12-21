"""Owner 15/12/2026: «فين تاريخ الصلاحية بتاعة العلبة اللي اتباعت ؟»

The invoice preview in «فواتير البيع» shows, for each line, the expiry (month/year) and quantity of every batch it
was sold from, one batch per line, as the full invoice page does. Never a cost.
"""
from datetime import date, timedelta
from decimal import Decimal

from app.catalog import service as cat
from app.inventory import service as inv
from app.sales.cash import CashDrawer
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser, today
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase, H

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/sales');
  await p.waitForSelector('#iBox tr.clickable');
  await p.click('#iBox tr.clickable');
  await p.waitForSelector('#iDet table');
  const out = await p.evaluate(() => {
    const t = document.querySelector('#iDet table');
    const heads = [...t.tHead.rows[0].cells].map((c) => c.innerText.trim());
    const col = heads.indexOf('الصلاحية');
    return { heads, cell: col < 0 ? null : t.tBodies[0].rows[0].cells[col].innerText.trim(),
             text: document.querySelector('#iDet').innerText };
  });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Base(APICase):
    COST = Decimal("13.57")          # per tablet: 162.84 a box, a figure the preview must never show

    def sale_from_two_batches(self):
        it = cat.create_item(self.db, self.ctx, {"name_en": "Expiro 10 tab", "pack_size": 10, "public_price": 4000})
        self.near, self.far = date.today() + timedelta(days=200), date.today() + timedelta(days=500)
        with self.db.transaction():
            for no, exp, qty in (("N1", self.near, 10), ("F1", self.far, 30)):
                bt = inv.get_or_create_batch(self.db, self.ctx, it, no, exp.isoformat())
                inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=qty, batch_id=bt, movement_type="purchase",
                                  unit_cost=self.COST)
        CashDrawer(self.db).open(self.ctx, 0)
        s = Sales(self.db)
        sid = s.create(self.ctx)
        s.add_line(self.ctx, sid, it, packs=3)               # 1 box from the near batch, 2 from the far one
        d = s.get(self.ctx, sid)
        f = s.safety_check(self.ctx, sid)
        s.complete(self.ctx, sid, paid_cash=d["total"], safety_decisions={i: "تمت المراجعة" for i in range(len(f))})
        return sid

    @staticmethod
    def my(d):
        return f"{d.month:02d}/{d.year}"


class TestInvoicesReportExpiries(Base):
    def test_each_line_lists_its_batches_expiry_and_qty_without_cost(self):
        self.sale_from_two_batches()
        self.http_login()
        day = today()  # the pharmacy (Cairo) day, as the report reads from/to
        r = self.c.get(f"/api/reports/invoices?from={day}T00:00&to={day}T23:59&lines=1", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        row = next(x for x in r.json()["rows"] if x["items"] and x["items"][0]["name_en"].startswith("Expiro"))
        ex = row["items"][0]["expiries"]
        self.assertEqual(sorted((e["expiry_date"], e["qty"]) for e in ex),
                         [(self.near.isoformat(), 10), (self.far.isoformat(), 20)])
        for e in ex:
            self.assertEqual(set(e), {"expiry_date", "qty"})          # no cost, no batch cost


@needs_browser
class TestInvoicePreviewExpiryBrowser(Base):
    def test_preview_shows_both_expiries_and_no_cost(self):
        self.sale_from_two_batches()
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertIn("الصلاحية", out["heads"])
        cell = out["cell"]
        self.assertIsNotNone(cell)
        lines = [x.strip() for x in cell.splitlines() if x.strip()]
        self.assertEqual(len(lines), 2, cell)                          # one batch per line
        self.assertIn(self.my(self.near), lines[0])
        self.assertIn("1 علبة", lines[0])
        self.assertIn(self.my(self.far), lines[1])
        self.assertIn("2 علبة", lines[1])
        for cost in ("13.57", "162.84", "التكلفة"):
            self.assertNotIn(cost, out["text"])


if __name__ == "__main__":
    import unittest
    unittest.main()
