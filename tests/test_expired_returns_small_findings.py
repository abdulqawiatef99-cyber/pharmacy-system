"""The small findings of the independent reader on the expired returns (974, P2-1 to P2-4, 24/12/2026): a line with a bonus that goes back whole is worth
what was paid for it, the register's paper does not count the same boxes twice, a request is not older than the expiry it speaks of, and the ordinary
return leaves alone what was put apart. Invented data only."""
from datetime import timedelta

from app.core.errors import Conflict
from app.procurement import expired_papers, expired_returns as er, returns
from tests.test_expired_returns import HERE, TODAY, Expired


class TestTheSmallFindings(Expired):
    def put_apart(self, name, *bought, days=5, **more):
        """Boxes of one item, bought and expired, and the rows of the register that hold them."""
        it = self.item(name)
        for boxes, net, extra in bought:
            self.buy(it, boxes, net, **extra)
        self.lot_id = self.expire(it, days=days)
        rows = er.set_aside(self.db, self.ctx, [self.line(w, **more) for w in self.board()["waiting"] if w["item_id"] == it])["rows"]
        return it, rows

    def take(self, rows, *taken, **more):
        q = er.ask(self.db, self.ctx, self.sup, rows)
        return er.received(self.db, self.ctx, q["id"], TODAY.isoformat(), "R-1", [{"id": r, "taken": n, **more} for r, n in zip(rows, taken)])

    def test_a_line_with_a_bonus_that_goes_back_whole_is_worth_what_was_paid(self):
        it, rows = self.put_apart("Zan Whole", (10, 8000, {"bonus": 2}))
        before = self.owed(self.sup)
        self.take(rows, 12)                                                                # nothing of it was sold: nobody has to say a value
        self.assertEqual((self.owed(self.sup) - before, self.balance(it)), (-80000, 0))    # 66.66 a box gave 799.92, and 66.67 was refused
        it, rows = self.put_apart("Zan Part", (10, 8000, {"bonus": 2}))
        with self.assertRaisesRegex(Exception, "بونص"):
            self.take(rows, 11)                                                            # one stays: which of them were paid for is not known

    def test_the_paper_says_what_he_left(self):
        it, rows = self.put_apart("Zan Six", (6, 8000, {}))
        self.take(rows, 4)
        [left] = [w for w in self.board()["waiting"] if w["item_id"] == it]
        self.assertEqual(left["qty"], 2)
        er.set_aside(self.db, self.ctx, [self.line(left)])
        day = TODAY.isoformat()
        page = expired_papers.register_page(HERE, er.register(self.db, self.ctx, day, day), day, day)
        self.assertEqual(page.count("، استلم المورد منها 4"), 1)                            # six of them, four taken; and a row of two: six boxes, not eight
        it, rows = self.put_apart("Zan None", (3, 8000, {}))
        self.take(rows, 0)
        page = expired_papers.register_page(HERE, er.register(self.db, self.ctx, day, day), day, day)
        self.assertIn("، ولم يستلم المورد منها شيئًا", page)

    def test_a_request_is_not_older_than_the_expiry(self):
        _, rows = self.put_apart("Zan Day", (2, 8000, {}), days=5)
        ask = lambda days: er.ask(self.db, self.ctx, self.sup, rows, requested_on=(TODAY - timedelta(days=days)).isoformat())      # noqa: E731
        self.refused("asked_before_expiry", ask, 10000)
        self.refused("asked_before_expiry", ask, 6)
        self.assertEqual(self.board()["requests"], [])
        self.assertEqual(ask(5)["request_no"], 1)                                          # the paper he had given him that very day, written today

    def test_the_ordinary_return_leaves_alone_what_was_put_apart(self):
        it = self.item("Zan Aside")
        self.buy(it, 5, 8000)
        lot = self.expire(it)
        [w] = [w for w in self.board()["waiting"] if w["item_id"] == it]
        [row] = er.set_aside(self.db, self.ctx, [self.line(w, qty_base=3)])["rows"]
        back = lambda boxes: returns.create(self.db, self.ctx, self.sup, [{"item_id": it, "batch_id": lot, "qty_packs": boxes, "reason": "expired"}])      # noqa: E731
        with self.assertRaises(Conflict) as e:
            back(3)
        self.assertEqual((e.exception.code, self.balance(it)), ("lot_kept_for_supplier", 5))
        self.assertIn("Zan Aside", e.exception.message)
        self.refused("lot_kept_for_supplier", returns.create, self.db, self.ctx, self.sup,
                     [{"item_id": it, "batch_id": lot, "qty_packs": 2, "reason": "expired"}, {"item_id": it, "batch_id": lot, "qty_packs": 1, "reason": "damaged"}])      # on two lines too
        invoice = self.db.one("SELECT l.id, l.invoice_id FROM purchase_invoice_lines l WHERE l.item_id=?", (it,))
        self.refused("lot_kept_for_supplier", returns.create_from_invoice, self.db, self.ctx, self.sup, invoice["invoice_id"],
                     [{"purchase_line_id": invoice["id"], "paid_units": 5, "bonus_units": 0, "reason": "expired"}])      # nor by its invoice
        self.assertEqual(self.balance(it), 5)
        back(2)                                                                            # the two that are not in the register
        self.assertEqual(self.balance(it), 3)
        er.undo(self.db, self.ctx, row)
        back(3)
        self.assertEqual(self.balance(it), 0)

    def test_a_lot_that_holds_less_than_the_receipt_says_what_to_correct(self):
        from app.inventory import service as inv
        it, rows = self.put_apart("Zan Less", (3, 8000, {}))
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=-2, batch_id=self.lot_id, movement_type="adjustment")
        e = self.refused("return_line_short", self.take, rows, 3)
        self.assertIn("صحّح السجل", e.message)


del Expired                                                                                # its own tests run in their own file


if __name__ == "__main__":
    import unittest
    unittest.main()
