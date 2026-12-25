"""Owner 04/12/2026: the Hikma hospital's own store (0039 batches owned by the hospital, 0055 store per invoice).
Shown on its own, loaded from E-Stock's hospital-stock.csv or by hand, sold only on an invoice set to the hospital's
store for a Hikma branch customer, at the hospital lot's own cost, never weighing on the pharmacy's average cost.
Synthetic data only."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.db import new_id
from app.inventory import hospital_store as hs, service as inv
from app.reports import hikma_claim as hk
from app.sales.service import local_today
from tests.helpers import today
from tests.test_sales import SalesCase

T = local_today()
EXP = (T + timedelta(days=300)).isoformat()
JS = (Path(__file__).resolve().parent.parent / "app/web/app.js").read_text(encoding="utf-8")


class Base(SalesCase):
    def setUp(self):
        super().setUp()
        self.cust = new_id()          # E-Stock customer code 50 = Shibin by default
        with self.db.transaction():
            self.db.execute("INSERT INTO customers (id, org_id, name, credit_limit, notes) VALUES (?,?,?,?,?)",
                            (self.cust, self.ctx.org_id, "مستشفى تجربة شبين", 10_000_000, "كود إي ستوك: 50"))

    def on(self):
        hs.set_enabled(self.db, self.ctx, True)

    def load(self, units=6, cost="12", ref=None, price=None, item=None):
        return hs.post_opening(self.db, self.ctx, [{"item_id": item or self.pan, "units": units, "expiry_date": EXP,
                                                    "batch_no": "H1", "unit_cost": cost, "pack_price": price}],
                               ref or hs.new_ref())

    def avg(self):
        r = self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND item_id=?", (self.ctx.org_id, self.pan))
        return Decimal(r["avg_cost"])

    def hospital_sale(self, units=2):
        sid = self.s.create(self.ctx)
        self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        d = self.s.add_line(self.ctx, sid, self.pan, units=units)
        return sid, d


class TestClosedUntilOpened(Base):
    def test_off_by_default_and_refuses(self):
        self.assertFalse(hs.enabled(self.db, self.ctx.org_id))
        with self.assertRaises(Conflict):
            self.load()
        sid = self.s.create(self.ctx)
        with self.assertRaises(Conflict) as e:
            self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.assertEqual(e.exception.code, "hospital_store_off")

    def test_only_the_owner_opens_it(self):
        with self.assertRaises(Forbidden):
            hs.set_enabled(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"settings.manage"}), True)
        from app.core import accounts
        accounts.add_user(self.db, self.ctx, username="mgr1", full_name="m", password="Manager-Pass-2026", role_code="manager")
        with self.assertRaises(Forbidden):          # a manager with settings.manage is still not the owner
            hs.set_enabled(self.db, self.login("mgr1", "Manager-Pass-2026"), True)
        with self.assertRaises(ValidationFailed):
            hs.set_enabled(self.db, self.ctx, "yes")
        self.on()
        self.assertTrue(hs.enabled(self.db, self.ctx.org_id))
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='settings.hospital_store'"))


class TestOpeningStock(Base):
    def setUp(self):
        super().setUp()
        self.on()

    def test_hospital_lot_never_the_pharmacys(self):
        before = self.avg()
        self.load(units=6, cost="2")              # far cheaper than the pharmacy's 15/16: must not move its average
        self.assertEqual(self.avg(), before)
        lot = self.db.one("SELECT owner, batch_no FROM batches WHERE batch_no='HK-H1'")
        self.assertEqual((lot["owner"], lot["batch_no"]), ("hospital", "HK-H1"))
        from app.catalog.card import card
        c = card(self.db, self.ctx, self.pan)
        self.assertEqual((c["stock_qty"], c["hospital_qty"]), (13, 6))
        # a purchase after it: the average is weighted by the pharmacy's 13 units only, not 19
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "P2", EXP)
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=13, batch_id=b, movement_type="purchase",
                              unit_cost=Decimal("20"))
        self.assertEqual(self.avg().quantize(Decimal("0.0001")), ((before + Decimal(20)) / 2).quantize(Decimal("0.0001")))

    def test_same_ref_twice_refused(self):
        self.load(ref="manual-once-1234")
        with self.assertRaises(Conflict) as e:
            self.load(ref="manual-once-1234")
        self.assertEqual(e.exception.code, "already_loaded")
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 6)

    def test_impossible_lines_refused_and_nothing_posts(self):
        good = {"item_id": self.pan, "units": 2, "expiry_date": EXP, "unit_cost": "5"}
        for bad in ({"units": 0}, {"units": -1}, {"units": 1.5}, {"units": True}, {"expiry_date": None},
                    {"expiry_date": "32/12/2027"}, {"expiry_date": "13/2027"}, {"unit_cost": "-1"}, {"unit_cost": "x"}, {"pack_price": 0},
                    {"pack_cost": 1.5}, {"pack_cost": -1}):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed):
                hs.post_opening(self.db, self.ctx, [good, {**good, **bad}], hs.new_ref())
        with self.assertRaises(NotFound):
            hs.post_opening(self.db, self.ctx, [{**good, "item_id": "nope"}], hs.new_ref())
        with self.assertRaises(ValidationFailed):
            hs.post_opening(self.db, self.ctx, [], hs.new_ref())
        with self.assertRaises(ValidationFailed):
            hs.post_opening(self.db, self.ctx, [good], "x")
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 0)

    def test_same_lot_other_cost_or_price_refused(self):
        self.load(units=2, cost="10", price=3000)
        with self.assertRaises(Conflict) as e:
            self.load(units=2, cost="20", price=3000)
        self.assertEqual(e.exception.code, "lot_cost_differs")
        with self.assertRaises(Conflict) as e:
            self.load(units=2, cost="10", price=3500)
        self.assertEqual(e.exception.code, "lot_price_differs")
        self.load(units=2, cost="10", price=3000)                  # the same cost and price: one lot, 4 units
        self.assertEqual(hs.stock(self.db, self.ctx)["value"], 4 * 1000)

    def test_pack_fix_refused_while_the_hospital_holds_the_item(self):
        # Codex on #620: a pack fix would re-cost the hospital lot at the pharmacy's average
        from app.catalog import repack
        self.load(units=4, cost="10")
        with self.assertRaises(Conflict) as e:
            repack.correct_pack(self.db, self.ctx, self.pan, 4, "تجربة")
        self.assertEqual(e.exception.code, "pack_hospital_stock")
        self.assertEqual(Decimal(hs.lot_cost(self.db, self.ctx.org_id,
                                             self.db.one("SELECT id FROM batches WHERE owner='hospital'")["id"])), Decimal(10))

    def test_box_cost_split_exactly(self):
        hs.post_opening(self.db, self.ctx, [{"item_id": self.pan, "units": 4, "expiry_date": EXP, "pack_cost": 2501}],
                        hs.new_ref())
        lot = self.db.one("SELECT id FROM batches WHERE owner='hospital'")["id"]
        self.assertEqual(Decimal(hs.lot_cost(self.db, self.ctx.org_id, lot)), Decimal("12.505"))

    def test_rights(self):
        with self.assertRaises(Forbidden):
            hs.post_opening(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"inventory.adjust"}),
                            [{"item_id": self.pan, "units": 1, "expiry_date": EXP, "unit_cost": "1"}], hs.new_ref())
        with self.assertRaises(Forbidden):
            hs.stock(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"inventory.read"}))

    def test_stock_report_by_value_high_to_low(self):
        cheap = self.exp_item
        self.load(units=2, cost="1", item=cheap)
        self.load(units=6, cost="12")
        r = hs.stock(self.db, self.ctx)
        self.assertEqual([x["item_id"] for x in r["rows"]], [self.pan, cheap])
        self.assertEqual((r["units"], r["value"]), (8, 6 * 1200 + 2 * 100))
        no_cost = hs.stock(self.db, replace(self.ctx, permissions=self.ctx.permissions - {"costs.read"}))
        self.assertIsNone(no_cost["value"])
        self.assertNotIn("value", no_cost["rows"][0])


CSV = ("﻿المخزن,رقم إي ستوك,الكود,الصنف,الكمية (علبة),الصلاحية,سعر الشراء,سعر البيع,القيمة\n"
       "2,901,{code},Panadol,3,{exp},24,40,72\n"
       "2,902,{code},Panadol,0.25,{exp},24,40,6\n"
       "2,903,NOPE,Unknown,1,{exp},10,12,10\n"
       "2,904,{code},Panadol,1,,24,40,24\n")


class TestEStockFile(Base):
    def setUp(self):
        super().setUp()
        self.on()
        code = "P100"
        with self.db.transaction():
            self.db.execute("UPDATE items SET code=? WHERE id=?", (code, self.pan))
        self.text = CSV.format(code=code, exp=EXP)

    def test_preview_then_load_once(self):
        p = hs.load_estock_csv(self.db, self.ctx, self.text)
        self.assertEqual((p["lines_count"], p["units"]), (1, 6))            # 3 boxes x 2 strips
        self.assertEqual(sorted(x["reason"] for x in p["skipped"]),
                         sorted(["الكمية مش عدد صحيح من الوحدات (العبوة 2)", "الصنف مش موجود في البرنامج",
                                 "من غير تاريخ صلاحية"]))
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 0)       # a preview writes nothing
        r = hs.load_estock_csv(self.db, self.ctx, self.text, confirm=True)
        self.assertEqual((r["lines"], r["units"], r["cost"]), (1, 6, 7200))  # count and value as read
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 6)
        lot = self.db.one("SELECT id, public_price FROM batches WHERE owner='hospital'")
        self.assertEqual(lot["public_price"], 4000)
        self.assertTrue(hs.load_estock_csv(self.db, self.ctx, self.text)["already_loaded"])
        with self.assertRaises(Conflict):
            hs.load_estock_csv(self.db, self.ctx, self.text, confirm=True)

    def test_not_that_file(self):
        for bad in ("", "a,b,c\n1,2,3\n", None):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed):
                hs.load_estock_csv(self.db, self.ctx, bad)


class TestSellingFromIt(Base):
    def setUp(self):
        super().setUp()
        self.on()
        self.load(units=6, cost="12", price=3000)

    def test_pharmacy_invoice_never_takes_hospital_lots(self):
        sid = self.s.create(self.ctx)
        with self.assertRaises(Conflict):
            self.s.add_line(self.ctx, sid, self.pan, units=14)            # pharmacy has 13 only
        d = self.s.add_line(self.ctx, sid, self.pan, units=13)
        self.assertNotIn("HK-H1", {a["batch_no"] for a in d["lines"][0]["allocations"]})

    def test_hospital_invoice_takes_only_hospital_lots_at_their_cost(self):
        sid, d = self.hospital_sale(units=2)
        self.assertEqual(d["stock_owner"], "hospital")
        self.assertEqual(d["customer_id"], self.cust)
        self.assertEqual(d["hikma_branch"], "shibin")
        self.assertEqual([(a["batch_no"], a["qty"], a["unit_price"]) for a in d["lines"][0]["allocations"]],
                         [("HK-H1", 2, 1500)])
        with self.assertRaises(Conflict):
            self.s.add_line(self.ctx, sid, self.pan, units=5)             # 6 in the hospital's store
        self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        a = self.db.one("SELECT a.unit_cost FROM sale_allocations a JOIN sale_lines l ON l.id=a.sale_line_id"
                        " WHERE l.sale_id=?", (sid,))
        self.assertEqual(Decimal(a["unit_cost"]), Decimal("12"))
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 4)
        # the claim: the hospital's stock, the pharmacy's half of the margin (30.00 − 24.00 = 6.00 → 3.00)
        r = hk.claim(self.db, self.ctx, "shibin", today(), today())
        self.assertEqual((r["hospital"]["value"], r["hospital"]["cost"], r["hospital"]["due"]), (3000, 2400, 300))
        self.assertEqual(r["pharmacy"]["lines"], [])
        # a return puts the units back in the hospital's lot
        line = self.s.get(self.ctx, sid)["lines"][0]["id"]
        self.s.return_items(self.ctx, sid, {line: 1}, refund_method="credit", reason="test")
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 5)

    def test_store_changes_only_before_items(self):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=1)
        with self.assertRaises(Conflict) as e:
            self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        self.assertEqual(e.exception.code, "store_has_lines")
        for bad in ({"stock_owner": "warehouse"}, {"stock_owner": "hospital"}, {"stock_owner": "hospital", "hikma_branch": "cairo"}):
            with self.subTest(bad=bad), self.assertRaises(ValidationFailed):
                self.s.set_details(self.ctx, self.s.create(self.ctx), bad)
        with self.assertRaises(ValidationFailed):          # no customer with E-Stock code 10
            self.s.set_details(self.ctx, self.s.create(self.ctx), {"stock_owner": "hospital", "hikma_branch": "mitkhalaf"})

    def test_hospital_invoice_only_for_a_hikma_customer(self):
        sid, d = self.hospital_sale(units=1)
        other = self.s.create_customer(self.ctx, name="عميل عادي", credit_limit=100000)
        self.s.set_details(self.ctx, sid, {"customer_id": other})
        with self.assertRaises(Conflict) as e:
            self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))
        self.assertEqual(e.exception.code, "hospital_customer")
        self.assertEqual(hs.item_qty(self.db, self.ctx, self.pan), 6)

    def test_closing_the_feature_stops_hospital_sales(self):
        sid, d = self.hospital_sale(units=1)
        hs.set_enabled(self.db, self.ctx, False)
        with self.assertRaises(Conflict):
            self.s.complete(self.ctx, sid, on_credit=d["total"], safety_decisions=self.ack_all(sid))

    def test_discount_checked_against_the_hospital_lots_cost(self):
        # hospital lot cost 12.00 a strip, sold at 15.00; the pharmacy's average is 15.23: a 2.00 discount is fine
        sid, d = self.hospital_sale(units=1)
        d = self.s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=200)
        self.assertEqual(d["total"], 1300)
        # below the hospital lot's own cost: refused, as for the pharmacy's stock
        with self.assertRaises(ValidationFailed) as e:
            self.s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=400)
        self.assertEqual(e.exception.code, "below_cost")
        self.assertIn("3.00", str(e.exception))                    # 15.00 − 12.00: the lot's own cost

    def test_hospital_lot_without_cost_is_never_sold(self):
        # review F3/F4: a hospital lot that came in with no cost (not through this loader) is refused, never sold at
        # the pharmacy's average and never left without the under-cost guard
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.exp_item, "NC", EXP)
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (b,))
            inv.post_movement(self.db, self.ctx, item_id=self.exp_item, qty_delta=3, batch_id=b, movement_type="opening")
        sid = self.s.create(self.ctx)
        self.s.set_details(self.ctx, sid, {"stock_owner": "hospital", "hikma_branch": "shibin"})
        with self.assertRaises(Conflict) as e:
            self.s.add_line(self.ctx, sid, self.exp_item, units=1)
        self.assertIn(e.exception.code, ("hospital_lot_no_cost", "insufficient_stock"))
        self.assertEqual(self.db.one("SELECT count(*) c FROM sale_lines WHERE sale_id=?", (sid,))["c"], 0)

    def test_alternatives_and_quick_buttons_ignore_hospital_stock(self):
        # review F2: an item held only in the hospital's store is not «in stock» for the pharmacy's screens
        from app.catalog import alternatives
        only_h = self.exp_item
        with self.db.transaction():
            self.db.execute("UPDATE items SET quick_pin=1 WHERE id IN (?,?)", (only_h, self.pan))
            b = inv.get_or_create_batch(self.db, self.ctx, only_h, "H9", EXP)
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (b,))
            inv.post_movement(self.db, self.ctx, item_id=only_h, qty_delta=7, batch_id=b, movement_type="opening",
                              unit_cost=Decimal("1"))
        q = {r["id"]: r["stock_qty"] for r in alternatives.quick_items(self.db, self.ctx)["items"]}
        self.assertEqual((q[only_h], q[self.pan]), (0, 13))          # pharmacy units that can be sold: not the 7 and 6 of the hospital, nor the 4 past their date
        ranked = {r["id"]: r for r in alternatives.rank(self.db, self.ctx, [{"id": only_h}, {"id": self.pan}])}
        self.assertEqual(ranked[only_h].get("stock_qty", 0), 0)

    def test_audit_of_the_store_choice(self):
        sid, _ = self.hospital_sale(units=1)
        self.assertTrue(self.db.one("SELECT 1 FROM audit_log WHERE action='sale.store' AND entity_id=?", (sid,)))


class TestScreens(Base):
    def test_screen_parts_present(self):
        for part in ('id="posStore"', "stock_owner: owner", "viewHospitalStore", "/api/hospital-store/import",
                     "/api/hospital-store/opening", "/api/settings/hospital-store", "hospital_qty", "pack_cost: cost"):
            self.assertIn(part, JS)
        self.assertNotIn("toFixed(6)", JS)
