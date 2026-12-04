"""Phase-2 verification, part 3 (stock, stocktake, expiry). Synthetic data only.
Every test asserts the CORRECT behaviour, so a test that FAILS means the finding reproduces on the pinned sha.
Run: python -m unittest tests.test_m009_sellable_stock -v
"""
import ast
import re
import time
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from app.catalog import service as cat
from app.core import accounts
from app.core.errors import Conflict, ValidationFailed
from app.inventory import adjust, service as inv
from app.inventory.counting import Counting
from app.recalls.service import Recalls
from app.sales.cash import CashDrawer
from app.sales.service import Sales, local_today
from tests.helpers import DBTestCase
from tests.test_api import APICase, H

ROOT = Path(__file__).resolve().parent.parent
T = local_today()
JS = (ROOT / "app/web/app.js").read_text(encoding="utf-8")


def iso(days):
    return (T + timedelta(days=days)).isoformat()


class Base(DBTestCase):
    def setUp(self):
        super().setUp()
        self.cnt = Counting(self.db)
        self.rc = Recalls(self.db)

    def item(self, name="Zetafen 100mg 20 tab", **kw):
        return cat.create_item(self.db, self.ctx, {"name_en": name, "pack_size": 1, "public_price": 1000, **kw})

    def lot(self, item, no, qty, days, cost="2", owner=None, mtype="opening"):
        with self.db.transaction():
            b = inv.get_or_create_batch(self.db, self.ctx, item, no, iso(days))
            if owner:
                self.db.execute("UPDATE batches SET owner=? WHERE id=?", (owner, b))
            inv.post_movement(self.db, self.ctx, item_id=item, qty_delta=qty, batch_id=b, movement_type=mtype,
                              unit_cost=Decimal(cost) if cost is not None else None)
        return b

    def assistant(self):
        accounts.add_user(self.db, self.ctx, username="asst", full_name="a", password="Assist-Pass-2026", role_code="assistant")
        return self.login("asst", "Assist-Pass-2026")

    def notifications(self):
        return self.db.one("SELECT count(*) c FROM notifications WHERE org_id=?", (self.ctx.org_id,))["c"]


# ---------------------------------------------------------------- M-009
class TestM009(Base):
    def setUp(self):
        super().setUp()
        self.i = self.item()
        self.hosp = self.lot(self.i, "H1", 10, 100, owner="hospital")
        self.exp = self.lot(self.i, "OLD", 3, -10)

    def test_card_total_excludes_hospital_and_expired(self):
        from app.catalog.card import card
        c = card(self.db, self.ctx, self.i)
        self.assertEqual(c["stock_qty"], 0, "item card counts hospital lot + expired lot as stock")

    def test_stock_for_item_excludes_hospital(self):
        self.assertEqual(inv.stock_for_item(self.db, self.ctx, self.i, sellable_only=True)["total_qty"], 0,
                         "stock_for_item (item API) counts hospital + expired")

    def test_stock_value_excludes_hospital(self):
        from app.reports.service import stock_report
        r = stock_report(self.db, self.ctx)
        # pharmacy owns only the expired 3 units at cost 2 => 600 piastres; hospital lot must not be valued
        self.assertEqual(r["value_cost"], 600, "stock value includes the hospital lot")

    def test_expiry_list_excludes_hospital(self):
        from app.reports.service import stock_report
        no = [e["batch_no"] for e in stock_report(self.db, self.ctx)["expiring"]]
        self.assertNotIn("H1", no, "expiry list shows the hospital lot as ours")

    def test_home_alert_ignores_expired_hospital_lot(self):
        from app.reports.service import home
        with self.db.transaction():
            self.db.execute("UPDATE batches SET expiry_date=? WHERE id=?", (iso(-5), self.hosp))
            self.db.execute("UPDATE stock_balances SET qty=0 WHERE batch_key=?", (self.exp,))
        texts = [a["text"] for a in home(self.db, self.ctx)["alerts"]]
        self.assertFalse([t for t in texts if "انتهت صلاحيتها" in t], "home says a hospital lot must come off our shelf")


class TestM009Api(APICase):
    def test_search_stock_qty_is_sellable_stock(self):
        i = cat.create_item(self.db, self.ctx, {"name_en": "Zetafen 100mg 20 tab", "pack_size": 1, "public_price": 1000})
        with self.db.transaction():
            h = inv.get_or_create_batch(self.db, self.ctx, i, "H1", iso(100))
            self.db.execute("UPDATE batches SET owner='hospital' WHERE id=?", (h,))
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=10, batch_id=h, movement_type="opening", unit_cost=Decimal("2"))
            e = inv.get_or_create_batch(self.db, self.ctx, i, "OLD", iso(-10))
            inv.post_movement(self.db, self.ctx, item_id=i, qty_delta=3, batch_id=e, movement_type="opening", unit_cost=Decimal("2"))
        self.http_login()
        r = self.c.get("/api/items?q=Zetafen&stock=only&meta=1", headers=H).json()
        row = r["items"][0] if r.get("items") else None
        self.assertIsNone(row, f"sale-screen search offers the item with stock_qty={row and row.get('stock_qty')} "
                               f"nearest_expiry={row and row.get('nearest_expiry')} though nothing is sellable")
