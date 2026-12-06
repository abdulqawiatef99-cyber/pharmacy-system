"""Item movement report (owner request و): one signed quantity, the balance before and after every movement,
the invoice number in its own column, a movement-type filter, and E-Stock's old movements in their own section.

Display only: nothing here writes stock, money or a movement of its own. Synthetic data only.
"""
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from app.catalog import card
from app.catalog import service as cat
from app.core.errors import Forbidden, ValidationFailed
from app.inventory import adjust
from app.inventory import service as inv
from app.inventory.counting import Counting
from app.procurement import returns
from tests.helpers import today
from tests.test_api import APICase, H
from tests.test_cashier_acceptance import Base

APP_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "app.js"
HEAD = ("<th>اليوم والوقت</th><th>الحركة</th><th>رقم الفاتورة</th><th>البيان</th><th>التشغيلة</th>"
        "<th>الصلاحية</th><th>الكمية</th><th>الرصيد قبل</th><th>الرصيد بعد</th><th>بواسطة</th>")


class Moves(Base):
    """The fixture's item arrives with one purchase of 20 base units, so every balance below is built on it."""

    def setUp(self):
        super().setUp()
        self.cd.open(self.ctx, 0)

    def moves(self, **kw):
        return card.movements(self.db, self.ctx, self.pan, today(), today(), **kw)

    def lot(self, batch_no="B1"):
        return self.db.one("SELECT id FROM batches WHERE org_id=? AND item_id=? AND batch_no=?",
                           (self.ctx.org_id, self.pan, batch_no))["id"]

    # ---------------------------------------------------------------- 1-4: the row itself
    def test_one_signed_quantity_with_the_balance_before_and_after(self):
        self.sell(units=2)                                        # 2 of the 20 units leave the shelf
        m = self.moves()
        self.assertEqual((m["opening"], m["closing"]), (0, 18))
        self.assertEqual([r["qty_delta"] for r in m["rows"]], [20, -2])
        self.assertEqual([r["balance_before"] for r in m["rows"]], [0, 20])
        self.assertEqual([r["balance"] for r in m["rows"]], [20, 18])
        self.assertEqual([r["label"] for r in m["rows"]], ["شراء", "بيع"])

    def test_the_invoice_number_is_its_own_column(self):
        sale = self.sell(units=2)
        no = self.db.one("SELECT sale_no FROM sales WHERE id=?", (sale["id"],))["sale_no"]
        row = self.moves()["rows"][-1]
        self.assertEqual(row["doc_no"], str(no))
        self.assertEqual(row["statement"], "")       # the ledger's own «فاتورة N» note is not printed twice
        self.assertIsNone(self.moves()["rows"][0]["doc_no"])      # the fixture's receipt carries no invoice

    def test_a_stocktake_shows_the_counts_title_and_no_invoice_number(self):
        cnt = Counting(self.db)
        sid = cnt.create(self.ctx, title="جرد الرف الأول", scope="items", item_ids=[self.pan])
        cnt.record(self.ctx, sid, item_id=self.pan, qty=17)
        cnt.approve(self.ctx, sid, shortage_reason="lost")
        row = next(r for r in self.moves()["rows"] if r["movement_type"] == "adjustment")
        self.assertIsNone(row["doc_no"])
        self.assertEqual(row["statement"], "جرد: جرد الرف الأول")

    def test_a_manual_adjustment_says_its_reason_in_arabic(self):
        adjust.adjust(self.db, self.ctx, self.pan, qty_delta=-1, reason="damaged", note="كسر")
        row = next(r for r in self.moves()["rows"] if r["movement_type"] == "damage")
        self.assertIsNone(row["doc_no"])
        self.assertEqual(row["statement"], "تالف / هالك — كسر")

    def test_a_supplier_return_shows_its_return_number_and_the_supplier(self):
        supplier = cat.create_supplier(self.db, self.ctx, name="مورد تجريبي")
        r = returns.create(self.db, self.ctx, supplier, [{
            "item_id": self.pan, "batch_id": self.lot(), "qty_base": 2, "reason": "overstock"}])
        row = next(r for r in self.moves()["rows"] if r["movement_type"] == "supplier_return")
        self.assertEqual(row["doc_no"], str(r["return_no"]))
        self.assertEqual(row["statement"], "مرتجع مورد · مورد تجريبي")

    def test_the_expiry_column_keeps_its_precision(self):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, self.pan, "M1", "2029-05-01")
            self.db.execute("UPDATE batches SET expiry_precision='month' WHERE id=?", (b,))
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=4, batch_id=b,
                              movement_type="purchase", unit_cost=Decimal("15"))
        row = next(r for r in self.moves()["rows"] if r["batch_no"] == "M1")
        self.assertEqual((row["expiry_date"], row["expiry_precision"]), ("2029-05-01", "month"))

    # ---------------------------------------------------------------- 5: the filter
    def test_the_type_filter_hides_rows_and_keeps_every_balance_true(self):
        self.sell(units=2)
        every, sales = self.moves(), self.moves(move_type="sale")
        self.assertEqual([r["movement_type"] for r in sales["rows"]], ["sale"])
        self.assertEqual((sales["rows"][0]["balance_before"], sales["rows"][0]["balance"]), (20, 18))
        self.assertEqual(sales["closing"], every["closing"])          # the item's balance, not the shown total
        self.assertEqual([t["type"] for t in sales["totals"]], ["sale"])
        self.assertEqual({t["type"]: t["count"] for t in sales["types"]}, {"purchase": 1, "sale": 1})
        with self.assertRaises(ValidationFailed):
            self.moves(move_type="nonsense")

    def test_it_still_needs_inventory_read(self):
        ctx = replace(self.ctx, permissions=frozenset({"items.read"}))
        with self.assertRaises(Forbidden):
            card.movements(self.db, ctx, self.pan, today(), today())


