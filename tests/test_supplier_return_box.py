"""مرتجع المورد بالعلبة — كلام المالك 05/12/2026 الساعة 7:53 مساءً (وهو واقف على الجهاز):
«مفيش مرتجع بالشريط لمورد لاننا بنشتري برضه بالعلبة ... و المرتجع يكون نفس العلبة بتاعة المورد اللي دخلت
ع فاتورة الشرا بتاعته بنفس الخصم اللي جاي منه و مينفعش نعمل مرتجع ب عدد علب اكتر من اللي اشتريناه من نفس المورد».

The numbers are the proof: one box of 20 units bought at 40.00 with a 20% line discount is credited at 32.00;
an invoice-level extra discount is spread, so ten boxes return exactly 300.00; eleven boxes are refused because
only ten were bought; a lot bought from another supplier is refused; and the stock, cost and ledger rows after
the return are checked to the piaster. Synthetic data only.
"""
from dataclasses import replace
from datetime import date, timedelta

from app import config
from app.catalog import service as cat
from app.core.errors import Conflict, ValidationFailed
from app.inventory import service as inv
from app.procurement import returns, suppliers as sup
from app.purchasing.service import Purchasing
from tests.test_api import APICase, H

FUT = (date.today() + timedelta(days=400)).isoformat()


class Base(APICase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="مورد العلب")
        # 20 units in a box, 40.00 a box for the public
        self.item = cat.create_item(self.db, self.ctx, {"name_en": "Box tab", "pack_size": 20, "public_price": 4000})
        self.inv, self.line = self.buy(self.sup, "INV-1", "BB1", extra_discount=0)

    def buy(self, supplier, no, batch_no, extra_discount):
        """10 boxes at 32.00 net each (40.00 less the 20% line discount) = 320.00; an extra invoice discount
        on top is spread over the lines by amount at approval."""
        inv_id = self.p.create_manual(self.ctx, supplier_id=supplier)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.update_header(self.ctx, inv_id, {"invoice_no": no, "invoice_date": date.today().isoformat(),
                                                "extra_discount": extra_discount}, v)
        v = self.p.get(self.ctx, inv_id)["invoice"]["version"]
        self.p.add_line(self.ctx, inv_id, {"item_id": self.item, "qty": 10, "bonus_qty": 0,
                                           "public_price": 4000, "discount_bp": 2000, "unit_net_price": 3200,
                                           "line_total": 32000, "batch_no": batch_no, "expiry_date": FUT}, v)
        d = self.p.get(self.ctx, inv_id)
        self.p.approve(self.ctx, inv_id, d["invoice"]["version"])
        line = next(l for l in returns.from_invoice(self.db, self.ctx, supplier, no)["lines"]
                    if l["item_id"] == self.item)
        return inv_id, line

    def batch(self):
        return self.db.one("SELECT batch_id FROM stock_movements WHERE org_id=? AND item_id=? AND movement_type='purchase'"
                           " ORDER BY rowid DESC LIMIT 1", (self.ctx.org_id, self.item))["batch_id"]

    def on_hand(self):
        return inv.batch_qty(self.db, self.ctx.org_id, self.ctx.branch_id, self.item, self.batch())

    def balance(self, supplier=None):
        return self.db.one("SELECT coalesce(sum(amount),0) b FROM supplier_ledger WHERE supplier_id=?",
                           (supplier or self.sup,))["b"]

    def box_return(self, packs, supplier=None, **kw):
        return returns.create(self.db, self.ctx, supplier or self.sup,
                              [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": packs,
                                "reason": "expired", **kw}])


