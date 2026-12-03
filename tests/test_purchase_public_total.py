"""Owner request 22 (2/12): the purchase invoice shows «إجمالي الجمهور» (paid packs at the public price) and
«متوسط خصم الفاتورة» = (public total - calculated net total) / public total. Display only: nothing is stored and
no purchase amount changes. Integer piastres, the percent in basis points rounded half up. Synthetic data only."""
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from app import config
from app.catalog import service as cat
from app.purchasing import validation
from app.purchasing.service import Purchasing
from tests.helpers import DBTestCase

FUT = (date.today() + timedelta(days=500)).isoformat()
ROOT = Path(__file__).resolve().parent.parent


class TestPublicTotal(DBTestCase):
    def setUp(self):
        super().setUp()
        self.p = Purchasing(self.db, replace(config.load(), upload_dir=self.tmp / "u"))
        self.sup = cat.create_supplier(self.db, self.ctx, name="شركة تجربة", supplier_type="company")
        self.a = cat.create_item(self.db, self.ctx, {"name_en": "Public total one", "public_price": 10000})
        self.b = cat.create_item(self.db, self.ctx, {"name_en": "Public total two", "public_price": 3333})
        self.inv = self.p.create_manual(self.ctx, supplier_id=self.sup)

    def line(self, item, qty, public, net, **more):
        self.p.add_line(self.ctx, self.inv, {"item_id": item, "qty": qty, "public_price": public,
                                             "unit_net_price": net, "line_total": qty * net, "batch_no": "B1",
                                             "expiry_date": FUT, **more}, None)

    def head(self):
        return self.p.get(self.ctx, self.inv)["invoice"]

    def test_public_total_and_average_discount(self):
        self.line(self.a, 2, 10000, 8000)             # 200.00 public, 160.00 net
        self.line(self.b, 3, 3333, 2500, bonus_qty=1)  # 99.99 public (the free pack is not counted), 75.00 net
        inv = self.head()
        self.assertEqual(inv["public_total"], 29999)
        self.assertEqual(inv["computed_total"], 23500)
        self.assertEqual(inv["avg_discount_bp"], 2166)   # 6499 / 29999 = 21.664% -> 21.66%

    def test_extra_invoice_discount_counts_in_the_average(self):
        self.line(self.a, 1, 10000, 8000)
        self.p.update_header(self.ctx, self.inv, {"extra_discount": 500}, None)
        inv = self.head()
        self.assertEqual((inv["public_total"], inv["avg_discount_bp"]), (10000, 2500))

    def test_line_without_public_price_gives_no_average(self):
        self.line(self.a, 1, 10000, 8000)
        self.line(self.b, 1, None, 2500)
        inv = self.head()
        self.assertEqual(inv["public_total"], 10000)      # what is known so far
        self.assertIsNone(inv["avg_discount_bp"])         # an average over part of the invoice would mislead

    def test_empty_invoice(self):
        inv = self.head()
        self.assertIsNone(inv["public_total"])
        self.assertIsNone(inv["avg_discount_bp"])

    def test_half_up_and_integers(self):
        lines = [{"qty": 1, "public_price": 30000}]
        self.assertEqual(validation.public_total(lines), (30000, True))
        self.assertEqual(validation.average_discount_bp(30000, 29999), 0)      # 0.0033% -> 0.00%
        self.assertEqual(validation.average_discount_bp(20000, 19999), 1)      # 0.005% -> 0.01% (half up)
        self.assertEqual(validation.average_discount_bp(10000, 10500), -500)   # net above public: shown as it is
        self.assertIsNone(validation.average_discount_bp(0, 0))
        self.assertIsInstance(validation.average_discount_bp(29999, 23500), int)

    def test_nothing_stored(self):
        self.line(self.a, 2, 10000, 8000)
        self.head()
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(purchase_invoices)")}
        self.assertFalse({"public_total", "avg_discount_bp"} & cols)

    def test_screen_shows_both(self):
        js = (ROOT / "app" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("إجمالي الجمهور<b>${inv.public_total == null", js)
        self.assertIn("متوسط خصم الفاتورة<b>${inv.avg_discount_bp == null", js)
        en = (ROOT / "app" / "web" / "i18n-en.js").read_text(encoding="utf-8")
        self.assertIn('"إجمالي الجمهور": "Total at public price",', en)
        self.assertIn('"متوسط خصم الفاتورة": "Average invoice discount",', en)
