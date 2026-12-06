"""Sale screen (owner): the lots behind an item's balance and the line's discount, shown to a person with costs.read.
The cashier's screen (no costs.read) stays as it is and the server does not send the lots to it. Synthetic data only."""
import unittest
from decimal import Decimal

from app.core import accounts
from tests.test_sales import SalesCase


class TestLotsOnTheLine(SalesCase):
    def setUp(self):
        super().setUp()
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026",
                          role_code="assistant")
        self.actx = self.login("asst", "Assist-Pass-2026")

    def line(self, units=1):
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=units)
        return sid

    def test_with_costs_read_and_more_than_a_pack_the_lots_come_nearest_expiry_first(self):
        sid = self.line()
        item = self.s.get(self.ctx, sid)["lines"][0]["item"]
        self.assertEqual([(b["qty"], b["sells"]) for b in item["batches"]], [(3, True), (10, False)])
        self.assertLess(item["batches"][0]["expiry_date"], item["batches"][1]["expiry_date"])

    def test_the_lot_the_line_takes_from_is_marked_and_follows_the_quantity(self):
        sid = self.line(units=4)                      # OLD has 3: the line now takes from both lots
        item = self.s.get(self.ctx, sid)["lines"][0]["item"]
        self.assertEqual([b["sells"] for b in item["batches"]], [True, True])

    def test_without_costs_read_the_server_does_not_send_the_lots(self):
        if self.actx.can("costs.read"):
            self.skipTest("assistant has costs.read here")
        self.s.get(self.ctx, self.line())              # an invoice is the seller's; read it as the owner's own
        sid = self.s.create(self.actx)
        self.s.add_line(self.actx, sid, self.pan, units=1)
        self.assertNotIn("batches", self.s.get(self.actx, sid)["lines"][0]["item"])

    def test_one_pack_or_less_left_shows_no_lots(self):
        from app.inventory import service as inv
        item = self.exp_item                           # an item with one lot only, 4 units, expired: not sellable
        sid = self.s.create(self.ctx)
        self.s.add_line(self.ctx, sid, self.pan, units=1)
        with self.db.transaction():
            for r in self.db.all("SELECT batch_key, qty FROM stock_balances WHERE item_id=? AND qty>0", (self.pan,)):
                inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=-r["qty"] + (1 if r["batch_key"] else 0),
                                  batch_id=r["batch_key"] or None, movement_type="adjustment", reason="damaged")
        got = self.s.get(self.ctx, sid)["lines"][0]["item"]
        self.assertLessEqual(got["stock"], 2 * 1)
        self.assertNotIn("batches", got)

    def test_a_recalled_lot_is_not_in_the_lots_line(self):
        from app.db import new_id
        sid = self.line()
        old = self.db.one("SELECT id FROM batches WHERE item_id=? AND batch_no='OLD'", (self.pan,))["id"]
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis,"
                            " qty_in_stock, status) VALUES (?,?,?,?,?,?,?,?)",
                            (new_id(), self.ctx.org_id, "x", self.pan, old, "batch_only", 3, "confirmed"))
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        item = self.s.get(self.ctx, sid)["lines"][0]["item"]
        self.assertEqual([b["qty"] for b in item["batches"]], [10])       # only the NEW lot is left to sell

    def test_the_line_discount_and_its_percent_come_from_the_server(self):
        # a 0.01 EGP discount on a 33.00 pack: the existing helper rounds the percent UP (0.04%), browser rounding
        # would say 0.03%; an invoice discount on top is its own value
        from app.catalog import service as cat
        from app.inventory import service as inv
        it = cat.create_item(self.db, self.ctx, {"name_en": "Odd Price", "pack_size": 1, "public_price": 3300})
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=5, batch_id=None, movement_type="opening",
                              unit_cost=Decimal("10"))
        sid = self.s.create(self.ctx)
        d = self.s.add_line(self.ctx, sid, it, units=1)
        self.s.update_line(self.ctx, sid, d["lines"][0]["id"], discount_amount=1)
        l = self.s.get(self.ctx, sid)["lines"][0]
        self.assertEqual((l["line_discount"], l["line_discount_bp"], l["invoice_share"]), (1, 4, 0))

    def test_the_cashier_gets_neither_value(self):
        if self.actx.can("costs.read"):
            self.skipTest("assistant has costs.read here")
        sid = self.s.create(self.actx)
        self.s.add_line(self.actx, sid, self.pan, units=1)
        l = self.s.get(self.actx, sid)["lines"][0]
        self.assertNotIn("line_discount", l)


if __name__ == "__main__":
    unittest.main()