class TestCapAndDiscount(Base):
    def test_the_cap_is_the_boxes_bought_from_this_supplier(self):
        cap = returns.cap_for(self.db, self.ctx, self.sup, self.item, self.batch())
        self.assertEqual((cap["pack_size"], cap["bought_boxes"], cap["left_boxes"], cap["left_units"]), (20, 10, 10, 200))
        self.assertEqual(cap["box_value"], 3200)                       # 32.00 a box, the discounted price
        with self.assertRaises(Conflict) as e:
            self.box_return(11)
        self.assertEqual(e.exception.code, "return_exceeds_bought")
        self.assertEqual((e.exception.details["left_boxes"], e.exception.details["left_units"]), (10, 200))
        self.assertEqual((self.on_hand(), self.balance(), self.db.one("SELECT count(*) n FROM supplier_returns")["n"]),
                         (200, 32000, 0))                              # nothing moved, nothing credited

    def test_two_boxes_are_credited_at_the_invoice_price_after_its_discount(self):
        r = self.box_return(2)
        self.assertEqual(r["total"], 6400)                             # 2 x 32.00, never 2 x 40.00
        self.assertEqual([(l["qty_base"], l["unit_value"]) for l in r["lines"]], [(40, 160)])
        self.assertEqual(self.balance(), 32000 - 6400)                 # the invoice's 320.00 less the 64.00

    def test_the_invoice_extra_discount_is_the_same_discount_on_the_return(self):
        inv_id, line = self.buy(self.sup, "INV-2", "BB2", extra_discount=2000)   # 320.00 less 20.00 = 300.00
        batch = self.db.one("SELECT batch_id FROM stock_movements WHERE org_id=? AND ref_id=? AND movement_type='purchase'"
                            " ORDER BY rowid DESC LIMIT 1", (self.ctx.org_id, inv_id))["batch_id"]
        cap = returns.cap_for(self.db, self.ctx, self.sup, self.item, batch)
        self.assertEqual((cap["left_boxes"], cap["box_value"]), (10, 3000))      # 30.00 a box, not 32.00
        two = returns.create(self.db, self.ctx, self.sup,
                             [{"item_id": self.item, "batch_id": batch, "qty_packs": 2, "reason": "expired"}])
        self.assertEqual(two["total"], 6000)
        rest = returns.create(self.db, self.ctx, self.sup,
                              [{"item_id": self.item, "batch_id": batch, "qty_packs": 8, "reason": "expired"}])
        self.assertEqual(two["total"] + rest["total"], 30000)                    # exactly what was charged

    def test_a_box_from_another_supplier_invoice_is_refused(self):
        other = cat.create_supplier(self.db, self.ctx, name="مورد تاني")
        other_inv, _ = self.buy(other, "INV-9", "CC1", extra_discount=0)
        other_batch = self.db.one("SELECT batch_id FROM stock_movements WHERE org_id=? AND ref_id=? AND"
                                  " movement_type='purchase' ORDER BY rowid DESC LIMIT 1",
                                  (self.ctx.org_id, other_inv))["batch_id"]
        before = (self.on_hand(), self.balance(), self.balance(other))
        with self.assertRaises(Conflict) as e:                    # our supplier did not deliver this box
            returns.create(self.db, self.ctx, self.sup,
                           [{"item_id": self.item, "batch_id": other_batch, "qty_packs": 1, "reason": "expired"}])
        self.assertEqual(e.exception.code, "return_supplier_mismatch")
        self.assertEqual((self.on_hand(), self.balance(), self.balance(other)), before)
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_returns"))

    def test_more_boxes_than_what_is_left_of_what_was_bought_is_refused(self):
        self.box_return(9)
        with self.assertRaises(Conflict) as e:
            self.box_return(2)
        self.assertEqual(e.exception.code, "return_exceeds_bought")
        self.assertEqual((e.exception.details["left_boxes"], e.exception.details["left_units"]), (1, 20))
        self.box_return(1)                                             # the last box still goes back
        with self.assertRaises(Conflict) as e:
            self.box_return(1)
        self.assertEqual(e.exception.code, "return_exceeds_bought")

    def test_a_box_quantity_that_is_not_whole_or_matches_no_units_is_refused(self):
        for bad in (0, -1, 1.5, True, "2"):
            with self.assertRaises(ValidationFailed):
                self.box_return(bad)
        with self.assertRaises(ValidationFailed):                     # boxes and units disagree
            returns.create(self.db, self.ctx, self.sup,
                           [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 2, "qty_base": 39,
                             "reason": "expired"}])
        self.assertFalse(self.db.one("SELECT 1 FROM supplier_returns"))


class TestStockAndCostRows(Base):
    def test_the_stock_cost_and_ledger_rows_after_a_two_box_return(self):
        before_cost = self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                                  (self.ctx.org_id, self.ctx.branch_id, self.item))["avg_cost"]
        r = self.box_return(2)
        self.assertEqual(self.on_hand(), 160)                          # 200 - 2 x 20
        moves = self.db.all("SELECT batch_id, qty_delta, unit_cost, ref_line_id, ref_type, ref_id FROM stock_movements"
                            " WHERE movement_type='supplier_return' ORDER BY rowid")
        self.assertEqual(len(moves), 1)
        self.assertEqual((moves[0]["batch_id"], moves[0]["qty_delta"], moves[0]["unit_cost"]),
                         (self.batch(), -40, before_cost))             # the cost of the units that left
        self.assertEqual((moves[0]["ref_type"], moves[0]["ref_id"]), ("supplier_return", r["id"]))
        self.assertEqual(moves[0]["ref_line_id"], r["lines"][0]["id"])
        self.assertEqual(self.db.one("SELECT avg_cost FROM item_costs WHERE org_id=? AND branch_id=? AND item_id=?",
                                     (self.ctx.org_id, self.ctx.branch_id, self.item))["avg_cost"], before_cost)
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 32000 - 6400)
        cap = returns.cap_for(self.db, self.ctx, self.sup, self.item, self.batch())
        self.assertEqual((cap["left_boxes"], cap["left_units"], cap["returned_boxes"]), (8, 160, 2))

    def test_a_return_bigger_than_the_stock_left_in_the_box_is_refused(self):
        with self.db.transaction():                                    # two boxes sold: two left on the shelf
            inv.post_movement(self.db, self.ctx, item_id=self.item, qty_delta=-160, batch_id=self.batch(),
                              movement_type="sale", ref_type="sale", ref_id="synthetic")
        with self.assertRaises(Conflict) as e:
            self.box_return(3)
        self.assertEqual(e.exception.code, "insufficient_stock")
        self.assertEqual(self.on_hand(), 40)
        self.box_return(2)
        self.assertEqual(self.on_hand(), 0)


