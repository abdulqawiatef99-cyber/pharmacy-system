"""Review c-purchasing 7: «آخر مورد» is the latest approved purchase by the invoice's own date, entry time
(approved_at) only between invoices of the same day. The smart order and the purchases plan agree on it."""
from datetime import timedelta

from app.catalog import card
from app.db import new_id
from app.procurement import smart_order as so
from tests.test_u4_purchase_plan import TODAY, PlanBase


class TestLastSupplier(PlanBase):
    def setUp(self):
        super().setUp()
        self.it = self.item("Asked Drops")
        card.set_shortage(self.db, self.ctx, self.it, True)       # always on both screens

    def _invoice(self, supplier, *, dated, entered):
        pid = new_id()
        at = (TODAY - timedelta(days=entered)).isoformat() + "T10:00:00.000Z"
        with self.db.transaction():
            self.db.execute("INSERT INTO purchase_invoices (id, org_id, branch_id, supplier_id, invoice_no, invoice_date,"
                            " status, source_type, approved_at, created_at) VALUES (?,?,?,?,?,?,'approved','manual',?,?)",
                            (pid, self.ctx.org_id, self.ctx.branch_id, supplier, pid,
                             (TODAY - timedelta(days=dated)).isoformat(), at, at))
            self.db.execute("INSERT INTO purchase_invoice_lines (id, invoice_id, org_id, line_no, raw_name, item_id, qty,"
                            " bonus_qty, public_price, unit_net_price, match_status, match_method)"
                            " VALUES (?,?,?,1,'x',?,10,0,5000,4000,'confirmed','manual')",
                            (new_id(), pid, self.ctx.org_id, self.it))

    def _last(self):
        smart = {r["item_id"]: r for r in so.smart_order(self.db, self.ctx, today=TODAY)["rows"]}[self.it]["last"]
        plan = self.rows()[self.it]["last"]
        return smart["supplier_id"], plan["supplier_id"]

    def test_an_old_invoice_entered_late_is_not_the_last_purchase(self):
        self._invoice(self.s2, dated=3, entered=2)       # bought from B three days ago
        self._invoice(self.s1, dated=8, entered=1)       # last week's paper from A, typed in yesterday
        self.assertEqual(self._last(), (self.s2, self.s2))

    def test_same_invoice_day_the_later_entry_wins(self):
        self._invoice(self.s1, dated=5, entered=4)
        self._invoice(self.s2, dated=5, entered=1)
        self.assertEqual(self._last(), (self.s2, self.s2))
