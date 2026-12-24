"""The claim of a customer on account, after the pack of a card was corrected: how many boxes it says.

Three boxes sold while the card said «box of 1» stood on the claim as «3 كيس» beside the price of a box once the card said 24
sachets, and three boxes and 24 sachets of the same item as «27 كيس» with no price at all: on the screen, in the internal file
and in the copy the customer gets. The money was right. Each sale keeps the pack it was sold in. Invented figures."""
import base64
import io
import json

from openpyxl import load_workbook

from app.catalog import repack, service as cat
from app.inventory import hospital_store as hs
from app.reports import hikma_claim as hk
from app.sales.service import Sales
from tests.helpers import OWNER_PW, needs_browser
from tests.pos_browser import LOGIN, run_node
from tests.test_owner_plan_priority_1_2 import PlanCase

SCRIPT = r"""
const { chromium } = require('playwright');
const { readFileSync } = require('fs');
(async () => {
  const [base, user, pw] = process.argv.slice(1);
""" + LOGIN + r"""
  const out = {}; p.on('pageerror', (e) => { out.error = e.message; });
  await p.goto(base + '/#/hikma-claim');
  for (const [name, id] of [['hospital', '#hkXH'], ['internal', '#hkXI']]) {
    await p.locator(id + ':not([disabled])').waitFor();
    const [d] = await Promise.all([p.waitForEvent('download'), p.locator(id).click()]);
    out[name] = readFileSync(await d.path()).toString('base64');
  }
  out.screen = await p.locator('#hkOut table').first().locator('tbody tr').evaluateAll((rs) => rs.map((r) => [...r.cells].slice(0, 3).map((c) => c.innerText.trim())));
  console.log(JSON.stringify(out)); await b.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


class TheClaim(PlanCase):
    def setUp(self):
        super().setUp()
        self.call("POST", "/api/cash/open", 201, json={"opening_cash": 100000})
        self.customer = self.call("POST", "/api/customers", 201, json={"name": "Synthetic customer", "credit_limit": 10_000_000})["id"]
        hk.save_settings(self.db, self.ctx, "shibin", self.customer)

    def item(self, pack=1, price=24000, name="Probe Sachets", unit="علبة", stock=None):
        i = cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": pack, "public_price": price, "base_unit_name": unit,
                                                "pack_unit_name": "علبة"})
        self.stock(i, stock or 30 * pack, "7", batch=f"L-{name}")
        return i

    def on_account(self, item, units, **kw):
        d = self.line(self.draft(self.customer), item, units=units, **kw)
        return self.complete(d["id"], [{"method": "credit", "amount": d["total"]}])

    def claim(self):
        return self.call("GET", f"/api/reports/hikma-claim?branch=shibin&from={self.today}&to={self.today}")

    def said(self, item, store="pharmacy"):
        """(units, units in the box, the unit's name, the box's price, the value) of an item's row"""
        r = self.claim()
        row, box = next(l for l in r[store]["lines"] if l["item_id"] == item), r["boxes"][item]
        return row["qty"], box["pack_size"], box["base_unit_name"], box["price"], row["value"]


class TestAPackCorrectedAfterTheSale(TheClaim):
    def test_boxes_sold_before_it_are_still_boxes_and_the_money_does_not_move(self):
        item = self.item()
        self.on_account(item, 3)
        self.assertEqual(self.said(item), (3, 1, "علبة", 24000, 72000))
        seen = self.claim()
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.assertEqual(self.said(item), (72, 24, "كيس", 24000, 72000))              # three boxes; «3 كيس» before
        now = self.claim()
        self.assertEqual([now[k] for k in ("due", "total", "fingerprint")], [seen[k] for k in ("due", "total", "fingerprint")])

    def test_boxes_before_it_and_sachets_after_it_are_one_count_at_the_boxs_price(self):
        item = self.item()
        self.on_account(item, 3)
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        self.on_account(item, 24)
        self.on_account(item, 5)
        self.assertEqual(self.said(item), (101, 24, "كيس", 24000, 101000))            # four boxes and five sachets; «32 كيس» and no price before

    def test_a_part_of_a_box_is_never_rounded_and_never_called_a_box(self):
        """Twelve sachets of a box of 24, and the card says «box of 1» now, its unit named a box as every such card's."""
        item = self.item(24, unit="كيس")
        self.on_account(item, 12)
        self.sell(item, units=12)                                                     # to somebody else: no open box is left on the shelf
        repack.correct_pack(self.db, self.ctx, item, 1, "العلبة قطعة واحدة", base_unit_name="علبة")
        self.assertEqual(self.said(item), (12, 24, "unit", 24000, 12000))
        self.on_account(item, 2)                                                      # and two of today's boxes beside them
        self.assertEqual(self.said(item), (60, 24, "unit", 24000, 60000))

    def test_an_items_rows_in_both_stores_are_counted_in_one_unit(self):
        """A strip of the pharmacy's and a box of the customer's own, sold while the box held three; the card says «box of 1» now."""
        item = self.item(3, 9000, "Probe Strips", "شريط")
        hs.set_enabled(self.db, self.ctx, True)
        hs.post_opening(self.db, self.ctx, [{"item_id": item, "units": 3, "expiry_date": self.expiry, "batch_no": "H1", "pack_cost": 6000, "pack_price": 9000}],
                        "opening-of-the-probe")
        self.on_account(item, 1)
        s = Sales(self.db)
        sid = s.create(self.ctx, self.customer)
        s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.complete(sid, [{"method": "credit", "amount": s.add_line(self.ctx, sid, item, units=3)["total"]}])
        self.sell(item, units=2)
        both = lambda: (self.said(item)[:3], self.said(item, "hospital")[:3])                           # noqa: E731
        self.assertEqual(both(), ((1, 3, "شريط"), (3, 3, "شريط")))
        repack.correct_pack(self.db, self.ctx, item, 1, "العلبة شريط واحد")
        self.assertEqual(both(), ((1, 3, "شريط"), (3, 3, "شريط")))
        repack.correct_pack(self.db, self.ctx, item, 6, "العلبة 6 شرايط")
        self.assertEqual(both(), ((2, 6, "شريط"), (6, 6, "شريط")))