class TestApi(Base):
    def test_the_screen_asks_the_cap_and_saves_in_boxes(self):
        self.http_login()
        batch = self.batch()
        cap = self.c.get(f"/api/supplier-returns/cap?supplier={self.sup}&item={self.item}&batch={batch}", headers=H)
        self.assertEqual(cap.status_code, 200, cap.text)
        body = cap.json()
        self.assertEqual((body["pack_size"], body["left_boxes"], body["left_units"], body["box_value"]),
                         (20, 10, 200, 3200))
        r = self.c.post("/api/supplier-returns", headers=H,
                        json={"supplier_id": self.sup, "note": "علب",
                              "lines": [{"item_id": self.item, "batch_id": batch, "qty_packs": 3, "reason": "expired"}]})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["total"], [l["qty_base"] for l in d["lines"]], [l["unit_value"] for l in d["lines"]]),
                         (9600, [60], [160]))
        self.assertEqual(self.on_hand(), 140)
        over = self.c.post("/api/supplier-returns", headers=H,
                           json={"supplier_id": self.sup, "note": "أكتر من المشترى",
                                 "lines": [{"item_id": self.item, "batch_id": batch, "qty_packs": 8, "reason": "expired"}]})
        self.assertEqual(over.status_code, 409, over.text)
        self.assertEqual(over.json()["error"]["code"], "return_exceeds_bought")

    def test_a_unit_line_saves_seven_units_worth_not_a_box(self):
        # review 06/12: 1 box → وحدة → 7 units → علبة is refused in the screen, so a line left in units saves as
        # 7 units: 7 x 1.60 = 11.20 credited and 7 units off the shelf — never 20 units and 32.00.
        self.http_login()
        r = self.c.post("/api/supplier-returns", headers=H,
                        json={"supplier_id": self.sup, "note": "وحدات",
                              "lines": [{"item_id": self.item, "batch_id": self.batch(), "qty_base": 7,
                                         "reason": "expired"}]})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["total"], [l["qty_base"] for l in d["lines"]], [l["unit_value"] for l in d["lines"]]),
                         (1120, [7], [160]))
        self.assertEqual(self.on_hand(), 193)
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 32000 - 1120)


class TestMixedUnits(Base):
    def test_one_return_can_hold_a_box_line_and_a_unit_line_and_the_units_count_against_the_cap(self):
        # review 06/12: mixing a box line and a unit line on the same return is a money path. It is allowed — not
        # split, not refused — and each line is checked on its own: the box line carries the supplier's invoice,
        # its discount and the bought-boxes cap; the unit line carries the lot's unit price and the shelf check.
        # The abuse case is the second half: the 5 units returned on the unit line must still count against the
        # box cap, so 25 units are returned and only 175 (8 boxes and 15 units) are left — asking for 9 boxes
        # after that is refused.
        r = returns.create(self.db, self.ctx, self.sup,
                           [{"item_id": self.item, "batch_id": self.batch(), "qty_packs": 1, "reason": "expired"},
                            {"item_id": self.item, "batch_id": self.batch(), "qty_base": 5, "reason": "expired"}])
        self.assertEqual(r["total"], 4000)                              # 32.00 + 5 x 1.60 = 40.00
        self.assertEqual([l["qty_base"] for l in r["lines"]], [20, 5])
        self.assertEqual([l["unit_value"] for l in r["lines"]], [160, 160])
        self.assertEqual(self.on_hand(), 175)                           # 200 - 20 - 5
        self.assertEqual(sup.balance(self.db, self.ctx.org_id, self.sup), 32000 - 4000)
        cap = returns.cap_for(self.db, self.ctx, self.sup, self.item, self.batch())
        self.assertEqual((cap["returned_units"], cap["left_units"], cap["left_boxes"], cap["left_extra_units"]),
                         (25, 175, 8, 15))
        with self.assertRaises(Conflict) as e:                          # the units above are not free boxes
            self.box_return(9)
        self.assertEqual(e.exception.code, "return_exceeds_bought")
        self.assertEqual(self.on_hand(), 175)                           # nothing left the shelf on the refusal
