"""An old E-Stock invoice of an item whose old card was «box of 1» and whose pack was decided at the move (invented data).

The old card had one unit, so a strip and a box were both «1» of it. After the move the card says 10 strips: one strip sold at
10.00 came back as ten, and nine strips nobody had stood on the shelf at a tenth of their cost."""
import json

from app.core.errors import ValidationFailed
from app.dataimport import estock_history as eh
from app.sales import estock_returns as er
from tests.test_estock_db_import import product
from tests.test_estock_sold_unit import Old, archive, back, sale

ONE = ("1", 1)                                      # the card's only unit, whatever was sold


class TestAnOldCardOfOne(Old):
    def move(self, *sales, pack=10, docs=()):
        t = archive()
        t["Products"].append(product(13, "203", "Testocard 100 tab", sell_price="100.0000", buy_price="80.0000"))
        for sid, amount, price, cost in sales:
            sale(t, sid, 13, amount, ONE, price, cost=cost)
        for sid, amount, money in docs:
            back(t, sid, 13, amount, money, back_unit_change="1", back_price=money)
        decided = self.tmp / "packs.json"
        decided.write_text(json.dumps({"packs": {"203": pack}}), encoding="utf-8")
        self.assertTrue(self.run_import(tables=t, packs_file=decided)["ok"])
        self.it = self.item("203")
        self.assertEqual(self.it["pack_size"], pack)

    def take(self, sid, units, key=None):
        out = er.return_items(self.db, self.ctx, str(sid), {"1": units}, reason="رجع من العميل", key=key or f"k{sid}")
        m = self.db.one("SELECT qty_delta q, unit_cost c FROM stock_movements WHERE ref_type='estock_sale_return' AND ref_id=?"
                        " ORDER BY rowid DESC LIMIT 1", (str(sid),))
        return out["refund"], m["q"], float(m["c"])

    def test_a_strip_comes_back_as_a_strip_and_a_box_as_a_box(self):
        self.move((1, 1, "10.0000", "8.0000"), (2, 1, "100.0000", "80.0000"), (3, 4, "10.0000", "8.0000"),
                  (4, 1, "85.0000", "80.0000"), (5, 2, "8.0000", "6.4000"), (6, 1, "75.0000", "60.0000"))
        self.assertEqual([self.lines(n) for n in range(1, 7)], [[(1, 0)], [(10, 0)], [(4, 0)], [(10, 0)], [(2, 0)], [(10, 0)]])
        self.assertEqual(self.take(1, 1), (1000, 1, 8.0))
        self.assertEqual(self.take(2, 10), (10000, 10, 8.0))
        self.assertEqual(self.take(3, 3), (3000, 3, 8.0))
        self.assertEqual(self.lines(3), [(4, 3)])
        self.assertEqual(self.take(6, 10), (7500, 10, 6.0))                # a box at the price of some months ago

    def test_what_e_stock_took_back_itself_is_in_the_same_unit(self):
        self.move((1, 5, "10.0000", "8.0000"), (2, 1, "100.0000", "80.0000"), docs=((1, 2, "20.0000"), (2, 1, "100.0000")))
        self.assertEqual([self.lines(1), self.lines(2)], [[(5, 2)], [(10, 10)]])

    def test_a_strip_of_a_card_that_counts_tablets_moves_no_stock(self):
        """30 tablets in 3 strips: the card says 30, and the line sold a strip. It is neither a tablet nor the box."""
        self.move((1, 1, "33.3300", "26.6700"), (2, 1, "100.0000", "80.0000"), pack=30)
        self.assertEqual([self.lines(1), self.lines(2)], [[(None, 0)], [(30, 0)]])
        with self.assertRaises(ValidationFailed) as e:
            self.take(1, 30)
        self.assertEqual(e.exception.code, "fractional_line")
        self.assertEqual(self.db.one("SELECT count(*) n FROM stock_movements WHERE ref_type='estock_sale_return'")["n"], 0)

    def test_the_claim_and_the_customers_items_read_the_same_line(self):
        self.move((1, 1, "10.0000", "8.0000"), (2, 1, "100.0000", "80.0000"), (3, 4, "10.0000", "8.0000"))
        self.assertEqual(self.claimed(), {"1": ("1", "10.00", "8.00"), "2": ("1", "100.00", "80.00"), "3": ("4", "40.00", "32.00")})
        cust = self.db.one("SELECT id FROM customers WHERE name='أحمد تجربة'")["id"]
        qty = lambda: next(r["qty"] for r in eh.customer_items(self.db, self.ctx, cust) if r["item_id"] == self.it["id"])   # noqa: E731
        self.assertEqual(qty(), "1.5")                                     # a strip, a box and four strips, in boxes
        self.take(1, 1)
        self.take(3, 1)
        self.assertEqual(self.claimed(), {"2": ("1", "100.00", "80.00"), "3": ("3", "30.00", "24.00")})

    def test_a_return_written_before_this_took_the_whole_strip(self):
        """The record of such a return said ten units for the one strip: nothing is left of the line, and nothing is claimed."""
        self.move((1, 1, "10.0000", "8.0000"), (2, 1, "100.0000", "80.0000"))
        self.take(1, 1)
        with self.db.transaction():
            self.db.execute("DROP TRIGGER audit_log_no_update")
            r = self.db.one("SELECT id, after_json FROM audit_log WHERE action=?", (er.ACTION,))
            self.db.execute("UPDATE audit_log SET after_json=? WHERE id=?", (json.dumps({**json.loads(r["after_json"]), "lines": {"1": 10}}), r["id"]))
        with self.assertRaises(Exception) as e:
            self.take(1, 1, key="again")
        self.assertEqual(e.exception.code, "return_exceeds_sold")
        self.assertEqual(list(self.claimed()), ["2"])

    def test_items_whose_old_card_had_its_units_are_as_before(self):
        self.move((1, 1, "10.0000", "8.0000"))
        self.assertEqual(self.lines(900), [(10, 0)])                       # a strip of 10 of the 30 tablets, by the old column
        self.assertEqual(self.lines(901), [(30, 0)])
