"""What is left of the U2-36 smart order: the real discount with the bonus counted, the order exported per supplier,
and the purchases tool screen that replaced it (U4-2). smart_order() itself was deleted with N1 of the full review
15/12/2026 (no route used it); its supplier rules that still matter are tested on the plan
(tests/test_plan_implausible_discount.py, tests/test_u4_purchase_plan.py)."""
import io
from datetime import date, timedelta

from app.catalog import card
from app.catalog import service as cat
from app.core.errors import ValidationFailed
from app.db import new_id
from app.inventory import service as inv
from app.procurement import smart_order as so
from tests.helpers import OWNER_PW, DBTestCase, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_api import APICase


class SmartCase(DBTestCase):
    def setUp(self):
        super().setUp()
        self.fast = cat.create_item(self.db, self.ctx, {"name_en": "Fast Tab 20", "public_price": 5000})
        self.medium = cat.create_item(self.db, self.ctx, {"name_en": "Medium Syrup", "public_price": 4000})
        self.slow = cat.create_item(self.db, self.ctx, {"name_en": "Slow Cream", "public_price": 9000})
        self.asked = cat.create_item(self.db, self.ctx, {"name_en": "Asked Drops", "public_price": 2000})
        self.dear = cat.create_item(self.db, self.ctx, {"name_en": "Dear Pen", "public_price": 120000})
        self.s1 = cat.create_supplier(self.db, self.ctx, name="مورد أ", base_discount_local_bp=2000)
        self.s2 = cat.create_supplier(self.db, self.ctx, name="مورد ب")
        self._sell(self.fast, 15)          # 15 invoices in 90 days: fast
        self._sell(self.medium, 5)         # medium
        self._sell(self.slow, 1)           # the old screen offered one box for this
        self._sell(self.dear, 13)
        card.set_shortage(self.db, self.ctx, self.asked, True)

    def _sell(self, item, n):
        with self.db.transaction():
            for _ in range(n):
                inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=-1, movement_type="sale",
                                  ref_type="sale", ref_id=new_id(), allow_negative=True)


class TestSuppliers(SmartCase):
    def test_real_discount_counts_bonus(self):
        self.assertEqual(so.real_discount_bp(10000, 8000, 10, 0, 2000), 2000)
        # 10 + 2 at 20% shown: 1 - 0.8*10/12 = 33.33%
        self.assertEqual(so.real_discount_bp(10000, 8000, 10, 2, 2000), 3333)
        self.assertEqual(so.real_discount_bp(None, None, 10, 2, 2000), 3333)   # no net price: shown + bonus
        self.assertIsNone(so.real_discount_bp(None, None, 10, 0, None))


class TestOrderExport(SmartCase):
    def test_xlsx_one_sheet_per_supplier(self):
        import openpyxl
        data = so.order_xlsx(self.db, self.ctx, [
            {"supplier_id": self.s1, "lines": [{"item_id": self.fast, "packs": 3}]},
            {"supplier_id": None, "lines": [{"item_id": self.asked, "packs": "1"}]}])
        wb = openpyxl.load_workbook(io.BytesIO(data))
        self.assertEqual(wb.sheetnames, ["مورد أ", "بدون مورد سابق"])
        self.assertEqual([c.value for c in wb["مورد أ"][3]][::3], ["Fast Tab 20", 3])

    def test_xlsx_refuses_bad_lines(self):
        for g in ([], [{"supplier_id": None, "lines": [{"item_id": self.fast, "packs": 0}]}],
                  [{"supplier_id": None, "lines": [{"item_id": self.fast, "packs": 1.5}]}]):
            with self.assertRaises(ValidationFailed):
                so.order_xlsx(self.db, self.ctx, g)
        _, other = self.second_tenant()
        from app.core.errors import NotFound
        with self.assertRaises(NotFound):
            so.order_xlsx(self.db, other, [{"supplier_id": None, "lines": [{"item_id": self.fast, "packs": 1}]}])


BROWSER = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  await p.goto(base + '/#/procurement');
  await p.waitForSelector('#prBody .prAdd');
  const names = async () => p.$$eval('#prBody tr td:first-child', (t) => t.map((x) => x.childNodes[0].textContent.trim()));
  const out = { first: await names() };
  await p.click('[data-chip=asked]'); out.asked = await names();
  await p.click('[data-chip=asked]');
  await p.selectOption('#prPeriod', '30'); out.month = await names();
  out.qty = await p.inputValue('#prBody .prQty');
  await p.click('#prBody .prAdd');
  out.order = await p.textContent('#prOrder');
  out.track = await p.textContent('#prTrack');
  if (shot) await p.screenshot({ path: shot, fullPage: true });
  console.log(JSON.stringify(out));
  await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_browser
class TestScreen(APICase):
    """U4-2: the purchases tool screen (replaced the U2-36 smart order screen)."""
    def test_period_filter_add(self):
        import os
        self.ctx = self.login("owner", OWNER_PW)
        a = cat.create_item(self.db, self.ctx, {"name_en": "Alpha Tab", "public_price": 1000})
        z = cat.create_item(self.db, self.ctx, {"name_en": "Zeta Tab", "public_price": 1000})
        today = date.today()
        with self.db.transaction():
            y, m = today.year, today.month
            for _ in range(12):                       # 6 units every complete month: regular, 2 a week
                y, m = (y, m - 1) if m > 1 else (y - 1, 12)
                end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).isoformat()
                self.db.execute("INSERT INTO consumption_history (id, org_id, branch_id, item_id, period_start,"
                                " period_end, qty_base, source) VALUES (?,?,?,?,?,?,6,'manual')",
                                (new_id(), self.ctx.org_id, self.ctx.branch_id, a, f"{y:04d}-{m:02d}-01", end))
        card.set_shortage(self.db, self.ctx, z, True)
        out = run_node(self, BROWSER, "owner", OWNER_PW, os.environ.get("PHARM_SHOT", ""))
        self.assertEqual(out["first"], ["Zeta Tab", "Alpha Tab"])      # asked first
        self.assertEqual(out["asked"], ["Zeta Tab"])
        self.assertEqual(out["qty"], "1")                               # Zeta: asked, empty shelf: one box
        self.assertIn("بدون مورد سابق", out["order"])
        self.assertIn("مفيش طلبيات مفتوحة", out["track"])


class TestCodexRound1(SmartCase):
    def test_sheet_titles_never_loop(self):
        groups = []
        for name in ("A" * 28, "A" * 26 + "_2", "A" * 28 + "*B"):
            sid = cat.create_supplier(self.db, self.ctx, name=name)
            groups.append({"supplier_id": sid, "lines": [{"item_id": self.fast, "packs": 1}]})
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(so.order_xlsx(self.db, self.ctx, groups)))
        self.assertEqual(len(set(wb.sheetnames)), 3)
