"""Review a10: a closed shift's money and a recorded return can't be rewritten or deleted, even by direct SQL
(like cash_movements); the normal open/sell/return/close flow still works."""
import sqlite3

from tests.test_cashier_acceptance import Base


class TestClosedShiftAndReturnGuards(Base):
    def setUp(self):
        super().setUp()
        self.sh = self.cd.open(self.ctx, 10000)
        sale = self.sell()                                                       # 40.00 cash
        self.ret = self.s.return_items(self.ctx, sale["id"], {sale["lines"][0]["id"]: 1}, refund_method="cash",
                                       reason="مرتجع تجربة")["return_id"]
        self.cd.close(self.ctx, 10000 + 4000 - 2000, note="فكة ناقصة", float_ack=True)

    def refused(self, sql, args=()):
        with self.assertRaises(sqlite3.DatabaseError):
            with self.db.transaction():
                self.db.execute(sql, args)

    def test_normal_flow_closed_the_shift_once(self):
        row = self.db.one("SELECT status, expected_cash, counted_cash, difference, float_left FROM cash_shifts"
                          " WHERE id=?", (self.sh,))
        self.assertEqual(tuple(row), ("closed", 12000, 12000, 0, 10000))
        self.assertEqual(self.db.one("SELECT total FROM sale_returns WHERE id=?", (self.ret,))["total"], 2000)

    def test_closed_shift_money_is_final(self):
        for col, val in (("expected_cash", 1), ("counted_cash", 1), ("difference", 5), ("opening_cash", 1),
                         ("float_left", 1), ("counted_detail", "{}")):
            self.refused(f"UPDATE cash_shifts SET {col}=? WHERE id=?", (val, self.sh))
        self.refused("UPDATE cash_shifts SET difference=NULL WHERE id=?", (self.sh,))
        self.refused("UPDATE cash_shifts SET status='open' WHERE id=?", (self.sh,))
        self.refused("DELETE FROM cash_shifts WHERE id=?", (self.sh,))
        row = self.db.one("SELECT status, counted_cash, difference FROM cash_shifts WHERE id=?", (self.sh,))
        self.assertEqual(tuple(row), ("closed", 12000, 0))

    def test_return_rows_are_final(self):
        for col, val in (("total", 1), ("rounding", 1), ("refund_method", "card"), ("sale_id", "x"),
                         ("org_id", "x")):
            self.refused(f"UPDATE sale_returns SET {col}=? WHERE id=?", (val, self.ret))
        self.refused("DELETE FROM sale_returns WHERE id=?", (self.ret,))
        self.assertEqual(self.db.one("SELECT total FROM sale_returns WHERE id=?", (self.ret,))["total"], 2000)

    def test_exchange_offset_is_set_once(self):
        with self.db.transaction():
            self.db.execute("UPDATE sale_returns SET exchange_offset=500 WHERE id=?", (self.ret,))
        self.refused("UPDATE sale_returns SET exchange_offset=700 WHERE id=?", (self.ret,))
        self.refused("UPDATE sale_returns SET exchange_offset=0 WHERE id=?", (self.ret,))

    def test_non_money_fields_and_a_new_shift_still_work(self):
        with self.db.transaction():
            self.db.execute("UPDATE cash_shifts SET close_note='تجربة' WHERE id=?", (self.sh,))
            self.db.execute("UPDATE sale_returns SET reason='سبب تاني' WHERE id=?", (self.ret,))
        sh2 = self.cd.open(self.ctx, 10000)
        self.cd.close(self.ctx, 10000, note="فكة ناقصة", float_ack=True)
        self.assertEqual(self.db.one("SELECT status FROM cash_shifts WHERE id=?", (sh2,))["status"], "closed")
