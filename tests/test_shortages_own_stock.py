"""The shortages list reads the pharmacy's own shelf and its own sales, as the order plan does (N5, review 15/12/2026).

The hospital's boxes stand in the same branch and are not the pharmacy's to sell: fifty of them hid that the pharmacy had none
of its own left. Invented data."""
from decimal import Decimal

from app.catalog import service as cat
from app.db import new_id
from app.inventory import service as inv
from app.procurement import suppliers
from tests.helpers import DBTestCase


class TestShortagesOwnStock(DBTestCase):
    def item(self, name, own=0, hospital=0, sold=0, hospital_sold=0, **kw):
        it = cat.create_item(self.db, self.ctx, {"name_en": name, "public_price": 1000, **kw})
        with self.db.transaction():
            for owner, had, gone in (("pharmacy", own + sold, sold), ("hospital", hospital + hospital_sold, hospital_sold)):
                if not had:
                    continue
                lot = inv.get_or_create_batch(self.db, self.ctx, it, owner[0].upper(), "2032-01-31", "month", owner=owner)
                move = lambda q, kind: inv.post_movement(self.db, self.ctx, item_id=it, qty_delta=q, batch_id=lot, movement_type=kind,   # noqa: E731
                                                         unit_cost=Decimal(5), ref_type="sale" if kind == "sale" else None, ref_id=new_id())
                move(had, "opening")
                if gone:
                    move(-gone, "sale")
        return it

    def rows(self):
        return {r["name_en"]: (r["stock"], r["sold_60d"], r["reasons"], r["suggest_base"]) for r in suppliers.shortages(self.db, self.ctx)}

    def test_the_hospitals_boxes_do_not_hide_an_empty_shelf(self):
        self.item("Zanempty Tab", hospital=50, sold=10, min_stock=3)
        self.item("Zangone Tab", hospital=50, sold=10)
        self.item("Zanfull Tab", own=20, hospital=50, sold=10, min_stock=3)
        self.assertEqual(self.rows(), {"Zanempty Tab": (0, 10, ["below_min", "sold_out"], 6), "Zangone Tab": (0, 10, ["sold_out"], 5)})

    def test_what_the_hospital_took_is_not_the_pharmacys_sale(self):
        self.item("Zanward Tab", hospital_sold=30)
        self.item("Zanboth Tab", sold=4, hospital_sold=30)
        self.assertEqual(self.rows(), {"Zanboth Tab": (0, 4, ["sold_out"], 2)})

    def test_a_recalled_lot_is_no_stock(self):
        it = self.item("Zanrecall Tab", own=9, min_stock=3)
        self.assertEqual(self.rows(), {})
        lot = self.db.one("SELECT id FROM batches WHERE item_id=?", (it,))["id"]
        self.db.conn.execute("PRAGMA foreign_keys=OFF")
        with self.db.transaction():
            self.db.execute("INSERT INTO recall_matches (id, org_id, notice_item_id, item_id, batch_id, match_basis, qty_in_stock, status)"
                            " VALUES (?,?,'x',?,?,'batch_only',9,'confirmed')", (new_id(), self.ctx.org_id, it, lot))
        self.db.conn.execute("PRAGMA foreign_keys=ON")
        self.assertEqual(self.rows(), {"Zanrecall Tab": (0, 0, ["below_min"], 6)})