class TestThePriceOfTheBox(TheClaim):
    def reprice(self, item, price):
        with self.db.transaction():
            self.db.execute("UPDATE items SET public_price=? WHERE id=?", (price, item))

    def test_an_invoice_that_is_not_on_the_claim_does_not_take_the_price_away(self):
        item = self.item(3, 9000, "Probe Strips", "شريط")
        self.on_account(item, 6)
        self.reprice(item, 9600)
        self.sell(item, [{"method": "cash", "amount": 9600}], customer=self.customer, units=3)          # paid at the counter: not asked for
        back = self.on_account(item, 3)
        self.call("POST", f"/api/sales/{back['id']}/return", json={"lines": {back["lines"][0]["id"]: 3}, "refund_method": "credit", "reason": "اختبار"})
        self.assertEqual(self.said(item), (6, 3, "شريط", 9000, 18000))
        self.on_account(item, 1)                                                      # and one that is on it, at another price
        self.assertEqual(self.said(item), (7, 3, "شريط", None, 21200))

    def test_a_strip_that_came_back_takes_its_own_price_with_it(self):
        """One line of an invoice from two lots, the second one printed at another price (the independent review of 997)."""
        item = self.item(3, 9000, "Probe Strips", "شريط", stock=1)
        dearer = self.stock(item, 6, "7", batch="M-dearer")
        with self.db.transaction():
            self.db.execute("UPDATE batches SET public_price=9600, expiry_date=date(expiry_date,'+90 days') WHERE id=?", (dearer,))
        sale = self.on_account(item, 2)
        self.assertEqual(sorted(a["pack_price"] for a in sale["lines"][0]["allocations"]), [9000, 9600])
        self.assertEqual(self.said(item), (2, 3, "شريط", None, 6200))
        self.call("POST", f"/api/sales/{sale['id']}/return", json={"lines": {sale["lines"][0]["id"]: 1}, "refund_method": "credit", "reason": "اختبار"})
        self.assertEqual(self.said(item), (1, 3, "شريط", 9000, 3000))


@needs_browser
class TestWhatIsWritten(TheClaim):
    def test_the_screen_and_both_files_say_three_boxes_and_twelve_units(self):
        item, part = self.item(), self.item(24, name="Probe Half", unit="كيس")
        self.on_account(item, 3)
        self.on_account(part, 12)
        self.sell(part, units=12)                                                     # to somebody else: no open box is left on the shelf
        repack.correct_pack(self.db, self.ctx, item, 24, "العلبة 24 كيس", base_unit_name="كيس")
        repack.correct_pack(self.db, self.ctx, part, 1, "العلبة قطعة واحدة", base_unit_name="علبة")
        out = run_node(self, SCRIPT, "owner", OWNER_PW)
        self.assertNotIn("error", out)
        self.assertEqual(sorted(out["screen"]), [["Probe Half", "12 وحدة", "120.00"], ["Probe Sachets", "3 علبة", "720.00"]])

        def row(name, sheet, of):
            rows = load_workbook(io.BytesIO(base64.b64decode(out[name])))[sheet].iter_rows(values_only=True)
            return next([c for c in r if c is not None] for r in rows if r[0] == of)
        self.assertEqual(row("hospital", "أدوية من الصيدلية", "Probe Sachets"), ["Probe Sachets", "3 علبة", 240, 720])
        self.assertEqual(row("internal", "مخزن الصيدلية", "Probe Sachets")[:3], ["Probe Sachets", "3 علبة", 720])
        self.assertEqual(row("hospital", "أدوية من الصيدلية", "Probe Half"), ["Probe Half", "12 وحدة", 240, 120])
        self.assertEqual(row("internal", "مخزن الصيدلية", "Probe Half")[:3], ["Probe Half", "12 وحدة", 120])