class TestMovementRoute(APICase):
    def test_the_route_passes_the_type_filter_and_refuses_an_unknown_one(self):
        self.http_login()
        with self.db.transaction():
            inv.post_movement(self.db, self.ctx, item_id=self.pan, qty_delta=5, movement_type="purchase",
                              unit_cost=Decimal("10"))
        d = today()
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["filter"])
        self.assertIn("balance_before", r.json()["rows"][0])
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}&type=sale", headers=H)
        self.assertEqual((r.status_code, r.json()["filter"]), (200, "sale"))
        r = self.c.get(f"/api/items/{self.pan}/movements?from={d}&to={d}&type=bogus", headers=H)
        self.assertEqual(r.status_code, 422, r.text)          # validation_failed


class TestMovementScreen(unittest.TestCase):
    """The screen itself, read from app.js: the columns, the filter and the E-Stock section under the table."""

    def setUp(self):
        self.js = APP_JS.read_text(encoding="utf-8")

    def test_the_table_has_the_spec_columns_in_order(self):
        self.assertIn(HEAD, self.js)
        self.assertNotIn("<th>وارد</th><th>صادر</th>", self.js)     # one signed quantity replaced the two columns
        self.assertIn("${r.qty_delta > 0 ? \"+\" : \"\"}${esc(q(r.qty_delta))}", self.js)
        self.assertIn("${esc(q(r.balance_before))}</td><td>${esc(q(r.balance))}", self.js)

    def test_the_closing_line_sits_under_the_table(self):
        self.assertIn("رصيد الصنف لحد <bdi dir=\"ltr\">${esc(dmyDay(mv.to))}", self.js)

    def test_the_type_filter_is_wired_to_the_read(self):
        self.assertIn('<select id="mvTypeSel">', self.js)
        self.assertIn("&type=${encodeURIComponent(mvType)}", self.js)
        self.assertIn('mv.types.map((t) => `<option value="${esc(t.type)}">', self.js)

    def test_the_old_estock_movements_get_their_own_section_under_the_table(self):
        self.assertIn('<div id="mvBox"></div><div id="mvEs"></div>', self.js)
        self.assertIn("حركات إي ستوك القديمة (قبل تشغيل البرنامج)", self.js)
        self.assertIn('ME.permissions.includes("items.read")', self.js)
        self.assertIn("/api/estock/items/${encodeURIComponent(id)}/history", self.js)
        self.assertIn("إي ستوك ماسجلش الرصيد قبل وبعد ولا الموظف", self.js)

    def test_the_export_carries_the_same_columns(self):
        self.assertIn('[Tx("اليوم والوقت"), Tx("الحركة"), Tx("رقم الفاتورة"), Tx("البيان"), Tx("التشغيلة"), '
                      'Dt("الصلاحية"), N("الكمية بالوحدة"), N("الرصيد قبل"), N("الرصيد بعد"), Tx("بواسطة")]', self.js)
        self.assertIn('`رصيد الصنف لحد ${dmyDay(mv.to)}`', self.js)
