"""Review a-money 6: the card part of an old E-Stock invoice's return leaves the card account, as the card part of a
program sale's return does (money.refund_tender). Synthetic data only."""
from app.finance import money
from tests.test_estock_returns import _Base, tables


class TestEStockReturnCardPart(_Base):
    TABLES = staticmethod(lambda: tables(
        Back_sales_header=[{"back_sales_id": "1", "sales_id": "1", "customer_id": "1", "total_bill_net": "30.0000"}],
        Back_Sales_details=[{"back_sales_id": "1", "sales_id": "1", "product_id": "1", "back_amount": "1"}]))

    def card_moves(self, account):
        return [(r["amount"], r["kind"], r["ref_type"], r["ref_id"]) for r in self.db.all(
            "SELECT amount, kind, ref_type, ref_id FROM money_movements WHERE org_id=? AND account_id=? ORDER BY rowid",
            (self.ctx.org_id, account))]

    def test_card_part_leaves_the_routed_card_account_once(self):
        bank = money.create_account(self.db, self.ctx, "حساب البطاقة", "bank")["id"]
        money.set_route(self.db, self.ctx, "card", None, bank)
        r = self.ret({"2": 7})
        self.assertEqual(r["parts"], {"account": 0, "cash": 2000, "card": 1500})
        self.assertEqual(self.card_moves(bank), [(-1500, "refund", "sale_return", "1")])
        self.assertEqual(money.balance(self.db, self.ctx.org_id, bank), -1500)
        self.ret({"2": 7})                                     # a retry with the same key writes nothing
        self.assertEqual(money.balance(self.db, self.ctx.org_id, bank), -1500)

    def test_no_card_route_the_return_still_goes_through(self):
        r = self.ret({"2": 7})                                 # as a program sale's card return: nothing to post to
        self.assertEqual(r["parts"]["card"], 1500)
        self.assertFalse(self.db.one("SELECT 1 FROM money_movements WHERE kind='refund'"))
