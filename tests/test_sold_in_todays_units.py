"""What was sold before an item's pack was corrected, in the reports that add up quantities.

Ten boxes sold while the card said «box of 1» are 240 sachets once it says 24. The best sellers and the distribution
table added the ten to the sachets sold after it and read «16 sachets»: a quantity that never was, until the last of the
old sales left the period. Each sale keeps the pack it was sold in (`sale_allocations.pack_size`). Invented figures."""
import io
from datetime import date, timedelta
from decimal import Decimal

from openpyxl import load_workbook

from app.catalog import repack, service as cat
from app.inventory import service as inv
from app.reports import distribution
from app.sales.service import local_day_bounds
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_owner_plan_priority_1_2 import PlanCase

SCREEN = r"""
const { chromium } = require('playwright');
(async () => {
  const [base, user, pw, shot] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; });
  await p.setViewportSize({ width: 1366, height: 768 });
  await p.goto(base + '/#/distribution'); await p.waitForSelector('#distOut tfoot');
  const text = (el) => el.innerText.replace(/\s+/g, ' ').trim();
  out.total = await p.locator('#distOut tfoot tr td').nth(5).evaluate(text);
  out.note = await p.locator('#distOut p.muted span', { hasText: '12/24' }).count();
  if (shot) await p.screenshot({ path: shot, fullPage: true });
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TestAPackCorrectedAfterItsSales(PlanCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 100000})

    def item(self, pack, stock, price=24000, name="Probe", form="sachet"):
        i = cat.create_item(self.db, self.ctx, {"name_en": f"{name} Sachet {pack}", "pack_size": pack, "public_price": price, "dosage_form": form})
        with self.db.transaction():
            lot = inv.get_or_create_batch(self.db, self.ctx, i, "S1", self.expiry)
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=stock, batch_id=lot, movement_type="purchase", unit_cost=Decimal("1"))
        return i

    def best(self, item, since=None, until=None):
        r = self.call("GET", f"/api/reports/sales?from={since or self.today}&to={until or since or self.today}")
        return next((x["qty"], x["revenue"]) for x in r["top_items"] if x["item_id"] == item)

    def table(self):
        t = self.call("GET", "/api/reports/distribution")["totals"]
        self.assertEqual(t["sold_part"], [])
        return t["sold_qty"], t["sold_value"]

    def in_the_file(self, name, sheet="الأصناف"):
        """(whole units sold, what was sold of one) of a row of the distribution's Excel file; the second column is there only when a row needs it."""
        rows = list(load_workbook(io.BytesIO(distribution.workbook(self.db, self.ctx)))[sheet].iter_rows(values_only=True))
        head = next(r for r in rows if "مبيعات ٩٠ يوم — الكمية" in r)
        row = next(r for r in rows if name in r)
        part = "مبيعات ٩٠ يوم — جزء من وحدة"
        return row[head.index("مبيعات ٩٠ يوم — الكمية")], row[head.index(part)] if part in head else None

    def test_boxes_before_it_and_sachets_after_it(self):
        item = self.item(1, 30)
        self.sell(item, packs=10)
        self.assertEqual((self.best(item), self.table()), ((10, 240000), (10, 240000)))
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.assertEqual((self.best(item), self.table()), ((240, 240000), (240, 240000)))
        self.sell(item, units=6)
        self.assertEqual((self.best(item), self.table()), ((246, 246000), (246, 246000)))

    def test_a_box_that_came_back_before_it_in_a_later_period(self):
        """Three sold two days ago and one back yesterday: the first day keeps its three, the two days have two."""
        item = self.item(1, 30)
        s = self.sell(item, packs=3)
        self.call("POST", f"/api/sales/{s['id']}/return", json={"lines": {s["lines"][0]["id"]: 1}, "refund_method": "cash", "reason": "اختبار"})
        days = [(date.fromisoformat(self.today) - timedelta(days=n)).isoformat() for n in (2, 1)]
        with self.db.transaction():
            for table, column, day in (("sales", "completed_at", days[0]), ("sale_returns", "created_at", days[1])):
                self.db.execute(f"UPDATE {table} SET {column}=?", (local_day_bounds(date.fromisoformat(day))[0],))
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.assertEqual((self.best(item, days[0]), self.best(item, *days)), ((72, 72000), (48, 48000)))

    def row(self, item):
        r = self.call("GET", f"/api/reports/sales?from={self.today}&to={self.today}")
        return next((x["qty"], x["pack_size"], x["base_unit_name"]) for x in r["top_items"] if x["item_id"] == item)

    def test_corrected_downwards(self):
        """Codex on 955 and 956: a sachet of a box of 24, once the card says «box of 1», is no whole box. The best sellers keep it one
        unit of a box of 24, and 36 of them a box and 12 units, never two boxes; with a box sold after it, 60. The distribution
        table counts in the units of the shelf beside it: whole boxes, and the sachets left over as they were sold, 12 of a box of 24."""
        for name, sachets, boxes_after, want, boxes in (("Alfazone", 1, 0, (1, 24, None), (0, "1/24")), ("Betacort", 36, 0, (36, 24, None), (1, "12/24")),
                                                        ("Gammavit", 36, 1, (60, 24, None), (2, "12/24")), ("Deltaram", 48, 1, (3, 1, "علبة"), (3, None))):
            with self.subTest(sachets=sachets, boxes_after=boxes_after):
                item = self.item(24, 24 * 5 + sachets, name=name)
                self.sell(item, units=sachets)
                repack.correct_pack(self.db, self.ctx, item, 1, "بيتباع بالعلبة", base_unit_name="علبة")
                if boxes_after:
                    self.sell(item, packs=boxes_after)
                self.assertEqual((self.row(item), self.in_the_file(f"{name} Sachet 24")), (want, boxes))
        t = self.call("GET", "/api/reports/distribution")["totals"]
        self.assertEqual((t["sold_qty"], t["sold_part"]), (7, [[1, 24]]))         # 0, 1, 2 and 3 boxes, and 1 + 12 + 12 sachets of 24: a box more and one sachet

    def test_what_was_sold_never_reads_as_nothing(self):
        """Codex on 959: one sachet of a box of 240, once the card says «box of 1», read 0.00 sold; and rows of a third read 0.33 beside a whole one."""
        one = self.item(240, 481, price=24000, name="Epsilon")             # two boxes behind the loose sachet
        self.sell(one, units=1)
        repack.correct_pack(self.db, self.ctx, one, 1, "بيتباع بالعلبة", base_unit_name="علبة")
        d = self.call("GET", "/api/reports/distribution")
        self.assertEqual((d["totals"]["sold_qty"], d["totals"]["sold_part"]), (0, [[1, 240]]))
        row = next(r for r in d["rows"] if r["form"] == "sachet")
        self.assertEqual((row["sold_part"], row["dead_items"], row["missing_items"]), ([[1, 240]], 0, 0))              # it did sell
        self.assertEqual(self.in_the_file("Epsilon Sachet 240"), (0, "1/240"))
        for name, form in (("Zetafen", "cream"), ("Etaform", "drops"), ("Thetax", "gel")):                             # three forms, one of a box of three from each
            i = self.item(3, 10, price=900, name=name, form=form)
            self.sell(i, units=1)
            repack.correct_pack(self.db, self.ctx, i, 1, "بيتباع بالعلبة", base_unit_name="علبة")
        d = self.call("GET", "/api/reports/distribution")
        thirds = [r for r in d["rows"] if r["sold_part"] == [[1, 3]]]
        self.assertEqual((len(thirds), [r["sold_qty"] for r in thirds]), (3, [0, 0, 0]))
        self.assertEqual((d["totals"]["sold_qty"], d["totals"]["sold_part"]), (1, [[1, 240]]))          # the three thirds are one
        self.assertEqual(self.in_the_file("الإجمالي", "الملخص"), (1, "1/240"))

    @needs_browser
    def test_on_the_screen(self):
        item = self.item(24, 24 * 5 + 36)
        self.sell(item, units=36)
        repack.correct_pack(self.db, self.ctx, item, 1, "بيتباع بالعلبة", base_unit_name="علبة")
        self.assertEqual(run_node(self, SCREEN, "owner", OWNER_PW, ""), {"total": "1 + 12/24", "note": 1})
